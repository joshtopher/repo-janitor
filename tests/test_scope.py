import subprocess
from pathlib import Path

from janitor import scope
from janitor.checks import agentic
from tests.test_run import Result


def sh(repo, *args):
    subprocess.run(["git", *args], cwd=repo, capture_output=True, text=True, check=True)


def game(tmp_path: Path) -> Path:
    repo = tmp_path / "game"
    for i in range(20):
        p = repo / "Assets" / "_Project" / f"S{i:02}.cs"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(f"class S{i} {{}}\n")
    vendor = repo / "Assets" / "Plugins" / "FishNet" / "Net.cs"
    vendor.parent.mkdir(parents=True)
    vendor.write_text("class Net {}\n")
    sh(tmp_path, "init", "-q", "-b", "main", str(repo))
    sh(repo, "add", ".")
    sh(repo, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", "init")
    return repo


def test_own_files_skip_vendor_code(tmp_path):
    files = scope.own_code_files(game(tmp_path))
    assert len(files) == 20 and not any("Plugins" in f for f in files)


def test_slices_cover_every_file_in_a_week():
    files = [f"f{i}.cs" for i in range(276)]
    seen = set()
    for run in range(7):
        seen.update(scope.todays_slice(files, run))
    assert seen == set(files)
    assert len(scope.todays_slice(files, 0)) == 40


def test_changed_files_come_first(tmp_path):
    repo = game(tmp_path)
    picked = scope.pick(repo, 0)
    assert picked[:20] == sorted(picked[:20])  # everything was committed just now
    assert len(set(picked)) == len(picked)


def test_new_kind_reads_todays_files(tmp_path):
    repo = game(tmp_path)
    seen = {}

    def agent(prompt, *, label, **kw):
        seen["prompt"], seen["label"] = prompt, label
        return Result(
            {
                "findings": [
                    {
                        "file": "Assets/_Project/S01.cs",
                        "line": 1,
                        "problem": "GetComponent every frame",
                    }
                ]
            }
        )

    found = agentic.find(repo, "performance", agent, files=["Assets/_Project/S01.cs"])
    assert seen["label"] == "janitor-find-performance"
    assert "Assets/_Project/S01.cs" in seen["prompt"]
    assert found[0].tool == "performance agent" and found[0].check == "performance"


def test_multiplayer_skipped_without_network_code(tmp_path):
    repo = game(tmp_path)

    def agent(*a, **k):
        raise AssertionError("should not call")

    assert agentic.find(repo, "multiplayer", agent, files=["Assets/_Project/S01.cs"]) == []


def test_rotation_state_advances_and_hides_names(tmp_path):
    path = tmp_path / "state" / "rotation.json"
    r = scope.Rotation(path)
    r.advance("me/secret-game")
    r.advance("me/secret-game")
    assert scope.Rotation(path).current("me/secret-game") == 2
    assert "secret" not in path.read_text()
