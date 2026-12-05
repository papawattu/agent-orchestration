#!/usr/bin/env python3
"""Run any tmux_local.sh command on the REMOTE host, over one ssh hop.

Remote mode's equivalent of tmux_local.sh — same commands, same arguments:
  python3 tmux_remote.py reorder b1=0 b2=1 b3=2 review=3
  python3 tmux_remote.py multi b1 b2 b3 -- "Take slice 7. Open a PR. Do NOT merge."
  python3 tmux_remote.py status build
  python3 tmux_remote.py back b2 40
  python3 tmux_remote.py panes

How: tmux_local.sh is streamed to `ssh <target> bash -s` on stdin, preceded
by a `set -- <args>` line. The arguments are POSIX-quoted inside that stdin
script, so the remote login shell only ever parses the fixed string
`bash -s` — Unicode and quotes in a brief can't hit the nested-ssh quoting
trap. Nothing needs to be installed on the remote host (just bash + tmux).

Target: ssh_target from the shared config (env AGENT_SSH_TARGET > config.yaml
> config.example.yaml); a placeholder is an error. TMUX_LOCAL_SESSION and
TMUX_LOCAL_DELAY, if set locally, are forwarded to the remote run.
"""
import os
import shlex
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
TMUX_LOCAL = HERE / "tmux_local.sh"
FORWARD_ENV = ("TMUX_LOCAL_SESSION", "TMUX_LOCAL_DELAY")

sys.path.insert(0, str(HERE))
from ssh_safe_send import _load_target  # noqa: E402


def build_script(args, env=None) -> str:
    """The stdin script for `bash -s` on the remote host (exposed for tests)."""
    env = os.environ if env is None else env
    lines = [
        f"export {k}={shlex.quote(env[k])}" for k in FORWARD_ENV if env.get(k)
    ]
    lines.append("set -- " + " ".join(shlex.quote(a) for a in args))
    return "\n".join(lines) + "\n" + TMUX_LOCAL.read_text(encoding="utf-8")


def main(argv=None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if not args or args[0] in ("help", "-h", "--help"):
        # Usage is the same as tmux_local.sh; show its header (run locally).
        return subprocess.run(["bash", str(TMUX_LOCAL), "help"]).returncode
    try:
        target = _load_target()
    except ValueError as e:
        sys.stderr.write(f"tmux_remote: {e}\n")
        return 2
    script = build_script(args)
    # stdout/stderr pass straight through, so captures read like local ones.
    return subprocess.run(
        ["ssh", target, "bash -s"], input=script.encode("utf-8")
    ).returncode


if __name__ == "__main__":
    sys.exit(main())
