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

import json
import re
import sys

from scripts._shared import (
    EXIT_CODE_SUCCESS,
    try_gh,
)
from scripts.labels import (
    PROTOCOL_LABELS,
    create_label,
    fetch_existing_label_names,
)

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
