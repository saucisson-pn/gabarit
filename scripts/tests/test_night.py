"""Pin the headless session command: readable text, never a JSON dump."""

from pathlib import Path
from typing import TYPE_CHECKING

from scripts import night
from scripts.night import (
    SESSION_OUTPUT_FORMAT,
    build_session_command,
    dependency_skip_reason,
    extract_dependency_numbers,
)

if TYPE_CHECKING:
    import pytest


def test_session_command_uses_text_output() -> None:
    """The session prints only its final answer - no whole-session JSON."""
    command = build_session_command(
        prompt_path=Path("session-1.md"),
        maximum_session_turns=100,
        session_time_limit_seconds=3600,
    )
    assert SESSION_OUTPUT_FORMAT == "text"
    output_index = command.index("--output")
    assert command[output_index + 1] == "text"
    assert "json" not in command


def test_dependency_lines_are_parsed() -> None:
    """Only exact 'Depends on: #N' lines count, case-insensitively."""
    body = (
        "## Depends on\n"
        "\n"
        "Depends on: #12\n"
        "depends on: #13\n"
        "\n"
        "Prose like 'we depend on: #99 in a sentence' does not count,\n"
        "and neither does a suffixed line 'Depends on: #14 (scaffold)'.\n"
    )
    assert extract_dependency_numbers(body=body) == [12, 13]


def test_dependency_parser_returns_empty_without_lines() -> None:
    """No dependency lines, or a non-string body, means no dependencies."""
    assert extract_dependency_numbers(body="## Context\n\nNothing here.") == []
    assert extract_dependency_numbers(body=None) == []


def test_dependency_skip_reason_parks_open_dependencies(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An open dependency skips the issue with a reason naming the item."""
    monkeypatch.setattr(
        night,
        "fetch_issue",
        lambda *, repository_slug, issue_number: {"state": "open"},
    )
    issue: dict[str, object] = {"body": "Depends on: #12"}
    reason = dependency_skip_reason(repository_slug="o/r", issue=issue)
    assert reason == "it depends on open item #12"


def test_dependency_skip_reason_fails_closed_on_unfetchable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A dependency nobody can check is not a satisfied dependency."""
    monkeypatch.setattr(night, "fetch_issue", lambda *, repository_slug, issue_number: None)
    issue: dict[str, object] = {"body": "Depends on: #12"}
    assert (
        dependency_skip_reason(repository_slug="o/r", issue=issue)
        == "its dependency #12 could not be checked"
    )


def test_dependency_skip_reason_accepts_closed_dependencies(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Closed dependencies and dependency-free issues are not skipped."""
    monkeypatch.setattr(
        night,
        "fetch_issue",
        lambda *, repository_slug, issue_number: {"state": "closed"},
    )
    assert dependency_skip_reason(repository_slug="o/r", issue={"body": "Depends on: #12"}) is None
    assert dependency_skip_reason(repository_slug="o/r", issue={"body": "Nothing here."}) is None
