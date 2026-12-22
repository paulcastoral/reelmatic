#!/bin/zsh
# Grab Video Bits — runner for the Finder Quick Actions.
#   grab.sh visuals|edit <video files…>
MODE="${1:-visuals}"; shift
HERE="${0:A:h}"
OUT="$HOME/Movies/Video Bits"
LOG="$OUT/vidgrab.log"
mkdir -p "$OUT"
export PATH="$HOME/.local/bin:$HOME/.cargo/bin:/opt/homebrew/bin:/usr/local/bin:$PATH"

note() { osascript -e "display notification \"$2\" with title \"Video Bits\" subtitle \"$1\"" >/dev/null 2>&1; }

if ! command -v ffmpeg >/dev/null; then
  note "Needs ffmpeg" "Run: brew install ffmpeg"; open -a TextEdit "$LOG" 2>/dev/null
  echo "ffmpeg not found — install it with: brew install ffmpeg" >> "$LOG"; exit 1
fi
if ! command -v uv >/dev/null; then
  echo "uv not found — installing…" >> "$LOG"
  curl -LsSf https://astral.sh/uv/install.sh | sh >> "$LOG" 2>&1
  export PATH="$HOME/.local/bin:$PATH"
fi

n=$#
note "Grabbing ($MODE)…" "$n video$([[ $n -gt 1 ]] && echo s) — this can take a few minutes"
{
  echo "=== $(date)  mode=$MODE"
  uv run --quiet "$HERE/vidgrab.py" --mode "$MODE" --out "$OUT" "$@"
} > "$LOG.tmp" 2>&1
rc=$?
cat "$LOG.tmp" >> "$LOG"
dest=$(grep '^OUTDIR' "$LOG.tmp" | tail -1 | cut -f2)
summary=$(grep '^✓' "$LOG.tmp" | tail -1 | cut -c3- | cut -d'→' -f1)
rm -f "$LOG.tmp"
if [[ $rc -eq 0 && -n "$dest" ]]; then
  note "Done" "$summary"
  open "$dest"
else
  note "Something went wrong" "See vidgrab.log in Movies/Video Bits"
  open -R "$LOG"
fi
