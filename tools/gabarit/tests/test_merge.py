"""Tests for the merge driver gabarit/merge.py (ADR-0005, A1)."""

import subprocess
from typing import TYPE_CHECKING

import pytest

from gabarit import merge
from gabarit._shared import (
    EXIT_CODE_CRITERIA_UNMET,
    EXIT_CODE_PROTOCOL_FAILURE,
    bot_pull_request_reason,
)

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path


def _clean_pull_request() -> dict[str, object]:
    """A pull request that satisfies every criterion except the checks."""
    return {"state": "open", "draft": False, "mergeable": True, "base": {"ref": "daily"}}


def _clean_report() -> dict[str, object]:
    """A review report with zero findings."""
    return {"finding_count": 0}


def _green_check_runs() -> list[dict[str, object]]:
    """Every check run concluded success on the head."""
    return [{"name": "quality gate", "status": "completed", "conclusion": "success"}]


def test_criteria_accept_a_clean_daily_pull_request() -> None:
    """Review clean, CI green, mergeable, base daily: criteria met."""
    accepted, reason = merge.evaluate_merge_criteria(
        report=_clean_report(),
        pull_request=_clean_pull_request(),
        check_runs=_green_check_runs(),
    )
    assert accepted
    assert "criteria satisfied" in reason


def test_criteria_refuse_a_main_base() -> None:
    """A pull request targeting main is refused, whatever else passes."""
    pull_request = _clean_pull_request()
    pull_request["base"] = {"ref": "main"}
    accepted, reason = merge.evaluate_merge_criteria(
        report=_clean_report(),
        pull_request=pull_request,
        check_runs=_green_check_runs(),
    )
    assert not accepted
    assert "targets `main`" in reason


def test_criteria_refuse_an_unknown_base() -> None:
    """A pull request without a base branch name fails closed."""
    accepted, reason = merge.evaluate_merge_criteria(
        report=_clean_report(),
        pull_request={"state": "open", "draft": False, "mergeable": True},
        check_runs=_green_check_runs(),
    )
    assert not accepted
    assert "unknown branch" in reason


def test_criteria_refuse_a_report_with_findings() -> None:
    """A nonzero finding count is a refusal (ADR-0026)."""
    accepted, reason = merge.evaluate_merge_criteria(
        report={"finding_count": 2},
        pull_request=_clean_pull_request(),
        check_runs=_green_check_runs(),
    )
    assert not accepted
    assert "2 finding(s)" in reason


def test_criteria_refuse_a_report_without_a_finding_count() -> None:
    """A report without a finding count is not a merge ticket."""
    accepted, reason = merge.evaluate_merge_criteria(
        report={},
        pull_request=_clean_pull_request(),
        check_runs=_green_check_runs(),
    )
    assert not accepted
    assert "no finding_count" in reason


def test_criteria_refuse_a_closed_pull_request() -> None:
    """Merging a closed pull request is refused."""
    pull_request = _clean_pull_request()
    pull_request["state"] = "closed"
    accepted, reason = merge.evaluate_merge_criteria(
        report=_clean_report(),
        pull_request=pull_request,
        check_runs=_green_check_runs(),
    )
    assert not accepted
    assert "not open" in reason


def test_criteria_refuse_a_draft_pull_request() -> None:
    """A draft is never merged."""
    pull_request = _clean_pull_request()
    pull_request["draft"] = True
    accepted, reason = merge.evaluate_merge_criteria(
        report=_clean_report(),
        pull_request=pull_request,
        check_runs=_green_check_runs(),
    )
    assert not accepted
    assert "draft" in reason


def test_criteria_refuse_an_unmergeable_pull_request() -> None:
    """A pull request that is not cleanly mergeable is refused."""
    pull_request = _clean_pull_request()
    pull_request["mergeable"] = False
    accepted, reason = merge.evaluate_merge_criteria(
        report=_clean_report(),
        pull_request=pull_request,
        check_runs=_green_check_runs(),
    )
    assert not accepted
    assert "not cleanly mergeable" in reason


def test_criteria_refuse_incomplete_check_runs() -> None:
    """A check run that did not conclude is a refusal."""
    check_runs: list[dict[str, object]] = [
        {"name": "quality gate", "status": "in_progress", "conclusion": None},
    ]
    accepted, reason = merge.evaluate_merge_criteria(
        report=_clean_report(),
        pull_request=_clean_pull_request(),
        check_runs=check_runs,
    )
    assert not accepted
    assert "still running" in reason


def test_criteria_refuse_failed_check_runs() -> None:
    """A completed check run without success is a refusal."""
    check_runs: list[dict[str, object]] = [
        {"name": "quality gate", "status": "completed", "conclusion": "failure"},
    ]
    accepted, reason = merge.evaluate_merge_criteria(
        report=_clean_report(),
        pull_request=_clean_pull_request(),
        check_runs=check_runs,
    )
    assert not accepted
    assert "did not succeed" in reason


def test_criteria_refuse_absent_check_runs() -> None:
    """No check run on the head at all is a refusal."""
    accepted, reason = merge.evaluate_merge_criteria(
        report=_clean_report(),
        pull_request=_clean_pull_request(),
        check_runs=[],
    )
    assert not accepted
    assert "no CI check runs" in reason


@pytest.mark.parametrize("ci_green", [True, False])
@pytest.mark.parametrize("review_clean", [True, False])
def test_criteria_merge_gate_is_the_conjunction_of_ci_and_review(
    *, ci_green: bool, review_clean: bool
) -> None:
    """The hard gate: BOTH green CI AND a clean review are required.

    All four combinations pinned: only (green CI, clean review) merges;
    red CI with a clean review refuses, green CI with standing findings
    refuses, and both red refuses.
    """
    check_runs: list[dict[str, object]] = (
        _green_check_runs()
        if ci_green
        else [{"name": "quality gate", "status": "completed", "conclusion": "failure"}]
    )
    report: dict[str, object] = _clean_report() if review_clean else {"finding_count": 1}
    accepted, _reason = merge.evaluate_merge_criteria(
        report=report,
        pull_request=_clean_pull_request(),
        check_runs=check_runs,
    )
    assert accepted is (ci_green and review_clean)


def test_review_context_accepts_this_pull_request_and_head() -> None:
    """The context matches the pull request and the current head."""
    merge.check_review_context(
        context={"pr_number": 7, "head_sha": "abc123"},
        pull_request_number=7,
        head_sha="abc123",
    )


def test_review_context_refuses_another_pull_request() -> None:
    """A report written for another pull request is stale."""
    with pytest.raises(SystemExit) as exit_information:
        merge.check_review_context(
            context={"pr_number": 8, "head_sha": "abc123"},
            pull_request_number=7,
            head_sha="abc123",
        )
    assert exit_information.value.code == EXIT_CODE_CRITERIA_UNMET


def test_review_context_refuses_a_moved_head() -> None:
    """Commits pushed after the review invalidate it."""
    with pytest.raises(SystemExit) as exit_information:
        merge.check_review_context(
            context={"pr_number": 7, "head_sha": "def456"},
            pull_request_number=7,
            head_sha="abc123",
        )
    assert exit_information.value.code == EXIT_CODE_CRITERIA_UNMET


def test_review_context_refuses_a_missing_head_sha() -> None:
    """A context without a head SHA is not a merge ticket."""
    with pytest.raises(SystemExit) as exit_information:
        merge.check_review_context(
            context={"pr_number": 7, "head_sha": ""},
            pull_request_number=7,
            head_sha="abc123",
        )
    assert exit_information.value.code == EXIT_CODE_CRITERIA_UNMET


def _bound_report() -> dict[str, object]:
    """A review report bound, inside itself, to PR 41 and head abc123."""
    return {"finding_count": 0, "pr_number": 41, "head_sha": "abc123"}


def test_report_binding_accepts_this_pull_request_and_head() -> None:
    """A report carrying this pull request's binding is a merge ticket."""
    merge.check_report_binding(
        report=_bound_report(),
        pull_request_number=41,
        head_sha="abc123",
    )


def test_report_binding_refuses_a_report_without_binding() -> None:
    """A report predating the binding is stale, never a merge ticket."""
    with pytest.raises(SystemExit) as exit_information:
        merge.check_report_binding(
            report={"finding_count": 0},
            pull_request_number=41,
            head_sha="abc123",
        )
    assert exit_information.value.code == EXIT_CODE_CRITERIA_UNMET


def test_report_binding_refuses_another_pull_request() -> None:
    """A report written for another pull request is stale."""
    with pytest.raises(SystemExit) as exit_information:
        merge.check_report_binding(
            report={"finding_count": 0, "pr_number": 40, "head_sha": "abc123"},
            pull_request_number=41,
            head_sha="abc123",
        )
    assert exit_information.value.code == EXIT_CODE_CRITERIA_UNMET


def test_report_binding_refuses_a_moved_head() -> None:
    """A report written for another head covers a branch that moved."""
    with pytest.raises(SystemExit) as exit_information:
        merge.check_report_binding(
            report={"finding_count": 0, "pr_number": 41, "head_sha": "def456"},
            pull_request_number=41,
            head_sha="abc123",
        )
    assert exit_information.value.code == EXIT_CODE_CRITERIA_UNMET


def _posted_report_comment(*, head_sha: str) -> dict[str, object]:
    """One posted reviewer report covering the given head (issue #41)."""
    return {
        "body": (
            "## Reviewer agent report\n\n"
            f"Pull request #41, reviewed head: `{head_sha}`.\n\n"
            "Reviewer model: `large` (profile: core)."
        )
    }


def test_extract_reviewed_head_sha_reads_the_declared_head() -> None:
    """The declared head line is read back exactly as written."""
    body = "## Reviewer agent report\n\nPull request #41, reviewed head: `abc123`."
    assert merge.extract_reviewed_head_sha(comment_body=body) == "abc123"


def test_extract_reviewed_head_sha_returns_none_without_a_declaration() -> None:
    """A report predating the binding declares no head."""
    body = "## Reviewer agent report\n\nReviewer model: `large` (profile: core)."
    assert merge.extract_reviewed_head_sha(comment_body=body) is None


def test_latest_review_report_comment_returns_the_newest_report() -> None:
    """Only the newest posted report counts, however old the record below."""
    comments: list[dict[str, object]] = [
        _posted_report_comment(head_sha="old000"),
        {"body": "An unrelated human comment."},
        _posted_report_comment(head_sha="abc123"),
    ]
    comment = merge.latest_review_report_comment(comments=comments)
    assert comment is not None
    body = comment.get("body")
    assert isinstance(body, str)
    assert merge.extract_reviewed_head_sha(comment_body=body) == "abc123"


def test_latest_review_report_comment_returns_none_without_a_report() -> None:
    """A record with no reviewer report at all has no newest report."""
    comments: list[dict[str, object]] = [{"body": "An unrelated human comment."}]
    assert merge.latest_review_report_comment(comments=comments) is None


def test_posted_report_accepts_a_comment_covering_the_head() -> None:
    """A posted report covering the current head opens the gate."""
    merge.check_posted_report(
        comments=[_posted_report_comment(head_sha="abc123")],
        head_sha="abc123",
    )


def test_posted_report_refuses_an_empty_record() -> None:
    """Local files alone never merge: no posted report, no merge."""
    with pytest.raises(SystemExit) as exit_information:
        merge.check_posted_report(comments=[], head_sha="abc123")
    assert exit_information.value.code == EXIT_CODE_CRITERIA_UNMET


def test_posted_report_refuses_a_pre_binding_comment() -> None:
    """A posted report that declares no head predates the binding."""
    comment: dict[str, object] = {"body": "## Reviewer agent report\n\nReviewer model: `large`."}
    with pytest.raises(SystemExit) as exit_information:
        merge.check_posted_report(comments=[comment], head_sha="abc123")
    assert exit_information.value.code == EXIT_CODE_CRITERIA_UNMET


def test_posted_report_refuses_a_comment_covering_an_older_head() -> None:
    """A posted report covering an older head is a stale record."""
    with pytest.raises(SystemExit) as exit_information:
        merge.check_posted_report(
            comments=[_posted_report_comment(head_sha="def456")],
            head_sha="abc123",
        )
    assert exit_information.value.code == EXIT_CODE_CRITERIA_UNMET


def test_load_review_report_refuses_a_missing_file(tmp_path: Path) -> None:
    """No report file: criteria unmet, never a silent merge."""
    with pytest.raises(SystemExit) as exit_information:
        merge.load_review_report(report_file=str(tmp_path / "absent.json"))
    assert exit_information.value.code == EXIT_CODE_CRITERIA_UNMET


def test_load_review_report_refuses_unreadable_json(tmp_path: Path) -> None:
    """An unreadable report is a protocol failure."""
    report_path = tmp_path / "report.json"
    report_path.write_text("{", encoding="utf-8")
    with pytest.raises(SystemExit) as exit_information:
        merge.load_review_report(report_file=str(report_path))
    assert exit_information.value.code == EXIT_CODE_PROTOCOL_FAILURE


def test_load_review_report_refuses_a_non_object(tmp_path: Path) -> None:
    """A report that is not a JSON object is a protocol failure."""
    report_path = tmp_path / "report.json"
    report_path.write_text("[1]", encoding="utf-8")
    with pytest.raises(SystemExit) as exit_information:
        merge.load_review_report(report_file=str(report_path))
    assert exit_information.value.code == EXIT_CODE_PROTOCOL_FAILURE


def test_load_review_report_returns_the_validated_object(tmp_path: Path) -> None:
    """A valid report loads as a dictionary."""
    report_path = tmp_path / "report.json"
    report_path.write_text('{"finding_count": 0}', encoding="utf-8")
    report = merge.load_review_report(report_file=str(report_path))
    assert report == {"finding_count": 0}


def test_load_review_context_refuses_a_missing_file(tmp_path: Path) -> None:
    """No context file: criteria unmet."""
    with pytest.raises(SystemExit) as exit_information:
        merge.load_review_context(context_file=str(tmp_path / "absent.json"))
    assert exit_information.value.code == EXIT_CODE_CRITERIA_UNMET


def test_load_review_context_refuses_a_non_object(tmp_path: Path) -> None:
    """A context that is not a JSON object is a protocol failure."""
    context_path = tmp_path / "context.json"
    context_path.write_text("[1]", encoding="utf-8")
    with pytest.raises(SystemExit) as exit_information:
        merge.load_review_context(context_file=str(context_path))
    assert exit_information.value.code == EXIT_CODE_PROTOCOL_FAILURE


def _completed_process(*, returncode: int, stderr: str = "") -> subprocess.CompletedProcess[str]:
    """One subprocess result carrying only what the driver reads."""
    return subprocess.CompletedProcess(args=[], returncode=returncode, stdout="", stderr=stderr)


def test_fast_forward_accepts_a_head_ahead_of_daily(monkeypatch: pytest.MonkeyPatch) -> None:
    """A fetched daily that is an ancestor of the head opens the gate."""
    outcomes = [_completed_process(returncode=0), _completed_process(returncode=0)]
    monkeypatch.setattr(merge, "try_git", lambda *, arguments: outcomes.pop(0))
    merge.check_fast_forward(head_sha="abc123")


def test_fast_forward_refuses_a_head_behind_daily(monkeypatch: pytest.MonkeyPatch) -> None:
    """A head that is not a fast-forward is refused, never rebased here."""
    outcomes = [_completed_process(returncode=0), _completed_process(returncode=1)]
    monkeypatch.setattr(merge, "try_git", lambda *, arguments: outcomes.pop(0))
    with pytest.raises(SystemExit) as exit_information:
        merge.check_fast_forward(head_sha="abc123")
    assert exit_information.value.code == EXIT_CODE_CRITERIA_UNMET


def test_fast_forward_fails_closed_when_the_fetch_refuses(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A refused fetch is a protocol failure, never a pass."""
    monkeypatch.setattr(
        merge, "try_git", lambda *, arguments: _completed_process(returncode=2, stderr="boom")
    )
    with pytest.raises(SystemExit) as exit_information:
        merge.check_fast_forward(head_sha="abc123")
    assert exit_information.value.code == EXIT_CODE_PROTOCOL_FAILURE


def test_push_head_onto_daily_fails_closed_on_a_refusal(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A server-side rejection of the push is a protocol failure."""
    monkeypatch.setattr(
        merge,
        "try_git",
        lambda *, arguments: _completed_process(returncode=1, stderr="rejected"),
    )
    with pytest.raises(SystemExit) as exit_information:
        merge.push_head_onto_daily(head_sha="abc123")
    assert exit_information.value.code == EXIT_CODE_PROTOCOL_FAILURE


def test_push_head_onto_daily_pushes_the_reviewed_sha(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The push carries the exact reviewed head SHA and nothing else."""
    pushed: list[Sequence[str]] = []

    def fake_try_git(*, arguments: Sequence[str]) -> object:
        pushed.append(arguments)
        return _completed_process(returncode=0)

    monkeypatch.setattr(merge, "try_git", fake_try_git)
    merge.push_head_onto_daily(head_sha="abc123")
    assert pushed == [["push", "origin", "abc123:refs/heads/daily"]]


def test_criteria_accept_a_bot_pull_request_without_a_report() -> None:
    """ADR-0005 amendment: a bot PR needs no review report, only the other criteria."""
    accepted, reason = merge.evaluate_merge_criteria(
        report=None,
        pull_request=_clean_pull_request(),
        check_runs=_green_check_runs(),
    )
    assert accepted
    assert "criteria satisfied" in reason


def test_criteria_still_refuse_a_bot_pull_request_on_a_foreign_base() -> None:
    """The bot exception never waives the base-branch criterion (A1)."""
    pull_request = _clean_pull_request()
    pull_request["base"] = {"ref": "main"}
    accepted, reason = merge.evaluate_merge_criteria(
        report=None,
        pull_request=pull_request,
        check_runs=_green_check_runs(),
    )
    assert not accepted
    assert "targets `main`" in reason


def test_criteria_still_refuse_a_bot_pull_request_on_red_ci() -> None:
    """The bot exception never waives the green-CI criterion."""
    accepted, reason = merge.evaluate_merge_criteria(
        report=None,
        pull_request=_clean_pull_request(),
        check_runs=[{"name": "quality gate", "status": "completed", "conclusion": "failure"}],
    )
    assert not accepted
    assert "did not succeed" in reason


def test_bot_detection_names_dependabot_and_gabarit_prs() -> None:
    """The shared helper detects both bot classes, fail-closed otherwise."""
    dependabot_pr = _clean_pull_request()
    dependabot_pr["user"] = {"login": "dependabot[bot]"}
    dependabot_pr["head"] = {"ref": "dependabot/uv/daily/non-major-77a443fdd2"}
    assert "dependabot" in (bot_pull_request_reason(pull_request=dependabot_pr) or "").lower()
    gabarit_pr = _clean_pull_request()
    gabarit_pr["head"] = {"ref": "gabarit-sync/2026-12-11"}
    assert "gabarit" in (bot_pull_request_reason(pull_request=gabarit_pr) or "").lower()
    human_pr = _clean_pull_request()
    human_pr["user"] = {"login": "alban"}
    human_pr["head"] = {"ref": "feat/198-demo"}
    assert bot_pull_request_reason(pull_request=human_pr) is None
    assert bot_pull_request_reason(pull_request={}) is None
