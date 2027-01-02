import json
import os
import re
from datetime import datetime

MAP = "Game-wide working beatmap updated to "
SUBMISSION = re.compile(r"\(token:(\d+)(?: id:(\d+))?\)")


def ingest_logs(db, folder):
    submitted = False
    for path in sorted(folder.glob("*.runtime.log")):
        session = path.name
        saved = db.execute(
            "SELECT * FROM ingest_state WHERE session_id=?", (session,)
        ).fetchone()
        with path.open("rb") as stream, db:
            stat = os.fstat(stream.fileno())
            if (
                saved
                and saved["inode"] == stat.st_ino
                and stat.st_size >= saved["offset"]
            ):
                if stat.st_size == saved["offset"]:
                    continue
                stream.seek(saved["offset"])
                state = json.loads(saved["state"])
            else:
                db.execute("DELETE FROM sessions WHERE session_id=?", (session,))
                db.execute("INSERT INTO sessions(session_id) VALUES (?)", (session,))
                state = {
                    "label": None,
                    "in_player": False,
                    "previous": None,
                    "chain": 0,
                    "active": None,
                    "last": None,
                }
            while True:
                offset = stream.tell()
                raw = stream.readline()
                if not raw.endswith(b"\n"):
                    break
                line = raw.decode("utf-8", errors="replace").strip()
                if line.startswith("Running osu "):
                    parts = line.split()
                    if len(parts) >= 3:
                        db.execute(
                            "UPDATE sessions SET version=? WHERE session_id=?",
                            (parts[2], session),
                        )
                if not re.match(r"\d{4}-\d\d-\d\d \d\d:\d\d:\d\d ", line):
                    continue
                ts = line[:19]
                state.setdefault("start", ts)
                state["end"] = ts
                if event(db, session, state, ts, line):
                    submitted = True
                if state["active"] and "StartGameplayClock" in line:
                    db.execute(
                        "INSERT INTO sensor_analysis(attempt_id,log_offset) VALUES (?,?)",
                        (state["active"], offset),
                    )
            db.execute(
                "UPDATE sessions SET start_ts=?,end_ts=? WHERE session_id=?",
                (state.get("start"), state.get("end"), session),
            )
            db.execute(
                "INSERT OR REPLACE INTO ingest_state VALUES (?,?,?,?)",
                (session, stat.st_ino, offset, json.dumps(state)),
            )
    return submitted


def event(db, session, s, ts, line):
    token = score = None
    if MAP in line:
        s["label"] = line.partition(MAP)[2]
        if s["label"] != s["previous"]:
            s["previous"] = None
        kind = "beatmap_select"
    elif "UserModSelectOverlay" in line:
        kind = "mod_overlay"
    elif "entered SoloPlayer" in line:
        if s["active"]:
            end = s.pop("stop", ts)
            duration = max(
                0.0,
                (
                    datetime.fromisoformat(end) - datetime.fromisoformat(s["start_play"])
                ).total_seconds(),
            )
            db.execute(
                "UPDATE play_attempts SET end_ts=?,duration_s=?,outcome='quit' WHERE id=?",
                (end, duration, s["active"]),
            )
        else:
            s.pop("stop", None)
        s["in_player"] = True
        s.pop("stop", None)
        s["active"] = None
        return
    elif "StartGameplayClock" in line and s["in_player"]:
        if s["active"]:
            s.pop("stop", None)
            return
        kind = "play_start"
        repeated = s["label"] and s["label"] == s["previous"]
        s["chain"] = s["chain"] + 1 if repeated else 0
        if repeated:
            db.execute(
                "UPDATE play_attempts SET outcome='retry' WHERE id=? AND outcome='quit'",
                (s["last"],),
            )
        s["previous"] = s["label"]
        s["start_play"] = ts
        s["active"] = s["last"] = db.execute(
            "INSERT INTO play_attempts(session_id,beatmap_label,start_ts,retry_chain_index) VALUES (?,?,?,?)",
            (session, s["label"], ts, s["chain"]),
        ).lastrowid
    elif "StopGameplayClock" in line and s["active"]:
        kind = "play_stop"
        s["stop"] = ts
    elif "entered SoloResultsScreen" in line or "exit from SoloPlayer" in line:
        results = "entered SoloResultsScreen" in line
        s["in_player"] = False
        if not s["active"]:
            return
        kind = "results_screen" if results else "play_stop"
        end = s.pop("stop", ts)
        duration = max(
            0.0,
            (
                datetime.fromisoformat(end) - datetime.fromisoformat(s["start_play"])
            ).total_seconds(),
        )
        db.execute(
            "UPDATE play_attempts SET end_ts=?,duration_s=?,outcome=? WHERE id=?",
            (end, duration, "results" if results else "quit", s["active"]),
        )
        s["active"] = None
        if results:
            s["previous"] = None
    elif (
        "Beginning score submission" in line or "Score submission completed!" in line
    ) and (match := SUBMISSION.search(line)):
        token, score = match.groups()
        kind = "score_submit" if score else "submission_start"
        if score:
            updated = db.execute(
                "UPDATE play_attempts SET online_score_id=? WHERE session_id=? AND score_token=?",
                (score, session, token),
            )
            if not updated.rowcount:
                db.execute(
                    "UPDATE play_attempts SET online_score_id=?,score_token=? WHERE id=? AND score_token IS NULL",
                    (score, token, s["last"]),
                )
        else:
            db.execute(
                "UPDATE play_attempts SET score_token=? WHERE id=?", (token, s["last"])
            )
    else:
        return
    db.execute(
        "INSERT INTO events(session_id,ts,kind,beatmap_label,token,score_id) VALUES (?,?,?,?,?,?)",
        (session, ts, kind, s["label"], token, score),
    )
    return kind == "score_submit"
