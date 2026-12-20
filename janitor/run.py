"""repo-janitor: check repos, open one fix PR per fix type, have reviewbot review it until it
passes (or give up and label it needs-you), and leave every PR open. Never merges."""

from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from janitor import evidence, fixer, gitops, scope, testrun
from janitor.checks import agentic, dead_code, security, stale_docs
from janitor.config import Config, load_config
from janitor.findings import Finding
from janitor.proc import is_excluded, repo_excludes
from janitor.review import review_diff

TITLES = {
    "security": "Fix security findings",
    "stale-docs": "Update stale docs",
    "dead-code": "Remove dead code",
    "bugs": "Fix likely bugs",
    "performance": "Speed up per-frame code",
    "multiplayer": "Fix host and client mistakes",
    "cleanup": "Clean up leaked events and objects",
}
MAX_FINDINGS_PER_PR = 15


@dataclass
class PRPlan:
    repo: str
    check: str
    findings: list[Finding]
    status: str = "planned"  # planned, opened, dropped, skipped
    note: str = ""
    url: str = ""
    approved: bool | None = None
    rounds: list[dict] = field(default_factory=list)
    private_label: str = ""  # set for private repos: shown instead of any detail
    known: list[Finding] = field(default_factory=list)  # found but over the per-PR cap

    def public_view(self) -> PRPlan:
        """What may appear in public logs and files. For a private repo: the fix type, the
        count and the outcome only. No repo name, link, file paths, findings or review notes."""
        if not self.private_label:
            return self
        return PRPlan(
            repo=self.private_label,
            check=self.check,
            findings=[],
            status=self.status,
            approved=self.approved,
            rounds=[{"round": r["round"], "approved": r["approved"]} for r in self.rounds],
            private_label=self.private_label,
        )


@dataclass
class RunReport:
    started: str
    dry_run: bool
    prs: list[PRPlan] = field(default_factory=list)
    report_only: list[Finding] = field(default_factory=list)  # leaked secrets and the like
    errors: list[str] = field(default_factory=list)
    private_report_only: int = 0
    unchanged: list[str] = field(default_factory=list)  # skipped: no new commits

    def to_json(self) -> dict:
        return {
            "started": self.started,
            "dry_run": self.dry_run,
            "prs": [
                {
                    "repo": p.repo,
                    "finding_count": n,
                    "check": p.check,
                    "status": p.status,
                    "note": p.note,
                    "url": p.url,
                    "approved": p.approved,
                    "rounds": p.rounds,
                    "findings": [f.as_dict() for f in p.findings],
                }
                for p, n in ((x.public_view(), len(x.findings)) for x in self.prs)
            ],
            "report_only": [f.as_dict() for f in self.report_only],
            "private_report_only": self.private_report_only,
            "unchanged": self.unchanged,
            "errors": self.errors,
        }

    def markdown(self) -> str:
        lines = [
            f"## repo-janitor run, {self.started}" + (" (dry run)" if self.dry_run else ""),
            "",
        ]
        if self.prs:
            lines += ["| Repo | Fix type | Findings | Result |", "| --- | --- | --- | --- |"]
            for plan in self.prs:
                p, count = plan.public_view(), len(plan.findings)
                result = p.url or p.status
                if p.approved is not None:
                    result += " (bot-approved)" if p.approved else " (needs-you)"
                if p.note:
                    result += f": {p.note}"
                lines.append(f"| {p.repo} | {p.check} | {count} | {result} |")
        else:
            lines.append("Nothing to fix.")
        if self.unchanged:
            lines += ["", f"Skipped, no new commits: {', '.join(self.unchanged)}"]
        reasons = Counter(
            r["reason"]
            for p in self.prs
            for r in p.public_view().rounds
            if not r["approved"] and r.get("reason")
        )
        if reasons:
            # A reason that keeps coming back is a candidate for a plain check.
            lines += [
                "",
                "**Review reasons this run:** "
                + ", ".join(f"{k} ({v})" for k, v in reasons.most_common()),
            ]
        if self.report_only:
            lines += ["", "**Look at these yourself (never put in a PR):**", ""]
            lines += [f"- {f.short()}" for f in self.report_only]
        if self.private_report_only:
            lines += [
                "",
                f"**{self.private_report_only} leaked-key warning(s) in private repos.** Details "
                "are hidden here; run the bot with --local on that repo to see them.",
            ]
        if self.errors:
            lines += ["", "**Errors:**", ""] + [f"- {e}" for e in self.errors]
        return "\n".join(lines) + "\n"


def find_issues(
    repo_dir: Path,
    check: str,
    call: Callable[..., Any] | None,
    agent_kwargs: dict,
    files: list[str] | None = None,
) -> list[Finding]:
    python = agentic.is_python_repo(repo_dir)
    if check == "stale-docs":
        found = stale_docs.find(repo_dir, call, python=python, **agent_kwargs)
    elif not python:
        # No language tools for this repo yet: go straight to the AI check, reading today's
        # files closely (changed in the last day, plus a slice that rotates through the repo).
        found = agentic.find(repo_dir, check, call, files=files or [], **agent_kwargs)
    elif check in agentic.UNITY_KINDS:
        found = []  # these AI kinds are for repos the plain tools don't cover
    elif check == "security":
        found = security.find(repo_dir)
    elif check == "dead-code":
        found = dead_code.find(repo_dir)
    else:
        raise ValueError(check)
    skip = repo_excludes(repo_dir)
    return [f for f in found if f.path == "dependencies" or not is_excluded(f.path, skip)]


def report_text(plan: PRPlan, fix: fixer.FixResult | None, measured: evidence.Evidence) -> str:
    parts = ["Findings this change should fix:"]
    parts += [f"- {f.short()}" for f in plan.findings]
    if fix:
        parts += ["", f"Fixer's summary (its own claim): {fix.summary}"]
        if fix.skipped:
            parts += ["Skipped on purpose:"] + [f"- {s['id']}: {s['why']}" for s in fix.skipped]
    parts += ["", measured.markdown()]
    return "\n".join(parts)


RETHINK = (
    "This is the second rejection in a row for the same reason, so trying the same fix again "
    "probably won't work. First check the assumption behind it: is the finding itself wrong "
    "(a false alarm, or code that is used after all)? If so, undo that part and skip the finding "
    "with the reason. Otherwise fix it a different way."
)


def review_feedback(verdict, previous_reason: str | None) -> str:
    """What the fixer is told after a rejection: the must-fix items only, not the nitpicks."""
    items = [f.issue for f in verdict.must_fix]
    body = "\n".join(f"- {i}" for i in items) if items else verdict.notes
    text = f"Rejected for: {verdict.reason}.\nMust fix:\n{body}"
    if previous_reason is not None and previous_reason == verdict.reason:
        text = f"{RETHINK}\n\n{text}"
    return text


def pr_body(plan: PRPlan, fix: fixer.FixResult | None, measured: evidence.Evidence) -> str:
    lines = [
        f"repo-janitor found {len(plan.findings)} {plan.check} issue(s) and fixed what it safely "
        "could. reviewbot reviews this PR below. It stays open for you: the bot never merges.",
        "",
        "### Found",
        "",
    ]
    lines += [
        f"- `{f.path}{':' + str(f.line) if f.line else ''}` {f.message} ({f.tool})"
        for f in plan.findings
    ]
    if fix:
        lines += ["", "### Changed", "", fix.summary]
        if fix.skipped:
            lines += ["", "### Left alone", ""]
            lines += [f"- {s['id']}: {s['why']}" for s in fix.skipped]
    lines += ["", "### What the bot measured", "", measured.markdown()]
    return "\n".join(lines)


class Janitor:
    def __init__(
        self,
        cfg: Config,
        *,
        gh: Any = None,
        call: Callable[..., Any] | None = None,
        reviewer: Callable[..., Any] | None = None,
        cost_log: str = "runs/agent_costs.jsonl",
        workdir: Path | None = None,
        rotation_file: str | None = None,
    ):
        self.cfg = cfg
        self.gh = gh
        self.call = call
        self.reviewer = reviewer
        self.agent_kwargs = {"cost_log": cost_log, "daily_cap": cfg.daily_cap}
        self.workdir = workdir
        self.baseline = testrun.TestResult(ok=True, ran=False, summary="not run")
        self.rotation = scope.Rotation(rotation_file)

    # ---------- one repo ----------

    def plan_repo(
        self, repo: str, repo_dir: Path, report: RunReport, use_agent: bool
    ) -> list[PRPlan]:
        open_checks: set[str] = set()
        if self.gh is not None:
            for pr in self.gh.open_bot_prs(repo):
                for check in TITLES:
                    if pr["head"]["ref"].startswith(f"janitor/{check}-"):
                        open_checks.add(check)
        plans = []
        files: list[str] = []
        ai_repo = use_agent and not agentic.is_python_repo(repo_dir)
        if ai_repo:
            # Today's close-read files: changed in the last day, plus the next slice.
            files = scope.pick(repo_dir, self.rotation.current(repo))
        for check in self.cfg.checks:
            if check in open_checks:
                # Don't spend a call finding more of what an open PR already covers.
                plans.append(
                    PRPlan(
                        repo=repo,
                        check=check,
                        findings=[],
                        status="skipped",
                        note="a janitor PR for this is already open",
                    )
                )
                continue
            try:
                found = find_issues(
                    repo_dir, check, self.call if use_agent else None, self.agent_kwargs, files
                )
            except Exception as e:  # one broken check shouldn't stop the others
                report.errors.append(f"{repo} {check}: {e}")
                continue
            report.report_only += [f for f in found if not f.fixable]
            all_fixable = [f for f in found if f.fixable]
            fixable = all_fixable[:MAX_FINDINGS_PER_PR]
            if not fixable:
                continue
            plan = PRPlan(repo=repo, check=check, findings=fixable)
            # Findings past the per-PR cap aren't fixed this time, but they aren't "new" either.
            plan.known = all_fixable[MAX_FINDINGS_PER_PR:]
            plans.append(plan)
        if ai_repo:
            self.rotation.advance(repo)
        return plans

    def make_fix(
        self, repo_dir: Path, plan: PRPlan, base: str
    ) -> tuple[fixer.FixResult | None, str, testrun.TestResult]:
        """Edit the clone on a new branch and commit. Returns the fix, status, test result."""
        fix = None
        if plan.check == "dead-code":
            dead_code.auto_fix(repo_dir)  # unused imports/variables: ruff's own safe fixes
        if plan.check == "security":
            deps = [f.extra["package"] for f in plan.findings if f.id.startswith("dep-")]
            testrun.upgrade_packages(repo_dir, deps)
        needs_agent = [
            f
            for f in plan.findings
            if not f.extra.get("auto_fix") and not _fixed_by_lock(repo_dir, f)
        ]
        if needs_agent:
            fix = fixer.fix(repo_dir, plan.check, needs_agent, call=self.call, **self.agent_kwargs)
        status, tests = self._settle(repo_dir, plan, "Fix " + plan.check + " findings", fix)
        return fix, status, tests

    def _settle(
        self, repo_dir: Path, plan: PRPlan, message: str, fix: fixer.FixResult | None
    ) -> tuple[str, testrun.TestResult]:
        """Keep allowed edits, run tests, commit. Status: committed, dropped or unchanged."""
        kept, dropped = gitops.keep_allowed(repo_dir, plan.check, _paths(plan))
        if dropped:
            plan.note = f"reverted edits outside this fix type: {', '.join(dropped[:5])}"
        if plan.check == "security" and "pyproject.toml" in kept:
            if not testrun.lock_if_needed(repo_dir):
                return "dropped", testrun.TestResult(
                    ok=False, ran=False, summary="uv couldn't update uv.lock"
                )
            kept, _ = gitops.keep_allowed(repo_dir, plan.check, _paths(plan))
        tests = testrun.run_tests(repo_dir)
        # uv sync may create files (.venv, a refreshed lock); keep only allowed ones again.
        kept, _ = gitops.keep_allowed(repo_dir, plan.check, _paths(plan))
        # A fix that breaks passing tests is dropped. If the tests were already failing
        # before, keep it: reviewbot sees both results and decides.
        if not tests.ok and self.baseline.ok:
            return "dropped", tests
        title = f"{message}\n\n" + (fix.summary if fix else "Automatic fixes from ruff.")
        if not gitops.commit(
            repo_dir, kept, title, self.cfg.bot_name, self.cfg.bot_email, self.cfg.co_author
        ):
            return "unchanged", tests
        return "committed", tests

    def measure(
        self, repo_dir: Path, plan: PRPlan, fix: fixer.FixResult | None, tests: testrun.TestResult
    ) -> evidence.Evidence:
        """Re-run the same plain check (no AI) and compare with what it found before."""
        after = find_issues(repo_dir, plan.check, None, {})
        skipped = [s["id"] for s in fix.skipped] if fix else []
        ev = evidence.compare(
            plan.findings, [f for f in after if f.fixable], skipped, known=plan.known
        )
        ev.tests_before = self.baseline.summary
        ev.tests_after = tests.summary
        ev.tests_ok = tests.ok or not self.baseline.ok
        if plan.check == "dead-code":
            # Agent findings can't be re-detected, so prove every one the fixer didn't skip.
            removed = ev.gone + [f for f in ev.agent_only if f.id not in skipped]
            proof = evidence.deletion_proof(repo_dir, removed)
            if proof is not None:
                ev.extra.append(proof)
        return ev

    def review_loop(
        self,
        repo: str,
        repo_dir: Path,
        plan: PRPlan,
        base: str,
        branch: str,
        fix: fixer.FixResult | None,
        measured: evidence.Evidence,
        pr_number: int | None,
    ) -> None:
        previous_reason = None
        for round_no in range(1, self.cfg.review_rounds + 1):
            diff = gitops.diff_from(repo_dir, base)
            kwargs = dict(self.agent_kwargs)
            if self.reviewer is not None:
                kwargs["reviewer"] = self.reviewer
            verdict = review_diff(
                plan.check,
                diff,
                report_text(plan, fix, measured),
                evidence=measured.for_reviewbot(plan.check),
                **kwargs,
            )
            plan.rounds.append(
                {
                    "round": round_no,
                    "approved": verdict.approved,
                    "reason": verdict.reason,
                    "notes": verdict.notes,
                    "findings": [[f.severity, f.issue] for f in verdict.findings],
                    "evidence": measured.markdown(),
                }
            )
            if pr_number is not None:
                head = "approved" if verdict.approved else f"changes needed (`{verdict.reason}`)"
                listed = "".join(f"\n- **{f.severity}:** {f.issue}" for f in verdict.findings)
                self.gh.comment(
                    repo,
                    pr_number,
                    f"**reviewbot, round {round_no}: {head}**\n\n{verdict.notes}{listed}",
                )
            if verdict.approved:
                plan.approved = True
                return
            if round_no == self.cfg.review_rounds:
                break
            feedback = review_feedback(verdict, previous_reason)
            previous_reason = verdict.reason
            fix = fixer.fix(
                repo_dir,
                plan.check,
                plan.findings,
                call=self.call,
                feedback=feedback,
                **self.agent_kwargs,
            )
            status, tests = self._settle(repo_dir, plan, f"Address review round {round_no}", fix)
            if status != "committed":
                if pr_number is not None:
                    note = (
                        f"The fixer made no more changes after round {round_no}."
                        if status == "unchanged"
                        else f"The fix for round {round_no} was dropped: {tests.summary}."
                    )
                    self.gh.comment(repo, pr_number, note)
                # Throw away the uncommitted attempt; the last good commit stays.
                gitops.git(repo_dir, "checkout", "-q", "--", ".")
                gitops.git(repo_dir, "clean", "-fdq", "-e", ".venv")
                break
            measured = self.measure(repo_dir, plan, fix, tests)
            if pr_number is not None:
                gitops.push(repo_dir, branch, getattr(self.gh, "token", None))
        plan.approved = False

    def run_repo(
        self,
        repo: str,
        report: RunReport,
        *,
        dry_run: bool,
        budget: int,
        local_dir: Path | None = None,
    ) -> int:
        """Returns how many PRs were opened (or would be, in a dry run). For a private repo,
        everything that reaches the report is cut down to what is safe to show publicly."""
        if not self.cfg.is_private(repo):
            return self._run_repo(repo, report, dry_run=dry_run, budget=budget, local_dir=local_dir)
        label = self.cfg.private_label(repo)
        n_prs, n_report, n_err = len(report.prs), len(report.report_only), len(report.errors)
        try:
            return self._run_repo(repo, report, dry_run=dry_run, budget=budget, local_dir=local_dir)
        except Exception:
            report.errors.append(f"{label}: the run failed (details hidden for a private repo)")
            return 0
        finally:
            for plan in report.prs[n_prs:]:
                plan.private_label = label
            report.private_report_only += len(report.report_only) - n_report
            del report.report_only[n_report:]
            hidden = len(report.errors) - n_err
            if hidden > 0 and not report.errors[-1].startswith(label):
                del report.errors[n_err:]
                report.errors.append(f"{label}: {hidden} error(s) (details hidden)")

    def _run_repo(
        self,
        repo: str,
        report: RunReport,
        *,
        dry_run: bool,
        budget: int,
        local_dir: Path | None = None,
    ) -> int:
        with tempfile.TemporaryDirectory(dir=self.workdir) as tmp:
            repo_dir = local_dir or Path(tmp) / "repo"
            if local_dir is None:
                gitops.clone(self.gh.clone_url(repo), repo_dir, self.gh.token)
                gitops.deepen(repo_dir, self.gh.token)  # a day's history, to see what changed
            plans = self.plan_repo(repo, repo_dir, report, use_agent=not dry_run)
            report.prs += plans
            todo = [p for p in plans if p.status == "planned"][:budget]
            for p in plans:
                if p.status == "planned" and p not in todo:
                    p.status, p.note = "skipped", "over this run's PR limit"
            if dry_run or not todo:
                return len(todo)
            base = gitops.git(repo_dir, "rev-parse", "--abbrev-ref", "HEAD").strip()
            base_sha = gitops.git(repo_dir, "rev-parse", "HEAD").strip()
            # Tests before any change, so a fix is judged against where the repo started.
            self.baseline = testrun.run_tests(repo_dir)
            if self.gh is not None:
                self.gh.ensure_labels(repo)
            opened = 0
            stamp = datetime.now(UTC).strftime("%Y%m%d-%H%M")
            for plan in todo:
                gitops.git(repo_dir, "checkout", "-q", base)
                gitops.git(repo_dir, "clean", "-fdq", "-e", ".venv")
                branch = f"janitor/{plan.check}-{stamp}"
                gitops.new_branch(repo_dir, branch)
                try:
                    fix, status, tests = self.make_fix(repo_dir, plan, base_sha)
                except Exception as e:
                    plan.status, plan.note = "dropped", f"fixer failed: {e}"
                    continue
                if status != "committed":
                    plan.status = "dropped"
                    plan.note = tests.summary if status == "dropped" else "the fix changed nothing"
                    continue
                measured = self.measure(repo_dir, plan, fix, tests)
                number = None
                if self.gh is not None:
                    gitops.push(repo_dir, branch, self.gh.token)
                    pr = self.gh.create_pr(
                        repo, branch, base, TITLES[plan.check], pr_body(plan, fix, measured)
                    )
                    number, plan.url = pr["number"], pr["html_url"]
                    self.gh.add_labels(repo, number, [f"fix: {plan.check}"])
                plan.status = "opened"
                opened += 1
                try:
                    self.review_loop(repo, repo_dir, plan, base_sha, branch, fix, measured, number)
                except Exception as e:
                    report.errors.append(f"{repo} {plan.check} review: {e}")
                    plan.approved = False
                if number is not None:
                    self.gh.add_labels(
                        repo, number, ["bot-approved" if plan.approved else "needs-you"]
                    )
            return opened


def _paths(plan: PRPlan) -> set[str]:
    return {f.path for f in plan.findings}


def _fixed_by_lock(repo_dir: Path, finding: Finding) -> bool:
    """True if `uv lock --upgrade-package` already moved this package past its fix version."""
    if not finding.id.startswith("dep-") or not (repo_dir / "uv.lock").exists():
        return False
    fix_version = finding.extra.get("fix_version")
    name = finding.extra.get("package", "").lower().replace("_", "-")
    text = (repo_dir / "uv.lock").read_text(encoding="utf-8")
    current = None
    for block in text.split("[[package]]"):
        if f'name = "{name}"' in block:
            for line in block.splitlines():
                if line.startswith("version = "):
                    current = line.split('"')[1]
                    break
    if current is None or fix_version is None:
        return False
    return security._version_key(current) >= security._version_key(fix_version)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--config", default="janitor.toml")
    ap.add_argument("--repo", action="append", help="limit to these repos (must be in the config)")
    ap.add_argument(
        "--dry-run",
        action="store_true",
        help="run the plain checks and list the PRs it would open; no Claude calls, no PRs",
    )
    ap.add_argument(
        "--local",
        type=Path,
        help="work on a local folder instead of GitHub: commits on a local branch, no push",
    )
    ap.add_argument(
        "--skip-unchanged",
        type=float,
        metavar="HOURS",
        help="skip repos with no new commits in this many hours (the daily schedule uses 25)",
    )
    ap.add_argument("--out", default="runs")
    args = ap.parse_args(argv)

    cfg = load_config(args.config)
    report = RunReport(
        started=datetime.now(UTC).isoformat(timespec="seconds"), dry_run=args.dry_run
    )
    from agentcall import call_agent  # imported here so tests and dry runs need no Claude Code

    call = None if args.dry_run else call_agent
    if args.local:
        janitor = Janitor(cfg, call=call)
        janitor.run_repo(
            args.local.name,
            report,
            dry_run=args.dry_run,
            budget=cfg.max_prs,
            local_dir=args.local.resolve(),
        )
    else:
        # "private-1" picks the first private repo, so a manual run never shows its real name
        # in the run's inputs, which GitHub displays without hiding.
        repos = (
            [cfg.resolve_label(r) for r in args.repo]
            if args.repo
            else (cfg.repos + cfg.private_repos)
        )
        not_allowed = [r for r in repos if not cfg.allows(r)]
        if not_allowed:
            print(f"{len(not_allowed)} repo(s) aren't allowed (not in janitor.toml or the secret)")
            return 2
        if not repos:
            print("No repos in janitor.toml or JANITOR_PRIVATE_REPOS, so there is nothing to do.")
            return 0
        from janitor.github import GitHub

        janitor = Janitor(cfg, gh=GitHub(), call=call, rotation_file="state/rotation.json")
        budget = cfg.max_prs
        since = None
        if args.skip_unchanged:
            since = (datetime.now(UTC) - timedelta(hours=args.skip_unchanged)).strftime(
                "%Y-%m-%dT%H:%M:%SZ"
            )
        for repo in repos:
            if since and not janitor.gh.has_commits_since(repo, since):
                # Nothing changed since the last daily run, so no Claude calls are spent on it.
                report.unchanged.append(cfg.private_label(repo) if cfg.is_private(repo) else repo)
                continue
            try:
                budget -= janitor.run_repo(repo, report, dry_run=args.dry_run, budget=budget)
            except Exception as e:  # run_repo already hides private repos' errors
                report.errors.append(f"{repo}: {e}")

    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    stamp = report.started.replace(":", "").replace("-", "")
    (out / f"run-{stamp}.json").write_text(json.dumps(report.to_json(), indent=2), encoding="utf-8")
    md = report.markdown()
    print(md)
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as f:
            f.write(md)
    return 1 if report.errors else 0


if __name__ == "__main__":
    sys.exit(main())
