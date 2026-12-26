import io
import json
import lzma
import struct

import pytest

from osu_coach.coach import attempts_summary, suggest
from osu_coach.logs import ingest_logs
from osu_coach.realm import score_fields
from osu_coach.replay import analyse, presses
from osu_coach.store import connect, save


def test_tail_retry_pause_results_and_delayed_submission(tmp_path):
    db = connect(tmp_path / "test.db")
    log = tmp_path / "one.runtime.log"

    def append(messages):
        with log.open("a") as stream:
            for t, message in messages:
                stream.write(f"2026-01-01 00:00:{t:02} [verbose]: {message}\n")
        return ingest_logs(db, tmp_path)

    append(
        [
            (0, "Game-wide working beatmap updated to A"),
            (1, "entered SoloPlayer"),
            (2, "StartGameplayClock"),
            (3, "StopGameplayClock"),
            (4, "StartGameplayClock"),
            (5, "exit from SoloPlayer"),
            (6, "Beginning score submission (token:7)"),
        ]
    )
    with log.open("a") as stream:
        stream.write("2026-01-01 00:00:07 [verbose]: entered Solo")
    ingest_logs(db, tmp_path)
    with log.open("a") as stream:
        stream.write("Player\n")
    assert append(
        [
            (8, "StartGameplayClock"),
            (9, "Score submission completed! (token:7 id:9)"),
            (10, "entered SoloResultsScreen"),
            (11, "exit from SoloPlayer"),
        ]
    )
    assert not ingest_logs(db, tmp_path)
    assert [
        tuple(r)
        for r in db.execute(
            "select duration_s,outcome,retry_chain_index,online_score_id from play_attempts order by id"
        )
    ] == [(3, "retry", 0, 9), (2, "results", 1, None)]
    assert (
        db.execute("select count(*) from events where kind='play_start'").fetchone()[0]
        == 2
    )
    log.write_text("2026-01-02 00:00:00 [verbose]: UserModSelectOverlay\n")
    ingest_logs(db, tmp_path)
    assert [r[0] for r in db.execute("select kind from events")] == ["mod_overlay"]


def test_chain_boundaries():
    rows = [
        dict(
            session_id="a",
            beatmap_label="map",
            outcome="results",
            retry_chain_index=n - 1,
        )
        for n in (1, 2, 5, 6, 19, 20)
    ]
    assert "1: 1, 2–5: 2, 6–19: 2, 20+: 1" in attempts_summary(rows)[1]


def replay(frames):
    data = lzma.compress(frames, format=lzma.FORMAT_ALONE)
    return io.BytesIO(
        bytes(5)
        + b"\x0b\x01a"
        + bytes(2 + 23 + 1 + 8)
        + struct.pack("<i", len(data))
        + data
    )


def test_rising_edges_skip_seed_and_held_keys():
    assert list(
        presses(replay(b"10|1|2|5,8|2|2|5,4|4|4|15,1|4|4|0,1|5|5|2,-12345|0|0|1,"), "a")
    ) == [(10, 1, 2), (22, 4, 4), (24, 5, 5)]


RAW = b"""osu file format v14
[General]
Mode:0
[Difficulty]
CircleSize:5
OverallDifficulty:5
ApproachRate:5
SliderMultiplier:1.4
SliderTickRate:1
[TimingPoints]
0,500,4,2,0,100,1,0
[HitObjects]
50,100,1000,1,0
150,100,1500,2,0,L|180:100,1,30
250,100,2000,1,0
350,100,2500,1,0
450,100,3000,1,0
"""


def test_real_time_hr_misses_sliderbreak_and_pp():
    row = dict(
        score_key="one",
        md5_hash="a",
        bpm=120,
        mods_json='[{"acronym":"HR"},{"acronym":"DT"}]',
        legacy=False,
        passed=True,
        manual=True,
        count_300=2,
        count_100=0,
        count_50=0,
        count_miss=3,
        max_combo=2,
        stats='{"large_tick_miss":1}',
        count_slider_tick_miss=1,
    )
    result = analyse(
        row,
        RAW,
        replay(
            b"985|50|284|5,5|50|284|0,525|150|284|10,5|150|284|0,480|200|284|1,5|200|284|0,495|400|284|2,"
        ),
    )
    assert result["ur"] == pytest.approx(100)
    assert result["mean_error_ms"] == 0
    assert result["early_count"] == result["late_count"] == 1
    assert result["aim_misses"] == 2 and result["tap_misses"] == 1
    assert sorted(
        event
        for group in json.loads(result["segments"])
        for event in group.get("miss_events", [])
    ) == [[2000, True], [2500, True], [3000, False]]
    assert result["undershoot_misses"] == result["overshoot_misses"] == 1
    assert result["mean_aim_miss_px"] == 50
    assert result["sliderbreaks"] == 1 and result["misses_late_q"] == 2
    assert result["effective_bpm"] == 180
    assert result["rosu_if_fc_pp"] > result["rosu_total_pp"] > 0
    assert result["rosu_csr_gap_pp"] == pytest.approx(
        result["rosu_if_fc_pp"] - result["rosu_total_pp"]
    )


def test_custom_rate_and_zero_cs():
    row = dict(
        played_at="2026-01-01T00:00:00Z",
        mods_json=json.dumps(
            [
                dict(acronym="DA", settings=dict(circle_size=0.0)),
                dict(acronym="NC", settings=dict(speed_change=1.35)),
            ]
        ),
        stats="{}",
        maximum="{}",
    )
    score_fields(row, dict(ar=9, cs=4, od=8))
    assert row["effective_cs"] == 0 and row["effective_rate"] == pytest.approx(1.35)


def test_ranking_excludes_removed_maps_and_respects_modes(tmp_path):
    db = connect(tmp_path / "test.db")
    for i in range(4):
        save(
            db,
            "beatmaps",
            dict(
                md5_hash=str(i),
                beatmap_id=i,
                available=i != 3,
                bpm=180,
                cs=4,
                sr_nomod=5 + i,
                artist="A",
                title="Map",
                creator="C",
                version=str(i),
            ),
        )
    save(
        db,
        "scores",
        dict(
            score_key="s",
            md5_hash="0",
            played_at="2026-01-01",
            passed=1,
            manual=1,
            count_miss=1,
            effective_cs=4,
        ),
    )
    save(
        db,
        "replay_analysis",
        dict(score_key="s", effective_bpm=270, rosu_csr_gap_pp=50),
    )

    def keys(mode):
        return [r[0] for r in suggest(db, None, [2, 3], 5, mode)]

    assert keys("fresh") == ["1", "2"]
    assert keys("choke") == ["0"]
    assert keys("all") == ["2", "1", "0"]
