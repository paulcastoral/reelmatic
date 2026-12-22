#!/bin/zsh
# Double-click to open Reelmatic.
/bin/zsh "${0:A:h}/open-picker.sh"
osascript -e 'tell application "Terminal" to close (every window whose name contains "Reelmatic")' >/dev/null 2>&1 &
exit 0
