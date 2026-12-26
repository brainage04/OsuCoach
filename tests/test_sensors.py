import json
import os
import sys
import tempfile
import wave
from itertools import cycle
from queue import SimpleQueue
from types import SimpleNamespace

import numpy as np
import pytest

from osu_coach.coach import report
from osu_coach.features import FULL, HEIGHT, RATE, WIDTH, audio, camera, region
from osu_coach.logs import ingest_logs
from osu_coach.sensors import (
    LivePlayer,
    extract,
    start,
    stop,
    store_results,
    transition,
)
from osu_coach.store import connect, save


def sound(path, intervals, quiet):
    seconds = np.arange(RATE * 12) / RATE
    signal = 400 * np.sin(2 * np.pi * 180 * seconds)
    if quiet:
        signal[(seconds >= 1) & (seconds < 10)] = 0
    t = 0.02
    for gap in cycle(intervals):
        if t >= 12:
            break
        signal[round(t * RATE)] += 8000 if t < 6 else 16000
        t += gap / 1000
    with wave.open(str(path), "wb") as wav:
        wav.setparams((1, 2, RATE, 0, "NONE", "NONE"))
        wav.writeframes(signal.astype("<i2").tobytes())
    with wave.open(str(path), "rb") as wav:
        return wav.readframes(wav.getnframes())


@pytest.mark.parametrize(
    "intervals,ratio,quiet",
    [
        ([60000 / 270 / 4], 1, False),
        ([50, 62], 50 / 62, True),
        ([62, 50], 62 / 50, True),
        ([150], None, True),
    ],
)
def test_impacts_and_density(tmp_path, intervals, ratio, quiet):
    with tempfile.TemporaryFile() as stream:
        stream.write(sound(tmp_path / "signal.wav", intervals, quiet))
        stream.seek(0)
        result = audio(stream)
    assert (
        result["gallop"] == pytest.approx(ratio, abs=0.025)
        if ratio
        else result["gallop"] is None
    )
    assert result["creep"] == pytest.approx(2, abs=0.05)
    assert result["longest_gap"] == pytest.approx(9 if quiet and ratio else 0, abs=0.21)


def frames(stream, shift):
    for i in range(30):
        frame = np.zeros((HEIGHT, WIDTH), dtype=np.uint8)
        x = 12 + (shift if i >= 15 else 0)
        frame[30:70, x : x + 20] = 200
        frame[35:65, 100:125] = 210
        stream.write(np.stack((frame, np.full_like(frame, 128)), axis=-1))
    stream.seek(0)


@pytest.mark.parametrize("shift", [0, 24])
def test_distinct_hands(shift):
    with tempfile.TemporaryFile() as stream:
        frames(stream, shift)
        result = camera(stream, region("0,0,0.5,1"), region("0.5,0,1,1"))
    assert result["drift"] == pytest.approx(shift / WIDTH)
    assert json.loads(result["regrips"]) == ([1] if shift else [])
    assert json.loads(result["tap_hand"])["wrist_shift"] == 0
    assert (result["wrist_variance"] > 1e-6) == bool(shift)


def test_log_clock_and_reports(tmp_path):
    db = connect(tmp_path / "db")
    save(
        db,
        "beatmaps",
        dict(md5_hash="a", artist="A", title="T", creator="C", version="V"),
    )
    path = tmp_path / "one.runtime.log"
    prefix = "2026-01-01 00:00:00 [verbose]: "
    path.write_text(
        prefix
        + "Game-wide working beatmap updated to A - T (C) [V]\n"
        + prefix
        + "entered SoloPlayer\n"
    )
    key = (path.name, path.stat().st_ino, path.stat().st_size)
    with path.open("a") as log:
        log.write(
            prefix
            + "StartGameplayClock\n2026-01-01 00:00:12 [verbose]: entered SoloResultsScreen\n"
        )
    ingest_logs(db, tmp_path)
    save(
        db,
        "scores",
        dict(
            md5_hash="a",
            score_key="s",
            manual=1,
            effective_rate=1.5,
            accuracy=0.98,
            count_miss=4,
            played_at="2026-01-01 00:00:12.01",
            mods_json="[]",
        ),
    )
    save(
        db,
        "replay_analysis",
        dict(
            score_key="s",
            segments=json.dumps(
                [
                    {"miss_events": [[3000, True], [3100, True]]},
                    {},
                    {"miss_events": [[16500, False], [17000, True]]},
                ]
            ),
        ),
    )
    results = SimpleQueue()
    mic, cam = tempfile.TemporaryFile(), tempfile.TemporaryFile()
    mic.write(sound(tmp_path / "test.wav", [62, 50], True))
    mic.seek(0)
    frames(cam, 24)
    args = SimpleNamespace(aim_roi=region("0,0,0.5,1"), tap_roi=region("0.5,0,1,1"))
    extract({"mic": (None, mic), "cam": (None, cam)}, key, (0, [(0, 0)]), results, args)
    assert mic.closed and cam.closed
    store_results(db, [results.get_nowait(), results.get_nowait()])
    for detail in (False, True):
        text = report(db, None, "2026-01-01", [], detail)
        assert "gallop (odd/even) 1.24" in text and "tap RMS (late/early) 2.00" in text
        assert "possible breath hold before late miss cluster" in text
        assert "1 before aim misses (1 before clusters)" in text
        assert "tapping wrist shift 0.0%" in text
    assert "gallop" not in report(db, None, "2026-01-02", [], False)


def test_no_cam_still_records_mic(tmp_path, monkeypatch, capsys):
    binary = tmp_path / "pw-record"
    binary.write_text(f"#!{sys.executable}\nimport os\nos.write(1,bytes(16000))\n")
    binary.chmod(0o700)
    monkeypatch.setenv("PATH", f"{tmp_path}:{os.environ['PATH']}")
    args = SimpleNamespace(
        enable_mic=True,
        enable_cam=True,
        cam_device=tmp_path / "missing",
        mic_device="auto",
        keep_clips=False,
        aim_roi=FULL,
        tap_roi=FULL,
    )
    clips = start(args)
    assert "cam unavailable:" in capsys.readouterr().err
    proc, stream = clips["mic"]
    assert proc.wait(timeout=5) == 0
    stop(clips)
    assert os.fstat(stream.fileno()).st_nlink == 0
    results = SimpleQueue()
    extract(clips, None, None, results, args)
    assert stream.closed and results.get_nowait()[-1]["tap_count"] == 0


@pytest.mark.parametrize("seek", [9100, 9100.5, -125.25])
def test_live_clock_pauses_and_seeks(seek):
    player = LivePlayer()

    def feed(t, message):
        event = transition(f"2026-01-01 00:00:00 [verbose]: {message}")
        if event:
            player.feed(event, t, t)
        return player.key

    go = "GameplayClockContainer started via call to StartGameplayClock"
    assert feed(1, go) is None
    assert feed(2, "Game-wide working beatmap updated to entered SoloPlayer") is None
    assert feed(3, go) is None
    assert feed(4, "OsuScreenStack#1(depth:6) entered SoloPlayer#1") is None
    assert feed(5, go) == 5
    assert feed(6, f"GameplayClockContainer seeking to {seek}") == 5
    assert (
        feed(7, "GameplayClockContainer stopped via call to StopGameplayClock") is None
    )
    assert feed(10, go) == 10
    assert player.position(11) == 3 and player.clock == [(1, seek)]
    assert feed(12, "OsuScreenStack#1(depth:6) suspended SoloPlayer#1") is None
    assert feed(13, go) is None
