"""Dead code check: ruff (unused imports and variables) and vulture (unused functions, classes)."""

from __future__ import annotations

import json
import re
from pathlib import Path

from janitor.findings import Finding
from janitor.proc import SKIP_DIRS, python_files, run, tool

CHECK = "dead-code"
RUFF_RULES = "F401,F841"
VULTURE_LINE = re.compile(
    r"^(?P<path>.+?):(?P<line>\d+): (?P<msg>.+) \((?P<conf>\d+)% confidence\)$"
)
# Vulture can't see code that's only called from outside (tests, CLI entry points, other
# repos). 60% is its "might be unused" level, so the fixer double-checks every one.
VULTURE_MIN_CONFIDENCE = 60


def parse_ruff(items: list[dict], repo: Path) -> list[Finding]:
    out = []
    for item in items:
        path = _rel(item["filename"], repo)
        row = item["location"]["row"]
        out.append(
            Finding(
                check=CHECK,
                id=f"{item['code'].lower()}-{path.replace('/', '_')}-{row}",
                path=path,
                line=row,
                message=item["message"],
                tool=f"ruff {item['code']}",
                extra={"auto_fix": bool(item.get("fix"))},
            )
        )
    return out


def parse_vulture(text: str, repo: Path, already: set[tuple[str, int]]) -> list[Finding]:
    out = []
    for line in text.splitlines():
        m = VULTURE_LINE.match(line.strip())
        if not m:
            continue
        path, row = _rel(m["path"], repo), int(m["line"])
        msg = m["msg"]
        # Unused imports and local variables are ruff's job; skip the ones it already found.
        if (path, row) in already or msg.startswith("unused import"):
            continue
        # Fields, attributes, properties and public methods are often used from outside the
        # repo (library API, dataclass fields), which vulture can't see. Too many false alarms.
        if msg.startswith(("unused variable", "unused attribute", "unused property")):
            continue
        name = msg.split("'")[1] if "'" in msg else ""
        if msg.startswith("unused method") and not name.startswith("_"):
            continue
        out.append(
            Finding(
                check=CHECK,
                id=f"vulture-{path.replace('/', '_')}-{row}",
                path=path,
                line=row,
                message=msg,
                tool=f"vulture {m['conf']}%",
                extra={"confidence": int(m["conf"])},
            )
        )
    return out


def find(repo: Path) -> list[Finding]:
    excludes = ",".join(sorted(SKIP_DIRS | {"tests", "test"}))
    proc = run(
        [
            tool("ruff"),
            "check",
            "--isolated",
            "--select",
            RUFF_RULES,
            "--extend-exclude",
            excludes,
            "--output-format",
            "json",
            ".",
        ],
        cwd=repo,
    )
    ruff = parse_ruff(json.loads(proc.stdout or "[]"), repo)
    seen = {(f.path, f.line) for f in ruff}
    # Pass files by relative path: vulture's --exclude matches anywhere in the absolute path,
    # so a clone in a folder named "test..." would hide everything.
    files = [
        p.relative_to(repo).as_posix()
        for p in python_files(repo)
        if not {"tests", "test"} & set(p.relative_to(repo).parts)
    ]
    if not files:
        return ruff
    proc = run([tool("vulture"), *files, "--min-confidence", str(VULTURE_MIN_CONFIDENCE)], cwd=repo)
    return ruff + parse_vulture(proc.stdout, repo, seen)


def auto_fix(repo: Path) -> None:
    """Remove unused imports and variables with ruff's own safe fixes, no AI needed."""
    excludes = ",".join(sorted(SKIP_DIRS | {"tests", "test"}))
    run(
        [
            tool("ruff"),
            "check",
            "--isolated",
            "--select",
            RUFF_RULES,
            "--extend-exclude",
            excludes,
            "--fix",
            ".",
        ],
        cwd=repo,
    )


def _rel(filename: str, repo: Path) -> str:
    path = Path(filename)
    if path.is_absolute():
        try:
            return path.resolve().relative_to(repo.resolve()).as_posix()
        except ValueError:
            pass
    return path.as_posix().removeprefix("./")
