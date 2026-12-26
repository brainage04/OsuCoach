import json
import math
from statistics import median

import numpy as np

RATE = 16000
WIDTH, HEIGHT, FPS = 160, 120, 15
MS = RATE // 1000
FAST_MS = 120
REFRACTORY_MS = 28
IMPACT_MS = 12
NOISE_MULTIPLE = 6
MIN_PEAK = 100
WINDOW_MS = 200
QUIET_FRACTION = 0.2
LONG_GAP = 8
MIN_CONTRAST = 32
MIN_AREA, MAX_AREA = 0.015, 0.65
JUMP = 0.10
TURN = math.radians(30)
STABLE_FRAMES = 3


def audio(stream):
    samples = np.fromfile(stream, dtype="<i2")
    if samples.size < WINDOW_MS * MS:
        raise ValueError("less than one audio window")
    blocks = samples[: samples.size // MS * MS].astype(np.float32).reshape(-1, MS)
    high = np.diff(blocks.ravel(), prepend=blocks[0, 0]).reshape(blocks.shape)
    peaks = np.abs(high).max(axis=1)
    threshold = max(MIN_PEAK, NOISE_MULTIPLE * np.median(peaks))
    taps = []
    for t in np.flatnonzero(peaks >= threshold).tolist():
        if not taps or t - taps[-1] >= REFRACTORY_MS:
            taps.append(t)
    ratios, levels = [], []
    clean = np.ones(len(blocks), dtype=bool)
    dense = np.zeros_like(clean)
    intervals = []
    for i, t in enumerate(taps):
        clean[max(0, t - 1) : t + IMPACT_MS] = False
        levels.append(float(np.sqrt(np.mean(high[t : t + IMPACT_MS] ** 2))))
        if not i:
            continue
        gap = t - taps[i - 1]
        if gap >= FAST_MS:
            intervals.clear()
            continue
        dense[t - gap : t] = True
        intervals.append(gap)
        if len(intervals) == 2:
            ratios.append(intervals[0] / intervals[1])
            intervals.clear()
    early = [level for t, level in zip(taps, levels) if t < len(blocks) / 3]
    late = [level for t, level in zip(taps, levels) if t >= 2 * len(blocks) / 3]
    creep = median(late) / median(early) if early and late else None
    # Millisecond averages attenuate high frequencies before measuring quiet windows.
    low = blocks.mean(axis=1)
    power = (low - np.median(low[clean])) ** 2
    end = len(low) // WINDOW_MS * WINDOW_MS

    def windows(values):
        return values[:end].reshape(-1, WINDOW_MS)

    rms = np.sqrt(windows(power * clean).sum(axis=1) / windows(clean).sum(axis=1))
    quiet = rms < max(1, np.percentile(rms, 90) * QUIET_FRACTION)
    quiet &= windows(dense).mean(axis=1) >= 0.5
    bounds = np.flatnonzero(np.diff(quiet, prepend=False, append=False))
    gaps = bounds.reshape(-1, 2) * (WINDOW_MS / 1000)
    longest = max((b - a for a, b in gaps), default=0.0)
    return dict(
        tap_count=len(taps),
        gallop=median(ratios) if ratios else None,
        creep=creep,
        longest_gap=float(longest),
        gaps=json.dumps([[a, b] for a, b in gaps if b - a > LONG_GAP]),
    )


FULL = (0, 0, WIDTH, HEIGHT)


def region(text):
    left, top, right, bottom = map(float, text.split(","))
    if not (0 <= left < right <= 1 and 0 <= top < bottom <= 1):
        raise ValueError("Expected left,top,right,bottom between 0 and 1")
    roi = (
        round(left * WIDTH),
        round(top * HEIGHT),
        round(right * WIDTH),
        round(bottom * HEIGHT),
    )
    if roi[2] <= roi[0] or roi[3] <= roi[1]:
        raise ValueError("Empty camera region")
    return roi


def pose(frame, roi):
    left, top, right, bottom = roi
    frame = frame[top:bottom, left:right]
    background = np.median(frame[[0, -1]])
    y, x = np.nonzero(np.abs(frame.astype(np.float32) - background) > MIN_CONTRAST)
    if not MIN_AREA < len(x) / frame.size < MAX_AREA:
        return None
    x, y = (x + left) / WIDTH, (y + top) / HEIGHT
    cx, cy = x.mean(), y.mean()
    dx, dy = x - cx, y - cy
    angle = math.atan2(2 * (dx * dy).mean(), (dx**2 - dy**2).mean()) / 2
    top, bottom = np.quantile(y, [0.25, 0.75])
    return [
        cx,
        cy,
        np.ptp(x),
        np.ptp(y),
        angle,
        x[y >= bottom].mean(),
        y[y >= bottom].mean(),
        x[y <= top].mean(),
        y[y <= top].mean(),
    ]


def track(stream, roi):
    stream.seek(0)
    frame = np.empty((HEIGHT, WIDTH, 2), dtype=np.uint8)
    tracks, times = [], []
    index = 0
    while stream.readinto(frame) == frame.nbytes:
        point = pose(frame[:, :, 0], roi)
        if point is not None:
            tracks.append(point)
            times.append(index)
        index += 1
    if len(tracks) < STABLE_FRAMES:
        raise ValueError("no stable silhouette. Use a contrasting tablet background")
    p = np.array(tracks)
    p[:, 4] = np.unwrap(2 * p[:, 4]) / 2
    times = np.array(times)
    poses = []
    for section in range(3):
        points = p[times * 3 // index == section, :5]
        poses.append(np.median(points, axis=0).tolist() if len(points) else None)
    drift = math.dist(poses[0][:2], poses[-1][:2]) if poses[0] and poses[-1] else None
    shifts = np.linalg.norm(np.diff(p[:, :2], axis=0), axis=1)
    turns = np.abs(np.diff(p[:, 4]))
    regrips = []
    for i in np.flatnonzero((shifts > JUMP) | (turns > TURN)) + 1:
        after = i + STABLE_FRAMES - 1
        if after >= len(p) or times[after] - times[i - 1] != STABLE_FRAMES:
            continue
        if (
            math.dist(p[after, :2], p[i - 1, :2]) > JUMP
            or abs(p[after, 4] - p[i - 1, 4]) > TURN
        ):
            regrips.append(times[i] / FPS)
    wrist = p[:, 5:7]
    fingers = p[:, 7:9] - wrist
    return dict(
        poses=json.dumps(poses),
        drift=drift,
        regrips=json.dumps(regrips),
        area=float(np.prod(np.ptp(p[:, :2], axis=0))),
        wrist_variance=float(wrist.var(axis=0).sum()),
        wrist_shift=math.dist(
            np.median(wrist[: len(p) // 3], axis=0),
            np.median(wrist[-(len(p) // 3) :], axis=0),
        ),
        finger_variance=float(fingers.var(axis=0).sum()),
    )


def camera(stream, aim_roi=FULL, tap_roi=FULL):
    values = {}
    errors = []
    for hand, roi in [("aim", aim_roi), ("tap", tap_roi)]:
        try:
            if hand == "tap" and tap_roi == aim_roi:
                if values:
                    values["tap_hand"] = json.dumps(values)
                continue
            metrics = track(stream, roi)
            if hand == "aim":
                values.update(metrics)
            else:
                values["tap_hand"] = json.dumps(metrics)
        except ValueError as error:
            errors.append(f"{hand}: {error}")
    if not values:
        raise ValueError(", ".join(errors))
    return values
