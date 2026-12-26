import json
import re
import tempfile
from collections import Counter, defaultdict
from itertools import groupby, pairwise, zip_longest
from pathlib import Path

import rosu_pp_py as rosu

from .forensics import JUMP_PX, STREAM_MS, chart
from .realm import asset

AIM = "aim_left_early"
STREAM = "stream_gallop"
START = {AIM: 1.35, STREAM: 1.30}
TARGET = 1.50
WINDOW_MS = 20_000
MARGIN_MS = 1_500
MIN_MISSES = 3
MIN_STREAM = 6
EXCLUDED = re.compile(
    r"\b(?:tech(?:nical)?|double[s]?(?:[ _-]*spam)?|doubletap|doubletime[ -]spam)\b",
    re.I,
)
RESULTS = {"step_up", "repeat", "step_down", "cleared"}
COUNTERS = (
    "misses",
    "aim_left_early",
    "tap_early",
    "gallop_events",
    "doubletap_events",
)


def candidates(db, user):
    rows = db.execute(
        """SELECT b.md5_hash,b.title,b.version,b.osu_file_hash,m.map_time_ms,m.pattern_kind,
                  m.spacing_px,m.cause,m.score_key,m.object_index,a.mash_events
           FROM miss_events m JOIN replay_analysis a USING(score_key)
           JOIN scores s USING(score_key) JOIN beatmaps b USING(md5_hash)
           WHERE b.available AND b.ar>=9 AND b.cs BETWEEN 3 AND 4 AND s.manual
             AND (? IS NULL OR s.user_id=?) AND m.pattern_kind IN ('sharp_angle','stream_burst')
           ORDER BY b.md5_hash,m.score_key,m.map_time_ms""",
        (user, user),
    )
    events = defaultdict(list)
    for _, play in groupby(rows, lambda r: r["score_key"]):
        bursts = None
        for r in play:
            if r["pattern_kind"] == "sharp_angle":
                if (
                    r["cause"] not in (AIM, "edge_graze_bullshit")
                    or r["spacing_px"] < JUMP_PX
                ):
                    continue
                focus = AIM
            else:
                if bursts is None:
                    bursts = json.loads(r["mash_events"])
                if r["cause"] != "tap_timing_notelock" and not any(
                    a <= r["map_time_ms"] <= b for a, b, _ in bursts
                ):
                    continue
                focus = STREAM
            events[focus, r["md5_hash"]].append(r)
    for (focus, _), group in events.items():
        group.sort(key=lambda r: r["map_time_ms"])
        left = 0
        notes, plays = Counter(), Counter()
        for right, row in enumerate(group):
            notes[row["object_index"]] += 1
            plays[row["score_key"]] += 1
            while (
                row["map_time_ms"] - group[left]["map_time_ms"]
                > WINDOW_MS - 2 * MARGIN_MS
            ):
                for counts, field in ((notes, "object_index"), (plays, "score_key")):
                    key = group[left][field]
                    counts[key] -= 1
                    if not counts[key]:
                        del counts[key]
                left += 1
            if len(notes) < MIN_MISSES:
                continue
            center = round((group[left]["map_time_ms"] + row["map_time_ms"]) / 2)
            yield (
                (len(plays), len(notes), right - left + 1),
                focus,
                row,
                max(0, center - WINDOW_MS // 2),
            )


def section_start(data, row, start, focus):
    raw = asset(data, row["osu_file_hash"]).read_bytes()
    tags = next((line for line in raw.splitlines() if line.startswith(b"Tags:")), b"")
    if EXCLUDED.search(f"{row['title']} {row['version']} {tags.decode('utf-8')}"):
        return None
    beatmap = rosu.Beatmap(bytes=raw)
    if beatmap.mode != rosu.GameMode.Osu:
        return None
    objects, _ = chart(raw, False, None, beatmap.slider_multiplier)
    window = rosu.BeatmapAttributesBuilder(od=beatmap.od).build().od_meh_hit_window
    last_judgement = int(objects[-1].end + window) + 1
    start = min(start, last_judgement - WINDOW_MS)
    if start < 0:
        return None
    if focus == AIM:
        return start
    run = 1
    for a, b in pairwise(
        obj for obj in objects if start <= obj.time < start + WINDOW_MS
    ):
        run = run + 1 if b.time - a.time <= STREAM_MS * TARGET else 1
        if run >= MIN_STREAM:
            return start
    return None


def generate(db, data, user, count, out):
    ranked = sorted(candidates(db, user), key=lambda x: x[0], reverse=True)
    groups = {AIM: [], STREAM: []}
    seen = set()
    for _, focus, row, start in ranked:
        key = row["md5_hash"]
        if row["title"] in seen or len(groups[focus]) >= count:
            continue
        start = section_start(data, row, start, focus)
        if start is None:
            continue
        seen.add(row["title"])
        groups[focus].append(
            dict(
                id=f"{key}-{start}-{focus}",
                md5=key,
                title=row["title"],
                diff=row["version"],
                focus=focus,
                start_ms=start,
                end_ms=start + WINDOW_MS,
                mods=["HD"],
                start_speed=START[focus],
                target_speed=TARGET,
                step=0.05,
                pass_max_misses=1,
                drop_min_misses=4,
            )
        )
    drills = [d for pair in zip_longest(*groups.values()) for d in pair if d][:count]
    if not drills:
        raise ValueError(
            "No matching drill sections. Run osu-coach ingest after playing standard maps."
        )
    out.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=out.parent) as folder:
        tmp = Path(folder) / "queue"
        tmp.write_text(
            json.dumps(dict(version=1, voice_callouts=True, drills=drills), indent=2)
        )
        tmp.replace(out)
    return len(drills)


def valid(row):
    return (
        isinstance(row, dict)
        and isinstance(row.get("drill_id"), str)
        and row["drill_id"]
        and isinstance(row.get("md5"), str)
        and re.fullmatch("[a-f0-9]{32}", row["md5"])
        and type(row.get("speed")) in (int, float)
        and 1 <= row["speed"] <= TARGET
        and isinstance(row.get("result"), str)
        and row["result"] in RESULTS
        and all(
            type(row.get(k)) is int and 0 <= row[k] < 2**63 for k in ("ts", *COUNTERS)
        )
    )


def ingest_drills(db, path, offset=0):
    with path.open("rb") as stream, db:
        if stream.seek(0, 2) >= offset:
            stream.seek(offset)
        else:
            stream.seek(0)
        while True:
            offset = stream.tell()
            line = stream.readline()
            if not line.endswith(b"\n"):
                return offset
            row = json.loads(line)
            if not valid(row):
                raise ValueError(f"Invalid drill attempt at byte {offset} in {path}")
            db.execute(
                """INSERT INTO drill_attempts VALUES(:ts,:drill_id,:md5,:speed,:misses,:aim_left_early,
                :tap_early,:gallop_events,:doubletap_events,:result) ON CONFLICT(ts,drill_id) DO NOTHING""",
                row,
            )


def progression(db, since):
    rows = db.execute(
        """SELECT d.*,b.label FROM drill_attempts d LEFT JOIN beatmaps b ON b.md5_hash=d.md5
           WHERE ts>=unixepoch(?)*1000 ORDER BY drill_id,ts""",
        (since,),
    )
    lines = []
    for key, attempts in groupby(rows, lambda r: r["drill_id"]):
        group = list(attempts)
        first, last = group[0], group[-1]
        lines.append(
            f"- {last['label'] or key}: {len(group)} attempts · {first['speed']:.2f}x → {last['speed']:.2f}x · "
            f"{last['misses']} misses · {last['result'].replace('_', ' ')}"
        )
    return ["## Drill progress", "", *lines, ""] if lines else []
