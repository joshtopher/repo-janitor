import json

from janitor import run as run_mod
from janitor.config import Config, parse_repo_list
from janitor.run import Janitor, RunReport
from tests.test_run import FakeGitHub, make_repo


def test_parse_repo_list():
    assert parse_repo_list("me/a\n me/b ,me/c\n\n") == ["me/a", "me/b", "me/c"]


def test_private_repo_details_never_reach_the_report(tmp_path):
    repo = make_repo(tmp_path)
    (repo / "pkg" / "keys.py").write_text('PASSWORD = "hunter2"\n')
    cfg = Config(checks=["stale-docs", "dead-code", "security"], private_repos=["me/secret-thing"])
    report = RunReport(started="t", dry_run=True)
    Janitor(cfg, gh=FakeGitHub(), call=None).run_repo(
        "me/secret-thing", report, dry_run=True, budget=3, local_dir=repo
    )
    text = report.markdown() + json.dumps(report.to_json())
    assert "secret-thing" not in text and "pkg/" not in text and "README" not in text
    assert "private repo 1" in text
    assert report.to_json()["prs"][0]["finding_count"] > 0
    assert report.prs[0].findings  # the bot itself still has the details to fix them


def test_daily_run_skips_unchanged_repos(tmp_path, monkeypatch):
    calls = []

    class GH(FakeGitHub):
        token = "x"

        def __init__(self):
            super().__init__()

        def has_commits_since(self, repo, since):
            calls.append(since)
            return False

    monkeypatch.setattr("janitor.github.GitHub", GH)
    cfg_file = tmp_path / "janitor.toml"
    cfg_file.write_text('repos = ["me/a"]\n')
    monkeypatch.setenv("JANITOR_PRIVATE_REPOS", "me/hidden")
    code = run_mod.main(
        ["--config", str(cfg_file), "--skip-unchanged", "25", "--dry-run", "--out", str(tmp_path)]
    )
    out = json.loads(next(tmp_path.glob("run-*.json")).read_text())
    assert code == 0 and len(calls) == 2
    assert out["unchanged"] == ["me/a", "private repo 1"]


def test_private_label_resolves():
    cfg = Config(private_repos=["me/a", "me/b"])
    assert cfg.resolve_label("private-2") == "me/b"
    assert cfg.resolve_label("private-9") == "private-9"
    assert cfg.resolve_label("me/pub") == "me/pub"
