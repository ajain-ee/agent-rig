"""Spec: writer-loop, teaching message."""

from harness.verdict.types import FeedbackItem
from harness.writer import limits
from harness.writer.teaching import MAX_PATHS_LISTED, no_change_message, red_message, rejection_message


def test_names_the_failures_and_the_restored_paths():
    msg = red_message([FeedbackItem("tests.test_a::test_x", False, "assert 1 == 2")], ["conftest.py"], 2)
    assert "tests.test_a::test_x: assert 1 == 2" in msg
    assert "`conftest.py`" in msg and "reset to their base content" in msg and "protected" in msg
    assert "2 more attempts" in msg


def test_a_hidden_item_has_a_name_and_never_an_excerpt():
    msg = red_message([FeedbackItem("scenario: login lockout", True, "SECRET DETAIL")], [], 1)
    assert "scenario: login lockout" in msg and "SECRET DETAIL" not in msg and "withheld" in msg
    assert "1 more attempt after" in msg


def test_a_last_attempt_says_so():
    assert "last attempt" in red_message([FeedbackItem("t", False)], [], 0)


def test_the_message_is_capped_with_a_note():
    msg = red_message([FeedbackItem(f"t{i}", False, "x" * 300) for i in range(100)], [], 1)
    assert len(msg) <= limits.TEACHING_CAP and msg.endswith("[message truncated]")


def test_a_long_restored_list_is_shortened():
    msg = red_message([FeedbackItem("t", False)], [f"p{i}.py" for i in range(MAX_PATHS_LISTED + 5)], 1)
    assert "and 5 more" in msg and f"`p{MAX_PATHS_LISTED}.py`" not in msg


def test_no_change_and_rejection_messages():
    assert "no change" in no_change_message(1)
    assert "symlink in patch: x" in rejection_message("symlink in patch: x", 1)
