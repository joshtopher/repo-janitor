"""Git steps on a local clone: branch, keep only allowed files, commit, diff, push."""

from __future__ import annotations

import base64
import os
import subprocess
from pathlib import Path

from janitor.proc import SKIP_DIRS

DOC_SUFFIXES = {".md", ".rst", ".txt"}
CODE_SUFFIXES = {
    ".py",
    ".cs",
    ".js",
    ".jsx",
    ".ts",
    ".tsx",
    ".go",
    ".rs",
    ".java",
    ".kt",
    ".swift",
    ".c",
    ".cc",
    ".cpp",
    ".h",
    ".hpp",
    ".gd",
    ".lua",
    ".rb",
    ".php",
}
DEP_FILES = {"pyproject.toml", "uv.lock", "setup.cfg", "setup.py"}

# Which changed files each fix type may keep. Anything else is reverted before commit.
ALLOWED = {
    "security": lambda p: (
        p.suffix in CODE_SUFFIXES
        or p.name in DEP_FILES
        or (p.name.startswith("requirements") and p.suffix == ".txt")
    ),
    "stale-docs": lambda p: p.suffix in DOC_SUFFIXES and not p.name.startswith("requirements"),
    "dead-code": lambda p: p.suffix in CODE_SUFFIXES,
    "bugs": lambda p: p.suffix in CODE_SUFFIXES,
    "performance": lambda p: p.suffix in CODE_SUFFIXES,
    "multiplayer": lambda p: p.suffix in CODE_SUFFIXES,
    "cleanup": lambda p: p.suffix in CODE_SUFFIXES,
}


def git(repo: Path, *args: str, check: bool = True, env: dict | None = None) -> str:
    proc = subprocess.run(
        ["git", *args],
        cwd=repo,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
        env=env,
    )
    if check and proc.returncode != 0:
        raise RuntimeError(f"git {' '.join(args[:2])} failed: {proc.stderr.strip()[-400:]}")
    return proc.stdout


def _auth(token: str | None) -> list[str]:
    # The token goes in a one-off header, never in the clone's saved remote URL, so the
    # target repo's own tests can't read it from .git/config.
    if not token:
        return []
    basic = base64.b64encode(f"x-access-token:{token}".encode()).decode()
    return ["-c", f"http.extraHeader=AUTHORIZATION: basic {basic}"]


def clone(url: str, dest: Path, token: str | None = None) -> None:
    # Latest commit only, and no Git LFS files (game art, audio): checks read code and docs.
    env = {**os.environ, "GIT_LFS_SKIP_SMUDGE": "1"}
    proc = subprocess.run(
        ["git", *_auth(token), "clone", "-q", "--depth", "1", url, str(dest)],
        capture_output=True,
        text=True,
        check=False,
        env=env,
    )
    if proc.returncode != 0:
        raise RuntimeError("git clone failed (check the token can read this repo)")


def deepen(repo: Path, token: str | None = None, since_days: int = 3) -> None:
    """Fetch the last few days of history into the shallow clone (best effort)."""
    subprocess.run(
        ["git", *_auth(token), "fetch", "-q", f"--shallow-since={since_days} days ago", "origin"],
        cwd=repo,
        capture_output=True,
        text=True,
        check=False,
        env={**os.environ, "GIT_LFS_SKIP_SMUDGE": "1"},
    )


def new_branch(repo: Path, name: str) -> None:
    git(repo, "checkout", "-q", "-b", name)


def changed_files(repo: Path) -> list[str]:
    return [path for _, path in _status(repo)]


def _status(repo: Path) -> list[tuple[str, str]]:
    out = []
    for line in git(repo, "status", "--porcelain", "--untracked-files=normal").splitlines():
        code, path = line[:2], line[3:].strip().strip('"')
        if " -> " in path:
            path = path.split(" -> ", 1)[1]
        out.append((code, path))
    return out


def keep_allowed(
    repo: Path, check: str, finding_paths: set[str] | None = None
) -> tuple[list[str], list[str]]:
    """Revert or delete every changed file this fix type may not touch. Returns (kept, dropped).

    With finding_paths, code edits must also stay in files that had a finding. That rule is a
    reviewer's most likely repeat complaint ("unrelated changes") turned into a plain check.
    """
    rule = ALLOWED[check]

    def allowed(p: Path) -> bool:
        if not rule(p):
            return False
        if finding_paths is None or p.suffix not in CODE_SUFFIXES:
            return True
        return p.as_posix() in finding_paths

    kept, dropped = [], []
    for code, rel in _status(repo):
        path = Path(rel)
        # Fixes edit existing files only. New, deleted or renamed files are undone: in Unity
        # each file has a .meta twin, and a lone add or delete breaks the project.
        reshaped = "?" in code or "D" in code or "R" in code
        if reshaped and path.name in DEP_FILES and check == "security":
            reshaped = False  # a lock file may be created by the dependency update
        blocked = (
            reshaped or path.parts[:1] == (".github",) or any(p in SKIP_DIRS for p in path.parts)
        )
        if not blocked and allowed(path):
            kept.append(rel)
            continue
        dropped.append(rel)
        tracked = git(repo, "ls-files", "--error-unmatch", rel, check=False).strip()
        if tracked:
            git(repo, "checkout", "-q", "HEAD", "--", rel)
        elif (repo / rel).is_file() and not any(p in SKIP_DIRS for p in path.parts):
            (repo / rel).unlink()
    # Folders (tool caches and the like) are dropped silently; only real files are reported.
    return kept, [
        d for d in dropped if not d.endswith("/") and not any(p in SKIP_DIRS for p in Path(d).parts)
    ]


def commit(
    repo: Path, files: list[str], message: str, author: str, email: str, co_author: str
) -> bool:
    if not files:
        return False
    git(repo, "add", "--", *files)
    if not git(repo, "diff", "--cached", "--name-only").strip():
        return False
    full = f"{message}\n\nCo-Authored-By: {co_author}\n"
    git(repo, "-c", f"user.name={author}", "-c", f"user.email={email}", "commit", "-q", "-m", full)
    return True


def diff_from(repo: Path, base: str) -> str:
    return git(repo, "diff", f"{base}...HEAD")


def push(repo: Path, branch: str, token: str | None = None) -> None:
    proc = subprocess.run(
        ["git", *_auth(token), "push", "-q", "origin", f"HEAD:refs/heads/{branch}"],
        cwd=repo,
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError("git push failed (check the token can write to this repo)")
