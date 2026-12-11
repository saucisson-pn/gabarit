"""Tests for the rebase-first guard gabarit/rebase_first.py (ADR-0022 draft)."""

import argparse
from typing import TYPE_CHECKING

from gabarit import rebase_first, review

if TYPE_CHECKING:
    from collections.abc import Sequence

    import pytest


class _QueueGit:
    """One canned ``run_git``: each call returns the next queued stdout."""

    def __init__(self, outputs: Sequence[str]) -> None:
        """Queue one output per upcoming git call, in order."""
        self.outputs = list(outputs)
        self.arguments: list[list[str]] = []

    def __call__(self, *, arguments: Sequence[str]) -> str:
        self.arguments.append(list(arguments))
        return self.outputs.pop(0)


def test_the_guard_stays_off_without_the_flag(monkeypatch: pytest.MonkeyPatch) -> None:
    """No explicit truthy value in the environment, no guard: fail closed."""
    monkeypatch.delenv(rebase_first.REBASE_FIRST_VARIABLE, raising=False)
    assert rebase_first.rebase_first_enabled() is False


def test_an_explicit_truthy_value_turns_the_guard_on(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The flag reads the shared settings: only an explicit value counts."""
    monkeypatch.setenv(rebase_first.REBASE_FIRST_VARIABLE, "1")
    assert rebase_first.rebase_first_enabled() is True


def test_a_current_base_passes(monkeypatch: pytest.MonkeyPatch) -> None:
    """The merge-base equals the fetched base tip: nothing to refuse."""
    tip = "cccccccccccccccccccccccccccccccccccccccccccc"
    fake_git = _QueueGit(outputs=["", tip, tip])
    monkeypatch.setattr(rebase_first, "run_git", fake_git)
    assert rebase_first.stale_base_refusal(base_ref="daily") is None
    assert fake_git.arguments == [
        ["fetch", "--quiet", "origin", "daily"],
        ["rev-parse", "origin/daily"],
        ["merge-base", "HEAD", "origin/daily"],
    ]


def test_a_stale_base_is_refused_with_the_retry_instruction(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A moved base names both SHAs and the exact way out."""
    tip = "cccccccccccccccccccccccccccccccccccccccccccc"
    base = "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
    fake_git = _QueueGit(outputs=["", tip, base])
    monkeypatch.setattr(rebase_first, "run_git", fake_git)
    reason = rebase_first.stale_base_refusal(base_ref="daily")
    assert reason is not None
    assert "aaaaaaaaaaaa" in reason
    assert "cccccccccccc" in reason
    assert "rebase onto origin/daily" in reason
    assert "make review" in reason


def test_the_guard_refuses_the_review_before_any_session(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Wired into the review driver, the stale base exits 3 before the walk."""
    pull_request: dict[str, object] = {
        "head": {"sha": "abc123"},
        "base": {"ref": "daily"},
        "title": "one change",
        "body": "",
    }
    monkeypatch.setattr(review, "resolve_repository_slug", lambda: "saucisson-pn/gabarit")
    monkeypatch.setattr(review, "fetch_pull_request", lambda **kwargs: pull_request)
    monkeypatch.setattr(
        review,
        "run_git",
        _QueueGit(outputs=["", "", "abc123", "", "", "1111\n2222\n"]),
    )
    monkeypatch.setattr(
        review,
        "fetch_check_runs",
        lambda **kwargs: [{"name": "quality gate", "status": "completed", "conclusion": "success"}],
    )
    monkeypatch.setattr(rebase_first, "rebase_first_enabled", lambda: True)
    monkeypatch.setattr(
        rebase_first,
        "stale_base_refusal",
        lambda base_ref: "the branch is based on aaaaaaaaaaaa (stale base)",
    )
    exit_code = review.run_review(arguments=argparse.Namespace(pr_number=7))
    assert exit_code == 3
    captured = capsys.readouterr()
    assert "Review refused: the branch is based on aaaaaaaaaaaa" in captured.err


def test_the_review_flow_fetches_and_rebases_before_any_check(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The review driver's first act is fetch origin/daily + rebase onto it."""
    calls: list[list[str]] = []

    def fake_git(*, arguments: Sequence[str]) -> str:
        calls.append(list(arguments))
        if arguments == ["rev-parse", "HEAD"]:
            return "abc123"
        if arguments == ["status", "--porcelain"]:
            return ""
        return ""

    pull_request: dict[str, object] = {
        "head": {"sha": "abc123"},
        "base": {"ref": "daily"},
        "title": "one change",
        "body": "",
    }
    monkeypatch.setattr(review, "resolve_repository_slug", lambda: "saucisson-pn/gabarit")
    monkeypatch.setattr(review, "fetch_pull_request", lambda **kwargs: pull_request)
    monkeypatch.setattr(review, "run_git", fake_git)
    monkeypatch.setattr(
        review,
        "fetch_check_runs",
        lambda **kwargs: [{"name": "gate", "status": "completed", "conclusion": "success"}],
    )
    monkeypatch.setattr(review, "list_commit_shas", lambda *, base_ref: [])
    review.run_review(arguments=argparse.Namespace(pr_number=7))
    assert calls[0] == ["fetch", "--quiet", "origin", "daily"]
    assert calls[1] == ["rebase", "origin/daily"]
