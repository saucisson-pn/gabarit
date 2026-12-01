"""End-of-day card audit: every change on ``daily`` is accounted for.

``docs/rules.md`` requires a worklog card per change: committed on the
branch for a pull request, in the same commit for a direct commit on
``daily``. The end-of-day audit checked "one card per pull request or
direct commit, none missing" by hand, and an instance run landed a
direct commit with no card that nothing noticed (issue #22): the
audit was prose, not a check.

The driver walks the commits on ``daily`` since a base ref (default:
the most recent ``daily-YYYY-MM-DD`` morning restore point) and
reports every commit that is neither covered by a merged pull request
(its subject matches a commit of a pull request merged over the
window - rebase merges preserve subjects, ADR-0005) nor carrying its
card in its own diff. It reports, never blocks: the morning audit owns
the consequence. A refused fetch is a protocol failure, never a pass
- fail closed.
"""

import json
import re
import sys
from typing import TYPE_CHECKING

from scripts._shared import (
    EXIT_CODE_CRITERIA_UNMET,
    EXIT_CODE_PROTOCOL_FAILURE,
    EXIT_CODE_SUCCESS,
    resolve_repository_slug,
    run_git,
    try_gh,
)

if TYPE_CHECKING:
    import argparse
    from collections.abc import Sequence

DAILY_BRANCH_REF = "origin/daily"
DAY_TAG_LIST_PATTERN = "daily-*"
DAY_TAG_NAME_RE = re.compile(r"^daily-\d{4}-\d{2}-\d{2}$")
WORKLOG_DIRECTORY_PREFIX = "docs/worklog/"
MERGED_PULL_REQUESTS_PAGE_SIZE = 30
SHORT_SHA_LENGTH = 12


def resolve_base_ref(*, tag_names: Sequence[str]) -> str | None:
    """Return the newest daily-YYYY-MM-DD tag name; None means none."""
    day_tags = sorted(name for name in tag_names if DAY_TAG_NAME_RE.match(name))
    return day_tags[-1] if day_tags else None


def list_window_commit_shas(*, base_ref: str) -> list[str]:
    """List the commits of daily since the base ref, oldest first."""
    run_git(arguments=["fetch", "origin", DAILY_BRANCH_REF])
    raw_output = run_git(
        arguments=["rev-list", "--reverse", "--no-merges", f"{base_ref}..{DAILY_BRANCH_REF}"]
    )
    return [line.strip() for line in raw_output.splitlines() if line.strip()]


def commit_subject(*, commit_sha: str) -> str:
    """Return the commit's subject line - its declared contract (H5)."""
    return run_git(arguments=["show", "-s", "--format=%s", commit_sha]).strip()


def commit_touches_worklog(*, commit_sha: str) -> bool:
    """Tell whether the commit's own diff carries the worklog directory."""
    changed_paths = run_git(arguments=["show", "--name-only", "--format=", commit_sha])
    return any(
        line.strip().startswith(WORKLOG_DIRECTORY_PREFIX)
        for line in changed_paths.splitlines()
    )


def fetch_merged_pull_request_numbers(*, repository_slug: str) -> list[int] | None:
    """Numbers of the recently merged pull requests; None means refused."""
    completed_process = try_gh(
        arguments=[
            "api",
            (
                f"repos/{repository_slug}/pulls?state=closed"
                f"&sort=updated&direction=desc&per_page={MERGED_PULL_REQUESTS_PAGE_SIZE}"
            ),
        ]
    )
    if completed_process.returncode != EXIT_CODE_SUCCESS:
        print(
            f"Warning: could not list merged pull requests: {completed_process.stderr.strip()}"
        )
        return None
    payload = json.loads(completed_process.stdout)
    if not isinstance(payload, list):
        print("Warning: the merged-pull-requests payload is unexpected.")
        return None
    numbers: list[int] = []
    for pull_request in payload:
        if not isinstance(pull_request, dict) or pull_request.get("merged") is not True:
            continue
        number = pull_request.get("number")
        if isinstance(number, int):
            numbers.append(number)
    return numbers


def fetch_pull_request_commit_subjects(
    *,
    repository_slug: str,
    pull_request_number: int,
) -> list[str] | None:
    """Subjects of one pull request's commits; None means the fetch refused."""
    completed_process = try_gh(
        arguments=["api", f"repos/{repository_slug}/pulls/{pull_request_number}/commits"]
    )
    if completed_process.returncode != EXIT_CODE_SUCCESS:
        return None
    payload = json.loads(completed_process.stdout)
    if not isinstance(payload, list):
        return None
    subjects: list[str] = []
    for commit in payload:
        if not isinstance(commit, dict):
            continue
        commit_container = commit.get("commit")
        message = commit_container.get("message") if isinstance(commit_container, dict) else None
        if isinstance(message, str) and message:
            subjects.append(message.splitlines()[0])
    return subjects


def collect_pull_request_subjects(*, repository_slug: str) -> set[str] | None:
    """Subjects of every commit of the recently merged pull requests."""
    merged_numbers = fetch_merged_pull_request_numbers(repository_slug=repository_slug)
    if merged_numbers is None:
        return None
    subjects: set[str] = set()
    for pull_request_number in merged_numbers:
        pull_request_subjects = fetch_pull_request_commit_subjects(
            repository_slug=repository_slug,
            pull_request_number=pull_request_number,
        )
        if pull_request_subjects is None:
            print(
                f"Warning: could not fetch the commits of pull request #{pull_request_number}."
            )
            return None
        subjects.update(pull_request_subjects)
    return subjects


def classify_commits(
    *,
    window_commits: Sequence[tuple[str, str, bool]],
    pull_request_subjects: set[str],
) -> list[tuple[str, str]]:
    """Return the unaccounted commits as (sha, subject), oldest first.

    A commit is accounted for when its own diff touches the worklog
    directory (the direct-commit rule of docs/rules.md) or its subject
    matches a commit of a merged pull request (rebase merges preserve
    subjects, ADR-0005).
    """
    unaccounted: list[tuple[str, str]] = []
    for commit_sha, subject, touches_worklog in window_commits:
        if touches_worklog or subject in pull_request_subjects:
            continue
        unaccounted.append((commit_sha, subject))
    return unaccounted


def render_finding(*, commit_sha: str, subject: str) -> str:
    """Render one unaccounted commit for the morning audit."""
    return (
        f"audit-cards: {commit_sha[:SHORT_SHA_LENGTH]} {subject} - neither a"
        " merged pull request commit nor carrying its worklog card"
    )


def register(subparsers: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    """Register the audit-cards subcommand."""
    subparser = subparsers.add_parser(
        "audit-cards",
        help="List the card-less changes on daily since the morning restore point.",
        description="List the card-less changes on daily since the morning restore point.",
    )
    subparser.set_defaults(runner=run)


def run(*, arguments: argparse.Namespace) -> int:
    """Entry point: walk the window, report the unaccounted changes."""
    repository_slug = resolve_repository_slug()
    raw_tag_names = run_git(arguments=["tag", "--list", DAY_TAG_LIST_PATTERN])
    tag_names = [line.strip() for line in raw_tag_names.splitlines() if line.strip()]
    base_ref = resolve_base_ref(tag_names=tag_names)
    if base_ref is None:
        print(
            "Error: no daily-YYYY-MM-DD restore point found - run"
            " `make day-start` first.",
            file=sys.stderr,
        )
        return EXIT_CODE_PROTOCOL_FAILURE
    window_commits = [
        (
            commit_sha,
            commit_subject(commit_sha=commit_sha),
            commit_touches_worklog(commit_sha=commit_sha),
        )
        for commit_sha in list_window_commit_shas(base_ref=base_ref)
    ]
    pull_request_subjects = collect_pull_request_subjects(repository_slug=repository_slug)
    if pull_request_subjects is None:
        print(
            "Error: the merged-pull-request fetch refused - the audit"
            " does not pass silently.",
            file=sys.stderr,
        )
        return EXIT_CODE_PROTOCOL_FAILURE
    unaccounted = classify_commits(
        window_commits=window_commits,
        pull_request_subjects=pull_request_subjects,
    )
    for commit_sha, subject in unaccounted:
        print(render_finding(commit_sha=commit_sha, subject=subject))
    if unaccounted:
        print(
            f"audit-cards: {len(unaccounted)} change(s) without a card or a"
            " pull request - the morning audit arbitrates."
        )
        return EXIT_CODE_CRITERIA_UNMET
    print(
        f"audit-cards: {len(window_commits)} change(s) since {base_ref},"
        " every one accounted for."
    )
    return EXIT_CODE_SUCCESS
