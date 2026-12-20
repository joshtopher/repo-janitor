"""Git steps on a local clone: branch, keep only allowed files, commit, diff, push."""

from __future__ import annotations

import base64
import subprocess
from pathlib import Path

from janitor.proc import SKIP_DIRS

DOC_SUFFIXES = {".md", ".rst", ".txt"}
DEP_FILES = {"pyproject.toml", "uv.lock", "setup.cfg", "setup.py"}

# Which changed files each fix type may keep. Anything else is reverted before commit.
ALLOWED = {
    "security": lambda p: (
        p.suffix == ".py"
        or p.name in DEP_FILES
        or (p.name.startswith("requirements") and p.suffix == ".txt")
    ),
    "stale-docs": lambda p: p.suffix in DOC_SUFFIXES and not p.name.startswith("requirements"),
    "dead-code": lambda p: p.suffix == ".py",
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
    proc = subprocess.run(
        ["git", *_auth(token), "clone", "-q", url, str(dest)],
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError("git clone failed (check the token can read this repo)")


def new_branch(repo: Path, name: str) -> None:
    git(repo, "checkout", "-q", "-b", name)


def changed_files(repo: Path) -> list[str]:
    out = []
    for line in git(repo, "status", "--porcelain", "--untracked-files=normal").splitlines():
        path = line[3:].strip().strip('"')
        if " -> " in path:
            path = path.split(" -> ", 1)[1]
        out.append(path)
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
        if finding_paths is None or p.suffix != ".py":
            return True
        return p.as_posix() in finding_paths

    kept, dropped = [], []
    for rel in changed_files(repo):
        path = Path(rel)
        blocked = path.parts[:1] == (".github",) or any(p in SKIP_DIRS for p in path.parts)
        if not blocked and allowed(path):
            kept.append(rel)
            continue
        dropped.append(rel)
        tracked = git(repo, "ls-files", "--error-unmatch", rel, check=False).strip()
        if tracked:
            git(repo, "checkout", "-q", "--", rel)
        elif (repo / rel).is_file() and not any(p in SKIP_DIRS for p in path.parts):
            (repo / rel).unlink()
    return kept, [d for d in dropped if not any(p in SKIP_DIRS for p in Path(d).parts)]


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
