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
from scripts.night import SESSION_OUTPUT_FORMAT, build_session_command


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
def test_classify_orphan_branches_picks_claimed_branches_without_pull_requests() -> None:
    """A claimed issue with a branch and no pull request is an orphan."""
    orphans = night.classify_orphan_branches(
        branch_names=["daily", "main", "feat/6", "feat/14", "fix/3-suffix", "feature/9"],
        open_pull_request_head_refs=["feat/14"],
        claimed_issue_numbers={3, 6, 9},
    )
    assert orphans == [("feat/6", 6), ("fix/3-suffix", 3)]


def test_classify_orphan_branches_ignores_unclaimed_issues() -> None:
    """A branch of an issue nobody claimed is live work, not an orphan."""
    orphans = night.classify_orphan_branches(
        branch_names=["feat/6"],
        open_pull_request_head_refs=[],
        claimed_issue_numbers=set(),
    )
    assert orphans == []


def test_classify_orphan_branches_ignores_branches_with_any_open_pull_request() -> None:
    """A branch carried by an open pull request belongs to the recovery path."""
    orphans = night.classify_orphan_branches(
        branch_names=["feat/6"],
        open_pull_request_head_refs=["feat/6"],
        claimed_issue_numbers={6},
    )
    assert orphans == []


def test_render_orphan_branch_line_names_branch_issue_and_audit() -> None:
    """The line carries the branch, its backing issue, and the audit owner."""
    line = night.render_orphan_branch_line(branch_name="feat/6", backing_issue_number=6)
    assert "feat/6" in line
    assert "#6" in line
    assert "morning audit" in line
