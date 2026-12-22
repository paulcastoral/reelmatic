#!/bin/zsh
# Opens Reelmatic in its own window (with any videos passed in).
# If it's already running, the videos are added to the open window and it comes to the front.
# Set VIDEO_PICKER_BROWSER=1 to use a browser tab instead.
HERE="${0:A:h}"
export PATH="$HOME/.local/bin:$HOME/.cargo/bin:/opt/homebrew/bin:/usr/local/bin:$PATH"
mkdir -p "$HOME/Movies/Video Bits"
LOG="$HOME/Movies/Video Bits/picker.log"
MODE="--app"; [[ -n "$VIDEO_PICKER_BROWSER" ]] && MODE=""
note() { osascript -e "display notification \"$1\" with title \"Reelmatic\"" >/dev/null 2>&1; }
command -v ffmpeg >/dev/null || { note "Needs ffmpeg — run: brew install ffmpeg"; exit 1; }
if ! command -v uv >/dev/null; then
  curl -LsSf https://astral.sh/uv/install.sh | sh >> "$LOG" 2>&1
  export PATH="$HOME/.local/bin:$PATH"
fi
if [[ -n "$MODE" ]] || ! curl -s -m 1 http://127.0.0.1:8766/api/state >/dev/null 2>&1; then
  # app mode always goes through here: it adds videos to the open window, or opens one
  # (replacing an older copy that was running in a browser tab)
  echo "=== $(date) — opening picker $MODE $*" >> "$LOG"
  nohup uv run --quiet "$HERE/picker.py" $MODE "$@" >> "$LOG" 2>&1 &
  curl -s -m 1 http://127.0.0.1:8766/api/state >/dev/null 2>&1 || note "Opening… (the first launch after an update takes a minute)"
else
  uv run --quiet "$HERE/picker.py" "$@" >> "$LOG" 2>&1          # browser mode: hand the videos to the open tab
fi
