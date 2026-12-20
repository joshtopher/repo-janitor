from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

SECRET_ENV = {
    "JANITOR_TOKEN",
    "GH_TOKEN",
    "GITHUB_TOKEN",
    "CLAUDE_CODE_OAUTH_TOKEN",
    "ANTHROPIC_API_KEY",
}

# Folders no check looks inside.
SKIP_DIRS = {".git", ".venv", "venv", "node_modules", "__pycache__", "build", "dist", ".tox"}


def run(
    cmd: list[str], cwd: str | Path | None = None, timeout: float = 900
) -> subprocess.CompletedProcess:
    # Target repos' tests run through here, so they never see the bot's tokens.
    env = {k: v for k, v in os.environ.items() if k not in SECRET_ENV}
    return subprocess.run(
        cmd,
        cwd=cwd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=timeout,
        check=False,
        env=env,
    )


def tool(name: str) -> str:
    """Path to a tool installed next to this Python (the bot's own environment), else PATH."""
    here = Path(sys.executable).parent / name
    for candidate in (here, here.with_suffix(".exe")):
        if candidate.exists():
            return str(candidate)
    return shutil.which(name) or name


def python_files(root: Path) -> list[Path]:
    out = []
    for path in root.rglob("*.py"):
        if not any(part in SKIP_DIRS for part in path.relative_to(root).parts):
            out.append(path)
    return sorted(out)
