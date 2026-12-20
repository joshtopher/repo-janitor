"""What the bot measures about each fix, handed to reviewbot as evidence.

The fixer's own report is never trusted. After every change the bot re-runs the same plain
check on the edited repo and compares: each finding is either gone, left on purpose (the fixer
said why), or still there. It also looks for new findings the change created and compares the
repo's tests before and after. The bot only measures; reviewbot decides (a failed measurement
means reviewbot rejects the change without spending an agent call).
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path

from reviewbot import Evidence as ReviewEvidence

from janitor.findings import Finding
from janitor.proc import SKIP_DIRS


def key(f: Finding) -> str:
    """A finding's identity that survives line numbers moving after an edit."""
    if f.id.startswith(("dep-", "doc-")):
        return f.id
    return f"{f.tool.split()[0]}|{f.path}|{f.message}"


@dataclass
class Evidence:
    checked: int  # findings the plain check can re-test
    gone: list[Finding] = field(default_factory=list)
    left_on_purpose: list[Finding] = field(default_factory=list)
    still_there: list[Finding] = field(default_factory=list)
    new: list[Finding] = field(default_factory=list)
    agent_only: list[Finding] = field(default_factory=list)  # only reviewbot can judge these
    tests_before: str = ""
    tests_after: str = ""
    tests_ok: bool = True
    extra: list[ReviewEvidence] = field(default_factory=list)  # check-specific proof

    def for_reviewbot(self, check: str) -> list[ReviewEvidence]:
        out = []
        if self.checked:
            detail = (
                f"{len(self.gone)} of {self.checked} findings gone, "
                f"{len(self.left_on_purpose)} left on purpose, {len(self.still_there)} still "
                f"there, {len(self.new)} new"
            )
            out.append(
                ReviewEvidence(
                    f"{check} check re-run on the branch",
                    not self.still_there and not self.new,
                    detail,
                )
            )
        out.append(
            ReviewEvidence(
                "repo tests no worse than before",
                self.tests_ok,
                f"before: {self.tests_before or 'not run'}; after: {self.tests_after or 'not run'}",
            )
        )
        return out + self.extra

    def markdown(self) -> str:
        lines = [
            "The bot re-ran the same check on this branch:",
            "",
            f"- Gone: {len(self.gone)} of {self.checked}",
        ]
        if self.left_on_purpose:
            lines.append(f"- Left on purpose: {len(self.left_on_purpose)} (reasons below)")
        if self.still_there:
            lines.append(f"- Still there: {len(self.still_there)}")
            lines += [f"  - {f.short()}" for f in self.still_there[:10]]
        if self.new:
            lines.append(f"- New problems the change created: {len(self.new)}")
            lines += [f"  - {f.short()}" for f in self.new[:10]]
        if self.agent_only:
            lines.append(f"- Checked by reviewbot only: {len(self.agent_only)} AI finding(s)")
        lines += [f"- {e.name}: {e.detail}" for e in self.extra]
        lines.append(f"- Tests before: {self.tests_before or 'not run'}")
        lines.append(f"- Tests after: {self.tests_after or 'not run'}")
        return "\n".join(lines)


REMOVED_NAME = re.compile(r"unused (?:function|class|method|property|variable) '([A-Za-z_]\w*)'")


def deletion_proof(repo: Path, removed: Iterable[Finding]) -> ReviewEvidence | None:
    """Search the whole repo for each removed name. Any hit means something may still use it."""
    names = sorted({m.group(1) for f in removed if (m := REMOVED_NAME.search(f.message))})
    if not names:
        return None
    hits: dict[str, list[str]] = {}
    for path in repo.rglob("*"):
        rel = path.relative_to(repo)
        if not path.is_file() or any(p in SKIP_DIRS for p in rel.parts):
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue
        for name in names:
            if re.search(rf"\b{re.escape(name)}\b", text):
                hits.setdefault(name, []).append(rel.as_posix())
    if hits:
        detail = "; ".join(
            f"{n} still named in {', '.join(sorted(p)[:3])}" for n, p in hits.items()
        )
    else:
        detail = f"no file names {', '.join(names)} any more"
    return ReviewEvidence("removed names are used nowhere", not hits, detail)


def compare(
    before: Iterable[Finding],
    after: Iterable[Finding],
    skipped_ids: Iterable[str] = (),
    known: Iterable[Finding] = (),
) -> Evidence:
    before = list(before)
    after = list(after)
    skipped = set(skipped_ids)
    # Findings an agent made can't be re-tested by plain code; reviewbot judges those.
    agent_only = [f for f in before if f.tool.endswith("agent")]
    testable = [f for f in before if not f.tool.endswith("agent")]
    after_testable = [f for f in after if not f.tool.endswith("agent")]

    remaining = Counter(key(f) for f in after_testable)
    ev = Evidence(checked=len(testable), agent_only=agent_only)
    for f in testable:
        k = key(f)
        if remaining[k] > 0:
            remaining[k] -= 1
            (ev.left_on_purpose if f.id in skipped else ev.still_there).append(f)
        else:
            ev.gone.append(f)
    before_keys = Counter(key(f) for f in [*before, *known])
    for f in after_testable:
        k = key(f)
        if before_keys[k] > 0:
            before_keys[k] -= 1
        else:
            ev.new.append(f)
    return ev
