import json
from collections import Counter, defaultdict
from datetime import datetime
from statistics import fmean, median, pstdev

from .drills import progression
from .sensor_report import sensor_lines

MODES = ("speed", "aim", "hybrid", "choke", "fresh", "all")
BPM_WIDTH = 20
RECENT_PLAYS = 100
PASS_ACCURACY = 0.95
REBUILD_RATES = (1.35, 1.45, 1.5)


def da(row):
    return any(
        "circle_size" in (m.get("settings") or {})
        for m in json.loads(row["mods_json"] or "[]")
    )


def mods_text(row):
    return (
        " ".join(
            m["acronym"]
            + "".join(f" {k}={v}" for k, v in (m.get("settings") or {}).items())
            for m in json.loads(row["mods_json"] or "[]")
        )
        or "NM"
    )


def mean(rows, key):
    values = [r[key] for r in rows if r[key] is not None]
    return f"{fmean(values):.1f}" if values else "n/a"


def sample(db, user, since):
    return db.execute(
        """SELECT s.*,b.label,b.beatmap_id,b.sr_nomod,b.bpm,a.*,
          (SELECT count(*) FROM miss_events m WHERE m.score_key=s.score_key
           AND m.pattern_kind='stream_burst' AND m.cause='tap_timing_notelock') AS stream_tap_slip FROM scores s
      JOIN beatmaps b USING(md5_hash) LEFT JOIN replay_analysis a USING(score_key)
      WHERE played_at>=? AND (? IS NULL OR user_id=?) ORDER BY played_at DESC""",
        (since, user, user),
    ).fetchall()


def attempts_summary(attempts):
    if not attempts:
        return ["No completed attempts in retained logs."]
    finished = sum(a["outcome"] == "results" for a in attempts)
    chains = [a["retry_chain_index"] + 1 for a in attempts if a["outcome"] != "retry"]
    counts = Counter(
        "1" if n == 1 else "2–5" if n <= 5 else "6–19" if n < 20 else "20+"
        for n in chains
    )
    rotations = sum(
        a["session_id"] == b["session_id"] and a["beatmap_label"] != b["beatmap_label"]
        for a, b in zip(attempts, attempts[1:])
    )
    return [
        f"{finished}/{len(attempts)} reached results ({finished / len(attempts):.1%}); {len(attempts) - finished} retries or quits. {rotations} map changes between plays.",
        "Attempts per chain: "
        + ", ".join(f"{key}: {counts[key]}" for key in ("1", "2–5", "6–19", "20+"))
        + ".",
        *[
            f"- {label}: {n} retries"
            for label, n in Counter(
                a["beatmap_label"] for a in attempts if a["outcome"] == "retry"
            ).most_common(5)
        ],
    ]


def groups(rows, key, width):
    buckets = defaultdict(list)
    for r in rows:
        if r[key] is None:
            continue
        buckets[int(r[key] // width) * width].append(r)
    return sorted(buckets.items())


def forensic_lines(rows, limit=None, title=None):
    def number(value):
        return "n/a" if value is None else f"{value:.2f}"

    plays = [
        r
        for r in rows
        if r["manual"]
        and r["drain_time_s"] is not None
        and (not title or title.casefold() in r["label"].casefold())
    ]
    if not plays:
        return ["No matching manual replays with forensic data."]
    lines = ["## Replay forensics", ""]
    history = defaultdict(list)
    for r in plays:
        history[
            r["user_id"], r["md5_hash"], r["effective_rate"], r["effective_cs"]
        ].append(r)
    for r in plays[:limit]:
        stamp = datetime.fromisoformat(r["played_at"]).strftime("%d/%m/%Y %H:%M:%S")
        lines.extend(
            [
                f"### {r['label']} · {mods_text(r)} · {stamp} UTC",
                f"- Estimated misses: Aim left early {r['aim_left_early_misses']} · Tap early {r['tap_early_misses']} · stream_tap_slip {r['stream_tap_slip']} · Edge-graze BS <=8px {r['edge_graze_misses']} · True spatial {r['spatial_misses']} · Cascades {r['cascade_misses']} misses · Isolated {r['isolated_misses']}",
                f"- Active {r['drain_time_s']:.1f} s · {r['wasted_taps']}/{r['active_taps']} wasted taps ({r['wasted_tap_pct']:.1f}%) · {r['mash_burst_count']} mash bursts · {r['doubletap_count']} double taps · Gallop {number(r['osr_gallop_ratio'])}",
                f"- Path ratio {r['cursor_path_ratio']:.2f} · {r['wasted_cursor_px']:.0f} wasted px · Dwell {number(r['mean_circle_dwell_ms'])} ms",
                f"- UR {number(r['ur'])} · Rolling UR SD {number(r['window_ur_std'])} · Late/early UR {number(r['late_early_ur_ratio'])}",
            ]
        )
        group = history.pop(
            (r["user_id"], r["md5_hash"], r["effective_rate"], r["effective_cs"]), []
        )
        if len(group) > 1:
            urs = [p["ur"] for p in group if p["ur"] is not None]
            spread = number(pstdev(urs)) if len(urs) > 1 else "n/a"
            lines.append(
                f"- Same map, rate and CS: {len(group)} plays · UR SD {spread} · Misses SD {pstdev(p['count_miss'] for p in group):.2f}"
            )
        lines.append("")
    return lines


def report(db, user, since, rotation, detail, session=None):
    rows = sample(db, user, since)
    attempts = db.execute(
        """SELECT * FROM play_attempts WHERE start_ts>=? AND outcome IS NOT NULL
        AND (? IS NULL OR session_id=?) AND EXISTS(SELECT 1 FROM beatmaps WHERE label=beatmap_label) ORDER BY id""",
        (since, session, session),
    ).fetchall()
    lines = [
        f"# {'Training report' if detail else 'Session'} since {since} UTC",
        "",
        *attempts_summary(attempts),
        *sensor_lines(db, attempts, rows),
        "",
    ]
    manual = [r for r in rows if r["manual"]]
    normal = [r for r in manual if not da(r)]
    if manual:
        lines.append(
            f"Normal CS (no DA size override): {len(normal)}/{len(manual)} manual scores ({len(normal) / len(manual):.1%}). DA CS: {len(manual) - len(normal)}."
        )
    if not detail:
        lines += ["", "## Maps and saved scores", ""]
        played = Counter(a["beatmap_label"] for a in attempts)
        for label, n in played.items():
            lines.append(f"- {label}: {n} starts")
        for r in rows:
            lines.append(
                f"- {r['label']} · {mods_text(r)} · {r['accuracy']:.2%} · {r['count_miss']} misses"
            )
    if detail:
        lines.extend(progression(db, since))
        lines.extend(forensic_lines(manual))
    measured = [r for r in rows if r["manual"] and r["ur"] is not None]
    if not measured:
        return "\n".join(lines + ["No manual replays with measured timing."])
    aim = sum(r["aim_misses"] for r in measured)
    tap = sum(r["tap_misses"] for r in measured)
    lines += [
        "",
        f"{len(measured)} manual replays: mean UR {mean(measured, 'ur')}, bias {mean(measured, 'mean_error_ms')} ms (negative is early). Estimated misses: {aim} aim, {tap} tapping.",
        f"Full combos: {sum(r['full_combo'] for r in measured)}/{len(measured)}.",
        "",
        "## Largest FC gaps on passes",
        "",
    ]
    chokes = sorted(
        (
            r
            for r in measured
            if r["passed"]
            and not r["full_combo"]
            and r["count_miss"] <= 3
            and r["rosu_csr_gap_pp"] is not None
        ),
        key=lambda r: r["rosu_csr_gap_pp"],
        reverse=True,
    )
    if not chokes:
        lines.append("No non-FC passes with three misses or fewer.")
    for r in chokes[:3]:
        lines.append(
            f"- {r['label']}: {r['rosu_total_pp']:.1f} → {r['rosu_if_fc_pp']:.1f} pp (+{r['rosu_csr_gap_pp']:.1f}, {r['count_miss']} misses)"
        )
    if rotation:
        lines += ["", "## Normal-CS rotation", ""]
        for bid in rotation:
            plays = [r for r in normal if r["beatmap_id"] == bid and r["manual"]]
            if plays:
                if len(plays) == 1:
                    r = plays[0]
                    lines.append(
                        f"- {r['label']}: latest, {r['accuracy']:.2%}, {r['count_miss']} misses"
                    )
                else:
                    lines.append(
                        f"- {plays[0]['label']}: first → latest, "
                        + " → ".join(
                            f"{r['accuracy']:.2%}, {r['count_miss']} misses"
                            for r in (plays[-1], plays[0])
                        )
                    )
        if lines[-1] == "":
            lines.append("No normal-CS scores on the rotation yet.")
    if not detail:
        return "\n".join(lines)
    ceiling = max(
        (
            r["effective_bpm"]
            for r in measured
            if r["passed"] and r["accuracy"] >= PASS_ACCURACY
        ),
        default=None,
    )
    lines += [
        "",
        "## Speed",
        "",
        f"Fastest pass at {PASS_ACCURACY:.0%} accuracy or better: "
        + (f"{ceiling:.0f} BPM." if ceiling else "none."),
    ]
    for bpm, group in groups(measured, "effective_bpm", BPM_WIDTH):
        lines.append(
            f"- {bpm}–<{bpm + BPM_WIDTH} BPM: {len(group)} plays, UR {mean(group, 'ur')}, bias {mean(group, 'mean_error_ms')} ms"
        )
    lines += ["", "## Aim", ""]
    for key in ("effective_cs", "effective_ar", "effective_sr"):
        for low, group in groups(measured, key, 1):
            heads = sum(
                s["heads"]
                for r in group
                if r["segments"]
                for s in json.loads(r["segments"])
            )
            if not heads:
                continue
            misses = sum(r["aim_misses"] for r in group)
            distance = sum(
                (r["mean_aim_miss_px"] or 0) * r["aim_misses"] for r in group
            )
            lines.append(
                f"- {key[-2:].upper()} {low}–<{low + 1}: {misses}/{heads} heads ({misses / heads:.2%}), "
                + (f"{distance / misses:.1f} px" if misses else "no aim misses")
            )
    lines += ["", "## Stamina", ""]
    for i, label in enumerate(("Opening quarter", "Middle half", "Last quarter")):
        segments = [
            parsed[i]
            for r in measured
            if r["segments"]
            for parsed in (json.loads(r["segments"]),)
            if len(parsed) > i
        ]
        heads = sum(s["heads"] for s in segments)
        misses = sum(s["misses"] for s in segments)
        if heads:
            lines.append(
                f"- {label}: UR {mean(segments, 'ur')}, {misses}/{heads} misses ({misses / heads:.2%})"
            )
    lines += [
        "",
        "## Top 3 training priorities",
        "",
        f"1. Play through misses and rotate after each finish. You restarted {sum(a['outcome'] == 'retry' for a in attempts)} times in {len(attempts)} logged attempts.",
        f"2. Keep normal CS on the rotation. You used DA size on {len(manual) - len(normal)}/{len(manual)} manual scores. Compare misses on the next pass.",
        "3. "
        + (
            f"Practise landing jumps before tapping: {aim} estimated aim misses versus {tap} tapping misses."
            if aim > tap
            else f"Slow the rate until timing settles: {tap} estimated tapping misses, mean bias {mean(measured, 'mean_error_ms')} ms."
        ),
    ]
    return "\n".join(lines)


def suggest(db, user, rotation, count, mode):
    if mode not in MODES:
        raise ValueError(f"Unsupported mode: {mode}")
    if count <= 0:
        return []
    history = [r for r in sample(db, user, "") if r["manual"]]
    recent = [
        r
        for r in history
        if r["passed"]
        and r["effective_bpm"] is not None
        and r["effective_bpm"] > 0
        and r["sr_nomod"] is not None
        and r["effective_cs"] is not None
    ][:RECENT_PLAYS]
    if not recent:
        raise ValueError("No analysed manual passes for this player")
    target = median(r["sr_nomod"] for r in recent)
    bpm = median(r["effective_bpm"] for r in recent)
    size = median(r["effective_cs"] for r in recent)
    by_map = defaultdict(list)
    for r in history:
        by_map[r["md5_hash"]].append(r)
    ranked = []
    for b in db.execute(
        "SELECT * FROM beatmaps WHERE available AND sr_nomod>0 AND bpm>0 ORDER BY md5_hash"
    ):
        key = b["md5_hash"]
        plays = by_map[key]
        fresh = not plays and not b["last_played"]
        gaps = [
            r["rosu_csr_gap_pp"]
            for r in plays
            if r["passed"] and r["count_miss"] in (1, 2, 3) and r["rosu_csr_gap_pp"]
        ]
        if mode == "fresh" and not fresh or mode == "choke" and not gaps:
            continue
        rebuild = b["beatmap_id"] in rotation and mode in ("all", "hybrid")
        speed = min((1, *REBUILD_RATES), key=lambda rate: abs(rate * b["bpm"] - bpm))
        distance = abs(b["sr_nomod"] - target)
        tempo = abs(b["bpm"] * speed - bpm) / BPM_WIDTH
        cost = distance + tempo
        if mode == "speed":
            cost = distance + 2 * tempo
        if mode == "aim":
            cost = distance + abs(b["cs"] - max(size, 3.5))
        if mode == "choke":
            cost = -max(gaps)
        if plays and mode == "all" and not rebuild and not gaps:
            cost += sum(r["played_at"] > plays[0]["played_at"] for r in recent) / -len(
                recent
            )
        category = (
            "rotation"
            if rebuild
            else "choke"
            if gaps
            else "fresh"
            if fresh
            else "revisit"
        )
        last = plays[0]["played_at"] if plays else b["last_played"] or ""
        plan = (
            "HDNC normal CS, "
            + " → ".join(f"{r:g}x" for r in REBUILD_RATES if r <= speed)
            if speed > 1
            else "HD normal CS, 1x"
        )
        if mode == "aim" and b["cs"] > 4 and size < 3.5:
            plan = "DA CS 3.5 → normal CS"
        if category == "choke":
            plan = f"FC gap {max(gaps):.0f} pp, " + plan
        ranked.append(
            (
                category,
                (round(cost, 1), last, key),
                key,
                f"{b['label']} · {b['sr_nomod']:.2f}★ NM · {b['bpm']:.0f} BPM · {category}: {plan}",
            )
        )
    pools = defaultdict(list)
    for category, _, key, text in sorted(ranked, key=lambda x: x[1], reverse=True):
        pools[category].append((key, text))
    output = []
    while pools["rotation"] and len(output) < count:
        output.append(pools["rotation"].pop())
    while len(output) < count and any(pools.values()):
        for category in ("fresh", "choke", "revisit"):
            if pools[category] and len(output) < count:
                output.append(pools[category].pop())
    return output
