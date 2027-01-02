import json
import lzma
import math
import statistics
import struct
import sys
from bisect import bisect_left, bisect_right

import rosu_pp_py as rosu

from . import forensics as fx
from .realm import asset, options
from .store import save

MAX_REPLAY_BYTES = 128 * 1024 * 1024
LEFT, RIGHT = 0b0101, 0b1010
SEED = -12345


def _read_exact(stream, size):
    data = stream.read(size)
    if len(data) != size:
        raise ValueError("Truncated replay data")
    return data


def read_string(stream):
    marker = stream.read(1)
    if marker == b"\0":
        return b""
    if marker != b"\x0b":
        raise ValueError("Invalid replay string")
    size = 0
    for shift in range(0, 35, 7):
        raw_byte = stream.read(1)
        if not raw_byte:
            raise ValueError("Truncated replay string length")
        byte = raw_byte[0]
        size |= (byte & 127) << shift
        if byte < 128 and size <= MAX_REPLAY_BYTES:
            return _read_exact(stream, size)
    raise ValueError("Invalid replay string length")


def frames(stream, digest):
    if stream.read(1) != b"\0":
        raise ValueError("Expected osu!standard replay")
    _read_exact(stream, 4)
    replay_digest = read_string(stream)
    try:
        replay_digest = replay_digest.decode()
    except UnicodeDecodeError as error:
        raise ValueError("Invalid beatmap hash in replay") from error
    if replay_digest.lower() != digest.lower():
        raise ValueError("Beatmap and replay hashes differ")
    read_string(stream)
    read_string(stream)
    _read_exact(stream, struct.calcsize("<6HiHBi"))
    read_string(stream)
    _read_exact(stream, 8)
    (size,) = struct.unpack("<i", _read_exact(stream, 4))
    if not 0 < size <= MAX_REPLAY_BYTES:
        raise ValueError("Invalid compressed replay size")
    decoder = lzma.LZMADecompressor(memlimit=MAX_REPLAY_BYTES)
    raw = decoder.decompress(_read_exact(stream, size), max_length=MAX_REPLAY_BYTES)
    if not decoder.eof:
        raise ValueError("Incomplete or oversized replay")
    body = raw.rstrip(b",")
    if not body:
        return
    time = previous = 0
    for frame in body.split(b","):
        if not frame:
            continue
        raw_delta, raw_x, raw_y, keys = frame.split(b"|")
        delta_value = float(raw_delta)
        x_value, y_value = float(raw_x), float(raw_y)
        if not (
            math.isfinite(delta_value)
            and math.isfinite(x_value)
            and math.isfinite(y_value)
        ):
            raise ValueError("Invalid replay frame")
        delta = round(delta_value)
        if delta == SEED:
            continue
        time += delta
        keys = int(keys)
        down = int(bool(keys & LEFT)) | (int(bool(keys & RIGHT)) << 1)
        yield time, x_value, y_value, down & ~previous
        previous = down


def presses(stream, digest):
    for t, x, y, pressed in frames(stream, digest):
        if pressed:
            yield t, x, y


def timing(objects, clicks, drain, cursor, window, cs, miss_count):
    objects = sorted(objects, key=lambda obj: obj.time)
    if not objects:
        raise ValueError("No circle or slider heads")
    clicks = sorted(clicks, key=lambda click: click[0])
    rate = drain.rate
    if rate <= 0:
        raise ValueError("Clock rate must be positive")
    if window < 0:
        raise ValueError("Hit window must be non-negative")
    miss_count = max(0, miss_count)
    radius = 54.4 - 4.48 * cs
    hits, samples, hit_errors = [], [], {}
    times = [p[0] for p in clicks]
    used = set()
    errors = []
    unmatched = []
    segments = [dict(heads=0, misses=0, errors=[]) for _ in range(3)]
    previous = None
    for pos, obj in enumerate(objects):
        time, x, y = obj.time, obj.x, obj.y
        progress = drain.elapsed(time) / max(1, drain.total)
        group = segments[0 if progress < 0.25 else 1 if progress < 0.75 else 2]
        group["heads"] += 1
        best = None
        for i in range(
            bisect_left(times, time - window), bisect_right(times, time + window)
        ):
            if i in used:
                continue
            t, cx, cy, _ = clicks[i]
            distance = math.hypot(cx - x, cy - y)
            candidate = (distance > radius, abs(t - time), distance, i)
            if best is None or candidate < best:
                best = candidate
        if best and not best[0]:
            i = best[-1]
            used.add(i)
            error = (times[i] - time) / rate
            errors.append(error)
            group["errors"].append(error)
            part = drain.segment(time)
            if part is not None:
                active_time = min(drain.ends[part], max(drain.starts[part], times[i]))
                hits.append((obj, active_time))
                samples.append((drain.elapsed(active_time), error))
                hit_errors[times[i], clicks[i][3]] = (part, error)
        else:
            unmatched.append((time, x, y, previous, group, pos))
        previous = x, y
    distances = []
    under = over = taps = 0
    candidates = []
    for time, x, y, previous, group, pos in unmatched:
        # A press matched to the next head cannot also explain this miss.
        index = min(
            (
                i
                for i in range(
                    bisect_left(times, time - window),
                    bisect_right(times, time + window),
                )
                if i not in used
            ),
            key=lambda i: abs(times[i] - time),
            default=None,
        )
        candidates.append((index, x, y, previous, group, time, pos))
        if index is not None:
            used.add(index)
    # Do not attribute every unmatched head to a miss: stacks can shift their positions.
    candidates.sort(
        key=lambda c: (
            math.inf
            if c[0] is None
            else math.hypot(clicks[c[0]][1] - c[1], clicks[c[0]][2] - c[2])
        ),
        reverse=True,
    )
    events = []
    for i, x, y, previous, group, time, pos in candidates[:miss_count]:
        tap = clicks[i] if i is not None else None
        if tap is None:
            # An in-circle press already consumed by a nearby head suggests notelock.
            tap = min(
                (
                    clicks[j]
                    for j in range(
                        bisect_left(times, time - window),
                        bisect_right(times, time + window),
                    )
                    if math.hypot(clicks[j][1] - x, clicks[j][2] - y) <= radius
                ),
                key=lambda p: abs(p[0] - time),
                default=None,
            )
        events.append(fx.miss(objects, pos, tap, cursor, drain, radius))
        group["misses"] += 1
        group.setdefault("miss_events", []).append((time, i is not None))
        if i is None:
            taps += 1
            continue
        _, cx, cy, _ = clicks[i]
        distances.append(math.hypot(cx - x, cy - y))
        if previous:
            projection = (cx - x) * (x - previous[0]) + (cy - y) * (y - previous[1])
            under += projection < 0
            over += projection > 0
    for group in segments:
        sample = group.pop("errors")
        group["ur"] = statistics.pstdev(sample) * 10 if len(sample) > 1 else None
    return dict(
        ur=statistics.pstdev(errors) * 10 if len(errors) > 1 else None,
        mean_error_ms=statistics.fmean(errors) if errors else None,
        early_count=sum(e < 0 for e in errors),
        late_count=sum(e > 0 for e in errors),
        aim_misses=len(distances),
        tap_misses=taps,
        mean_aim_miss_px=statistics.fmean(distances) if distances else None,
        undershoot_misses=under,
        overshoot_misses=over,
        misses_early_q=segments[0]["misses"],
        misses_mid_q=segments[1]["misses"],
        misses_late_q=segments[2]["misses"],
        segments=json.dumps(segments),
        **fx.summarize(events),
        **fx.tapping(objects, clicks, drain, hit_errors),
        **fx.movement(objects, cursor, drain, radius, hits),
        **fx.consistency(sorted(samples), drain),
    )


def analyse(row, raw, stream):
    beatmap = rosu.Beatmap(bytes=raw)
    if beatmap.mode != rosu.GameMode.Osu or beatmap.is_suspicious():
        raise ValueError("Unsupported beatmap")
    mods = json.loads(row["mods_json"] or "[]") or []
    args = options(mods)
    attrs = rosu.BeatmapAttributesBuilder(
        **({"ar": beatmap.ar, "od": beatmap.od, "cs": beatmap.cs} | args)
    ).build()
    stats = json.loads(row["stats"] or "{}") or {}
    counts = {
        name: max(0, int(row[name] or 0))
        for name in ("count_300", "count_100", "count_50", "count_miss")
    }
    max_combo = max(0, int(row["max_combo"] or 0))
    settings = dict(**args, lazer=not row["legacy"])
    if not row["passed"]:
        settings["passed_objects"] = sum(counts.values())
    diff = rosu.Difficulty(**settings).calculate(beatmap)
    play = rosu.Performance(
        **settings,
        n300=counts["count_300"],
        n100=counts["count_100"],
        n50=counts["count_50"],
        misses=counts["count_miss"],
        combo=max_combo,
        large_tick_hits=stats.get("large_tick_hit") or 0,
        small_tick_hits=stats.get("small_tick_hit") or 0,
        slider_end_hits=stats.get("slider_tail_hit") or 0,
    ).calculate(diff)
    fc = rosu.Performance(
        **settings,
        n300=counts["count_300"] + counts["count_miss"],
        n100=counts["count_100"],
        n50=counts["count_50"],
        misses=0,
        combo=diff.max_combo,
    ).calculate(diff)
    result = dict(
        score_key=row["score_key"],
        sliderbreaks=max(
            0,
            int(row["count_slider_tick_miss"] or 0)
            + int(stats.get("combo_break") or 0),
        ),
        rosu_total_pp=play.pp,
        rosu_aim_pp=play.pp_aim,
        rosu_speed_pp=play.pp_speed,
        rosu_acc_pp=play.pp_accuracy,
        rosu_if_fc_pp=fc.pp,
        rosu_csr_gap_pp=fc.pp - play.pp,
        effective_bpm=row["bpm"] * attrs.clock_rate,
        effective_sr=diff.stars,
        full_combo=bool(
            row["passed"]
            and max_combo == diff.max_combo
            and not counts["count_miss"]
        ),
    )
    if row["manual"]:
        limit = None if row["passed"] else settings["passed_objects"]
        objects, blocks = fx.chart(
            raw,
            any(m["acronym"] == "HR" for m in mods),
            limit,
            beatmap.slider_multiplier,
        )
        path, clicks = [], []
        for t, x, y, pressed in frames(stream, row["md5_hash"]):
            path.append((t, x, y))
            if not pressed or any(start <= t < end for start, end in blocks):
                continue
            for key in (1, 2):
                if pressed & key:
                    clicks.append((t, x, y, key))
        if objects:
            result.update(
                timing(
                    objects,
                    clicks,
                    fx.Drain(objects, blocks, attrs.clock_rate),
                    fx.Cursor(path),
                    attrs.od_meh_hit_window * attrs.clock_rate,
                    attrs.cs,
                    counts["count_miss"],
                )
            )
    return result


def backfill(db, data):
    rows = db.execute("""SELECT s.*,b.osu_file_hash,b.bpm FROM scores s JOIN beatmaps b USING(md5_hash)
        LEFT JOIN replay_analysis a USING(score_key)
        WHERE (a.score_key IS NULL OR (s.manual AND a.drain_time_s IS NULL)) AND replay_file_hash IS NOT NULL
        ORDER BY played_at DESC""").fetchall()
    for row in rows:
        try:
            raw = asset(data, row["osu_file_hash"]).read_bytes()
            with asset(data, row["replay_file_hash"]).open("rb") as stream:
                result = analyse(row, raw, stream)
            with db:
                events = result.pop("miss_events", [])
                save(db, "replay_analysis", result)
                db.execute(
                    "DELETE FROM miss_events WHERE score_key=?", (row["score_key"],)
                )
                for event in events:
                    save(db, "miss_events", dict(score_key=row["score_key"], **event))
        except (
            ValueError,
            FileNotFoundError,
            lzma.LZMAError,
            struct.error,
            rosu.ParseError,
            rosu.ArgsError,
        ) as error:
            print(f"Replay {row['score_key']}: {error}", file=sys.stderr)
