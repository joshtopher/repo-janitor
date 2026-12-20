"""The fixer agent: one headless Claude Code call that edits the clone to fix a list of findings."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from janitor.findings import Finding

TOOLS = ["Read", "Edit", "Write", "Glob", "Grep"]

SCHEMA = {
    "type": "object",
    "properties": {
        "summary": {"type": "string", "maxLength": 1200},
        "fixed": {"type": "array", "items": {"type": "string"}},
        "skipped": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {"id": {"type": "string"}, "why": {"type": "string"}},
                "required": ["id", "why"],
                "additionalProperties": False,
            },
        },
    },
    "required": ["summary", "fixed", "skipped"],
    "additionalProperties": False,
}

RULES = {
    "security": (
        "Fix each security finding with the smallest safe change. For a vulnerable package, "
        "raise its minimum version in pyproject.toml or requirements.txt to the fixed version "
        "(the lock file is updated for you afterwards). For risky code, rewrite it safely without "
        "changing what it does (for example pass a list of arguments instead of shell=True). "
        "If a fix would change behavior callers rely on, skip it and say why."
    ),
    "stale-docs": (
        "Edit documentation files only (Markdown and text). Make each doc match what the code "
        "does today. Never change code to match the docs. If the right wording isn't clear from "
        "the code, skip that finding and say why."
    ),
    "dead-code": (
        "Delete code that nothing uses. Before deleting each item, search the whole repo (code, "
        "tests, docs, config and entry points in pyproject.toml) for its name. Keep anything that "
        "is used, is public API named in the README, is an entry point, or is called by a "
        "framework by name; skip those and say why."
    ),
    "bugs": (
        "Fix each likely bug with the smallest change that keeps what the code was meant to do. "
        "If you can't tell what was intended, or the finding isn't really a bug, skip it and "
        "say why."
    ),
    "performance": (
        "Make per-frame code cheaper without changing what it does: cache component and object "
        "lookups (in Awake or Start), reuse lists and buffers, and move work out of Update when "
        "it doesn't need to run every frame. Skip anything where caching could go stale."
    ),
    "multiplayer": (
        "Fix host vs client mistakes with the smallest change: make host-only state change only "
        "on the host, check client input before using it, and send state clients need. Follow "
        "the patterns the networking code already uses. Skip when who owns the state isn't clear."
    ),
    "cleanup": (
        "Add the missing cleanup: unsubscribe in OnDisable or OnDestroy to match each subscribe, "
        "stop coroutines, destroy or release objects created at runtime, dispose IDisposables. "
        "Follow the file's existing patterns."
    ),
}


@dataclass
class FixResult:
    summary: str
    fixed: list[str]
    skipped: list[dict]
    cost_usd: float | None


def build_prompt(check: str, findings: Sequence[Finding], feedback: str | None = None) -> str:
    lines = "\n".join(f"- {f.short()}" for f in findings)
    prompt = (
        f"You are fixing '{check}' problems in this repository (your working directory).\n\n"
        f"{RULES[check]}\n\n"
        "Rules for every fix:\n"
        "- Change only what these findings need. No reformatting, renames or other cleanups.\n"
        "- Never edit anything under .github/.\n"
        "- Edit existing files only. Don't add, delete or rename files.\n"
        "- Keep the repo's existing style.\n\n"
        f"Findings:\n{lines}\n\n"
        "Done means: when the bot re-runs the same check, none of these findings show up except "
        "ones you skipped with a reason, nothing new shows up, and the repo's tests still pass. "
        "The bot measures this itself, so your report alone doesn't count.\n"
    )
    if feedback:
        prompt += (
            "\nYour earlier change was reviewed and needs more work. Fix what the review says, "
            f"keeping the parts that were right:\n{feedback}\n"
        )
    prompt += "\nWhen done, report what you fixed and skipped using each finding's id."
    return prompt


def fix(
    repo: Path,
    check: str,
    findings: Sequence[Finding],
    *,
    call: Callable[..., Any],
    feedback: str | None = None,
    **agent_kwargs: Any,
) -> FixResult:
    result = call(
        build_prompt(check, findings, feedback),
        schema=SCHEMA,
        tools=TOOLS,
        allowed_tools=TOOLS,
        cwd=repo,
        label=f"janitor-fix-{check}",
        **agent_kwargs,
    )
    data = result.data
    return FixResult(
        summary=str(data.get("summary", "")),
        fixed=list(data.get("fixed", [])),
        skipped=list(data.get("skipped", [])),
        cost_usd=result.cost_usd,
    )
