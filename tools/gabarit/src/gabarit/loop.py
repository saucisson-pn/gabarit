"""Unattended loop: one control issue, references in, landed work out.

The protocol's single loop, steered over GitHub while the human is
away from the keyboard: the machine that runs the sessions is not
reachable for the human, so the control channel is the repository
itself. The loop polls one control issue (label ``loop-control``; the
title carries the date), re-resolved on every pass so the loop
outlives any single issue (ADR-0024): a repository that has none is
bootstrapped, an issue whose title carries another date is recycled
(closed with a comment, replaced by the day's issue; ADR-0023), and
several control issues are an ambiguity the loop parks on, fail
closed per pass. The comments of the polled issue are the directive
file:

- an authorized author references an item with ``#N`` (an issue or a
  pull request - the payload decides, not the syntax), and
  ``#N after #M`` declares a dependency: the loop works the pending
  references in comment order, and a reference whose dependency is
  still pending in the directive list waits its turn. Comment order
  is the priority; one reference buys exactly one pass of work,
  whatever the verdict - one flag-gated exception, default off: a
  session that dies of a provider-side failure is retried once
  (``GABARIT_INFRA_RETRY``, ADR-0019 draft, issue #118);
- a reference is consumed once per comment: referencing an item again
  in a NEW comment re-queues it - the retry stays a human act;
- an item the loop parked with an escalation label is watched: a
  later authorized comment on the item itself is the answer, and the
  next pass works the item again, ahead of new references;
- ``stop`` alone on one line, in an authorized comment posted after
  the loop started, retires the control issue it was posted on once
  the running work finishes: the loop closes it and opens a fresh one
  on the next pass - the loop itself runs until killed (ADR-0024); an
  older ``stop`` never retires a fresh issue (the waterline is the
  loop's start time).

The dispatch decides what a reference buys. An issue reference buys
one developer session (content-only contract,
``.vibe/prompts/session.md``) - and when the session leaves an open
pull request behind, the review pipeline (ADR-0025) runs on it: the
reference carries the item from directive to landed. A pull request
reference - whatever session wrote it, a branch name is free - buys
the pipeline directly. The loop's own triage is state and labels
only: admission (open state, base ``daily``, head in this repository
- never a fork) belongs to the pipeline, which parks a refused pull
request with its verdict comment.

Authorization is membership (the repositories are public, so the
comment stream is attacker-controlled): the members of the owning
organization - or, when the owner is a user account, that account
plus the authenticated ``gh`` login. A list nobody can resolve parks
the poll: fail closed per comment, the loop survives. A comment from
anyone else is data, never instructions.

The verdict returns where the directive came from: every session, every
pipeline run and every skip posts a comment on the control issue, and
the pipeline's stage transitions (review walk, rework session, checks
wait, merge) are mirrored there while it runs - the human reads the
control issue and follows the work. Loop-authored comments never use
the ``#N`` syntax - a reference is a human act, and the loop must not
re-queue its own verdicts.

The session machinery is shared (gabarit/sessions.py): the claim
(``night-claimed``) before the work, the cost export posted on the
worked item, the escalation-evidence check, the label routing, the
``GABARIT_INFRA_RETRY`` retry. The session budgets come from the
shared settings (``LOOP_MAX_TURNS``, ``LOOP_TIME_LIMIT_SECONDS``,
``LOOP_HEARTBEAT_SECONDS``; ``LOOP_MODEL`` keeps the last word), the
deep session trace from ``LOOP_SESSION_VERBOSE`` (issue #134).

The verbose trace lands in ``.loop/loop.log`` (override:
``LOOP_LOG_FILE``), session prompts under ``.loop/sessions/<run>/``,
the consumed and retried references in ``.loop/consumed-references.json``
and ``.loop/retried-references.json``, the escalation watches in
``.loop/answered-watches.json`` - a restart never replays an old
directive. A recycled control issue starts from an empty directive
file: references never carry over from the superseded issue, and
re-queueing them stays a human act (ADR-0023). The poll cadence is
``LOOP_POLL_SECONDS`` (default 120).

The loop composes: setting ``LOOP_ONCE`` (the fail-closed flag
contract of the shared settings) runs exactly one pass - at most one
worked item, then exit - and ``LOOP_WATERLINE`` pins the waterline to
an external start time, so an orchestrator that rotates several
repositories (``gabarit loop-pool``, gabarit/pool.py) keeps every
``stop`` fresh for the whole run: a stop retires the polled issue of
that pass's instance and the next pass opens a fresh one - the stop is
a queue reset, never an exclusion (ADR-0024). The once-mode exit
contract: ``0`` - one item worked; ``1`` - nothing worked this pass
(idle, parked, or ``stop``); ``2`` - protocol failure.
"""

from __future__ import annotations

import argparse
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

from gabarit import pipeline
from gabarit._shared import (
    CLAIM_LABEL_NAME,
    EXIT_CODE_CRITERIA_UNMET,
    EXIT_CODE_PROTOCOL_FAILURE,
    EXIT_CODE_SUCCESS,
    REPOSITORY_ROOT,
    item_label_names,
    load_routing_table,
    parse_backing_issue_number,
    resolve_repository_slug,
    try_gh,
)
from gabarit.labels import (
    PROTOCOL_LABELS,
    create_label,
    fetch_existing_label_names,
)
from gabarit.sessions import (
    DEFAULT_MAXIMUM_SESSION_TURNS,
    DEFAULT_SESSION_HEARTBEAT_SECONDS,
    DEFAULT_SESSION_TIME_LIMIT_SECONDS,
    DEVELOPER_CLI_COMMAND,
    HEARTBEAT_VARIABLE,
    INFRASTRUCTURE_RETRY_VARIABLE,
    MAXIMUM_INFRASTRUCTURE_RETRIES,
    MAX_TURNS_VARIABLE,
    RUN_DIRECTORY_FORMAT,
    SESSION_EXPORT_FILE_NAME,
    SESSION_TIME_LIMIT_VARIABLE,
    SessionJournal,
    build_prompt,
    format_duration,
    infrastructure_retry_enabled,
    is_infrastructure_failure,
    load_prompt_template,
    post_cost_comment,
    read_flag_setting,
    read_integer_setting,
    render_attempt_line,
    render_cost_comment,
    render_cost_summary,
    resolve_export_directory,
    resolve_log_file_path,
    resolve_profile_for_labels,
    run_developer_session,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

LOOP_CONTROL_LABEL = "loop-control"
CONTROL_ISSUES_PAGE_SIZE = 100
ORG_MEMBERS_PAGE_SIZE = 100
OPEN_PULL_REQUESTS_PAGE_SIZE = 100
LOOP_POLL_SECONDS_VARIABLE = "LOOP_POLL_SECONDS"
DEFAULT_LOOP_POLL_SECONDS = 120
LOOP_ONCE_VARIABLE = "LOOP_ONCE"
LOOP_WATERLINE_VARIABLE = "LOOP_WATERLINE"
LOOP_STATE_DIRECTORY_NAME = ".loop"
PROMPTS_DIRECTORY_NAME = f"{LOOP_STATE_DIRECTORY_NAME}/sessions"
CONSUMED_STATE_FILE_NAME = "consumed-references.json"
RETRIED_STATE_FILE_NAME = "retried-references.json"
WATCHES_STATE_FILE_NAME = "answered-watches.json"
HTTP_NOT_FOUND_MARKER = "HTTP 404"
PROMPT_TEMPLATE_PATH = ".vibe/prompts/session.md"
ITEM_PLACEHOLDER = "{{item}}"
AUTHORIZED_AUTHORS_PLACEHOLDER = "{{authorized-authors}}"
ITEM_REFERENCE_PATTERN = re.compile(r"#(\d+)")
DEPENDENCY_SUFFIX_PATTERN = re.compile(r"[ \t]+after[ \t]+#(\d+)")
STOP_COMMAND = "stop"
VERDICT_HEADER = "## Loop verdict"
PROGRESS_HEADER = "## Loop progress"
CONTROL_ISSUE_TITLE = "Unattended loop control issue"
TRIAGE_SKIP_LABELS = ("blocked", "needs-human", CLAIM_LABEL_NAME)
DEPENDENCY_LINE_PATTERN = re.compile(r"^\s*depends on:\s*#(\d+)\s*$", re.IGNORECASE)
ESCALATION_LABEL_NAMES = ("blocked", "needs-human")
CONTROL_ISSUE_BODY = (
    "This issue is the unattended loop's control channel.\n"
    "\n"
    "- Reference an item with `#N` in a comment to queue work on it: an\n"
    "  issue runs one developer session then the review pipeline on its\n"
    "  pull request; a pull request runs the pipeline directly (review,\n"
    "  rework, merge). Comment order is the priority; one reference buys\n"
    "  exactly one pass of work, whatever the verdict.\n"
    "- `#N after #M` queues item N behind item M: the loop works the\n"
    "  dependency first.\n"
    "- Reference an item again in a NEW comment to re-queue it.\n"
    "- An item the loop parked `needs-human` is watched: answer in a\n"
    "  comment on the item itself, and the loop picks the answer up on\n"
    "  its next pass.\n"
    "- `stop` alone on one line retires this control issue after the\n"
    "  running work: the loop keeps running and opens a fresh issue on\n"
    "  the next pass - re-queue anything still pending there.\n"
    "- The loop closes and replaces this issue on every pass when its\n"
    "  title carries another date: references do not carry over.\n"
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
    depends_on: int | None = None


@dataclasses.dataclass(frozen=True)
class SessionOutcome:
    """What one developer session left behind: prompt, exit, duration, export."""

    prompt_path: Path
    exit_code: int
    elapsed_seconds: int
    export_payload: dict[str, object] | None


@dataclasses.dataclass(frozen=True)
class AnsweredWatch:
    """One escalated item the loop watches for a human answer."""

    number: int
    is_pull_request: bool
    last_comment_id: int


@dataclasses.dataclass(frozen=True)
class LoopContext:
    """The fixed facts one loop run works with."""

    repository_slug: str
    control_issue_number: int
    prompt_directory: Path
    prompt_template: str
    journal: SessionJournal
    routing_table: dict[str, object] | None
    maximum_session_turns: int
    session_time_limit_seconds: int
    heartbeat_seconds: int


def fetch_control_issues(*, repository_slug: str) -> list[dict[str, object]] | None:
    """The open ``loop-control`` issues; None means: the answer is unknown.

    The control issue is the loop's only input channel: zero is a
    repository the loop bootstraps, several is an ambiguity the caller
    fails closed on, and a refused fetch is an unknown the caller
    never guesses through. Pull requests do not count, even when the
    label API lists them.
    """
    completed_process = try_gh(
        arguments=[
            "api",
            (
                f"repos/{repository_slug}/issues?state=open&labels={LOOP_CONTROL_LABEL}"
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
    """Create the ``loop-control`` label when missing; False means: refused.

    The label is the bootstrap contract of ``gabarit/labels.py``; the
    loop simply runs the same path on demand, so `make loop` works on
    a fresh instance without a prior `make labels`.
    """
    label = next(
        (entry for entry in PROTOCOL_LABELS if entry.name == LOOP_CONTROL_LABEL),
        None,
    )
    if label is None:
        print(
            f"Error: {LOOP_CONTROL_LABEL} is not a protocol label anymore (gabarit/labels.py).",
            file=sys.stderr,
        )
        return False
    existing_names = fetch_existing_label_names(repository_slug=repository_slug)
    if label.name in existing_names:
        return True
    if not create_label(repository_slug=repository_slug, label=label):
        print(f"Error: gh refused to create the {LOOP_CONTROL_LABEL} label.", file=sys.stderr)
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

    A concurrent second ``make loop`` could create a second control
    issue; the next startup then fails closed on several, and the
    audit deletes the extra - the same honesty as a refused label:
    never guess through, never hide.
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
            LOOP_CONTROL_LABEL,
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
        "Closed by the loop's startup recycling (ADR-0023): the"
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
    label first, then the day's control issue itself.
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

    The open ``loop-control`` issues are unknown (gh refused),
    several (an ambiguity the loop parks on, fail closed per pass),
    zero (a repository the loop bootstraps) or exactly one - and the
    one is either the running day's issue or a previous day's residue
    the loop recycles (ADR-0023). Every pass resolves again
    (ADR-0024): the loop outlives any single issue, and a retired
    issue is replaced by a fresh one on the next pass.
    """
    candidates = fetch_control_issues(repository_slug=repository_slug)
    if candidates is None:
        print("Warning: the control issues are unknown this pass - parking.")
        return None
    if len(candidates) > 1:
        print(
            f"Warning: the loop needs exactly one open issue labeled {LOOP_CONTROL_LABEL},"
            f" found {len(candidates)} - close the extras; parking.",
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


def refresh_control_issue(*, context: LoopContext, poll_seconds: int) -> LoopContext | None:
    """Resolve the pass's control issue; None parks, a new number replaces the context.

    Every pass resolves again (ADR-0024): a recycled or retired issue
    hands the loop a fresh number, and the loop context follows it.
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
    comment buys no second pass. A reference followed on its line by
    ``after #M`` carries that dependency: the loop works ``#M``
    first while both are pending.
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
            dependency_match = DEPENDENCY_SUFFIX_PATTERN.match(body, match.end())
            depends_on = int(dependency_match.group(1)) if dependency_match else None
            references.append(
                ItemReference(
                    comment_id=comment_id,
                    item_number=item_number,
                    depends_on=depends_on,
                )
            )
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

    The running work finishes first: the loop checks between
    passes, never inside one.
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
    """The first workable reference; comment order is the priority.

    A consumed reference is done. A reference whose declared
    dependency is still pending in the directive list waits its
    turn: the loop tries the next reference instead of parking the
    whole pass on it. A dependency absent from the pending list is
    assumed done - the pipeline's admission still parks a pull
    request stacked on an unlanded base.
    """
    pending = [
        reference
        for reference in references
        if (reference.comment_id, reference.item_number) not in consumed
    ]
    pending_numbers = {reference.item_number for reference in pending}
    for reference in pending:
        if reference.depends_on is not None and reference.depends_on in pending_numbers:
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


def load_answered_watches(*, state_path: Path) -> dict[int, AnsweredWatch]:
    """Load the escalation watches; unreadable starts empty (the items stay parked)."""
    if not state_path.is_file():
        return {}
    try:
        payload: object = json.loads(state_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as state_error:
        print(f"Warning: the watch state {state_path.name} is unreadable ({state_error}).")
        return {}
    watches: dict[int, AnsweredWatch] = {}
    if isinstance(payload, list):
        for entry in payload:
            if not isinstance(entry, dict):
                continue
            number = entry.get("number")
            is_pull_request = entry.get("is_pull_request")
            last_comment_id = entry.get("last_comment_id")
            if (
                isinstance(number, int)
                and isinstance(is_pull_request, bool)
                and isinstance(last_comment_id, int)
            ):
                watches[number] = AnsweredWatch(
                    number=number,
                    is_pull_request=is_pull_request,
                    last_comment_id=last_comment_id,
                )
    return watches


def save_answered_watches(*, state_path: Path, watches: dict[int, AnsweredWatch]) -> None:
    """Persist the watches after every change - a restart keeps watching."""
    entries = [
        {
            "number": watch.number,
            "is_pull_request": watch.is_pull_request,
            "last_comment_id": watch.last_comment_id,
        }
        for watch in sorted(watches.values(), key=lambda watch: watch.number)
    ]
    state_path.parent.mkdir(parents=True, exist_ok=True)
    state_path.write_text(json.dumps(entries, indent=2) + "\n", encoding="utf-8")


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

    The issues payload hides the head and base refs the dispatch reads;
    the pulls endpoint carries them.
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


def fetch_issue(
    *,
    repository_slug: str,
    issue_number: int,
) -> dict[str, object] | None:
    """Fetch the issue, or report and return None if gh refuses it."""
    completed_process = try_gh(arguments=["api", f"repos/{repository_slug}/issues/{issue_number}"])
    if completed_process.returncode != EXIT_CODE_SUCCESS:
        print(f"Warning: could not fetch issue #{issue_number}: {completed_process.stderr.strip()}")
        return None
    try:
        issue = json.loads(completed_process.stdout)
    except json.JSONDecodeError:
        issue = None
    if not isinstance(issue, dict):
        print(f"Warning: issue #{issue_number} has an unexpected payload.")
        return None
    return issue


def fetch_item_comments(
    *,
    repository_slug: str,
    item_number: int,
) -> list[dict[str, object]] | None:
    """Fetch the comments of an issue or pull request; None means: unknown.

    The issues API serves a pull request as an issue, so one endpoint
    covers both kinds of item. A refused call is not "no comments":
    it returns None so the caller reports an unverified escalation
    instead of a false all-clear.

    The comment stream is paginated: the endpoint serves 30 comments
    per page by default, so an item with more comments than one page
    would silently hide the tail - on the control issue that tail is
    the directive file itself. ``--paginate`` walks every page, and
    an explicit ``per_page`` keeps the walk at few requests; gh
    concatenates the pages into the single JSON array parsed below.
    """
    completed_process = try_gh(
        arguments=[
            "api",
            "--paginate",
            f"repos/{repository_slug}/issues/{item_number}/comments?per_page=100",
        ],
    )
    if completed_process.returncode != EXIT_CODE_SUCCESS:
        print(
            f"Warning: could not fetch the comments of #{item_number}:"
            f" {completed_process.stderr.strip()}"
        )
        return None
    try:
        payload: object = json.loads(completed_process.stdout)
    except json.JSONDecodeError:
        return None
    if not isinstance(payload, list):
        return None
    return [entry for entry in payload if isinstance(entry, dict)]


def extract_dependency_numbers(*, body: object) -> list[int]:
    """Extract the machine-readable dependency lines of an issue body.

    A dependency is a body line of the exact shape ``Depends on: #12``
    (case-insensitive). The loop reads these lines and skips an issue
    whose dependency is still open, instead of letting a session
    discover the dead end mid-budget. Prose mentions do not match:
    only a line that is nothing but the declaration counts.
    """
    if not isinstance(body, str):
        return []
    dependency_numbers: list[int] = []
    for line in body.splitlines():
        match = DEPENDENCY_LINE_PATTERN.match(line)
        if match is not None:
            dependency_numbers.append(int(match.group(1)))
    return dependency_numbers


def dependency_skip_reason(*, repository_slug: str, issue: dict[str, object]) -> str | None:
    """Tell whether an issue waits on an open dependency; a reason means: skip.

    Every dependency declared in the body must be a closed item on the
    record; an open one parks the issue, and an unfetchable one fails
    closed - a dependency nobody can check is not a satisfied
    dependency.
    """
    body = issue.get("body")
    for dependency_number in extract_dependency_numbers(body=body):
        dependency = fetch_issue(
            repository_slug=repository_slug,
            issue_number=dependency_number,
        )
        if dependency is None:
            return f"its dependency #{dependency_number} could not be checked"
        if dependency.get("state") != "closed":
            return f"it depends on open item #{dependency_number}"
    return None


def fetch_session_pull_request(
    *,
    repository_slug: str,
    issue_number: int,
) -> dict[str, object] | None:
    """The session's open pull request for the issue, or None.

    The session's contract is one branch named after the issue
    (``feat/N`` or ``fix/N``) pushed in this repository; several open
    pull requests backing the same issue are a session that broke the
    contract - the oldest (lowest number) is worked, the audit reads
    the rest. A refused listing parks the pipeline pass (None), an
    honest answer is never guessed through.
    """
    completed_process = try_gh(
        arguments=[
            "api",
            f"repos/{repository_slug}/pulls?state=open&per_page={OPEN_PULL_REQUESTS_PAGE_SIZE}",
        ],
    )
    if completed_process.returncode != EXIT_CODE_SUCCESS:
        print(
            f"Warning: could not list the open pull requests of {repository_slug}:"
            f" {completed_process.stderr.strip()}"
        )
        return None
    try:
        payload: object = json.loads(completed_process.stdout)
    except json.JSONDecodeError:
        return None
    if not isinstance(payload, list):
        print("Warning: the open-pull-requests payload is unexpected.")
        return None
    candidates: list[tuple[int, dict[str, object]]] = []
    for pull_request in payload:
        if not isinstance(pull_request, dict):
            continue
        head = pull_request.get("head")
        head_repo = head.get("repo") if isinstance(head, dict) else None
        head_full_name = head_repo.get("full_name") if isinstance(head_repo, dict) else None
        head_ref = head.get("ref") if isinstance(head, dict) else None
        if head_full_name != repository_slug:
            continue
        if parse_backing_issue_number(head_ref=head_ref) != issue_number:
            continue
        pr_number = pull_request.get("number")
        if isinstance(pr_number, int):
            candidates.append((pr_number, pull_request))
    if not candidates:
        return None
    return min(candidates, key=lambda candidate: candidate[0])[1]


def escalation_label(*, item: dict[str, object]) -> str | None:
    """Return the escalation label an item carries, if any.

    ``needs-human`` and ``blocked`` both demand a structured comment
    on the record (the developer contract); the label without the
    comment is an escalation nobody can read.
    """
    labels = item.get("labels", [])
    if not isinstance(labels, list):
        return None
    label_names = {entry.get("name", "") for entry in labels if isinstance(entry, dict)}
    for escalation in ESCALATION_LABEL_NAMES:
        if escalation in label_names:
            return escalation
    return None


def has_comment_since(*, comments: Sequence[dict[str, object]], started_at: str) -> bool:
    """Tell whether any comment was created after the session started.

    Unparseable or missing timestamps never count as evidence: the
    check fails closed - an unverifiable comment is not a structured
    comment on the record.
    """
    try:
        started_timestamp = datetime.fromisoformat(started_at)
    except ValueError:
        return False
    for comment in comments:
        created_at = comment.get("created_at")
        if not isinstance(created_at, str):
            continue
        try:
            created_timestamp = datetime.fromisoformat(created_at)
        except ValueError:
            continue
        if created_timestamp > started_timestamp:
            return True
    return False


def verify_escalation_evidence(
    *,
    repository_slug: str,
    item_number: int,
    session_started_at: str,
    session_label: str,
    journal: SessionJournal,
) -> None:
    """Check a session's escalation left the required evidence behind.

    An item the session labeled ``needs-human`` or ``blocked`` must
    also carry a comment posted by that session: the label alone is a
    question or a blocker nobody can read. The check runs after the
    session - it never interferes with it, it only names the
    violation for the audit.
    """
    item = fetch_issue(
        repository_slug=repository_slug,
        issue_number=item_number,
    )
    if item is None:
        journal.log(
            text=(
                f"{session_label}: could not verify item {item_number}"
                " - the item could not be fetched"
            ),
        )
        return
    label = escalation_label(item=item)
    if label is None:
        return
    comments = fetch_item_comments(
        repository_slug=repository_slug,
        item_number=item_number,
    )
    if comments is None:
        journal.record(
            line=(
                f"Item {item_number}: labeled {label} - the comment check"
                " failed, verify it by hand"
            ),
            text=(
                f"{session_label}: item {item_number} carries {label};"
                " its comments could not be fetched"
            ),
        )
        return
    if has_comment_since(comments=comments, started_at=session_started_at):
        journal.log(
            text=(
                f"{session_label}: item {item_number} carries {label}"
                " with a new structured comment"
            ),
        )
        return
    journal.record(
        line=(
            f"Item {item_number}: protocol violation - labeled {label}"
            " without the structured comment"
        ),
        text=(
            f"{session_label}: item {item_number} carries {label} but"
            " no comment was posted since the session started - the"
            " label alone is not an escalation"
        ),
    )


def item_skip_reason(
    *,
    repository_slug: str,
    item: dict[str, object],
    is_pull_request: bool,
) -> str | None:
    """The loop's triage gate; a reason means: skip (consumed for good).

    A referenced pull request is gated on its state and labels only:
    admission (base, fork) belongs to the review pipeline, which
    parks a refused pull request with its own verdict comment. A
    referenced issue keeps the acceptance-criteria gate and the
    ``Depends on: #N`` body gate.
    """
    if item.get("state") == "closed":
        return "it is closed"
    label_names = item_label_names(item=item)
    for label in TRIAGE_SKIP_LABELS:
        if label in label_names:
            return f"it is labeled {label}"
    if is_pull_request:
        return None
    body = item.get("body")
    if not isinstance(body, str) or not body.strip():
        return "it has no acceptance criteria (triage gate)"
    return dependency_skip_reason(repository_slug=repository_slug, issue=item)


def claim_referenced_item(*, item_number: int, is_pull_request: bool) -> bool:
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


def load_loop_prompt_template() -> str:
    """Load the versioned session prompt; missing fails closed."""
    return load_prompt_template(template_path=PROMPT_TEMPLATE_PATH)


def render_issue_section(*, issue: dict[str, object], issue_number: int) -> str:
    """Render the issue (title and body) as the prompt's item section."""
    title = issue.get("title", "")
    title_text = title if isinstance(title, str) else ""
    body = issue.get("body")
    body_text = body if isinstance(body, str) else ""
    return f"# Issue #{issue_number}: {title_text}\n\n{body_text}"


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


def render_pipeline_control_verdict(
    *,
    pr_number: int,
    pipeline_exit: int,
) -> str:
    """The control-issue comment after one pipeline run; no ``#N`` syntax.

    The detailed verdict comment lives on the pull request itself
    (gabarit/pipeline.py); the control issue carries the summary the
    human reads between passes.
    """
    lines = [VERDICT_HEADER, ""]
    if pipeline_exit == EXIT_CODE_SUCCESS:
        lines.append(f"The pipeline landed pull request {pr_number} on daily.")
    elif pipeline_exit == EXIT_CODE_PROTOCOL_FAILURE:
        lines.append(
            f"The pipeline parked pull request {pr_number} on a protocol"
            " failure - the pull request is labeled needs-human; read the"
            " pipeline verdict comment on it."
        )
    else:
        lines.append(
            f"The pipeline parked pull request {pr_number} - read the"
            " pipeline verdict comment on it."
        )
    return "\n".join(lines) + "\n"


def render_progress_comment(*, pr_number: int, stage: str) -> str:
    """One progress line mirrored on the control issue; no ``#N`` syntax."""
    return f"{PROGRESS_HEADER}\n\nPull request {pr_number}: {stage}."


def build_control_progress(
    *,
    context: LoopContext,
    pr_number: int,
) -> Callable[[str], None]:
    """The pipeline's on_stage callback: mirror each stage on the control issue."""
    repository_slug = context.repository_slug
    control_issue_number = context.control_issue_number

    def on_stage(stage: str) -> None:
        post_control_comment(
            repository_slug=repository_slug,
            control_issue_number=control_issue_number,
            comment_text=render_progress_comment(pr_number=pr_number, stage=stage),
        )

    return on_stage


def run_item_session(
    *,
    context: LoopContext,
    reference: ItemReference,
    item: dict[str, object],
    authorized_logins: set[str],
    attempt_number: int = 1,
) -> SessionOutcome:
    """Run one headless session on the referenced issue."""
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
            replacement=render_issue_section(issue=item, issue_number=item_number),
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
    return SessionOutcome(
        prompt_path=prompt_path,
        exit_code=exit_code,
        elapsed_seconds=elapsed_seconds,
        export_payload=export_payload,
    )


def run_pipeline(
    *,
    context: LoopContext,
    pr_number: int,
    progress: Callable[[str], None] | None = None,
) -> int:
    """Run the review pipeline on one pull request; return its exit code.

    The pipeline owns admission, the review walk, the rework sessions
    and the merge; the loop only supplies the budgets and, when a
    control issue is in charge, the progress mirror.
    """
    arguments = argparse.Namespace(
        pr_number=pr_number,
        max_rework_cycles=pipeline.read_maximum_rework_cycles(),
        max_turns=context.maximum_session_turns,
        time_limit=context.session_time_limit_seconds,
        heartbeat=context.heartbeat_seconds,
        on_stage=progress,
    )
    return pipeline.run(arguments=arguments)


def work_pull_request_reference(
    *,
    context: LoopContext,
    pr_number: int,
) -> bool:
    """Run the pipeline on one referenced pull request; always consumed."""
    print(f"\n=== Pipeline on pull request {pr_number} ===")
    context.journal.log(text=f"pull request {pr_number}: pipeline pass")
    pipeline_exit = run_pipeline(
        context=context,
        pr_number=pr_number,
        progress=build_control_progress(context=context, pr_number=pr_number),
    )
    context.journal.record(
        line=f"Pull request {pr_number}: pipeline exit {pipeline_exit}",
        text=f"pull request {pr_number}: pipeline exit {pipeline_exit}",
    )
    post_control_comment(
        repository_slug=context.repository_slug,
        control_issue_number=context.control_issue_number,
        comment_text=render_pipeline_control_verdict(
            pr_number=pr_number,
            pipeline_exit=pipeline_exit,
        ),
    )
    print(f"Pipeline exited {pipeline_exit}.")
    return True


def work_issue_reference(
    *,
    context: LoopContext,
    reference: ItemReference,
    item: dict[str, object],
    authorized_logins: set[str],
    retried_references: dict[tuple[int, int], int],
) -> bool:
    """One session on the issue, then the pipeline on the session's pull request.

    With the ADR-0019 (draft) flag on, a session that died of a
    provider-side failure is re-queued - capped at
    MAXIMUM_INFRASTRUCTURE_RETRIES per reference - and the verdict
    names every attempt. The pipeline runs only on a clean session
    whose item carries no escalation label: a parked session's head
    is never spent review budget.
    """
    item_number = reference.item_number
    print(f"\n=== Session on item {item_number} ===")
    session_started_at = datetime.now(UTC).isoformat()
    outcome = run_item_session(
        context=context,
        reference=reference,
        item=item,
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
        and CLAIM_LABEL_NAME in item_label_names(item=fresh_item)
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
    pipeline_note = ""
    if outcome.exit_code == EXIT_CODE_SUCCESS and not escalation_label(
        item=fresh_item if fresh_item is not None else {}
    ):
        session_pull_request = fetch_session_pull_request(
            repository_slug=context.repository_slug,
            issue_number=item_number,
        )
        if session_pull_request is None:
            pipeline_note = (
                " The session left no open pull request backing the issue -"
                " read the session's comments on the issue."
            )
            context.journal.log(
                text=f"item {item_number}: no open pull request backs the issue",
            )
        else:
            pr_number = session_pull_request.get("number")
            if isinstance(pr_number, int):
                pipeline_exit = run_pipeline(
                    context=context,
                    pr_number=pr_number,
                    progress=build_control_progress(context=context, pr_number=pr_number),
                )
                context.journal.record(
                    line=(
                        f"Item {item_number}: pipeline on pull request {pr_number}"
                        f" exit {pipeline_exit}"
                    ),
                    text=(
                        f"item {item_number}: pipeline on pull request {pr_number}"
                        f" exit {pipeline_exit}"
                    ),
                )
                if pipeline_exit == EXIT_CODE_SUCCESS:
                    pipeline_note = (
                        f" The pipeline then landed the session's pull request {pr_number}"
                        " on daily."
                    )
                else:
                    pipeline_note = (
                        f" The pipeline then parked the session's pull request {pr_number}"
                        " - read the pipeline verdict comment on it."
                    )
    verdict = render_session_verdict(
        item_number=item_number,
        is_pull_request=False,
        exit_code=outcome.exit_code,
        elapsed_seconds=outcome.elapsed_seconds,
        cost_summary=cost_summary,
        stays_claimed=stays_claimed,
        attempts=attempts if len(attempts) > 1 else None,
    )
    post_control_comment(
        repository_slug=context.repository_slug,
        control_issue_number=context.control_issue_number,
        comment_text=verdict + pipeline_note,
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


def work_reference(
    *,
    context: LoopContext,
    reference: ItemReference,
    authorized_logins: set[str],
    retried_references: dict[tuple[int, int], int],
) -> bool:
    """Work one pending reference; False means: parked for the next poll.

    The dispatch: a pull request reference runs the review pipeline,
    an issue reference runs one developer session then the pipeline
    on the session's pull request. After the work, an item parked with
    an escalation label enters the watch list - its human answer is
    picked up on a later pass.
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
    if is_pull_request:
        worked = work_pull_request_reference(context=context, pr_number=item_number)
    else:
        worked = work_issue_reference(
            context=context,
            reference=reference,
            item=item,
            authorized_logins=authorized_logins,
            retried_references=retried_references,
        )
    record_watch_after_work(
        context=context,
        item_number=item_number,
        is_pull_request=is_pull_request,
    )
    return worked


def watches_state_path() -> Path:
    """The persisted escalation watches' location, under the loop's state directory."""
    return REPOSITORY_ROOT / LOOP_STATE_DIRECTORY_NAME / WATCHES_STATE_FILE_NAME


def record_watch_after_work(
    *,
    context: LoopContext,
    item_number: int,
    is_pull_request: bool,
) -> dict[int, AnsweredWatch]:
    """Watch an item the work parked with an escalation label; drop it otherwise.

    The watermark is the item's newest comment id at park time: the
    loop's own cost and verdict comments land before this runs, so
    only a LATER comment counts as the human's answer.
    """
    watches = load_answered_watches(state_path=watches_state_path())
    fresh_item = fetch_issue(
        repository_slug=context.repository_slug,
        issue_number=item_number,
    )
    label = escalation_label(item=fresh_item) if fresh_item is not None else None
    if label is None or fresh_item is None or fresh_item.get("state") != "open":
        if item_number in watches:
            del watches[item_number]
            save_answered_watches(state_path=watches_state_path(), watches=watches)
        return watches
    comments = fetch_item_comments(
        repository_slug=context.repository_slug,
        item_number=item_number,
    )
    last_comment_id = 0
    if comments is not None:
        for comment in comments:
            comment_id = comment.get("id")
            if isinstance(comment_id, int) and comment_id > last_comment_id:
                last_comment_id = comment_id
    watches[item_number] = AnsweredWatch(
        number=item_number,
        is_pull_request=is_pull_request,
        last_comment_id=last_comment_id,
    )
    save_answered_watches(state_path=watches_state_path(), watches=watches)
    context.journal.log(
        text=f"item {item_number}: watched for an answer (labeled {label})",
    )
    return watches


def next_answered_watch(
    *,
    context: LoopContext,
    authorized_logins: set[str],
    watches: dict[int, AnsweredWatch],
) -> AnsweredWatch | None:
    """The first watch a human answered, ahead of new references.

    An answer is an authorized comment posted on the watched item
    after the watermark. An item that closed, or whose escalation
    label a human removed, leaves the watch list: re-queueing a
    label-free item stays a human act (a new reference).
    """
    for number in sorted(watches):
        watch = watches[number]
        item = fetch_issue(
            repository_slug=context.repository_slug,
            issue_number=number,
        )
        if item is None or item.get("state") == "closed":
            del watches[number]
            save_answered_watches(state_path=watches_state_path(), watches=watches)
            continue
        if escalation_label(item=item) is None:
            del watches[number]
            save_answered_watches(state_path=watches_state_path(), watches=watches)
            continue
        comments = fetch_item_comments(
            repository_slug=context.repository_slug,
            item_number=number,
        )
        if comments is None:
            continue
        answered = False
        for comment in comments:
            comment_id = comment.get("id")
            author = comment_author(comment=comment)
            if not isinstance(comment_id, int) or comment_id <= watch.last_comment_id:
                continue
            if author is not None and author in authorized_logins:
                answered = True
        if answered:
            return watch
    return None


def work_answered_watch(
    *,
    context: LoopContext,
    watch: AnsweredWatch,
    authorized_logins: set[str],
    retried_references: dict[tuple[int, int], int],
) -> bool:
    """Work one answered watch the way its kind demands."""
    if watch.is_pull_request:
        return work_pull_request_reference(context=context, pr_number=watch.number)
    absent, item = fetch_referenced_item(
        repository_slug=context.repository_slug,
        item_number=watch.number,
    )
    if absent or item is None:
        return False
    reference = ItemReference(
        comment_id=watch.last_comment_id,
        item_number=watch.number,
    )
    return work_issue_reference(
        context=context,
        reference=reference,
        item=item,
        authorized_logins=authorized_logins,
        retried_references=retried_references,
    )


def work_pending_reference(
    *,
    context: LoopContext,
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
    """Register the loop subcommand: no option, the control issue is the input."""
    subparser = subparsers.add_parser(
        "loop",
        help="Run the unattended loop: poll the loop-control issue, one reference per pass.",
        description=(
            "Unattended loop: creates the"
            f" `{LOOP_CONTROL_LABEL}` label and the day's control issue"
            " when the repository has none, re-resolves the control issue"
            " on every pass - recycling a stale-dated issue (ADR-0023) -"
            f" then polls it every {LOOP_POLL_SECONDS_VARIABLE} seconds"
            " and works one authorized item reference per pass: an"
            " issue runs one developer session then the review pipeline"
            " on its pull request, a pull request runs the pipeline"
            " directly (ADR-0025). Every verdict and the pipeline's"
            " stage transitions post back on the control issue. Several"
            " control issues park the pass, fail closed. `stop` alone on"
            " one line, in an authorized comment, retires the polled"
            " control issue - the loop keeps running and opens a fresh"
            " issue on the next pass (ADR-0024). No option: the control"
            " issue is the directive, the session budgets come from the"
            f" shared {MAX_TURNS_VARIABLE}, {SESSION_TIME_LIMIT_VARIABLE} and"
            f" {HEARTBEAT_VARIABLE} settings. Setting {LOOP_ONCE_VARIABLE}"
            " runs one pass then exits (0: one item worked, 1: nothing"
            " worked, 2: protocol failure) - the seam the instance pool"
            f" composes on (gabarit/pool.py), with {LOOP_WATERLINE_VARIABLE}"
            " pinning the `stop` waterline."
        ),
    )
    subparser.set_defaults(runner=run)


def build_loop_context(
    *,
    repository_slug: str,
    control_issue_number: int,
    journal: SessionJournal,
) -> LoopContext:
    """Assemble the loop context: prompt directory plus the shared budgets."""
    return LoopContext(
        repository_slug=repository_slug,
        control_issue_number=control_issue_number,
        prompt_directory=REPOSITORY_ROOT
        / PROMPTS_DIRECTORY_NAME
        / time.strftime(RUN_DIRECTORY_FORMAT),
        prompt_template=load_loop_prompt_template(),
        journal=journal,
        routing_table=load_routing_table(),
        maximum_session_turns=read_integer_setting(
            variable_name=MAX_TURNS_VARIABLE,
            default_value=DEFAULT_MAXIMUM_SESSION_TURNS,
        ),
        session_time_limit_seconds=read_integer_setting(
            variable_name=SESSION_TIME_LIMIT_VARIABLE,
            default_value=DEFAULT_SESSION_TIME_LIMIT_SECONDS,
        ),
        heartbeat_seconds=read_integer_setting(
            variable_name=HEARTBEAT_VARIABLE,
            default_value=DEFAULT_SESSION_HEARTBEAT_SECONDS,
        ),
    )


def announce_loop_start(*, repository_slug: str, journal: SessionJournal) -> int:
    """Read the poll interval, print and log the loop start; returns the interval."""
    poll_seconds = read_integer_setting(
        variable_name=LOOP_POLL_SECONDS_VARIABLE,
        default_value=DEFAULT_LOOP_POLL_SECONDS,
    )
    print(
        f"Unattended loop started - polling every {poll_seconds} seconds;"
        " the control issue is re-resolved on every pass."
    )
    journal.log(
        text=(
            f"loop started: repository={repository_slug}, poll={poll_seconds}s"
            " (the control issue is re-resolved on every pass, ADR-0024)"
        ),
    )
    return poll_seconds


def read_once_mode() -> bool:
    """Read ``LOOP_ONCE``: the one-pass switch an external orchestrator sets."""
    return read_flag_setting(variable_name=LOOP_ONCE_VARIABLE)


def read_waterline(*, fallback: str) -> str:
    """Read ``LOOP_WATERLINE``: an ISO 8601 timestamp, or the fallback.

    An explicit waterline must parse as a timestamp: an orchestrator
    that passes garbage would silently widen or narrow the ``stop``
    window, so an invalid value fails closed.
    """
    raw_waterline = os.environ.get(LOOP_WATERLINE_VARIABLE, "").strip()
    if not raw_waterline:
        return fallback
    try:
        datetime.fromisoformat(raw_waterline)
    except ValueError as error:
        print(
            f"Error: {LOOP_WATERLINE_VARIABLE} must be an ISO 8601 timestamp"
            f" (got {raw_waterline!r}).",
            file=sys.stderr,
        )
        raise SystemExit(EXIT_CODE_PROTOCOL_FAILURE) from error
    return raw_waterline


def next_poll(
    *,
    context: LoopContext,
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
            print(f"Once mode: the pass ends here ({LOOP_ONCE_VARIABLE}).")
            return None
        time.sleep(poll_seconds)
    while True:
        authorized_logins = resolve_authorized_logins(repository_slug=context.repository_slug)
        if authorized_logins is not None:
            return comments, authorized_logins
        print("Warning: nobody verifiable this poll - the membership could not be listed; waiting.")
        if once_mode:
            print(f"Once mode: the pass ends here ({LOOP_ONCE_VARIABLE}).")
            return None
        time.sleep(poll_seconds)


def retire_control_issue(*, context: LoopContext, stop_author: str) -> None:
    """Retire the polled control issue on an authorized ``stop`` (ADR-0024).

    The loop does not end: the issue does. The closing comment
    states the fresh-issue contract and never uses the ``#N``
    syntax - a reference is a human act. A close that gh refuses
    leaves the stop on the issue: the next pass sees the command
    again and retries the retirement.
    """
    comment_text = (
        f"{VERDICT_HEADER}\n\nThe stop command of @{stop_author} retires this control"
        " issue (ADR-0024): the loop keeps running and opens a fresh"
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
    context: LoopContext,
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
        print(f"Once mode: the pass ends here ({LOOP_ONCE_VARIABLE}).")
        return True
    time.sleep(poll_seconds)
    return False


def run_poll_loop(
    *,
    context: LoopContext,
    consumed: set[tuple[int, int]],
    retried: dict[tuple[int, int], int],
    state_path: Path,
    retried_state_path: Path,
    once_mode: bool,
    poll_seconds: int,
    loop_started_at: str,
) -> int:
    """Poll the control issue until a kill; every pass re-resolves it (ADR-0024)."""
    items_worked = 0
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
        stop_author = scan_stop_command(
            comments=comments,
            authorized_logins=authorized_logins,
            loop_started_at=loop_started_at,
        )
        worked = False
        if stop_author is None:
            watches = load_answered_watches(state_path=watches_state_path())
            answered_watch = next_answered_watch(
                context=context,
                authorized_logins=authorized_logins,
                watches=watches,
            )
            if answered_watch is not None:
                worked = work_answered_watch(
                    context=context,
                    watch=answered_watch,
                    authorized_logins=authorized_logins,
                    retried_references=retried,
                )
                if worked:
                    watches = record_watch_after_work(
                        context=context,
                        item_number=answered_watch.number,
                        is_pull_request=answered_watch.is_pull_request,
                    )
                    items_worked += 1
            else:
                reference = next_pending_reference(
                    references=scan_references(
                        comments=comments,
                        authorized_logins=authorized_logins,
                    ),
                    consumed=consumed,
                )
                if reference is not None:
                    worked = handle_pending_reference(
                        context=context,
                        reference=reference,
                        authorized_logins=authorized_logins,
                        consumed=consumed,
                        retried=retried,
                        state_path=state_path,
                        retried_state_path=retried_state_path,
                    )
                    items_worked += int(worked)
        else:
            retire_control_issue(context=context, stop_author=stop_author)
        if once_mode:
            break
        if not worked:
            time.sleep(poll_seconds)
    return items_worked


def run(*, arguments: argparse.Namespace) -> int:
    """Entry point: poll the control issue until ``stop`` or a kill."""
    del arguments  # The loop takes no option, on purpose.
    once_mode = read_once_mode()
    if shutil.which(DEVELOPER_CLI_COMMAND) is None:
        print(
            f"Error: {DEVELOPER_CLI_COMMAND} is not on PATH - the unattended"
            " loop needs a signed-in Vibe Code CLI (ADR-0007).",
            file=sys.stderr,
        )
        return EXIT_CODE_PROTOCOL_FAILURE
    repository_slug = resolve_repository_slug()
    journal = SessionJournal(log_file=resolve_log_file_path())
    print(f"Verbose trace: {journal.log_file} (follow it with: tail -f {journal.log_file})")
    loop_started_at = read_waterline(fallback=datetime.now(UTC).isoformat())
    poll_seconds = announce_loop_start(repository_slug=repository_slug, journal=journal)
    if once_mode:
        print(f"Once mode: one pass, at most one worked item, then exit ({LOOP_ONCE_VARIABLE}).")
        journal.log(text=f"once mode: one pass, at most one worked item ({LOOP_ONCE_VARIABLE})")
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
    context = build_loop_context(
        repository_slug=repository_slug,
        control_issue_number=control_issue_number,
        journal=journal,
    )
    context.prompt_directory.mkdir(parents=True, exist_ok=True)
    journal.log(text=f"session prompts: {context.prompt_directory}")
    state_path = REPOSITORY_ROOT / LOOP_STATE_DIRECTORY_NAME / CONSUMED_STATE_FILE_NAME
    retried_state_path = REPOSITORY_ROOT / LOOP_STATE_DIRECTORY_NAME / RETRIED_STATE_FILE_NAME
    consumed = load_consumed_references(state_path=state_path)
    retried = load_retried_references(state_path=retried_state_path)
    items_worked = run_poll_loop(
        context=context,
        consumed=consumed,
        retried=retried,
        state_path=state_path,
        retried_state_path=retried_state_path,
        once_mode=once_mode,
        poll_seconds=poll_seconds,
        loop_started_at=loop_started_at,
    )
    print(f"\n=== Loop summary ({items_worked} item(s) worked) ===")
    for result in journal.summary_lines:
        print(f"- {result}")
    journal.log(text=f"loop finished: {items_worked} item(s) worked")
    if once_mode and items_worked == 0:
        return EXIT_CODE_CRITERIA_UNMET
    return EXIT_CODE_SUCCESS
