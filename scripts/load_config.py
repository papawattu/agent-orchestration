#!/usr/bin/env python3
"""Shared config loader for the remote-agent skill set.

Every skill in this repo is generic: it contains no host IPs, usernames,
project paths, or owner names. All of those live in ONE config file.

Precedence (highest wins):
    1. Environment variable   (AGENT_SSH_TARGET, AGENT_REPO_PATH, AGENT_GITHUB_OWNER, ...)
    2. config.yaml            (your local filled-in copy; git-ignored). Found by
                              walking UP from this file, or named explicitly
                              with AGENT_CONFIG=/path/to/config.yaml.
    3. config.example.yaml    (placeholders only — the shipped default)

Usage:
    import load_config
    cfg = load_config.load()
    target = load_config.target()         # validated: errors on a placeholder
    repo   = cfg["repo_path"]             # e.g. "~/projects/<repo>"

If you set env vars, they always win (useful for CI / one-off overrides).
Requires Python >= 3.8, no third-party deps.
"""
import os
from pathlib import Path
from typing import Dict, List, Optional

# Map: config key -> env var that overrides it.
ENV_OVERRIDES = {
    "ssh_target": "AGENT_SSH_TARGET",
    "repo_path": "AGENT_REPO_PATH",
    "orchestrator": "AGENT_ORCHESTRATOR",
    "github_owner": "AGENT_GITHUB_OWNER",
    "github_repo": "AGENT_GITHUB_REPO",
    "git_credentials_file": "AGENT_GIT_CREDENTIALS",
}

# Fragments that only appear in the shipped placeholders.
_PLACEHOLDER_MARKERS = ("<", ">", "your-host", "yourghusername")


class ConfigError(ValueError):
    """A required config value is missing or still a placeholder."""


def _parse_simple_yaml(path: Path) -> Dict[str, str]:
    """Minimal flat key: value parser (no external deps).

    Handles `key: value`, `key: "value"`, comments (#), and blank lines.
    This is NOT a full YAML parser; keep the config flat (one level, scalars).
    """
    data: Dict[str, str] = {}
    if not path.exists():
        return data
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or ":" not in line:
            continue
        key, _, val = line.partition(":")
        key = key.strip()
        val = val.strip()
        if val[:1] in ('"', "'"):
            # Quoted: take up to the matching closing quote, drop the quotes.
            end = val.find(val[0], 1)
            val = val[1:end] if end != -1 else val[1:]
        else:
            # Unquoted: cut an inline ` # comment` (or a value that is all comment).
            if val.startswith("#"):
                val = ""
            idx = val.find(" #")
            if idx != -1:
                val = val[:idx].rstrip()
        data[key] = val
    return data


def _ancestors() -> List[Path]:
    here = Path(__file__).resolve().parent
    return [here, *here.parents]


def _find(name: str) -> Optional[Path]:
    for base in _ancestors():
        cand = base / name
        if cand.is_file():
            return cand
    return None


def load() -> Dict[str, str]:
    """Return the merged config dict (env > config.yaml > config.example.yaml)."""
    merged: Dict[str, str] = {}
    example = _find("config.example.yaml")
    if example is not None:
        merged.update(_parse_simple_yaml(example))
    explicit = os.environ.get("AGENT_CONFIG")
    local = Path(explicit).expanduser() if explicit else _find("config.yaml")
    if local is not None:
        merged.update(_parse_simple_yaml(local))
    for key, env in ENV_OVERRIDES.items():
        v = os.environ.get(env)
        if v:
            merged[key] = v
    merged.setdefault("orchestrator", "local")
    merged.setdefault("git_credentials_file", "~/.git-credentials")
    return merged


def is_placeholder(value: Optional[str]) -> bool:
    return not value or any(m in value for m in _PLACEHOLDER_MARKERS)


def require(key: str) -> str:
    """Return a config value, or raise ConfigError if unset / placeholder."""
    val = load().get(key, "")
    if is_placeholder(val):
        env = ENV_OVERRIDES.get(key, "")
        raise ConfigError(
            f"config '{key}' is not set (got {val!r}). Set it in config.yaml"
            + (f" or export {env}=..." if env else "")
        )
    return val


def target() -> str:
    return require("ssh_target")


def repo() -> str:
    return require("repo_path")


if __name__ == "__main__":
    import json

    print(json.dumps(load(), indent=2))
