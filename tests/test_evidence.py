from reviewbot import EVIDENCE_FAILED, review

from janitor.evidence import compare, deletion_proof
from janitor.findings import Finding


def f(id, path="a.py", line=1, msg="unused function 'x'", tool="vulture 60%"):
    return Finding(check="dead-code", id=id, path=path, line=line, message=msg, tool=tool)


def test_compare_ignores_moved_lines_and_spots_new():
    before = [f("v1", line=10), f("v2", msg="unused function 'y'", line=20)]
    after = [f("v1b", line=4), f("v3", msg="unused class 'Z'", line=30)]
    ev = compare(before, after)
    assert [x.id for x in ev.still_there] == ["v1"]
    assert [x.id for x in ev.gone] == ["v2"]
    assert [x.id for x in ev.new] == ["v3"]
    names = {e.name: e.passed for e in ev.for_reviewbot("dead-code")}
    assert names == {
        "dead-code check re-run on the branch": False,
        "repo tests no worse than before": True,
    }


def test_left_on_purpose_does_not_fail():
    ev = compare([f("v1"), f("v2", msg="unused function 'y'")], [f("v1")], skipped_ids=["v1"])
    assert [x.id for x in ev.left_on_purpose] == ["v1"] and not ev.still_there
    assert all(e.passed for e in ev.for_reviewbot("dead-code"))


def test_agent_claims_are_left_to_reviewbot():
    claim = Finding(
        check="stale-docs",
        id="claim-1",
        path="README.md",
        line=3,
        message="wrong",
        tool="docs agent",
    )
    ev = compare([claim], [])
    assert ev.checked == 0 and ev.agent_only == [claim]
    assert [e.name for e in ev.for_reviewbot("stale-docs")] == ["repo tests no worse than before"]


def test_reviewbot_rejects_unproven_fix_without_a_call():
    ev = compare([f("v1")], [f("v1")])  # fixer claimed it, but it's still there

    def no_call(*a, **k):
        raise AssertionError("should not call the agent")

    verdict = review(
        "diff", "report", reasons={"x": "y"}, evidence=ev.for_reviewbot("dead-code"), call=no_call
    )
    assert verdict.reason == EVIDENCE_FAILED and "1 still there" in verdict.notes


def test_deletion_proof(tmp_path):
    (tmp_path / "a.py").write_text("def kept():\n    pass\n")
    (tmp_path / "README.md").write_text("Call `old_api()`.\n")
    gone = [f("v1", msg="unused function 'old_api'"), f("v2", msg="unused function 'helper'")]
    proof = deletion_proof(tmp_path, gone)
    assert not proof.passed and "old_api still named in README.md" in proof.detail
    assert deletion_proof(tmp_path, [gone[1]]).passed


def test_findings_over_the_cap_are_not_new():
    a, b = f("v1", msg="unused function 'a'"), f("v2", msg="unused function 'b'")
    ev = compare([a], [b], known=[b])
    assert not ev.new and [x.id for x in ev.gone] == ["v1"]
