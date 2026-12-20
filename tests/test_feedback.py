from reviewbot import Finding as ReviewFinding
from reviewbot import Verdict

from janitor.run import RETHINK, review_feedback


def test_feedback_lists_must_fix_only():
    v = Verdict(
        False,
        "still_used",
        "notes",
        findings=(
            ReviewFinding("must_fix", "main is an entry point"),
            ReviewFinding("minor", "long line"),
        ),
    )
    text = review_feedback(v, None)
    assert "main is an entry point" in text and "long line" not in text
    assert RETHINK not in text


def test_same_reason_twice_asks_to_rethink():
    v = Verdict(False, "still_used", "notes")
    assert review_feedback(v, "still_used").startswith(RETHINK)
    assert RETHINK not in review_feedback(v, "unrelated_changes")
