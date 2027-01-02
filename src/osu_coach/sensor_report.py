import json
from collections import defaultdict

CLUSTER_SECONDS = 2


def matched_score(attempt, scores):
    if attempt["online_score_id"]:
        return next(
            (s for s in scores if s["online_id"] == attempt["online_score_id"]), None
        )
    if not attempt["start_ts"] or not attempt["end_ts"]:
        return None
    candidates = [
        s
        for s in scores
        if s["played_at"] and attempt["start_ts"] <= s["played_at"][:19] <= attempt["end_ts"]
    ]
    return candidates[0] if len(candidates) == 1 else None


def correlations(row, score):
    if not score or not score["segments"]:
        return []
    elapsed, anchors = json.loads(row["clock"])
    if not anchors:
        return []
    rate = score["effective_rate"]
    if not rate or rate <= 0:
        return []
    groups = json.loads(score["segments"])
    if not any("miss_events" in group for group in groups) and score["count_miss"]:
        return []
    events = sorted(
        (ms / 1000 / rate, aim, index == 2)
        for index, group in enumerate(groups)
        for ms, aim in group.get("miss_events", [])
    )
    pairs = [
        (a, b) for a, b in zip(events, events[1:]) if b[0] - a[0] <= CLUSTER_SECONDS
    ]

    def near(t, target):
        pos = elapsed + t
        anchor = next(
            ((start, ms) for start, ms in reversed(anchors) if start <= pos), None
        )
        if not anchor:
            return False
        start, ms = anchor
        return 0 <= target - (ms / 1000 / rate + pos - start) <= CLUSTER_SECONDS

    notes = []
    if row["gaps"]:
        for _, end in json.loads(row["gaps"]):
            if any(a[2] and near(end, a[0]) for a, b in pairs):
                notes.append("possible breath hold before late miss cluster")
                break
    if row["regrips"]:
        shifts = json.loads(row["regrips"])
        hits = sum(any(aim and near(t, ms) for ms, aim, _ in events) for t in shifts)
        clusters = sum(
            any(a[1] and b[1] and near(t, a[0]) for a, b in pairs) for t in shifts
        )
        notes.append(f"{hits} before aim misses ({clusters} before clusters)")
    return notes


def sensor_lines(db, attempts, rows):
    by_map = defaultdict(list)
    for row in rows:
        if row["manual"]:
            by_map[row["label"]].append(row)
    for attempt in attempts:
        for row in db.execute(
            """SELECT * FROM sensor_analysis
            LEFT JOIN audio_telemetry USING(attempt_id,log_offset)
            LEFT JOIN cam_telemetry USING(attempt_id,log_offset)
            WHERE attempt_id=? AND clock IS NOT NULL ORDER BY log_offset""",
            (attempt["id"],),
        ):
            parts = []
            if row["gallop"] is not None:
                parts.append(f"gallop (odd/even) {row['gallop']:.2f}")
            if row["creep"] is not None:
                parts.append(f"tap RMS (late/early) {row['creep']:.2f}")
            if row["longest_gap"] is not None:
                parts.append(
                    f"longest quiet gap during fast taps {row['longest_gap']:.1f} s"
                )
            if row["drift"] is not None:
                parts.append(f"hand drift {row['drift']:.1%} of frame")
            if row["regrips"]:
                parts.append(f"{len(json.loads(row['regrips']))} possible regrips")
            if row["tap_hand"]:
                tap = json.loads(row["tap_hand"])
                if (
                    isinstance(tap, dict)
                    and "wrist_shift" in tap
                    and "finger_variance" in tap
                ):
                    parts.append(
                        f"tapping wrist shift {tap['wrist_shift']:.1%} of frame, finger variance {tap['finger_variance']:.5f}"
                    )
            score = matched_score(attempt, by_map[attempt["beatmap_label"]])
            parts.extend(correlations(row, score))
            if parts:
                yield f"- {attempt['start_ts']} {attempt['beatmap_label']}: " + ", ".join(
                    parts
                )
