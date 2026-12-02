"""Merge driver: merge one reviewed pull request into daily (ADR-0005).

The developer agent merges each completed pull request into ``daily``
- through this driver and nothing else. The driver IS the codified
merge criteria: it refuses to merge unless the pull request targets
`daily` only (an agent never merges `main`; A1), the review report
exists, carries its own binding to THIS pull request and its CURRENT
head - a binding written with the counts, at aggregation time
(issue #41) - is POSTED on the pull request and covers the current
head (a merge on local files alone is never an option), contains
zero BLOCKING findings, the pull request is open and mergeable, and
every check run on its head has concluded "success". Then it merges
through the ``gh`` CLI with the linear method the repository allows
- rebase preferred - the
branch's own one-idea commits land intact (I3; squash happens in
the branch, never at merge time) - squash only when rebase is
disabled; a merge commit is never issued
(linear history on ``daily``, ADR-0005) - and deletes the branch.

The reviewer session never merges: it writes the report; this driver
reads it. ``main`` is never merged here - that stays a human action.
"""

import json
import re
import sys
from pathlib import Path
from typing import TYPE_CHECKING

from scripts._shared import (
    EXIT_CODE_CRITERIA_UNMET,
    EXIT_CODE_PROTOCOL_FAILURE,
    EXIT_CODE_SUCCESS,
    extract_head_ref,
    extract_head_sha,
    fetch_check_runs,
    fetch_pull_request,
    resolve_repository_slug,
    run_gh_json,
    try_gh,
)

if TYPE_CHECKING:
    import argparse
    from collections.abc import Sequence

DEFAULT_REPORT_FILE_NAME = ".review/review-report.json"
DEFAULT_CONTEXT_FILE_NAME = ".review/review-context.json"
BASE_BRANCH_NAME = "daily"  # ADR-0005: agent merges land on daily, never main
MERGE_METHOD_PREFERENCE = ("rebase", "squash")
REPORT_HEADER_MARK = "## Reviewer agent report"
REVIEWED_HEAD_RE = re.compile(r"reviewed head: `([0-9a-f]+)`", re.IGNORECASE)
COMMENT_PAGE_SIZE = 100
SHORT_SHA_LENGTH = 12
EXIT_CODE_MERGED = EXIT_CODE_SUCCESS  # a subcommand-local alias, same protocol code


def load_review_report(*, report_file: str) -> dict[str, object]:
    """Load the review report; missing means criteria unmet, not failure."""
    report_path = Path(report_file)
    if not report_path.is_file():
        print(
            f"Error: no review report at {report_file} - run"
            " `make review PR=...` first; merging without a review is"
            " never an option.",
            file=sys.stderr,
        )
        raise SystemExit(EXIT_CODE_CRITERIA_UNMET)
    try:
        report: object = json.loads(report_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as report_error:
        print(
            f"Error: the review report is unreadable: {report_error}",
            file=sys.stderr,
        )
        raise SystemExit(EXIT_CODE_PROTOCOL_FAILURE) from report_error
    if not isinstance(report, dict):
        raise SystemExit(EXIT_CODE_PROTOCOL_FAILURE)
    return report


def load_review_context(*, context_file: str) -> dict[str, object]:
    """Load the review context; missing means criteria unmet, not failure."""
    context_path = Path(context_file)
    if not context_path.is_file():
        print(
            f"Error: no review context at {context_file} - run"
            " `make review PR=...` first; merging without a review is"
            " never an option.",
            file=sys.stderr,
        )
        raise SystemExit(EXIT_CODE_CRITERIA_UNMET)
    try:
        context: object = json.loads(context_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as context_error:
        print(
            f"Error: the review context is unreadable: {context_error}",
            file=sys.stderr,
        )
        raise SystemExit(EXIT_CODE_PROTOCOL_FAILURE) from context_error
    if not isinstance(context, dict):
        raise SystemExit(EXIT_CODE_PROTOCOL_FAILURE)
    return context


def check_review_context(
    *,
    context: dict[str, object],
    pull_request_number: int,
    head_sha: str,
) -> None:
    """Verify the report belongs to this pull request and this head.

    Raises SystemExit with EXIT_CODE_CRITERIA_UNMET on any mismatch: a
    report written for another pull request, or before new commits were
    pushed, is stale and never a merge ticket.
    """
    context_pr_number = context.get("pr_number")
    if context_pr_number != pull_request_number:
        print(
            f"Merge refused: the review report was written for PR"
            f" {context_pr_number}, not PR {pull_request_number} - rerun"
            " `make review` on this pull request.",
            file=sys.stderr,
        )
        raise SystemExit(EXIT_CODE_CRITERIA_UNMET)
    context_head_sha = context.get("head_sha")
    if not isinstance(context_head_sha, str) or not context_head_sha:
        print(
            "Merge refused: the review context has no head SHA - rerun `make review`.",
            file=sys.stderr,
        )
        raise SystemExit(EXIT_CODE_CRITERIA_UNMET)
    if context_head_sha != head_sha:
        print(
            "Merge refused: commits were pushed after the review - rerun"
            " `make review` on the new head.",
            file=sys.stderr,
        )
        raise SystemExit(EXIT_CODE_CRITERIA_UNMET)


def check_report_binding(
    *,
    report: dict[str, object],
    pull_request_number: int,
    head_sha: str,
) -> None:
    """Verify the binding the report carries inside itself (issue #41).

    The binding lives in ``review-report.json``, written in the same
    payload as the blocking counts, at aggregation time: it exists
    exactly when the verdict does, and a review run that dies
    mid-loop can never leave a fresh binding beside a stale report.
    A report without a binding predates this fix; a report with
    another binding was written for another state. Both are stale,
    neither is a merge ticket.
    """
    report_pr_number = report.get("pr_number")
    report_head_sha = report.get("head_sha")
    if report_pr_number is None or not isinstance(report_head_sha, str) or not report_head_sha:
        print(
            "Merge refused: the review report carries no pull request or"
            " head binding - it is stale (issue #41); rerun `make review`.",
            file=sys.stderr,
        )
        raise SystemExit(EXIT_CODE_CRITERIA_UNMET)
    if report_pr_number != pull_request_number:
        print(
            f"Merge refused: the review report was written for PR"
            f" {report_pr_number}, not PR {pull_request_number} - rerun"
            " `make review` on this pull request.",
            file=sys.stderr,
        )
        raise SystemExit(EXIT_CODE_CRITERIA_UNMET)
    if report_head_sha != head_sha:
        print(
            "Merge refused: the review report was written for another"
            " head - the branch moved or was rebased after the review;"
            " rerun `make review` on the current head.",
            file=sys.stderr,
        )
        raise SystemExit(EXIT_CODE_CRITERIA_UNMET)


def extract_reviewed_head_sha(*, comment_body: str) -> str | None:
    """Return the head the posted report declares; None when it does not.

    The posted reviewer report names the exact head it covers
    (``reviewed head: `<sha>```); the merge driver reads that line, so
    the record it audits and the head it merges are one and the same.
    """
    match = REVIEWED_HEAD_RE.search(comment_body)
    return match.group(1) if match else None


def latest_review_report_comment(
    *,
    comments: Sequence[dict[str, object]],
) -> dict[str, object] | None:
    """Return the newest posted reviewer report; None when none exists."""
    for comment in reversed(list(comments)):
        body = comment.get("body")
        if isinstance(body, str) and body.startswith(REPORT_HEADER_MARK):
            return comment
    return None


def check_posted_report(
    *,
    comments: Sequence[dict[str, object]],
    head_sha: str,
) -> None:
    """Verify the review is on the record; local files alone never merge.

    The report the merge gates on must be posted on the pull request
    and declare the current head (issue #41): on 2026-12-01 six pull
    requests merged with no reviewer report on the record at all -
    the audit trail the human reads is the pull request, not the
    local ``.review/`` directory.
    """
    comment = latest_review_report_comment(comments=comments)
    if comment is None:
        print(
            "Merge refused: no reviewer report is posted on the pull"
            " request - the record, not the local directory, is the"
            " audit trail; rerun `make review` (issue #41).",
            file=sys.stderr,
        )
        raise SystemExit(EXIT_CODE_CRITERIA_UNMET)
    body = comment.get("body")
    body_text = body if isinstance(body, str) else ""
    reviewed_head_sha = extract_reviewed_head_sha(comment_body=body_text)
    if reviewed_head_sha is None:
        print(
            "Merge refused: the posted reviewer report declares no"
            " reviewed head - it predates the binding (issue #41);"
            " rerun `make review`.",
            file=sys.stderr,
        )
        raise SystemExit(EXIT_CODE_CRITERIA_UNMET)
    if reviewed_head_sha != head_sha:
        print(
            f"Merge refused: the posted reviewer report covers head"
            f" {reviewed_head_sha[:SHORT_SHA_LENGTH]}, not the current"
            f" head {head_sha[:SHORT_SHA_LENGTH]} - rerun `make review`"
            " on the current head.",
            file=sys.stderr,
        )
        raise SystemExit(EXIT_CODE_CRITERIA_UNMET)


def fetch_pull_request_comments(
    *,
    repository_slug: str,
    pull_request_number: int,
) -> list[dict[str, object]]:
    """Fetch the pull request's comments through gh; fail closed."""
    payload = run_gh_json(
        arguments=[
            "api",
            f"repos/{repository_slug}/issues/{pull_request_number}/comments"
            f"?per_page={COMMENT_PAGE_SIZE}",
        ]
    )
    if not isinstance(payload, list):
        raise SystemExit(EXIT_CODE_PROTOCOL_FAILURE)
    return [entry for entry in payload if isinstance(entry, dict)]


def resolve_merge_method(
    *,
    repository_slug: str,
) -> str:
    """Return the linear merge method the repository allows (ADR-0005).

    Rebase is preferred: the branch's own one-idea commits land intact
    (I3 - squash happens in the branch, never at merge time); a squash
    merge is the accepted fallback when the repository forbids rebase -
    both keep the history of ``daily`` linear, so no merge commit is
    ever issued. A repository allowing neither is a human decision
    away, not an agent one.
    """
    repository = run_gh_json(arguments=["api", f"repos/{repository_slug}"])
    if not isinstance(repository, dict):
        raise SystemExit(EXIT_CODE_PROTOCOL_FAILURE)
    allowed_methods = {
        "squash": repository.get("allow_squash_merge"),
        "rebase": repository.get("allow_rebase_merge"),
    }
    for method in MERGE_METHOD_PREFERENCE:
        if allowed_methods.get(method) is True:
            return method
    print(
        "Merge refused: the repository allows neither squash nor rebase"
        " merges - enabling one of the two is a human decision"
        " (repository settings), not an agent one.",
        file=sys.stderr,
    )
    raise SystemExit(EXIT_CODE_PROTOCOL_FAILURE)


def extract_base_ref(*, pull_request: dict[str, object]) -> str:
    """Return the pull request base branch name, empty when unknown."""
    base_container = pull_request.get("base")
    return base_container.get("ref", "") if isinstance(base_container, dict) else ""


def check_runs_allow_merge(*, check_runs: Sequence[dict[str, object]]) -> str | None:
    """Verify every check run concluded success; a reason means: refused."""
    if len(check_runs) == 0:
        return "no CI check runs on the head - wait for CI, or push first"
    for check_run in check_runs:
        name = str(check_run.get("name", "unnamed check"))
        if check_run.get("status") != "completed":
            return f"CI check {name} is still running - wait for CI"
        if check_run.get("conclusion") != "success":
            return f"CI check {name} did not succeed - fix CI first"
    return None


def evaluate_merge_criteria(  # noqa: PLR0911 - one return per codified criterion (ADR-0005)
    *,
    report: dict[str, object],
    pull_request: dict[str, object],
    check_runs: Sequence[dict[str, object]],
) -> tuple[bool, str]:
    """Apply the codified merge criteria (ADR-0005); return (ok, reason)."""
    base_ref = extract_base_ref(pull_request=pull_request)
    if base_ref != BASE_BRANCH_NAME:
        return False, (
            f"the pull request targets `{base_ref or 'an unknown branch'}`"
            f", not `{BASE_BRANCH_NAME}` - agent tooling merges into"
            " `daily` only (A1: no agent ever merges `main`)"
        )
    blocking_count = report.get("blocking_count")
    if blocking_count is None:
        return False, "the review report has no blocking_count - rerun the review"
    if blocking_count != 0:
        return False, (
            f"the review report still has {blocking_count} BLOCKING"
            " findings - iterate until the review is clean"
        )
    if pull_request.get("state") != "open":
        return False, "the pull request is not open"
    if pull_request.get("draft") is True:
        return False, "the pull request is a draft"
    if pull_request.get("mergeable") is not True:
        return False, (
            "the pull request is not cleanly mergeable - rebase it on daily and rerun the review"
        )
    refusal_reason = check_runs_allow_merge(check_runs=check_runs)
    if refusal_reason is not None:
        return False, refusal_reason
    return True, "criteria satisfied: review clean, CI green, PR mergeable"


def merge_pull_request(
    *,
    repository_slug: str,
    pull_request_number: int,
    head_sha: str,
    merge_method: str,
) -> None:
    """Merge the pull request with the given linear method; fail closed.

    A refusal GitHub reports as HTTP 405 (head moved on, not
    mergeable anymore) is criteria unmet, not a protocol failure.
    The status code is parsed from the ``gh`` stderr - the only
    channel the CLI gives; see the bootstrap worklog card.
    """
    completed_process = try_gh(
        arguments=[
            "api",
            "-X",
            "PUT",
            f"repos/{repository_slug}/pulls/{pull_request_number}/merge",
            "-f",
            f"sha={head_sha}",
            "-f",
            f"merge_method={merge_method}",
        ]
    )
    if completed_process.returncode == EXIT_CODE_SUCCESS:
        return
    standard_error = completed_process.stderr.strip()
    if "405" in standard_error:
        print(f"Merge refused by GitHub: {standard_error}", file=sys.stderr)
        raise SystemExit(EXIT_CODE_CRITERIA_UNMET)
    print(f"Error: the merge call failed: {standard_error}", file=sys.stderr)
    raise SystemExit(EXIT_CODE_PROTOCOL_FAILURE)


def delete_branch(
    *,
    repository_slug: str,
    head_ref: str,
) -> None:
    """Delete the merged branch through gh; best effort, never a merge failure."""
    if not head_ref:
        return
    completed_process = try_gh(
        arguments=[
            "api",
            "-X",
            "DELETE",
            f"repos/{repository_slug}/git/refs/heads/{head_ref}",
        ]
    )
    if completed_process.returncode != EXIT_CODE_SUCCESS:
        print(f"Warning: could not delete branch {head_ref}: {completed_process.stderr.strip()}")


def register(subparsers: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    """Register the merge-pr subcommand."""
    subparser = subparsers.add_parser(
        "merge-pr",
        help="Merge one reviewed pull request into daily (ADR-0005).",
        description="Merge one reviewed pull request into daily (ADR-0005).",
    )
    subparser.add_argument(
        "--pr-number",
        type=int,
        required=True,
        help="Number of the pull request to merge.",
    )
    subparser.add_argument(
        "--report-file",
        default=DEFAULT_REPORT_FILE_NAME,
        help="Path to the review report produced by make review.",
    )
    subparser.add_argument(
        "--context-file",
        default=DEFAULT_CONTEXT_FILE_NAME,
        help="Path to the review context produced by make review.",
    )
    subparser.set_defaults(runner=run)


def run(*, arguments: argparse.Namespace) -> int:
    """Entry point: criteria checked, pull request merged, branch deleted."""
    repository_slug = resolve_repository_slug()
    report = load_review_report(report_file=arguments.report_file)
    pull_request = fetch_pull_request(
        repository_slug=repository_slug,
        pull_request_number=arguments.pr_number,
    )
    head_sha = extract_head_sha(pull_request=pull_request)
    head_ref = extract_head_ref(pull_request=pull_request)
    context = load_review_context(context_file=arguments.context_file)
    check_review_context(
        context=context,
        pull_request_number=arguments.pr_number,
        head_sha=head_sha,
    )
    check_report_binding(
        report=report,
        pull_request_number=arguments.pr_number,
        head_sha=head_sha,
    )
    posted_comments = fetch_pull_request_comments(
        repository_slug=repository_slug,
        pull_request_number=arguments.pr_number,
    )
    check_posted_report(
        comments=posted_comments,
        head_sha=head_sha,
    )
    check_runs = fetch_check_runs(
        repository_slug=repository_slug,
        head_sha=head_sha,
    )
    criteria_met, reason = evaluate_merge_criteria(
        report=report,
        pull_request=pull_request,
        check_runs=check_runs,
    )
    if not criteria_met:
        print(f"Merge refused: {reason}.")
        return EXIT_CODE_CRITERIA_UNMET
    merge_method = resolve_merge_method(repository_slug=repository_slug)
    print(f"Criteria met ({reason}); merging PR #{arguments.pr_number}.")
    merge_pull_request(
        repository_slug=repository_slug,
        pull_request_number=arguments.pr_number,
        head_sha=head_sha,
        merge_method=merge_method,
    )
    delete_branch(
        repository_slug=repository_slug,
        head_ref=head_ref,
    )
    print(f"PR #{arguments.pr_number} merged into daily ({merge_method} merge); branch deleted.")
    return EXIT_CODE_MERGED
