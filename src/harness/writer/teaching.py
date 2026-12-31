"""The messages that resume the writer (design D11).

Built only from host-computed facts: the gate's feedback, the paths the gate restored (names only) and the
number of attempts left. Hidden-check items appear by name, never with an excerpt.
"""

from __future__ import annotations

from typing import Sequence

from ..verdict.types import FeedbackItem
from .limits import TEACHING_CAP

MAX_PATHS_LISTED = 20


def _cap(text: str) -> str:
    if len(text) <= TEACHING_CAP:
        return text
    note = "\n[message truncated]"
    return text[:TEACHING_CAP - len(note)].rstrip() + note


def _attempts(left: int) -> str:
    return f"You have {left} more attempt{'s' if left != 1 else ''} after this one." if left > 0 else \
        "This is your last attempt."


def _restored(paths: Sequence[str]) -> str:
    if not paths:
        return ""
    shown = ", ".join(f"`{p}`" for p in list(paths)[:MAX_PATHS_LISTED])
    more = f" and {len(paths) - MAX_PATHS_LISTED} more" if len(paths) > MAX_PATHS_LISTED else ""
    return (f"These paths are protected and were reset to their base content before checking, so your edits to "
            f"them have no effect: {shown}{more}.")


def red_message(feedback: Sequence[FeedbackItem], restored: Sequence[str], attempts_left: int) -> str:
    lines = ["The harness checked your changes in a clean environment and they did not pass.", "", "Failing:"]
    for item in feedback:
        if item.hidden:
            lines.append(f"- {item.subject} (a hidden check; details are withheld)")
        elif item.excerpt:
            lines.append(f"- {item.subject}: {item.excerpt}")
        else:
            lines.append(f"- {item.subject}")
    if not feedback:
        lines.append("- (no detail available)")
    note = _restored(restored)
    if note:
        lines += ["", note]
    lines += ["", f"Fix the failures and stop when done. {_attempts(attempts_left)}"]
    return _cap("\n".join(lines))


def no_change_message(attempts_left: int) -> str:
    return _cap("The harness found no change in your working tree (or only changes to protected paths, which "
                "are reset). The task needs a change to the repository. Make it and stop when done. "
                + _attempts(attempts_left))


def rejection_message(reason: str, attempts_left: int) -> str:
    return _cap(f"The harness rejected your changes before checking them: {reason}\n\nRemove or fix that and "
                f"stop when done. {_attempts(attempts_left)}")
