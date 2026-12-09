"""Pipeline driver: one pull request, from green head to landed (ADR-0025).

The reviewing side of the loop, as one driver command: given a pull
request whose head is pushed, run the per-commit review walk
(``gabarit review``, ADR-0026), and on its verdict:

- clean: land the branch through the merge driver (``gabarit merge-pr``,
  ADR-0016) - one fast-forward push, nothing rewritten;
- findings: spawn ONE rework session (``.vibe/prompts/rework-session.md``,
  ADR-0025) on the pull request, wait for its CI, and re-run the walk - up
  to the rework-cycle cap (``GABARIT_REWORK_CYCLES``, default 3);
- preconditions unmet (exit 3): wait actively for the head's checks
  (``gh pr checks --watch --fail-fast``, ADR-0006), then re-run the walk
  once; a head that stays red or pending parks honestly;
- protocol failure (exit 2): park and label the pull request
  ``needs-human`` - a blocker is reported, never routed around.

The pipeline never rewrites anything itself: history surgery belongs to
the rework session alone, and the merge belongs to the merge driver
alone. It is honest glue: it reads verdicts, spends sessions, and
records every decision as ONE verdict comment on the pull request -
written without the lines the merge gate and the sync gate parse back
(issues #41, #50), and without the ``#N`` syntax, so no loop ever
re-queues its own verdict as a reference.

Admission is fail-closed: the pull request must be open, target
``daily`` (a pull request stacked on another branch parks until its
base lands - the base change retargets it onto ``daily``), and carry
its head branch in THIS repository - never a fork: working a fork's
branch would run a stranger's code in the sessions.
"""

import argparse
import os
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

from gabarit import merge, review, sessions
from gabarit._shared import (
    EXIT_CODE_CRITERIA_UNMET,
    EXIT_CODE_PROTOCOL_FAILURE,
    EXIT_CODE_SUCCESS,
    REPOSITORY_ROOT,
    fetch_pull_request,
    parse_backing_issue_number,
    resolve_repository_slug,
    try_gh,
)
from gabarit.sessions import SessionJournal

if TYPE_CHECKING:
    from collections.abc import Callable

PIPELINE_VERDICT_HEADER = "## Pipeline verdict"
REWORK_PROMPT_TEMPLATE_PATH = ".vibe/prompts/rework-session.md"
PULL_REQUEST_PLACEHOLDER = "{{pull_request}}"
REWORK_CYCLES_VARIABLE = "GABARIT_REWORK_CYCLES"
PIPELINE_LOG_FILE_VARIABLE = "PIPELINE_LOG_FILE"
DEFAULT_PIPELINE_LOG_FILE_NAME = ".pipeline/pipeline.log"
SESSIONS_DIRECTORY_NAME = ".pipeline/sessions"
DAILY_BRANCH_NAME = "daily"
NEEDS_HUMAN_LABEL_NAME = "needs-human"
DEFAULT_MAXIMUM_REWORK_CYCLES = 3
REVIEW_PRECONDITIONS_UNMET = 3  # the review driver's own code, re-stated for the cycle logic


def render_pull_request_section(
    *,
    pull_request: dict[str, object],
    pr_number: int,
) -> str:
    """Render the pull request as the rework prompt's subject section.

    The session owns the history surgery on this exact pull request:
    the section names its head branch and its body verbatim, so the
    rework session reads one document, not a summary.
    """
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
        f"This pull request (branch `{head_ref}`{backing_clause}) carries"
        " the work this session must address.\n\n"
        f"{body_text}"
    )


@dataclass
class PipelineOutcome:
    """One pipeline run's end state: exit code, merge state, verdict lines."""

    exit_code: int
    merged: bool = False
    verdict_lines: list[str] = field(default_factory=list)


def resolve_pipeline_log_path() -> Path:
    """Resolve the pipeline trace location; stdout stays for the human."""
    configured_path = os.environ.get(PIPELINE_LOG_FILE_VARIABLE, "").strip()
    log_file = Path(configured_path) if configured_path else Path(DEFAULT_PIPELINE_LOG_FILE_NAME)
    if log_file.is_absolute():
        return log_file
    return REPOSITORY_ROOT / log_file


def read_maximum_rework_cycles() -> int:
    """Read ``GABARIT_REWORK_CYCLES``; an invalid value fails closed."""
    return sessions.read_integer_setting(
        variable_name=REWORK_CYCLES_VARIABLE,
        default_value=DEFAULT_MAXIMUM_REWORK_CYCLES,
    )


def head_lives_in_this_repository(*, pull_request: dict[str, object]) -> bool:
    """Tell whether the head branch belongs to this repository.

    A fork's pull request carries a different repository under
    ``head.repo``; a same-repository branch carries the same full name
    as the base. Anything unreadable is a fork: fail closed, a
    stranger's branch never runs in the sessions.
    """
    head_container = pull_request.get("head")
    base_container = pull_request.get("base")
    head_repo = head_container.get("repo") if isinstance(head_container, dict) else None
    base_repo = base_container.get("repo") if isinstance(base_container, dict) else None
    if not isinstance(head_repo, dict) or not isinstance(base_repo, dict):
        return False
    head_full_name = head_repo.get("full_name")
    base_full_name = base_repo.get("full_name")
    if not isinstance(head_full_name, str) or not isinstance(base_full_name, str):
        return False
    return head_full_name == base_full_name


def evaluate_admission(*, pull_request: dict[str, object]) -> str | None:
    """Return the admission refusal reason, or None when admitted.

    A pull request is admitted when it is open, targets ``daily`` and
    carries its head branch in this repository. Everything else parks
    with the reason named - never an error, a parked pull request is
    the honest state.
    """
    state = pull_request.get("state")
    if state != "open":
        return f"the pull request is {state if isinstance(state, str) else 'unknown'}"
    base_container = pull_request.get("base")
    base_ref = base_container.get("ref") if isinstance(base_container, dict) else None
    if base_ref != DAILY_BRANCH_NAME:
        return (
            "the pull request targets"
            f" `{base_ref if isinstance(base_ref, str) else 'unknown'}`, not"
            f" `{DAILY_BRANCH_NAME}` - it parks until its base lands and"
            " retargets it"
        )
    if not head_lives_in_this_repository(pull_request=pull_request):
        return "the head branch does not live in this repository - a fork is never worked"
    return None


def load_rework_template(*, template_path: Path | None = None) -> str:
    """Load the rework session prompt template; absent is a protocol failure.

    The template is the rework session's contract (ADR-0025): a
    pipeline that cannot find it has no rework actor to spend, and
    says so instead of improvising one.
    """
    resolved_path = (
        template_path
        if template_path is not None
        else REPOSITORY_ROOT / REWORK_PROMPT_TEMPLATE_PATH
    )
    if not resolved_path.is_file():
        print(
            f"Error: the rework session template is missing: {resolved_path}"
            " (ADR-0025) - the pipeline cannot spawn a rework session.",
            file=sys.stderr,
        )
        raise SystemExit(EXIT_CODE_PROTOCOL_FAILURE)
    return resolved_path.read_text(encoding="utf-8")


def build_rework_prompt(
    *,
    template_text: str,
    pull_request: dict[str, object],
    pr_number: int,
) -> str:
    """Render the rework prompt: the template plus the pull request section."""
    return sessions.build_prompt(
        template=template_text,
        placeholder=PULL_REQUEST_PLACEHOLDER,
        replacement=render_pull_request_section(
            pull_request=pull_request,
            pr_number=pr_number,
        ),
    )


def spawn_rework_session(
    *,
    pull_request: dict[str, object],
    pr_number: int,
    cycle_index: int,
    journal: SessionJournal,
    maximum_session_turns: int,
    session_time_limit_seconds: int,
    heartbeat_seconds: int,
    template_path: Path | None = None,
) -> int:
    """Spawn one rework session on the pull request; return its exit code.

    The session runs on the shared session budgets, with its prompt kept
    beside the pipeline trace for the audit. The session owns the
    branch rewrite and its own honest comments; this function is only
    the spender.
    """
    template_text = load_rework_template(template_path=template_path)
    run_directory = (
        REPOSITORY_ROOT
        / SESSIONS_DIRECTORY_NAME
        / time.strftime(sessions.RUN_DIRECTORY_FORMAT)
    )
    run_directory.mkdir(parents=True, exist_ok=True)
    prompt_path = run_directory / f"pr-{pr_number}-rework-{cycle_index}.md"
    prompt_path.write_text(
        build_rework_prompt(
            template_text=template_text,
            pull_request=pull_request,
            pr_number=pr_number,
        ),
        encoding="utf-8",
    )
    journal.log(text=f"pull request {pr_number}: rework prompt: {prompt_path}")
    exit_code, _, _ = sessions.run_developer_session(
        prompt_path=prompt_path,
        maximum_session_turns=maximum_session_turns,
        session_time_limit_seconds=session_time_limit_seconds,
        session_label=f"pull request {pr_number} rework cycle {cycle_index}",
        journal=journal,
        heartbeat_seconds=heartbeat_seconds,
    )
    return exit_code


def wait_for_checks(*, pr_number: int) -> int:
    """Wait actively for the head's checks; return the watch exit code."""
    completed_process = try_gh(
        arguments=["pr", "checks", str(pr_number), "--watch", "--fail-fast"],
    )
    return completed_process.returncode


def run_review_driver(*, pr_number: int) -> int:
    """Run the review walk on the pull request; a crash is a protocol failure."""
    try:
        return review.run_review(arguments=_review_arguments(pr_number=pr_number))
    except SystemExit as driver_exit:
        print(f"Review driver failed: exit {driver_exit.code}.", file=sys.stderr)
        return EXIT_CODE_PROTOCOL_FAILURE


def run_merge_driver(*, pr_number: int) -> int:
    """Land the reviewed head through the merge driver; crash = failure."""
    try:
        return merge.run(arguments=_merge_arguments(pr_number=pr_number))
    except SystemExit as driver_exit:
        print(f"Merge driver failed: exit {driver_exit.code}.", file=sys.stderr)
        return EXIT_CODE_PROTOCOL_FAILURE


def _review_arguments(*, pr_number: int) -> argparse.Namespace:
    """The review driver's arguments, as the CLI would parse them."""
    return argparse.Namespace(pr_number=pr_number)


def _merge_arguments(*, pr_number: int) -> argparse.Namespace:
    """The merge driver's arguments, with the walk's own report files."""
    return argparse.Namespace(
        pr_number=pr_number,
        report_file=merge.DEFAULT_REPORT_FILE_NAME,
        context_file=merge.DEFAULT_CONTEXT_FILE_NAME,
    )


def park(
    *,
    exit_code: int,
    verdict_lines: list[str],
) -> PipelineOutcome:
    """One parked end state: the pull request waits, honestly."""
    return PipelineOutcome(exit_code=exit_code, merged=False, verdict_lines=verdict_lines)


def process_pull_request(
    *,
    pr_number: int,
    pull_request: dict[str, object],
    journal: SessionJournal,
    maximum_rework_cycles: int,
    maximum_session_turns: int,
    session_time_limit_seconds: int,
    heartbeat_seconds: int,
    template_path: Path | None = None,
    on_stage: Callable[[str], None] | None = None,
) -> PipelineOutcome:
    """Run one pull request through the review-rework-merge cycle.

    The cycle is bounded by ``maximum_rework_cycles`` rework sessions;
    the walk itself runs at most once more than that. Every end state
    is a verdict, never an exception: a parked pull request with its
    reason on the record is the honest state (ADR-0025). ``on_stage``
    is the caller's progress mirror - the loop posts each stage
    transition on its control issue; None means no mirror.
    """

    def stage(stage_text: str) -> None:
        """Report one stage transition when a mirror is attached."""
        if on_stage is not None:
            on_stage(stage_text)

    refusal_reason = evaluate_admission(pull_request=pull_request)
    if refusal_reason is not None:
        journal.log(text=f"pull request {pr_number}: parked: {refusal_reason}")
        return park(
            exit_code=EXIT_CODE_CRITERIA_UNMET,
            verdict_lines=[f"Admission refused: {refusal_reason}."],
        )
    for cycle_index in range(maximum_rework_cycles + 1):
        stage(f"review walk {cycle_index + 1}")
        review_exit = run_review_driver(pr_number=pr_number)
        journal.log(
            text=f"pull request {pr_number}: review exit {review_exit} (cycle {cycle_index + 1})",
        )
        if review_exit == EXIT_CODE_SUCCESS:
            stage("merging the reviewed head")
            merge_exit = run_merge_driver(pr_number=pr_number)
            journal.log(text=f"pull request {pr_number}: merge exit {merge_exit}")
            if merge_exit == EXIT_CODE_SUCCESS:
                return PipelineOutcome(
                    exit_code=EXIT_CODE_SUCCESS,
                    merged=True,
                    verdict_lines=["The reviewed head landed on daily, branch deleted."],
                )
            return park(
                exit_code=EXIT_CODE_CRITERIA_UNMET,
                verdict_lines=[
                    f"The merge driver refused the landing (exit {merge_exit}) -"
                    " the pull request waits on its own criteria.",
                ],
            )
        if review_exit == EXIT_CODE_CRITERIA_UNMET:
            if cycle_index >= maximum_rework_cycles:
                return park(
                    exit_code=EXIT_CODE_CRITERIA_UNMET,
                    verdict_lines=[
                        f"Findings still stand after {maximum_rework_cycles}"
                        " rework cycle(s) - the pull request parks for a human.",
                    ],
                )
            stage(f"rework session {cycle_index + 1}")
            rework_exit = spawn_rework_session(
                pull_request=pull_request,
                pr_number=pr_number,
                cycle_index=cycle_index + 1,
                journal=journal,
                maximum_session_turns=maximum_session_turns,
                session_time_limit_seconds=session_time_limit_seconds,
                heartbeat_seconds=heartbeat_seconds,
                template_path=template_path,
            )
            journal.log(
                text=f"pull request {pr_number}: rework cycle {cycle_index + 1} exit {rework_exit}",
            )
            if rework_exit != EXIT_CODE_SUCCESS:
                return park(
                    exit_code=EXIT_CODE_CRITERIA_UNMET,
                    verdict_lines=[
                        f"The rework session exited {rework_exit} - read its state"
                        " comment on this pull request; the review is not re-paid"
                        " on a head nobody vouches for.",
                    ],
                )
            stage("waiting for the reworked head's checks")
            if wait_for_checks(pr_number=pr_number) != EXIT_CODE_SUCCESS:
                return park(
                    exit_code=EXIT_CODE_CRITERIA_UNMET,
                    verdict_lines=[
                        "The reworked head's checks did not conclude success -"
                        " the pull request parks on its CI verdict.",
                    ],
                )
            continue
        if review_exit == REVIEW_PRECONDITIONS_UNMET:
            stage("waiting for the head's checks")
            if wait_for_checks(pr_number=pr_number) != EXIT_CODE_SUCCESS:
                return park(
                    exit_code=EXIT_CODE_CRITERIA_UNMET,
                    verdict_lines=[
                        "The review never started: the head's checks did not"
                        " conclude success - the pull request parks, re-run the"
                        " pipeline once they do.",
                    ],
                )
            continue
        return park(
            exit_code=EXIT_CODE_PROTOCOL_FAILURE,
            verdict_lines=[
                "The review driver failed on a protocol error - labeled"
                " needs-human; a blocker is reported, never routed around.",
            ],
        )
    return park(
        exit_code=EXIT_CODE_CRITERIA_UNMET,
        verdict_lines=["The cycle budget is spent - the pull request parks for a human."],
    )


def render_verdict_comment(*, pr_number: int, outcome: PipelineOutcome) -> str:
    """Render the verdict comment; never the merge gate's lines, never ``#N``.

    The comment carries the pipeline's own header - distinct from the
    review report's, which the merge gate parses - and names the pull
    request without the reference syntax, so no loop mistakes a
    verdict for a directive.
    """
    lines = [
        PIPELINE_VERDICT_HEADER,
        "",
        f"Pipeline on pull request {pr_number} ends"
        f" {'merged' if outcome.merged else 'parked'}.",
        "",
        *outcome.verdict_lines,
    ]
    return "\n".join(lines) + "\n"


def post_verdict_comment(
    *,
    repository_slug: str,
    pr_number: int,
    comment_text: str,
) -> None:
    """Post the verdict on the pull request; warn on failure, never block."""
    completed_process = try_gh(
        arguments=["pr", "comment", str(pr_number), "--body", comment_text],
    )
    if completed_process.returncode != EXIT_CODE_SUCCESS:
        print(
            f"Warning: could not post the pipeline verdict on pull request"
            f" {pr_number}: {completed_process.stderr.strip()}",
            file=sys.stderr,
        )


def apply_needs_human_label(*, repository_slug: str, pr_number: int) -> None:
    """Label the pull request needs-human; warn on failure, never block."""
    completed_process = try_gh(
        arguments=["pr", "edit", str(pr_number), "--add-label", NEEDS_HUMAN_LABEL_NAME],
    )
    if completed_process.returncode != EXIT_CODE_SUCCESS:
        print(
            f"Warning: could not label pull request {pr_number}"
            f" {NEEDS_HUMAN_LABEL_NAME}: {completed_process.stderr.strip()}",
            file=sys.stderr,
        )


def register(subparsers: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    """Register the pipeline subcommand."""
    subparser = subparsers.add_parser(
        "pipeline",
        help="Run one pull request from green head to landed: review, rework, merge (ADR-0025).",
        description=(
            "Run one pull request from green head to landed:"
            " review, rework, merge (ADR-0025)."
        ),
    )
    subparser.add_argument(
        "--pr-number",
        type=int,
        required=True,
        help="Number of the pull request to process.",
    )
    subparser.add_argument(
        "--max-rework-cycles",
        type=int,
        default=read_maximum_rework_cycles(),
        help=f"Maximum rework sessions before parking (default {DEFAULT_MAXIMUM_REWORK_CYCLES}).",
    )
    subparser.add_argument(
        "--max-turns",
        type=int,
        default=sessions.read_integer_setting(
            variable_name=sessions.MAX_TURNS_VARIABLE,
            default_value=sessions.DEFAULT_MAXIMUM_SESSION_TURNS,
        ),
        help="Maximum assistant turns per rework session.",
    )
    subparser.add_argument(
        "--time-limit",
        type=int,
        default=sessions.read_integer_setting(
            variable_name=sessions.SESSION_TIME_LIMIT_VARIABLE,
            default_value=sessions.DEFAULT_SESSION_TIME_LIMIT_SECONDS,
        ),
        help="Time limit per rework session, in seconds.",
    )
    subparser.add_argument(
        "--heartbeat",
        type=int,
        default=sessions.read_integer_setting(
            variable_name=sessions.HEARTBEAT_VARIABLE,
            default_value=sessions.DEFAULT_SESSION_HEARTBEAT_SECONDS,
        ),
        help="Seconds between 'still running' trace entries per rework session (0 disables it).",
    )
    subparser.set_defaults(runner=run)


def run(*, arguments: argparse.Namespace) -> int:
    """Entry point: admit, cycle, verdict; the outcome is the exit code."""
    repository_slug = resolve_repository_slug()
    pull_request = fetch_pull_request(
        repository_slug=repository_slug,
        pull_request_number=arguments.pr_number,
    )
    journal = SessionJournal(log_file=resolve_pipeline_log_path())
    outcome = process_pull_request(
        pr_number=arguments.pr_number,
        pull_request=pull_request,
        journal=journal,
        maximum_rework_cycles=arguments.max_rework_cycles,
        maximum_session_turns=arguments.max_turns,
        session_time_limit_seconds=arguments.time_limit,
        heartbeat_seconds=arguments.heartbeat,
        on_stage=getattr(arguments, "on_stage", None),
    )
    journal.log(
        text=f"pull request {arguments.pr_number}: pipeline exit {outcome.exit_code}",
    )
    post_verdict_comment(
        repository_slug=repository_slug,
        pr_number=arguments.pr_number,
        comment_text=render_verdict_comment(
            pr_number=arguments.pr_number,
            outcome=outcome,
        ),
    )
    if outcome.exit_code == EXIT_CODE_PROTOCOL_FAILURE:
        apply_needs_human_label(
            repository_slug=repository_slug,
            pr_number=arguments.pr_number,
        )
    state = "merged" if outcome.merged else "parked"
    print(f"Pull request {arguments.pr_number}: {state} (exit {outcome.exit_code}).")
    return outcome.exit_code
