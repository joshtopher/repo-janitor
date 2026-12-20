"""AI-only checks for repos the plain tools don't cover (anything that isn't Python, such as a
Unity C# project). An agent with read-only tools finds the problems; the usual fixer, guards,
measurements and reviewbot do the rest. Without an agent call (dry runs, re-measuring) these
find nothing, so their findings are judged by reviewbot alone."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

from janitor.findings import Finding
from janitor.proc import SKIP_DIRS

READ_TOOLS = ["Read", "Glob", "Grep"]
MAX_FINDINGS = 8

COMMON = (
    "Skip vendored, third-party and generated code (folders such as Plugins, Packages, Library, "
    "ThirdParty, vendor, node_modules, build output). List only clear problems you can point to "
    "in the code, at most {n}. An empty list is fine; a wrong finding costs more than a missed one."
)

PROMPTS = {
    "security": (
        "Find real security problems in this repository's own source code: passwords, keys or "
        "tokens written in the code, unsafe deserialization of outside data, command or SQL "
        "injection, trusting data from the network or from other players without checks, and "
        "weak or misused crypto. " + COMMON + "\n"
        "Done means: each finding names the file and line and says what an attacker could do."
    ),
    "dead-code": (
        "Find code that nothing uses: functions, methods, classes and fields that are never "
        "referenced. Before listing one, search the whole repo for its name, including scene, "
        "prefab, asset and config text files. Never list engine callbacks (in Unity: Awake, "
        "Start, Update, OnEnable, OnTriggerEnter and the other MonoBehaviour messages), methods "
        "wired up in scenes, prefabs or UnityEvents, anything called with SendMessage or "
        "reflection, serialized fields, or public API. " + COMMON + "\n"
        "Done means: each finding names the file, line and exact name, and you searched the "
        "whole repo for that name and found no use."
    ),
}

SCHEMAS = {
    "security": {
        "type": "object",
        "properties": {
            "findings": {
                "type": "array",
                "maxItems": MAX_FINDINGS,
                "items": {
                    "type": "object",
                    "properties": {
                        "file": {"type": "string"},
                        "line": {"type": "integer"},
                        "kind": {
                            "type": "string",
                            "enum": [
                                "secret",
                                "injection",
                                "deserialization",
                                "network",
                                "crypto",
                                "other",
                            ],
                        },
                        "problem": {"type": "string", "maxLength": 300},
                    },
                    "required": ["file", "line", "kind", "problem"],
                    "additionalProperties": False,
                },
            }
        },
        "required": ["findings"],
        "additionalProperties": False,
    },
    "dead-code": {
        "type": "object",
        "properties": {
            "findings": {
                "type": "array",
                "maxItems": MAX_FINDINGS,
                "items": {
                    "type": "object",
                    "properties": {
                        "file": {"type": "string"},
                        "line": {"type": "integer"},
                        "kind": {
                            "type": "string",
                            "enum": ["function", "method", "class", "variable"],
                        },
                        "name": {"type": "string", "pattern": "^[A-Za-z_][A-Za-z0-9_]*$"},
                        "why": {"type": "string", "maxLength": 300},
                    },
                    "required": ["file", "line", "kind", "name", "why"],
                    "additionalProperties": False,
                },
            }
        },
        "required": ["findings"],
        "additionalProperties": False,
    },
}

PYTHON_MARKERS = ("pyproject.toml", "setup.py", "setup.cfg", "requirements.txt")
CODE_SUFFIXES = {
    ".py",
    ".cs",
    ".js",
    ".jsx",
    ".ts",
    ".tsx",
    ".go",
    ".rs",
    ".java",
    ".kt",
    ".swift",
    ".c",
    ".cc",
    ".cpp",
    ".h",
    ".hpp",
    ".gd",
    ".lua",
    ".rb",
    ".php",
}


def is_python_repo(repo: Path) -> bool:
    """Python if it has Python packaging files, or if most of its code files are .py."""
    if any((repo / m).exists() for m in PYTHON_MARKERS):
        return True
    counts: dict[str, int] = {}
    for path in repo.rglob("*"):
        rel = path.relative_to(repo)
        if path.suffix in CODE_SUFFIXES and not any(p in SKIP_DIRS for p in rel.parts):
            counts[path.suffix] = counts.get(path.suffix, 0) + 1
    return bool(counts) and max(counts, key=counts.get) == ".py"


def find(
    repo: Path, check: str, call: Callable[..., Any] | None, **agent_kwargs: Any
) -> list[Finding]:
    if call is None or check not in PROMPTS:
        return []
    result = call(
        PROMPTS[check].format(n=MAX_FINDINGS),
        schema=SCHEMAS[check],
        tools=READ_TOOLS,
        allowed_tools=READ_TOOLS,
        cwd=repo,
        label=f"janitor-find-{check}",
        **agent_kwargs,
    )
    out = []
    for i, item in enumerate(result.data.get("findings", []), 1):
        path = str(item["file"]).removeprefix("./")
        if check == "security":
            secret = item.get("kind") == "secret"
            message = (
                "possible password or key in the code (value hidden)"
                if secret
                else f"{item['kind']}: {item['problem']}"
            )
            out.append(
                Finding(
                    check=check,
                    id=f"ai-sec-{i}",
                    path=path,
                    line=item.get("line"),
                    message=message,
                    tool="security agent",
                    fixable=not secret,
                )
            )
        else:
            out.append(
                Finding(
                    check=check,
                    id=f"ai-dead-{i}",
                    path=path,
                    line=item.get("line"),
                    message=f"unused {item['kind']} '{item['name']}': {item['why']}",
                    tool="dead-code agent",
                )
            )
    return out
