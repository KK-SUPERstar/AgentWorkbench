"""Git command policy shared by writer tools and the system push gate.

The writer agent may make local commits, but ``git push`` is reserved for the
system-controlled Stage-Gate path.  This module is deliberately pure so both
``run_command`` (tool boundary) and the push gate can share one rule set.
"""

from __future__ import annotations

import re

_SEGMENT_SPLIT = re.compile(r"(?:&&|\|\||;|\||\n|&)(?!>)")
_PUSH_SUBCMD = re.compile(r"(?i)^(?:push|send-pack|http-push)(?:\s|$)")
_GIT_START = re.compile(r"""(?i)^\s*(?:env\s+[A-Za-z_]\w*=\S+\s+)*["']?git(?:\.exe)?["']?(?:\s+(.*))?$""")


def is_git_push_command(command: str) -> bool:
    """True when a shell command invokes a git network push-like operation."""
    raw = str(command or "")
    if not raw.strip():
        return False
    cleaned = raw.replace("\\", "").replace("^", "")
    if "git" not in cleaned.lower():
        return False
    for segment in _SEGMENT_SPLIT.split(cleaned):
        match = _GIT_START.match(segment.strip())
        if not match:
            continue
        rest = (match.group(1) or "").strip()
        if not rest:
            continue
        tokens = rest.replace('"', " ").replace("'", " ").split()
        idx = 0
        while idx < len(tokens):
            tok = tokens[idx]
            if _PUSH_SUBCMD.match(tok):
                return True
            if tok in ("-C", "-c", "--git-dir", "--work-tree", "--namespace", "--config-env"):
                idx += 2
                continue
            if tok.startswith("-"):
                idx += 1
                continue
            # first non-option token is the git subcommand
            if _PUSH_SUBCMD.match(tok):
                return True
            break
    return False


def git_push_denied_reason(command: str) -> str | None:
    if is_git_push_command(command):
        return (
            "GIT_PUSH_SYSTEM_ONLY: writer 不能执行 git push；"
            "仅系统在 Stage-Gate 全部通过后通过受控路径执行推送"
        )
    return None


def is_force_push_args(args: list[str]) -> bool:
    for arg in args:
        text = str(arg or "").strip()
        if text in {"--force", "-f"} or text.startswith("--force-with-lease"):
            return True
        if text.startswith("+") and ":" in text:
            return True  # refspec +src:dst is a force push
    return False