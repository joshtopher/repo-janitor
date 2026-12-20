"""reviewbot settings for each check: what the reviewer is told and why it may reject."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from reviewbot import Evidence, Verdict, review

MAX_DIFF_CHARS = 60_000

COMMON = {
    "breaks_behavior": "changes what working code does, or would break callers or tests",
    "unrelated_changes": "changes things the findings didn't ask for",
}

REASONS: dict[str, dict[str, str]] = {
    "security": {
        "incomplete_fix": "a listed security problem is still there or only partly fixed",
        **COMMON,
    },
    "stale-docs": {
        "wrong_claim": "the new docs say something the code doesn't do",
        "still_stale": "a listed stale part of the docs is still wrong",
        "code_changed": "code was changed; this fix type may only edit docs",
        **COMMON,
    },
    "dead-code": {
        "still_used": "removed something that is still used, public, or an entry point",
        "incomplete_fix": "left behind code that only the removed code used",
        **COMMON,
    },
    "bugs": {
        "wrong_fix": "the change doesn't fix the problem, or the problem wasn't a real bug",
        **COMMON,
    },
    "performance": {
        "wrong_fix": "no real saving, or the cached value can go stale",
        **COMMON,
    },
    "multiplayer": {
        "wrong_authority": "the change puts state or checks on the wrong side (host vs client)",
        **COMMON,
    },
    "cleanup": {
        "wrong_fix": "the cleanup is unbalanced, runs at the wrong time, or wasn't needed",
        **COMMON,
    },
}

INSTRUCTIONS = {
    "security": "You review security fixes before they reach the repo owner.",
    "stale-docs": "You review documentation fixes before they reach the repo owner.",
    "dead-code": "You review dead-code removals before they reach the repo owner.",
    "bugs": "You review bug fixes in a Unity game before they reach the repo owner.",
    "performance": "You review performance fixes in a Unity game before they reach its owner.",
    "multiplayer": "You review host and client fixes in a networked Unity game.",
    "cleanup": "You review cleanup fixes (events, coroutines, objects) in a Unity game.",
}


DONE = (
    " The code below is a git diff. Approve only when it fixes the listed findings (or skips "
    "them with a sound reason), changes nothing else, and keeps behavior the same."
)


def review_diff(
    check: str,
    diff: str,
    report: str,
    *,
    evidence: list[Evidence],
    reviewer: Callable[..., Verdict] = review,
    **agent_kwargs: Any,
) -> Verdict:
    """reviewbot checks the evidence first: any failed measurement is a rejection with no
    agent call. Security fixes also get a second reviewer, since mistakes there cost most."""
    if len(diff) > MAX_DIFF_CHARS:
        diff = diff[:MAX_DIFF_CHARS] + "\n... (diff cut here)"
    return reviewer(
        code=diff,
        report=report,
        reasons=REASONS[check],
        instructions=INSTRUCTIONS[check] + DONE,
        evidence=evidence,
        require_evidence=True,
        second_opinion=check == "security",
        sorted_findings=True,
        label=f"janitor-review-{check}",
        **agent_kwargs,
    )
