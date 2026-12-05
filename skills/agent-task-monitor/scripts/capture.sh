#!/usr/bin/env bash
# agent-task capture — read-only snapshot of an agent TUI running in tmux.
#
# Remote (runs on the remote host, piped over SSH; args go after `--`):
#   ssh <ssh_target> 'bash -s'                       < capture.sh
#   ssh <ssh_target> 'bash -s -- main:build 250'     < capture.sh
# Local:
#   bash capture.sh [TARGET] [SCROLLBACK_LINES]
#
# Generic: works for any long-running TUI in tmux. Without TARGET it picks, in
# the first session, the first window named like a builder (build, b<N>,
# agent, coding), else one named review, else the session's first window.
# Prints four blocks: ===TARGET=== (chosen), ===META=== (window/pane/cmd),
# ===SCREEN=== (live pane), ===SCROLLBACK=== (last N lines).
#
# POSIX-only (bash, awk, tmux) -> linux/macos.
set -euo pipefail

TARGET="${1:-}"
SCROLLBACK_LINES="${2:-150}"

if [[ -z "$TARGET" ]]; then
  SESSION="$(tmux list-sessions -F '#{session_name}' | head -n 1)"
  [[ -n "$SESSION" ]] || { echo "no tmux sessions running" >&2; exit 1; }
  WINDOW="$(tmux list-windows -t "$SESSION" -F '#{window_index} #{window_name}' | awk '
    first == ""                                       { first = $1 }
    build == ""  && $2 ~ /^(build|b[0-9]+|agent|coding)/ { build = $1 }
    review == "" && $2 ~ /^review/                     { review = $1 }
    END { print (build != "" ? build : (review != "" ? review : first)) }')"
  TARGET="${SESSION}:${WINDOW}"
fi

echo "===TARGET==="
echo "$TARGET"

echo "===META==="
tmux list-panes -t "$TARGET" \
  -F "#{session_name}:#{window_index}.#{pane_index} #{window_name} [#{pane_current_command}]#{?pane_active, (active),}"

echo "===SCREEN==="
tmux capture-pane -p -t "$TARGET"

echo "===SCROLLBACK==="
tmux capture-pane -p -t "$TARGET" -S "-${SCROLLBACK_LINES}"
