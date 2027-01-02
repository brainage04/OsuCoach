import json
import subprocess

import pytest

from osu_coach import realm
from osu_coach.logs import ingest_logs
from osu_coach.realm import SnapshotChanged, asset, ingest_realm, options, score_fields, sync
from osu_coach.store import connect, save


def test_asset_validates_strict_sha256_hex(tmp_path):
    digest = "ab" * 32
    assert asset(tmp_path, digest) == tmp_path / "files" / "a" / "ab" / digest

    for bad in ("", "a" * 63, "A" * 64, "../" + "a" * 61, "g" * 64):
        with pytest.raises(ValueError, match="Invalid lazer file hash"):
            asset(tmp_path, bad)


def test_options_and_score_fields_handle_nulls_naive_timestamps_and_non_manual_mods():
    assert options([{"acronym": "DA", "settings": None}]) == {
        "mods": [{"acronym": "DA", "settings": None}]
    }
    assert options(
        [
            {
                "acronym": "DA",
                "settings": {"circle_size": 3.5, "approach_rate": 9.5, "drain_rate": 4.0},
            }
        ]
    ) == {
        "mods": [
            {
                "acronym": "DA",
                "settings": {"circle_size": 3.5, "approach_rate": 9.5, "drain_rate": 4.0},
            }
        ],
        "cs": 3.5,
        "ar": 9.5,
        "hp": 4.0,
    }

    # Naive timestamp stays UTC (no local timezone shift); null stats/maximum handled safely
    row = dict(
        played_at="2026-01-01T12:30:00",
        mods_json=None,
        stats=None,
        maximum=None,
    )
    score_fields(row, dict(ar=9.0, cs=4.0, od=8.0))
    assert row["played_at"] == "2026-01-01 12:30:00.000000"
    assert row["manual"] is True
    assert row["mods_json"] == "[]"
    assert row["count_300"] == 0 and row["count_slider_end_miss"] == 0

    # .NET 7-digit fractional seconds + non-manual mods + clamped slider end miss
    for acronym in ("AP", "RX", "AT", "CN", "WU", "WD"):
        r = dict(
            played_at="2026-01-01T12:00:00.1234567+02:00",
            mods_json=json.dumps([{"acronym": acronym}]),
            stats=json.dumps({"great": 10, "ok": 2, "meh": 1, "miss": 3, "slider_tail_hit": 9}),
            maximum=json.dumps({"slider_tail_hit": 5}),
        )
        score_fields(r, dict(ar=9.0, cs=4.0, od=8.0))
        assert r["played_at"] == "2026-01-01 10:00:00.123456"
        assert r["manual"] is False
        assert r["count_300"] == 10 and r["count_miss"] == 3
        assert r["count_slider_end_miss"] == 0


def test_ingest_realm_invalidates_changed_analysis_and_handles_bad_file_hash(
    tmp_path, monkeypatch
):
    db = connect(tmp_path / "activity.db")
    live = tmp_path / "client.realm"
    live.write_bytes(b"realm-data")
    valid_hash = "c" * 64
    osu_file = asset(tmp_path, valid_hash)
    osu_file.parent.mkdir(parents=True, exist_ok=True)
    osu_file.write_bytes(b"osu file")

    bridge_rows = [
        dict(
            md5_hash="m1",
            beatmap_id=1,
            beatmapset_id=1,
            artist="A",
            title="Valid",
            version="V",
            creator="C",
            sr_nomod=5.0,
            bpm=180.0,
            cs=4.0,
            ar=9.0,
            od=8.0,
            length_s=90.0,
            osu_file_hash=valid_hash,
            available=True,
            last_played=None,
        ),
        dict(
            md5_hash="m2",
            beatmap_id=2,
            beatmapset_id=2,
            artist="A",
            title="BadHash",
            version="V",
            creator="C",
            sr_nomod=5.0,
            bpm=180.0,
            cs=4.0,
            ar=9.0,
            od=8.0,
            length_s=90.0,
            osu_file_hash="../evil",
            available=True,
            last_played=None,
        ),
        dict(
            score_key="sc1",
            md5_hash="m1",
            user_id=7,
            played_at="2026-01-01T00:00:00Z",
            rank="A",
            passed=True,
            accuracy=0.98,
            max_combo=100,
            total_score=500000,
            mods_json="[]",
            stats='{"great":10}',
            maximum="{}",
            replay_file_hash="d" * 64,
            online_id=123,
            is_submitted=True,
            legacy=False,
        ),
    ]

    def fake_run(cmd, stdout=None, check=None):
        payload = "\n".join(json.dumps(r) for r in bridge_rows).encode()
        return subprocess.CompletedProcess(cmd, 0, stdout=payload)

    monkeypatch.setenv("OSU_COACH_BRIDGE", "/fake/Bridge.dll")
    monkeypatch.setattr(subprocess, "run", fake_run)

    ingest_realm(db, tmp_path)
    avail = dict(db.execute("SELECT md5_hash, available FROM beatmaps").fetchall())
    assert avail == {"m1": 1, "m2": 0}

    # Seed analysis row, re-ingest unchanged -> analysis preserved
    save(db, "replay_analysis", dict(score_key="sc1", ur=95.0))
    ingest_realm(db, tmp_path)
    assert db.execute("SELECT ur FROM replay_analysis WHERE score_key='sc1'").fetchone()[0] == 95.0

    # Change stats -> analysis invalidated
    bridge_rows[2]["stats"] = '{"great":11}'
    ingest_realm(db, tmp_path)
    assert db.execute("SELECT * FROM replay_analysis WHERE score_key='sc1'").fetchone() is None


def test_ingest_realm_detects_in_place_write_size_change(tmp_path, monkeypatch):
    db = connect(tmp_path / "activity.db")
    live = tmp_path / "client.realm"
    live.write_bytes(b"initial")
    real_copy = realm.shutil.copyfile

    def append_during_copy(src, dst):
        real_copy(src, dst)
        with live.open("ab") as f:
            f.write(b"-more")

    monkeypatch.setattr(realm.shutil, "copyfile", append_during_copy)
    with pytest.raises(SnapshotChanged, match="Realm changed during snapshot"):
        ingest_realm(db, tmp_path)


def test_sync_validation_and_backup_replace(tmp_path, monkeypatch):
    with pytest.raises(ValueError, match="Supply a collection name"):
        sync(tmp_path, "   ", ["h1"])
    with pytest.raises(ValueError, match="Supply a collection name"):
        sync(tmp_path, "Practice", [])
    with pytest.raises(ValueError, match="Expected a regular client.realm"):
        sync(tmp_path, "Practice", ["h1"])

    target = tmp_path / "real.realm"
    target.write_bytes(b"original")
    live = tmp_path / "client.realm"
    live.symlink_to(target)
    with pytest.raises(ValueError, match="Expected a regular client.realm"):
        sync(tmp_path, "Practice", ["h1"])
    live.unlink()
    live.write_bytes(b"original")

    monkeypatch.setenv("OSU_COACH_BRIDGE", "/fake/Bridge.dll")
    monkeypatch.setattr(realm, "guard", lambda _: None)

    def fake_bridge(cmd, input=None, text=None, check=None):
        snapshot = cmd[2]
        assert cmd[3] == "Practice"
        assert json.loads(input) == ["h1", "h2"]
        with open(snapshot, "wb") as f:
            f.write(b"updated-realm")
        return subprocess.CompletedProcess(cmd, 0)

    monkeypatch.setattr(subprocess, "run", fake_bridge)
    backup = sync(tmp_path, "Practice", ["h1", "h2"])
    assert backup.is_file() and backup.read_bytes() == b"original"
    assert live.read_bytes() == b"updated-realm"


def test_logs_quick_retry_truncated_version_and_clock_rollback(tmp_path):
    db = connect(tmp_path / "test.db")
    log = tmp_path / "s.runtime.log"
    log.write_text(
        "\n".join(
            [
                "Running osu ",
                "Running osu 2026.501.0",
                "2026-01-01 00:00:00 [verbose]: Game-wide working beatmap updated to MapX",
                "2026-01-01 00:00:01 [verbose]: entered SoloPlayer",
                "2026-01-01 00:00:05 [verbose]: StartGameplayClock",
                "2026-01-01 00:00:07 [verbose]: StopGameplayClock",
                # Quick retry enters SoloPlayer directly without exit from SoloPlayer
                "2026-01-01 00:00:08 [verbose]: entered SoloPlayer",
                "2026-01-01 00:00:10 [verbose]: StartGameplayClock",
                # Clock rollback before results screen clamps duration to 0.0
                "2026-01-01 00:00:09 [verbose]: entered SoloResultsScreen",
                "2026-01-01 00:00:11 [verbose]: Score submission completed! (token:55 id:777)",
            ]
        )
        + "\n"
    )
    assert ingest_logs(db, tmp_path) is True
    version = db.execute("SELECT version FROM sessions WHERE session_id='s.runtime.log'").fetchone()[0]
    assert version == "2026.501.0"
    attempts = [
        tuple(r)
        for r in db.execute(
            "SELECT duration_s, outcome, retry_chain_index, score_token, online_score_id FROM play_attempts ORDER BY id"
        )
    ]
    assert attempts == [
        (2.0, "retry", 0, None, None),
        (0.0, "results", 1, "55", 777),
    ]
