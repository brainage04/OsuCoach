import json
import sqlite3

import pytest

from osu_coach.replay import analyse, backfill
from osu_coach.store import SCHEMA, connect, save
from osu_coach.realm import asset
from osu_coach.coach import report
from test_coach import RAW, replay


def inputs(notes, frames, misses=0, mods=(), events=""):
    raw = RAW.split(b"[HitObjects]")[0] + f"[Events]\n{events}\n[HitObjects]\n".encode()
    for t, x in notes:
        raw += (
            f"{x},100,{t},1,0\n" if isinstance(x, int) else f"256,192,{t},8,0,{x}\n"
        ).encode()
    parts = []
    last = 0
    for t, x, y, key in sorted(frames):
        parts.append(f"{t - last}|{x}|{y}|{key},")
        last = t
        if key:
            parts.append(f"1|{x}|{y}|0,")
            last += 1
    row = dict(
        score_key="a",
        md5_hash="a",
        bpm=120,
        mods_json=json.dumps(mods),
        legacy=False,
        passed=True,
        manual=True,
        count_300=len(notes) - misses,
        count_100=0,
        count_50=0,
        count_miss=misses,
        max_combo=1,
        stats="{}",
        count_slider_tick_miss=0,
    )
    return row, raw, replay("".join(parts).encode())


def play(*args, **kwargs):
    result = analyse(*inputs(*args, **kwargs))
    assert "drain_time_s" in result
    return result


@pytest.mark.parametrize("noise", [False, True])
def test_drain_excludes_intro_break_gap_spinner_and_outro(noise):
    notes = [
        (1000, 50),
        (1500, 150),
        (7000, 250),
        (7500, 350),
        (7700, "8100"),
        (8300, 50),
        (8800, 150),
        (11000, 50),
        (11500, 150),
        (12500, 50),
        (13000, 150),
    ]
    frames = [(t, x, 100, 1) for t, x in notes if isinstance(x, int)]
    if noise:
        for start in [500, 1700, 7700, 9300, 11700, 13010]:
            frames.extend(
                (start + i * 20, i % 2 * 500, 300, i % 2 + 1) for i in range(10)
            )
    result = play(notes, frames, events="2,1600,6600\n2,11700,12200")
    assert result["drain_time_s"] == pytest.approx(3.4)
    assert result["active_taps"] == result["required_taps"] == 10
    assert result["wasted_taps"] == result["mash_burst_count"] == 0
    assert result["actual_cursor_px"] == result["optimal_cursor_px"] == 500
    assert result["cursor_path_ratio"] == 1


@pytest.mark.parametrize(
    "delta,x,y,cause,direction",
    [
        (40, 265, 100, "aim_left_early", None),
        (-40, 135, 100, "tap_early", None),
        (0, 160, 100, "edge_graze_bullshit", "undershoot"),
        (0, 159, 100, "spatial_undershoot", "undershoot"),
        (0, 245, 100, "spatial_overshoot", "overshoot"),
        (0, 200, 150, "spatial_lateral", "lateral"),
        (None, 200, 100, "no_tap_nearby", None),
    ],
)
def test_causes(delta, x, y, cause, direction):
    frames = [(1000, 50, 100, 1), (1400, x, y, 0), (1600, x, y, 0), (2000, 350, 100, 1)]
    if delta:
        frames.append((1500, 200, 100, 0))
    if delta is not None:
        frames.append((1500 + delta, x, y, 2))
    result = play([(1000, 50), (1500, 200), (2000, 350)], frames, 1)
    (event,) = result["miss_events"]
    assert (event["cause"], event["direction"], event["tap_dt_ms"]) == (
        cause,
        direction,
        delta,
    )
    assert event["object_index"] == 1 and event["pattern_kind"] == "wide_jump"
    assert event["drain_pct"] == 50 and result["isolated_misses"] == 1
    if delta:
        assert event["min_cursor_dt_ms"] == event["min_cursor_d_px"] == 0


def test_consumed_tap_and_cascade_with_single_hit_between_misses():
    result = play(
        [(1000, 100), (1100, 100), (1500, 300), (1900, 100)],
        [(1000, 100, 100, 1), (1500, 300, 100, 2)],
        2,
    )
    a, b = result["miss_events"]
    assert a["cause"] == "tap_timing_notelock" and a["tap_dt_ms"] == -100
    assert b["turn_angle_deg"] == 180 and b["pattern_kind"] == "sharp_angle"
    assert (
        a["cascade_id"] == b["cascade_id"]
        and a["cascade_len"] == b["cascade_len"] == result["cascade_misses"] == 2
    )


@pytest.mark.parametrize(
    "mod,radius,rate,y",
    [
        ({"acronym": "HR"}, 25.28, 1, 284),
        ({"acronym": "EZ"}, 43.2, 1, 100),
        ({"acronym": "DA", "settings": {"circle_size": 0}}, 54.4, 1, 100),
        ({"acronym": "DT"}, 32, 1.5, 100),
        ({"acronym": "HT"}, 32, 0.75, 100),
        ({"acronym": "NC", "settings": {"speed_change": 1.25}}, 32, 1.25, 100),
    ],
)
def test_mod_radius_and_real_offsets(mod, radius, rate, y):
    x = 200 - radius - 0.005
    r = play(
        [(1000, 50), (1500, 200), (2000, 350)],
        [
            (1000, 50, y, 1),
            (1300, x, y, 0),
            (1530, x, y, 2),
            (1700, x, y, 0),
            (2000, 350, y, 1),
        ],
        1,
        [mod],
    )
    (e,) = r["miss_events"]
    assert e["cause"] == "edge_graze_bullshit" and e[
        "min_cursor_d_px"
    ] == pytest.approx(radius + 0.005)
    assert e["tap_dt_ms"] == pytest.approx(30 / rate) and r[
        "drain_time_s"
    ] == pytest.approx(1 / rate)


def test_fast_clean_stream_and_extra_taps():
    times = [1000 + round(i * 60000 / 270 / 4) for i in range(18)]
    notes = [(t, 100) for t in times]
    clean = [(t, 100, 100, 1 + i % 2) for i, t in enumerate(times)]
    result = play(notes, clean)
    assert result["mash_burst_count"] == result["doubletap_count"] == 0
    assert result["k1_share"] == 0.5 and result["osr_gallop_ratio"] == pytest.approx(
        1, abs=0.02
    )
    extra = [(t + 10, 100, 100, 2 - i % 2) for i, t in enumerate(times[:-1])]
    mashed = play(notes, clean + extra)
    assert mashed["wasted_taps"] == mashed["doubletap_count"] == 17
    assert mashed["mash_burst_count"] == 1 and mashed["mash_tap_count"] == 35
    assert json.loads(mashed["mash_events"]) == [[1000, times[-1], 35]]
    assert mashed["osr_gallop_ratio"] == pytest.approx(10 / 46)


def test_path_and_dwell():
    notes = [(1000, 50), (1500, 250), (2000, 450)]
    taps = [(t, x, 100, 1) for t, x in notes]
    straight = play(notes, taps)
    assert straight["cursor_path_ratio"] == 1 and straight["mean_jump_perp_px"] == 0
    assert straight["mean_circle_dwell_ms"] == pytest.approx(320 / 3, abs=5)
    wave = play(notes, taps + [(1250, 150, 300, 0), (1750, 350, 300, 0)])
    assert wave["cursor_path_ratio"] > 1.5 and wave["mean_jump_perp_px"] > 90
    assert (
        wave["wasted_cursor_px"] > 200
        and wave["mean_circle_dwell_ms"] < straight["mean_circle_dwell_ms"]
    )


def test_rolling_ur_and_halves_ignore_idle_time():
    notes = [(1000 + i * 500 + (20000 if i >= 20 else 0), 100) for i in range(40)]
    frames = [
        (t + (10 if i < 20 else 20) * (-1 if i % 2 else 1), 100, 100, 1)
        for i, (t, _) in enumerate(notes)
    ]
    r = play(notes, frames + [(16000, 100, 100, 1)])
    assert r["late_early_ur_ratio"] == pytest.approx(2)
    assert r["window_ur_std"] > 0 and r["active_taps"] == 40


def test_slider_before_first_timing_point_uses_first_beat_length():
    row, raw, stream = inputs([(1000, 50)], [(1000, 50, 100, 1)])
    raw = raw.replace(b"0,500,4,", b"1000.25,500,4,").replace(
        b"50,100,1000,1,0", b"50,100,1000,2,0,L|190:100,2,140"
    )
    result = analyse(row, raw, stream)
    assert result.get("drain_time_s") == pytest.approx(1)


def test_jitter_does_not_turn_a_matched_stream_into_mashing():
    times = [1000, 1056, 1111, 1167]
    result = play(
        [(t, 100) for t in times], [(t, 100, 100, 1) for t in [1030, *times[1:]]]
    )
    assert result["mash_burst_count"] == 0


def test_matched_boundary_hits_do_not_cancel_extra_taps():
    notes = [(1000, 100), (1500, 200), (7000, 100), (7500, 200)]
    r = play(
        notes,
        [
            (990, 100, 100, 1),
            (1200, 300, 100, 2),
            (1510, 200, 100, 1),
            (5000, 200, 100, 1),
            (6990, 100, 100, 1),
            (7510, 200, 100, 2),
        ],
    )
    assert r["active_taps"] == 5 and r["wasted_taps"] == 1
    assert r["drain_time_s"] == 1


def test_chaotic_timing_without_extra_presses():
    notes = [(1000 + i * 120, 100) for i in range(6)]
    taps = [
        (t + shift, x, 100, 1) for (t, x), shift in zip(notes, [0, 40, -40, 40, -40, 0])
    ]
    result = play(notes, taps)
    assert result["wasted_taps"] == 0
    assert result["mash_burst_count"] == 1


def test_migrate_backfill_twice_and_delete_score(tmp_path):
    path = tmp_path / "activity.db"
    with sqlite3.connect(path) as old:
        old.executescript(SCHEMA)
        old.execute("drop table if exists miss_events")
        row, raw, stream = inputs(
            [(1000, 100), (1500, 250), (2000, 350)],
            [(1000, 100, 100, 1), (2000, 350, 100, 1)],
            1,
        )
        for digest, content in [("a" * 64, raw), ("b" * 64, stream.read())]:
            f = asset(tmp_path, digest)
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_bytes(content)
        save(
            old,
            "beatmaps",
            dict(
                md5_hash="a",
                osu_file_hash="a" * 64,
                bpm=row.pop("bpm"),
                title="Test",
                artist="Band",
                creator="Mapper",
                version="Hard",
            ),
        )
        save(
            old,
            "scores",
            dict(
                **row,
                replay_file_hash="b" * 64,
                played_at="2026-01-02",
                accuracy=0.8,
                effective_cs=5,
                effective_ar=5,
                effective_rate=1,
            ),
        )
        old.execute("insert into replay_analysis(score_key,ur) values ('a',123)")
    db = connect(path)
    assert (
        "drain_time_s" in db.execute("select * from replay_analysis").fetchone().keys()
    )
    assert db.execute("select ur from replay_analysis").fetchone()[0] == 123
    db.close()
    db = connect(path)
    backfill(db, tmp_path)
    backfill(db, tmp_path)
    assert [
        tuple(r) for r in db.execute("select object_index,cause from miss_events")
    ] == [(1, "no_tap_nearby")]
    assert "Isolated 1" in report(db, None, "2026-01-01", [], True)
    db.execute("delete from scores")
    assert db.execute("select count(*) from miss_events").fetchone()[0] == 0
