"""Explorer's own output can't be turned against the user: text from the app
can't break out of a comment in generated test code, Explorer never asks a
person for a password, code or card number, and a bare "Yes"/"OK" in a
confirm dialog is never pressed while Explorer is only looking around."""

import asyncio
import uuid

from explorer_worker import memory
from explorer_worker.authoring.request import first_summary
from explorer_worker.sense import is_risky_label
from explorer_worker.testkit import playwright_code
from explorer_worker.understand import is_bare_confirmation


def _code_lines(**kw) -> list[str]:
    code = playwright_code(
        title="Buys an item",
        steps=kw.get("steps", ["Open the shop"]),
        script=[],
        check=None,
        expected=kw.get("expected", "The order is placed."),
        known_bug_observed=kw.get("known_bug_observed"),
    )
    return code.splitlines()


def test_comment_text_cannot_break_out() -> None:
    lines = _code_lines(
        steps=["Buy item\nprocess.exit(1)"],
        expected="Done x()",
        known_bug_observed="Wrong\r\ny() z()",
    )
    for token in ("process.exit", "x()", "y()", "z()"):
        offending = [line for line in lines if token in line]
        assert offending, token
        assert all(line.lstrip().startswith("//") or "test.fixme" in line for line in offending), (
            offending
        )


class _Journal:
    def __init__(self) -> None:
        self.run_id = uuid.uuid4()
        self.mission_id = None
        self.events: list[tuple[str, str]] = []

    def event(self, kind: str, title: str, detail: str | None = None, shot_id=None) -> None:
        self.events.append((kind, title))


def test_secret_question_is_not_asked() -> None:
    journal = _Journal()
    answer = asyncio.run(
        memory.ask(journal, "data", "What is the admin password?", None, [], None, lambda: None)
    )
    assert answer is None
    assert ("thought", "Didn't ask you for a secret") in journal.events


def test_summary_drops_secret_questions() -> None:
    summary = first_summary(
        "Shop",
        "Buy an item",
        {
            "questions": [
                {"question": "Which plan should I pick?"},
                "Please share the admin password",
            ]
        },
    )
    assert summary["questions_for_you"] == [{"question": "Which plan should I pick?"}]


def test_icon_delete_is_risky() -> None:
    assert is_risky_label("🗑")
    assert is_risky_label("Move to trash")
    assert is_risky_label("Close account")
    assert is_risky_label("Grant admin rights")


def test_bare_confirmation_in_a_dialog() -> None:
    assert is_bare_confirmation({"text": "Yes", "in_dialog": True})
    assert is_bare_confirmation({"text": "OK", "in_dialog": True})
    assert not is_bare_confirmation({"text": "Yes", "in_dialog": False})
    assert not is_bare_confirmation({"text": "Open policy", "in_dialog": True})
