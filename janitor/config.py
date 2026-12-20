from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

KNOWN_CHECKS = (
    "security",
    "bugs",
    "multiplayer",
    "performance",
    "cleanup",
    "dead-code",
    "stale-docs",
)


@dataclass
class Config:
    repos: list[str] = field(default_factory=list)
    checks: list[str] = field(default_factory=lambda: list(KNOWN_CHECKS))
    max_prs: int = 3
    review_rounds: int = 3
    daily_cap: int = 30
    # Who the fix commits in target repos are from. In GitHub Actions the workflow sets
    # JANITOR_BOT_EMAIL to the GitHub App's bot address, so commits show the app's avatar.
    bot_name: str = "janitor bot"
    bot_email: str = "repo-janitor@users.invalid"
    co_author: str = "Claude <noreply@anthropic.com>"
    # Private repos come from the JANITOR_PRIVATE_REPOS secret, never from this public file.
    private_repos: list[str] = field(default_factory=list)

    def allows(self, repo: str) -> bool:
        return repo.lower() in {r.lower() for r in self.repos + self.private_repos}

    def is_private(self, repo: str) -> bool:
        return repo.lower() in {r.lower() for r in self.private_repos}

    def resolve_label(self, name: str) -> str:
        key = name.strip().lower().replace(" ", "-")
        if key.startswith("private-") and key[8:].isdigit():
            i = int(key[8:]) - 1
            if 0 <= i < len(self.private_repos):
                return self.private_repos[i]
        return name

    def private_label(self, repo: str) -> str:
        names = [r.lower() for r in self.private_repos]
        return f"private repo {names.index(repo.lower()) + 1}"


def parse_repo_list(text: str) -> list[str]:
    """One owner/name per line (commas also work). One per line lets GitHub hide each name
    in the logs, because it masks every line of a multi-line secret."""
    return [r.strip() for r in text.replace(",", "\n").splitlines() if r.strip()]


def load_config(path: str | Path = "janitor.toml") -> Config:
    path = Path(path)
    data = tomllib.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    cfg = Config(**{k: v for k, v in data.items() if k in Config.__dataclass_fields__})
    unknown = [c for c in cfg.checks if c not in KNOWN_CHECKS]
    if unknown:
        raise ValueError(f"unknown checks in config: {unknown}")
    cfg.bot_name = os.environ.get("JANITOR_BOT_NAME") or cfg.bot_name
    cfg.bot_email = os.environ.get("JANITOR_BOT_EMAIL") or cfg.bot_email
    cfg.private_repos = parse_repo_list(os.environ.get("JANITOR_PRIVATE_REPOS", ""))
    return cfg
