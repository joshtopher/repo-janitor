import re
import subprocess
from pathlib import Path

from reviewbot import Verdict

from janitor.config import Config
from janitor.run import Janitor, RunReport


def sh(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=repo, capture_output=True, text=True, check=True
    ).stdout


def make_repo(root: Path) -> Path:
    repo = root / "target"
    (repo / "pkg").mkdir(parents=True)
    (repo / "pkg" / "core.py").write_text(
        "import os\n\n\ndef main():\n    return 1\n\n\ndef old_helper():\n    return 2\n",
        encoding="utf-8",
    )
    (repo / "README.md").write_text("Call `main()` or `gone()`.\n", encoding="utf-8")
    (repo / "pkg" / "__init__.py").write_text("", encoding="utf-8")
    (repo / ".github" / "workflows").mkdir(parents=True)
    (repo / ".github" / "workflows" / "ci.yml").write_text("name: ci\n", encoding="utf-8")
    sh(repo.parent, "init", "-q", "-b", "main", str(repo))
    sh(repo, "add", ".")
    sh(repo, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", "init")
    return repo


class Result:
    def __init__(self, data):
        self.data = data
        self.cost_usd = 0.01


class FakeAgent:
    """Stands in for agentcall.call_agent: edits files like the fixer would."""

    def __init__(self):
        self.labels = []

    def __call__(self, prompt, *, cwd=None, label="agent", **kw):
        self.labels.append(label)
        repo = Path(cwd)
        if label == "janitor-docs-claims":
            return Result({"wrong_claims": []})
        if label == "janitor-fix-dead-code":
            core = repo / "pkg" / "core.py"
            text = core.read_text()
            text = text.replace("\n\ndef old_helper():\n    return 2\n", "")
            if "review" in prompt:
                text = text.replace("def main():", "def main():  # entry point")
            core.write_text(text)
            # A fixer must never touch workflows, or code files without a finding; both reverted.
            (repo / ".github" / "workflows" / "ci.yml").write_text("name: hacked\n")
            (repo / "pkg" / "__init__.py").write_text("x = 1\n")
            keep = re.findall(r"\[(\S+)\] [^\n]*unused function 'main'", prompt)
            skipped = [{"id": i, "why": "entry point"} for i in keep]
            return Result({"summary": "Removed old_helper.", "fixed": ["x"], "skipped": skipped})
        if label == "janitor-fix-stale-docs":
            (repo / "README.md").write_text("Call `main()`.\n")
            (repo / "pkg" / "core.py").write_text("changed = True\n")  # not allowed: docs only
            return Result({"summary": "Dropped gone().", "fixed": ["x"], "skipped": []})
        raise AssertionError(label)


class FakeReviewer:
    def __init__(self, verdicts):
        self.verdicts = list(verdicts)
        self.seen = []

    def __call__(self, *, code, report, reasons, evidence, require_evidence, **kw):
        assert require_evidence and evidence
        self.seen.append((code, [(e.name, e.passed) for e in evidence], kw["second_opinion"]))
        return self.verdicts.pop(0)


class FakeGitHub:
    token = None

    def __init__(self):
        self.prs, self.labels, self.comments = [], [], []

    def open_bot_prs(self, repo):
        return []

    def ensure_labels(self, repo):
        pass

    def create_pr(self, repo, head, base, title, body):
        self.prs.append((head, base, title, body))
        return {"number": len(self.prs), "html_url": f"https://example.test/pr/{len(self.prs)}"}

    def add_labels(self, repo, number, labels):
        self.labels.append((number, tuple(labels)))

    def comment(self, repo, number, body):
        self.comments.append((number, body))


def test_full_run_on_local_repo(tmp_path, monkeypatch):
    repo = make_repo(tmp_path)
    pushes = []
    monkeypatch.setattr("janitor.gitops.push", lambda r, b, t=None: pushes.append(b))
    cfg = Config(checks=["stale-docs", "dead-code"], review_rounds=3)
    agent = FakeAgent()
    reviewer = FakeReviewer(
        [
            Verdict(True, None, "Docs match the code."),
            Verdict(False, "still_used", "main is an entry point; say so."),
            Verdict(True, None, "Looks right now."),
        ]
    )
    gh = FakeGitHub()
    janitor = Janitor(cfg, gh=gh, call=agent, reviewer=reviewer, cost_log=str(tmp_path / "c.jsonl"))
    report = RunReport(started="t", dry_run=False)
    opened = janitor.run_repo("me/target", report, dry_run=False, budget=3, local_dir=repo)

    assert opened == 2
    assert [p[2] for p in gh.prs] == ["Update stale docs", "Remove dead code"]
    docs, dead = report.prs
    assert docs.approved and dead.approved
    assert [r["approved"] for r in dead.rounds] == [False, True]
    assert (2, ("fix: dead-code",)) in gh.labels and (2, ("bot-approved",)) in gh.labels
    assert any("round 1: changes needed (`still_used`)" in c[1] for c in gh.comments)
    assert len(pushes) == 3  # docs PR, dead-code PR, dead-code review fix
    # Every review got the bot's measurements; the dead-code re-run found nothing left.
    assert ("dead-code check re-run on the branch", True) in reviewer.seen[1][1]
    assert all(not seen[2] for seen in reviewer.seen)  # second reviewer only for security
    assert "What the bot measured" in gh.prs[1][3]
    assert ("removed names are used nowhere", True) in reviewer.seen[1][1]

    # Docs PR touched only the README; the workflow file was never changed.
    files = sh(repo, "diff", "--name-only", "main", docs_branch(gh, 0)).split()
    assert files == ["README.md"]
    files = sh(repo, "diff", "--name-only", "main", docs_branch(gh, 1)).split()
    assert files == ["pkg/core.py"]
    log = sh(repo, "log", "-1", "--format=%an <%ae>%n%b", docs_branch(gh, 1))
    assert log.startswith("janitor bot <repo-janitor@users.invalid>")
    assert "Co-Authored-By: Claude <noreply@anthropic.com>" in log
    core = sh(repo, "show", f"{docs_branch(gh, 1)}:pkg/core.py")
    assert "old_helper" not in core and "import os" not in core


def docs_branch(gh, i):
    return gh.prs[i][0]


def test_dry_run_opens_nothing(tmp_path):
    repo = make_repo(tmp_path)
    gh = FakeGitHub()
    report = RunReport(started="t", dry_run=True)
    janitor = Janitor(Config(checks=["stale-docs", "dead-code"]), gh=gh, call=None)
    n = janitor.run_repo("me/target", report, dry_run=True, budget=3, local_dir=repo)
    assert n == 2 and gh.prs == []
    assert {p.check for p in report.prs} == {"stale-docs", "dead-code"}
    assert "| me/target | dead-code |" in report.markdown()


def test_budget_and_open_pr_skip(tmp_path):
    repo = make_repo(tmp_path)

    class Busy(FakeGitHub):
        def open_bot_prs(self, repo):
            return [{"head": {"ref": "janitor/stale-docs-20261220-0900"}}]

    report = RunReport(started="t", dry_run=True)
    janitor = Janitor(Config(checks=["stale-docs", "dead-code"]), gh=Busy(), call=None)
    janitor.run_repo("me/target", report, dry_run=True, budget=3, local_dir=repo)
    status = {p.check: p.status for p in report.prs}
    assert status == {"stale-docs": "skipped", "dead-code": "planned"}
