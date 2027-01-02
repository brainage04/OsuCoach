import json
import os
import re
import select
import subprocess
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import UTC, datetime
from queue import SimpleQueue

from .features import FPS, HEIGHT, RATE, WIDTH, audio, camera
from .store import save

POLL = 0.1
MAX_AGE = 2
STOP_TIMEOUT = 1
SEEK = re.compile(r"GameplayClockContainer seeking to (-?\d+(?:\.\d+)?)")
SCREEN = re.compile(
    r"OsuScreenStack#\d+\(depth:\d+\) ((?:entered|exit from|suspended) Solo(?:Player|ResultsScreen))#\d+"
)
CLOCK = re.compile(
    r"GameplayClockContainer (?:started|stopped) via call to (StartGameplayClock|StopGameplayClock)"
)


def transition(line):
    _, marker, message = line.partition(" [verbose]: ")
    if not marker:
        return None
    if match := SCREEN.match(message.removeprefix("\U0001f4fa ")) or CLOCK.fullmatch(
        message
    ):
        return match[1]
    if SEEK.fullmatch(message):
        return message
    return None


def start(args):
    sources = {}
    if args.enable_mic:
        target = [] if args.mic_device == "auto" else ["--target", args.mic_device]
        sources["mic"] = [
            "pw-record",
            "--raw",
            "--rate",
            str(RATE),
            "--channels",
            "1",
            "--format",
            "s16",
            *target,
            "-",
        ]
    if args.enable_cam:
        if not args.cam_device.exists():
            print(f"cam unavailable: {args.cam_device} not found", file=sys.stderr)
        else:
            device = ["v4l2-ctl", "--device", str(args.cam_device)]
            fmt = f"width={WIDTH},height={HEIGHT},pixelformat=YUYV"
            try:
                modes = subprocess.run(
                    [*device, "--list-frameintervals", fmt],
                    stdout=subprocess.PIPE,
                    text=True,
                    timeout=STOP_TIMEOUT,
                    check=True,
                )
                if f"({FPS:.3f} fps)" not in modes.stdout:
                    raise ValueError(f"{fmt} at {FPS} fps not supported")
                sources["cam"] = [
                    *device,
                    "--silent",
                    "--set-fmt-video",
                    fmt,
                    "--set-parm",
                    str(FPS),
                    "--stream-mmap",
                    "--stream-to=-",
                ]
            except (OSError, ValueError, subprocess.SubprocessError) as error:
                print(f"cam unavailable: {error}", file=sys.stderr)
    clips = {}
    for sensor, command in sources.items():
        stream = None
        try:
            if args.keep_clips:
                folder = args.db.parent / "clips"
                folder.mkdir(mode=0o700, exist_ok=True)
                stream = tempfile.NamedTemporaryFile(
                    dir=folder, suffix="." + sensor, delete=False
                )
            else:
                stream = tempfile.TemporaryFile()
            process = subprocess.Popen(
                ["setpriv", "--pdeathsig", "KILL", *command],
                stdin=subprocess.DEVNULL,
                stdout=stream,
            )
            clips[sensor] = process, stream
        except OSError as error:
            if stream is not None:
                stream.close()
            print(f"{sensor} unavailable: {error}", file=sys.stderr)
    return clips


def stop(clips):
    for process, _ in clips.values():
        process.terminate()
    for sensor, (process, stream) in clips.items():
        try:
            process.wait(timeout=STOP_TIMEOUT)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()
        stream.seek(0)
        if not os.fstat(stream.fileno()).st_size:
            print(
                f"{sensor} unavailable: no samples (exit {process.returncode})",
                file=sys.stderr,
            )
            stream.close()


def check(args):
    import numpy as np

    clips = start(args)
    try:
        if clips:
            time.sleep(args.seconds)
    finally:
        stop(clips)
    lines = []
    for sensor, (_, stream) in clips.items():
        if stream.closed:
            continue
        with stream:
            if sensor == "mic":
                x = np.fromfile(stream, dtype="<i2").astype(float) / 32768
                if x.size == 0:
                    lines.append(f"mic {args.mic_device}: 0.00 s, no samples")
                    continue
                lines.append(
                    f"mic {args.mic_device}: {len(x) / RATE:.2f} s, RMS {np.sqrt(np.mean(x * x)):.2%}, peak {np.abs(x).max():.2%}"
                )
            else:
                frames = os.fstat(stream.fileno()).st_size // (WIDTH * HEIGHT * 2)
                lines.append(
                    f"cam {args.cam_device}: {frames} frames at {WIDTH}x{HEIGHT}"
                )
                try:
                    values = camera(stream, args.aim_roi, args.tap_roi)
                    for name, hand in [
                        ("aim", values),
                        ("tap", json.loads(values.get("tap_hand", "{}"))),
                    ]:
                        poses = [p for p in json.loads(hand.get("poses", "[]")) if p]
                        if poses:
                            x, y, w, h, angle = poses[-1]
                            lines.append(
                                f"{name}: center {x:.0%}, {y:.0%}, size {w:.0%} × {h:.0%}, angle {np.degrees(angle):.0f}°"
                            )
                        else:
                            lines.append(f"{name}: not detected")
                except ValueError as error:
                    print(error, file=sys.stderr)
    return lines


def extract(clips, key, clock, results, args):
    for sensor, (_, stream) in clips.items():
        if stream.closed:
            continue
        with stream:
            try:
                table, values = (
                    ("audio_telemetry", audio(stream))
                    if sensor == "mic"
                    else ("cam_telemetry", camera(stream, args.aim_roi, args.tap_roi))
                )
                results.put((key, clock, table, values))
            except (ValueError, OSError) as error:
                print(f"{sensor}: {error}", file=sys.stderr)


def store_results(db, results):
    with db:
        for (session, inode, offset), clock, table, values in results:
            row = db.execute(
                """SELECT a.id FROM play_attempts a JOIN ingest_state i USING(session_id)
                JOIN sensor_analysis s ON s.attempt_id=a.id
                WHERE session_id=? AND i.inode=? AND s.log_offset=?""",
                (session, inode, offset),
            ).fetchone()
            if row is None:
                print(f"Sensor log entry missing: {session}:{offset}", file=sys.stderr)
                continue
            db.execute(
                "UPDATE sensor_analysis SET clock=? WHERE attempt_id=? AND log_offset=?",
                (json.dumps(clock), row[0], offset),
            )
            save(db, table, dict(attempt_id=row[0], log_offset=offset, **values))


class LivePlayer:
    def __init__(self):
        self.entered = False
        self.key = None
        self.clock = []
        self.elapsed = 0

    def feed(self, line, key, now):
        if "entered SoloPlayer" in line:
            self.__init__()
            self.entered = True
        elif not self.entered:
            return
        elif any(
            word in line
            for word in (
                "exit from SoloPlayer",
                "suspended SoloPlayer",
                "entered SoloResultsScreen",
            )
        ):
            self.__init__()
        elif match := SEEK.search(line):
            self.clock = [*self.clock, (self.position(now), float(match[1]))]
        elif "StartGameplayClock" in line and self.key is None:
            self.key = key
            self.started = now
        elif "StopGameplayClock" in line and self.key:
            self.elapsed = self.position(now)
            self.key = None

    def position(self, now):
        return self.elapsed + (now - self.started if self.key else 0)


def follow(folder, args, done, results):
    player = LivePlayer()
    source = None
    offset = 0
    active = pidfd = None
    clips = {}
    with ThreadPoolExecutor(max_workers=1) as worker:
        try:
            while not done.is_set():
                path = max(folder.glob("*.runtime.log"), default=None)
                if path is None:
                    source = None
                    player = LivePlayer()
                else:
                    with path.open("rb") as log:
                        stat = os.fstat(log.fileno())
                        identity = (path.name, stat.st_ino)
                        if source != identity or stat.st_size < offset:
                            player = LivePlayer()
                            offset = stat.st_size if source is None else 0
                            source = identity
                        log.seek(offset)
                        while (raw := log.readline()).endswith(b"\n"):
                            line = raw.decode(errors="replace").strip()
                            message = transition(line)
                            if message == "StartGameplayClock":
                                try:
                                    stamp = datetime.fromisoformat(line[:19]).replace(
                                        tzinfo=UTC
                                    )
                                except ValueError:
                                    player = LivePlayer()
                                    offset = log.tell()
                                    continue
                                if not 0 <= time.time() - stamp.timestamp() <= MAX_AGE:
                                    player = LivePlayer()
                            if message:
                                player.feed(
                                    message, (*identity, offset), time.monotonic()
                                )
                            offset = log.tell()
                if active and active == player.key:
                    clock = (player.elapsed, player.clock)
                if pidfd is not None and select.select([pidfd], [], [], 0)[0]:
                    player = LivePlayer()
                if active != player.key:
                    if active:
                        stop(clips)
                        worker.submit(extract, clips, active, clock, results, args)
                        clips = {}
                        os.close(pidfd)
                        active = pidfd = None
                    if player.key:
                        match = subprocess.run(
                            ["pgrep", "-nx", "osu!"], capture_output=True
                        )
                        pids = match.stdout.split()
                        if match.returncode or not pids:
                            player = LivePlayer()
                        else:
                            pidfd = os.pidfd_open(int(pids[0]))
                            clips = start(args)
                            active = player.key
                            clock = (player.elapsed, player.clock)
                done.wait(POLL)
        except (OSError, ValueError) as error:
            print(f"Sensors stopped: {error}", file=sys.stderr)
        finally:
            stop(clips)
            for _, stream in clips.values():
                stream.close()
            if pidfd is not None:
                os.close(pidfd)


@contextmanager
def monitor(args):
    done = threading.Event()
    results = SimpleQueue()
    thread = threading.Thread(
        target=follow, args=(args.data_dir / "logs", args, done, results)
    )
    thread.start()
    try:
        yield results
    finally:
        done.set()
        thread.join()
