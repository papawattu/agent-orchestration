#!/usr/bin/env python3
"""Tests for the helper scripts. Stdlib only:  python3 -m unittest discover tests

The tmux tests start a private tmux server (isolated via TMUX_TMPDIR) whose
panes run `cat`, so typed text shows once and a submitted line shows twice
(the typed echo + cat's output). ssh is stubbed to run the "remote" command
locally, so ssh_safe_send.py is exercised end to end against the same server.
"""
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
RELAY = ROOT / "skills" / "remote-agent-relay" / "scripts"
TMUX_LOCAL = RELAY / "tmux_local.sh"
SAFE_SEND = RELAY / "ssh_safe_send.py"
TMUX_REMOTE = RELAY / "tmux_remote.py"
CLASSIFIER = RELAY / "worktree_classifier.py"
CAPTURE = ROOT / "skills" / "agent-task-monitor" / "scripts" / "capture.sh"

sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(RELAY))
import load_config  # noqa: E402
import ssh_safe_send  # noqa: E402

HAVE_TMUX = shutil.which("tmux") is not None


def run(cmd, env=None, cwd=None, check=True):
    r = subprocess.run(cmd, env=env, cwd=cwd, capture_output=True, text=True)
    if check and r.returncode != 0:
        raise AssertionError(f"{cmd} failed ({r.returncode}):\n{r.stdout}\n{r.stderr}")
    return r


# --------------------------------------------------------------------------- #
class LoadConfigTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.saved = {k: os.environ.pop(k, None)
                      for k in [*load_config.ENV_OVERRIDES.values(), "AGENT_CONFIG"]}
        self.addCleanup(self._restore)

    def _restore(self):
        for k, v in self.saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v

    def write(self, text):
        p = Path(self.tmp.name) / "config.yaml"
        p.write_text(text, encoding="utf-8")
        os.environ["AGENT_CONFIG"] = str(p)
        return p

    def test_parser_handles_quotes_and_comments(self):
        p = self.write('a: "x # y"  # c\nb: plain # c\nc: \'q\'\nd: # only\n# x: 1\n')
        self.assertEqual(load_config._parse_simple_yaml(p),
                         {"a": "x # y", "b": "plain", "c": "q", "d": ""})

    def test_precedence_env_over_file_over_example(self):
        self.write('ssh_target: "dev@box"\nrepo_path: "~/r"\n')
        cfg = load_config.load()
        self.assertEqual(cfg["ssh_target"], "dev@box")
        self.assertEqual(cfg["github_owner"], "<owner>")  # from config.example.yaml
        os.environ["AGENT_SSH_TARGET"] = "ci@other"
        self.assertEqual(load_config.target(), "ci@other")

    def test_placeholder_target_is_an_error(self):
        self.write('ssh_target: "user@your-host"\n')
        with self.assertRaises(load_config.ConfigError):
            load_config.target()


# --------------------------------------------------------------------------- #
class SafeSendScriptTest(unittest.TestCase):
    def test_settle_formatting(self):
        for ms, want in [(250, "sleep 0.250"), (50, "sleep 0.050"),
                         (5, "sleep 0.005"), (1500, "sleep 1.500")]:
            s = ssh_safe_send.build_remote_script(["%1"], "hi", False, ms)
            self.assertIn(want, s)
        self.assertNotIn("sleep", ssh_safe_send.build_remote_script(["%1"], "hi", False, 0))
        self.assertNotIn("Enter", ssh_safe_send.build_remote_script(["%1"], "hi", True, 250))

    def test_pane_is_quoted(self):
        s = ssh_safe_send.build_remote_script(["%1; rm -rf ~"], "x", False, 0)
        self.assertIn("'%1; rm -rf ~'", s)


# --------------------------------------------------------------------------- #
@unittest.skipUnless(HAVE_TMUX, "tmux not installed")
class TmuxTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        d = Path(self.tmp.name)
        bindir = d / "bin"
        bindir.mkdir()
        # ssh stub: `ssh <target> <cmd>` -> run <cmd> locally with sh.
        stub = bindir / "ssh"
        stub.write_text('#!/bin/sh\nshift\nexec sh -c "$1"\n')
        stub.chmod(0o755)
        self.env = dict(os.environ)
        self.env.pop("TMUX", None)
        self.env.update(TMUX_TMPDIR=str(d), TMUX_LOCAL_DELAY="100",
                        RELAY_SEND_DELAY="100", AGENT_SSH_TARGET="test@stub",
                        PATH=f"{bindir}{os.pathsep}{os.environ['PATH']}")
        self.tmux("new-session", "-d", "-s", "main", "-n", "build", "-x", "200", "cat")
        self.tmux("new-window", "-t", "main:", "-n", "review", "cat")
        self.addCleanup(lambda: run(["tmux", "kill-server"], env=self.env, check=False))

    def tmux(self, *args):
        return run(["tmux", *args], env=self.env).stdout

    def local(self, *args, check=True):
        return run(["bash", str(TMUX_LOCAL), *args], env=self.env, check=check)

    def screen(self, target):
        return self.tmux("capture-pane", "-p", "-t", target)

    def wait_count(self, target, text, n, timeout=3.0):
        end = time.time() + timeout
        while time.time() < end:
            c = self.screen(target).count(text)
            if c >= n:
                time.sleep(0.2)
                return self.screen(target).count(text)
            time.sleep(0.05)
        return self.screen(target).count(text)

    # tmux_local.sh ---------------------------------------------------------
    def test_send_bare_and_qualified_targets_submit(self):
        self.local("send", "build", "hello-bare")
        self.local("send", "main:build", "hello-qual")
        self.local("send", "main:review.0", "hello-pane")
        self.assertEqual(self.wait_count("main:build", "hello-bare", 2), 2)
        self.assertEqual(self.wait_count("main:build", "hello-qual", 2), 2)
        self.assertEqual(self.wait_count("main:review", "hello-pane", 2), 2)

    def test_noenter_leading_and_trailing(self):
        self.local("send", "build", "--noenter", "stage-a")
        self.local("send", "build", "stage-b", "--noenter")
        time.sleep(0.4)
        s = self.screen("main:build")
        self.assertEqual((s.count("stage-a"), s.count("stage-b")), (1, 1))
        self.local("enter", "build")
        self.assertEqual(self.wait_count("main:build", "stage-astage-b", 2), 2)

    def test_brief_starting_with_dash_and_unicode(self):
        self.local("send", "build", "-x — → ·")
        self.assertEqual(self.wait_count("main:build", "-x — → ·", 2), 2)

    def test_multi(self):
        self.local("multi", "build", "review", "--", "fan", "out")
        self.assertEqual(self.wait_count("main:build", "fan out", 2), 2)
        self.assertEqual(self.wait_count("main:review", "fan out", 2), 2)

    def test_reorder_swaps_names(self):
        self.local("reorder", "review=0", "build=1")
        names = self.tmux("list-windows", "-t", "main", "-F", "#{window_index}=#{window_name}")
        self.assertEqual(names.split(), ["0=review", "1=build"])
        r = self.local("reorder", "x=9", check=False)
        self.assertEqual(r.returncode, 2)

    def windows(self, session="main"):
        out = self.tmux("list-windows", "-t", session, "-F", "#{window_index}=#{window_name}")
        return out.splitlines()

    def test_reorder_moves_windows(self):
        # main: 0=build 1=review 2=orch 3=b1  ->  b1, build, review first; orch after.
        self.tmux("new-window", "-t", "main:", "-n", "orch", "cat")
        self.tmux("new-window", "-t", "main:", "-n", "b1", "cat")
        build_id = self.tmux("display-message", "-p", "-t", "main:build", "#{window_id}").strip()
        r = self.local("reorder", "b1", "build", "review")
        self.assertEqual(self.windows(), ["0=b1", "1=build", "2=review", "3=orch"])
        self.assertIn("0  b1", r.stdout)
        # Windows are moved, not just renamed: the same window is now at index 1.
        self.assertEqual(self.tmux("display-message", "-p", "-t", "main:1", "#{window_id}").strip(), build_id)

    def test_reorder_rename_and_move_closes_gaps(self):
        # Indices 0=build 1=review, plus 5=x and 7=y (gaps) -> rename by index and order.
        self.tmux("new-window", "-t", "main:5", "-n", "x", "cat")
        self.tmux("new-window", "-t", "main:7", "-n", "y", "cat")
        self.local("reorder", "b2=7", "b1=5", "review")
        self.assertEqual(self.windows(), ["0=b2", "1=b1", "2=review", "3=build"])

    def test_reorder_respects_base_index_and_spaces(self):
        self.tmux("set-option", "-t", "main", "base-index", "1")
        self.tmux("new-window", "-t", "main:", "-n", "my agent", "cat")
        self.local("reorder", "my agent", "review")
        self.assertEqual(self.windows(), ["1=my agent", "2=review", "3=build"])

    def test_reorder_with_renumber_windows_on(self):
        self.tmux("set-option", "-t", "main", "renumber-windows", "on")
        self.tmux("new-window", "-t", "main:", "-n", "c", "cat")
        self.local("reorder", "c", "review", "build")
        self.assertEqual(self.windows(), ["0=c", "1=review", "2=build"])

    def test_reorder_errors_change_nothing(self):
        self.tmux("new-window", "-t", "main:", "-n", "build", "cat")  # duplicate name
        before = self.windows()
        for args in (["missing"], ["build"], ["review", "review"], ["review", "r2=1"],
                     ["=1"], ["x=9"]):
            r = self.local("reorder", *args, check=False)
            self.assertEqual(r.returncode, 2, args)
            self.assertEqual(self.windows(), before, args)

    def test_pipeon_path_with_space(self):
        log = Path(self.tmp.name) / "a log.txt"
        self.local("pipeon", "build", str(log))
        self.local("send", "build", "piped")
        self.wait_count("main:build", "piped", 2)
        self.local("pipeoff", "build")
        self.assertIn("piped", log.read_text(errors="replace"))

    # ssh_safe_send.py (ssh stubbed) ---------------------------------------
    def safe_send(self, *args, env=None):
        return run([sys.executable, str(SAFE_SEND), *args], env=env or self.env, check=False)

    def test_safe_send_unicode_multi_pane(self):
        r = self.safe_send("main:build,main:review", "Open PR — then stop → ok")
        self.assertEqual(r.returncode, 0, r.stderr)
        for t in ("main:build", "main:review"):
            self.assertEqual(self.wait_count(t, "Open PR — then stop → ok", 2), 2)

    def test_safe_send_noenter(self):
        self.assertEqual(self.safe_send("main:build", "staged", "--noenter").returncode, 0)
        time.sleep(0.4)
        self.assertEqual(self.screen("main:build").count("staged"), 1)
        self.assertEqual(self.safe_send("main:build", "").returncode, 0)  # bare Enter
        self.assertEqual(self.wait_count("main:build", "staged", 2), 2)

    def test_safe_send_rejects_placeholder(self):
        env = dict(self.env, AGENT_SSH_TARGET="user@your-host")
        r = self.safe_send("main:build", "x", env=env)
        self.assertEqual(r.returncode, 2)
        self.assertIn("not set", r.stderr)

    def test_defaults_to_callers_session(self):
        # Simulate running inside tmux, from a pane in session "agents".
        self.tmux("new-session", "-d", "-s", "agents", "-n", "build", "-x", "200", "cat")
        sock = self.tmux("display-message", "-p", "-t", "main:", "#{socket_path}").strip()
        pane = self.tmux("display-message", "-p", "-t", "agents:build", "#{pane_id}").strip()
        inside = dict(self.env, TMUX=f"{sock},0,0", TMUX_PANE=pane)
        run(["bash", str(TMUX_LOCAL), "send", "build", "to-agents"], env=inside)
        self.assertEqual(self.wait_count("agents:build", "to-agents", 2), 2)
        self.assertEqual(self.screen("main:build").count("to-agents"), 0)
        # An explicit TMUX_LOCAL_SESSION still wins; outside tmux it's "main".
        run(["bash", str(TMUX_LOCAL), "send", "build", "to-main"],
            env=dict(inside, TMUX_LOCAL_SESSION="main"))
        self.local("send", "build", "outside")
        self.assertEqual(self.wait_count("main:build", "to-main", 2), 2)
        self.assertEqual(self.wait_count("main:build", "outside", 2), 2)

    # tmux_remote.py (ssh stubbed) -----------------------------------------
    def remote(self, *args, env=None):
        return run([sys.executable, str(TMUX_REMOTE), *args], env=env or self.env, check=False)

    def test_remote_reorder(self):
        r = self.remote("reorder", "review=0", "build=1")
        self.assertEqual(r.returncode, 0, r.stderr)
        names = self.tmux("list-windows", "-t", "main", "-F", "#{window_index}=#{window_name}")
        self.assertEqual(names.split(), ["0=review", "1=build"])
        self.assertIn("0  review", r.stdout)  # the listing comes back over ssh
        self.assertEqual(self.remote("reorder", "x=9").returncode, 2)

    def test_remote_multi_unicode_quotes(self):
        brief = "it's \"done\" — → · $HOME `x`"
        r = self.remote("multi", "build", "review", "--", brief)
        self.assertEqual(r.returncode, 0, r.stderr)
        for t in ("main:build", "main:review"):
            self.assertEqual(self.wait_count(t, brief, 2), 2)

    def test_remote_forwards_session_and_errors(self):
        self.tmux("rename-session", "-t", "main", "agents")
        env = dict(self.env, TMUX_LOCAL_SESSION="agents")
        self.assertEqual(self.remote("reorder", "b1=0", env=env).returncode, 0)
        names = self.tmux("list-windows", "-t", "agents", "-F", "#{window_name}")
        self.assertEqual(names.split()[0], "b1")
        r = self.remote("bogus")
        self.assertEqual(r.returncode, 2)
        self.assertIn("unknown command", r.stderr)

    def test_remote_rejects_placeholder(self):
        env = dict(self.env, AGENT_SSH_TARGET="user@your-host")
        self.assertEqual(self.remote("panes", env=env).returncode, 2)

    # capture.sh -------------------------------------------------------------
    def test_capture_autodetects_build_window(self):
        self.tmux("new-window", "-t", "main:", "-n", "bash", "cat")
        self.tmux("move-window", "-s", "main:build", "-t", "main:9")
        out = run(["bash", str(CAPTURE)], env=self.env).stdout
        self.assertEqual(out.split("===TARGET===\n")[1].split("\n")[0], "main:9")
        self.assertIn("===SCROLLBACK===", out)


# --------------------------------------------------------------------------- #
class WorktreeClassifierTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.d = Path(self.tmp.name)
        self.repo = self.d / "repo"
        self.repo.mkdir()
        self.env = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@t",
                        GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@t")
        self.git("init", "-q", "-b", "main")
        self.commit("fix login timeout handling")

    def git(self, *args, cwd=None):
        return run(["git", *args], cwd=cwd or self.repo, env=self.env).stdout.strip()

    def commit(self, msg, cwd=None):
        self.git("commit", "-q", "--allow-empty", "-m", msg, cwd=cwd)

    def add_wt(self, name, *extra):
        path = self.d / name
        self.git("worktree", "add", "-q", *extra, str(path))
        return path

    def classify(self):
        out = run([sys.executable, str(CLASSIFIER)], cwd=self.repo, env=self.env).stdout
        verdicts = {}
        for line in out.splitlines():
            parts = line.split()
            if parts and parts[0] in ("KEEP", "MERGED", "SQUASH-MERGED", "MISSING"):
                verdicts[Path(parts[-1]).name] = parts[0]
        return verdicts

    def test_classification(self):
        merged = self.add_wt("merged", "-b", "merged")
        self.commit("merged work", cwd=merged)
        self.git("merge", "-q", "--ff-only", "merged")

        squashed = self.add_wt("squashed", "-b", "squashed")
        self.commit("add widget", cwd=squashed)
        self.commit("add widget (#12)")

        unmerged = self.add_wt("unmerged", "-b", "unmerged")
        self.commit("fix", cwd=unmerged)  # substring of a base subject

        dirty = self.add_wt("dirty", "-b", "dirty")
        (dirty / "notes.txt").write_text("unsaved")

        detached = self.add_wt("detached", "--detach")
        self.commit("wip", cwd=detached)

        gone = self.add_wt("gone", "-b", "gone")
        shutil.rmtree(gone)

        nested = self.add_wt("nested", "-b", "feat/nested")
        self.commit("nested wip", cwd=nested)

        self.assertEqual(self.classify(), {
            "repo": "KEEP", "merged": "MERGED", "squashed": "SQUASH-MERGED",
            "unmerged": "KEEP", "dirty": "KEEP", "detached": "KEEP",
            "gone": "MISSING", "nested": "KEEP",
        })

    def test_base_from_feature_worktree(self):
        feat = self.add_wt("feat", "-b", "feat")
        self.commit("feature", cwd=feat)
        out = run([sys.executable, str(CLASSIFIER)], cwd=feat, env=self.env).stdout
        self.assertIn("base: main", out)
        self.assertRegex(out, r"KEEP\s+branch not merged: feat")


if __name__ == "__main__":
    unittest.main()
