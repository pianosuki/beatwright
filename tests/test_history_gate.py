"""The commit gate accepts a release commit and rejects each documented fault."""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

from check_history import message_errors

SIGNOFF = "Signed-off-by: A U Thor <a@example.com>"
AUTHOR = "A U Thor <a@example.com>"


def message(
    subject: str, body: str = "Explain why the change belongs.", *, signoff: str = SIGNOFF
) -> str:
    return f"{subject}\n\n{body}\n\n{signoff}\n"


def test_a_complete_release_message_passes() -> None:
    assert message_errors(message("feat(cli): add a thing"), author=AUTHOR) == []


def test_a_docs_commit_needs_no_body() -> None:
    assert message_errors(message("docs(repo): fix a link", ""), author=AUTHOR) == []


def test_the_subject_shape_and_length_are_enforced() -> None:
    for subject in (
        "add a thing",
        "feat: add a thing",
        "feat(nonsense): add a thing",
        "feat(cli): Add a thing",
        "feat(cli): add a thing.",
        f"feat(cli): {'x' * 70}",
    ):
        assert message_errors(message(subject), author=AUTHOR), subject


def test_a_missing_blank_line_after_the_subject_is_reported() -> None:
    text = f"feat(cli): add a thing\nbody\n\n{SIGNOFF}\n"
    assert "leave a blank line after the subject" in message_errors(text, author=AUTHOR)


def test_a_missing_sign_off_is_reported() -> None:
    text = "feat(cli): add a thing\n\nExplain why.\n"
    assert "end the message with a DCO sign-off (git commit -s)" in message_errors(text)


def test_a_sign_off_must_match_the_author() -> None:
    text = message("feat(cli): add a thing", signoff="Signed-off-by: Some One <s@example.com>")
    assert "include a DCO sign-off that matches the commit author" in message_errors(
        text, author=AUTHOR
    )


def test_a_feature_without_a_body_is_reported() -> None:
    assert "explain why the change belongs in the commit" in message_errors(
        message("feat(cli): add a thing", ""), author=AUTHOR
    )


def test_a_revert_needs_the_original_commit_and_a_reason() -> None:
    assert "give the full original commit ID and a reason for the revert" in message_errors(
        message("revert: feat(cli): add a thing", "It broke the build."), author=AUTHOR
    )
    original = "a" * 40
    body = f"This reverts commit {original}.\n\nIt broke the build."
    assert message_errors(message("revert: feat(cli): add a thing", body), author=AUTHOR) == []


def test_an_empty_message_is_reported() -> None:
    assert message_errors("\n# comment\n") == ["commit message is empty"]
