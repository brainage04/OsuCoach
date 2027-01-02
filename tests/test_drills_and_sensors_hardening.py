import json
import os
import subprocess
import sys
import threading
import time
from datetime import UTC, datetime
from queue import SimpleQueue
from types import SimpleNamespace

import pytest

from osu_coach.drills import ingest_drills, section_start, stamina, stream_runs
from osu_coach.realm import asset
from osu_coach.sensor_report import correlations, matched_score, sensor_lines
from osu_coach.sensors import check, follow
from osu_coach.store import connect, save


def test_section_start_handles_non_utf8_tags_and_spinner_only_map(tmp_path):
    # Non-UTF-8 bytes in Tags: must not raise UnicodeDecodeError
    digest_bad_utf8 = "1" * 64
    path_utf8 = asset(tmp_path, digest_bad_utf8)
    path_utf8.parent.mkdir(parents=True, exist_ok=True)
    raw = (
        b"osu file format v14\n[General]\nMode:0\n[Metadata]\n"
        b"Tags:anime \xff\xfe stream\n"
        b"[TimingPoints]\n0,500,4,2,0,70,1,0\n[HitObjects]\n"
        + b"".join(
            f"256,192,{t},1,0,0:0:0:0:\n".encode() for t in range(30000, 70001, 100)
        )
    )
    path_utf8.write_bytes(raw)
    row = dict(osu_file_hash=digest_bad_utf8, title="Jump", version="Extra")
    assert section_start(tmp_path, row, 40_000, "aim_left_early") == 40_000

    # Spinner-only beatmap produces empty chart objects -> returns None instead of IndexError
    digest_spinner = "2" * 64
    path_spinner = asset(tmp_path, digest_spinner)
    path_spinner.parent.mkdir(parents=True, exist_ok=True)
    path_spinner.write_text(
        "osu file format v14\n[General]\nMode:0\n[TimingPoints]\n0,500,4,2,0,70,1,0\n"
        "[HitObjects]\n256,192,10000,12,0,20000,0:0:0:0:\n"
    )
    row_spinner = dict(osu_file_hash=digest_spinner, title="Spin", version="Only")
    assert section_start(tmp_path, row_spinner, 0, "aim_left_early") is None


def test_stream_runs_handles_empty_inputs():
    assert list(stream_runs([], [])) == []
    assert list(stream_runs([], [(0.0, 500.0)])) == []


def test_stamina_ignores_malformed_timing_points_and_clamps_target_speed(tmp_path):
    db = connect(tmp_path / "activity.db")

    # Malformed timing-point map + spinner-only map must be skipped cleanly, not crash stamina()
    bad_digest = "a" * 64
    bad_path = asset(tmp_path, bad_digest)
    bad_path.parent.mkdir(parents=True, exist_ok=True)
    bad_path.write_text(
        "osu file format v14\n[General]\nMode:0\n[TimingPoints]\n"
        "garbage_without_comma\n0,notanumber,4,2,0,70,1,0\n0,nan,4,2,0,70,1,0\n"
        "0,inf,4,2,0,70,1,0\n[HitObjects]\n256,192,1000,1,0,0:0:0:0:\n"
    )
    with db:
        save(
            db,
            "beatmaps",
            dict(
                md5_hash="a" * 32,
                osu_file_hash=bad_digest,
                title="BadTiming",
                version="Broken",
                ar=9,
                bpm=200,
                available=1,
            ),
        )

    # Create valid maps covering all 3 zones at target_bpm=250 (including Zone 1 bpm=205 where zone.start * scale / bpm < 1.0)
    for n, bpm in enumerate((205, 205, 220, 220, 220, 220, 248, 248), 1):
        digest = f"{n:064x}"
        path = asset(tmp_path, digest)
        path.parent.mkdir(parents=True, exist_ok=True)
        beat = 60_000 / bpm
        notes = 40
        times = [1000, *[round(80_000 + i * beat / 4) for i in range(notes)]]
        path.write_text(
            "osu file format v14\n[General]\nMode:0\n[TimingPoints]\n"
            f"0,500,4,2,0,70,1,0\n80000,{beat},4,2,0,70,1,0\n"
            "[HitObjects]\n" + "".join(f"256,192,{t},1,0,0:0:0:0:\n" for t in times)
        )
        with db:
            save(
                db,
                "beatmaps",
                dict(
                    md5_hash=f"{n:032x}",
                    osu_file_hash=digest,
                    title=f"Map {n}",
                    version="Extra",
                    ar=9,
                    bpm=bpm,
                    available=1,
                ),
            )

    drills = stamina(db, tmp_path, count=7, target_bpm=250)
    assert len(drills) == 7
    for drill in drills:
        assert 1.0 <= drill["start_speed"] <= drill["target_speed"] <= 1.5


def test_ingest_drills_reports_malformed_json_with_offset(tmp_path):
    db = connect(tmp_path / "activity.db")
    log = tmp_path / "drills.jsonl"
    log.write_text("{not valid json\n")
    with pytest.raises(ValueError, match="Invalid drill attempt at byte 0"):
        ingest_drills(db, log)


def test_sensor_report_handles_incomplete_attempts_rates_and_empty_tap_hand(tmp_path):
    # Unclosed attempt (end_ts=None) must not raise TypeError
    attempt = {"online_score_id": None, "start_ts": "2026-01-01 00:00:00", "end_ts": None}
    scores = [{"online_id": 1, "played_at": "2026-01-01 00:00:05"}]
    assert matched_score(attempt, scores) is None

    # Missing or non-positive effective_rate must return [] rather than TypeError/ZeroDivisionError
    row = {"clock": json.dumps([0, [[0, 0]]]), "gaps": "[]", "regrips": "[]"}
    for bad_rate in (None, 0, -1.0):
        score = {
            "segments": json.dumps([{"miss_events": [[1000, True]]}]),
            "effective_rate": bad_rate,
            "count_miss": 1,
        }
        assert correlations(row, score) == []

    # Empty tap_hand JSON and empty metrics row must not raise KeyError or emit blank lines
    db = connect(tmp_path / "activity.db")
    with db:
        save(
            db,
            "sessions",
            dict(session_id="s1", start_ts="2026-01-01 00:00:00", end_ts="2026-01-01 00:05:00"),
        )
        cur = db.execute(
            "INSERT INTO play_attempts(session_id,beatmap_label,start_ts,end_ts,outcome) VALUES (?,?,?,?,?)",
            ("s1", "A - T (C) [V]", "2026-01-01 00:00:00", None, "abandoned"),
        )
        attempt_id = cur.lastrowid
        save(
            db,
            "sensor_analysis",
            dict(attempt_id=attempt_id, log_offset=0, clock=json.dumps([0, []])),
        )
        save(
            db,
            "cam_telemetry",
            dict(attempt_id=attempt_id, log_offset=0, tap_hand="{}"),
        )
    attempts = db.execute("SELECT * FROM play_attempts").fetchall()
    assert list(sensor_lines(db, attempts, [])) == []


def test_sensors_check_handles_single_byte_truncated_mic_stream(tmp_path, monkeypatch):
    binary = tmp_path / "pw-record"
    binary.write_text(f"#!{sys.executable}\nimport os\nos.write(1, b'\\x00')\n")
    binary.chmod(0o700)
    monkeypatch.setenv("PATH", f"{tmp_path}:{os.environ['PATH']}")
    args = SimpleNamespace(
        enable_mic=True,
        enable_cam=False,
        mic_device="auto",
        cam_device=tmp_path / "missing",
        keep_clips=False,
        seconds=0.05,
        aim_roi=(0, 0, 160, 120),
        tap_roi=(0, 0, 160, 120),
    )
    lines = check(args)
    assert lines == ["mic auto: 0.00 s, no samples"]


def test_sensors_follow_survives_malformed_timestamp_and_multi_pid_pgrep(
    tmp_path, monkeypatch
):
    log = tmp_path / "1.runtime.log"
    log.write_text("2026-01-01 00:00:00 [verbose]: boot\n")

    started = threading.Event()
    opened_pids = []

    def fake_run(cmd, **kwargs):
        if cmd[:2] == ["pgrep", "-nx"]:
            return subprocess.CompletedProcess(cmd, 0, stdout=f"{os.getpid()}\n999999\n")
        return subprocess.CompletedProcess(cmd, 1, stdout=b"")

    def fake_pidfd_open(pid):
        opened_pids.append(pid)
        r_fd, w_fd = os.pipe()
        os.close(w_fd)
        return r_fd

    def fake_start(_args):
        started.set()
        return {}

    monkeypatch.setattr("osu_coach.sensors.subprocess.run", fake_run)
    monkeypatch.setattr("osu_coach.sensors.os.pidfd_open", fake_pidfd_open)
    monkeypatch.setattr("osu_coach.sensors.start", fake_start)
    monkeypatch.setattr("osu_coach.sensors.POLL", 0.02)

    done = threading.Event()
    results = SimpleQueue()
    args = SimpleNamespace(enable_mic=False, enable_cam=False)
    thread = threading.Thread(target=follow, args=(tmp_path, args, done, results))
    thread.start()
    try:
        time.sleep(0.05)
        now_utc = datetime.now(UTC).strftime("%Y-%m-%d %H:%M:%S")
        with log.open("a") as fh:
            # Malformed timestamp line must not kill follow()
            fh.write("BAD_TIMESTAMP_LINE  [verbose]: OsuScreenStack#1(depth:1) entered SoloPlayer#1\n")
            fh.write("BAD_TIMESTAMP_LINE  [verbose]: GameplayClockContainer started via call to StartGameplayClock\n")
            # Subsequent valid start must still be handled and pick first PID from multi-line pgrep
            fh.write(f"{now_utc} [verbose]: OsuScreenStack#1(depth:1) entered SoloPlayer#2\n")
            fh.write(f"{now_utc} [verbose]: GameplayClockContainer started via call to StartGameplayClock\n")
        assert started.wait(timeout=2.0)
        assert opened_pids == [os.getpid()]
    finally:
        done.set()
        thread.join(timeout=2.0)
    assert not thread.is_alive()
