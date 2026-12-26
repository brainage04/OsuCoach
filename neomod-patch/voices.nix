{ runCommand, espeak-ng }:
runCommand "neosu-drill-voices" { nativeBuildInputs = [ espeak-ng ]; } ''
  mkdir -p "$out"
  cue() {
    espeak-ng -v en-us -s 190 -p 34 -w "$out/$1.wav" "$2"
  }
  cue left-early 'Left early! Hold on the circle.'
  cue gallop 'Galloping! Even out.'
  cue doubletap 'Stop double tapping!'
  cue level-up 'Clean! Speed up.'
  cue slow-down 'Slow down. Get it right.'
  cue drill-cleared 'Drill cleared!'
''
