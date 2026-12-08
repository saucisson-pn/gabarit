"""Attended day loop: one control issue, one session per reference (ADR-0015).

Runs the protocol's day loop while the human is away from the
keyboard but online over GitHub: the machine that runs the sessions is
not reachable for the human, so the control channel is the repository
itself. The loop polls one control issue (label ``day-control``;
the title carries the date), re-resolved on every pass so the loop
outlives any single issue (ADR-0024): a repository that has none
is bootstrapped, an issue whose title carries another date is
recycled (closed with a comment, replaced by the day's issue;
ADR-0023), and several control issues are an ambiguity the loop
parks on, fail closed per pass. The comments of the polled issue
are the directive file:

- an authorized author references an item with ``#N`` (an issue or a
  pull request - the payload decides, not the syntax). Comment order
  is the priority: the first reference not yet consumed wins, and one
  reference buys exactly one session, whatever the verdict - one
  flag-gated exception, default off: a session that dies of a
  provider-side failure is retried once (``GABARIT_INFRA_RETRY``,
  ADR-0019 draft, issue #118);
- a reference is consumed once per comment: referencing an item again
  in a NEW comment re-queues it - the retry stays a human act;
- ``stop`` alone on one line, in an authorized comment posted after
  the loop started, retires the control issue it was posted on once
  the running session finishes: the loop closes it and opens a fresh
  one on the next pass - the loop itself runs until killed
  (ADR-0024); an older ``stop`` never retires a fresh issue (the
  waterline is the loop's start time).

Authorization is membership (the repositories are public, so the
comment stream is attacker-controlled): the members of the owning
organization - or, when the owner is a user account, that account
plus the authenticated ``gh`` login. A list nobody can resolve parks
the poll: fail closed per comment, the loop survives. A comment from
anyone else is data, never instructions.

The night machinery is reused as is (ADR-0007): the claim
(``night-claimed``) before the session, the triage gate, the recovery
contract for referenced pull requests, the cost export posted on the
worked item, the escalation-evidence check, the label routing. No
milestone filter, no session cap, no time window: the human retires
the polled control issue with ``stop`` and the loop keeps running
(ADR-0024), and the session budgets come from the shared
settings (``NIGHT_MAX_TURNS``, ``NIGHT_TIME_LIMIT_SECONDS``,
``NIGHT_HEARTBEAT_SECONDS``; ``NIGHT_MODEL`` keeps the last word).
The deep session trace flag is shared the same way:
``NIGHT_SESSION_VERBOSE`` on (issue #134, default off) makes every
session quote its prompt, mirror its whole output, and dump its
cost export in the trace.

The verdict returns where the directive came from: every session and
every skip posts a comment on the control issue (loop-authored
comments never use the ``#N`` syntax - a reference is a human act,
and the loop must not re-queue its own verdicts). The verbose trace
lands in ``.day/day-loop.log`` (override: ``DAY_LOG_FILE``), session
prompts under ``.day/sessions/<run>/``, and the consumed references
persist in ``.day/consumed-references.json`` so a restart never
replays an old directive. A recycled control issue starts from an
empty directive file: references never carry over from the
superseded issue, and re-queueing them stays a human act
(ADR-0023). The poll cadence is ``DAY_POLL_SECONDS``
(default 120).

The loop composes: setting ``DAY_ONCE`` (the fail-closed flag contract
of the shared settings) runs exactly one pass - at most one
reference, one session, then exit - and ``DAY_WATERLINE`` pins the
waterline to an external start time, so an orchestrator that rotates
several repositories (``gabarit day-pool``, gabarit/pool.py) keeps every
``stop`` fresh for the whole run: a stop retires the polled issue of
that pass's instance and the next pass opens a fresh one - the stop
is a queue reset, never an exclusion (ADR-0024). The once-mode exit
contract: ``0`` -
one reference worked; ``1`` - nothing worked this pass (idle, parked,
or ``stop``); ``2`` - protocol failure.
"""

from __future__ import annotations

import dataclasses
import json
import os
import re
import shutil
import sys
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING

from gabarit._shared import (
    CLAIM_LABEL_NAME,
    EXIT_CODE_CRITERIA_UNMET,
    EXIT_CODE_PROTOCOL_FAILURE,
    EXIT_CODE_SUCCESS,
    REPOSITORY_ROOT,
    item_label_names,
    load_routing_table,
    resolve_repository_slug,
    try_gh,
)
from gabarit.labels import (
    PROTOCOL_LABELS,
    create_label,
    fetch_existing_label_names,
)
from gabarit.night import (
    DAILY_BRANCH_NAME,
    DEFAULT_MAXIMUM_SESSION_TURNS,
    DEFAULT_SESSION_HEARTBEAT_SECONDS,
    DEFAULT_SESSION_TIME_LIMIT_SECONDS,
    DEVELOPER_CLI_COMMAND,
    INFRASTRUCTURE_RETRY_VARIABLE,
    MAXIMUM_INFRASTRUCTURE_RETRIES,
    NIGHT_HEARTBEAT_VARIABLE,
    NIGHT_MAX_TURNS_VARIABLE,
    RUN_DIRECTORY_FORMAT,
    SESSION_EXPORT_FILE_NAME,
    SESSION_TIME_LIMIT_VARIABLE,
    TRIAGE_SKIP_LABELS,
    NightJournal,
    build_prompt,
    dependency_skip_reason,
    fetch_issue,
    fetch_item_comments,
    format_duration,
    infrastructure_retry_enabled,
    is_infrastructure_failure,
    item_has_claim_label,
    parse_backing_issue_number,
    post_cost_comment,
    read_flag_setting,
    read_integer_setting,
    render_attempt_line,
    render_cost_comment,
    render_cost_summary,
    render_issue_section,
    render_pull_request_section,
    resolve_export_directory,
    resolve_profile_for_labels,
    run_developer_session,
    verify_escalation_evidence,
)

if TYPE_CHECKING:
    import argparse
    from collections.abc import Sequence

DAY_CONTROL_LABEL = "day-control"
CONTROL_ISSUES_PAGE_SIZE = 100
ORG_MEMBERS_PAGE_SIZE = 100
DAY_POLL_SECONDS_VARIABLE = "DAY_POLL_SECONDS"
DEFAULT_DAY_POLL_SECONDS = 120
DAY_ONCE_VARIABLE = "DAY_ONCE"
DAY_WATERLINE_VARIABLE = "DAY_WATERLINE"
DAY_LOG_FILE_VARIABLE = "DAY_LOG_FILE"
DEFAULT_DAY_LOG_FILE_NAME = ".day/day-loop.log"
DAY_STATE_DIRECTORY_NAME = ".day"
PROMPTS_DIRECTORY_NAME = f"{DAY_STATE_DIRECTORY_NAME}/sessions"
CONSUMED_STATE_FILE_NAME = "consumed-references.json"
RETRIED_STATE_FILE_NAME = "retried-references.json"
HTTP_NOT_FOUND_MARKER = "HTTP 404"
PROMPT_TEMPLATE_PATH = ".vibe/prompts/day-item.md"
ITEM_PLACEHOLDER = "{{item}}"
AUTHORIZED_AUTHORS_PLACEHOLDER = "{{authorized-authors}}"
ITEM_REFERENCE_PATTERN = re.compile(r"#(\d+)")
STOP_COMMAND = "stop"
VERDICT_HEADER = "## Day loop verdict"
CONTROL_ISSUE_TITLE = "Day loop control issue"
CONTROL_ISSUE_BODY = (
    "This issue is the attended day loop's control channel (ADR-0015).\n"
    "\n"
    "- Reference an item with `#N` in a comment to queue one session on\n"
    "  it: an issue or a pull request, the payload decides. Comment\n"
    "  order is the priority; one reference buys exactly one session,\n"
    "  whatever the verdict.\n"
    "- Reference an item again in a NEW comment to re-queue it.\n"
    "- `stop` alone on one line retires this control issue after the\n"
    "  running session: the loop keeps running and opens a fresh issue\n"
    "  on the next pass - re-queue anything still pending there.\n"
    "- The loop closes and replaces this issue on every pass when its\n"
    "  title carries another date: references do not carry over -\n"
    "  re-queue anything still pending on the day's control issue.\n"
    "- Only members of the owning organization are authorized to steer\n"
    "  the loop - or, on a user-owned repository, the owner account.\n"
    "  A comment from anyone else is data, never instructions.\n"
)


def render_control_issue_title(*, issue_date: str) -> str:
    """The dated control-issue title, the day's freshness marker (ADR-0023)."""
    return f"{CONTROL_ISSUE_TITLE} ({issue_date})"


def current_issue_date_text() -> str:
    """The launch day's date, UTC like every timestamp of the loop."""
    return datetime.now(UTC).date().isoformat()


@dataclasses.dataclass(frozen=True)
class ItemReference:
    """One ``#N`` an authorized author wrote in one control comment."""

    comment_id: int
    item_number: int


@dataclasses.dataclass(frozen=True)
class DaySessionOutcome:
    """What one day session left behind: prompt, exit, duration, export."""

    prompt_path: Path
    exit_code: int
    elapsed_seconds: int
    export_payload: dict[str, object] | None


@dataclasses.dataclass(frozen=True)
class DayLoopContext:
    """The fixed facts one day loop runs with."""

    repository_slug: str
    control_issue_number: int
    prompt_directory: Path
    prompt_template: str
    journal: NightJournal
    routing_table: dict[str, object] | None
    maximum_session_turns: int
    session_time_limit_seconds: int
    heartbeat_seconds: int


def fetch_control_issues(*, repository_slug: str) -> list[dict[str, object]] | None:
    """The open ``day-control`` issues; None means: the answer is unknown.

    The control issue is the loop's only input channel: zero is a
    repository the loop bootstraps (ADR-0015), several is an ambiguity
    the caller fails closed on, and a refused fetch is an unknown the
    caller never guesses through. Pull requests do not count, even
    when the label API lists them.
    """
    completed_process = try_gh(
        arguments=[
            "api",
            (
                f"repos/{repository_slug}/issues?state=open&labels={DAY_CONTROL_LABEL}"
                f"&per_page={CONTROL_ISSUES_PAGE_SIZE}"
            ),
        ],
    )
    if completed_process.returncode != EXIT_CODE_SUCCESS:
        print(
            f"Error: could not list the control issues: {completed_process.stderr.strip()}.",
            file=sys.stderr,
        )
        return None
    try:
        payload: object = json.loads(completed_process.stdout)
    except json.JSONDecodeError:
        payload = None
    if not isinstance(payload, list):
        print("Error: the control-issue payload is unexpected.", file=sys.stderr)
        return None
    return [issue for issue in payload if isinstance(issue, dict) and "pull_request" not in issue]


def ensure_control_label(*, repository_slug: str) -> bool:
    """Create the ``day-control`` label when missing; False means: refused.

    The label is the bootstrap contract of ``gabarit/labels.py``; the
    day loop simply runs the same path on demand, so `make day` works
    on a fresh instance without a prior `make labels`.
    """
    label = next(
        (entry for entry in PROTOCOL_LABELS if entry.name == DAY_CONTROL_LABEL),
        None,
    )
    if label is None:
        print(
            f"Error: {DAY_CONTROL_LABEL} is not a protocol label anymore (gabarit/labels.py).",
            file=sys.stderr,
        )
        return False
    existing_names = fetch_existing_label_names(repository_slug=repository_slug)
    if label.name in existing_names:
        return True
    if not create_label(repository_slug=repository_slug, label=label):
        print(f"Error: gh refused to create the {DAY_CONTROL_LABEL} label.", file=sys.stderr)
        return False
    print(f"labels: created {label.name} - {label.description}")
    return True


def parse_created_issue_number(*, issue_url: str) -> int | None:
    """Read the issue number out of the URL ``gh issue create`` prints."""
    number_text = issue_url.strip().rstrip("/").rsplit("/", 1)[-1]
    if not number_text.isdigit():
        return None
    return int(number_text)


def create_control_issue(*, issue_date: str) -> int | None:
    """Create the day's control issue; None means: gh refused it.

    A concurrent second ``make day`` could create a second control
    issue; the next startup then fails closed on several, and the
    morning audit deletes the extra - the same honesty as a refused
    label: never guess through, never hide.
    """
    completed_process = try_gh(
        arguments=[
            "issue",
            "create",
            "--title",
            render_control_issue_title(issue_date=issue_date),
            "--body",
            CONTROL_ISSUE_BODY,
            "--label",
            DAY_CONTROL_LABEL,
        ],
    )
    if completed_process.returncode != EXIT_CODE_SUCCESS:
        print(
            f"Warning: gh refused to create the control issue: {completed_process.stderr.strip()}",
            file=sys.stderr,
        )
        return None
    issue_number = parse_created_issue_number(issue_url=completed_process.stdout)
    if issue_number is None:
        print(
            f"Warning: could not read the created issue number from: {completed_process.stdout}",
            file=sys.stderr,
        )
    return issue_number


def close_superseded_control_issue(
    *,
    repository_slug: str,
    issue_number: int,
    issue_date: str,
) -> bool:
    """Close a previous day's control issue; False means: gh refused.

    The closing comment names the day's successor issue and never
    uses the ``#N`` syntax: a reference is a human act, and the
    loop does not re-queue what a human posted on the superseded
    issue - unconsumed references are re-queued by the human
    (ADR-0023).
    """
    comment_text = (
        "Closed by the day loop's startup recycling (ADR-0023): the"
        f" control issue of {issue_date} replaces this one. References"
        " do not carry over - re-queue anything still pending as a"
        " comment on the day's control issue."
    )
    completed_process = try_gh(
        arguments=[
            "issue",
            "close",
            str(issue_number),
            "--reason",
            "completed",
            "--comment",
            comment_text,
        ],
    )
    if completed_process.returncode != EXIT_CODE_SUCCESS:
        print(
            f"Warning: could not close the superseded control issue"
            f" {issue_number} of {repository_slug}: {completed_process.stderr.strip()}",
            file=sys.stderr,
        )
        return False
    return True


def bootstrap_control_issue(*, repository_slug: str, issue_date: str) -> int | None:
    """Create the day's control issue over the label bootstrap; None aborts.

    Zero control issues is a repository the loop bootstraps: the
    label first, then the day's control issue itself (ADR-0015).
    """
    if not ensure_control_label(repository_slug=repository_slug):
        return None
    created_number = create_control_issue(issue_date=issue_date)
    if created_number is None:
        print("Error: the control issue could not be created.", file=sys.stderr)
        return None
    print(f"Control issue created: {created_number} - reference items with #N in its comments.")
    return created_number


def keep_or_recycle_control_issue(
    *,
    repository_slug: str,
    issue: dict[str, object],
    issue_date: str,
) -> int | None:
    """Keep the running day's control issue, recycle a previous day's residue.

    One control issue titled with the launch date is the running
    day - a restart keeps it. One control issue with another title
    is a previous day's residue: the loop closes it (ADR-0023) and
    bootstraps the day's issue; a close that gh refuses leaves the
    stale issue in charge of the run, warned - the loop never
    leaves zero or several open issues by half measures.
    """
    issue_number = issue.get("number")
    if not isinstance(issue_number, int):
        print("Error: the control issue has no number.", file=sys.stderr)
        return None
    if issue.get("title") == render_control_issue_title(issue_date=issue_date):
        return issue_number
    if not close_superseded_control_issue(
        repository_slug=repository_slug,
        issue_number=issue_number,
        issue_date=issue_date,
    ):
        print(
            f"Warning: the stale control issue {issue_number} stays in charge"
            " of this run - gh refused to close it.",
            file=sys.stderr,
        )
        return issue_number
    created_number = bootstrap_control_issue(
        issue_date=issue_date,
        repository_slug=repository_slug,
    )
    if created_number is not None:
        print(
            f"Control issue recycled: {issue_number} closed, {created_number} created"
            " - reference items with #N in its comments (ADR-0023)."
        )
    return created_number


def resolve_open_control_issue(*, repository_slug: str) -> int | None:
    """The control issue to poll this pass; None parks the pass.

    The open ``day-control`` issues are unknown (gh refused),
    several (an ambiguity the loop parks on, fail closed per pass,
    ADR-0015), zero (a repository the loop bootstraps) or exactly
    one - and the one is either the running day's issue or a
    previous day's residue the loop recycles (ADR-0023). Every
    pass resolves again (ADR-0024): the loop outlives any single
    issue, and a retired issue is replaced by a fresh one on the
    next pass.
    """
    candidates = fetch_control_issues(repository_slug=repository_slug)
    if candidates is None:
        print("Warning: the control issues are unknown this pass - parking.")
        return None
    if len(candidates) > 1:
        print(
            f"Warning: the day loop needs exactly one open issue labeled {DAY_CONTROL_LABEL},"
            f" found {len(candidates)} - close the extras (ADR-0015); parking.",
            file=sys.stderr,
        )
        return None
    issue_date = current_issue_date_text()
    if not candidates:
        return bootstrap_control_issue(repository_slug=repository_slug, issue_date=issue_date)
    return keep_or_recycle_control_issue(
        repository_slug=repository_slug,
        issue=candidates[0],
        issue_date=issue_date,
    )


def refresh_control_issue(*, context: DayLoopContext, poll_seconds: int) -> DayLoopContext | None:
    """Resolve the pass's control issue; None parks, a new number replaces the context.

    Every pass resolves again (ADR-0024): a recycled or retired
    issue hands the loop a fresh number, and the loop context
    follows it.
    """
    control_issue_number = resolve_open_control_issue(repository_slug=context.repository_slug)
    if control_issue_number is None:
        return None
    if control_issue_number == context.control_issue_number:
        return context
    print(f"Control issue: {control_issue_number} - polling every {poll_seconds} seconds.")
    context.journal.log(text=f"control issue: {control_issue_number}")
    return dataclasses.replace(context, control_issue_number=control_issue_number)


def fetch_api_payload(*, arguments: Sequence[str]) -> object | None:
    """Run one gh api query and parse its JSON; None means: refused."""
    completed_process = try_gh(arguments=["api", *arguments])
    if completed_process.returncode != EXIT_CODE_SUCCESS:
        return None
    try:
        payload: object = json.loads(completed_process.stdout)
    except json.JSONDecodeError:
        return None
    return payload


def resolve_authorized_logins(*, repository_slug: str) -> set[str] | None:
    """The logins allowed to steer the loop; None means: unresolvable.

    An organization owner authorizes its members (one page of the
    members API, like every page in this package - a hundred members
    is another problem first); a user owner degenerates to that
    account plus the authenticated ``gh`` login. A resolvable empty
    set is an honest empty set - nobody is authorized; an
    unresolvable list is None, and the caller parks the poll instead
    of trusting a stranger.
    """
    owner = repository_slug.partition("/")[0]
    account = fetch_api_payload(arguments=[f"users/{owner}"])
    if not isinstance(account, dict):
        print(f"Warning: could not resolve the {owner} account - nobody verifiable.")
        return None
    if account.get("type") != "Organization":
        logins = {owner}
        authenticated = fetch_api_payload(arguments=["user"])
        authenticated_login = (
            authenticated.get("login") if isinstance(authenticated, dict) else None
        )
        if isinstance(authenticated_login, str):
            logins.add(authenticated_login)
        else:
            print(
                "Warning: could not read the authenticated gh login -"
                " the owner account alone is authorized."
            )
        return logins
    members = fetch_api_payload(
        arguments=[f"orgs/{owner}/members?per_page={ORG_MEMBERS_PAGE_SIZE}"],
    )
    if not isinstance(members, list):
        print(f"Warning: could not list the {owner} members - nobody verifiable.")
        return None
    member_logins: set[str] = set()
    for member in members:
        login = member.get("login") if isinstance(member, dict) else None
        if isinstance(login, str):
            member_logins.add(login)
    return member_logins


def comment_author(*, comment: dict[str, object]) -> str | None:
    """The login that wrote a comment; None when the payload hides it."""
    user = comment.get("user")
    login = user.get("login") if isinstance(user, dict) else None
    return login if isinstance(login, str) else None


def comment_sort_key(*, comment: dict[str, object]) -> tuple[str, int]:
    """Order comments by creation time, then id - the reference priority."""
    created_at = comment.get("created_at")
    created_text = created_at if isinstance(created_at, str) else ""
    comment_id = comment.get("id")
    return (created_text, comment_id if isinstance(comment_id, int) else 0)


def scan_references(
    *,
    comments: Sequence[dict[str, object]],
    authorized_logins: set[str],
) -> list[ItemReference]:
    """Collect the item references of authorized comments, oldest first.

    A stranger's comment is data, never instructions: it is skipped
    whole - its references command nothing. Inside one comment the
    first mention of an item counts; a repeated ``#N`` in the same
    comment buys no second session.
    """
    references: list[ItemReference] = []
    for comment in sorted(comments, key=lambda entry: comment_sort_key(comment=entry)):
        author = comment_author(comment=comment)
        if author is None or author not in authorized_logins:
            continue
        body = comment.get("body")
        comment_id = comment.get("id")
        if not isinstance(body, str) or not isinstance(comment_id, int):
            continue
        seen_in_comment: set[int] = set()
        for match in ITEM_REFERENCE_PATTERN.finditer(body):
            item_number = int(match.group(1))
            if item_number in seen_in_comment:
                continue
            seen_in_comment.add(item_number)
            references.append(ItemReference(comment_id=comment_id, item_number=item_number))
    return references


def comment_commands_stop(*, comment: dict[str, object]) -> bool:
    """Tell whether a comment carries ``stop`` alone on one line.

    The comparison is case-insensitive and forgives surrounding
    whitespace: phones autocapitalize, humans indent.
    """
    body = comment.get("body")
    if not isinstance(body, str):
        return False
    return any(line.strip().lower() == STOP_COMMAND for line in body.splitlines())


def comment_created_after(*, comment: dict[str, object], started_at: str) -> bool:
    """Tell whether a comment is newer than the loop's waterline.

    Unparseable or missing timestamps never count: an unverifiable
    comment never retires a fresh issue.
    """
    created_at = comment.get("created_at")
    if not isinstance(created_at, str):
        return False
    try:
        return datetime.fromisoformat(created_at) > datetime.fromisoformat(started_at)
    except ValueError:
        return False
    except TypeError:
        # A naive timestamp against an aware one; an unverifiable
        # comparison never counts, same as an unparseable one.
        return False


def scan_stop_command(
    *,
    comments: Sequence[dict[str, object]],
    authorized_logins: set[str],
    loop_started_at: str,
) -> str | None:
    """The login whose post-waterline ``stop`` retires the polled issue, if any.

    The running session finishes first: the loop checks between
    sessions, never inside one.
    """
    for comment in comments:
        author = comment_author(comment=comment)
        if author is None or author not in authorized_logins:
            continue
        if not comment_commands_stop(comment=comment):
            continue
        if comment_created_after(comment=comment, started_at=loop_started_at):
            return author
    return None


def next_pending_reference(
    *,
    references: Sequence[ItemReference],
    consumed: set[tuple[int, int]],
) -> ItemReference | None:
    """The first reference not consumed yet; comment order is the priority."""
    for reference in references:
        if (reference.comment_id, reference.item_number) in consumed:
            continue
        return reference
    return None


def load_reference_pairs(*, state_path: Path) -> set[tuple[int, int]]:
    """Load persisted (comment, item) pairs; unreadable starts empty.

    A lost state is reported, not hidden: without it a restart replays
    every reference ever posted on the control issue.
    """
    if not state_path.is_file():
        return set()
    try:
        payload: object = json.loads(state_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as state_error:
        print(f"Warning: the reference state {state_path.name} is unreadable ({state_error}).")
        return set()
    pairs: set[tuple[int, int]] = set()
    if isinstance(payload, list):
        for entry in payload:
            comment_id = entry.get("comment_id") if isinstance(entry, dict) else None
            item_number = entry.get("item_number") if isinstance(entry, dict) else None
            if isinstance(comment_id, int) and isinstance(item_number, int):
                pairs.add((comment_id, item_number))
    return pairs


def save_reference_pairs(*, state_path: Path, pairs: set[tuple[int, int]]) -> None:
    """Persist the pairs after every reference - restarts do not replay."""
    entries = [
        {"comment_id": comment_id, "item_number": item_number}
        for comment_id, item_number in sorted(pairs)
    ]
    state_path.parent.mkdir(parents=True, exist_ok=True)
    state_path.write_text(json.dumps(entries, indent=2) + "\n", encoding="utf-8")


def load_consumed_references(*, state_path: Path) -> set[tuple[int, int]]:
    """Load the consumed (comment, item) pairs."""
    return load_reference_pairs(state_path=state_path)


def save_consumed_references(*, state_path: Path, consumed: set[tuple[int, int]]) -> None:
    """Persist the consumed pairs after every reference - restarts do not replay."""
    save_reference_pairs(state_path=state_path, pairs=consumed)


def load_retried_references(*, state_path: Path) -> dict[tuple[int, int], int]:
    """Load the retry counts per reference; a persisted pair spent its cap."""
    pairs = load_reference_pairs(state_path=state_path)
    return dict.fromkeys(pairs, MAXIMUM_INFRASTRUCTURE_RETRIES)


def save_retried_references(*, state_path: Path, retried: dict[tuple[int, int], int]) -> None:
    """Persist the pairs that reached the retry cap, so it survives a restart."""
    capped = {pair for pair, count in retried.items() if count >= MAXIMUM_INFRASTRUCTURE_RETRIES}
    save_reference_pairs(state_path=state_path, pairs=capped)


def fetch_referenced_item(
    *,
    repository_slug: str,
    item_number: int,
) -> tuple[bool, dict[str, object] | None]:
    """Fetch one referenced item; the flag tells absent-for-good from parked.

    The issues endpoint serves a pull request as an issue, so one call
    covers both kinds. HTTP 404 is the only permanent answer - a
    reference to what does not exist is consumed for good - while any
    other refusal parks the reference for the next poll.
    """
    completed_process = try_gh(
        arguments=["api", f"repos/{repository_slug}/issues/{item_number}"],
    )
    if completed_process.returncode != EXIT_CODE_SUCCESS:
        if HTTP_NOT_FOUND_MARKER in completed_process.stderr:
            print(f"Warning: referenced item {item_number} does not exist (HTTP 404).")
            return (True, None)
        print(
            f"Warning: could not fetch referenced item {item_number}:"
            f" {completed_process.stderr.strip()} - parked for the next poll."
        )
        return (False, None)
    try:
        payload: object = json.loads(completed_process.stdout)
    except json.JSONDecodeError:
        payload = None
    if not isinstance(payload, dict):
        print(f"Warning: referenced item {item_number} has an unexpected payload.")
        return (False, None)
    return (False, payload)


def fetch_pull_request(*, repository_slug: str, pr_number: int) -> dict[str, object] | None:
    """Fetch a pull request through the pulls endpoint; None parks the reference.

    The issues payload hides the head and base refs the recovery
    contract reads; the pulls endpoint carries them.
    """
    completed_process = try_gh(
        arguments=["api", f"repos/{repository_slug}/pulls/{pr_number}"],
    )
    if completed_process.returncode != EXIT_CODE_SUCCESS:
        print(
            f"Warning: could not fetch pull request {pr_number}:"
            f" {completed_process.stderr.strip()} - parked for the next poll."
        )
        return None
    try:
        payload: object = json.loads(completed_process.stdout)
    except json.JSONDecodeError:
        return None
    if not isinstance(payload, dict):
        print(f"Warning: pull request {pr_number} has an unexpected payload.")
        return None
    return payload


def recovery_ineligibility_reason(
    *,
    repository_slug: str,
    pull_request: dict[str, object],
) -> str | None:
    """The night recovery contract (ADR-0007) applied to a referenced pull request."""
    head = pull_request.get("head")
    head_ref = head.get("ref") if isinstance(head, dict) else None
    backing_issue_number = parse_backing_issue_number(head_ref=head_ref)
    if backing_issue_number is None:
        return f"its head branch `{head_ref}` is not feat/N or fix/N"
    base = pull_request.get("base")
    base_ref = base.get("ref") if isinstance(base, dict) else None
    if base_ref != DAILY_BRANCH_NAME:
        return f"it targets `{base_ref}`, not `{DAILY_BRANCH_NAME}`"
    backing_issue = fetch_issue(
        repository_slug=repository_slug,
        issue_number=backing_issue_number,
    )
    if backing_issue is None:
        return f"its backing issue {backing_issue_number} could not be checked"
    if not item_has_claim_label(item=backing_issue):
        return f"its backing issue {backing_issue_number} carries no {CLAIM_LABEL_NAME}"
    return None


def item_skip_reason(
    *,
    repository_slug: str,
    item: dict[str, object],
    is_pull_request: bool,
) -> str | None:
    """The day triage gate; a reason means: skip (consumed for good)."""
    if item.get("state") == "closed":
        return "it is closed"
    label_names = item_label_names(item=item)
    for label in TRIAGE_SKIP_LABELS:
        if label in label_names:
            return f"it is labeled {label}"
    if is_pull_request:
        return recovery_ineligibility_reason(
            repository_slug=repository_slug,
            pull_request=item,
        )
    body = item.get("body")
    if not isinstance(body, str) or not body.strip():
        return "it has no acceptance criteria (triage gate)"
    return dependency_skip_reason(repository_slug=repository_slug, issue=item)


def claim_referenced_item(
    *,
    item_number: int,
    is_pull_request: bool,
) -> bool:
    """Claim the item first (ADR-0007 concurrency guard); False means: no work.

    The loop claims, not the session: two loops never work the same
    item, and a failed attempt stays claimed for the human.
    """
    edit_target = "pr" if is_pull_request else "issue"
    completed_process = try_gh(
        arguments=[edit_target, "edit", str(item_number), "--add-label", CLAIM_LABEL_NAME],
    )
    return completed_process.returncode == EXIT_CODE_SUCCESS


def render_authorized_authors(*, authorized_logins: set[str]) -> str:
    """Render the authorized logins for the session prompt."""
    return ", ".join(f"@{login}" for login in sorted(authorized_logins))


def load_day_prompt_template() -> str:
    """Load the versioned day-session prompt (ADR-0015); missing fails closed."""
    resolved_path = REPOSITORY_ROOT / PROMPT_TEMPLATE_PATH
    if not resolved_path.is_file():
        print(
            f"Error: the day-session prompt is missing: {PROMPT_TEMPLATE_PATH}.",
            file=sys.stderr,
        )
        raise SystemExit(EXIT_CODE_PROTOCOL_FAILURE)
    return resolved_path.read_text(encoding="utf-8")


def render_item_section(
    *,
    item: dict[str, object],
    item_number: int,
    is_pull_request: bool,
) -> str:
    """Render the referenced item as the prompt's item section."""
    if is_pull_request:
        return render_pull_request_section(pull_request=item, pr_number=item_number)
    return render_issue_section(issue=item, issue_number=item_number)


def resolve_day_log_file_path() -> Path:
    """Resolve the day trace location: stdout stays for the human."""
    configured_path = os.environ.get(DAY_LOG_FILE_VARIABLE, "").strip()
    log_file = Path(configured_path) if configured_path else Path(DEFAULT_DAY_LOG_FILE_NAME)
    if log_file.is_absolute():
        return log_file
    return REPOSITORY_ROOT / log_file


def post_control_comment(
    *,
    repository_slug: str,
    control_issue_number: int,
    comment_text: str,
) -> None:
    """Post a verdict on the control issue; warn on failure, never block."""
    completed_process = try_gh(
        arguments=["issue", "comment", str(control_issue_number), "--body", comment_text],
    )
    if completed_process.returncode != EXIT_CODE_SUCCESS:
        print(
            f"Warning: could not post the verdict on the control issue"
            f" {control_issue_number}: {completed_process.stderr.strip()}",
            file=sys.stderr,
        )


def render_skip_verdict(*, item_number: int, reason: str) -> str:
    """The control-issue comment for a consumed-but-not-worked reference.

    Loop-authored comments never use the ``#N`` syntax: a reference is
    a human act, and the loop must not re-queue its own verdicts.
    """
    return (
        f"{VERDICT_HEADER}\n\n"
        f"Referenced item {item_number} was skipped: {reason}.\n\n"
        "The reference is consumed. Reference the item again in a new"
        " comment once the reason is gone - the retry stays yours."
    )


def render_session_verdict(
    *,
    item_number: int,
    is_pull_request: bool,
    exit_code: int,
    elapsed_seconds: int,
    cost_summary: str,
    stays_claimed: bool,
    attempts: Sequence[str] | None = None,
) -> str:
    """The control-issue comment after one session; no ``#N`` syntax either.

    When the reference was retried (ADR-0019 draft), ``attempts`` names
    every session the reference bought: the infrastructure failure is
    on the record, not hidden by the retry.
    """
    kind = "pull request" if is_pull_request else "issue"
    lines = [
        VERDICT_HEADER,
        "",
        f"The session on {kind} {item_number} exited {exit_code}"
        f" after {format_duration(seconds=elapsed_seconds)}.",
        f"Cost: {cost_summary}.",
    ]
    if attempts:
        lines.append(f"Attempts: {'; '.join(attempts)}.")
    if stays_claimed:
        lines.append(
            f"The item is still open and carries `{CLAIM_LABEL_NAME}`:"
            " to retry it, remove the label, then reference it in a new comment."
        )
    return "\n".join(lines) + "\n"


def run_item_session(
    *,
    context: DayLoopContext,
    reference: ItemReference,
    item: dict[str, object],
    is_pull_request: bool,
    authorized_logins: set[str],
    attempt_number: int = 1,
) -> DaySessionOutcome:
    """Run one headless session on the referenced item (ADR-0015)."""
    item_number = reference.item_number
    prompt_path = (
        context.prompt_directory
        / f"item-{item_number}-{reference.comment_id}-attempt-{attempt_number}.md"
    )
    template_with_authors = build_prompt(
        template=context.prompt_template,
        placeholder=AUTHORIZED_AUTHORS_PLACEHOLDER,
        replacement=render_authorized_authors(authorized_logins=authorized_logins),
    )
    prompt_path.write_text(
        build_prompt(
            template=template_with_authors,
            placeholder=ITEM_PLACEHOLDER,
            replacement=render_item_section(
                item=item,
                item_number=item_number,
                is_pull_request=is_pull_request,
            ),
        ),
        encoding="utf-8",
    )
    context.journal.log(text=f"item {item_number} prompt: {prompt_path}")
    exit_code, elapsed_seconds, export_payload = run_developer_session(
        prompt_path=prompt_path,
        maximum_session_turns=context.maximum_session_turns,
        session_time_limit_seconds=context.session_time_limit_seconds,
        session_label=f"item {item_number}",
        journal=context.journal,
        heartbeat_seconds=context.heartbeat_seconds,
        route=resolve_profile_for_labels(
            label_names=item_label_names(item=item),
            routing_table=context.routing_table,
        ),
    )
    return DaySessionOutcome(
        prompt_path=prompt_path,
        exit_code=exit_code,
        elapsed_seconds=elapsed_seconds,
        export_payload=export_payload,
    )


def work_reference(
    *,
    context: DayLoopContext,
    reference: ItemReference,
    authorized_logins: set[str],
    retried_references: dict[tuple[int, int], int],
) -> bool:
    """Work one pending reference; False means: parked for the next poll.

    With the ADR-0019 (draft) flag on, a reference whose session died
    of a provider-side failure is re-queued - capped at
    MAXIMUM_INFRASTRUCTURE_RETRIES per reference, the count recorded in
    ``retried_references`` - and the verdict names every attempt.
    """
    item_number = reference.item_number
    absent, item = fetch_referenced_item(
        repository_slug=context.repository_slug,
        item_number=item_number,
    )
    if absent:
        reason = "it does not exist (HTTP 404)"
        context.journal.record(
            line=f"Item {item_number}: skipped - {reason}",
            text=f"item {item_number}: {reason}",
        )
        post_control_comment(
            repository_slug=context.repository_slug,
            control_issue_number=context.control_issue_number,
            comment_text=render_skip_verdict(item_number=item_number, reason=reason),
        )
        return True
    if item is None:
        return False
    is_pull_request = "pull_request" in item
    if is_pull_request:
        pull_request = fetch_pull_request(
            repository_slug=context.repository_slug,
            pr_number=item_number,
        )
        if pull_request is None:
            return False
        item = pull_request
    skip_reason = item_skip_reason(
        repository_slug=context.repository_slug,
        item=item,
        is_pull_request=is_pull_request,
    )
    if skip_reason is not None:
        context.journal.record(
            line=f"Item {item_number}: skipped - {skip_reason}",
            text=f"item {item_number} skipped: {skip_reason}",
        )
        post_control_comment(
            repository_slug=context.repository_slug,
            control_issue_number=context.control_issue_number,
            comment_text=render_skip_verdict(item_number=item_number, reason=skip_reason),
        )
        return True
    if not claim_referenced_item(item_number=item_number, is_pull_request=is_pull_request):
        reason = f"the {CLAIM_LABEL_NAME} claim was refused"
        context.journal.record(
            line=f"Item {item_number}: skipped - {reason}",
            text=f"item {item_number}: {reason}",
        )
        post_control_comment(
            repository_slug=context.repository_slug,
            control_issue_number=context.control_issue_number,
            comment_text=render_skip_verdict(item_number=item_number, reason=reason),
        )
        return True
    print(f"\n=== Session on item {item_number} ===")
    session_started_at = datetime.now(UTC).isoformat()
    outcome = run_item_session(
        context=context,
        reference=reference,
        item=item,
        is_pull_request=is_pull_request,
        authorized_logins=authorized_logins,
    )
    export_directory = resolve_export_directory(prompt_path=outcome.prompt_path)
    attempts = [
        render_attempt_line(
            attempt_number=1,
            exit_code=outcome.exit_code,
            elapsed_seconds=outcome.elapsed_seconds,
            export_payload=outcome.export_payload,
            export_directory=export_directory,
        )
    ]
    reference_pair = (reference.comment_id, reference.item_number)
    retry_count = retried_references.get(reference_pair, 0)
    if (
        infrastructure_retry_enabled()
        and retry_count < MAXIMUM_INFRASTRUCTURE_RETRIES
        and is_infrastructure_failure(
            exit_code=outcome.exit_code, export_payload=outcome.export_payload
        )
    ):
        retried_references[reference_pair] = retry_count + 1
        next_attempt = retry_count + 2
        context.journal.record(
            line=(
                f"Item {item_number}: infrastructure failure on attempt {len(attempts)}"
                f" - re-queued (flag {INFRASTRUCTURE_RETRY_VARIABLE}=on, ADR-0019 draft)"
            ),
            text=(
                f"item {item_number}: attempt {len(attempts)} was an infrastructure failure"
                f" ({attempts[-1]}); retry {retry_count + 1} of at most"
                f" {MAXIMUM_INFRASTRUCTURE_RETRIES} per reference"
            ),
        )
        session_started_at = datetime.now(UTC).isoformat()
        outcome = run_item_session(
            context=context,
            reference=reference,
            item=item,
            is_pull_request=is_pull_request,
            authorized_logins=authorized_logins,
            attempt_number=next_attempt,
        )
        export_directory = resolve_export_directory(prompt_path=outcome.prompt_path)
        attempts.append(
            render_attempt_line(
                attempt_number=next_attempt,
                exit_code=outcome.exit_code,
                elapsed_seconds=outcome.elapsed_seconds,
                export_payload=outcome.export_payload,
                export_directory=export_directory,
            )
        )
    fresh_item = fetch_issue(
        repository_slug=context.repository_slug,
        issue_number=item_number,
    )
    stays_claimed = (
        fresh_item is not None
        and fresh_item.get("state") == "open"
        and item_has_claim_label(item=fresh_item)
    )
    cost_summary = (
        render_cost_summary(export_payload=outcome.export_payload)
        if outcome.export_payload is not None
        else f"no {SESSION_EXPORT_FILE_NAME} in {export_directory}"
    )
    context.journal.log(text=f"item {item_number}: cost: {cost_summary}")
    post_cost_comment(
        repository_slug=context.repository_slug,
        issue_number=item_number,
        comment_text=render_cost_comment(
            summary_text=cost_summary,
            export_directory=export_directory,
        ),
    )
    context.journal.record(
        line=(
            f"Item {item_number}: session exit {outcome.exit_code}"
            f" ({format_duration(seconds=outcome.elapsed_seconds)}),"
            f" cost: {cost_summary}"
        ),
        text=(
            f"item {item_number}: session exit {outcome.exit_code}"
            f" after {format_duration(seconds=outcome.elapsed_seconds)},"
            f" cost: {cost_summary}" + (f"; {'; '.join(attempts)}" if len(attempts) > 1 else "")
        ),
    )
    post_control_comment(
        repository_slug=context.repository_slug,
        control_issue_number=context.control_issue_number,
        comment_text=render_session_verdict(
            item_number=item_number,
            is_pull_request=is_pull_request,
            exit_code=outcome.exit_code,
            elapsed_seconds=outcome.elapsed_seconds,
            cost_summary=cost_summary,
            stays_claimed=stays_claimed,
            attempts=attempts if len(attempts) > 1 else None,
        ),
    )
    verify_escalation_evidence(
        repository_slug=context.repository_slug,
        item_number=item_number,
        session_started_at=session_started_at,
        session_label=f"item {item_number}",
        journal=context.journal,
    )
    print(
        f"Session exited {outcome.exit_code}"
        f" after {format_duration(seconds=outcome.elapsed_seconds)}."
    )
    return True


def work_pending_reference(
    *,
    context: DayLoopContext,
    reference: ItemReference,
    authorized_logins: set[str],
    consumed: set[tuple[int, int]],
    retried: dict[tuple[int, int], int],
    state_path: Path,
    retried_state_path: Path,
) -> bool:
    """Work one reference; when consumed, persist consumed and retried state."""
    worked = work_reference(
        context=context,
        reference=reference,
        authorized_logins=authorized_logins,
        retried_references=retried,
    )
    if not worked:
        return False
    save_consumed_references(state_path=state_path, consumed=consumed)
    if retried:
        save_retried_references(state_path=retried_state_path, retried=retried)
    return True


def register(subparsers: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    """Register the day subcommand: no option, the control issue is the input."""
    subparser = subparsers.add_parser(
        "day",
        help="Run the attended day loop: poll the day-control issue (ADR-0015).",
        description=(
            "Attended day loop: creates the"
            f" `{DAY_CONTROL_LABEL}` label and the day's control issue"
            " when the repository has none, re-resolves the control issue"
            " on every pass - recycling a stale-dated issue (ADR-0023)"
            f" - then polls it every {DAY_POLL_SECONDS_VARIABLE} seconds"
            " and runs one headless session per authorized item"
            " reference, posting every verdict back on the control"
            " issue (ADR-0015). Several control issues park the pass,"
            " fail closed. `stop` alone on one line, in an authorized"
            " comment, retires the polled control issue - the loop"
            " keeps running and opens a fresh issue on the next pass"
            " (ADR-0024). No option: the control issue is the"
            " directive, the session budgets come from the shared"
            " NIGHT_* settings. Setting"
            f" {DAY_ONCE_VARIABLE} runs one pass then exits (0: one"
            " reference worked, 1: nothing worked, 2: protocol failure) -"
            " the seam the instance pool composes on (gabarit/pool.py),"
            f" with {DAY_WATERLINE_VARIABLE} pinning the `stop` waterline."
        ),
    )
    subparser.set_defaults(runner=run)


def build_day_loop_context(
    *, repository_slug: str, control_issue_number: int, journal: NightJournal
) -> DayLoopContext:
    """Assemble the loop context: prompt directory plus the shared budgets."""
    return DayLoopContext(
        repository_slug=repository_slug,
        control_issue_number=control_issue_number,
        prompt_directory=REPOSITORY_ROOT
        / PROMPTS_DIRECTORY_NAME
        / time.strftime(RUN_DIRECTORY_FORMAT),
        prompt_template=load_day_prompt_template(),
        journal=journal,
        routing_table=load_routing_table(),
        maximum_session_turns=read_integer_setting(
            variable_name=NIGHT_MAX_TURNS_VARIABLE,
            default_value=DEFAULT_MAXIMUM_SESSION_TURNS,
        ),
        session_time_limit_seconds=read_integer_setting(
            variable_name=SESSION_TIME_LIMIT_VARIABLE,
            default_value=DEFAULT_SESSION_TIME_LIMIT_SECONDS,
        ),
        heartbeat_seconds=read_integer_setting(
            variable_name=NIGHT_HEARTBEAT_VARIABLE,
            default_value=DEFAULT_SESSION_HEARTBEAT_SECONDS,
        ),
    )


def announce_loop_start(*, repository_slug: str, journal: NightJournal) -> int:
    """Read the poll interval, print and log the loop start; returns the interval."""
    poll_seconds = read_integer_setting(
        variable_name=DAY_POLL_SECONDS_VARIABLE,
        default_value=DEFAULT_DAY_POLL_SECONDS,
    )
    print(
        f"Day loop started - polling every {poll_seconds} seconds;"
        " the control issue is re-resolved on every pass."
    )
    journal.log(
        text=(
            f"day loop started: repository={repository_slug}, poll={poll_seconds}s"
            " (the control issue is re-resolved on every pass, ADR-0024)"
        ),
    )
    return poll_seconds


def read_once_mode() -> bool:
    """Read ``DAY_ONCE``: the one-pass switch an external orchestrator sets."""
    return read_flag_setting(variable_name=DAY_ONCE_VARIABLE)


def read_waterline(*, fallback: str) -> str:
    """Read ``DAY_WATERLINE``: an ISO 8601 timestamp, or the fallback.

    An explicit waterline must parse as a timestamp: an orchestrator
    that passes garbage would silently widen or narrow the ``stop``
    window, so an invalid value fails closed.
    """
    raw_waterline = os.environ.get(DAY_WATERLINE_VARIABLE, "").strip()
    if not raw_waterline:
        return fallback
    try:
        datetime.fromisoformat(raw_waterline)
    except ValueError as error:
        print(
            f"Error: {DAY_WATERLINE_VARIABLE} must be an ISO 8601 timestamp"
            f" (got {raw_waterline!r}).",
            file=sys.stderr,
        )
        raise SystemExit(EXIT_CODE_PROTOCOL_FAILURE) from error
    return raw_waterline


def next_poll(
    *,
    context: DayLoopContext,
    once_mode: bool,
    poll_seconds: int,
) -> tuple[list[dict[str, object]], set[str]] | None:
    """Fetch one poll's inputs; parks on unreadable ones, None ends the loop."""
    while True:
        comments = fetch_item_comments(
            repository_slug=context.repository_slug,
            item_number=context.control_issue_number,
        )
        if comments is not None:
            break
        print("Warning: the control comments are unknown this poll - waiting.")
        if once_mode:
            print("Once mode: the pass ends here (DAY_ONCE).")
            return None
        time.sleep(poll_seconds)
    while True:
        authorized_logins = resolve_authorized_logins(repository_slug=context.repository_slug)
        if authorized_logins is not None:
            return comments, authorized_logins
        print("Warning: nobody verifiable this poll - the membership could not be listed; waiting.")
        if once_mode:
            print("Once mode: the pass ends here (DAY_ONCE).")
            return None
        time.sleep(poll_seconds)


def retire_control_issue(*, context: DayLoopContext, stop_author: str) -> None:
    """Retire the polled control issue on an authorized ``stop`` (ADR-0024).

    The loop does not end: the issue does. The closing comment
    states the fresh-issue contract and never uses the ``#N``
    syntax - a reference is a human act. A close that gh refuses
    leaves the stop on the issue: the next pass sees the command
    again and retries the retirement.
    """
    comment_text = (
        f"{VERDICT_HEADER}\n\nThe stop command of @{stop_author} retires this control"
        " issue (ADR-0024): the day loop keeps running and opens a fresh"
        " control issue on the next pass - re-queue anything still pending"
        " there."
    )
    completed_process = try_gh(
        arguments=[
            "issue",
            "close",
            str(context.control_issue_number),
            "--reason",
            "completed",
            "--comment",
            comment_text,
        ],
    )
    if completed_process.returncode != EXIT_CODE_SUCCESS:
        print(
            f"Warning: could not retire the control issue"
            f" {context.control_issue_number}: {completed_process.stderr.strip()}",
            file=sys.stderr,
        )
        print("The stop stays on the issue - the next pass retries the retirement.")
        return
    print(f"Stop command by @{stop_author} - the control issue is retired, the loop keeps running.")
    context.journal.record(
        line=f"Control issue {context.control_issue_number} retired by @{stop_author}.",
        text=(
            f"stop command by @{stop_author}; the control issue is retired,"
            " the loop keeps running (ADR-0024)"
        ),
    )


def handle_pending_reference(
    *,
    context: DayLoopContext,
    reference: ItemReference,
    authorized_logins: set[str],
    consumed: set[tuple[int, int]],
    retried: dict[tuple[int, int], int],
    state_path: Path,
    retried_state_path: Path,
) -> bool:
    """Work the next pending reference; un-consume it when parked."""
    consumed.add((reference.comment_id, reference.item_number))
    worked = work_pending_reference(
        context=context,
        reference=reference,
        authorized_logins=authorized_logins,
        consumed=consumed,
        retried=retried,
        state_path=state_path,
        retried_state_path=retried_state_path,
    )
    if not worked:
        consumed.discard((reference.comment_id, reference.item_number))
    return worked


def park_the_pass(*, once_mode: bool, poll_seconds: int) -> bool:
    """Wait out a parked pass; True ends the run (once mode), False polls again.

    A parked pass leaves nothing worked: the once mode ends the run
    there, the persistent loop waits one interval and re-resolves the
    control issue on the next pass (ADR-0024).
    """
    if once_mode:
        print("Once mode: the pass ends here (DAY_ONCE).")
        return True
    time.sleep(poll_seconds)
    return False


def next_reference_or_retire(
    *,
    context: DayLoopContext,
    comments: list[dict[str, object]],
    authorized_logins: set[str],
    loop_started_at: str,
    consumed: set[tuple[int, int]],
) -> ItemReference | None:
    """The next pending reference; a stop retires the issue and parks the pass."""
    stop_author = scan_stop_command(
        comments=comments,
        authorized_logins=authorized_logins,
        loop_started_at=loop_started_at,
    )
    if stop_author is not None:
        retire_control_issue(context=context, stop_author=stop_author)
        return None
    return next_pending_reference(
        references=scan_references(comments=comments, authorized_logins=authorized_logins),
        consumed=consumed,
    )


def run_poll_loop(
    *,
    context: DayLoopContext,
    consumed: set[tuple[int, int]],
    retried: dict[tuple[int, int], int],
    state_path: Path,
    retried_state_path: Path,
    once_mode: bool,
    poll_seconds: int,
    loop_started_at: str,
) -> int:
    """Poll the control issue until a kill; every pass re-resolves it (ADR-0024)."""
    references_worked = 0
    while True:
        refreshed = refresh_control_issue(context=context, poll_seconds=poll_seconds)
        if refreshed is None:
            if park_the_pass(once_mode=once_mode, poll_seconds=poll_seconds):
                break
            continue
        context = refreshed
        poll = next_poll(context=context, once_mode=once_mode, poll_seconds=poll_seconds)
        if poll is None:
            break
        comments, authorized_logins = poll
        reference = next_reference_or_retire(
            context=context,
            comments=comments,
            authorized_logins=authorized_logins,
            loop_started_at=loop_started_at,
            consumed=consumed,
        )
        if reference is None:
            if park_the_pass(once_mode=once_mode, poll_seconds=poll_seconds):
                break
            continue
        worked = handle_pending_reference(
            context=context,
            reference=reference,
            authorized_logins=authorized_logins,
            consumed=consumed,
            retried=retried,
            state_path=state_path,
            retried_state_path=retried_state_path,
        )
        references_worked += int(worked)
        if once_mode:
            break
        if not worked:
            time.sleep(poll_seconds)
    return references_worked


def run(*, arguments: argparse.Namespace) -> int:
    """Entry point: poll the control issue until ``stop`` or a kill."""
    del arguments  # The day loop takes no option, on purpose.
    once_mode = read_once_mode()
    if shutil.which(DEVELOPER_CLI_COMMAND) is None:
        print(
            f"Error: {DEVELOPER_CLI_COMMAND} is not on PATH - the attended"
            " loop needs a signed-in Vibe Code CLI (ADR-0015).",
            file=sys.stderr,
        )
        return EXIT_CODE_PROTOCOL_FAILURE
    repository_slug = resolve_repository_slug()
    journal = NightJournal(log_file=resolve_day_log_file_path())
    print(f"Verbose trace: {journal.log_file} (follow it with: tail -f {journal.log_file})")
    loop_started_at = read_waterline(fallback=datetime.now(UTC).isoformat())
    poll_seconds = announce_loop_start(repository_slug=repository_slug, journal=journal)
    if once_mode:
        print("Once mode: one pass, at most one reference, then exit (DAY_ONCE).")
        journal.log(text="once mode: one pass, at most one reference (DAY_ONCE)")
    while True:
        control_issue_number = resolve_open_control_issue(repository_slug=repository_slug)
        if control_issue_number is not None:
            break
        if once_mode:
            print("Once mode: the pass ends here (no control issue this pass).")
            return EXIT_CODE_CRITERIA_UNMET
        print("Warning: no control issue this pass - the loop parks and retries.")
        time.sleep(poll_seconds)
    print(f"Control issue: {control_issue_number} - polling every {poll_seconds} seconds.")
    context = build_day_loop_context(
        repository_slug=repository_slug,
        control_issue_number=control_issue_number,
        journal=journal,
    )
    context.prompt_directory.mkdir(parents=True, exist_ok=True)
    journal.log(text=f"session prompts: {context.prompt_directory}")
    state_path = REPOSITORY_ROOT / DAY_STATE_DIRECTORY_NAME / CONSUMED_STATE_FILE_NAME
    retried_state_path = REPOSITORY_ROOT / DAY_STATE_DIRECTORY_NAME / RETRIED_STATE_FILE_NAME
    consumed = load_consumed_references(state_path=state_path)
    retried = load_retried_references(state_path=retried_state_path)
    references_worked = run_poll_loop(
        context=context,
        consumed=consumed,
        retried=retried,
        state_path=state_path,
        retried_state_path=retried_state_path,
        once_mode=once_mode,
        poll_seconds=poll_seconds,
        loop_started_at=loop_started_at,
    )
    print(f"\n=== Day summary ({references_worked} reference(s) worked) ===")
    for result in journal.summary_lines:
        print(f"- {result}")
    journal.log(text=f"day loop finished: {references_worked} reference(s) worked")
    if once_mode and references_worked == 0:
        return EXIT_CODE_CRITERIA_UNMET
    return EXIT_CODE_SUCCESS
