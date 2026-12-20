from pathlib import Path

from janitor.checks import dead_code, security, stale_docs


def write(root: Path, rel: str, text: str) -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def test_pip_audit_parse_picks_highest_fix():
    data = {
        "dependencies": [
            {
                "name": "requests",
                "version": "2.19.0",
                "vulns": [
                    {"id": "PYSEC-1", "fix_versions": ["2.20.0"]},
                    {"id": "PYSEC-2", "fix_versions": ["2.31.0"]},
                ],
            },
            {"name": "ok", "version": "1.0", "vulns": []},
            {"name": "nofix", "version": "0.1", "vulns": [{"id": "GHSA-x", "fix_versions": []}]},
        ]
    }
    found = security.parse_pip_audit(data)
    assert [f.id for f in found] == ["dep-requests", "dep-nofix"]
    assert found[0].extra["fix_version"] == "2.31.0"
    assert found[0].fixable and not found[1].fixable


def test_bandit_parse_keeps_secrets_out_of_prs(tmp_path):
    data = {
        "results": [
            {
                "test_id": "B602",
                "issue_severity": "HIGH",
                "issue_confidence": "HIGH",
                "filename": str(tmp_path / "a.py"),
                "line_number": 9,
                "issue_text": "shell=True",
            },
            {
                "test_id": "B105",
                "issue_severity": "LOW",
                "issue_confidence": "MEDIUM",
                "filename": str(tmp_path / "a.py"),
                "line_number": 5,
                "issue_text": "password",
            },
            {
                "test_id": "B404",
                "issue_severity": "LOW",
                "issue_confidence": "HIGH",
                "filename": str(tmp_path / "a.py"),
                "line_number": 2,
                "issue_text": "subprocess",
            },
            {
                "test_id": "B311",
                "issue_severity": "LOW",
                "issue_confidence": "HIGH",
                "filename": str(tmp_path / "a.py"),
                "line_number": 3,
                "issue_text": "random",
            },
        ]
    }
    found = security.parse_bandit(data, tmp_path)
    assert [(f.tool, f.fixable, f.path) for f in found] == [
        ("bandit B602", True, "a.py"),
        ("bandit B105", False, "a.py"),
    ]


def test_dead_code_finds_unused(tmp_path):
    write(tmp_path, "pkg/core.py", "import os\n\n\ndef old():\n    x = 1\n    return 2\n")
    found = dead_code.find(tmp_path)
    tools = sorted(f.tool.split()[0] + ":" + f.message.split()[0] for f in found)
    assert any(t.startswith("ruff:`os`") for t in tools)
    assert any("unused function 'old'" in f.message for f in found)
    assert all(f.path == "pkg/core.py" for f in found)


def test_stale_docs_script(tmp_path):
    write(tmp_path, "pkg/core.py", "def main():\n    pass\n\nFLAGS = ['--real']\n")
    write(
        tmp_path,
        "README.md",
        "\n".join(
            [
                "Call `main()` or `gone()`.",
                "See `pkg/core.py` and `pkg/missing.py` and [guide](docs/guide.md).",
                "Run with `--real` or `--fake`. Use `uv sync --frozen`.",
                "Owner repo `joshtopher/reviewbot` is not a path.",
                "```bash",
                "python pkg/core.py --nope",
                "```",
            ]
        ),
    )
    write(tmp_path, "CHANGELOG.md", "Removed `oldthing()`.")
    msgs = sorted(f.message for f in stale_docs.scan(tmp_path))
    assert msgs == sorted(
        [
            "names `gone()`, which isn't defined in the code",
            "names `pkg/missing.py`, which doesn't exist",
            "links to `docs/guide.md`, which doesn't exist",
            "mentions flag `--fake`, which the code doesn't have",
            "mentions flag `--nope`, which the code doesn't have",
        ]
    )


def test_stale_docs_agent_claims(tmp_path):
    write(tmp_path, "README.md", "x")

    class R:
        data = {"wrong_claims": [{"file": "README.md", "line": 1, "claim": "a", "why": "b"}]}

    calls = []

    def fake(prompt, **kw):
        calls.append(kw)
        return R()

    found = stale_docs.find(tmp_path, fake)
    assert [f.id for f in found] == ["claim-1"]
    assert calls[0]["tools"] == ["Read", "Glob", "Grep"]


def test_vulture_skips_fields_and_public_methods(tmp_path):
    write(
        tmp_path,
        "pkg/m.py",
        "\n".join(
            [
                "from dataclasses import dataclass",
                "",
                "",
                "@dataclass",
                "class R:",
                "    cost: float",
                "",
                "    def to_markdown(self):",
                "        return ''",
                "",
                "    def _old(self):",
                "        return 1",
                "",
                "",
                "def unused_helper():",
                "    return 2",
                "",
            ]
        ),
    )
    msgs = [f.message for f in dead_code.find(tmp_path)]
    assert not any("cost" in m or "to_markdown" in m for m in msgs)
    assert any("_old" in m for m in msgs) and any("unused_helper" in m for m in msgs)


def test_repo_excludes_respected(tmp_path):
    from janitor.run import find_issues

    write(tmp_path, "pyproject.toml", '[tool.ruff]\nextend-exclude = ["gen"]\n')
    write(tmp_path, "gen/a.py", "import os\n")
    write(tmp_path, "src/b.py", "import os\n")
    paths = {f.path for f in find_issues(tmp_path, "dead-code", None, {})}
    assert paths == {"src/b.py"}


def test_stale_docs_accepts_project_relative_and_ignored_paths(tmp_path):
    import subprocess

    write(tmp_path, "Assets/_Project/Scripts/Net/GlorpNet.cs", "class GlorpNet {}\n")
    write(tmp_path, "Assets/_Project/UI/HUD.md", "See `Scripts/Net/GlorpNet.cs`.\n")
    write(tmp_path, ".gitignore", "Library/\n")
    write(
        tmp_path,
        "README.md",
        "Wraps `Scripts/Net/GlorpNet.cs`. Unity makes `Library/`.\nGone: `Scripts/Net/Old.cs`.\n",
    )
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    msgs = [f.message for f in stale_docs.scan(tmp_path, python=False)]
    assert msgs == ["names `Scripts/Net/Old.cs`, which doesn't exist"]
