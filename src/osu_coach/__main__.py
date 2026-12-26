import argparse
import os
import subprocess
import sys
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

from .coach import MODES, forensic_lines, report, sample, suggest
from .drills import DEFAULT_BPM, generate, ingest_drills
from .logs import ingest_logs
from .realm import SnapshotChanged, ingest_realm, running, sync
from .replay import backfill
from .store import connect

POLL_SECONDS = 2
SNAPSHOT_SECONDS = 180


def collect(db, data, user):
    ingest_realm(db, data)
    backfill(db, data)
    if user:
        with db:
            db.execute(
                """INSERT OR IGNORE INTO profile_snapshots(captured_at,user_id,accuracy,play_count)
                SELECT date('now'),?,avg(accuracy),count(*) FROM scores WHERE user_id=? HAVING count(*)>0""",
                (user, user),
            )


def watch(db, data, user, sensors=None, drill_log=None):
    previous = None
    offset = 0
    due = 0
    while True:
        pending = []
        if sensors is not None:
            while not sensors.empty():
                pending.append(sensors.get())
        submitted = ingest_logs(db, data / "logs")
        if drill_log is not None and drill_log.exists():
            offset = ingest_drills(db, drill_log, offset)
        if pending:
            from .sensors import store_results

            store_results(db, pending)
        active = running()
        if (
            submitted
            or previous is None
            or (previous and not active)
            or (active and time.monotonic() >= due)
        ):
            try:
                collect(db, data, user)
            except SnapshotChanged as error:
                print(error, file=sys.stderr)
                previous = None
                time.sleep(POLL_SECONDS)
                continue
            due = time.monotonic() + SNAPSHOT_SECONDS
        previous = active
        time.sleep(POLL_SECONDS)


def positive(value):
    n = int(value)
    if n <= 0:
        raise argparse.ArgumentTypeError("Expected a positive integer")
    return n


def main():
    os.umask(0o077)
    share = Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local/share"))
    parser = argparse.ArgumentParser(prog="osu-coach")
    commands = parser.add_subparsers(dest="action", required=True)
    for action in (
        "ingest",
        "drills",
        "ingest-drills",
        "watch",
        "sensors-check",
        "session",
        "report",
        "forensics",
        "suggest",
        "sync-collection",
    ):
        cmd = commands.add_parser(
            action, aliases=["drill"] if action == "drills" else []
        )
        cmd.add_argument(
            "--data-dir",
            type=Path,
            default=os.environ.get("OSU_DATA_DIR", share / "osu"),
        )
        cmd.add_argument(
            "--db",
            type=Path,
            default=os.environ.get("OSU_COACH_DB", share / "osu-coach/activity.db"),
        )
        cmd.add_argument("--user-id", type=positive, default=os.getenv("OSU_USER_ID"))
        if action in ("watch", "sensors-check"):
            from .features import FULL, region

            cmd.add_argument("--aim-roi", type=region, default=FULL)
            cmd.add_argument("--tap-roi", type=region, default=FULL)
            cmd.add_argument("--enable-mic", action="store_true")
            cmd.add_argument("--enable-cam", action="store_true")
            cmd.add_argument(
                "--mic-device", default=os.getenv("OSU_COACH_MIC_DEVICE", "auto")
            )
            cmd.add_argument(
                "--cam-device",
                type=Path,
                default=os.getenv("OSU_COACH_CAM_DEVICE", "/dev/video0"),
            )
            if action == "watch":
                cmd.add_argument("--keep-clips", action="store_true")
            else:
                cmd.set_defaults(keep_clips=False)
                cmd.add_argument("--seconds", type=positive, default=2)
        if action == "drills":
            cmd.add_argument(
                "--out", type=Path, default=share / "osu-coach/drills.json"
            )
            cmd.add_argument("--count", type=positive, default=8)
            mode = cmd.add_mutually_exclusive_group()
            mode.add_argument(
                "--mode", choices=("weakspots", "stamina"), default="weakspots"
            )
            mode.add_argument(
                "--stamina", dest="mode", action="store_const", const="stamina"
            )
            cmd.add_argument("--target-bpm", type=positive, default=DEFAULT_BPM)
            cmd.add_argument("--mods", choices=("HD", "NM"), default="HD")
        if action == "forensics":
            selection = cmd.add_mutually_exclusive_group()
            selection.add_argument(
                "--last", dest="limit", action="store_const", const=1
            )
            selection.add_argument("--limit", type=positive)
            cmd.add_argument("--title")
        if action in ("session", "report"):
            period = cmd.add_mutually_exclusive_group()
            period.add_argument(
                "--days", type=positive, default=30 if action == "report" else None
            )
            if action == "session":
                period.add_argument("--last", action="store_true")
                period.add_argument("--today", action="store_true")
        if action in ("suggest", "sync-collection"):
            cmd.add_argument(
                "--count", type=positive, default=15 if action == "suggest" else 25
            )
            cmd.add_argument("--mode", choices=MODES, default="all")
            if action == "sync-collection":
                cmd.add_argument("--name", default="00 Today's Practice")
    args = parser.parse_args()
    try:
        if args.action == "sensors-check":
            from .sensors import check

            if not (args.enable_mic or args.enable_cam):
                parser.error("Choose --enable-mic or --enable-cam to sample a device")
            for line in check(args):
                print(line)
            return
        rotation = [
            positive(x) for x in os.getenv("OSU_COACH_ROTATION", "").split(",") if x
        ]
        db = connect(args.db)
        data = args.data_dir
        user = args.user_id
        drill_log = share / "osu-coach/drills.jsonl"
        if args.action in ("drill", "drills"):
            count = generate(
                db,
                data,
                user,
                args.count,
                args.out,
                args.mode,
                args.target_bpm,
                args.mods,
            )
            print(f"Wrote {count} drills to {args.out}")
        elif args.action == "ingest-drills":
            ingest_drills(db, drill_log)
            print(
                "Drill attempts:",
                db.execute("SELECT count(*) FROM drill_attempts").fetchone()[0],
            )
        elif args.action in ("watch", "ingest"):
            if not (data / "logs").is_dir():
                parser.error(f"Missing log directory: {data}/logs")
            if args.action == "watch":
                if args.enable_mic or args.enable_cam:
                    from .sensors import monitor

                    with monitor(args) as sensors:
                        watch(db, data, user, sensors, drill_log)
                else:
                    watch(db, data, user, drill_log=drill_log)
            else:
                ingest_logs(db, data / "logs")
                if drill_log.exists():
                    ingest_drills(db, drill_log)
                collect(db, data, user)
                for table in (
                    "sessions",
                    "events",
                    "play_attempts",
                    "beatmaps",
                    "scores",
                    "replay_analysis",
                    "drill_attempts",
                ):
                    print(
                        table, db.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
                    )
        elif args.action == "forensics":
            print(
                "\n".join(forensic_lines(sample(db, user, ""), args.limit, args.title))
            )
        elif args.action in ("session", "report"):
            session = None
            if args.days:
                since = datetime.now(UTC) - timedelta(days=args.days)
            elif args.today:
                since = (
                    datetime.now()
                    .replace(hour=0, minute=0, second=0, microsecond=0)
                    .astimezone(UTC)
                )
            else:
                last = db.execute(
                    "SELECT session_id,start_ts FROM sessions WHERE start_ts IS NOT NULL ORDER BY start_ts DESC LIMIT 1"
                ).fetchone()
                if not last:
                    parser.error("No runtime sessions. Run osu-coach ingest first.")
                session = last["session_id"]
                since = datetime.fromisoformat(last["start_ts"])
            print(
                report(
                    db,
                    user,
                    since.strftime("%Y-%m-%d %H:%M:%S"),
                    rotation,
                    args.action == "report",
                    session,
                )
            )
        else:
            choices = suggest(db, user, rotation, args.count, args.mode)
            if not choices:
                parser.error("No installed maps match this mode")
            if args.action == "sync-collection":
                print("Backup:", sync(data, args.name, [key for key, _ in choices]))
            else:
                for i, (_, text) in enumerate(choices, 1):
                    print(f"{i}. {text}")
    except (OSError, RuntimeError, ValueError, subprocess.CalledProcessError) as error:
        sys.exit(f"osu-coach: {error}")


if __name__ == "__main__":
    main()
