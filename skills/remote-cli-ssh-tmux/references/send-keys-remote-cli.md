# send-keys / base64 quoting patterns (remote CLI over SSH)

The full quoting-safe patterns for sending input to a remote tmux pane over
ssh. This is the reference for `scripts/ssh_safe_send.py` (in the
`remote-agent-relay` skill) and for any inline send.

## Rule 1: Plain-ASCII in inline sends

If you type the brief inline (not via the script), use:
- hyphens (`-`) not em-dashes (`—`)
- `->` not `→`
- avoid middle-dots (`·`) and other non-ASCII

Unicode in a nested `ssh '… tmux send-keys -l "…" …'` breaks the outer bash
quoting. The message silently never lands (no error, just a no-op).

## Rule 2: Base64 the script for anything multi-line

A multi-line `bash`/`awk` script piped straight through `ssh '…'` gets mangled
by two quote layers (bash on the local side, bash on the remote side). The
pattern:

```python
import base64, subprocess, sys

# 1. base64 the script in-process (portable: GNU `base64 -w0` doesn't exist on macOS).
b64 = base64.b64encode(remote_script.encode("utf-8")).decode("ascii")

# 2. Ship it to a private mktemp file on the remote host, run it, clean up
#    (a fixed /tmp path would collide between concurrent sends).
target = load_config.target()  # errors on an unset / placeholder ssh_target
ssh_cmd = (
    'f=$(mktemp) || exit 1; '
    f"printf %s '{b64}' | base64 -d > \"$f\" && bash \"$f\"; "
    'rc=$?; rm -f "$f"; exit $rc'
)
r = subprocess.run(["ssh", target, ssh_cmd], capture_output=True, text=True)
print(r.stdout, end="")
if r.returncode != 0:
    sys.stderr.write(r.stderr)
    sys.exit(r.returncode)
```

For a **Python** script there's a simpler route: pipe it to the remote
interpreter, `ssh <ssh_target> 'cd <repo_path> && python3 -' < script.py`.

The remote script itself uses `tmux send-keys -t "$pane" -l -- "$BRIEF"`
(literal mode — no key interpretation; `--` so a brief starting with `-` is
still text), so the decoded brief is sent byte-for-byte.

## Rule 3: The safe-send for a single message

For a brief (not a multi-line script), use the bundled script — it builds the
remote script above for you:

```bash
python3 remote-agent-relay/scripts/ssh_safe_send.py <pane>[,<pane>...] '<brief>' [--noenter]
```

It sends the text, settles (`RELAY_SEND_DELAY`, default 250 ms), then a real
Enter — unless `--noenter`. Comma-separated panes fan the brief out in one ssh
round-trip; an empty brief sends just an Enter (e.g. to accept a default).
To pick a numbered menu option, send the option text: `ssh_safe_send.py %15 2`.

## Resolving pane ids

Pane ids churn — always resolve live:
```bash
ssh <ssh_target> 'tmux list-panes -s -F "#{pane_id} #{window_name} #{pane_current_command}"'
```
Find the pane whose `window_name` matches the role (build / review) and whose
command is the agent's TUI. Do **not** hardcode a pane id from a previous turn.

## Common failure modes

| Symptom | Cause | Fix |
|---------|-------|-----|
| Message never lands, no error | Unicode in inline send-keys broke quoting | Use the base64 path or plain-ASCII. |
| `no such pane` | Pane-id churn (pane closed/reopened) | Re-resolve pane ids live. |
| Script mangled on remote | Multi-line script piped through nested ssh | Base64 the script, don't pipe it raw. |
| `permission denied` on worktree remove | Root-owned build artifacts | `sudo rm -rf <path> && git worktree prune`. |
| Same screen across two captures | Agent stuck (network hang, rate limit) | Flag to owner; consider a fresh pane. |
