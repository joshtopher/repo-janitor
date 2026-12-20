"""Which files the AI checks read closely on a run.

One pass over a whole game is too much for one agent call, so each run reads:
- every code file changed in the last day, and
- one slice of the repo's own code, the next slice on each run that scans it, so every file
  gets a close read once every 7 scanning runs (a week, when the repo changes daily). The slice
  counter is kept between runs in a small state file.
Vendored and generated code (Plugins, Packages, ThirdParty and the like) is left out.
"""

from __future__ import annotations

import hashlib
import json
import math
from pathlib import Path

from janitor.gitops import CODE_SUFFIXES, git
from janitor.proc import SKIP_DIRS, is_excluded, repo_excludes

# Folder names that usually hold other people's code in a game or app repo.
VENDOR_DIRS = {
    "Plugins",
    "Packages",
    "ThirdParty",
    "Third Party",
    "ThirdPartyAssets",
    "Vendor",
    "vendor",
    "Library",
    "Samples",
    "TextMesh Pro",
    "FishNet",
    "Mirror",
    "Photon",
    "external",
    "extern",
}
SLICES_PER_CYCLE = 7  # one full pass a week


def own_code_files(repo: Path) -> list[str]:
    skip = repo_excludes(repo)
    out = []
    for path in repo.rglob("*"):
        if not path.is_file() or path.suffix not in CODE_SUFFIXES:
            continue
        rel = path.relative_to(repo)
        parts = set(rel.parts)
        if parts & SKIP_DIRS or parts & VENDOR_DIRS or is_excluded(rel.as_posix(), skip):
            continue
        out.append(rel.as_posix())
    return sorted(out)


def changed_files(repo: Path, hours: float = 25) -> list[str]:
    """Code files touched by commits in the last `hours` (needs some history in the clone)."""
    text = git(
        repo, "log", f"--since={int(hours)} hours ago", "--name-only", "--format=", check=False
    )
    own = set(own_code_files(repo))
    return sorted({line.strip() for line in text.splitlines() if line.strip() in own})


def todays_slice(files: list[str], index: int) -> list[str]:
    if not files:
        return []
    size = math.ceil(len(files) / SLICES_PER_CYCLE)
    count = math.ceil(len(files) / size)
    i = index % count
    return files[i * size : (i + 1) * size]


def pick(repo: Path, index: int) -> list[str]:
    files = own_code_files(repo)
    changed = changed_files(repo)
    return changed + [f for f in todays_slice(files, index) if f not in changed]


class Rotation:
    """Which slice each repo is on, saved between runs. Keys are hashes, never repo names."""

    def __init__(self, path: str | Path | None):
        self.path = Path(path) if path else None
        self.data: dict[str, int] = {}
        if self.path and self.path.exists():
            try:
                self.data = json.loads(self.path.read_text(encoding="utf-8"))
            except json.JSONDecodeError:
                self.data = {}

    @staticmethod
    def _key(repo: str) -> str:
        return hashlib.sha256(repo.lower().encode()).hexdigest()[:16]

    def current(self, repo: str) -> int:
        return int(self.data.get(self._key(repo), 0))

    def advance(self, repo: str) -> None:
        self.data[self._key(repo)] = self.current(repo) + 1
        if self.path:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.write_text(json.dumps(self.data), encoding="utf-8")
