import argparse
import json

import pytest

from osu_coach.__main__ import collect, positive
from osu_coach.coach import da, groups, mods_text, report, suggest
from osu_coach.store import connect, save


def _seed_beatmap(db, md5, bid, sr=5.5, bpm=180.0, cs=4.0, available=1, last_played=None):
    save(
        db,
        "beatmaps",
        dict(
            md5_hash=md5,
            beatmap_id=bid,
            beatmapset_id=bid,
            artist="Artist",
            title=f"Song {bid}",
            creator="Mapper",
            version="Insane",
            sr_nomod=sr,
            bpm=bpm,
            cs=cs,
            ar=9.0,
            od=8.0,
            length_s=120.0,
            osu_file_hash="a" * 64,
            available=available,
            last_played=last_played,
        ),
    )


def test_da_mods_text_and_groups_handle_nulls():
    assert da({"mods_json": None}) is False
    assert da({"mods_json": '[{"acronym":"DA","settings":null}]'}) is False
    assert da({"mods_json": '[{"acronym":"DA","settings":{"circle_size":3.5}}]'}) is True

    assert mods_text({"mods_json": None}) == "NM"
    assert mods_text({"mods_json": "[]"}) == "NM"
    assert (
        mods_text(
            {
                "mods_json": json.dumps(
                    [
                        {"acronym": "HD", "settings": None},
                        {"acronym": "DT", "settings": {"speed_change": 1.35}},
                    ]
                )
            }
        )
        == "HD DT speed_change=1.35"
    )

    bucketed = groups([{"v": None}, {"v": 179.9}, {"v": 180.0}, {"v": 199.9}], "v", 20)
    assert [(k, len(v)) for k, v in bucketed] == [(160, 1), (180, 2)]


def test_report_detail_and_session_edge_cases(tmp_path):
    db = connect(tmp_path / "activity.db")
    _seed_beatmap(db, "m1", 101, sr=5.5, bpm=180.0, cs=4.0)
    _seed_beatmap(db, "m2", 102, sr=6.2, bpm=200.0, cs=4.2)

    # Empty database reports cleanly without crashing
    empty_out = report(db, None, "2026-01-01", [101], detail=True)
    assert "No completed attempts in retained logs." in empty_out
    assert "No manual replays with measured timing." in empty_out

    # Seed session & attempts + measured scores (including 0-head segment & null csr_gap_pp)
    save(db, "sessions", dict(session_id="s1", start_ts="2026-01-01 00:00:00"))
    save(
        db,
        "play_attempts",
        dict(
            id=1,
            session_id="s1",
            beatmap_label="Artist - Song 101 (Mapper) [Insane]",
            start_ts="2026-01-01 00:01:00",
            end_ts="2026-01-01 00:02:00",
            duration_s=60.0,
            outcome="results",
            retry_chain_index=0,
        ),
    )
    save(
        db,
        "scores",
        dict(
            score_key="p1",
            md5_hash="m1",
            user_id=1,
            played_at="2026-01-01 00:02:00",
            passed=1,
            rank="A",
            accuracy=0.975,
            max_combo=200,
            total_score=500000,
            count_300=190,
            count_100=8,
            count_50=0,
            count_miss=2,
            count_slider_tick_miss=0,
            count_slider_end_miss=0,
            mods_json="[]",
            effective_rate=1.0,
            effective_cs=4.0,
            effective_ar=9.0,
            legacy=0,
            stats="{}",
            maximum="{}",
            manual=1,
        ),
    )
    save(
        db,
        "replay_analysis",
        dict(
            score_key="p1",
            ur=92.5,
            mean_error_ms=-3.2,
            early_count=120,
            late_count=78,
            aim_misses=2,
            tap_misses=0,
            sliderbreaks=0,
            mean_aim_miss_px=42.0,
            undershoot_misses=1,
            overshoot_misses=1,
            misses_early_q=0,
            misses_mid_q=1,
            misses_late_q=1,
            rosu_total_pp=210.0,
            rosu_if_fc_pp=245.0,
            rosu_csr_gap_pp=35.0,
            effective_bpm=180.0,
            effective_sr=5.5,
            full_combo=0,
            segments=json.dumps(
                [
                    {"heads": 50, "misses": 0, "ur": 85.0},
                    {"heads": 100, "misses": 1, "ur": 90.0},
                    {"heads": 50, "misses": 1, "ur": 102.0},
                ]
            ),
        ),
    )
    # Second score with 0-head segments & null gap should not cause ZeroDivisionError or TypeError
    save(
        db,
        "scores",
        dict(
            score_key="p2",
            md5_hash="m2",
            user_id=1,
            played_at="2026-01-01 00:05:00",
            passed=1,
            rank="S",
            accuracy=0.99,
            max_combo=100,
            total_score=600000,
            count_300=99,
            count_100=1,
            count_50=0,
            count_miss=0,
            count_slider_tick_miss=0,
            count_slider_end_miss=0,
            mods_json='[{"acronym":"DA","settings":{"circle_size":3.0}}]',
            effective_rate=1.0,
            effective_cs=3.0,
            effective_ar=9.0,
            legacy=0,
            stats="{}",
            maximum="{}",
            manual=1,
        ),
    )
    save(
        db,
        "replay_analysis",
        dict(
            score_key="p2",
            ur=80.0,
            mean_error_ms=1.0,
            aim_misses=0,
            tap_misses=0,
            rosu_total_pp=250.0,
            rosu_if_fc_pp=250.0,
            rosu_csr_gap_pp=None,
            effective_bpm=200.0,
            effective_sr=6.2,
            full_combo=1,
            segments=json.dumps(
                [
                    {"heads": 0, "misses": 0, "ur": None},
                    {"heads": 0, "misses": 0, "ur": None},
                    {"heads": 0, "misses": 0, "ur": None},
                ]
            ),
        ),
    )

    detail_out = report(db, 1, "2026-01-01", [101], detail=True)
    assert "## Speed" in detail_out
    assert "## Aim" in detail_out
    assert "## Stamina" in detail_out
    assert "Fastest pass at 95% accuracy or better: 200 BPM." in detail_out
    assert "Practise landing jumps before tapping: 2 estimated aim misses versus 0 tapping misses." in detail_out
    # Single normal-CS play on rotation isn't duplicated as "first -> latest, X -> X"
    assert "latest, 97.50%, 2 misses" in detail_out
    assert "first → latest" not in detail_out

    # Session summary mode
    session_out = report(db, 1, "2026-01-01", [101], detail=False, session="s1")
    assert "## Maps and saved scores" in session_out
    assert "## Speed" not in session_out


def test_suggest_modes_aim_plan_and_validation(tmp_path):
    db = connect(tmp_path / "activity.db")
    _seed_beatmap(db, "m0", 10, sr=5.0, bpm=180.0, cs=3.0)
    _seed_beatmap(db, "m1", 11, sr=5.1, bpm=180.0, cs=4.5)
    _seed_beatmap(db, "m2", 12, sr=5.0, bpm=130.0, cs=4.0)

    with pytest.raises(ValueError, match="Unsupported mode"):
        suggest(db, None, [], 5, "unknown")
    assert suggest(db, None, [], 0, "all") == []
    with pytest.raises(ValueError, match="No analysed manual passes"):
        suggest(db, None, [], 5, "all")

    save(
        db,
        "scores",
        dict(
            score_key="s0",
            md5_hash="m0",
            user_id=1,
            played_at="2026-01-01",
            passed=1,
            manual=1,
            count_miss=1,
            effective_cs=3.0,
        ),
    )
    save(
        db,
        "replay_analysis",
        dict(score_key="s0", effective_bpm=195.0, rosu_csr_gap_pp=40.0),
    )
    # Row with missing effective_cs should not break median calculation
    save(
        db,
        "scores",
        dict(
            score_key="s_incomplete",
            md5_hash="m0",
            user_id=1,
            played_at="2026-01-02",
            passed=1,
            manual=1,
            count_miss=0,
            effective_cs=None,
        ),
    )
    save(db, "replay_analysis", dict(score_key="s_incomplete", effective_bpm=195.0))

    aim_recs = suggest(db, 1, [], 5, "aim")
    by_key = dict(aim_recs)
    assert "DA CS 3.5 → normal CS" in by_key["m1"]

    speed_recs = suggest(db, 1, [], 5, "speed")
    assert "HDNC normal CS, 1.35x → 1.45x → 1.5x" in dict(speed_recs)["m2"]

    choke_recs = suggest(db, 1, [], 5, "choke")
    assert [k for k, _ in choke_recs] == ["m0"]
    assert "FC gap 40 pp" in choke_recs[0][1]

    hybrid_recs = suggest(db, 1, [11], 5, "hybrid")
    assert hybrid_recs[0][0] == "m1"
    assert "rotation:" in hybrid_recs[0][1]


def test_cli_positive_and_collect_profile_snapshot(tmp_path, monkeypatch):
    assert positive("7") == 7
    for bad in ("0", "-3", "abc"):
        with pytest.raises((argparse.ArgumentTypeError, ValueError)):
            positive(bad)

    db = connect(tmp_path / "activity.db")
    _seed_beatmap(db, "m0", 1)
    save(
        db,
        "scores",
        dict(score_key="s1", md5_hash="m0", user_id=42, accuracy=0.96, played_at="2026-01-01"),
    )
    monkeypatch.setattr("osu_coach.__main__.ingest_realm", lambda db, data: None)
    monkeypatch.setattr("osu_coach.__main__.backfill", lambda db, data: None)
    collect(db, tmp_path, 42)
    snap = db.execute("SELECT user_id, accuracy, play_count FROM profile_snapshots").fetchone()
    assert tuple(snap) == (42, pytest.approx(0.96), 1)
