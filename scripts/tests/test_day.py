"""Tests for the attended day loop scripts/day.py (ADR-0015)."""

import argparse
import json
from typing import TYPE_CHECKING

from scripts import day
from scripts._shared import EXIT_CODE_SUCCESS

if TYPE_CHECKING:
    import pytest


def fake_comment(
    *,
    comment_id: int,
    login: str,
    body: str,
    created_at: str = "2026-12-02T10:00:00+00:00",
) -> dict[str, object]:
    """Build one control-issue comment payload for a scenario."""
    return {
        "id": comment_id,
        "user": {"login": login},
        "body": body,
        "created_at": created_at,
    }


def test_fetch_control_issues_reads_only_open_issues(monkeypatch: pytest.MonkeyPatch) -> None:
    """The candidates are the labeled issues; pull requests do not count."""
    calls: list[list[str]] = []

    def fake_try_gh(*, arguments: list[str]) -> argparse.Namespace:
        calls.append(arguments)
        return argparse.Namespace(
            returncode=EXIT_CODE_SUCCESS,
            stdout=json.dumps(
                [
                    {"number": 11, "title": "control"},
                    {"number": 12, "title": "control pr", "pull_request": {}},
                ]
            ),
            stderr="",
        )

    monkeypatch.setattr(day, "try_gh", fake_try_gh)
    assert day.fetch_control_issues(repository_slug="owner/repository") == [
        {"number": 11, "title": "control"}
    ]
    assert calls[0][1].startswith("repos/owner/repository/issues?state=open&labels=day-control")


def test_fetch_control_issues_fails_closed_on_a_refused_call(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An unknown answer is never guessed through."""

    def fake_try_gh(*, arguments: list[str]) -> argparse.Namespace:
        del arguments
        return argparse.Namespace(returncode=1, stdout="", stderr="gh: refused")

    monkeypatch.setattr(day, "try_gh", fake_try_gh)
    assert day.fetch_control_issues(repository_slug="owner/repository") is None


def test_resolve_control_issue_number_uses_the_existing_issue(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """One control issue is the directive; nothing is created."""
    monkeypatch.setattr(
        day,
        "fetch_control_issues",
        lambda **_kwargs: [{"number": 11}],
    )

    def refuse_to_create() -> int:
        raise AssertionError("the control issue already exists - nothing to create")

    monkeypatch.setattr(day, "create_control_issue", refuse_to_create)
    assert day.resolve_control_issue_number(repository_slug="owner/repository") == 11


def test_resolve_control_issue_number_bootstraps_label_and_issue(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Zero control issues: the loop creates the label, then the issue."""
    monkeypatch.setattr(day, "fetch_control_issues", lambda **_kwargs: [])
    calls: list[str] = []

    def _record_label(**_kwargs: object) -> bool:
        calls.append("label")
        return True

    def _record_issue() -> int:
        calls.append("issue")
        return 43

    monkeypatch.setattr(day, "ensure_control_label", _record_label)
    monkeypatch.setattr(day, "create_control_issue", _record_issue)
    assert day.resolve_control_issue_number(repository_slug="owner/repository") == 43
    assert calls == ["label", "issue"]


def test_resolve_control_issue_number_fails_closed_on_several(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Several control issues are an ambiguity the loop refuses to guess through."""
    monkeypatch.setattr(
        day,
        "fetch_control_issues",
        lambda **_kwargs: [{"number": 11}, {"number": 12}],
    )
    assert day.resolve_control_issue_number(repository_slug="owner/repository") is None


def test_resolve_control_issue_number_aborts_when_the_label_refuses(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """No label, no control issue: the bootstrap aborts honestly."""
    monkeypatch.setattr(day, "fetch_control_issues", lambda **_kwargs: [])
    monkeypatch.setattr(day, "ensure_control_label", lambda **_kwargs: False)

    def refuse_to_create() -> int:
        raise AssertionError("the control issue is never created without the label")

    monkeypatch.setattr(day, "create_control_issue", refuse_to_create)
    assert day.resolve_control_issue_number(repository_slug="owner/repository") is None


def test_ensure_control_label_creates_only_when_missing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The labels bootstrap contract runs on demand; present means: no write."""
    created: list[str] = []

    def _create_label(**kwargs: object) -> bool:
        created.append(str(kwargs))
        return True

    monkeypatch.setattr(
        day,
        "fetch_existing_label_names",
        lambda **_kwargs: {"needs-human"},
    )
    monkeypatch.setattr(day, "create_label", _create_label)
    assert day.ensure_control_label(repository_slug="owner/repository") is True
    assert len(created) == 1
    monkeypatch.setattr(
        day,
        "fetch_existing_label_names",
        lambda **_kwargs: {"needs-human", "day-control"},
    )
    assert day.ensure_control_label(repository_slug="owner/repository") is True
    assert len(created) == 1


def test_create_control_issue_parses_the_number_from_the_url(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`gh issue create` prints the URL; the loop reads the number back."""
    answers: dict[str, argparse.Namespace] = {
        "ok": argparse.Namespace(
            returncode=EXIT_CODE_SUCCESS,
            stdout="https://github.com/owner/repository/issues/45\n",
            stderr="",
        ),
        "weird": argparse.Namespace(returncode=EXIT_CODE_SUCCESS, stdout="not a url", stderr=""),
        "refused": argparse.Namespace(returncode=1, stdout="", stderr="gh: refused"),
    }
    current = {"key": "ok"}
    monkeypatch.setattr(day, "try_gh", lambda *, arguments: answers[current["key"]])
    assert day.create_control_issue() == 45
    current["key"] = "weird"
    assert day.create_control_issue() is None
    current["key"] = "refused"
    assert day.create_control_issue() is None
