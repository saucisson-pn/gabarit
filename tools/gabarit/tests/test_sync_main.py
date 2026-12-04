"""Tests for the main sync gate gabarit/sync_main.py (ADR-0016)."""

import argparse
from typing import TYPE_CHECKING

import pytest

from gabarit import audit_cards, merge, sync_main
from gabarit._shared import EXIT_CODE_CRITERIA_UNMET, EXIT_CODE_SUCCESS

if TYPE_CHECKING:
    from collections.abc import Sequence


def _sync_arguments(*, merge: bool) -> argparse.Namespace:
    """One parsed sync-main command line."""
    return argparse.Namespace(pr_number=40, merge=merge)


def _daily_to_main_pull_request() -> dict[str, object]:
    """The daily-to-main pull request the sync record belongs on."""
    return {"state": "open", "base": {"ref": "main"}, "head": {"ref": "daily"}}


def _report_comment(*, walk_base: str, walk_head: str) -> dict[str, object]:
    """One posted reviewer report declaring a walk (ADR-0016)."""
    return {
        "body": (
            "## Reviewer agent report\n\n"
            f"Pull request #41, reviewed head: `{walk_head}`.\n\n"
            f"Reviewed walk: `{walk_base}...{walk_head}` (2 commit(s))."
        )
    }


def _fake_fetch_pull_request(
    *, repository_slug: str, pull_request_number: int
) -> dict[str, object]:
    """Every run test syncs the same daily-to-main pull request."""
    return _daily_to_main_pull_request()


def _patch_run_plumbing(
    monkeypatch: pytest.MonkeyPatch,
    *,
    range_commits: Sequence[str],
    walks: Sequence[tuple[str, str]],
    walk_commits: Sequence[str],
    touches_worklog: bool,
    posted: list[str],
    pushed: list[str],
) -> None:
    """Patch every gh and git surface one sync-main run touches."""
    monkeypatch.setattr(sync_main, "resolve_repository_slug", lambda: "owner/repository")
    monkeypatch.setattr(sync_main, "fetch_pull_request", _fake_fetch_pull_request)
    monkeypatch.setattr(sync_main, "resolve_range_heads", lambda: ("main123", "daily456"))
    monkeypatch.setattr(
        sync_main, "list_range_commit_shas", lambda *, base_sha, head_sha: list(range_commits)
    )
    monkeypatch.setattr(
        sync_main, "fetch_merged_daily_pull_request_numbers", lambda *, repository_slug: [41]
    )
    monkeypatch.setattr(
        sync_main,
        "collect_posted_walks",
        lambda *, repository_slug, pull_request_numbers: list(walks),
    )
    monkeypatch.setattr(sync_main, "walk_commit_shas", lambda *, walk: list(walk_commits))
    monkeypatch.setattr(
        audit_cards,
        "commit_touches_worklog",
        lambda *, commit_sha: touches_worklog,
    )
    monkeypatch.setattr(audit_cards, "commit_subject", lambda *, commit_sha: "feat: one")
    monkeypatch.setattr(
        sync_main,
        "post_sync_record",
        lambda *, pull_request_number, record_text: posted.append(record_text),
    )
    monkeypatch.setattr(
        sync_main, "push_daily_head_onto_main", lambda *, daily_sha: pushed.append(daily_sha)
    )


def test_extract_reviewed_walk_reads_the_declared_walk() -> None:
    """The walk line is read back exactly as the review posted it."""
    body = "Reviewed walk: `ba5e000...dead111` (2 commit(s))."
    assert sync_main.extract_reviewed_walk(comment_body=body) == ("ba5e000", "dead111")


def test_extract_reviewed_walk_returns_none_without_a_declaration() -> None:
    """A report predating the walk declaration covers nothing."""
    body = "## Reviewer agent report\n\nPull request #41, reviewed head: `abc123`."
    assert sync_main.extract_reviewed_walk(comment_body=body) is None


def test_check_sync_pull_request_accepts_daily_to_main() -> None:
    """The daily-to-main pull request is the one record carrier."""
    sync_main.check_sync_pull_request(pull_request=_daily_to_main_pull_request())


def test_check_sync_pull_request_refuses_anything_else() -> None:
    """A pull request of another shape fails closed, with the shape named."""
    rejected: list[dict[str, object]] = [
        {"base": {"ref": "daily"}, "head": {"ref": "fix/57"}},
        {"base": {"ref": "main"}, "head": {"ref": "fix/57"}},
        {"base": {"ref": "daily"}, "head": {"ref": "daily"}},
    ]
    for pull_request in rejected:
        with pytest.raises(SystemExit) as exit_information:
            sync_main.check_sync_pull_request(pull_request=pull_request)
        assert exit_information.value.code == EXIT_CODE_CRITERIA_UNMET


def test_collect_posted_walks_reads_the_latest_report_of_each_pull_request(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Only the newest report per merged pull request declares a walk."""

    def fake_comments(*, repository_slug: str, pull_request_number: int) -> list[dict[str, object]]:
        if pull_request_number == 41:
            return [
                _report_comment(walk_base="old000", walk_head="old111"),
                _report_comment(walk_base="aaa000", walk_head="bbb111"),
            ]
        return [{"body": "## Reviewer agent report\n\nNo walk declared."}]

    monkeypatch.setattr(merge, "fetch_pull_request_comments", fake_comments)
    walks = sync_main.collect_posted_walks(
        repository_slug="owner/repository",
        pull_request_numbers=[41, 42],
    )
    assert walks == [("aaa000", "bbb111")]


def test_classify_range_covers_walks_then_cards_and_fails_closed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A commit is walk-covered, card-covered, or uncovered - in that order."""
    monkeypatch.setattr(sync_main, "walk_commit_shas", lambda *, walk: ["walked1", "walked2"])
    monkeypatch.setattr(
        audit_cards,
        "commit_touches_worklog",
        lambda *, commit_sha: commit_sha == "carded1",
    )
    walk_covered, card_covered, uncovered = sync_main.classify_range(
        range_commit_shas=["walked1", "walked2", "carded1", "orphan1"],
        walks=[("base000", "head111")],
    )
    assert walk_covered == ["walked1", "walked2"]
    assert card_covered == ["carded1"]
    assert uncovered == ["orphan1"]


def test_classify_range_accepts_a_walk_covering_the_whole_range(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A range fully inside posted walks has nothing uncovered."""
    monkeypatch.setattr(sync_main, "walk_commit_shas", lambda *, walk: ["commit1", "commit2"])
    monkeypatch.setattr(
        audit_cards,
        "commit_touches_worklog",
        lambda *, commit_sha: False,
    )
    walk_covered, card_covered, uncovered = sync_main.classify_range(
        range_commit_shas=["commit1", "commit2"],
        walks=[("base000", "head111")],
    )
    assert walk_covered == ["commit1", "commit2"]
    assert card_covered == []
    assert uncovered == []


def test_render_coverage_record_lists_both_coverage_kinds() -> None:
    """The record names the walks and every card-covered direct commit."""
    record = sync_main.render_coverage_record(
        main_sha="main123",
        daily_sha="daily456",
        range_count=3,
        walk_count=2,
        walk_covered_count=2,
        card_covered_commits=[("carded000000000", "worklog: direct change")],
    )
    assert record.startswith("## Sync-main coverage record")
    assert "Range: `main` at `main123`, `daily` at `daily456`: 3 commit(s)." in record
    assert "2 commit(s) covered by posted review walks (2 walk record(s) read" in record
    assert "1 direct commit(s) covered by their own worklog card:" in record
    assert "carded000000 (worklog: direct change)" in record
    assert "no reviewer session ran" in record


def test_run_refuses_an_uncovered_range(monkeypatch: pytest.MonkeyPatch) -> None:
    """An uncovered SHA fails closed with the whole truth on stdout."""
    posted: list[str] = []
    pushed: list[str] = []
    _patch_run_plumbing(
        monkeypatch,
        range_commits=["orphan1"],
        walks=[],
        walk_commits=[],
        touches_worklog=False,
        posted=posted,
        pushed=pushed,
    )
    exit_code = sync_main.run(arguments=_sync_arguments(merge=False))
    assert exit_code == EXIT_CODE_CRITERIA_UNMET
    assert posted == []
    assert pushed == []


def test_run_never_pushes_an_uncovered_range_even_with_the_order(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The interlock: --merge never lifts the coverage gate - no record, no push."""
    posted: list[str] = []
    pushed: list[str] = []
    _patch_run_plumbing(
        monkeypatch,
        range_commits=["orphan1"],
        walks=[],
        walk_commits=[],
        touches_worklog=False,
        posted=posted,
        pushed=pushed,
    )
    exit_code = sync_main.run(arguments=_sync_arguments(merge=True))
    assert exit_code == EXIT_CODE_CRITERIA_UNMET
    assert posted == []
    assert pushed == []


def test_run_posts_the_record_and_never_pushes_without_the_order(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A covered range posts the record; without --merge main stays untouched."""
    posted: list[str] = []
    pushed: list[str] = []
    _patch_run_plumbing(
        monkeypatch,
        range_commits=["walked1"],
        walks=[("base000", "head111")],
        walk_commits=["walked1"],
        touches_worklog=False,
        posted=posted,
        pushed=pushed,
    )
    exit_code = sync_main.run(arguments=_sync_arguments(merge=False))
    assert exit_code == EXIT_CODE_SUCCESS
    assert len(posted) == 1
    assert posted[0].startswith("## Sync-main coverage record")
    assert pushed == []


def test_run_pushes_only_on_the_explicit_order(monkeypatch: pytest.MonkeyPatch) -> None:
    """With --merge the daily head is pushed onto main, nothing else."""
    posted: list[str] = []
    pushed: list[str] = []
    _patch_run_plumbing(
        monkeypatch,
        range_commits=["walked1"],
        walks=[("base000", "head111")],
        walk_commits=["walked1"],
        touches_worklog=False,
        posted=posted,
        pushed=pushed,
    )
    exit_code = sync_main.run(arguments=_sync_arguments(merge=True))
    assert exit_code == EXIT_CODE_SUCCESS
    assert pushed == ["daily456"]


def test_merged_daily_pull_requests_are_detected_by_merged_at(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The pulls list payload carries merged_at, not a merged flag."""
    payload = [
        {"number": 41, "merged_at": "2026-12-04T00:00:00Z"},
        {"number": 42, "merged_at": None},
    ]
    monkeypatch.setattr(sync_main, "run_gh_json", lambda *, arguments: payload)
    assert sync_main.fetch_merged_daily_pull_request_numbers(repository_slug="o/r") == [41]
