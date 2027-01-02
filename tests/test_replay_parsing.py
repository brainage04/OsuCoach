import io
import json
import lzma
import struct
import types

import pytest

from osu_coach import forensics as fx
from osu_coach.realm import asset
from osu_coach.replay import analyse, backfill, presses, read_string, timing
from osu_coach.store import connect, save


def make_osr(
    frames,
    digest="a",
    mode=b"\0",
    compress=True,
    override_size=None,
    raw_compressed=None,
):
    if raw_compressed is not None:
        data = raw_compressed
    elif compress:
        data = lzma.compress(frames, format=lzma.FORMAT_ALONE)
    else:
        data = frames
    size = len(data) if override_size is None else override_size
    digest_bytes = digest.encode()
    header = (
        mode
        + bytes(4)
        + b"\x0b"
        + bytes([len(digest_bytes)])
        + digest_bytes
        + b"\0\0"
        + bytes(struct.calcsize("<6HiHBi"))
        + b"\0"
        + bytes(8)
        + struct.pack("<i", size)
        + data
    )
    return io.BytesIO(header)


SIMPLE_MAP = b"""osu file format v14
[General]
Mode:0
[Metadata]
Title: Fake [HitObjects] In Title
[Difficulty]
CircleSize:5
OverallDifficulty:5
ApproachRate:5
SliderMultiplier:1.4
SliderTickRate:1
[TimingPoints]
0,500,4,2,0,100,1,0
// [HitObjects] comment before real section
[HitObjects]
// comment inside HitObjects
50,100,1000,1,0
150,100,1500,2,0,L|180:100,1,30
256,192,2000,12,0,2200
250,100,2500,1,0
350,100,3000,1,0
[Colours]
Combo1:255,255,255
"""


def test_read_string_handles_empty_multibyte_and_rejects_truncation():
    assert read_string(io.BytesIO(b"\0")) == b""
    payload = b"x" * 200
    # 200 = 0xC8 -> ULEB128: (0x48 | 0x80), 0x01
    encoded = b"\x0b\xc8\x01" + payload
    assert read_string(io.BytesIO(encoded)) == payload

    with pytest.raises(ValueError, match="Invalid replay string"):
        read_string(io.BytesIO(b"\x01"))
    with pytest.raises(ValueError, match="Truncated replay string length"):
        read_string(io.BytesIO(b"\x0b\x80"))
    with pytest.raises(ValueError, match="Truncated replay data"):
        read_string(io.BytesIO(b"\x0b\x05abc"))


def test_presses_validation_and_edge_cases():
    with pytest.raises(ValueError, match="Expected osu!standard replay"):
        list(presses(make_osr(b"10|0|0|1,", mode=b"\x01"), "a"))

    # Truncated replay version and invalid UTF-8 beatmap hash bytes
    with pytest.raises(ValueError, match="Truncated replay data"):
        list(presses(io.BytesIO(b"\0\x01\x02"), "a"))
    bad_hash = (
        b"\0"
        + bytes(4)
        + b"\x0b\x01\xff"
        + b"\0\0"
        + bytes(struct.calcsize("<6HiHBi"))
        + b"\0"
        + bytes(8)
        + struct.pack("<i", 0)
    )
    with pytest.raises(ValueError, match="Invalid beatmap hash in replay"):
        list(presses(io.BytesIO(bad_hash), "a"))

    with pytest.raises(ValueError, match="Beatmap and replay hashes differ"):
        list(presses(make_osr(b"10|0|0|1,", digest="abcd"), "ef01"))

    # Case-insensitive digest match
    assert list(presses(make_osr(b"10|1|2|1,", digest="AbCd"), "aBcD")) == [
        (10, 1.0, 2.0)
    ]

    # Empty replay frames (no clicks) should yield empty sequence, not crash
    assert list(presses(make_osr(b""), "a")) == []
    assert list(presses(make_osr(b","), "a")) == []
    assert list(presses(make_osr(b"-12345|0|0|42,"), "a")) == []

    # Double commas & float deltas & negative delta rewind
    frames = b"10.4|10|20|1,,5.6|15|25|0,-3|30|40|2,-12345|0|0|99,"
    assert list(presses(make_osr(frames), "a")) == [(10, 10.0, 20.0), (13, 30.0, 40.0)]

    # Non-finite frame values are rejected instead of crashing analysis later
    for bad_frames in (b"inf|0|0|1,", b"nan|0|0|1,", b"10|inf|0|1,"):
        with pytest.raises(ValueError, match="Invalid replay frame"):
            list(presses(make_osr(bad_frames), "a"))

    with pytest.raises(ValueError, match="Invalid compressed replay size"):
        list(presses(make_osr(b"", override_size=0), "a"))

    with pytest.raises(ValueError, match="Truncated replay data"):
        list(presses(make_osr(b"10|0|0|1,", override_size=500), "a"))


def head(index, t, x=100.0, y=100.0, kind="circle", end=None):
    return fx.Head(index, t, x, y, kind, t if end is None else end)


def run_timing(objects, clicks, rate=1.0, window=120.0, cs=5.0, miss_count=0):
    cursor = fx.Cursor([(0.0, 0.0, 0.0), (10000.0, 0.0, 0.0)])
    return timing(
        objects,
        clicks,
        fx.Drain(objects, [], rate),
        cursor,
        window,
        cs,
        miss_count,
    )


def test_chart_ignores_false_section_matches_comments_and_spinners_with_limit():
    # Ignores [HitObjects] in Title and comments, stops at [Colours], skips spinner (kind=12)
    objects, blocks = fx.chart(SIMPLE_MAP, False, None, 1.4)
    assert [(o.time, o.x, o.y, o.kind) for o in objects] == [
        (1000.0, 50.0, 100.0, "circle"),
        (1500.0, 150.0, 100.0, "slider"),
        (2500.0, 250.0, 100.0, "circle"),
        (3000.0, 350.0, 100.0, "circle"),
    ]
    assert objects[1].end > objects[1].time
    assert blocks == [(2000.0, 2200.0)]

    # HR flips Y around 384
    flipped, _ = fx.chart(SIMPLE_MAP, True, None, 1.4)
    assert [o.y for o in flipped] == [284.0, 284.0, 284.0, 284.0]

    # limit=3 counts circle, slider, and spinner (3 total objects) -> yields first 2 heads
    limited, limited_blocks = fx.chart(SIMPLE_MAP, False, 3, 1.4)
    assert [o.time for o in limited] == [1000.0, 1500.0]
    assert limited_blocks == [(2000.0, 2200.0)]

    # Zero passed objects and empty sections are valid empty charts
    assert fx.chart(SIMPLE_MAP, False, 0, 1.4) == ([], [])
    assert fx.chart(b"[HitObjects]\n", False, None, 1.4) == ([], [])

    with pytest.raises(ValueError, match="Missing hit objects"):
        fx.chart(b"[General]\nMode:0\n", False, None, 1.4)
    with pytest.raises(ValueError, match="Invalid hit object"):
        fx.chart(b"[HitObjects]\n1,2,3\n", False, None, 1.4)


def test_timing_handles_unsorted_clicks_and_objects_rates_and_guards():
    # Unsorted objects and clicks (e.g. from negative delta frame) still match accurately
    objects = [head(1, 2000.0, 200.0, 100.0), head(0, 1000.0, 100.0, 100.0)]
    clicks = [(2015.0, 200.0, 100.0, 1), (985.0, 100.0, 100.0, 1)]
    res = run_timing(objects, clicks, rate=1.5)
    assert res["ur"] == pytest.approx(100.0)
    assert res["mean_error_ms"] == pytest.approx(0.0)
    assert res["early_count"] == 1 and res["late_count"] == 1
    assert res["aim_misses"] == 0 and res["tap_misses"] == 0

    # HalfTime (0.75x) scales timing error upward by 1 / 0.75
    res_ht = run_timing(
        [head(0, 1000.0), head(1, 2000.0, 200.0)],
        [(985.0, 100.0, 100.0, 1), (2015.0, 200.0, 100.0, 1)],
        rate=0.75,
    )
    assert res_ht["ur"] == pytest.approx(200.0)

    # Single object map: ur is None (needs >=2 hits), span=max(1,0) doesn't divide by zero
    single = run_timing([head(0, 1000.0)], [(1005.0, 100.0, 100.0, 1)])
    assert single["ur"] is None
    assert single["mean_error_ms"] == pytest.approx(5.0)
    segs = json.loads(single["segments"])
    assert segs[0]["heads"] == 1 and segs[0]["ur"] is None

    # Stacked note miss has projection == 0 (neither under nor over)
    stacked = run_timing(
        [head(0, 1000.0), head(1, 1500.0)],
        [(1000.0, 100.0, 100.0, 1), (1500.0, 180.0, 100.0, 2)],
        miss_count=1,
    )
    assert stacked["aim_misses"] == 1
    assert stacked["undershoot_misses"] == 0 and stacked["overshoot_misses"] == 0
    assert stacked["mean_aim_miss_px"] == pytest.approx(80.0)

    # Negative miss_count is clamped to 0 (never slices candidates[:-1])
    clamped = run_timing(
        [head(0, 1000.0), head(1, 1500.0, 200.0)],
        [],
        miss_count=-1,
    )
    assert clamped["aim_misses"] == 0 and clamped["tap_misses"] == 0

    with pytest.raises(ValueError, match="No circle or slider heads"):
        timing([], [], None, None, 120.0, 5.0, 0)
    with pytest.raises(ValueError, match="Clock rate must be positive"):
        fx.Drain([head(0, 1000.0)], [], 0.0)
    with pytest.raises(ValueError, match="Clock rate must be positive"):
        timing(
            [head(0, 1000.0)],
            [],
            types.SimpleNamespace(rate=0.0),
            fx.Cursor([(0.0, 0.0, 0.0)]),
            120.0,
            5.0,
            0,
        )
    with pytest.raises(ValueError, match="Hit window must be non-negative"):
        run_timing([head(0, 1000.0)], [], window=-1.0)


def test_analyse_failed_zero_objects_and_non_manual_and_null_stats():
    base_row = dict(
        score_key="s1",
        md5_hash="a",
        bpm=120,
        mods_json='[{"acronym":"DA","settings":null}]',
        legacy=False,
        passed=False,
        manual=True,
        count_300=0,
        count_100=0,
        count_50=0,
        count_miss=0,
        max_combo=0,
        stats=None,
        count_slider_tick_miss=0,
    )
    # 0 passed objects on a fail: computes PP/SR cleanly without raising on empty heads slice
    res = analyse(base_row, SIMPLE_MAP, make_osr(b"", digest="a"))
    assert res["full_combo"] is False
    assert "ur" not in res
    assert res["effective_bpm"] == pytest.approx(120.0)

    # Non-manual mod (RX) skips replay parsing altogether
    rx_row = base_row | dict(
        score_key="s2",
        passed=True,
        manual=False,
        mods_json='[{"acronym":"RX"}]',
        count_300=5,
        max_combo=5,
    )
    res_rx = analyse(rx_row, SIMPLE_MAP, io.BytesIO(b"not-a-valid-replay"))
    assert res_rx["score_key"] == "s2"
    assert "ur" not in res_rx

    # Unsupported beatmap mode is rejected before replay parsing
    with pytest.raises(ValueError, match="Unsupported beatmap"):
        analyse(
            base_row,
            SIMPLE_MAP.replace(b"Mode:0", b"Mode:1"),
            make_osr(b"", digest="a"),
        )

    # Failed partial attempt analyses only the first passed_objects hit objects
    partial_row = base_row | dict(
        score_key="s3",
        passed=False,
        manual=True,
        mods_json="[]",
        count_300=1,
        count_100=0,
        count_50=0,
        count_miss=1,
        max_combo=1,
        stats="{}",
    )
    partial = analyse(
        partial_row,
        SIMPLE_MAP,
        make_osr(b"1000|50|100|1,5|50|100|0,", digest="a"),
    )
    segments = json.loads(partial["segments"])
    assert sum(group["heads"] for group in segments) == 2
    assert partial["tap_misses"] == 1 and partial["aim_misses"] == 0
    assert partial["misses_late_q"] == 1
    assert partial["ur"] is None
    assert partial["full_combo"] is False

    # Negative/null judgement fields are clamped instead of crashing rosu
    judgement_row = base_row | dict(
        score_key="s4",
        passed=True,
        manual=False,
        mods_json="[]",
        count_300=-1,
        count_100=0,
        count_50=0,
        count_miss=-2,
        max_combo=None,
        stats='{"combo_break": null, "large_tick_hit": null}',
        count_slider_tick_miss=None,
    )
    judgement = analyse(judgement_row, SIMPLE_MAP, io.BytesIO(b""))
    assert judgement["full_combo"] is False
    assert judgement["sliderbreaks"] == 0
    assert judgement["rosu_total_pp"] >= 0


def test_backfill_persists_valid_and_continues_past_corrupt_replays(tmp_path, capsys):
    db = connect(tmp_path / "activity.db")
    osu_hash = "1" * 64
    good_rep = "2" * 64
    bad_rep = "3" * 64
    for digest, content in [
        (osu_hash, SIMPLE_MAP),
        (
            good_rep,
            make_osr(
                b"1000|50|100|1,5|50|100|0,495|150|100|2,5|150|100|0,"
                b"995|250|100|1,5|250|100|0,495|350|100|2,",
                digest="deadbeef",
            ).getvalue(),
        ),
        (bad_rep, b"corrupted"),
    ]:
        target = asset(tmp_path, digest)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content)

    save(
        db,
        "beatmaps",
        dict(
            md5_hash="deadbeef",
            beatmap_id=10,
            artist="A",
            title="T",
            creator="C",
            version="V",
            sr_nomod=3.0,
            bpm=120.0,
            cs=5.0,
            ar=5.0,
            od=5.0,
            osu_file_hash=osu_hash,
            available=1,
        ),
    )
    common = dict(
        md5_hash="deadbeef",
        user_id=1,
        passed=1,
        rank="S",
        accuracy=1.0,
        max_combo=5,
        total_score=100000,
        count_300=5,
        count_100=0,
        count_50=0,
        count_miss=0,
        count_slider_tick_miss=0,
        count_slider_end_miss=0,
        mods_json="[]",
        effective_rate=1.0,
        effective_cs=5.0,
        effective_ar=5.0,
        legacy=0,
        stats="{}",
        maximum="{}",
        manual=1,
    )
    save(
        db,
        "scores",
        common | dict(score_key="bad", played_at="2026-01-02", replay_file_hash=bad_rep),
    )
    save(
        db,
        "scores",
        common | dict(score_key="good", played_at="2026-01-01", replay_file_hash=good_rep),
    )

    backfill(db, tmp_path)
    err = capsys.readouterr().err
    assert "Replay bad:" in err
    rows = db.execute("SELECT score_key, ur, mean_error_ms FROM replay_analysis").fetchall()
    assert len(rows) == 1
    assert rows[0]["score_key"] == "good"
    assert rows[0]["ur"] == pytest.approx(0.0)
    assert rows[0]["mean_error_ms"] == pytest.approx(0.0)
