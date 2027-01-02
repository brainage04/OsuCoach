import fcntl
import json
import os
import re
import shutil
import subprocess
import tempfile
from datetime import UTC, datetime
from pathlib import Path

import rosu_pp_py as rosu

from .store import save


def running():
    result = subprocess.run(["pgrep", "-x", "osu!"], stdout=subprocess.DEVNULL)
    if result.returncode not in (0, 1):
        raise RuntimeError("pgrep failed")
    return result.returncode == 0


def guard(live):
    if running():
        raise RuntimeError("Close osu!lazer before syncing a collection")
    lock = live.with_suffix(".realm.lock")
    files = [live, lock] if lock.exists() else [live]
    result = subprocess.run(["lsof", "-t", "--", *files], capture_output=True)
    if result.returncode != 1 or result.stdout or result.stderr:
        raise RuntimeError("Realm is in use or lsof could not verify exclusive access")


def bridge(snapshot):
    if not os.getenv("OSU_COACH_BRIDGE"):
        raise RuntimeError("Set OSU_COACH_BRIDGE to Bridge.dll")
    return ["dotnet", os.environ["OSU_COACH_BRIDGE"], snapshot]


def sync(data, name, hashes):
    live = data / "client.realm"
    if not name.strip() or not hashes:
        raise ValueError("Supply a collection name and at least one practice map")
    if live.is_symlink() or not live.is_file():
        raise ValueError("Expected a regular client.realm")
    guard(live)
    with (data / ".osu-coach.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        guard(live)
        before = live.stat()
        stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ")
        backup = data / f"client.realm.{stamp}.bak"
        with backup.open("xb") as out, live.open("rb") as source:
            shutil.copyfileobj(source, out)
            out.flush()
            os.fsync(out.fileno())
        with tempfile.TemporaryDirectory(dir=data) as folder:
            snapshot = Path(folder) / "snapshot.realm"
            shutil.copyfile(backup, snapshot)
            subprocess.run(
                [*bridge(snapshot), name],
                input=json.dumps(hashes),
                text=True,
                check=True,
            )
            guard(live)
            current = live.stat()
            if (current.st_ino, current.st_ctime_ns) != (
                before.st_ino,
                before.st_ctime_ns,
            ):
                raise RuntimeError("Realm changed during sync")
            snapshot.replace(live)
        return backup


def asset(data, digest):
    if not re.fullmatch("[a-f0-9]{64}", digest):
        raise ValueError("Invalid lazer file hash")
    return data / "files" / digest[0] / digest[:2] / digest


def options(mods):
    da = next(((m.get("settings") or {}) for m in mods if m["acronym"] == "DA"), {})
    return dict(
        mods=mods,
        **{
            short: da[key]
            for short, key in [
                ("cs", "circle_size"),
                ("ar", "approach_rate"),
                ("od", "overall_difficulty"),
                ("hp", "drain_rate"),
            ]
            if key in da
        },
    )


def score_fields(row, b):
    dt = datetime.fromisoformat(row["played_at"])
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    row["played_at"] = dt.astimezone(UTC).strftime("%Y-%m-%d %H:%M:%S.%f")
    row["mods_json"] = row["mods_json"] or "[]"
    mods = json.loads(row["mods_json"])
    row["manual"] = not any(
        m["acronym"] in {"AP", "RX", "AT", "CN", "WU", "WD"} for m in mods
    )
    attrs = rosu.BeatmapAttributesBuilder(
        **({"ar": b["ar"], "cs": b["cs"], "od": b["od"]} | options(mods))
    ).build()
    row.update(
        effective_rate=attrs.clock_rate, effective_cs=attrs.cs, effective_ar=attrs.ar
    )
    stats = json.loads(row["stats"] or "{}")
    maximum = json.loads(row["maximum"] or "{}")
    for name, key in [
        ("300", "great"),
        ("100", "ok"),
        ("50", "meh"),
        ("miss", "miss"),
        ("slider_tick_miss", "large_tick_miss"),
    ]:
        row["count_" + name] = stats.get(key, 0)
    row["count_slider_end_miss"] = max(
        0, maximum.get("slider_tail_hit", 0) - stats.get("slider_tail_hit", 0)
    )


class SnapshotChanged(RuntimeError):
    pass


def ingest_realm(db, data):
    live = data / "client.realm"
    with tempfile.TemporaryDirectory() as folder:
        snapshot = Path(folder) / "snapshot.realm"
        before = live.stat()
        shutil.copyfile(live, snapshot)
        after = live.stat()
        if (after.st_ino, after.st_ctime_ns, after.st_mtime_ns, after.st_size) != (
            before.st_ino,
            before.st_ctime_ns,
            before.st_mtime_ns,
            before.st_size,
        ):
            raise SnapshotChanged("Realm changed during snapshot")
        result = subprocess.run(bridge(snapshot), stdout=subprocess.PIPE, check=True)
    with db:
        db.execute("UPDATE beatmaps SET available=0")
        for line in result.stdout.splitlines():
            row = json.loads(line)
            if "score_key" not in row:
                file_hash = row.get("osu_file_hash")
                try:
                    has_asset = bool(file_hash) and asset(data, file_hash).is_file()
                except ValueError:
                    has_asset = False
                row["available"] = bool(row["available"] and has_asset)
                save(db, "beatmaps", row)
                continue
            b = db.execute(
                "SELECT * FROM beatmaps WHERE md5_hash=?", (row["md5_hash"],)
            ).fetchone()
            if not b:
                continue
            score_fields(row, b)
            db.execute(
                "DELETE FROM replay_analysis WHERE score_key IN (SELECT score_key FROM scores WHERE score_key=? AND (replay_file_hash IS NOT ? OR stats IS NOT ? OR mods_json IS NOT ?))",
                (
                    row["score_key"],
                    row["replay_file_hash"],
                    row["stats"],
                    row["mods_json"],
                ),
            )
            save(db, "scores", row)
