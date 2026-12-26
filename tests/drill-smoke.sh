#!/usr/bin/env bash
set -euo pipefail
client=$(realpath "${1:?Path to the neomod installation}")
proof=$(realpath "${2:?Empty output directory}")
mode=${3:-drill}
if [[ -n $(ls -A "$proof") ]]; then echo "Expected an empty directory: $proof" >&2; exit 1; fi
mkdir -p "$proof/cfg" "$proof/Songs/Timing"
cat > "$proof/cfg/override.cfg" <<'EOF'
osu_folder /practice/
songs_folder /practice/Songs/
fps_max 120
fps_max_menu 60
fullscreen 0
letterboxing 0
EOF
chart="$proof/Songs/Timing/Timing.osu"
cat > "$chart" <<'EOF'
osu file format v14

[General]
AudioFilename: silence.mp3
Mode: 0

[Metadata]
Title:Timing
Artist:Practice
Creator:Coach
Version:Alternating
BeatmapID:0
BeatmapSetID:-1

[Difficulty]
HPDrainRate:5
CircleSize:4
OverallDifficulty:8
ApproachRate:9
SliderMultiplier:1.4
SliderTickRate:1

[TimingPoints]
0,500,4,2,0,70,1,0

[HitObjects]
64,96,1000,1,0,0:0:0:0:
EOF
for ((ms=30000; ms<=48000; ms+=500)); do
  printf '256,192,%s,1,0,0:0:0:0:\n' "$ms" >> "$chart"
done
ffmpeg -nostdin -loglevel error -f lavfi -i anullsrc -t 50 "$proof/Songs/Timing/silence.mp3"
md5=$(md5sum "$chart" | cut -d' ' -f1)
cat > "$proof/queue.json" <<EOF
{"version":1,"voice_callouts":true,"drills":[{"id":"timing","md5":"$md5","title":"Timing","diff":"Alternating","focus":"aim_left_early","start_ms":30000,"end_ms":40000,"mods":["HD"],"start_speed":1.35,"target_speed":1.50,"step":0.05,"pass_max_misses":1,"drop_min_misses":4}]}
EOF
if [[ $mode == stamina ]]; then
  jq '.drills[0] += {focus:"stamina_z1", mods:[], min_acc:0.97, max_gallops:1,
      max_doubles:0, pass_max_misses:20, drop_min_misses:21}' "$proof/queue.json" > "$proof/stamina.json"
  mv "$proof/stamina.json" "$proof/queue.json"
fi
# The X server, input, game and capture all live inside a new namespace without host audio devices or sockets.
env -u PULSE_SERVER -u PIPEWIRE_RUNTIME_DIR bwrap --unshare-all --die-with-parent --clearenv \
  --ro-bind /nix /nix --ro-bind /bin/sh /bin/sh --ro-bind /run/opengl-driver /run/opengl-driver \
  --ro-bind /run/current-system/sw /run/current-system/sw --dev /dev --proc /proc --tmpfs /tmp \
  --bind "$proof" /practice --chdir /practice --setenv HOME /practice --setenv PATH "$PATH" \
  --setenv DISPLAY :71 --setenv SDL_VIDEO_DRIVER x11 --setenv SDL_AUDIO_DRIVER dummy \
  --setenv LIBGL_ALWAYS_SOFTWARE 1 --setenv LP_NUM_THREADS 2 --setenv NEOMOD_EXTERNAL_UPDATE_PROVIDER 1 \
  --setenv LD_LIBRARY_PATH "${LD_LIBRARY_PATH-}" --setenv CLIENT "$client" --setenv MODE "$mode" \
  "$(command -v bash)" -eu <<'SANDBOX'
[[ ! -e /dev/snd && ! -e /run/user && ! -v PULSE_SERVER && ! -v PIPEWIRE_RUNTIME_DIR ]]
mkdir -m 1777 /tmp/.X11-unix
Xvfb :71 -screen 0 1280x720x24 -nolisten tcp -ac -displayfd 1 > display &
xpid=$!
trap 'kill "$xpid"' EXIT
for ((i=0; i<100; ++i)); do [[ -s display ]] && break; sleep .05; done
[[ -s display ]]
args=()
if [[ $MODE == drill || $MODE == stamina ]]; then args=(--drill /practice/queue.json --drill-log /practice/drills.jsonl); fi
"$CLIENT/neomod" -datadir /practice -multi -gl -width 1280 -height 720 "${args[@]}" > game.log 2>&1 &
pid=$!
trap 'kill "$pid" "$xpid" 2>/dev/null || true' EXIT
shot() { ffmpeg -nostdin -loglevel error -f x11grab -video_size 1280x720 -i :71 -frames:v 1 -threads 1 "$1.png"; }
sleep 3
kill -0 "$pid"
shot startup
if (( ${#args[@]} )); then
  for ((i=0; i<34; ++i)); do
    xdotool mousemove 640 360 sleep .065 mousemove 805 380 sleep .055
  done &
  input=$!
  sleep 1
  shot ghost
  wait "$input"
  sleep 3
  shot repeat
  xdotool key F8
  sleep .2
  shot voice
  xdotool key Escape
  sleep .5
  shot exit
  jq -e 'select(.drill_id == "timing" and .result == "step_down" and .speed == 1.35 and .misses == 20 and .aim_left_early > 0)' drills.jsonl
  if [[ $MODE == stamina ]]; then
    jq -e 'select(.zone == 1 and .acc == 0 and .gallop_events == 0)' drills.jsonl
    grep -F 'ZONE 1 1/1   NF V2' game.log
  fi
fi
SANDBOX
