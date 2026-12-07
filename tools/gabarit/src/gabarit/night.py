"""Unattended day loop: one issue, one fresh headless session (ADR-0007).

Runs the protocol's day loop overnight. The directive comes in two
flavors:

- explicit: ``make night ISSUES="12,13,14"`` - the human wrote the
  issue list before leaving, and the loop runs one headless session
  per issue, in order;
- auto-discovered: ``make night`` with no ISSUES - the loop derives
  the worklist from the repository itself (open issues, triage gate,
  minus the ``night-claimed`` label), and each session **picks one
  item and claims it first** (a ``gh`` label edit, ADR-0007). The
  claim is the concurrency guard: two sessions never
  work the same item, and a failed attempt stays claimed for the
  morning audit.

In both modes the process boundary IS the context reset of the
interactive flow (orchestration 3): no issue inherits the previous
one's residue, and a session that dies at 3 a.m. costs one issue, not
the night. The loop re-derives the worklist before every session and
stops when no unclaimed item remains, when the session budget is
spent, or when a session claims nothing - the night never spins on
one stuck item.

Nobody answers approvals while this runs: sessions get the project's
runtime profile (``.vibe/``, ADR-0006), allowlisted commands run, and
a denied call is a stop signal the session escalates honestly - never
an obstacle to route around.

Model routing (ADR-0014) is data in ``.vibe/routing.toml``: hard
labels force the core profile, mechanical labels select the cheap
profile, everything else routes balanced; ``NIGHT_MODEL`` keeps the
last word on the model. A missing or unreadable table warns once and
disables routing for the run - fail-open on an optimization, never on
the protocol.

The loop itself is honest glue: it fetches the issues and the
recoverable pull requests, applies the triage gate, renders the
versioned prompt, runs the session, records the exit code, and moves
on. With ``GABARIT_INFRA_RETRY`` on (ADR-0019 draft, default off), an
explicit-directive issue whose session died of a provider-side failure
is re-queued once per run, and the verdict names every attempt (issue
#118). The verdicts live in the repository (``docs/worklog/``, the pull
requests, the issues) for the morning audit.

Output has two channels (ADR-0007): stdout is the short, readable
summary - one line per session (naming the item the session claimed)
and one verdict at the end - while the verbose trace (full candidate
lists, anti-spin decisions, fetch warnings, a heartbeat per running
session) lands in ``.night/night-loop.log`` (override it with
``NIGHT_LOG_FILE``). Every session prompt is kept under
``.night/sessions/<run>/`` for the morning audit, and a running
session logs a heartbeat every ``NIGHT_HEARTBEAT_SECONDS`` (default
60, 0 disables it). Each session also exports its cost
(``--output-dir``: token usage, indicative cost, stop reason, the
per-subagent breakdown) beside its prompt; the summary lands in both
output channels and in a comment on the worked item - warn-and-
continue: a missing export or a failed posting never masks the
verdict. The morning audit reads the terminal; the post-mortem reads
the log.

A third channel exists behind the ``NIGHT_SESSION_VERBOSE`` flag
(issue #134, default off): the deep session trace. On runs that
carry the flag, every developer session quotes its whole prompt in
the trace, switches to the JSON output format so the session prints
its whole transcript instead of its final answer, has that
transcript mirrored into the trace line by line, and appends its
cost export verbatim - the trace of one session then answers what
it was asked, what it answered, and what it did, without opening
the session's export directory. The terminal keeps its terse
contract either way (issue 110).
"""

import dataclasses
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Literal

from gabarit._shared import (
    CLAIM_LABEL_NAME,
    EXIT_CODE_PROTOCOL_FAILURE,
    EXIT_CODE_SUCCESS,
    REPOSITORY_ROOT,
    ModelProfile,
    item_label_names,
    load_routing_table,
    parse_model_profiles,
    resolve_repository_slug,
    section_string_list,
    try_gh,
)

if TYPE_CHECKING:
    import argparse
    from collections.abc import Iterable, Sequence

EXIT_CODE_ALL_ISSUES_PROCESSED = EXIT_CODE_SUCCESS  # a subcommand-local alias, same protocol code
DEVELOPER_CLI_COMMAND = "vibe"
SESSION_TRUST_FLAG = "--trust"
SessionOutputFormat = Literal["text", "json"]
SESSION_OUTPUT_FORMAT: SessionOutputFormat = "text"
SESSION_EXPORT_FILE_NAME = "export.json"
# The export's fields are not documented in this repository: the
# extractor lists every field it knows, and the first real run
# confirms the schema (the raw keys land in the trace either way).
COST_EXPORT_KEYS = (
    "cost",
    "model",
    "outcome",
    "price",
    "stop",
    "stop_reason",
    "token_usage",
    "tokens",
    "usage",
)
PROMPT_TEMPLATE_PATH = ".vibe/prompts/night-issue.md"
AUTO_PROMPT_TEMPLATE_PATH = ".vibe/prompts/night-auto.md"
ISSUE_PLACEHOLDER = "{{issue}}"
WORKLIST_PLACEHOLDER = "{{worklist}}"
NIGHT_MODEL_VARIABLE = "NIGHT_MODEL"
NIGHT_MAX_TURNS_VARIABLE = "NIGHT_MAX_TURNS"
SESSION_TIME_LIMIT_VARIABLE = "NIGHT_TIME_LIMIT_SECONDS"
NIGHT_MAXIMUM_SESSIONS_VARIABLE = "NIGHT_MAX_SESSIONS"
NIGHT_CANDIDATES_VARIABLE = "NIGHT_CANDIDATES"
NIGHT_LOG_FILE_VARIABLE = "NIGHT_LOG_FILE"
NIGHT_HEARTBEAT_VARIABLE = "NIGHT_HEARTBEAT_SECONDS"
# ADR-0019 (draft): one automatic retry of a session that died of a
# provider-side failure (issue #118). Behind this flag, default OFF
# (engineering-rules N1) until the draft ADR is accepted.
INFRASTRUCTURE_RETRY_VARIABLE = "GABARIT_INFRA_RETRY"
# The deep session trace (issue #134): one opt-in flag turns every
# developer session into a fully traced one - the prompt is quoted in
# the trace, the session prints its whole transcript instead of its
# final answer, and the captured output is mirrored into the trace
# line by line. Default OFF (engineering-rules N1): a normal run keeps
# the trace exactly as ADR-0007 defines it.
SESSION_VERBOSE_VARIABLE = "NIGHT_SESSION_VERBOSE"
SESSION_VERBOSE_OUTPUT_FORMAT: SessionOutputFormat = "json"
# The mirror thread gets a bounded grace period once the session process
# exits: a pipe-inheriting descendant holding stdout must not hang the
# loop, so a thread still alive after it is named in the trace and its
# remaining lines are dropped (issue #134).
MIRROR_DRAIN_TIMEOUT_SECONDS = 30
STOP_REASON_INFRASTRUCTURE_FAILURE = "infrastructure_failure"
STOP_REASON_KEYS = ("stop_reason", "stop", "outcome")
MAXIMUM_INFRASTRUCTURE_RETRIES = 1
DEFAULT_NIGHT_LOG_FILE_NAME = ".night/night-loop.log"
LOG_TIMESTAMP_FORMAT = "%Y-%m-%d %H:%M:%S"
DEFAULT_MAXIMUM_SESSION_TURNS = 100
DEFAULT_SESSION_TIME_LIMIT_SECONDS = 3600
DEFAULT_SESSION_HEARTBEAT_SECONDS = 60
DEFAULT_MAXIMUM_SESSIONS = 10
DEFAULT_CANDIDATE_COUNT = 10
OPEN_ISSUES_PAGE_SIZE = 100
OPEN_PULL_REQUESTS_PAGE_SIZE = 100
BRANCHES_PAGE_SIZE = 100
COMMENTS_PAGE_SIZE = 100
DAILY_BRANCH_NAME = "daily"
PROMPTS_DIRECTORY_NAME = ".night/sessions"
RUN_DIRECTORY_FORMAT = "%Y%m%d-%H%M%S"
NIGHT_HEAD_BRANCH_PATTERN = re.compile(r"^(?:feat|fix)/(\d+)(?:-.*)?$")
TRIAGE_SKIP_LABELS = ("blocked", "needs-human", CLAIM_LABEL_NAME)
DEPENDENCY_LINE_PATTERN = re.compile(r"^\s*depends on:\s*#(\d+)\s*$", re.IGNORECASE)
ESCALATION_LABEL_NAMES = ("blocked", "needs-human")
# The auto-discovery strength order, weakest first: a worklist routes at
# the strongest profile its items resolve to, so a session that ends up
# on a mechanical item pays the stronger model - never the reverse.
PROFILE_STRENGTH_ORDER = ("mechanical", "balanced", "core")


def parse_issue_list(*, raw_issue_list: str) -> list[int]:
    """Parse the night directive: comma-separated issue numbers, nothing else."""
    issue_numbers = []
    for raw_number in raw_issue_list.split(","):
        stripped_number = raw_number.strip()
        if not stripped_number:
            continue
        if not stripped_number.isdigit():
            print(f"Error: not an issue number: {stripped_number}.", file=sys.stderr)
            raise SystemExit(EXIT_CODE_PROTOCOL_FAILURE)
        issue_numbers.append(int(stripped_number))
    if not issue_numbers:
        print(
            "Error: no issues to process - the night directive is the issue"
            ' list, e.g. make night ISSUES="12,13,14".',
            file=sys.stderr,
        )
        raise SystemExit(EXIT_CODE_PROTOCOL_FAILURE)
    return issue_numbers


def parse_milestone_list(*, raw_milestone_list: str) -> set[int]:
    """Parse the milestone filter: comma-separated milestone numbers.

    An empty list means no filtering; anything else must be digits.
    """
    milestone_numbers: set[int] = set()
    for raw_number in raw_milestone_list.split(","):
        stripped_number = raw_number.strip()
        if not stripped_number:
            continue
        if not stripped_number.isdigit():
            print(f"Error: not a milestone number: {stripped_number}.", file=sys.stderr)
            raise SystemExit(EXIT_CODE_PROTOCOL_FAILURE)
        milestone_numbers.add(int(stripped_number))
    return milestone_numbers


def item_milestone_number(*, item: dict[str, object]) -> int | None:
    """Return the milestone number of an issue or pull request, if any."""
    milestone = item.get("milestone")
    if not isinstance(milestone, dict):
        return None
    number = milestone.get("number")
    return number if isinstance(number, int) else None


def milestone_matches(*, item: dict[str, object], milestone_numbers: set[int]) -> bool:
    """Tell whether an item passes the milestone filter (empty set = all)."""
    if not milestone_numbers:
        return True
    return item_milestone_number(item=item) in milestone_numbers


def read_integer_setting(*, variable_name: str, default_value: int) -> int:
    """Read an integer environment setting; an invalid value fails closed."""
    raw_value = os.environ.get(variable_name, "").strip()
    if not raw_value:
        return default_value
    try:
        return int(raw_value)
    except ValueError:
        print(
            f"Error: {variable_name} is not an integer: {raw_value}.",
            file=sys.stderr,
        )
        raise SystemExit(EXIT_CODE_PROTOCOL_FAILURE) from None


def read_flag_setting(*, variable_name: str) -> bool:
    """Read a boolean environment flag; absent or unrecognized is OFF.

    Fail-closed by construction: only an explicit truthy value turns a
    flag on, so a typo never silently enables a protocol change.
    """
    raw_value = os.environ.get(variable_name, "").strip().lower()
    return raw_value in {"1", "true", "yes", "on"}


def infrastructure_retry_enabled() -> bool:
    """The flag gate of the infrastructure retry (ADR-0019, draft)."""
    return read_flag_setting(variable_name=INFRASTRUCTURE_RETRY_VARIABLE)


def session_verbose_enabled() -> bool:
    """The flag gate of the deep session trace (issue #134).

    An opt-in debugging aid, default off: the flag deepens what the
    trace file collects - never what the protocol does.
    """
    return read_flag_setting(variable_name=SESSION_VERBOSE_VARIABLE)


def log_session_prompt(
    *,
    prompt_path: Path,
    session_label: str,
    journal: NightJournal,
) -> None:
    """Append the session's whole prompt to the verbose trace.

    The path alone names a file a later run may overwrite; the deep
    trace quotes the prompt verbatim, so the post-mortem reads one
    document. An unreadable prompt is named in the trace and the
    session proceeds - the session itself fails loudly when the file
    is truly broken.
    """
    try:
        prompt_text = prompt_path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as prompt_error:
        journal.log(text=f"{session_label}: prompt unreadable: {prompt_error}")
        return
    journal.log(text=f"{session_label}: prompt ({prompt_path.name}):\n{prompt_text}")


def mirror_output_stream(
    *,
    stream: Iterable[str] | None,
    session_label: str,
    journal: NightJournal,
) -> None:
    """Append every line of the session's captured output to the trace.

    Runs as a daemon thread while the session runs. The mirror never
    throttles the session it observes: once a trace write fails, the
    stream keeps draining and the lines are dropped - a blocked pipe
    would silently eat the session's whole time budget.
    """
    if stream is None:
        return
    trace_broken = False
    for raw_line in stream:
        if trace_broken:
            continue
        try:
            journal.log(text=f"{session_label}: session output: {raw_line.rstrip('\n')}")
        except OSError:
            trace_broken = True


def join_mirror_thread(
    *,
    mirror_thread: threading.Thread,
    session_label: str,
    journal: NightJournal,
) -> None:
    """Join the output mirror with a bounded grace period (issue #134).

    A pipe-inheriting descendant still holding stdout after the session
    exits must not hang the loop: a thread alive past the grace period
    is named in the trace and its remaining lines are dropped.
    """
    mirror_thread.join(timeout=MIRROR_DRAIN_TIMEOUT_SECONDS)
    if mirror_thread.is_alive():
        journal.log(
            text=(
                f"{session_label}: the output mirror is still draining after"
                f" {MIRROR_DRAIN_TIMEOUT_SECONDS}s - its remaining lines are dropped"
            )
        )


def export_stop_reason(*, export_payload: dict[str, object]) -> str | None:
    """The export's stop reason value, read from the known scalar keys."""
    for key in STOP_REASON_KEYS:
        value = export_payload.get(key)
        if isinstance(value, str) and value.strip():
            return value
    return None


def is_infrastructure_failure(*, exit_code: int, export_payload: dict[str, object] | None) -> bool:
    """True when the session died of a provider-side failure (issue #118).

    Either the cost export names ``infrastructure_failure`` as its stop
    reason, or the session exited nonzero without writing any export at
    all - a mid-flight crash leaves none. A session that produced an
    export carries a verdict, even a red one: that is work, never an
    infrastructure failure.
    """
    if export_payload is not None:
        stop_reason = export_stop_reason(export_payload=export_payload)
        return stop_reason == STOP_REASON_INFRASTRUCTURE_FAILURE
    return exit_code != EXIT_CODE_SUCCESS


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


def triage_issue(*, issue: dict[str, object]) -> str | None:
    """Apply the triage gate (orchestration 2); a reason means: skip."""
    if "pull_request" in issue:
        return "it is a pull request, not an issue"
    labels = issue.get("labels", [])
    label_names: set[str] = set()
    if isinstance(labels, list):
        label_names = {entry.get("name", "") for entry in labels if isinstance(entry, dict)}
    for label in TRIAGE_SKIP_LABELS:
        if label in label_names:
            return f"it is labeled {label}"
    body = issue.get("body")
    if not isinstance(body, str) or not body.strip():
        return "it has no acceptance criteria (triage gate)"
    return None


def extract_dependency_numbers(*, body: object) -> list[int]:
    """Extract the machine-readable dependency lines of an issue body.

    A dependency is a body line of the exact shape ``Depends on: #12``
    (case-insensitive). The night loop reads these lines and skips an
    issue whose dependency is still open, instead of letting a session
    discover the dead end at 3 a.m. Prose mentions do not match: only
    a line that is nothing but the declaration counts.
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


def render_issue_section(*, issue: dict[str, object], issue_number: int) -> str:
    """Render the issue (title and body) as the prompt's issue section."""
    title = issue.get("title", "")
    title_text = title if isinstance(title, str) else ""
    body = issue.get("body")
    body_text = body if isinstance(body, str) else ""
    return f"# Issue #{issue_number}: {title_text}\n\n{body_text}"


def fetch_candidate_issues(
    *,
    repository_slug: str,
    candidate_limit: int,
    milestone_numbers: set[int],
) -> list[tuple[int, dict[str, object]]]:
    """Derive the auto-discovered worklist: open, eligible, unclaimed, in scope."""
    completed_process = try_gh(
        arguments=[
            "api",
            f"repos/{repository_slug}/issues?state=open&per_page={OPEN_ISSUES_PAGE_SIZE}",
        ]
    )
    if completed_process.returncode != EXIT_CODE_SUCCESS:
        print(f"Warning: could not list open issues: {completed_process.stderr.strip()}")
        return []
    payload = json.loads(completed_process.stdout)
    if not isinstance(payload, list):
        print("Warning: the open-issues payload is unexpected.")
        return []
    candidates: list[tuple[int, dict[str, object]]] = []
    for issue in payload:
        if not isinstance(issue, dict):
            continue
        if triage_issue(issue=issue) is not None:
            continue
        issue_number = issue.get("number")
        if not isinstance(issue_number, int):
            continue
        dependency_reason = dependency_skip_reason(
            repository_slug=repository_slug,
            issue=issue,
        )
        if dependency_reason is not None:
            print(f"Warning: skipping issue #{issue_number}: {dependency_reason}.")
            continue
        if not milestone_matches(item=issue, milestone_numbers=milestone_numbers):
            continue
        candidates.append((issue_number, issue))
    candidates.sort(key=lambda candidate: candidate[0])
    return candidates[:candidate_limit]


def render_worklist(*, candidates: Sequence[tuple[int, dict[str, object]]]) -> str:
    """Render the candidate issues as the prompt's worklist."""
    sections = [
        render_issue_section(issue=issue, issue_number=issue_number)
        for issue_number, issue in candidates
    ]
    return "\n\n---\n\n".join(sections)


def parse_backing_issue_number(*, head_ref: object) -> int | None:
    """Return the backing issue number of a ``feat/N`` or ``fix/N`` branch.

    A descriptive suffix after the number (``feat/12-canonical-hash``)
    is tolerated: agents name branches that way, and the number alone
    decides the backing issue.
    """
    if not isinstance(head_ref, str):
        return None
    match = NIGHT_HEAD_BRANCH_PATTERN.match(head_ref)
    return int(match.group(1)) if match else None


def item_has_claim_label(*, item: dict[str, object]) -> bool:
    """Tell whether an issue or pull request payload already carries the claim."""
    labels = item.get("labels", [])
    if not isinstance(labels, list):
        return False
    label_names = {entry.get("name", "") for entry in labels if isinstance(entry, dict)}
    return CLAIM_LABEL_NAME in label_names


def fetch_candidate_pull_requests(
    *,
    repository_slug: str,
    candidate_limit: int,
    milestone_numbers: set[int],
) -> list[tuple[int, dict[str, object]]]:
    """Derive the recoverable pull requests (ADR-0007 recovery path).

    A pull request is recoverable when all of these hold: it is open,
    it targets ``daily``, its head branch is ``feat/N`` or ``fix/N``,
    its backing issue #N carries ``night-claimed`` (the mark of an
    earlier unattended attempt), and the pull request itself is not
    already claimed by another recovery session.
    """
    completed_process = try_gh(
        arguments=[
            "api",
            (
                f"repos/{repository_slug}/pulls?state=open"
                f"&base={DAILY_BRANCH_NAME}"
                f"&per_page={OPEN_PULL_REQUESTS_PAGE_SIZE}"
            ),
        ]
    )
    if completed_process.returncode != EXIT_CODE_SUCCESS:
        print(f"Warning: could not list open pull requests: {completed_process.stderr.strip()}")
        return []
    payload = json.loads(completed_process.stdout)
    if not isinstance(payload, list):
        print("Warning: the open-pull-requests payload is unexpected.")
        return []
    candidates: list[tuple[int, dict[str, object]]] = []
    for pull_request in payload:
        if not isinstance(pull_request, dict):
            continue
        pr_number = pull_request.get("number")
        if not isinstance(pr_number, int):
            continue
        if item_has_claim_label(item=pull_request):
            continue
        if not milestone_matches(item=pull_request, milestone_numbers=milestone_numbers):
            continue
        head = pull_request.get("head")
        head_ref = head.get("ref") if isinstance(head, dict) else None
        backing_issue_number = parse_backing_issue_number(head_ref=head_ref)
        if backing_issue_number is None:
            continue
        backing_issue = fetch_issue(
            repository_slug=repository_slug,
            issue_number=backing_issue_number,
        )
        if backing_issue is None or not item_has_claim_label(item=backing_issue):
            continue
        candidates.append((pr_number, pull_request))
    candidates.sort(key=lambda candidate: candidate[0])
    return candidates[:candidate_limit]


def render_pull_request_section(
    *,
    pull_request: dict[str, object],
    pr_number: int,
) -> str:
    """Render a recoverable pull request as the prompt's worklist section."""
    title = pull_request.get("title", "")
    title_text = title if isinstance(title, str) else ""
    head = pull_request.get("head")
    head_ref = head.get("ref") if isinstance(head, dict) else "unknown"
    backing_issue_number = parse_backing_issue_number(head_ref=head_ref)
    backing_clause = (
        f", backing issue #{backing_issue_number}" if backing_issue_number is not None else ""
    )
    body = pull_request.get("body")
    body_text = body if isinstance(body, str) else ""
    return (
        f"# Pull request #{pr_number}: {title_text}\n\n"
        f"An earlier session left this pull request open (branch `{head_ref}`"
        f"{backing_clause}, targeting `daily`) and never merged it. It is"
        " offered for recovery: check it out, find out where it stands, fix"
        " it, and take it through the review gate.\n\n"
        f"{body_text}"
    )


def render_auto_worklist(
    *,
    issues: Sequence[tuple[int, dict[str, object]]],
    pull_requests: Sequence[tuple[int, dict[str, object]]],
) -> str:
    """Render the combined worklist: unclaimed issues, then recoverable PRs."""
    sections = [
        render_issue_section(issue=issue, issue_number=issue_number)
        for issue_number, issue in issues
    ]
    sections.extend(
        render_pull_request_section(pull_request=pull_request, pr_number=pr_number)
        for pr_number, pull_request in pull_requests
    )
    return "\n\n---\n\n".join(sections)


def auto_candidate_keys(
    *,
    issues: Sequence[tuple[int, dict[str, object]]],
    pull_requests: Sequence[tuple[int, dict[str, object]]],
) -> set[tuple[str, int]]:
    """Build the anti-spin guard: one key per worklist item."""
    issue_keys = {("issue", issue_number) for issue_number, _ in issues}
    pull_request_keys = {("pull request", pr_number) for pr_number, _ in pull_requests}
    return issue_keys | pull_request_keys


def describe_auto_candidates(
    *,
    issues: Sequence[tuple[int, dict[str, object]]],
    pull_requests: Sequence[tuple[int, dict[str, object]]],
) -> str:
    """Render the candidate list for the loop's own trace."""
    descriptions = [f"#{issue_number} (issue)" for issue_number, _ in issues]
    descriptions.extend(f"#{pr_number} (pull request)" for pr_number, _ in pull_requests)
    return ", ".join(descriptions)


def describe_claimed_items(
    *,
    repository_slug: str,
    keys: set[tuple[str, int]],
) -> list[str]:
    """Name the items a session claimed: they left the fresh worklist.

    The result line names what the session actually did, so the
    morning audit can follow one session without opening the log.
    """
    claimed: list[str] = []
    for _kind, number in sorted(keys, key=lambda key: (key[0], key[1])):
        item = fetch_issue(
            repository_slug=repository_slug,
            issue_number=number,
        )
        if item is not None and item_has_claim_label(item=item):
            claimed.append(f"#{number}")
    return claimed


def fetch_item_comments(
    *,
    repository_slug: str,
    item_number: int,
) -> list[dict[str, object]] | None:
    """Fetch the comments of an issue or pull request; None means: unknown.

    The issues API serves a pull request as an issue, so one endpoint
    covers both kinds of worklist item. A refused call is not "no
    comments": it returns None so the caller reports an unverified
    escalation instead of a false all-clear.

    The comment stream is paginated: the endpoint serves 30 comments
    per page by default, so an item with more comments than one page
    would silently hide the tail - on the control issue that tail is
    the directive file itself (ADR-0015). ``--paginate`` walks every
    page, and an explicit ``per_page`` keeps the walk at few requests;
    gh concatenates the pages into the single JSON array parsed below.
    """
    completed_process = try_gh(
        arguments=[
            "api",
            "--paginate",
            f"repos/{repository_slug}/issues/{item_number}/comments?per_page={COMMENTS_PAGE_SIZE}",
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
    journal: NightJournal,
) -> None:
    """Check a session's escalation left the required evidence behind.

    An item the session labeled ``needs-human`` or ``blocked`` must
    also carry a comment posted by that session: the label alone is a
    question or a blocker nobody can read. The check runs after the
    session - it never interferes with it, it only names the
    violation for the morning audit.
    """
    item = fetch_issue(
        repository_slug=repository_slug,
        issue_number=item_number,
    )
    if item is None:
        journal.log(
            text=(
                f"{session_label}: could not verify item #{item_number}"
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
            line=(f"#{item_number}: labeled {label} - the comment check failed, verify it by hand"),
            text=(
                f"{session_label}: item #{item_number} carries {label};"
                " its comments could not be fetched"
            ),
        )
        return
    if has_comment_since(comments=comments, started_at=session_started_at):
        journal.log(
            text=(
                f"{session_label}: item #{item_number} carries {label}"
                " with a new structured comment"
            ),
        )
        return
    journal.record(
        line=(
            f"#{item_number}: protocol violation - labeled {label} without the structured comment"
        ),
        text=(
            f"{session_label}: item #{item_number} carries {label} but"
            " no comment was posted since the session started - the"
            " label alone is not an escalation"
        ),
    )


def verify_claimed_escalations(
    *,
    repository_slug: str,
    claimed_keys: set[tuple[str, int]],
    session_started_at: str,
    session_label: str,
    journal: NightJournal,
) -> None:
    """Run the escalation-evidence check on every item a session claimed."""
    for _kind, claimed_number in sorted(claimed_keys):
        verify_escalation_evidence(
            repository_slug=repository_slug,
            item_number=claimed_number,
            session_started_at=session_started_at,
            session_label=session_label,
            journal=journal,
        )


def fetch_branch_names(*, repository_slug: str) -> list[str] | None:
    """List the remote branch names; None means the fetch refused."""
    completed_process = try_gh(
        arguments=["api", f"repos/{repository_slug}/branches?per_page={BRANCHES_PAGE_SIZE}"]
    )
    if completed_process.returncode != EXIT_CODE_SUCCESS:
        print(f"Warning: could not list branches: {completed_process.stderr.strip()}")
        return None
    payload = json.loads(completed_process.stdout)
    if not isinstance(payload, list):
        print("Warning: the branches payload is unexpected.")
        return None
    raw_names: list[object] = [entry.get("name") for entry in payload if isinstance(entry, dict)]
    return [name for name in raw_names if isinstance(name, str)]


def fetch_open_pull_request_head_refs(*, repository_slug: str) -> list[str] | None:
    """List the head branch of every open pull request; None means refused.

    Every open pull request counts, whatever its base branch: what
    matters is that SOME pull request already carries the branch, so
    the recovery contract can see it.
    """
    completed_process = try_gh(
        arguments=[
            "api",
            (f"repos/{repository_slug}/pulls?state=open&per_page={OPEN_PULL_REQUESTS_PAGE_SIZE}"),
        ]
    )
    if completed_process.returncode != EXIT_CODE_SUCCESS:
        print(f"Warning: could not list open pull requests: {completed_process.stderr.strip()}")
        return None
    payload = json.loads(completed_process.stdout)
    if not isinstance(payload, list):
        print("Warning: the open-pull-requests payload is unexpected.")
        return None
    raw_head_refs: list[object] = []
    for pull_request in payload:
        if not isinstance(pull_request, dict):
            continue
        head = pull_request.get("head")
        head_ref = head.get("ref") if isinstance(head, dict) else None
        raw_head_refs.append(head_ref)
    return [head_ref for head_ref in raw_head_refs if isinstance(head_ref, str)]


def fetch_claimed_open_issue_numbers(*, repository_slug: str) -> set[int] | None:
    """Numbers of the open issues carrying the claim; None means refused.

    The triage gate filters claimed issues out of the worklist, so the
    orphan report lists them itself: an open issue with the claim and
    a branch but no pull request is work a dead session left behind.
    """
    completed_process = try_gh(
        arguments=[
            "api",
            f"repos/{repository_slug}/issues?state=open&per_page={OPEN_ISSUES_PAGE_SIZE}",
        ]
    )
    if completed_process.returncode != EXIT_CODE_SUCCESS:
        print(f"Warning: could not list open issues: {completed_process.stderr.strip()}")
        return None
    payload = json.loads(completed_process.stdout)
    if not isinstance(payload, list):
        print("Warning: the open-issues payload is unexpected.")
        return None
    claimed_numbers: set[int] = set()
    for issue in payload:
        if not isinstance(issue, dict) or "pull_request" in issue:
            continue
        if not item_has_claim_label(item=issue):
            continue
        issue_number = issue.get("number")
        if isinstance(issue_number, int):
            claimed_numbers.add(issue_number)
    return claimed_numbers


def classify_orphan_branches(
    *,
    branch_names: Sequence[str],
    open_pull_request_head_refs: Sequence[str],
    claimed_issue_numbers: set[int],
) -> list[tuple[str, int]]:
    """Pick the claimed-issue branches no open pull request carries.

    An orphan branch is remote work whose session died before opening
    the pull request: the claim froze its issue out of the worklist,
    the recovery contract sees only open pull requests, and nothing
    else names the branch. The report is the whole change: the loop
    never touches an orphan, the morning audit decides the retry.
    """
    busy_head_refs = set(open_pull_request_head_refs)
    orphans: list[tuple[str, int]] = []
    for branch_name in branch_names:
        if branch_name in busy_head_refs:
            continue
        backing_issue_number = parse_backing_issue_number(head_ref=branch_name)
        if backing_issue_number is None:
            continue
        if backing_issue_number not in claimed_issue_numbers:
            continue
        orphans.append((branch_name, backing_issue_number))
    return sorted(orphans)


def render_orphan_branch_line(*, branch_name: str, backing_issue_number: int) -> str:
    """Render one orphan branch for stdout and the trace, identically."""
    return (
        f"Orphan branch {branch_name}: backing issue #{backing_issue_number}"
        " is claimed, no open pull request carries it - unfinished work"
        " for the morning audit"
    )


def report_orphan_branches(*, repository_slug: str, journal: NightJournal) -> None:
    """Name the abandoned branches once per run; report, never touch.

    One refused fetch skips the report honestly - a missing list is
    not an empty one, and a misreport would send the morning audit
    after work that stands.
    """
    branch_names = fetch_branch_names(repository_slug=repository_slug)
    open_head_refs = fetch_open_pull_request_head_refs(repository_slug=repository_slug)
    claimed_issue_numbers = fetch_claimed_open_issue_numbers(repository_slug=repository_slug)
    if branch_names is None or open_head_refs is None or claimed_issue_numbers is None:
        journal.record(
            line="Orphan-branch report skipped - a fetch refused; the trace names it.",
            text="orphan-branch report skipped: a fetch refused",
        )
        return
    orphans = classify_orphan_branches(
        branch_names=branch_names,
        open_pull_request_head_refs=open_head_refs,
        claimed_issue_numbers=claimed_issue_numbers,
    )
    journal.log(
        text=(
            f"orphan-branch report: {len(orphans)} orphan(s) over {len(branch_names)} branch(es)"
        ),
    )
    for branch_name, backing_issue_number in orphans:
        line = render_orphan_branch_line(
            branch_name=branch_name,
            backing_issue_number=backing_issue_number,
        )
        journal.record(line=line, text=line)


def load_prompt_template(*, template_path: str) -> str:
    """Load a versioned night-session prompt (ADR-0007); missing fails closed."""
    resolved_path = REPOSITORY_ROOT / template_path
    if not resolved_path.is_file():
        print(
            f"Error: the night-session prompt is missing: {template_path}.",
            file=sys.stderr,
        )
        raise SystemExit(EXIT_CODE_PROTOCOL_FAILURE)
    return resolved_path.read_text(encoding="utf-8")


def build_prompt(*, template: str, placeholder: str, replacement: str) -> str:
    """Combine a session template and its replacement text."""
    if placeholder in template:
        return template.replace(placeholder, replacement)
    return f"{template}\n\n{replacement}\n"


def resolve_export_directory(*, prompt_path: Path) -> Path:
    """The per-session export directory, beside the session's prompt file."""
    return prompt_path.parent / f"{prompt_path.stem}-export"


def profile_strength(*, profile_name: str) -> int:
    """The strength of a profile name; an unknown name sits at the top (conservative)."""
    if profile_name in PROFILE_STRENGTH_ORDER:
        return PROFILE_STRENGTH_ORDER.index(profile_name)
    return len(PROFILE_STRENGTH_ORDER) - 1


def resolve_profile_for_labels(
    *,
    label_names: set[str],
    routing_table: dict[str, object] | None,
) -> ModelProfile | None:
    """Resolve one item's profile from its labels; None means: unrouted.

    The label floor is one-way: a hard label forces the hard profile, a
    mechanical label (with no hard label present) selects the mechanical
    profile, everything else routes at the default - a session can be
    upgraded by its item's labels, a hard item is never downgraded.
    """
    if routing_table is None:
        return None
    night_section: object = routing_table.get("night")
    if not isinstance(night_section, dict):
        print("Warning: the routing table has no [night] section - sessions run unrouted.")
        return None
    hard_profile_name = night_section.get("hard_profile")
    mechanical_profile_name = night_section.get("mechanical_profile")
    default_profile_name = night_section.get("default_profile")
    if (
        not isinstance(hard_profile_name, str)
        or not isinstance(mechanical_profile_name, str)
        or not isinstance(default_profile_name, str)
    ):
        print("Warning: the [night] section is incomplete - sessions run unrouted.")
        return None
    hard_labels = set(section_string_list(section=night_section, key="hard_labels"))
    mechanical_labels = set(section_string_list(section=night_section, key="mechanical_labels"))
    profile_name = default_profile_name
    if hard_labels & label_names:
        profile_name = hard_profile_name
    elif mechanical_labels & label_names:
        profile_name = mechanical_profile_name
    profile = parse_model_profiles(routing_table=routing_table).get(profile_name)
    if profile is None:
        print(f"Warning: the routing table has no profile {profile_name} - sessions run unrouted.")
        return None
    return profile


def strongest_profile(
    *,
    items: Sequence[tuple[int, dict[str, object]]],
    routing_table: dict[str, object] | None,
) -> ModelProfile | None:
    """The strongest profile across the worklist's items; None means: unrouted.

    Auto-discovery cannot know which item the session will pick, so the
    whole worklist routes at the strongest profile present; one
    unroutable item disables routing for that session (the configured
    default model is the conservative fallback).
    """
    if routing_table is None:
        return None
    resolved_profiles: list[ModelProfile] = []
    for _, item in items:
        item_profile = resolve_profile_for_labels(
            label_names=item_label_names(item=item),
            routing_table=routing_table,
        )
        if item_profile is None:
            return None
        resolved_profiles.append(item_profile)
    if not resolved_profiles:
        return None
    return max(
        resolved_profiles,
        key=lambda resolved: profile_strength(profile_name=resolved.name),
    )


def extend_command_with_route(
    *,
    command: Sequence[str],
    route: ModelProfile | None,
    developer_model: str,
) -> list[str]:
    """Apply the route to the session command; the human's NIGHT_MODEL wins."""
    extended_command = list(command)
    if developer_model:
        extended_command.extend(["--model", developer_model])
    elif route is not None:
        extended_command.extend(["--model", route.model])
    if route is not None and route.thinking:
        extended_command.extend(["--thinking", route.thinking])
    return extended_command


def build_session_command(
    *,
    prompt_path: Path,
    export_directory: Path,
    maximum_session_turns: int,
    session_time_limit_seconds: int,
    output_format: SessionOutputFormat = SESSION_OUTPUT_FORMAT,
) -> list[str]:
    """Build the headless session command: trusted, bounded, cost export.

    ``--trust`` is the documented scripting pattern: programmatic mode
    never prompts for trust, so without the flag a fresh clone would
    run every session with the project's ``.vibe/`` profile silently
    ignored. The trust is temporary - this invocation only - which is
    exactly the blast radius an unattended session should have. The
    output format is the caller's choice: ``text`` (the default, the
    final answer only) or the deep trace's whole-session transcript.
    """
    return [
        DEVELOPER_CLI_COMMAND,
        SESSION_TRUST_FLAG,
        "--prompt-file",
        str(prompt_path),
        "--output",
        output_format,
        "--output-dir",
        str(export_directory),
        "--max-turns",
        str(maximum_session_turns),
        "--time-limit",
        str(session_time_limit_seconds),
    ]


def read_session_export(*, export_directory: Path) -> dict[str, object] | None:
    """Read the session's export; None means: warn only, never a verdict change."""
    export_path = export_directory / SESSION_EXPORT_FILE_NAME
    if not export_path.is_file():
        print(f"Warning: the session wrote no {SESSION_EXPORT_FILE_NAME} in {export_directory}.")
        return None
    try:
        export_payload: object = json.loads(export_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as export_error:
        print(f"Warning: the session export is unreadable: {export_error}")
        return None
    if not isinstance(export_payload, dict):
        print("Warning: the session export is not an object.")
        return None
    return export_payload


TOKEN_USAGE_KEYS = ("usage", "tokens", "token_usage")
SUBAGENT_KEYS = ("subagents", "subagent_usage")
SUMMARY_SCALAR_KEYS = ("cost", "price", "stop_reason", "stop", "outcome")


def _render_token_usage(*, usage: object) -> str:
    """Render a usage mapping with cached input distinguished from prompt tokens."""
    if not isinstance(usage, dict):
        return json.dumps(usage, sort_keys=True)
    parts: list[str] = []
    for key in ("prompt_tokens", "input_tokens", "completion_tokens", "output_tokens"):
        value = usage.get(key)
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            parts.append(f"{key.replace('_', ' ')}: {value}")
    cached = usage.get("cached_input_tokens")
    if isinstance(cached, (int, float)) and not isinstance(cached, bool):
        parts.append(f"cached input tokens: {cached}")
    if parts:
        return ", ".join(parts)
    return json.dumps(usage, sort_keys=True)


def _render_subagent_usage(*, subagents: object) -> str:
    """Render the subagent count and each subagent's token usage."""
    if not isinstance(subagents, list):
        return f"subagents: {json.dumps(subagents, sort_keys=True)}"
    parts = [f"subagent count: {len(subagents)}"]
    for index, subagent in enumerate(subagents):
        if not isinstance(subagent, dict):
            parts.append(str(subagent))
            continue
        name = subagent.get("name") or subagent.get("label") or f"subagent-{index}"
        usage = subagent.get("usage", subagent.get("tokens", subagent.get("token_usage")))
        if usage is None:
            parts.append(str(name))
        else:
            parts.append(f"{name} ({_render_token_usage(usage=usage)})")
    return "; ".join(parts)


def _summary_model(*, export_payload: dict[str, object]) -> str | None:
    model = export_payload.get("model")
    return f"model: {model}" if isinstance(model, str) else None


def _summary_tokens(*, export_payload: dict[str, object]) -> str | None:
    for key in TOKEN_USAGE_KEYS:
        if key in export_payload:
            return f"tokens ({key}): {_render_token_usage(usage=export_payload[key])}"
    return None


def _summary_cost(*, export_payload: dict[str, object]) -> str | None:
    for key in ("cost", "price"):
        value = export_payload.get(key)
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            return f"indicative cost ({key}): {value}"
    return None


def _summary_stop_reason(*, export_payload: dict[str, object]) -> str | None:
    for key in STOP_REASON_KEYS:
        value = export_payload.get(key)
        if isinstance(value, str):
            return f"stop reason ({key}): {value}"
    return None


def _summary_subagents(*, export_payload: dict[str, object]) -> str | None:
    for key in SUBAGENT_KEYS:
        if key in export_payload:
            return _render_subagent_usage(subagents=export_payload[key])
    return None


def _summary_other_scalars(*, export_payload: dict[str, object]) -> list[str]:
    handled = {*TOKEN_USAGE_KEYS, *SUBAGENT_KEYS, *SUMMARY_SCALAR_KEYS, "model"}
    parts: list[str] = []
    for key in sorted(export_payload):
        if key in handled or key not in COST_EXPORT_KEYS:
            continue
        value = export_payload[key]
        if isinstance(value, (str, int, float)):
            parts.append(f"{key}: {value}")
    return parts


def render_cost_summary(*, export_payload: dict[str, object]) -> str:
    """Render the cost summary: model, tokens, cost, stop reason, subagents."""
    summary_parts = [
        part
        for part in (
            _summary_model(export_payload=export_payload),
            _summary_tokens(export_payload=export_payload),
            _summary_cost(export_payload=export_payload),
            _summary_stop_reason(export_payload=export_payload),
            _summary_subagents(export_payload=export_payload),
        )
        if part is not None
    ]
    summary_parts.extend(_summary_other_scalars(export_payload=export_payload))
    if not summary_parts:
        return (
            "export present, but no known usage field among "
            + ", ".join(COST_EXPORT_KEYS)
            + " - read the export for the raw keys"
        )
    return "; ".join(summary_parts)


def render_cost_comment(*, summary_text: str, export_directory: Path) -> str:
    """Render the posted cost block: exact tokens, indicative money."""
    return (
        "## Session cost\n\n"
        f"{summary_text}\n\n"
        "Token counts are the exact metric; any money figure is"
        " indicative (computed from the configured model prices)."
        " The full export is kept (uncommitted, ADR-0007 trace) at"
        f" `{export_directory / SESSION_EXPORT_FILE_NAME}`."
    )


def render_attempt_line(
    *,
    attempt_number: int,
    exit_code: int,
    elapsed_seconds: int,
    export_payload: dict[str, object] | None,
    export_directory: Path,
) -> str:
    """One session attempt as a single named line, for the verdict.

    When a reference is retried (ADR-0019 draft), the verdict names
    every attempt - the failure is on the record, not hidden by the
    retry.
    """
    cost_summary = (
        render_cost_summary(export_payload=export_payload)
        if export_payload is not None
        else f"no {SESSION_EXPORT_FILE_NAME} in {export_directory}"
    )
    return (
        f"attempt {attempt_number}: exit {exit_code}"
        f" after {format_duration(seconds=elapsed_seconds)}, cost: {cost_summary}"
    )


def post_cost_comment(*, repository_slug: str, issue_number: int, comment_text: str) -> None:
    """Post the cost block on the worked item; warn on failure, never block."""
    completed_process = try_gh(
        arguments=["issue", "comment", str(issue_number), "--body", comment_text],
    )
    if completed_process.returncode != EXIT_CODE_SUCCESS:
        print(
            f"Warning: could not post the cost comment on issue #{issue_number}"
            f" ({completed_process.stderr.strip()}); the session verdict is unchanged.",
            file=sys.stderr,
        )


def run_developer_session(
    *,
    prompt_path: Path,
    maximum_session_turns: int,
    session_time_limit_seconds: int,
    session_label: str,
    journal: NightJournal,
    heartbeat_seconds: int,
    route: ModelProfile | None = None,
) -> tuple[int, int, dict[str, object] | None]:
    """Run one headless developer session; return (exit code, seconds, export).

    The session runs with ``--output text``: only the final answer is
    printed, as readable text - ``--output json`` would dump the whole
    session as one JSON block on stdout, which the loop never parses.
    The cost export lands in its own ``--output-dir`` instead. The
    session's stdout is inherited: what the agent prints lands in
    the loop's terminal as it happens. The heartbeat keeps the trace
    alive while the session itself stays silent: every
    ``heartbeat_seconds`` (0 disables it) the loop logs that the
    session is still running and how much of its budget is spent. The
    route, when the routing table resolves one, names the session's
    model and thinking level in the trace before the session starts.

    With ``NIGHT_SESSION_VERBOSE`` on (issue #134), the same function
    runs the deep session trace instead: the prompt is quoted in full
    before the session starts, the session switches to ``--output
    json`` - the whole-session transcript - and its captured output
    is mirrored into the trace line by line, while the terminal keeps
    its terse contract (issue 110). The cost export lands in the
    trace verbatim. An opt-in debugging aid: the default run changes
    nothing.
    """
    verbose = session_verbose_enabled()
    export_directory = resolve_export_directory(prompt_path=prompt_path)
    export_directory.mkdir(parents=True, exist_ok=True)
    command = extend_command_with_route(
        command=build_session_command(
            prompt_path=prompt_path,
            export_directory=export_directory,
            maximum_session_turns=maximum_session_turns,
            session_time_limit_seconds=session_time_limit_seconds,
            output_format=SESSION_VERBOSE_OUTPUT_FORMAT if verbose else SESSION_OUTPUT_FORMAT,
        ),
        route=route,
        developer_model=os.environ.get(NIGHT_MODEL_VARIABLE, "").strip(),
    )
    if route is None:
        journal.log(text=f"{session_label}: route: unrouted")
    else:
        journal.log(
            text=(
                f"{session_label}: route: {route.name}"
                f" (model {route.model}, thinking {route.thinking or 'default'})"
            ),
        )
    if verbose:
        journal.log(text=f"{session_label}: deep session trace on ({SESSION_VERBOSE_VARIABLE})")
        log_session_prompt(
            prompt_path=prompt_path,
            session_label=session_label,
            journal=journal,
        )
    started_at = time.monotonic()
    mirror_thread: threading.Thread | None = None
    if verbose:
        captured_process = subprocess.Popen(
            command,
            cwd=REPOSITORY_ROOT,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            bufsize=1,
        )
        mirror_thread = threading.Thread(
            target=mirror_output_stream,
            kwargs={
                "stream": captured_process.stdout,
                "session_label": session_label,
                "journal": journal,
            },
            daemon=True,
        )
        mirror_thread.start()
        process: subprocess.Popen[str] | subprocess.Popen[bytes] = captured_process
    else:
        process = subprocess.Popen(command, cwd=REPOSITORY_ROOT)
    if heartbeat_seconds > 0:
        next_heartbeat_at = time.monotonic() + heartbeat_seconds
        while process.poll() is None:
            time.sleep(min(1, heartbeat_seconds))
            if process.poll() is not None:
                break
            if time.monotonic() >= next_heartbeat_at:
                elapsed_seconds = int(time.monotonic() - started_at)
                journal.beat(
                    line=(
                        f"{session_label}: still running,"
                        f" {elapsed_seconds}s elapsed"
                        f" (budget {session_time_limit_seconds}s)"
                    ),
                    text=(
                        f"{session_label}: still running, {elapsed_seconds}s elapsed"
                        f" (budget {session_time_limit_seconds}s)"
                    ),
                )
                next_heartbeat_at = time.monotonic() + heartbeat_seconds
    exit_code = process.wait()
    if mirror_thread is not None:
        join_mirror_thread(
            mirror_thread=mirror_thread,
            session_label=session_label,
            journal=journal,
        )
    elapsed_seconds = int(time.monotonic() - started_at)
    export_payload = read_session_export(export_directory=export_directory)
    if verbose and export_payload is not None:
        journal.log(text=f"{session_label}: export: {json.dumps(export_payload, sort_keys=True)}")
    return exit_code, elapsed_seconds, export_payload


def format_duration(*, seconds: int) -> str:
    """Render a duration in minutes and seconds, e.g. 04:31."""
    return f"{seconds // 60:02d}:{seconds % 60:02d}"


def resolve_log_file_path() -> Path:
    """Resolve the verbose trace location: stdout stays for the human."""
    configured_path = os.environ.get(NIGHT_LOG_FILE_VARIABLE, "").strip()
    log_file = Path(configured_path) if configured_path else Path(DEFAULT_NIGHT_LOG_FILE_NAME)
    if log_file.is_absolute():
        return log_file
    return REPOSITORY_ROOT / log_file


def write_log_entry(*, log_file: Path, text: str) -> None:
    """Append one timestamped line to the verbose night trace."""
    log_file.parent.mkdir(parents=True, exist_ok=True)
    with log_file.open("a", encoding="utf-8") as log_stream:
        log_stream.write(f"[{time.strftime(LOG_TIMESTAMP_FORMAT)}] {text}\n")


@dataclasses.dataclass
class NightJournal:
    """The loop's two output channels (ADR-0007).

    ``record`` pairs one short stdout line for the morning audit with
    its verbose log counterpart; ``log`` writes to the trace only.
    """

    log_file: Path
    summary_lines: list[str] = dataclasses.field(default_factory=list)

    def log(self, *, text: str) -> None:
        """Append one entry to the verbose trace only."""
        write_log_entry(log_file=self.log_file, text=text)

    def record(self, *, line: str, text: str) -> None:
        """Add a stdout summary line and its verbose counterpart."""
        self.summary_lines.append(line)
        self.log(text=text)

    def beat(self, *, line: str, text: str) -> None:
        """Print one live stdout line now, plus its verbose counterpart.

        The heartbeat uses this: a human watching the terminal sees the
        session is alive and for how long, without opening the trace.
        One line per heartbeat interval at most; not a summary line.
        """
        print(line, flush=True)
        self.log(text=text)


def register(subparsers: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    """Register the night subcommand."""
    subparser = subparsers.add_parser(
        "night",
        help="Run the unattended day loop, one session per issue (ADR-0007).",
        description="Run the unattended day loop, one session per issue (ADR-0007).",
    )
    subparser.add_argument(
        "--issues",
        default="",
        help='Comma-separated issue numbers, e.g. "12,13,14". Omit it and each'
        " session picks one unclaimed open issue and claims it (auto-discovery).",
    )
    subparser.add_argument(
        "--milestones",
        default="",
        help='Comma-separated milestone numbers, e.g. "3,4". Only issues and pull'
        " requests of these milestones are worked. Omit it for no filtering.",
    )
    subparser.add_argument(
        "--max-turns",
        type=int,
        default=read_integer_setting(
            variable_name=NIGHT_MAX_TURNS_VARIABLE,
            default_value=DEFAULT_MAXIMUM_SESSION_TURNS,
        ),
        help="Maximum assistant turns per session.",
    )
    subparser.add_argument(
        "--time-limit",
        type=int,
        default=read_integer_setting(
            variable_name=SESSION_TIME_LIMIT_VARIABLE,
            default_value=DEFAULT_SESSION_TIME_LIMIT_SECONDS,
        ),
        help="Time limit per session, in seconds.",
    )
    subparser.add_argument(
        "--max-sessions",
        type=int,
        default=read_integer_setting(
            variable_name=NIGHT_MAXIMUM_SESSIONS_VARIABLE,
            default_value=DEFAULT_MAXIMUM_SESSIONS,
        ),
        help="Auto-discovery only: maximum number of sessions (one issue each).",
    )
    subparser.add_argument(
        "--candidates",
        type=int,
        default=read_integer_setting(
            variable_name=NIGHT_CANDIDATES_VARIABLE,
            default_value=DEFAULT_CANDIDATE_COUNT,
        ),
        help="Auto-discovery only: issues listed in each session's worklist.",
    )
    subparser.add_argument(
        "--heartbeat",
        type=int,
        default=read_integer_setting(
            variable_name=NIGHT_HEARTBEAT_VARIABLE,
            default_value=DEFAULT_SESSION_HEARTBEAT_SECONDS,
        ),
        help=(
            "Seconds between 'still running' trace entries per session"
            f" (0 disables it, default {DEFAULT_SESSION_HEARTBEAT_SECONDS})."
        ),
    )
    subparser.set_defaults(runner=run)


def run_explicit_directive(
    *,
    prompt_directory: Path,
    repository_slug: str,
    issue_numbers: Sequence[int],
    milestone_numbers: set[int],
    prompt_template: str,
    arguments: argparse.Namespace,
    journal: NightJournal,
    routing_table: dict[str, object] | None,
) -> None:
    """Explicit mode: one session per issue of the human's list.

    With the ADR-0019 (draft) flag on, an issue whose session died of
    a provider-side failure is re-queued once, capped at
    MAXIMUM_INFRASTRUCTURE_RETRIES per issue per run; the verdict names
    every attempt.
    """
    retried_issues: dict[int, int] = {}
    for issue_number in issue_numbers:
        print(f"\n=== Issue #{issue_number} ===")
        journal.log(text=f"explicit session: issue #{issue_number}")
        issue = fetch_issue(
            repository_slug=repository_slug,
            issue_number=issue_number,
        )
        if issue is None:
            journal.record(
                line=f"Issue #{issue_number}: skipped - could not fetch it",
                text=f"issue #{issue_number}: could not fetch it",
            )
            continue
        skip_reason = triage_issue(issue=issue)
        if skip_reason is None and not milestone_matches(
            item=issue, milestone_numbers=milestone_numbers
        ):
            skip_reason = "it is not in the requested milestones"
        if skip_reason:
            print(f"Skipped: {skip_reason}.")
            journal.record(
                line=f"Issue #{issue_number}: skipped - {skip_reason}",
                text=f"issue #{issue_number} skipped: {skip_reason}",
            )
            continue
        dependency_reason = dependency_skip_reason(
            repository_slug=repository_slug,
            issue=issue,
        )
        if dependency_reason is not None:
            print(f"Skipped: {dependency_reason}.")
            journal.record(
                line=f"Issue #{issue_number}: skipped - {dependency_reason}",
                text=f"issue #{issue_number} skipped: {dependency_reason}",
            )
            continue
        issue_section = render_issue_section(issue=issue, issue_number=issue_number)
        prompt_path = prompt_directory / f"issue-{issue_number}.md"
        prompt_path.write_text(
            build_prompt(
                template=prompt_template,
                placeholder=ISSUE_PLACEHOLDER,
                replacement=issue_section,
            ),
            encoding="utf-8",
        )
        journal.log(text=f"issue #{issue_number} prompt: {prompt_path}")
        session_started_at = datetime.now(UTC).isoformat()
        exit_code, elapsed_seconds, export_payload = run_developer_session(
            prompt_path=prompt_path,
            maximum_session_turns=arguments.max_turns,
            session_time_limit_seconds=arguments.time_limit,
            session_label=f"issue #{issue_number}",
            journal=journal,
            heartbeat_seconds=arguments.heartbeat,
            route=resolve_profile_for_labels(
                label_names=item_label_names(item=issue),
                routing_table=routing_table,
            ),
        )
        fresh_issue = fetch_issue(
            repository_slug=repository_slug,
            issue_number=issue_number,
        )
        claim_outcome = (
            "claim label present after the session"
            if fresh_issue is not None and item_has_claim_label(item=fresh_issue)
            else "claim label NOT present after the session"
        )
        journal.log(text=f"issue #{issue_number}: {claim_outcome}")
        export_directory = resolve_export_directory(prompt_path=prompt_path)
        attempts = [
            render_attempt_line(
                attempt_number=1,
                exit_code=exit_code,
                elapsed_seconds=elapsed_seconds,
                export_payload=export_payload,
                export_directory=export_directory,
            )
        ]
        cost_summary = (
            render_cost_summary(export_payload=export_payload)
            if export_payload is not None
            else f"no {SESSION_EXPORT_FILE_NAME} in {export_directory}"
        )
        journal.log(text=f"issue #{issue_number}: cost: {cost_summary}")
        post_cost_comment(
            repository_slug=repository_slug,
            issue_number=issue_number,
            comment_text=render_cost_comment(
                summary_text=cost_summary,
                export_directory=export_directory,
            ),
        )
        retry_count = retried_issues.get(issue_number, 0)
        if (
            infrastructure_retry_enabled()
            and retry_count < MAXIMUM_INFRASTRUCTURE_RETRIES
            and is_infrastructure_failure(exit_code=exit_code, export_payload=export_payload)
        ):
            retried_issues[issue_number] = retry_count + 1
            next_attempt = retry_count + 2
            journal.record(
                line=(
                    f"Issue #{issue_number}: infrastructure failure on attempt"
                    f" {len(attempts)} - re-queued (flag {INFRASTRUCTURE_RETRY_VARIABLE}=on,"
                    " ADR-0019 draft)"
                ),
                text=(
                    f"issue #{issue_number}: attempt {len(attempts)} was an infrastructure"
                    f" failure ({attempts[-1]}); retry {retry_count + 1} of at most"
                    f" {MAXIMUM_INFRASTRUCTURE_RETRIES} per issue"
                ),
            )
            session_started_at = datetime.now(UTC).isoformat()
            exit_code, elapsed_seconds, export_payload = run_developer_session(
                prompt_path=prompt_path,
                maximum_session_turns=arguments.max_turns,
                session_time_limit_seconds=arguments.time_limit,
                session_label=f"issue #{issue_number} retry {next_attempt}",
                journal=journal,
                heartbeat_seconds=arguments.heartbeat,
                route=resolve_profile_for_labels(
                    label_names=item_label_names(item=issue),
                    routing_table=routing_table,
                ),
            )
            export_directory = resolve_export_directory(prompt_path=prompt_path)
            attempts.append(
                render_attempt_line(
                    attempt_number=next_attempt,
                    exit_code=exit_code,
                    elapsed_seconds=elapsed_seconds,
                    export_payload=export_payload,
                    export_directory=export_directory,
                )
            )
            cost_summary = (
                render_cost_summary(export_payload=export_payload)
                if export_payload is not None
                else f"no {SESSION_EXPORT_FILE_NAME} in {export_directory}"
            )
            journal.log(text=f"issue #{issue_number}: retry cost: {cost_summary}")
            post_cost_comment(
                repository_slug=repository_slug,
                issue_number=issue_number,
                comment_text=render_cost_comment(
                    summary_text=cost_summary,
                    export_directory=export_directory,
                ),
            )
        print(f"Session exited {exit_code} after {format_duration(seconds=elapsed_seconds)}.")
        attempts_note = "; ".join(attempts) if len(attempts) > 1 else ""
        journal.record(
            line=(
                f"Issue #{issue_number}: session exit {exit_code}"
                f" ({format_duration(seconds=elapsed_seconds)}), cost: {cost_summary}"
                + (f"; {attempts_note}" if attempts_note else "")
            ),
            text=(
                f"issue #{issue_number}: session exit {exit_code}"
                f" after {format_duration(seconds=elapsed_seconds)}, cost: {cost_summary}"
                + (f"; {attempts_note}" if attempts_note else "")
            ),
        )
        verify_escalation_evidence(
            repository_slug=repository_slug,
            item_number=issue_number,
            session_started_at=session_started_at,
            session_label=f"issue #{issue_number}",
            journal=journal,
        )


def run_auto_discovered_sessions(
    *,
    prompt_directory: Path,
    repository_slug: str,
    milestone_numbers: set[int],
    prompt_template: str,
    arguments: argparse.Namespace,
    journal: NightJournal,
    routing_table: dict[str, object] | None,
) -> None:
    """Auto-discovery: each session picks one item and claims it first."""
    if arguments.max_sessions < 1:
        print(
            f"Error: {NIGHT_MAXIMUM_SESSIONS_VARIABLE} must be at least 1,"
            f" not {arguments.max_sessions}.",
            file=sys.stderr,
        )
        raise SystemExit(EXIT_CODE_PROTOCOL_FAILURE)
    if arguments.candidates < 1:
        print(
            f"Error: {NIGHT_CANDIDATES_VARIABLE} must be at least 1, not {arguments.candidates}.",
            file=sys.stderr,
        )
        raise SystemExit(EXIT_CODE_PROTOCOL_FAILURE)
    report_orphan_branches(repository_slug=repository_slug, journal=journal)
    sessions_started = 0
    while sessions_started < arguments.max_sessions:
        issues = fetch_candidate_issues(
            repository_slug=repository_slug,
            candidate_limit=arguments.candidates,
            milestone_numbers=milestone_numbers,
        )
        pull_requests = fetch_candidate_pull_requests(
            repository_slug=repository_slug,
            candidate_limit=arguments.candidates,
            milestone_numbers=milestone_numbers,
        )
        if not issues and not pull_requests:
            print("\nNo unclaimed eligible item left - the night is done.")
            journal.log(text="worklist empty - the night is done")
            break
        candidate_description = describe_auto_candidates(
            issues=issues,
            pull_requests=pull_requests,
        )
        print(
            f"\nNight session {sessions_started + 1} of at most"
            f" {arguments.max_sessions}: {len(issues)} issue(s),"
            f" {len(pull_requests)} pull request(s) in the worklist."
        )
        journal.log(
            text=f"session {sessions_started + 1} candidates: {candidate_description}",
        )
        prompt_path = prompt_directory / f"session-{sessions_started + 1}.md"
        prompt_path.write_text(
            build_prompt(
                template=prompt_template,
                placeholder=WORKLIST_PLACEHOLDER,
                replacement=render_auto_worklist(issues=issues, pull_requests=pull_requests),
            ),
            encoding="utf-8",
        )
        journal.log(text=f"session {sessions_started + 1} prompt: {prompt_path}")
        session_started_at = datetime.now(UTC).isoformat()
        exit_code, elapsed_seconds, export_payload = run_developer_session(
            prompt_path=prompt_path,
            maximum_session_turns=arguments.max_turns,
            session_time_limit_seconds=arguments.time_limit,
            session_label=f"session {sessions_started + 1}",
            journal=journal,
            heartbeat_seconds=arguments.heartbeat,
            route=strongest_profile(
                items=[*issues, *pull_requests],
                routing_table=routing_table,
            ),
        )
        sessions_started += 1
        fresh_issues = fetch_candidate_issues(
            repository_slug=repository_slug,
            candidate_limit=arguments.candidates,
            milestone_numbers=milestone_numbers,
        )
        fresh_pull_requests = fetch_candidate_pull_requests(
            repository_slug=repository_slug,
            candidate_limit=arguments.candidates,
            milestone_numbers=milestone_numbers,
        )
        candidate_keys = auto_candidate_keys(issues=issues, pull_requests=pull_requests)
        fresh_keys = auto_candidate_keys(issues=fresh_issues, pull_requests=fresh_pull_requests)
        claimed_keys = candidate_keys - fresh_keys
        claimed_items = describe_claimed_items(
            repository_slug=repository_slug,
            keys=claimed_keys,
        )
        claimed_note = f" (claimed: {', '.join(claimed_items)})" if claimed_items else ""
        export_directory = resolve_export_directory(prompt_path=prompt_path)
        cost_summary = (
            render_cost_summary(export_payload=export_payload)
            if export_payload is not None
            else f"no {SESSION_EXPORT_FILE_NAME} in {export_directory}"
        )
        journal.log(text=f"session {sessions_started}: cost: {cost_summary}")
        for claimed_number in claimed_items:
            post_cost_comment(
                repository_slug=repository_slug,
                issue_number=int(claimed_number.removeprefix("#")),
                comment_text=render_cost_comment(
                    summary_text=cost_summary,
                    export_directory=export_directory,
                ),
            )
        print(
            f"Session {sessions_started}: exit {exit_code}"
            f" in {format_duration(seconds=elapsed_seconds)}{claimed_note}."
        )
        journal.record(
            line=(
                f"Session {sessions_started}: exit {exit_code}"
                f" in {format_duration(seconds=elapsed_seconds)}{claimed_note},"
                f" cost: {cost_summary}"
            ),
            text=(
                f"session {sessions_started}: exit {exit_code}"
                f" after {format_duration(seconds=elapsed_seconds)}{claimed_note},"
                f" cost: {cost_summary}"
            ),
        )
        verify_claimed_escalations(
            repository_slug=repository_slug,
            claimed_keys=claimed_keys,
            session_started_at=session_started_at,
            session_label=f"session {sessions_started}",
            journal=journal,
        )
        if candidate_keys.issubset(fresh_keys):
            # No item was claimed and none disappeared: the next session
            # would get the very same worklist. Stop instead of spinning
            # on it all night.
            print(
                "No candidate was claimed - stopping the loop instead of"
                " retrying the same worklist."
            )
            journal.record(
                line=(
                    "Loop stopped: no candidate was claimed last session"
                    " - the morning audit decides."
                ),
                text=(
                    f"anti-spin stop: no candidate claimed,"
                    f" worklist unchanged: {candidate_description}"
                ),
            )
            break
        journal.log(
            text=(f"anti-spin pass: before={sorted(candidate_keys)} fresh={sorted(fresh_keys)}"),
        )


def run(*, arguments: argparse.Namespace) -> int:
    """Entry point: night directive in (or auto-discovered), report out."""
    if shutil.which(DEVELOPER_CLI_COMMAND) is None:
        print(
            f"Error: {DEVELOPER_CLI_COMMAND} is not on PATH - the unattended"
            " loop needs a signed-in Vibe Code CLI (ADR-0007).",
            file=sys.stderr,
        )
        return EXIT_CODE_PROTOCOL_FAILURE
    repository_slug = resolve_repository_slug()
    milestone_numbers = parse_milestone_list(raw_milestone_list=arguments.milestones)
    journal = NightJournal(log_file=resolve_log_file_path())
    print(f"Verbose trace: {journal.log_file}")
    journal.log(
        text=(
            f"night loop started: mode="
            f"{'explicit' if arguments.issues else 'auto-discovered'}"
            f", repository={repository_slug}"
        ),
    )
    routing_table = load_routing_table()
    journal.log(
        text=(
            "night loop routing: "
            f"{'table loaded' if routing_table is not None else 'disabled (no readable table)'}"
        ),
    )
    prompt_directory = (
        REPOSITORY_ROOT / PROMPTS_DIRECTORY_NAME / time.strftime(RUN_DIRECTORY_FORMAT)
    )
    prompt_directory.mkdir(parents=True, exist_ok=True)
    journal.log(text=f"session prompts: {prompt_directory}")
    if arguments.issues:
        issue_numbers = parse_issue_list(raw_issue_list=arguments.issues)
        prompt_template = load_prompt_template(template_path=PROMPT_TEMPLATE_PATH)
        run_explicit_directive(
            prompt_directory=prompt_directory,
            repository_slug=repository_slug,
            issue_numbers=issue_numbers,
            milestone_numbers=milestone_numbers,
            prompt_template=prompt_template,
            arguments=arguments,
            journal=journal,
            routing_table=routing_table,
        )
    else:
        prompt_template = load_prompt_template(template_path=AUTO_PROMPT_TEMPLATE_PATH)
        run_auto_discovered_sessions(
            prompt_directory=prompt_directory,
            repository_slug=repository_slug,
            milestone_numbers=milestone_numbers,
            prompt_template=prompt_template,
            arguments=arguments,
            journal=journal,
            routing_table=routing_table,
        )
    print("\n=== Night summary ===")
    for result in journal.summary_lines:
        print(f"- {result}")
    print(
        "Morning audit: the docs/worklog/ cards,"
        " the pull requests, and every issue labeled needs-human."
    )
    journal.log(
        text=f"night loop finished: {len(journal.summary_lines)} result line(s) on stdout",
    )
    return EXIT_CODE_ALL_ISSUES_PROCESSED
