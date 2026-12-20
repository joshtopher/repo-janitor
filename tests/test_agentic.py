import subprocess
from pathlib import Path

from reviewbot import Verdict

from janitor.checks import agentic
from janitor.config import Config
from janitor.run import Janitor, RunReport
from tests.test_run import FakeGitHub, Result


def sh(repo, *args):
    return subprocess.run(
        ["git", *args], cwd=repo, capture_output=True, text=True, check=True
    ).stdout


def unity_repo(root: Path) -> Path:
    repo = root / "game"
    (repo / "Assets" / "Scripts").mkdir(parents=True)
    (repo / "Assets" / "Scripts" / "Boss.cs").write_text(
        "public class Boss {\n    void Update() {}\n    void OldTaunt() {}\n}\n"
    )
    (repo / "Assets" / "Scripts" / "Boss.cs.meta").write_text("guid: 1\n")
    (repo / "Assets" / "Scripts" / "Spare.cs").write_text("class Spare {}\n")
    (repo / "README.md").write_text("A party game.\n")
    sh(root, "init", "-q", "-b", "main", str(repo))
    sh(repo, "add", ".")
    sh(repo, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", "init")
    return repo


def test_unity_repo_is_not_python(tmp_path):
    assert not agentic.is_python_repo(unity_repo(tmp_path))


def test_no_agent_means_no_findings(tmp_path):
    assert agentic.find(unity_repo(tmp_path), "dead-code", None) == []


def test_unity_repo_goes_straight_to_ai_checks(tmp_path, monkeypatch):
    repo = unity_repo(tmp_path)
    monkeypatch.setattr("janitor.gitops.push", lambda *a, **k: None)
    labels = []

    def agent(prompt, *, cwd=None, label="", **kw):
        labels.append(label)
        root = Path(cwd)
        if label == "janitor-find-dead-code":
            return Result(
                {
                    "findings": [
                        {
                            "file": "Assets/Scripts/Boss.cs",
                            "line": 3,
                            "kind": "method",
                            "name": "OldTaunt",
                            "why": "no references in code or scenes",
                        }
                    ]
                }
            )
        if label == "janitor-find-security":
            return Result(
                {
                    "findings": [
                        {
                            "file": "Assets/Scripts/Boss.cs",
                            "line": 1,
                            "kind": "secret",
                            "problem": "key=abc123",
                        }
                    ]
                }
            )
        if label == "janitor-docs-claims":
            return Result({"wrong_claims": []})
        if label == "janitor-fix-dead-code":
            boss = root / "Assets" / "Scripts" / "Boss.cs"
            boss.write_text(boss.read_text().replace("    void OldTaunt() {}\n", ""))
            (root / "Assets" / "Scripts" / "Spare.cs").unlink()  # not allowed: reverted
            return Result({"summary": "Removed OldTaunt.", "fixed": ["ai-dead-1"], "skipped": []})
        raise AssertionError(label)

    seen = []

    def reviewer(*, code, report, reasons, evidence, **kw):
        seen.append({e.name: e.passed for e in evidence})
        return Verdict(True, None, "ok")

    gh = FakeGitHub()
    cfg = Config(checks=["security", "stale-docs", "dead-code"])
    report = RunReport(started="t", dry_run=False)
    Janitor(cfg, gh=gh, call=agent, reviewer=reviewer, cost_log=str(tmp_path / "c.jsonl")).run_repo(
        "me/game", report, dry_run=False, budget=3, local_dir=repo
    )

    assert "janitor-find-dead-code" in labels and "janitor-find-security" in labels
    assert [p[2] for p in gh.prs] == ["Remove dead code"]  # the leaked key is report-only
    assert "abc123" not in report.markdown()
    branch = gh.prs[0][0]
    assert sh(repo, "diff", "--name-only", "main", branch).split() == ["Assets/Scripts/Boss.cs"]
    assert seen[0]["removed names are used nowhere"] is True
