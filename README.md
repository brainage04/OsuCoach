# OsuCoach

OsuCoach reads local osu!lazer standard sessions and suggests practice maps. It uses runtime logs, a temporary copy of `client.realm` and stored beatmap and replay files. It does not connect to the game or the network.

## Features

- Track retries, completed runs, selected maps and saved mod settings.
- Compare timing, estimated aim and tapping misses, and pp gaps by difficulty.
- Rank installed maps for speed, aim, hybrid practice or another FC attempt.

## Setup

On x86-64 Linux, use `pkgs.callPackage ./default.nix { game = "${extractedLazer}/usr/bin"; }` with the extracted lazer AppImage. The directory must contain the game DLLs and `librealm-wrappers.so`.

For development, install Python 3.11 or newer, .NET 10, procps and lsof. From the repo root, with `GAME` set to the absolute directory above:

```sh
export GAME LD_LIBRARY_PATH="$GAME:$LD_LIBRARY_PATH"
dotnet build bridge -c Release
export OSU_COACH_BRIDGE="$PWD/bridge/bin/Release/net10.0/Bridge.dll"
pip install -e . pytest
pytest
```

## Usage

```sh
osu-coach ingest
osu-coach session --last
osu-coach report --days 30
osu-coach suggest --mode hybrid --count 15
osu-coach watch
```

`OSU_DATA_DIR` and `OSU_COACH_DB` default to `osu` and `osu-coach/activity.db` under your XDG data directory. Set `OSU_USER_ID` to exclude other players’ saved replays from reports and record daily local play counts and mean accuracy. Local data does not include global rank or account pp. Set `OSU_COACH_ROTATION` to comma-separated beatmap IDs to prioritise normal-CS practice.

Close lazer and keep it closed during `osu-coach sync-collection`. This command backs up `client.realm` beside the original and replaces only the membership of `00 Today's Practice`. Use `--name` to select another collection.

## Reading the report

Logs show overlay openings, not the settings on every abandoned run. The session counts attempts on known standard maps. A chain ends at results or a map change. Replay timing uses circle and slider heads. Stacking, slider paths and notelock can affect the estimates. Slider breaks count recorded tick misses and combo breaks. The FC estimate converts misses to 300s and restores combo and slider hits in rosu-pp-py. It is not a prediction of awarded pp.
