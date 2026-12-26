import sqlite3
from pathlib import Path

ANALYSIS_FIELDS = {
    "REAL": """drain_time_s wasted_tap_pct k1_share osr_gallop_ratio actual_cursor_px
        optimal_cursor_px cursor_path_ratio wasted_cursor_px mean_jump_perp_px
        mean_circle_dwell_ms window_ur_std late_early_ur_ratio""",
    "INTEGER": """required_taps active_taps wasted_taps k1_taps k2_taps doubletap_count
        mash_burst_count mash_tap_count isolated_misses cascade_misses edge_graze_misses
        aim_left_early_misses tap_early_misses spatial_misses""",
    "TEXT": "mash_events",
}

SCHEMA = """
PRAGMA journal_mode=WAL;
PRAGMA foreign_keys=ON;
CREATE TABLE IF NOT EXISTS sessions(session_id TEXT PRIMARY KEY,start_ts TEXT,end_ts TEXT,version TEXT);
CREATE TABLE IF NOT EXISTS ingest_state(session_id TEXT PRIMARY KEY REFERENCES sessions ON DELETE CASCADE, inode INTEGER, offset INTEGER, state TEXT);
CREATE TABLE IF NOT EXISTS events(id INTEGER PRIMARY KEY,session_id TEXT REFERENCES sessions ON DELETE CASCADE,ts TEXT,kind TEXT,beatmap_label TEXT,token TEXT,score_id INTEGER);
CREATE TABLE IF NOT EXISTS play_attempts(id INTEGER PRIMARY KEY,session_id TEXT REFERENCES sessions ON DELETE CASCADE,beatmap_label TEXT,start_ts TEXT,end_ts TEXT,duration_s REAL,outcome TEXT,retry_chain_index INTEGER,score_token TEXT,online_score_id INTEGER);
CREATE TABLE IF NOT EXISTS beatmaps(md5_hash TEXT PRIMARY KEY,beatmap_id INTEGER,beatmapset_id INTEGER,artist TEXT,title TEXT,version TEXT,creator TEXT,sr_nomod REAL,bpm REAL,cs REAL,ar REAL,od REAL,length_s REAL,osu_file_hash TEXT,available INTEGER,last_played TEXT,
 label TEXT GENERATED ALWAYS AS (artist || ' - ' || title || ' (' || creator || ') [' || version || ']') VIRTUAL);
CREATE TABLE IF NOT EXISTS scores(score_key TEXT PRIMARY KEY,md5_hash TEXT,user_id INTEGER,played_at TEXT,passed INTEGER,rank TEXT,accuracy REAL,max_combo INTEGER,total_score INTEGER,count_300 INTEGER,count_100 INTEGER,count_50 INTEGER,count_miss INTEGER,count_slider_tick_miss INTEGER,count_slider_end_miss INTEGER,mods_json TEXT,effective_rate REAL,effective_cs REAL,effective_ar REAL,replay_file_hash TEXT,online_id INTEGER,is_submitted INTEGER,legacy INTEGER,stats TEXT,maximum TEXT,manual INTEGER);
CREATE TABLE IF NOT EXISTS replay_analysis(score_key TEXT PRIMARY KEY REFERENCES scores ON DELETE CASCADE,ur REAL,mean_error_ms REAL,early_count INTEGER,late_count INTEGER,aim_misses INTEGER,tap_misses INTEGER,sliderbreaks INTEGER,mean_aim_miss_px REAL,undershoot_misses INTEGER,overshoot_misses INTEGER,misses_early_q INTEGER,misses_mid_q INTEGER,misses_late_q INTEGER,rosu_total_pp REAL,rosu_aim_pp REAL,rosu_speed_pp REAL,rosu_acc_pp REAL,rosu_if_fc_pp REAL,rosu_csr_gap_pp REAL,effective_bpm REAL,effective_sr REAL,full_combo INTEGER,segments TEXT);
CREATE TABLE IF NOT EXISTS profile_snapshots(captured_at TEXT,user_id INTEGER,global_rank INTEGER,pp REAL,accuracy REAL,play_count INTEGER,PRIMARY KEY(captured_at,user_id));
CREATE TABLE IF NOT EXISTS miss_events(
    score_key TEXT REFERENCES replay_analysis ON DELETE CASCADE, object_index INTEGER,
    map_time_ms REAL, real_time_s REAL, drain_pct REAL, object_kind TEXT,
    spacing_px REAL, turn_angle_deg REAL, pattern_kind TEXT, min_cursor_d_px REAL,
    min_cursor_dt_ms REAL, tap_dt_ms REAL, tap_d_px REAL, cause TEXT, direction TEXT,
    cascade_id INTEGER, cascade_len INTEGER, PRIMARY KEY(score_key,object_index));
CREATE TABLE IF NOT EXISTS drill_attempts(
    ts INTEGER, drill_id TEXT, md5 TEXT NOT NULL, speed REAL NOT NULL, misses INTEGER NOT NULL,
    aim_left_early INTEGER NOT NULL, tap_early INTEGER NOT NULL, gallop_events INTEGER NOT NULL,
    doubletap_events INTEGER NOT NULL, result TEXT NOT NULL, PRIMARY KEY(ts,drill_id));
CREATE INDEX IF NOT EXISTS played ON scores(played_at);
CREATE INDEX IF NOT EXISTS attempts ON play_attempts(start_ts);
CREATE TABLE IF NOT EXISTS sensor_analysis(
    attempt_id INTEGER REFERENCES play_attempts ON DELETE CASCADE,
    log_offset INTEGER, clock TEXT, PRIMARY KEY(attempt_id,log_offset));
CREATE TABLE IF NOT EXISTS audio_telemetry(
    attempt_id INTEGER, log_offset INTEGER, tap_count INTEGER, gallop REAL,
    creep REAL, longest_gap REAL, gaps TEXT, PRIMARY KEY(attempt_id,log_offset),
    FOREIGN KEY(attempt_id,log_offset) REFERENCES sensor_analysis ON DELETE CASCADE);
CREATE TABLE IF NOT EXISTS cam_telemetry(
    attempt_id INTEGER, log_offset INTEGER, poses TEXT, drift REAL, regrips TEXT,
    area REAL, wrist_variance REAL, finger_variance REAL, wrist_shift REAL, tap_hand TEXT,
    PRIMARY KEY(attempt_id,log_offset),
    FOREIGN KEY(attempt_id,log_offset) REFERENCES sensor_analysis ON DELETE CASCADE);
"""


def connect(path: Path):
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path, timeout=30)
    db.row_factory = sqlite3.Row
    db.executescript(SCHEMA)
    with db:
        db.execute("BEGIN IMMEDIATE")
        existing = {r["name"] for r in db.execute("PRAGMA table_info(replay_analysis)")}
        for kind, fields in ANALYSIS_FIELDS.items():
            for name in fields.split():
                if name not in existing:
                    db.execute(f"ALTER TABLE replay_analysis ADD COLUMN {name} {kind}")
    return db


def save(db, table, row):
    columns = ",".join(row)
    placeholders = ",".join("?" for _ in row)
    updates = ",".join(f"{key}=excluded.{key}" for key in row)
    db.execute(
        f"INSERT INTO {table} ({columns}) VALUES ({placeholders}) ON CONFLICT DO UPDATE SET {updates}",
        tuple(row.values()),
    )
