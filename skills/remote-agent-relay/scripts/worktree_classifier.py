#!/usr/bin/env python3
"""Classify the git worktrees in the current repo: which are safe to prune.

Why this exists: agent build slices typically `git worktree add <repo>-<slice>`
each (plus /tmp/*-deploy worktrees). They accumulate (dozens over a night) and
the host disk climbs. Committed work is preserved by the branch refs, not the
worktree, so a merged worktree with a clean status is safe to remove. But a
worktree with uncommitted changes, an unmerged branch, or a detached head not
on base may hold the only copy of some work — keep it.

Run it from anywhere inside the target repo. It needs no install on the remote
host — pipe it over ssh:
  ssh <ssh_target> 'cd <repo_path> && python3 - [--base main]' < worktree_classifier.py

Base branch: --base <name>, else $AGENT_BASE_BRANCH, else origin/HEAD's branch,
else `main`, else `master`.

Rules (first match wins):
  - the main worktree, or branch == base              -> KEEP (always).
  - directory missing                                 -> MISSING (`git worktree prune`).
  - uncommitted / untracked changes                   -> KEEP (would be lost).
  - HEAD is an ancestor of base                       -> MERGED (safe).
  - named branch whose tip subject is on base, exactly
    or as a GitHub squash title "<subject> (#N)"      -> SQUASH-MERGED (safe;
                                                         the branch ref still
                                                         holds the commit).
  - anything else                                     -> KEEP.

It does not delete anything. A `git worktree remove` on a dir holding
root-owned build artifacts can return permission-denied — use
`sudo rm -rf <path>` then `git worktree prune`.
"""
import argparse
import os
import re
import subprocess
import sys

SAFE = ("MERGED", "SQUASH-MERGED")


def git(*args, cwd=None):
    r = subprocess.run(["git", *args], capture_output=True, text=True, cwd=cwd)
    return r.returncode, r.stdout.strip()


def ref_exists(ref):
    return git("rev-parse", "--verify", "--quiet", ref + "^{commit}")[0] == 0


def detect_base(explicit):
    if explicit:
        if not ref_exists(explicit):
            sys.exit(f"base branch {explicit!r} not found")
        return explicit
    rc, out = git("symbolic-ref", "--quiet", "--short", "refs/remotes/origin/HEAD")
    candidates = []
    if rc == 0 and out:
        name = out.split("/", 1)[-1]
        candidates += [name, out]  # prefer the local branch, else origin/<name>
    candidates += ["main", "master"]
    for c in candidates:
        if ref_exists(c):
            return c
    sys.exit("cannot determine the base branch; pass --base <branch>")


def parse_worktrees(porcelain):
    blocks, cur = [], None
    for line in porcelain.splitlines():
        key, _, val = line.partition(" ")
        if key == "worktree":
            cur = {"path": val, "head": None, "branch": None, "bare": False}
            blocks.append(cur)
        elif cur is None:
            continue
        elif key == "HEAD":
            cur["head"] = val
        elif key == "branch":
            cur["branch"] = val
        elif key == "bare":
            cur["bare"] = True
    return blocks


def short_branch(ref):
    prefix = "refs/heads/"
    return ref[len(prefix):] if ref and ref.startswith(prefix) else (ref or "")


def classify(b, is_main, base, base_short, base_subjects):
    path, head = b["path"], b["head"]
    branch = short_branch(b["branch"])
    if is_main or b["bare"]:
        return "KEEP", "main worktree"
    if branch and branch == base_short:
        return "KEEP", "base-branch checkout"
    if not os.path.isdir(path):
        return "MISSING", "dir gone; run `git worktree prune`"
    rc, status = git("status", "--porcelain", cwd=path)
    if rc != 0:
        return "KEEP", "git status failed; inspect by hand"
    if status:
        return "KEEP", "uncommitted/untracked changes"
    if head and git("merge-base", "--is-ancestor", head, base)[0] == 0:
        return "MERGED", "HEAD is an ancestor of base"
    if branch:
        subj = git("log", "--format=%s", "-1", head)[1]
        squash = re.compile(re.escape(subj) + r" \(#\d+\)$")
        if subj and any(s == subj or squash.match(s) for s in base_subjects):
            return "SQUASH-MERGED", "named branch, subject on base"
        return "KEEP", f"branch not merged: {branch}"
    return "KEEP", "detached head not on base"


def main(argv=None):
    ap = argparse.ArgumentParser(description="Classify git worktrees.")
    ap.add_argument("--base", default=os.environ.get("AGENT_BASE_BRANCH"))
    opts = ap.parse_args(argv)

    if git("rev-parse", "--is-inside-work-tree")[1] != "true":
        sys.stderr.write("Run from inside a git repository.\n")
        return 2

    base = detect_base(opts.base)
    base_short = base.split("/", 1)[-1] if base.startswith("origin/") else base
    base_subjects = set(git("log", "--format=%s", base, "-500")[1].splitlines())
    blocks = parse_worktrees(git("worktree", "list", "--porcelain")[1])

    print(f"base: {base}")
    safe, keep, missing = [], [], []
    for i, b in enumerate(blocks):
        verdict, reason = classify(b, i == 0, base, base_short, base_subjects)
        print(f"  {verdict:14} {reason:36} {b['path']}")
        if verdict == "MISSING":
            missing.append(b["path"])
        elif verdict in SAFE:
            safe.append(b["path"])
        else:
            keep.append(b["path"])

    print()
    if safe:
        print("Safe to prune (clean, work preserved by base / branch refs). Use")
        print("`git worktree remove <path>`, or `sudo rm -rf <path> && git worktree prune`")
        print("when root-owned build artifacts block it:")
        for p in safe:
            print(f"  {p}")
    else:
        print("Nothing safe to prune right now.")
    if missing:
        print()
        print("Missing dirs (clean up the bookkeeping with `git worktree prune`):")
        for p in missing:
            print(f"  {p}")
    if keep:
        print()
        print("KEPT (do NOT prune — base checkout, local changes, or unmerged work):")
        for p in keep:
            print(f"  {p}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
