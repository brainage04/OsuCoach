import json
import sys
import time

import pytest

from osu_coach.__main__ import main
from osu_coach.realm import asset
from osu_coach.store import connect, save


@pytest.fixture
def cli(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))
    monkeypatch.setenv("OSU_USER_ID", "42")
    monkeypatch.delenv("OSU_COACH_DB", raising=False)
    monkeypatch.delenv("OSU_DATA_DIR", raising=False)

    def run(*args):
        monkeypatch.setattr(sys, "argv", ["osu-coach", *args])
        main()
        return capsys.readouterr().out

    return run


def replay(
    tmp_path,
    db,
    n,
    *,
    focus="aim",
    mode=0,
    title="Jump",
    cs=4,
    ar=9,
    user=42,
    misses=3,
    manual=1,
):
    md5 = f"{n:032x}"
    digest = f"{n:064x}"
    path = asset(tmp_path / "osu", digest)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        f"osu file format v14\n[General]\nMode:{mode}\n[TimingPoints]\n0,500,4,2,0,70,1,0\n[HitObjects]\n"
        + "".join(f"256,192,{t},1,0,0:0:0:0:\n" for t in range(30000, 70001, 100))
    )
    with db:
        save(
            db,
            "beatmaps",
            dict(
                md5_hash=md5,
                osu_file_hash=digest,
                title=title,
                version="Extra",
                artist="A",
                creator="C",
                ar=ar,
                cs=cs,
                available=1,
            ),
        )
        save(
            db,
            "scores",
            dict(
                score_key=md5,
                md5_hash=md5,
                user_id=user,
                manual=manual,
                played_at="2026-01-01 00:00:00",
                mods_json="[]",
            ),
        )
        save(
            db,
            "replay_analysis",
            dict(
                score_key=md5,
                mash_events="[]",
                drain_time_s=30,
                wasted_tap_pct=0,
                cursor_path_ratio=1,
                wasted_cursor_px=0,
            ),
        )
        for i in range(misses):
            save(
                db,
                "miss_events",
                dict(
                    score_key=md5,
                    object_index=200 + i,
                    map_time_ms=50000 + i * 100,
                    real_time_s=33 + i / 15,
                    spacing_px=160 if focus == "aim" else 50,
                    pattern_kind="sharp_angle" if focus == "aim" else "stream_burst",
                    cause="aim_left_early" if focus == "aim" else "tap_timing_notelock",
                ),
            )
    return md5


def test_queue_uses_map_time_and_only_matching_installed_replays(tmp_path, cli):
    state = tmp_path / "osu-coach"
    db = connect(state / "activity.db")
    jump = replay(tmp_path, db, 1)
    stream = replay(tmp_path, db, 2, focus="stream", cs=3, title="Stream")
    for n, options in enumerate(
        [
            dict(mode=1),
            dict(ar=8.9),
            dict(cs=4.1),
            dict(cs=2.9),
            dict(user=1),
            dict(manual=0),
            dict(title="Tech"),
            dict(title="Double spam"),
            dict(misses=2),
        ],
        3,
    ):
        options.setdefault("title", f"Other {n}")
        replay(tmp_path, db, n, **options)
    with db:
        db.execute(
            "UPDATE miss_events SET map_time_ms=map_time_ms+19800 WHERE score_key=?",
            (jump,),
        )
        save(
            db,
            "miss_events",
            dict(
                score_key=stream,
                object_index=1,
                pattern_kind="wide_jump",
                cause="tap_timing_notelock",
            ),
        )
    cli("drills")
    queue = json.loads((state / "drills.json").read_text())
    assert queue["version"] == 1 and queue["voice_callouts"]
    assert [(d["md5"], d["focus"], d["start_speed"]) for d in queue["drills"]] == [
        (jump, "aim_left_early", 1.35),
        (stream, "stream_gallop", 1.30),
    ]
    for d in queue["drills"]:
        first = 69800 if d["md5"] == jump else 50000
        assert d["start_ms"] < first < first + 200 < d["end_ms"]
        assert d["end_ms"] < 71000
        assert 10000 <= d["end_ms"] - d["start_ms"] <= 20000
        assert d["mods"] == ["HD"] and d["target_speed"] == 1.5 and d["step"] == 0.05
    out = tmp_path / "one.json"
    cli("drills", "--count", "1", "--out", str(out))
    assert json.loads(out.read_text())["drills"] == queue["drills"][:1]
    text = cli("forensics", "--title", "Stream")
    assert "stream_tap_slip 3" in text and "notelock" not in text
    assert (
        db.execute(
            "SELECT DISTINCT cause FROM miss_events WHERE score_key=?", (stream,)
        ).fetchone()[0]
        == "tap_timing_notelock"
    )


def test_report_tracks_completed_attempts_once(tmp_path, cli):
    state = tmp_path / "osu-coach"
    state.mkdir()
    ts = time.time_ns() // 1_000_000
    row = dict(
        ts=ts,
        drill_id="aim",
        md5="a" * 32,
        speed=1.35,
        misses=1,
        aim_left_early=1,
        tap_early=0,
        gallop_events=2,
        doubletap_events=0,
        result="step_up",
    )
    log = state / "drills.jsonl"
    log.write_text(
        json.dumps(row)
        + "\n"
        + json.dumps(dict(row, ts=ts + 1, speed=1.4, misses=4, result="step_down"))
    )
    assert "Drill attempts: 1" in cli("ingest-drills")
    with log.open("a") as stream:
        stream.write("\n")
    assert "Drill attempts: 2" in cli("ingest-drills")
    assert "2 attempts · 1.35x → 1.40x · 4 misses · step down" in cli("report")
    log.write_text(json.dumps(dict(row, misses=-1)) + "\n")
    with pytest.raises(SystemExit, match="Invalid drill attempt"):
        cli("ingest-drills")
