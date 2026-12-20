from __future__ import annotations

from dataclasses import asdict, dataclass, field


@dataclass(frozen=True)
class Finding:
    """One problem a check found. `id` is stable so the fixer can say which ones it fixed."""

    check: str
    id: str
    path: str
    line: int | None
    message: str
    tool: str
    fixable: bool = True  # False = report only, never put in a PR (for example a leaked key)
    extra: dict = field(default_factory=dict, compare=False, hash=False)

    def as_dict(self) -> dict:
        return asdict(self)

    def short(self) -> str:
        where = f"{self.path}:{self.line}" if self.line else self.path
        return f"[{self.id}] {where}: {self.message} ({self.tool})"
