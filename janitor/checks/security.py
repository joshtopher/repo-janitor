"""Security check: known-vulnerable packages (pip-audit) and risky code (bandit)."""

from __future__ import annotations

import json
import tempfile
from pathlib import Path

from janitor.findings import Finding
from janitor.proc import SKIP_DIRS, run, tool

CHECK = "security"

# Bandit tests for hardcoded passwords and keys. A leaked secret is already public once it
# is pushed, so the fix is changing it, not editing the file: report it, never PR it.
SECRET_TESTS = {"B105", "B106", "B107"}
# Too noisy to be worth a PR: "you imported subprocess", "you used assert".
# B310 (urlopen allows file://) fires on every fixed https URL, so it's noise here too.
IGNORED_TESTS = {"B101", "B310", "B404", "B603", "B607"}
LEVELS = {"LOW": 1, "MEDIUM": 2, "HIGH": 3}


def requirements_for(repo: Path, out: Path) -> Path | None:
    """Write the repo's pinned dependencies to `out` without changing the repo."""
    if (repo / "uv.lock").exists():
        proc = run(
            [
                "uv",
                "export",
                "--frozen",
                "--no-hashes",
                "--no-dev",
                "--no-emit-project",
                "--format",
                "requirements-txt",
                "-o",
                str(out),
            ],
            cwd=repo,
        )
        return out if proc.returncode == 0 else None
    req = repo / "requirements.txt"
    if req.exists():
        return req
    if (repo / "pyproject.toml").exists():
        proc = run(
            ["uv", "pip", "compile", "pyproject.toml", "--no-header", "-q", "-o", str(out)],
            cwd=repo,
        )
        return out if proc.returncode == 0 else None
    return None


def parse_pip_audit(data: dict) -> list[Finding]:
    findings = []
    for dep in data.get("dependencies", []):
        vulns = dep.get("vulns") or []
        if not vulns:
            continue
        fixes = sorted(
            {v for vuln in vulns for v in vuln.get("fix_versions") or []}, key=_version_key
        )
        ids = sorted({vuln["id"] for vuln in vulns})
        name, version = dep["name"], dep.get("version", "?")
        target = fixes[-1] if fixes else None
        findings.append(
            Finding(
                check=CHECK,
                id=f"dep-{name.lower()}",
                path="dependencies",
                line=None,
                message=(
                    f"{name} {version} has known holes ({', '.join(ids[:5])}"
                    f"{', ...' if len(ids) > 5 else ''}); "
                    + (f"fixed in {target}" if target else "no fixed version yet")
                ),
                tool="pip-audit",
                fixable=target is not None,
                extra={"package": name, "version": version, "fix_version": target, "ids": ids},
            )
        )
    return findings


def parse_bandit(data: dict, repo: Path, min_level: str = "MEDIUM") -> list[Finding]:
    findings = []
    floor = LEVELS[min_level]
    for r in data.get("results", []):
        test = r.get("test_id", "")
        if test in IGNORED_TESTS:
            continue
        secret = test in SECRET_TESTS
        if not secret and (
            LEVELS.get(r.get("issue_severity"), 0) < floor
            or LEVELS.get(r.get("issue_confidence"), 0) < floor
        ):
            continue
        path = _rel(r["filename"], repo)
        findings.append(
            Finding(
                check=CHECK,
                id=f"{test.lower()}-{path.replace('/', '_')}-{r['line_number']}",
                path=path,
                line=r["line_number"],
                # Bandit quotes the secret itself; run summaries are public, so never repeat it.
                message="possible hardcoded password or key (value hidden)"
                if secret
                else r.get("issue_text", test),
                tool=f"bandit {test}",
                fixable=not secret,
            )
        )
    return findings


def find(repo: Path) -> list[Finding]:
    findings: list[Finding] = []
    with tempfile.TemporaryDirectory() as tmp:
        req = requirements_for(repo, Path(tmp) / "requirements.txt")
        if req is not None:
            proc = run(
                [
                    tool("pip-audit"),
                    "-r",
                    str(req),
                    "-f",
                    "json",
                    "--no-deps",
                    "--disable-pip",
                    "--progress-spinner",
                    "off",
                ]
            )
            # pip-audit exits 1 when it finds something; the JSON is still on stdout.
            if proc.stdout.strip():
                findings += parse_pip_audit(json.loads(proc.stdout))

    excludes = ",".join(str(repo / d) for d in sorted(SKIP_DIRS | {"tests", "test"}))
    proc = run([tool("bandit"), "-r", str(repo), "-f", "json", "-q", "-x", excludes])
    if proc.stdout.strip():
        findings += parse_bandit(json.loads(proc.stdout), repo)
    return findings


def _rel(filename: str, repo: Path) -> str:
    path = Path(filename)
    try:
        return path.resolve().relative_to(repo.resolve()).as_posix()
    except ValueError:
        return path.as_posix().removeprefix("./")


def _version_key(version: str) -> tuple:
    parts = []
    for piece in version.replace("-", ".").split("."):
        parts.append((0, int(piece), "") if piece.isdigit() else (1, 0, piece))
    return tuple(parts)
