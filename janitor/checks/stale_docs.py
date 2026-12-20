"""Stale docs check.

Two passes:
1. A script reads every Markdown file and checks the things it names in `code spans` and
   links: file paths must exist, function names and command-line flags must appear in the code.
2. An agent with read-only tools reads the README and the code and lists claims that are wrong
   (optional: it costs one Claude call per repo).
"""

from __future__ import annotations

import re
import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Any

from janitor.findings import Finding
from janitor.proc import SKIP_DIRS

CHECK = "stale-docs"

CODE_SPAN = re.compile(r"(?<!`)`([^`\n]+)`(?!`)")
FENCE = re.compile(r"^(```|~~~)")
LINK = re.compile(r"\[[^\]]*\]\(([^)\s#]+)(?:#[^)]*)?\)")
CALL = re.compile(r"^([A-Za-z_][A-Za-z0-9_\.]*)\(\)$")
FLAG = re.compile(r"(?<![\w-])(--[a-z][a-z0-9-]+)")
FILE_LIKE = re.compile(r"^[\w.\-/]+\.(py|md|toml|json|ya?ml|txt|cfg|ini|sh|js|ts|cs|rst)$")
DIR_LIKE = re.compile(r"^[\w.\-]+(/[\w.\-]+)*/$")
CODE_SUFFIXES = {".py", ".toml", ".cfg", ".ini", ".sh", ".yml", ".yaml", ".js", ".ts", ".cs"}
# Flags that belong to common tools, not to the repo, so a README may name them freely.
TOOL_FLAGS = {
    "--help",
    "--version",
    "--frozen",
    "--no-dev",
    "--python",
    "--upgrade",
    "--dev",
    "--group",
    "--extra",
    "--all-extras",
    "--locked",
    "--fix",
    "--force",
    "--global",
    "--save-dev",
    "--user",
    "--depth",
    "--branch",
    "--recurse-submodules",
    "--editable",
    "--no-cache",
    "--quiet",
    "--verbose",
    "--output-format",
    "--print",
    "--json-schema",
    "--tools",
    "--allowedTools",
}

CLAIMS_SCHEMA = {
    "type": "object",
    "properties": {
        "wrong_claims": {
            "type": "array",
            "maxItems": 10,
            "items": {
                "type": "object",
                "properties": {
                    "file": {"type": "string"},
                    "line": {"type": "integer"},
                    "claim": {"type": "string", "maxLength": 300},
                    "why": {"type": "string", "maxLength": 400},
                },
                "required": ["file", "line", "claim", "why"],
                "additionalProperties": False,
            },
        }
    },
    "required": ["wrong_claims"],
    "additionalProperties": False,
}

CLAIMS_PROMPT = """You check whether a repo's docs still match its code.
Read README.md (and other Markdown docs if there are a few), then read the code they describe.
List only claims that are clearly wrong today: a function, file, command, flag, setting,
default value or behavior that the code no longer has or does differently.
Do not list style problems, missing docs, or things you are unsure about. An empty list is fine.
Give the doc file path relative to the repo root and the line number of the claim.
Done means: each listed claim names its doc file and line, and says what the code does instead,
pointing to the file that shows it."""


def doc_files(repo: Path) -> list[Path]:
    out = []
    for path in repo.rglob("*.md"):
        rel = path.relative_to(repo)
        if any(part in SKIP_DIRS for part in rel.parts) or rel.parts[0] == ".github":
            continue
        if path.name.upper() in {"CHANGELOG.MD", "LICENSE.MD"}:
            continue  # a changelog is history: old names in it are correct
        out.append(path)
    return sorted(out)


def code_text(repo: Path) -> str:
    chunks = []
    for path in repo.rglob("*"):
        rel = path.relative_to(repo)
        if (
            path.is_file()
            and path.suffix in CODE_SUFFIXES
            and not any(part in SKIP_DIRS for part in rel.parts)
        ):
            try:
                chunks.append(path.read_text(encoding="utf-8", errors="ignore"))
            except OSError:
                continue
    return "\n".join(chunks)


def _exists(
    token: str,
    doc: Path,
    repo: Path,
    names: set[str] | None = None,
    paths: set[str] | None = None,
) -> bool:
    token = token.strip().removeprefix("./")
    bare = token.rstrip("/")
    if names is not None and "/" not in bare and bare in names:
        return True  # a bare file name like `run_round.py` may live in any folder
    if token.startswith(("http://", "https://", "mailto:", "/", "~", "$")):
        return True
    # Relative to the doc's folder or any folder above it, up to the repo root.
    base = doc.parent
    while True:
        if (base / token).exists():
            return True
        if base == repo or repo not in base.parents:
            break
        base = base.parent
    # Docs often write paths from a project folder (Unity: Assets/_Project/...), so accept
    # any real path that ends with the one written.
    if paths is not None and any(p == bare or p.endswith("/" + bare) for p in paths):
        return True
    # Ignored by git (Unity's Library/, Temp/, Logs/): right to mention, never checked in.
    for candidate in (bare, bare + "/", bare + "/x"):  # a dir pattern needs a path inside
        proc = subprocess.run(
            ["git", "check-ignore", "-q", "--no-index", candidate], cwd=repo, capture_output=True
        )
        if proc.returncode == 0:
            return True
    return False


def scan(repo: Path, python: bool = True) -> list[Finding]:
    code = code_text(repo)
    all_paths = [
        p
        for p in repo.rglob("*")
        if not any(part in SKIP_DIRS for part in p.relative_to(repo).parts)
    ]
    names = {p.name for p in all_paths}
    paths = {p.relative_to(repo).as_posix() for p in all_paths}
    findings: list[Finding] = []
    seen: set[tuple[str, str]] = set()

    def add(doc_rel: str, line_no: int, token: str, message: str) -> None:
        if (doc_rel, token) in seen:
            return
        seen.add((doc_rel, token))
        slug = re.sub(r"[^a-z0-9]+", "-", token.lower()).strip("-")[:40]
        findings.append(
            Finding(
                check=CHECK,
                id=f"doc-{doc_rel.replace('/', '_')}-{slug}",
                path=doc_rel,
                line=line_no,
                message=message,
                tool="docs script",
            )
        )

    for doc in doc_files(repo):
        doc_rel = doc.relative_to(repo).as_posix()
        in_fence = False
        for line_no, line in enumerate(
            doc.read_text(encoding="utf-8", errors="ignore").splitlines(), 1
        ):
            if FENCE.match(line.strip()):
                in_fence = not in_fence
                continue
            for target in LINK.findall(line):
                if not target.startswith(("http", "mailto:", "#")) and not _exists(
                    target, doc, repo, paths=paths
                ):
                    add(doc_rel, line_no, target, f"links to `{target}`, which doesn't exist")
            spans = CODE_SPAN.findall(line) if not in_fence else []
            for span in spans:
                span = span.strip()
                if FILE_LIKE.match(span) or DIR_LIKE.match(span):
                    if not _exists(span, doc, repo, names, paths):
                        add(doc_rel, line_no, span, f"names `{span}`, which doesn't exist")
                    continue
                call = CALL.match(span) if python else None  # `name()` lookup is Python-only
                if call:
                    name = call.group(1).split(".")[-1]
                    if not re.search(rf"\b(def|class)\s+{re.escape(name)}\b", code):
                        add(
                            doc_rel,
                            line_no,
                            span,
                            f"names `{span}`, which isn't defined in the code",
                        )
            # Flags are checked in code spans and fenced commands alike.
            for flag in FLAG.findall(" ".join(spans) if not in_fence else line):
                if flag not in TOOL_FLAGS and flag not in code:
                    add(
                        doc_rel,
                        line_no,
                        flag,
                        f"mentions flag `{flag}`, which the code doesn't have",
                    )
    return findings


def agent_claims(repo: Path, call: Callable[..., Any], **agent_kwargs: Any) -> list[Finding]:
    result = call(
        CLAIMS_PROMPT,
        schema=CLAIMS_SCHEMA,
        tools=["Read", "Glob", "Grep"],
        allowed_tools=["Read", "Glob", "Grep"],
        cwd=repo,
        label="janitor-docs-claims",
        **agent_kwargs,
    )
    out = []
    for i, item in enumerate(result.data.get("wrong_claims", []), 1):
        out.append(
            Finding(
                check=CHECK,
                id=f"claim-{i}",
                path=item["file"],
                line=item.get("line"),
                message=f"{item['claim']}: {item['why']}",
                tool="docs agent",
            )
        )
    return out


def find(
    repo: Path, call: Callable[..., Any] | None = None, python: bool = True, **agent_kwargs: Any
) -> list[Finding]:
    findings = scan(repo, python)
    if call is not None and doc_files(repo):
        findings += agent_claims(repo, call, **agent_kwargs)
    return findings
