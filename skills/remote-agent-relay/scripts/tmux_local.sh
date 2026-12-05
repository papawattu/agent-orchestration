#!/usr/bin/env bash
# tmux_local — drive tmux panes on THIS host (no ssh hop).
#
# Use when the orchestrator (this script's caller) and the agent panes run in
# the SAME tmux server on the SAME host. No ssh, no base64, no quoting traps —
# local `tmux send-keys -l` is safe for any bytes.
#
# Targets by WINDOW NAME (not index) so pane renumbering is a non-issue:
#   tmux_local.sh status  <window>                # live screen of <window>
#   tmux_local.sh back    <window> [lines]        # scrollback (default 200)
#   tmux_local.sh send    <window> [--noenter] <msg...>  # brief + submit (Enter)
#   tmux_local.sh enter   <window>                # send a bare Enter
#   tmux_local.sh select  <window> <opt>          # pick a numbered option (+Enter)
#   tmux_local.sh pipeon  <window> <file>         # tee the pane's output to <file>
#   tmux_local.sh pipeoff <window>                # stop the tee
#   tmux_local.sh interrupt <window>              # send C-c to a pane
#   tmux_local.sh panes                           # list all panes (id/name/cmd)
#   tmux_local.sh kill    <window>                # close the window
#   tmux_local.sh multi   <win>... -- <brief...>  # fan one brief out to N windows
#   tmux_local.sh reorder <name>[=<idx>]...       # rename + move windows into this order
#
# <window> is a tmux target: a bare name ("build", "b1" -> <session>:<name>),
# a qualified target ("main:build", "main:build.0"), or a pane id ("%15").
# Window names are stable; pane ids churn — prefer names.
#
# Env: TMUX_LOCAL_SESSION — session for bare names. Default: the session this
#        script is running in (when called from inside tmux), else "main".
#      TMUX_LOCAL_DELAY   (ms, default 250) — settle before the trailing Enter.
set -euo pipefail

# Session for bare window names: explicit override, else the caller's own
# session (so an orchestrator window drives its sibling windows), else "main".
SESSION="${TMUX_LOCAL_SESSION:-}"
if [[ -z "$SESSION" && -n "${TMUX:-}" && -n "${TMUX_PANE:-}" ]]; then
  SESSION="$(tmux display-message -p -t "$TMUX_PANE" '#{session_name}' 2>/dev/null || true)"
fi
SESSION="${SESSION:-main}"
# `send-keys -l` injects the whole line into the pane's input buffer in one
# shot; for long briefs the Enter can arrive before the TUI has parsed the
# preceding characters. A short settle fixes that. TMUX_LOCAL_DELAY=0 disables.
SEND_DELAY="${TMUX_LOCAL_DELAY:-250}"
[[ "$SEND_DELAY" =~ ^[0-9]+$ ]] || { echo "TMUX_LOCAL_DELAY must be ms (integer)" >&2; exit 2; }

resolve_target() {
  # Bare window name -> <session>:<name>; anything qualified passes through.
  local w="$1"
  case "$w" in
    %*|*:*) printf '%s\n' "$w" ;;
    *)      printf '%s\n' "${SESSION}:${w}" ;;
  esac
}

# send_into <window> [--noenter] <text...> [--noenter]
# Inject <text> literally (any bytes), then — UNLESS --noenter — settle and
# send a real Enter so the TUI submits the line. `send-keys -l` alone only
# inserts the text; it never submits.
send_into() {
  local w="$1"; shift
  local noenter=0
  if [[ "${1:-}" == "--noenter" ]]; then noenter=1; shift; fi
  if [[ $# -gt 0 && "${!#}" == "--noenter" ]]; then noenter=1; set -- "${@:1:$#-1}"; fi
  [[ "${1:-}" == "--" ]] && shift
  local text="$*"
  local t
  t="$(resolve_target "$w")"
  # `--` ends tmux's option parsing so a brief starting with "-" is still text.
  if [[ -n "$text" ]]; then tmux send-keys -t "$t" -l -- "$text"; fi
  if [[ "$noenter" -eq 0 ]]; then
    if [[ "$SEND_DELAY" -gt 0 ]]; then
      sleep "$(awk -v ms="$SEND_DELAY" 'BEGIN{printf "%.3f", ms/1000}')"
    fi
    tmux send-keys -t "$t" Enter
  fi
}

usage() {
  # $0 isn't a file when streamed over ssh (`bash -s`, via tmux_remote.py).
  if [[ -f "$0" ]]; then
    awk 'NR==1{next} /^#/{sub(/^# ?/, ""); print; next} {exit}' "$0"
  else
    echo "usage: see the header of tmux_local.sh"
  fi
}

cmd="${1:-help}"; shift || true
case "$cmd" in
  panes)
    tmux list-panes -s -t "$SESSION" -F "#{pane_id}  #{session_name}:#{window_index} #{window_name}  [#{pane_current_command}]"
    ;;
  status)
    tmux capture-pane -p -t "$(resolve_target "${1:?window}")"
    ;;
  back)
    lines="${2:-200}"
    tmux capture-pane -p -t "$(resolve_target "${1:?window}")" -S "-${lines}"
    ;;
  send)
    w="${1:?window}"; shift
    send_into "$w" "$@"
    ;;
  enter)
    tmux send-keys -t "$(resolve_target "${1:?window}")" Enter
    ;;
  select)
    w="${1:?window}"; opt="${2:?option}"
    send_into "$w" "$opt"
    ;;
  pipeon)
    w="${1:?window}"; f="${2:?file}"
    tmux pipe-pane -t "$(resolve_target "$w")" -o "cat >> $(printf '%q' "$f") 2>&1"
    ;;
  pipeoff)
    tmux pipe-pane -t "$(resolve_target "${1:?window}")"
    ;;
  interrupt)
    tmux send-keys -t "$(resolve_target "${1:?window}")" C-c
    ;;
  kill)
    tmux kill-window -t "$(resolve_target "${1:?window}")"
    ;;
  multi)
    # Send the SAME brief to several windows: `multi b1 b2 b3 -- "Open PRs..."`.
    windows=()
    while [[ $# -gt 0 && "$1" != "--" ]]; do windows+=("$1"); shift; done
    [[ $# -gt 0 ]] && shift   # the `--`
    if [[ ${#windows[@]} -lt 1 || $# -lt 1 ]]; then
      echo "usage: tmux_local.sh multi <win>... -- <brief...>" >&2
      exit 2
    fi
    brief="$*"
    for w in "${windows[@]}"; do
      printf '[->] %s: %s\n' "$w" "$brief"
      send_into "$w" "$brief"
    done
    ;;
  reorder)
    # Put windows in a fixed order at the START of the loop, so names and tab
    # order are predictable: `reorder b1=0 b2=1 b3=2 review=3` or `reorder b1 b2 review`.
    #   name=idx  rename the window currently at index idx to <name>
    #   name      an existing window with that (unique) name
    # The listed windows are then MOVED to the front in argument order; any
    # other windows follow in their current order. Indices end up contiguous
    # from the session's base-index. Everything is validated first.
    [[ $# -lt 1 ]] && { echo "usage: tmux_local.sh reorder <name>[=<idx>]..." >&2; exit 2; }
    TAB=$'\t'
    win_fmt="#{window_index}${TAB}#{window_id}${TAB}#{window_name}"
    listing="$(tmux list-windows -t "$SESSION" -F "$win_fmt")"
    ids=(); names=()
    for p in "$@"; do
      if [[ "$p" =~ ^([^=]+)=([0-9]+)$ ]]; then
        name="${BASH_REMATCH[1]}"; idx="${BASH_REMATCH[2]}"
        id="$(awk -F'\t' -v i="$idx" '$1 == i { print $2 }' <<<"$listing")"
        [[ -n "$id" ]] || { echo "reorder: no window at index $idx in session $SESSION" >&2; exit 2; }
      elif [[ -n "$p" && "$p" != *=* ]]; then
        name="$p"
        id="$(awk -F'\t' -v n="$name" '$3 == n { print $2 }' <<<"$listing")"
        n_found=0; [[ -n "$id" ]] && n_found="$(wc -l <<<"$id" | tr -d ' ')"
        [[ "$n_found" -eq 1 ]] \
          || { echo "reorder: need exactly one window named '$name' in session $SESSION (found $n_found)" >&2; exit 2; }
      else
        echo "reorder: bad argument '$p' (want name or name=idx)" >&2; exit 2
      fi
      for seen in "${ids[@]+"${ids[@]}"}"; do
        [[ "$seen" == "$id" ]] && { echo "reorder: '$p' names a window already listed" >&2; exit 2; }
      done
      ids+=("$id"); names+=("$name")
    done
    # Rename by window id (stable), so no temp names are needed.
    for k in "${!ids[@]}"; do
      tmux rename-window -t "${ids[$k]}" "${names[$k]}"
    done
    # Close any index gaps, then place every window with swaps. Swaps never
    # leave a gap, so this is safe with `renumber-windows on`.
    tmux move-window -r -t "$SESSION"
    order=("${ids[@]}")
    while IFS="$TAB" read -r _ id; do
      listed=0
      for seen in "${ids[@]}"; do [[ "$seen" == "$id" ]] && listed=1; done
      [[ "$listed" -eq 1 ]] || order+=("$id")
    done < <(tmux list-windows -t "$SESSION" -F "#{window_index}${TAB}#{window_id}")
    base="$(tmux list-windows -t "$SESSION" -F '#{window_index}' | sort -n | head -n 1)"
    for k in "${!order[@]}"; do
      target=$((base + k))
      cur="$(tmux list-windows -t "$SESSION" -F "#{window_index}${TAB}#{window_id}" \
        | awk -F'\t' -v i="$target" '$1 == i { print $2 }')"
      if [[ "$cur" != "${order[$k]}" ]]; then
        tmux swap-window -d -s "${order[$k]}" -t "$cur"
      fi
    done
    tmux list-windows -t "$SESSION" -F "  #{window_index}  #{window_name}  [#{pane_current_command}]"
    ;;
  help|-h|--help)
    usage
    ;;
  *)
    echo "tmux_local.sh: unknown command '$cmd'" >&2
    usage >&2
    exit 2
    ;;
esac
