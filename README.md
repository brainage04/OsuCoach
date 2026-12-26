# OsuCoach

OsuCoach reads local osu!lazer standard sessions and suggests practice maps. It uses runtime logs, a temporary copy of `client.realm` and stored beatmap and replay files. It does not connect to the game or the network.

## Features

- Track retries, completed runs, selected maps and saved mod settings.
- Compare timing, estimated aim and tapping misses, and pp gaps by difficulty.
- Rank installed maps for speed, aim, hybrid practice or another FC attempt.
- Compare tap timing and hand movement with replay misses using optional local sensors.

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

Run the sensor state model with `PYTHONPATH=src bun test tests/player.test.js` after installing `@anomaly/tear` with Bun.

## Usage

```sh
osu-coach ingest
osu-coach session --last
osu-coach report --days 30
osu-coach forensics --last
osu-coach forensics --title "Blue" --limit 6
osu-coach suggest --mode hybrid --count 15
osu-coach watch
```

`OSU_DATA_DIR` and `OSU_COACH_DB` default to `osu` and `osu-coach/activity.db` under your XDG data directory. Set `OSU_USER_ID` to exclude other players’ saved replays from reports and record daily local play counts and mean accuracy. Local data does not include global rank or account pp. Set `OSU_COACH_ROTATION` to comma-separated beatmap IDs to prioritise normal-CS practice.

Close lazer and keep it closed during `osu-coach sync-collection`. This command backs up `client.realm` beside the original and replaces only the membership of `00 Today's Practice`. Use `--name` to select another collection.

## Practice in neomod

Run `neosu --drill` with the patched launcher to start practice. The launcher runs `osu-coach drills` and loads the first section. Press Tab to skip a section, F8 to toggle voice cues or Esc to return to the menu.

`osu-coach drills --count 8` ranks sections by how often you missed different notes across plays. It alternates sharp jumps and streams from installed standard maps with AR 9 or higher and CS 3–4. It excludes tech and double spam by title, difficulty and tags. The queue uses map timestamps, not playback time.

The game starts jumps at 1.35x and streams at 1.30x with Hidden, No Fail and ScoreV2. Zero or one miss raises the speed by 0.05x. Clear a section at 1.50x to advance. Four or more misses lower the speed. Otherwise you repeat at the same speed.

`osu-coach drill --stamina` builds a queue from quarter-beat streams in installed standard maps at AR 9 or higher. Use `--target-bpm` to scale all three zones from the default goal of 270 BPM. Choose 7 to 10 sections with `--count`. Use `--mods NM` to turn off Hidden.

1. Base: Hold 97% accuracy over 50 seconds of map time. A second gallop slows you down.
2. Threshold: Hold 96% over 40 seconds.
3. Target: Hold 96% over 25 seconds at the goal tempo. Speed caps at 1.50x.

A doubletap slows you down in any zone. In zones 2 and 3, the first sustained gallop also slows you down. The game counts a gallop when one hand stays slower across 32 taps. If the pattern continues, it counts another every 27 taps. The log counts every uneven six-tap window.

If you fall short by up to two percentage points, repeat the section. A larger gap or too many misses slows you down.

The queue and attempt log live in `osu-coach/drills.json` and `osu-coach/drills.jsonl` under your XDG data directory. Run `osu-coach ingest-drills` and `osu-coach report` to see progress. `ingest` and `watch` also read completed attempts.

The patch targets [neomod v45.05](https://github.com/neomodnet/neomod/tree/v45.05) under GPL-3.0. Apply `neomod-patch/drill.patch` with `patch -p1`, copy `neomod-patch/Drill.h` into `src/App/Neomod/` and install the output of `neomod-patch/voices.nix` as `drill/` beside the executable. Run `bun test tests/drill.test.js` with a C++20 compiler and Tear installed. On NixOS, `tests/drill-smoke.sh CLIENT_DIRECTORY EMPTY_OUTPUT_DIRECTORY` runs a silent chart in an isolated X server.

## Local sensors

Install PipeWire `pw-record`, `v4l2-ctl` and util-linux `setpriv`. The Nix package includes them. Both devices are off by default.

```sh
osu-coach sensors-check --enable-mic --enable-cam
osu-coach watch --enable-mic --enable-cam
```

The check samples the selected devices for two seconds. Use `--seconds` to change the duration. Select a PipeWire node with `--mic-device` or a camera with `--cam-device` (default `/dev/video0`). The environment variables are `OSU_COACH_MIC_DEVICE` and `OSU_COACH_CAM_DEVICE`.

Point the camera down at a contrasting surface with your wrists at the bottom. Set `--aim-roi` and `--tap-roi` to `left,top,right,bottom` as fractions of the frame. Both use the full frame by default. For example, use `--aim-roi 0,0,0.5,1 --tap-roi 0.5,0,1,1` for side-by-side hands.

`watch` starts on a new SoloPlayer gameplay clock and stops on pause, exit or results. It analyzes each continuous stretch separately. Temporary recordings disappear after analysis. `watch --keep-clips` saves raw mono 16 kHz signed 16-bit PCM and 160×120 YUYV video at 15 fps under `clips` beside the database.

Gallop compares odd and even intervals below 120 ms. Ratios near 1 indicate even taps. Tap RMS compares late impacts with early ones. Quiet gaps over eight seconds and sudden silhouette shifts are clues, not measurements of breathing, tension or grip. Background noise, lighting and other objects can distort them. Replay comparisons use log seeks and a two-second window before misses.

## Reading the report

`ingest` and `watch` backfill saved manual replays automatically. `forensics` compares plays of the same difficulty at the same rate and circle size. Rolling UR uses 15 seconds of active play. Breaks, spinners, gaps over 1.5 seconds and time outside the map do not count toward travel or extra taps. The path ratio compares cursor travel with straight lines between heads, so slider movement can raise it even on a clean play.

`miss_events` stores estimated causes by score and zero-based object index. Offsets use real milliseconds. `replay_analysis.mash_events` lists each burst as `[start map ms, end map ms, taps]`. A burst flags excess taps or erratic timing. It cannot tell whether you mashed intentionally.

Logs show overlay openings, not the settings on every abandoned run. The session counts attempts on known standard maps. A chain ends at results or a map change. Replay timing uses circle and slider heads. Stacking, slider paths and notelock can affect the estimates. Slider breaks count recorded tick misses and combo breaks. The FC estimate converts misses to 300s and restores combo and slider hits in rosu-pp-py. It is not a prediction of awarded pp.
