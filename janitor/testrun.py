"""Run a target repo's own tests and lint, so a fix that breaks them never reaches a PR."""

from __future__ import annotations

import tomllib
from dataclasses import dataclass
from pathlib import Path

from janitor.proc import run


@dataclass
class TestResult:
    ok: bool
    ran: bool
    summary: str
    output: str = ""


def _pyproject(repo: Path) -> dict:
    path = repo / "pyproject.toml"
    if not path.exists():
        return {}
    try:
        return tomllib.loads(path.read_text(encoding="utf-8"))
    except tomllib.TOMLDecodeError:
        return {}


def lock_if_needed(repo: Path) -> bool:
    """After a dependency change, refresh uv.lock. Returns False if uv couldn't resolve."""
    if not (repo / "uv.lock").exists():
        return True
    return run(["uv", "lock"], cwd=repo).returncode == 0


def upgrade_packages(repo: Path, packages: list[str]) -> None:
    """Move vulnerable packages to their newest allowed version in uv.lock."""
    if not packages or not (repo / "uv.lock").exists():
        return
    args = ["uv", "lock"]
    for name in packages:
        args += ["--upgrade-package", name]
    run(args, cwd=repo)


def run_tests(repo: Path) -> TestResult:
    data = _pyproject(repo)
    if not data:
        return TestResult(ok=True, ran=False, summary="no Python tests set up, so none were run")
    sync = ["uv", "sync", "--all-groups"]
    if (repo / "uv.lock").exists():
        sync.append("--frozen")
    proc = run(sync, cwd=repo)
    if proc.returncode != 0:
        return TestResult(
            ok=False,
            ran=False,
            summary="couldn't install the repo",
            output=(proc.stderr or proc.stdout)[-3000:],
        )

    steps, outputs = [], []
    has_tests = (
        (repo / "tests").is_dir() or (repo / "test").is_dir() or "pytest" in data.get("tool", {})
    )
    if has_tests:
        proc = run(["uv", "run", "--no-sync", "pytest", "-q", "-x"], cwd=repo)
        # pytest exit 5 = no tests collected: not a failure.
        if proc.returncode not in (0, 5):
            return TestResult(
                ok=False,
                ran=True,
                summary="tests failed",
                output=(proc.stdout + proc.stderr)[-3000:],
            )
        steps.append("tests passed" if proc.returncode == 0 else "no tests collected")
        outputs.append(proc.stdout[-500:])
    if "ruff" in data.get("tool", {}):
        proc = run(["uv", "run", "--no-sync", "--with", "ruff", "ruff", "check", "."], cwd=repo)
        if proc.returncode != 0:
            return TestResult(
                ok=False,
                ran=True,
                summary="lint failed",
                output=(proc.stdout + proc.stderr)[-3000:],
            )
        steps.append("lint passed")
    if not steps:
        return TestResult(ok=True, ran=False, summary="the repo has no tests or lint set up")
    return TestResult(ok=True, ran=True, summary=", ".join(steps), output="\n".join(outputs))
