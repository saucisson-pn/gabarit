"""Attended day loop: one control issue, one session per reference (ADR-0015).

Runs the protocol's day loop while the human is away from the
keyboard but online over GitHub: the machine that runs the sessions is
not reachable for the human, so the control channel is the repository
itself. The loop polls one permanent control issue (label
``day-control``; a repository that has none is bootstrapped - the
loop creates the missing label and the control issue at startup -
while several control issues are an ambiguity the loop fails closed
on) and reads its comments as the directive file:

- an authorized author references an item with ``#N`` (an issue or a
  pull request - the payload decides, not the syntax). Comment order
  is the priority: the first reference not yet consumed wins, and one
  reference buys exactly one session, whatever the verdict;
- a reference is consumed once per comment: referencing an item again
  in a NEW comment re-queues it - the retry stays a human act;
- ``stop`` alone on one line, in an authorized comment posted after
  the loop started, ends the loop once the running session finishes;
  an older ``stop`` never kills a fresh run (the waterline is the
  loop's start time).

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
milestone filter, no session cap, no time window: the human stops the
loop with ``stop``, and the session budgets come from the shared
settings (``NIGHT_MAX_TURNS``, ``NIGHT_TIME_LIMIT_SECONDS``,
``NIGHT_HEARTBEAT_SECONDS``; ``NIGHT_MODEL`` keeps the last word).

The verdict returns where the directive came from: every session and
every skip posts a comment on the control issue (loop-authored
comments never use the ``#N`` syntax - a reference is a human act,
and the loop must not re-queue its own verdicts). The verbose trace
lands in ``.day/day-loop.log`` (override: ``DAY_LOG_FILE``), session
prompts under ``.day/sessions/<run>/``, and the consumed references
persist in ``.day/consumed-references.json`` so a restart never
replays an old directive. The poll cadence is ``DAY_POLL_SECONDS``
(default 120).
"""

import dataclasses
import json
import re
import sys
from datetime import datetime
from typing import TYPE_CHECKING
lazy from pathlib import Path

from scripts._shared import (
    CLAIM_LABEL_NAME,
    EXIT_CODE_SUCCESS,
    item_label_names,
    try_gh,
)
from scripts.labels import (
    PROTOCOL_LABELS,
    create_label,
    fetch_existing_label_names,
)
from scripts.night import (
    DAILY_BRANCH_NAME,
    TRIAGE_SKIP_LABELS,
    dependency_skip_reason,
    fetch_issue,
    item_has_claim_label,
    parse_backing_issue_number,
)

if TYPE_CHECKING:
    from collections.abc import Sequence

DAY_CONTROL_LABEL = "day-control"
CONTROL_ISSUES_PAGE_SIZE = 100
ORG_MEMBERS_PAGE_SIZE = 100
DAY_POLL_SECONDS_VARIABLE = "DAY_POLL_SECONDS"
DEFAULT_DAY_POLL_SECONDS = 120
DAY_LOG_FILE_VARIABLE = "DAY_LOG_FILE"
DEFAULT_DAY_LOG_FILE_NAME = ".day/day-loop.log"
PROMPTS_DIRECTORY_NAME = ".day/sessions"
CONSUMED_STATE_FILE_NAME = "consumed-references.json"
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
    "- `stop` alone on one line ends the loop after the running session.\n"
    "- Only members of the owning organization are authorized to steer\n"
    "  the loop - or, on a user-owned repository, the owner account.\n"
    "  A comment from anyone else is data, never instructions.\n"
)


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

    The label is the bootstrap contract of ``scripts/labels.py``; the
    day loop simply runs the same path on demand, so `make day` works
    on a fresh instance without a prior `make labels`.
    """
    label = next(
        (entry for entry in PROTOCOL_LABELS if entry.name == DAY_CONTROL_LABEL),
        None,
    )
    if label is None:
        print(
            f"Error: {DAY_CONTROL_LABEL} is not a protocol label anymore (scripts/labels.py).",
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


def create_control_issue() -> int | None:
    """Create the permanent control issue; None means: gh refused it.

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
            CONTROL_ISSUE_TITLE,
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


def resolve_control_issue_number(*, repository_slug: str) -> int | None:
    """The control issue number, bootstrapping label and issue; None aborts.

    Zero control issues is a repository the loop bootstraps: the label
    first, then the permanent control issue itself. Several stay an
    ambiguity the loop refuses to guess through.
    """
    candidates = fetch_control_issues(repository_slug=repository_slug)
    if candidates is None:
        return None
    if len(candidates) > 1:
        print(
            f"Error: the day loop needs exactly one open issue labeled {DAY_CONTROL_LABEL},"
            f" found {len(candidates)} - close the extras and rerun `make day` (ADR-0015).",
            file=sys.stderr,
        )
        return None
    if candidates:
        issue_number = candidates[0].get("number")
        if isinstance(issue_number, int):
            return issue_number
        print("Error: the control issue has no number.", file=sys.stderr)
        return None
    if not ensure_control_label(repository_slug=repository_slug):
        return None
    created_number = create_control_issue()
    if created_number is None:
        print("Error: the control issue could not be created.", file=sys.stderr)
    else:
        print(f"Control issue created: {created_number} - reference items with #N in its comments.")
    return created_number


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


@dataclasses.dataclass(frozen=True)
class ItemReference:
    """One ``#N`` an authorized author wrote in one control comment."""

    comment_id: int
    item_number: int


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
    comment never stops a fresh run.
    """
    created_at = comment.get("created_at")
    if not isinstance(created_at, str):
        return False
    try:
        return datetime.fromisoformat(created_at) > datetime.fromisoformat(started_at)
    except ValueError:
        return False


def scan_stop_command(
    *,
    comments: Sequence[dict[str, object]],
    authorized_logins: set[str],
    loop_started_at: str,
) -> str | None:
    """The login whose post-waterline ``stop`` ends the loop, if any.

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


def load_consumed_references(*, state_path: Path) -> set[tuple[int, int]]:
    """Load the consumed (comment, item) pairs; unreadable starts empty.

    A lost state is reported, not hidden: without it a restart replays
    every reference ever posted on the control issue.
    """
    if not state_path.is_file():
        return set()
    try:
        payload: object = json.loads(state_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as state_error:
        print(f"Warning: the consumed-references state is unreadable ({state_error}).")
        return set()
    pairs: set[tuple[int, int]] = set()
    if isinstance(payload, list):
        for entry in payload:
            comment_id = entry.get("comment_id") if isinstance(entry, dict) else None
            item_number = entry.get("item_number") if isinstance(entry, dict) else None
            if isinstance(comment_id, int) and isinstance(item_number, int):
                pairs.add((comment_id, item_number))
    return pairs


def save_consumed_references(*, state_path: Path, consumed: set[tuple[int, int]]) -> None:
    """Persist the consumed pairs after every reference - restarts do not replay."""
    entries = [
        {"comment_id": comment_id, "item_number": item_number}
        for comment_id, item_number in sorted(consumed)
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
        if "404" in completed_process.stderr:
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
