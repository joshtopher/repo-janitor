"""The few GitHub REST calls the bot needs. Uses a token with Contents, Pull requests and
Issues access to the target repos. The bot never merges, approves or closes anything."""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from typing import Any

API = "https://api.github.com"

LABELS = {
    "fix: security": ("b60205", "Security fix opened by repo-janitor"),
    "fix: stale-docs": ("0075ca", "Docs fix opened by repo-janitor"),
    "fix: dead-code": ("cfd3d7", "Dead code removal opened by repo-janitor"),
    "fix: bugs": ("d93f0b", "Likely bug fix opened by repo-janitor"),
    "fix: performance": ("5319e7", "Per-frame speedup opened by repo-janitor"),
    "fix: multiplayer": ("1d76db", "Host and client fix opened by repo-janitor"),
    "fix: cleanup": ("c2e0c6", "Cleanup leak fix opened by repo-janitor"),
    "bot-approved": ("0e8a16", "reviewbot approved this PR"),
    "needs-you": ("fbca04", "reviewbot still has concerns; look closely"),
}


class GitHubError(RuntimeError):
    pass


class GitHub:
    def __init__(self, token: str | None = None):
        self.token = token or os.environ.get("JANITOR_TOKEN", "")
        if not self.token:
            raise GitHubError("JANITOR_TOKEN is not set")

    def _req(self, method: str, path: str, body: dict | None = None) -> Any:
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(
            f"{API}{path}",
            data=data,
            method=method,
            headers={
                "Authorization": f"Bearer {self.token}",
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28",
                "User-Agent": "repo-janitor",
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=60) as resp:
                raw = resp.read()
                return json.loads(raw) if raw else None
        except urllib.error.HTTPError as e:
            detail = e.read().decode(errors="ignore")[:300]
            raise GitHubError(f"{method} {path} -> {e.code}: {detail}") from None

    def clone_url(self, repo: str) -> str:
        return f"https://github.com/{repo}.git"

    def default_branch(self, repo: str) -> str:
        return self._req("GET", f"/repos/{repo}")["default_branch"]

    def has_commits_since(self, repo: str, since_iso: str) -> bool:
        """True if the default branch got any commit after since_iso (one cheap API call)."""
        return bool(self._req("GET", f"/repos/{repo}/commits?since={since_iso}&per_page=1"))

    def open_bot_prs(self, repo: str) -> list[dict]:
        prs = self._req("GET", f"/repos/{repo}/pulls?state=open&per_page=100")
        return [p for p in prs if p["head"]["ref"].startswith("janitor/")]

    def ensure_labels(self, repo: str) -> None:
        existing = {lab["name"] for lab in self._req("GET", f"/repos/{repo}/labels?per_page=100")}
        for name, (color, desc) in LABELS.items():
            if name not in existing:
                self._req(
                    "POST",
                    f"/repos/{repo}/labels",
                    {"name": name, "color": color, "description": desc},
                )

    def create_pr(self, repo: str, head: str, base: str, title: str, body: str) -> dict:
        return self._req(
            "POST",
            f"/repos/{repo}/pulls",
            {"title": title, "head": head, "base": base, "body": body},
        )

    def add_labels(self, repo: str, number: int, labels: list[str]) -> None:
        self._req("POST", f"/repos/{repo}/issues/{number}/labels", {"labels": labels})

    def remove_label(self, repo: str, number: int, label: str) -> None:
        try:
            self._req("DELETE", f"/repos/{repo}/issues/{number}/labels/{label.replace(' ', '%20')}")
        except GitHubError:
            pass

    def comment(self, repo: str, number: int, body: str) -> None:
        self._req("POST", f"/repos/{repo}/issues/{number}/comments", {"body": body})
