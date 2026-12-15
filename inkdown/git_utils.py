"""Non-destructive diff and optional Git inspection/commit helpers for the Web UI."""
from __future__ import annotations

import difflib
import subprocess
from pathlib import Path
from typing import Any


def build_unified_diff(original: str, modified: str, filename: str) -> str:
    """Return a unified diff between the original disk text and the in-app working copy."""
    lines = difflib.unified_diff(
        original.splitlines(keepends=True),
        modified.splitlines(keepends=True),
        fromfile=f"original/{filename}",
        tofile=f"working/{filename}",
        lineterm="",
    )
    return "\n".join(line.rstrip("\r\n") for line in lines)


def _run_git(cwd: Path, *args: str, timeout: float = 3.0) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", str(cwd), *args],
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )


def inspect_git_repo(directory: Path) -> dict[str, Any]:
    """Return repository metadata and per-file porcelain status if directory is inside a Git repo."""
    try:
        top = _run_git(directory, "rev-parse", "--show-toplevel")
    except (FileNotFoundError, subprocess.TimeoutExpired, OSError):
        return {"available": False, "is_repo": False}

    if top.returncode != 0:
        return {"available": True, "is_repo": False}

    repo_root = Path(top.stdout.strip()).resolve()
    branch_proc = _run_git(repo_root, "rev-parse", "--abbrev-ref", "HEAD")
    branch = branch_proc.stdout.strip() if branch_proc.returncode == 0 else "HEAD"

    status_proc = _run_git(repo_root, "status", "--porcelain=v1", "-z")
    statuses: dict[str, str] = {}
    if status_proc.returncode == 0:
        entries = status_proc.stdout.split("\0")
        idx = 0
        while idx < len(entries):
            entry = entries[idx]
            idx += 1
            if len(entry) < 4:
                continue
            code = entry[:2]
            rel_path = entry[3:]
            if code[0] in ("R", "C") and idx < len(entries):
                rel_path = entries[idx]
                idx += 1
            abs_path = str((repo_root / rel_path).resolve())
            statuses[abs_path] = code.strip() or code

    return {
        "available": True,
        "is_repo": True,
        "root": str(repo_root),
        "branch": branch,
        "statuses": statuses,
    }


def git_diff_head(source_path: Path) -> str:
    """Return `git diff HEAD` output for a single file (or empty string if untracked/clean)."""
    try:
        proc = _run_git(source_path.parent, "diff", "HEAD", "--", source_path.name)
    except (FileNotFoundError, subprocess.TimeoutExpired, OSError) as exc:
        raise RuntimeError(f"Git unavailable: {exc}") from exc
    if proc.returncode != 0:
        # Fallback for repos with no commits yet
        proc = _run_git(source_path.parent, "diff", "--", source_path.name)
    return proc.stdout


def git_commit_file(source_path: Path, message: str) -> dict[str, Any]:
    """Explicitly stage and commit a single file after user confirmation."""
    clean_msg = message.strip()
    if not clean_msg:
        raise ValueError("Commit message must not be empty")

    repo_info = inspect_git_repo(source_path.parent)
    if not repo_info.get("is_repo"):
        raise ValueError("Target file is not inside a Git repository")

    add_proc = _run_git(source_path.parent, "add", "--", source_path.name)
    if add_proc.returncode != 0:
        raise RuntimeError(add_proc.stderr.strip() or "git add failed")

    commit_proc = _run_git(source_path.parent, "commit", "-m", clean_msg, "--", source_path.name)
    if commit_proc.returncode != 0:
        err = commit_proc.stderr.strip() or commit_proc.stdout.strip() or "git commit failed"
        raise RuntimeError(err)

    return {
        "committed": True,
        "output": commit_proc.stdout.strip(),
        "git": inspect_git_repo(source_path.parent),
    }
