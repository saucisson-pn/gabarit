"""Main sync gate: prove the daily-to-main range before any sync (ADR-0016).

``main`` moves only through ``daily`` (ADR-0005) and only through a
human action. The human's lever used to be a full reviewer session
over the whole ``main..daily`` range - a review of rebase-merged
history that never saw the SHAs that actually landed (the records
name branch heads the merge rewrote). Since ADR-0016 two things
changed: pull requests land on ``daily`` by fast-forward push (the
reviewed SHAs are the landed SHAs), and the posted review report
declares the exact base-to-head walk it walked. A walk on the record
IS the review of its commits; the sync gate reads those records.

The driver lists every commit in ``origin/main..origin/daily`` and
demands each one be covered: either inside the walk of a posted
reviewer report on a merged ``daily`` pull request, or a direct
commit carrying its worklog card in its own diff (the sanctioned
direct-commit rule, issue #22). Anything else fails closed, every
uncovered SHA listed. A covered range produces a coverage record
posted on the daily-to-main pull request - the human reads it and
merges (GitHub button), or orders the agent explicitly, and only
that order (``--merge``) makes this driver push: one fast-forward
push of the daily head onto ``main``, the same SHAs, nothing
rewritten. Without the flag the driver never touches ``main``.

The full reviewer session over the range stays available as the
fallback for an uncovered range (a covered one needs none); a fetch
that refuses is a protocol failure, never a pass.
"""

import sys
from typing import TYPE_CHECKING

from scripts import audit_cards, merge
from scripts._shared import (
    EXIT_CODE_CRITERIA_UNMET,
    EXIT_CODE_PROTOCOL_FAILURE,
    EXIT_CODE_SUCCESS,
    fetch_pull_request,
    resolve_repository_slug,
    run_gh_json,
    run_git,
    try_gh,
    try_git,
)

if TYPE_CHECKING:
    import argparse
    from collections.abc import Sequence

MAIN_BRANCH_NAME = "main"
DAILY_BRANCH_NAME = "daily"
REVIEWED_WALK_RE = merge.REVIEWED_WALK_RE
MERGED_PULL_REQUESTS_PAGE_SIZE = 100
COMMENT_PAGE_SIZE = 100
SHORT_SHA_LENGTH = 12
SYNC_RECORD_HEADER_MARK = "## Sync-main coverage record"


def resolve_range_heads() -> tuple[str, str]:
    """Fetch both branches and return (main head, daily head); fail closed."""
    fetch_result = try_git(arguments=["fetch", "origin", MAIN_BRANCH_NAME, DAILY_BRANCH_NAME])
    if fetch_result.returncode != EXIT_CODE_SUCCESS:
        print(f"Error: fetching origin failed: {fetch_result.stderr.strip()}", file=sys.stderr)
        raise SystemExit(EXIT_CODE_PROTOCOL_FAILURE)
    main_sha = run_git(arguments=["rev-parse", f"origin/{MAIN_BRANCH_NAME}"]).strip()
    daily_sha = run_git(arguments=["rev-parse", f"origin/{DAILY_BRANCH_NAME}"]).strip()
    if not main_sha or not daily_sha:
        print("Error: a branch head is empty - refusing to guess the range.", file=sys.stderr)
        raise SystemExit(EXIT_CODE_PROTOCOL_FAILURE)
    return main_sha, daily_sha


def check_sync_pull_request(
    *,
    pull_request: dict[str, object],
) -> None:
    """Refuse anything but the daily-to-main pull request; fail closed."""
    base_container = pull_request.get("base")
    base_ref = base_container.get("ref", "") if isinstance(base_container, dict) else ""
    head_container = pull_request.get("head")
    head_ref = head_container.get("ref", "") if isinstance(head_container, dict) else ""
    if base_ref != MAIN_BRANCH_NAME or head_ref != DAILY_BRANCH_NAME:
        print(
            f"Sync refused: the pull request is `{head_ref or 'unknown'}` ->"
            f" `{base_ref or 'unknown'}`, not `daily` -> `main` - the sync"
            " record belongs on the daily-to-main pull request.",
            file=sys.stderr,
        )
        raise SystemExit(EXIT_CODE_CRITERIA_UNMET)


def list_range_commit_shas(*, base_sha: str, head_sha: str) -> list[str]:
    """List the commits of the sync range, oldest first; fail closed."""
    raw_output = run_git(
        arguments=["rev-list", "--reverse", "--no-merges", f"{base_sha}..{head_sha}"]
    )
    return [line.strip() for line in raw_output.splitlines() if line.strip()]


def fetch_merged_daily_pull_request_numbers(*, repository_slug: str) -> list[int]:
    """Numbers of the merged pull requests based on daily; fail closed."""
    payload = run_gh_json(
        arguments=[
            "api",
            (
                f"repos/{repository_slug}/pulls?state=closed&base={DAILY_BRANCH_NAME}"
                f"&sort=updated&direction=desc&per_page={MERGED_PULL_REQUESTS_PAGE_SIZE}"
            ),
        ]
    )
    if not isinstance(payload, list):
        raise SystemExit(EXIT_CODE_PROTOCOL_FAILURE)
    numbers: list[int] = []
    for entry in payload:
        if isinstance(entry, dict) and entry.get("merged") is True:
            number = entry.get("number")
            if isinstance(number, int):
                numbers.append(number)
    return numbers


def extract_reviewed_walk(*, comment_body: str) -> tuple[str, str] | None:
    """Return the (base, head) walk a posted report declares; None when it does not."""
    match = REVIEWED_WALK_RE.search(comment_body)
    return (match.group(1), match.group(2)) if match else None


def collect_posted_walks(
    *,
    repository_slug: str,
    pull_request_numbers: Sequence[int],
) -> list[tuple[str, str]]:
    """Read the walk each merged pull request's latest report declares; fail closed.

    Only the newest report per pull request counts - the same rule
    the merge driver applies - and a pull request whose record
    predates the walk declaration (ADR-0016) contributes nothing:
    its commits stay uncovered, fail closed, never a benefit of
    the doubt.
    """
    walks: list[tuple[str, str]] = []
    for pull_request_number in pull_request_numbers:
        comments = merge.fetch_pull_request_comments(
            repository_slug=repository_slug,
            pull_request_number=pull_request_number,
        )
        report_comment = merge.latest_review_report_comment(comments=comments)
        if report_comment is None:
            continue
        body = report_comment.get("body")
        body_text = body if isinstance(body, str) else ""
        walk = extract_reviewed_walk(comment_body=body_text)
        if walk is not None:
            walks.append(walk)
    return walks


def walk_commit_shas(*, walk: tuple[str, str]) -> list[str]:
    """List the commits one posted walk covers, oldest first; fail closed."""
    base_sha, head_sha = walk
    return list_range_commit_shas(base_sha=base_sha, head_sha=head_sha)


def classify_range(
    *,
    range_commit_shas: Sequence[str],
    walks: Sequence[tuple[str, str]],
) -> tuple[list[str], list[str], list[str]]:
    """Split the range into (walk-covered, card-covered, uncovered) SHAs.

    A commit is covered when it sits inside a posted review walk, or
    when its own diff carries its worklog card - the direct-commit
    rule the end-of-day audit already enforces (issue #22). Every
    walk is resolved through git: a walk whose objects vanished
    fails closed rather than silently covering nothing.
    """
    walk_covered: set[str] = set()
    for walk in walks:
        for commit_sha in walk_commit_shas(walk=walk):
            walk_covered.add(commit_sha)
    walk_covered_list: list[str] = []
    card_covered_list: list[str] = []
    uncovered_list: list[str] = []
    for commit_sha in range_commit_shas:
        if commit_sha in walk_covered:
            walk_covered_list.append(commit_sha)
        elif audit_cards.commit_touches_worklog(commit_sha=commit_sha):
            card_covered_list.append(commit_sha)
        else:
            uncovered_list.append(commit_sha)
    return walk_covered_list, card_covered_list, uncovered_list


def render_uncovered_finding(*, commit_sha: str, subject: str) -> str:
    """Render one uncovered commit for the refusal."""
    return (
        f"sync-main: {commit_sha[:SHORT_SHA_LENGTH]} {subject} - covered by no"
        " posted review walk and carrying no worklog card"
    )


def render_coverage_record(
    *,
    main_sha: str,
    daily_sha: str,
    range_count: int,
    walk_count: int,
    walk_covered_count: int,
    card_covered_commits: Sequence[tuple[str, str]],
) -> str:
    """Render the coverage record the human reads before merging main."""
    parts: list[str] = []
    parts.append(SYNC_RECORD_HEADER_MARK)
    parts.append("")
    parts.append(
        f"Range: `main` at `{main_sha}`, `daily` at `{daily_sha}`:"
        f" {range_count} commit(s)."
    )
    parts.append("")
    parts.append(
        f"- {walk_covered_count} commit(s) covered by posted review walks"
        f" ({walk_count} walk record(s) read from merged pull requests)."
    )
    if card_covered_commits:
        card_list = ", ".join(
            f"{commit_sha[:SHORT_SHA_LENGTH]} ({subject})"
            for commit_sha, subject in card_covered_commits
        )
        parts.append(
            f"- {len(card_covered_commits)} direct commit(s) covered by their"
            f" own worklog card: {card_list}."
        )
    parts.append("")
    parts.append(
        "Every commit in the range is accounted for; no reviewer session ran"
        " over this range. The human merges (ADR-0016): the GitHub merge"
        " button, or an explicit order to the agent (`make sync-main PR=N"
        " MERGE=1`)."
    )
    return "\n".join(parts)


def post_sync_record(
    *,
    pull_request_number: int,
    record_text: str,
) -> None:
    """Post the coverage record through gh; warn, never mask the verdict."""
    completed_process = try_gh(
        arguments=["pr", "comment", str(pull_request_number), "--body", record_text]
    )
    if completed_process.returncode != EXIT_CODE_SUCCESS:
        print(
            f"Warning: could not post the sync record"
            f" ({completed_process.stderr.strip()}); the coverage verdict is"
            " unchanged, but the audit trail is incomplete.",
            file=sys.stderr,
        )


def push_daily_head_onto_main(
    *,
    daily_sha: str,
) -> None:
    """Land the daily head on main by one fast-forward push; fail closed.

    This runs ONLY on an explicit human order (``--merge``, ADR-0016).
    The push carries the exact SHAs the coverage record lists; a
    server-side rejection (a race, a protection the driver does not
    model) is a protocol failure, never a silent pass.
    """
    push_result = try_git(
        arguments=["push", "origin", f"{daily_sha}:refs/heads/{MAIN_BRANCH_NAME}"]
    )
    if push_result.returncode != EXIT_CODE_SUCCESS:
        print(f"Error: the sync push failed: {push_result.stderr.strip()}", file=sys.stderr)
        raise SystemExit(EXIT_CODE_PROTOCOL_FAILURE)


def register(subparsers: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    """Register the sync-main subcommand."""
    subparser = subparsers.add_parser(
        "sync-main",
        help="Prove the daily-to-main range, post the record; merge only on --merge (ADR-0016).",
        description=(
            "Prove the daily-to-main range, post the record; merge only on --merge (ADR-0016)."
        ),
    )
    subparser.add_argument(
        "--pr-number",
        type=int,
        required=True,
        help="Number of the daily-to-main pull request the record posts on.",
    )
    subparser.add_argument(
        "--merge",
        action="store_true",
        help="Push the daily head onto main - ONLY on an explicit human order (ADR-0016).",
    )
    subparser.set_defaults(runner=run)


def run(*, arguments: argparse.Namespace) -> int:
    """Entry point: range proven, record posted, main pushed only on order."""
    repository_slug = resolve_repository_slug()
    pull_request = fetch_pull_request(
        repository_slug=repository_slug,
        pull_request_number=arguments.pr_number,
    )
    check_sync_pull_request(pull_request=pull_request)
    main_sha, daily_sha = resolve_range_heads()
    range_commit_shas = list_range_commit_shas(base_sha=main_sha, head_sha=daily_sha)
    if not range_commit_shas:
        print("Sync refused: main already carries every commit of daily - nothing to sync.")
        return EXIT_CODE_CRITERIA_UNMET
    merged_numbers = fetch_merged_daily_pull_request_numbers(repository_slug=repository_slug)
    walks = collect_posted_walks(
        repository_slug=repository_slug,
        pull_request_numbers=merged_numbers,
    )
    walk_covered, card_covered, uncovered = classify_range(
        range_commit_shas=range_commit_shas,
        walks=walks,
    )
    for commit_sha in uncovered:
        subject = audit_cards.commit_subject(commit_sha=commit_sha)
        print(render_uncovered_finding(commit_sha=commit_sha, subject=subject))
    if uncovered:
        print(
            f"sync-main: {len(uncovered)} of {len(range_commit_shas)} commit(s)"
            " uncovered - run the full reviewer session over the range"
            " (`make review PR=N`) as the fallback, or split the range."
        )
        return EXIT_CODE_CRITERIA_UNMET
    card_covered_commits = [
        (commit_sha, audit_cards.commit_subject(commit_sha=commit_sha))
        for commit_sha in card_covered
    ]
    record_text = render_coverage_record(
        main_sha=main_sha,
        daily_sha=daily_sha,
        range_count=len(range_commit_shas),
        walk_count=len(walks),
        walk_covered_count=len(walk_covered),
        card_covered_commits=card_covered_commits,
    )
    print(record_text)
    post_sync_record(pull_request_number=arguments.pr_number, record_text=record_text)
    if not arguments.merge:
        print(
            "Coverage proven and the record posted; main is untouched - the"
            " human merges (GitHub button, or an explicit order adding"
            " MERGE=1)."
        )
        return EXIT_CODE_SUCCESS
    push_daily_head_onto_main(daily_sha=daily_sha)
    print(
        f"main fast-forwarded to {daily_sha[:SHORT_SHA_LENGTH]} on explicit"
        " human order (ADR-0016)."
    )
    return EXIT_CODE_SUCCESS
