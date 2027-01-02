import json
import math
from bisect import bisect_left, bisect_right
from dataclasses import dataclass
from itertools import pairwise
from statistics import fmean, median, pstdev

import numpy as np

from .features import FAST_MS

PLAYFIELD_HEIGHT = 384
CIRCLE, SLIDER, SPINNER = 1, 2, 8
GAP_MS = 1500
PROBE_MS, STEP_MS = 90, 5
EARLY_MS, GRAZE_PX = 8, 8
WIDE_PX, MEDIUM_PX, JUMP_PX = 150, 80, 100
STREAM_MS, STREAM_PX, SHARP_DEG = 135, 95, 120
CASCADE_GAP = 2
DOUBLE_MS = 20
MASH_MIN, MASH_MS, MASH_RATE, CHAOS_MS = 4, 450, 1.25, 30
UR_WINDOW_MS = 15000
UR_SCALE = 10


@dataclass(frozen=True, slots=True)
class Head:
    index: int
    time: float
    x: float
    y: float
    kind: str
    end: float


def chart(raw, flip, limit, multiplier):
    section = None
    seen_hit_objects = False
    objects, blocks, points = [], [], []
    beat, velocity = None, 1
    point = index = 0
    if limit is not None:
        limit = max(0, limit)
    for line in raw.splitlines():
        line = line.strip()
        if not line or line.startswith(b"//"):
            continue
        if line.startswith(b"["):
            section = line
            if section == b"[HitObjects]":
                seen_hit_objects = True
        elif section == b"[Events]":
            parts = line.split(b",")
            if parts[0] in (b"2", b"Break"):
                if len(parts) < 3:
                    raise ValueError("Invalid event")
                blocks.append((float(parts[1]), float(parts[2])))
        elif section == b"[TimingPoints]":
            parts = line.split(b",")
            if len(parts) < 2:
                raise ValueError("Invalid timing point")
            length = float(parts[1])
            points.append((float(parts[0]), length))
            if beat is None and length > 0:
                beat = length
        elif section == b"[HitObjects]":
            if limit is not None and index >= limit:
                break
            parts = line.split(b",")
            if len(parts) < 4:
                raise ValueError("Invalid hit object")
            x, y, t = map(float, parts[:3])
            kind = int(parts[3])
            if kind & SPINNER:
                if len(parts) < 6:
                    raise ValueError("Invalid spinner")
                blocks.append((t, float(parts[5].split(b":")[0])))
            elif kind & (CIRCLE | SLIDER):
                end = t
                if kind & SLIDER:
                    while point < len(points) and points[point][0] <= t:
                        length = points[point][1]
                        if length > 0:
                            beat, velocity = length, 1
                        elif length < 0:
                            velocity = min(10, max(0.1, -100 / length))
                        point += 1
                    if beat is None or multiplier <= 0 or len(parts) < 8:
                        raise ValueError("Missing slider timing or length")
                    end += (
                        beat
                        * int(parts[6])
                        * float(parts[7])
                        / (100 * multiplier * velocity)
                    )
                objects.append(
                    Head(
                        index,
                        t,
                        x,
                        PLAYFIELD_HEIGHT - y if flip else y,
                        "slider" if kind & SLIDER else "circle",
                        end,
                    )
                )
            index += 1
    if not seen_hit_objects:
        raise ValueError("Missing hit objects")
    return objects, blocks


class Drain:
    def __init__(self, objects, blocks, rate):
        if rate <= 0:
            raise ValueError("Clock rate must be positive")
        objects = sorted(objects, key=lambda obj: obj.time)
        if not objects:
            raise ValueError("No circle or slider heads")
        self.rate = rate
        self.starts, self.ends, self.offsets = [], [], []
        self.total = 0
        start, end = objects[0].time, objects[-1].end
        gaps = [
            (a.end, b.time) for a, b in pairwise(objects) if b.time - a.end > GAP_MS
        ]
        self.excluded = {left for left, _ in blocks}
        self.excluded.difference_update(obj.time for obj in objects)
        for left, right in [*sorted(blocks + gaps), (end, end)]:
            if right < start or left > end:
                continue
            if left >= start:
                self.starts.append(start)
                self.ends.append(left)
                self.offsets.append(self.total)
                self.total += (left - start) / rate
            start = max(start, right)

    def segment(self, t):
        i = bisect_right(self.starts, t) - 1
        return i if i >= 0 and t <= self.ends[i] and t not in self.excluded else None

    def elapsed(self, t):
        i = bisect_right(self.starts, t) - 1
        return self.offsets[i] + (min(t, self.ends[i]) - self.starts[i]) / self.rate


class Cursor:
    def __init__(self, frames):
        frames = sorted(frames, key=lambda frame: frame[0])
        if not frames:
            raise ValueError("Replay has no cursor frames")
        self.times, self.x, self.y = np.asarray(frames).T.copy()

    def sample(self, times):
        return np.interp(times, self.times, self.x), np.interp(
            times, self.times, self.y
        )

    def travel(self, start, end, excluded):
        lo = bisect_left(self.times, start)
        hi = (
            bisect_left(self.times, end)
            if end in excluded
            else bisect_right(self.times, end)
        )
        return float(np.hypot(np.diff(self.x[lo:hi]), np.diff(self.y[lo:hi])).sum())


def pattern(objects, i, rate):
    if not i:
        return None, None, "single"
    a, b = objects[i - 1], objects[i]
    dx, dy = b.x - a.x, b.y - a.y
    spacing = math.hypot(dx, dy)
    angle = None
    if i >= 2 and spacing:
        c = objects[i - 2]
        u, v = a.x - c.x, a.y - c.y
        if u or v:
            angle = math.degrees(math.atan2(abs(u * dy - v * dx), u * dx + v * dy))
    if (b.time - a.time) / rate <= STREAM_MS and spacing <= STREAM_PX:
        kind = "stream_burst"
    elif angle is not None and angle >= SHARP_DEG:
        kind = "sharp_angle"
    elif spacing >= WIDE_PX:
        kind = "wide_jump"
    elif spacing >= MEDIUM_PX:
        kind = "med_jump"
    else:
        kind = "single"
    return spacing, angle, kind


def miss(objects, i, tap, cursor, drain, radius):
    obj = objects[i]
    t = obj.time
    offsets = np.arange(-PROBE_MS, PROBE_MS + STEP_MS, STEP_MS)
    x, y = cursor.sample(t + offsets * drain.rate)
    dx, dy = x - obj.x, y - obj.y
    distances = np.hypot(dx, dy)
    k = min(range(len(offsets)), key=lambda j: (distances[j], abs(offsets[j])))
    d, dt = float(distances[k]), int(offsets[k])
    tap_dt = tap_d = direction = None
    if tap is None:
        cause = "no_tap_nearby"
    else:
        tap_dt = (tap[0] - t) / drain.rate
        tap_d = math.hypot(tap[1] - obj.x, tap[2] - obj.y)
        if tap_d <= radius:
            cause = "tap_timing_notelock"
        elif d <= radius:
            if tap_dt > dt + EARLY_MS:
                cause = "aim_left_early"
            elif tap_dt < dt - EARLY_MS:
                cause = "tap_early"
            else:
                cause = "tap_timing_notelock"
        else:
            direction = "lateral"
            if i:
                a = objects[i - 1]
                u, v = obj.x - a.x, obj.y - a.y
                along = u * dx[k] + v * dy[k]
                if abs(along) > abs(u * dy[k] - v * dx[k]):
                    direction = "undershoot" if along < 0 else "overshoot"
            cause = (
                "edge_graze_bullshit"
                if d <= radius + GRAZE_PX
                else "spatial_" + direction
            )
    spacing, angle, kind = pattern(objects, i, drain.rate)
    return dict(
        object_index=obj.index,
        map_time_ms=t,
        real_time_s=t / drain.rate / 1000,
        drain_pct=100 * drain.elapsed(t) / drain.total if drain.total else 0,
        object_kind=obj.kind,
        spacing_px=spacing,
        turn_angle_deg=angle,
        pattern_kind=kind,
        min_cursor_d_px=d,
        min_cursor_dt_ms=dt,
        tap_dt_ms=tap_dt,
        tap_d_px=tap_d,
        cause=cause,
        direction=direction,
    )


def summarize(events):
    events.sort(key=lambda e: e["object_index"])
    chains = []
    for event in events:
        if (
            not chains
            or event["object_index"] - chains[-1][-1]["object_index"] > CASCADE_GAP
        ):
            chains.append([])
        chains[-1].append(event)
    for i, chain in enumerate(chains, 1):
        for event in chain:
            event.update(cascade_id=i, cascade_len=len(chain))
    isolated = sum(len(chain) == 1 for chain in chains)
    causes = [e["cause"] for e in events]
    return dict(
        miss_events=events,
        isolated_misses=isolated,
        cascade_misses=len(events) - isolated,
        edge_graze_misses=causes.count("edge_graze_bullshit"),
        aim_left_early_misses=causes.count("aim_left_early"),
        tap_early_misses=causes.count("tap_early"),
        spatial_misses=sum(c.startswith("spatial_") for c in causes),
    )


def _nearest(times, t):
    i = bisect_left(times, t)
    if i == len(times) or (i and t - times[i - 1] <= times[i] - t):
        return i - 1
    return i


def tapping(objects, taps, drain, errors):
    notes = [[] for _ in drain.starts]
    presses = [[] for _ in drain.starts]
    for obj in objects:
        part = drain.segment(obj.time)
        if part is None:
            raise ValueError("Hit object inside a break or spinner")
        notes[part].append(obj.time)
    for t, _, _, key in sorted(taps, key=lambda tap: tap[0]):
        hit = errors.get((t, key))
        part = hit[0] if hit else drain.segment(t)
        if part is not None:
            presses[part].append((t, key))
    ratios, bursts = [], []
    doubles = first = active = 0
    for times, group in zip(notes, presses):
        if not group:
            continue
        active += len(group)
        first += sum(key == 1 for _, key in group)
        nearest = [_nearest(times, t) for t, _ in group] if times else [0] * len(group)
        odd = None
        start = 0
        windows = []
        for j, (t, key) in enumerate(group):
            if j:
                prev, other = group[j - 1]
                gap = (t - prev) / drain.rate
                n = nearest[j]
                if times and gap < DOUBLE_MS and key != other and n == nearest[j - 1]:
                    if (
                        n == 0 or times[n] - times[n - 1] >= DOUBLE_MS * drain.rate
                    ) and (
                        n + 1 == len(times)
                        or times[n + 1] - times[n] >= DOUBLE_MS * drain.rate
                    ):
                        doubles += 1
                if not 0 < gap < FAST_MS:
                    odd = None
                elif odd is None:
                    odd = gap
                else:
                    ratios.append(odd / gap)
                    odd = None
            while t - group[start][0] >= MASH_MS * drain.rate:
                start += 1
            for left in range(start, j - MASH_MIN + 2):
                count = j - left + 1
                local = [
                    errors[group[k]][1]
                    for k in range(left, j + 1)
                    if group[k] in errors
                ]
                # An edge tap can be closer to its neighbor than to the head it hit.
                chart_count = max(len(local), nearest[j] - nearest[left] + 1)
                fast = count > MASH_RATE * chart_count
                if not fast and (len(local) < 2 or _std(local) <= CHAOS_MS):
                    continue
                if windows and left <= windows[-1][1]:
                    windows[-1][1] = j
                else:
                    windows.append([left, j])
                break
        for a, b in windows:
            bursts.append([group[a][0], group[b][0], b - a + 1])
    wasted = max(0, active - len(objects))
    return dict(
        required_taps=len(objects),
        active_taps=active,
        wasted_taps=wasted,
        wasted_tap_pct=100 * wasted / active if active else 0,
        k1_taps=first,
        k2_taps=active - first,
        k1_share=first / active if active else None,
        doubletap_count=doubles,
        osr_gallop_ratio=median(ratios) if ratios else None,
        mash_burst_count=len(bursts),
        mash_tap_count=sum(b[2] for b in bursts),
        mash_events=json.dumps(bursts, separators=(",", ":")),
    )


def movement(objects, cursor, drain, radius, hits):
    actual = optimal = deviation = 0.0
    samples = 0
    for start, end in zip(drain.starts, drain.ends):
        actual += cursor.travel(start, end, drain.excluded)
    for a, b in pairwise(objects):
        if drain.segment(a.time) != drain.segment(b.time):
            continue
        dx, dy = b.x - a.x, b.y - a.y
        length = math.hypot(dx, dy)
        optimal += length
        if length >= JUMP_PX:
            lo = bisect_right(cursor.times, a.time)
            hi = bisect_left(cursor.times, b.time)
            if hi > lo:
                off = dx * (cursor.y[lo:hi] - a.y) - dy * (cursor.x[lo:hi] - a.x)
                deviation += float(np.abs(off).sum()) / length
                samples += hi - lo
    dwell = []
    for obj, t in hits:
        part = drain.segment(t)
        if obj.kind != "circle" or part is None:
            continue
        lo, hi = drain.starts[part], drain.ends[part]

        # Count the contiguous visit containing the hit, not later passes through the circle.
        def boundary(step, bound):
            at = t
            while at != bound:
                nxt = min(bound, at + step) if step > 0 else max(bound, at + step)
                x, y = cursor.sample(nxt)
                if math.hypot(x - obj.x, y - obj.y) > radius:
                    break
                at = nxt
            return at

        step = STEP_MS * drain.rate
        dwell.append((boundary(step, hi) - boundary(-step, lo)) / drain.rate)
    return dict(
        drain_time_s=drain.total / 1000,
        actual_cursor_px=actual,
        optimal_cursor_px=optimal,
        cursor_path_ratio=actual / max(1, optimal),
        wasted_cursor_px=max(0, actual - optimal),
        mean_jump_perp_px=deviation / samples if samples else None,
        mean_circle_dwell_ms=fmean(dwell) if dwell else None,
    )


def _std(values):
    mean = fmean(values)
    return math.sqrt(fmean((x - mean) ** 2 for x in values))


def consistency(samples, drain):
    early, late = [], []
    windows = []
    start = 0
    total = squares = 0.0
    for i, (elapsed, error) in enumerate(samples):
        total += error
        squares += error * error
        (early if elapsed < drain.total / 2 else late).append(error)
        if elapsed < UR_WINDOW_MS:
            continue
        while samples[start][0] < elapsed - UR_WINDOW_MS:
            old = samples[start][1]
            total -= old
            squares -= old * old
            start += 1
        count = i - start + 1
        if count > 1:
            windows.append(
                math.sqrt(max(0, squares / count - (total / count) ** 2)) * UR_SCALE
            )
    baseline = pstdev(early) if len(early) > 1 else None
    return dict(
        window_ur_std=pstdev(windows) if len(windows) > 1 else None,
        late_early_ur_ratio=pstdev(late) / baseline
        if baseline and len(late) > 1
        else None,
    )
