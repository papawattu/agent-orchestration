#!/usr/bin/env python3
"""Send a tmux message to pane(s) on the remote host via ssh, quoting-safely.

Why: a message containing em-dashes / arrows / middle-dots inside a nested
`ssh '... tmux send-keys ...'` breaks the outer bash quoting (syntax error) and
the message never lands. This script base64-encodes the brief and ships it to
the remote host, so Unicode in the brief is safe.

Sends SUBMIT BY DEFAULT: the brief is sent with `send-keys -l`, then a short
settle, then a real Enter — because `send-keys -l` alone only *inserts* the
text and never submits, so a brief without an Enter never reaches the agent.
Pass --noenter to insert the text without submitting (e.g. to edit a line the
agent is mid-typing). Settle is 250 ms; override with RELAY_SEND_DELAY (ms)
or RELAY_SEND_DELAY=0 to disable (use a higher value for slow-rendering TUIs).

The remote target is read from the shared config (see scripts/load_config.py):
    ssh_target  -> env AGENT_SSH_TARGET  >  config.yaml  >  config.example.yaml
If this skill was copied away from the repo (so load_config.py can't be
found), AGENT_SSH_TARGET must be set. A placeholder target is an error.

Usage:
  python3 ssh_safe_send.py <pane>[,<pane>...] <message> [--noenter]

  <pane>      tmux target on the remote host: a pane id (%15) or a window
              target (main:build). Comma-separate several to fan one brief out
              to N builders in a single ssh round-trip. Resolve pane ids live:
                ssh <ssh_target> 'tmux list-panes -s -F "#{pane_id} #{window_name} #{pane_current_command}"'
  <message>   the brief/instruction (may contain Unicode; it's base64'd).
              An empty message with no --noenter sends just an Enter.
  --noenter   insert the text WITHOUT a trailing Enter.

Examples:
  python3 ssh_safe_send.py %15 'Open the PR now. Report the PR number + CI, then stop. Do NOT merge.'
  python3 ssh_safe_send.py main:b1,main:b2,main:b3 'Take slice 7. Open a PR. Do NOT merge.'
  python3 ssh_safe_send.py %15 'partial text' --noenter
"""
import base64
import os
import shlex
import subprocess
import sys
from pathlib import Path


def _load_target() -> str:
    """ssh_target via the shared loader if reachable, else AGENT_SSH_TARGET."""
    here = Path(__file__).resolve().parent
    for d in [here, *(p / "scripts" for p in here.parents)]:
        if (d / "load_config.py").is_file():
            sys.path.insert(0, str(d))
            import load_config  # noqa: E402

            return load_config.target()
    env = os.environ.get("AGENT_SSH_TARGET", "")
    if not env:
        raise ValueError(
            "load_config.py not found and AGENT_SSH_TARGET is unset; "
            "export AGENT_SSH_TARGET=user@host"
        )
    return env


def build_remote_script(panes, msg: str, noenter: bool, settle_ms: int) -> str:
    """The bash script run on the remote host (exposed for tests)."""
    b64 = base64.b64encode(msg.encode("utf-8")).decode("ascii")
    quoted = " ".join(shlex.quote(p) for p in panes)
    lines = [
        "set -euo pipefail",
        # Append a sentinel so $(...) doesn't strip trailing newlines.
        f"BRIEF=$(printf %s '{b64}' | base64 -d; printf x)",
        'BRIEF="${BRIEF%x}"',
        f"for pane in {quoted}; do",
        '  if [ -n "$BRIEF" ]; then tmux send-keys -t "$pane" -l -- "$BRIEF"; fi',
    ]
    if not noenter:
        if settle_ms > 0:
            lines.append(f"  sleep {settle_ms / 1000:.3f}")
        lines.append('  tmux send-keys -t "$pane" Enter')
    lines.append("done")
    return "\n".join(lines) + "\n"


def build_ssh_command(script: str) -> str:
    """Ship the script base64'd to a private mktemp file, run it, clean up."""
    b64 = base64.b64encode(script.encode("utf-8")).decode("ascii")
    return (
        'f=$(mktemp) || exit 1; '
        f"printf %s '{b64}' | base64 -d > \"$f\" && bash \"$f\"; "
        'rc=$?; rm -f "$f"; exit $rc'
    )


def main(argv=None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    noenter = "--noenter" in args
    args = [a for a in args if a != "--noenter"]
    if len(args) != 2:
        sys.stderr.write(__doc__)
        return 2
    panes = [p for p in args[0].split(",") if p]
    msg = args[1]
    if not panes:
        sys.stderr.write("no pane given\n")
        return 2
    if noenter and not msg:
        sys.stderr.write("nothing to send (empty message with --noenter)\n")
        return 2
    try:
        settle = int(os.environ.get("RELAY_SEND_DELAY", "250"))
        target = _load_target()
    except ValueError as e:  # ConfigError subclasses ValueError
        sys.stderr.write(f"ssh_safe_send: {e}\n")
        return 2

    script = build_remote_script(panes, msg, noenter, max(settle, 0))
    r = subprocess.run(
        ["ssh", target, build_ssh_command(script)], capture_output=True, text=True
    )
    sys.stdout.write(r.stdout)
    if r.returncode != 0:
        sys.stderr.write(r.stderr)
    return r.returncode


if __name__ == "__main__":
    sys.exit(main())
