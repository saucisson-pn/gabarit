"""Local review orchestrator: one reviewer session per commit (ADR-0006).

``review`` runs on the developer machine, on the pull request branch
checkout: it fetches the pull request through ``gh``, checks the
preconditions (local HEAD pushed, clean tree, CI green on the head),
then reviews the pull request COMMIT BY COMMIT. The developer agent
is expected to have reworked the branch first so each commit explains
itself (one idea, a Conventional Commit message), and
``make probe-merge`` attests every commit green. For each commit the
driver builds one deterministic bundle - the rules corpus, the pull
request goal, that commit's own message, and that commit's diff - and
runs one isolated reviewer session over it (the session machinery
lives in ``gabarit/session.py``): the commit message states what the
commit does, and the reviewer judges the diff against that stated
intent. Nothing else enters the prompt - apart from the local
machine gate's run record when it attests the head under review
(issue #191): context isolation is enforced by construction,
not by prompt discipline.

The checklist is the closed universe of findings (ADR-0026): the
driver refuses a finding that cites no rule or lives outside the
diff under review - not counted, named in a warning on the record.

Before the per-commit sessions run, the driver verifies the pull
request goal's own mechanical claims: every backticked path-like
token the goal cites must exist in the head tree, and every "lands
with issue #N" claim must name a closed item - a violated or
unverifiable claim is one finding in the aggregated report,
fail closed, whatever the commits look like (issue #20).

After the per-commit sessions, the walk closes with one composition
pass (engineering rule H5): one final isolated session sees the whole
sequence - the commit walk, every per-commit finding, and the whole
base-to-head diff - and judges what one-commit isolation cannot: the
goal at the head state, one commit undoing another, the
pull-request-level checklist items. It may supersede a per-commit
finding the head dissolves: the supersession cites its head evidence,
the finding stays on the record and stops counting toward the merge
gate, and a supersession the walk cannot resolve is a warning under
which the finding stands - fail closed (issue #50).

Setting ``GABARIT_INCREMENTAL_REVIEW`` (default off, draft ADR-0021,
engineering-rules N1) makes the same walk incremental (issue #139):
every clean commit is checkpointed by full SHA after its session, a
resumed run re-uses the checkpointed prefix and pays only the
unreviewed suffix, the walk stops at the first commit carrying ANY
finding - a progress comment posts that commit's findings at once,
never a verdict - and a commit slot's fix cycles are counted in the
checkpoint store for the record only: a faulted slot is reworked
until it passes, no count ever parks it (owner directive of
2026-12-09, issue #185). The stop comment
deliberately carries none of the merge gate's parsing lines: the
aggregated report of the completed walk stays the only gate record.

The reviewer never re-reads the registry raw. Before a slot's session
the driver reads the pull request's own comment history - the public
registry - extracts the earlier stop comments that concern this one
commit slot, and freezes them into a bundle section: the findings of
every previous fix cycle, verbatim. The next review of a rewritten
slot sees its own past judgments and the current diff, and nothing
else (ADR-0026: the registry is the memory, the driver is the
editor).

One primitive serves the assembly loop (ADR-0026):
``gabarit review-commit`` posts the birth verdict of the local
HEAD - one isolated session over the commit's own bundle, the
closure applied, the findings and refusals on the pull request.
It is not a walk, not the aggregated report, and it carries none
of the merge gate's lines: the full walk over the assembled
branch stays the only gate record.

Setting ``GABARIT_ASSEMBLY_REVIEW`` (default off, draft
ADR-0021, engineering-rules N1) turns the incremental walk into
the fallback of the assembly loop: the registry's birth verdicts
are consumed by full SHA - a commit whose birth verdict is clean
is never re-paid, a commit whose verdict carries findings stops
the walk with those findings, and a rewritten commit (its SHA
changed) loses its verdict and is reviewed fresh. The walk, not
the verdicts, stays the only gate record.

Setting ``GABARIT_REBASE_FIRST`` (default off, draft ADR-0022,
engineering-rules N1) adds one precondition to the same entry: a head
whose merge-base with the fetched base ref is not that ref's tip is
refused before any reviewer session runs (exit 3, preconditions
unmet) - the merge lands only a fast-forward of the reviewed head
(ADR-0016), so a stale base wastes the whole walk, and the rebase
that follows voids every SHA of the coverage record.

Setting ``GABARIT_REVIEW_BATCH`` (default off, ADR-0021 draft
amendment, owner directive of 2026-12-15, chat; engineering-rules
N1) batches the walk's reviewer sessions: consecutive commits that
each need a session share ONE session while their summed probe
count (additions plus deletions, tests excluded) stays within
``GABARIT_REVIEW_BATCH_MAX_LINES`` (default 350) - the measured
session cost is fixed per session, not per line, so the cap buys
the flat zone whole. Every finding names its commit by full SHA,
the checklist closure runs per member against that member's diff
(ADR-0026), and the stop is the batch's: the first faulty member
stops the walk, every faulty member's findings are on the stop
comment's record, and the members before it are checkpointed
clean. Flag off, the walk is byte-for-byte the previous behavior.

The default walk holds the same prefix contract through the registry
(Decision 1, extended): before any session is paid, the driver reads
the pull request's last aggregated report - the record, not a local
store - and refuses (exit 3) when a commit that report judged clean
is not the same commit at the same position of the current walk. A
clean-reviewed commit has no legitimate rewrite: a standing cure
belongs to the single ``Review-Fix:`` trailer commit, which amends
at the head without touching the prefix; commits at or after the
first faulted slot are rework territory, a moved walk base is a
rebase (ADR-0022), and the explicit reset
(``GABARIT_REVIEW_RESET=1``, Decision 3) voids the guard and posts
the reset comment on the record.

Before any reviewer session is paid, the walk measures every commit
against R8's per-commit size budget (the probe's own count:
additions plus deletions, tests excluded): over the budget the walk
warns - the Size-Exception trailer is the auditable escape - and
over twice the budget the review is refused outright, because a
reviewer session over a multi-thousand-line diff is the dominant
source of non-JSON answers (it pages the bundle and runs out of
turns before writing one).

The same door measures the whole walk against R8's pull-request
size budget - the probe's own count summed over the walk, tests
excluded: over the budget the walk warns, over twice the budget the
review is refused outright, and the auditable escape either way is
the body's declared split, a `## PR-level size` section (the
checklist's "split proposed in the body", made mechanical).

Every count is recomputed locally (never trusted from a session);
the aggregated report (one section per commit, the composition pass,
and totals) is what
the merge driver gates on, bound to this pull request and this head
by ``.review/review-context.json`` (ADR-0005) AND by the binding the
report payload itself carries - ``pr_number`` and ``head_sha``
written with the counts, at aggregation time, so a binding exists
exactly when a verdict does (issue #41). The posted comment declares
the reviewed head and the reviewed base-to-head walk in lines the merge
driver and the main sync gate read back: the record
on the pull request, not the local directory, gates the merge.
A comment with one block per commit and one for the composition pass
is posted on the pull request -
a posting failure warns and never masks the verdict, but a merge
with no posted report covering the current head is refused.
The reviewer's models are routed per
pull request and role (ADR-0014): commit, batch and birth reviews use
``commit_profile``, the composition pass uses ``composition_profile``,
and legacy ``core_profile`` tables remain valid. Only an all-mechanical
change surface reviews on the cheap profile; ``REVIEWER_MODEL`` keeps
the last word for both roles. Both chosen models are printed, posted,
and recorded in the report and the review context.
Exit codes: 0 zero findings, 1 at least one finding, 2 protocol
failure, 3 preconditions unmet (the head was not pushed, CI had not
concluded on it, a commit is over twice R8's per-commit size budget,
the walk is over twice R8's pull-request size budget, or the
clean-reviewed prefix of the last report was rewritten - not a
verdict, not an attempt).

Stdlib only, even for the GitHub transport: ``gh`` is called over
subprocess, never an HTTP client (ADR-0001).
"""

import fnmatch
import json
import os
import re
import shutil
import sys
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Literal, cast

from gabarit import probe, rebase_first, session
from gabarit._shared import (
    EXIT_CODE_CRITERIA_UNMET,
    EXIT_CODE_PROTOCOL_FAILURE,
    EXIT_CODE_SUCCESS,
    REPOSITORY_ROOT,
    ModelProfile,
    extract_head_sha,
    fetch_check_runs,
    fetch_pull_request,
    item_label_names,
    load_routing_table,
    parse_model_profiles,
    resolve_repository_slug,
    review_path_excludes,
    run_git,
    section_string_list,
    try_gh,
)
from gabarit.sessions import read_flag_setting

if TYPE_CHECKING:
    import argparse
    from collections.abc import Callable, Mapping, Sequence
    from pathlib import Path

REVIEW_DIRECTORY = REPOSITORY_ROOT / ".review"
RULES_DOCUMENT_PATH = REPOSITORY_ROOT / "docs/rules.md"
ENGINEERING_RULES_DOCUMENT_PATH = REPOSITORY_ROOT / "docs/engineering-rules.md"
GATE_RECORD_PATH = REPOSITORY_ROOT / ".gates" / "last-run.json"
DECISIONS_DIRECTORY_PATH = REPOSITORY_ROOT / "docs/decisions"
SECTION_SEPARATOR = "\n\n---\n\n"
NO_DESCRIPTION_TEXT = "No pull request description was provided."
BACKTICKED_TOKEN_RE = re.compile(r"`([^`\n]+)`")
PATH_LIKE_TOKEN_RE = re.compile(r"^[A-Za-z0-9_.\-/]+\.[A-Za-z0-9]{1,12}$")
LANDED_CLAIM_RE = re.compile(r"land(?:s|ed)? with issue #(\d+)", re.IGNORECASE)
GOAL_EVIDENCE_FILE = "pull-request-goal.md"
GOAL_FINDING_RULE = "evidence-truthfulness (issue #20)"
COMPOSITION_BUNDLE_FILE_NAME = "composition-bundle.md"
COMPOSITION_SECTION_TITLE = "COMMIT WALK AND PER-COMMIT FINDINGS"
COMPOSITION_SECTION_LABEL = "Composition pass over the commit walk (H5)"
SHORT_SHA_LENGTH = 12
ReviewerRole = Literal["commit", "pr"]
EXIT_CODE_FAILURE = EXIT_CODE_CRITERIA_UNMET  # local alias: a bundle component is missing
EXIT_CODE_PRECONDITIONS_UNMET = 3  # the review never started: not a verdict, not an attempt
INCREMENTAL_REVIEW_VARIABLE = "GABARIT_INCREMENTAL_REVIEW"
ASSEMBLY_REVIEW_VARIABLE = "GABARIT_ASSEMBLY_REVIEW"
REVIEW_RESET_VARIABLE = "GABARIT_REVIEW_RESET"
# The batched walk (ADR-0021 draft amendment, owner directive of
# 2026-12-15, chat): consecutive commits share one reviewer session
# while their summed diff stays under the cap - the session cost is
# fixed per session, not per line, so the cap spends it where the
# measured flat zone ends. Default off (engineering-rules N1).
REVIEW_BATCH_VARIABLE = "GABARIT_REVIEW_BATCH"
REVIEW_BATCH_MAX_LINES_VARIABLE = "GABARIT_REVIEW_BATCH_MAX_LINES"
DEFAULT_REVIEW_BATCH_MAX_LINES = 350  # the owner's cap: one lot, at most 350 changed lines
REVIEW_RESET_COMMENT_HEADER = "## Review driver reset"
REVIEW_FIX_TRAILER = "Review-Fix:"
CHECKPOINT_DIRECTORY_NAME = "checkpoints"
CHECKPOINT_FILE_TEMPLATE = "pr-{pull_request_number}.json"
PROGRESS_COMMENT_HEADER = "## Review driver progress (incremental walk, ADR-0021 draft)"
# Historical: cap comments posted before the no-cap directive
# (issue #185) stay readable registry memory; the writer is gone.
PROGRESS_CAP_HEADER = "## Review driver progress - fix-cycle cap reached (ADR-0021 draft)"
COMMENT_REGISTRY_PAGE_SIZE = 100  # one page of stop comments is a long fix history
MEMORY_SECTION_TITLE = "PREVIOUS REVIEWS OF THIS SLOT (FROZEN BY THE DRIVER)"
BIRTH_VERDICT_HEADER = "## Reviewer agent birth verdict (one commit, ADR-0026)"
FINDING_TABLE_CELL_COUNT = 3  # a verdict table row is location | rule | evidence
# The registry prefix contract (Decision 1, extended to every walk):
# the last aggregated report names the commits the sessions already
# judged clean, and the registry is the record - a rewrite of that
# clean prefix is refused before any session is re-paid.
REPORT_COMMENT_HEADER = "## Reviewer agent report"
REPORT_WALK_LINE_RE = re.compile(
    r"^Reviewed walk: `([0-9a-f]{7,40})\.\.\.([0-9a-f]{7,40})` \(\d+ commit\(s\)\)\.$"
)
REPORT_COMMIT_SECTION_RE = re.compile(r"^### Commit ([0-9a-f]{7,40}):")
REPORT_FINDINGS_LINE_RE = re.compile(r"^-\s*\*\*Findings\*\*:\s*(\d+)")
# The per-commit size edge gates the review at the door (R8): a
# commit over R8's budget is the dominant cause of a reviewer
# session that ends without a JSON answer - the session pages the
# bundle and runs out of turns - so every commit is measured BEFORE
# any session is paid. Over the budget (the probe's own edge) the
# walk proceeds with a warning: the Size-Exception trailer is the
# auditable escape and the reviewer session judges its honesty.
# Over twice the budget the review is refused outright: a session
# over a multi-thousand-line diff answers in prose or not at all,
# whatever the trailer says, and the remedy is the same - split the
# commit.
SIZE_WARNING_LINES = probe.SIZE_BUDGET_LINES
SIZE_REFUSAL_LINES = 2 * probe.SIZE_BUDGET_LINES
# The walk-level size edge (R8): the pull-request budget the
# checklist carries - the probe's own count summed over the walk,
# tests excluded - gates the whole walk at the same door. The
# auditable escape is the body's declared split: a `## PR-level
# size` section (the checklist's "split proposed in the body", made
# mechanical).
PR_SIZE_SECTION_MARKER = "## PR-level size"
PR_SIZE_WARNING_LINES = probe.SIZE_BUDGET_LINES
PR_SIZE_REFUSAL_LINES = 2 * probe.SIZE_BUDGET_LINES


@dataclass(frozen=True)
class CommitReview:
    """One commit's verified review result."""

    sha: str
    subject: str
    findings: list[session.ReviewFinding]


@dataclass(frozen=True)
class CommitWalkEntry:
    """One commit of the walk, as the composition pass sees it.

    ``message`` is the full commit message: the composition session
    reads the whole sequence of stated intents, not isolated subjects.
    """

    sha: str
    subject: str
    message: str


@dataclass(frozen=True)
class CommitWalkOutcome:
    """One walk's result: the clean reviews, the walk, and the stop.

    ``stopped_index`` and ``stopped_review`` name the commit the
    incremental walk stopped at (None: the walk completed). The
    stopped commit is never part of ``commit_reviews``: its review is
    a stop, not a checkpoint - the fixed replacement is reviewed
    fresh under its own SHA (issue #139). ``refused_findings`` names
    the findings the checklist closure refused (ADR-0026): they
    never gate and never checkpoint. ``stopped_batch`` carries every
    faulty member of the stopping batch, in walk order (a one-commit
    stop carries one): the batched walk never drops a finding a
    session saw - the registry is the memory (ADR-0026).
    """

    commit_reviews: list[CommitReview]
    walk: list[CommitWalkEntry]
    stopped_index: int | None
    stopped_review: CommitReview | None
    refused_findings: list[str]
    stopped_batch: tuple[CommitReview, ...] = ()


@dataclass(frozen=True)
class SlotReviewRecord:
    """One earlier stop of a commit slot, frozen from the registry.

    ``fix_cycle`` is the stop's cycle number, ``short_sha`` the
    slot's commit SHA at the time (the slot is positional; SHAs
    change with every fix), and ``findings`` the parsed findings,
    verbatim.
    """

    fix_cycle: int
    short_sha: str
    findings: list[session.ReviewFinding]


@dataclass(frozen=True)
class IncrementalWalkState:
    """One pull request's incremental-walk checkpoint state (issue #139).

    ``checkpoint_path`` is None when the flag is off: the default walk
    never touches the store. The state is data, not a verdict - the
    report binding of issue #41 still lives exactly when the report does.
    """

    checkpoint_path: Path | None
    pull_request_number: int
    walk_base_sha: str
    fix_cycles: dict[str, int]
    resume_reviews: Sequence[CommitReview] = ()


@dataclass(frozen=True)
class WalkInputs:
    """A walk's optional inputs: the incremental-mode flag and state, the registry context."""

    incremental: bool = False
    incremental_state: IncrementalWalkState | None = None
    registry_comments: Sequence[Mapping[str, object]] | None = None
    birth_verdicts: dict[str, list[session.ReviewFinding]] | None = None


@dataclass(frozen=True)
class ReviewReportContext:
    """One report's identity and evidence: pull request, head, walk, findings."""

    commit_reviews: Sequence[CommitReview]
    goal_findings: Sequence[session.ReviewFinding]
    composition_findings: Sequence[session.ReviewFinding]
    refused_findings: Sequence[str]
    reviewer_model: str
    profile_note: str
    pull_request_number: int
    head_sha: str
    walk_base_sha: str
    composition_reviewer_model: str = ""
    composition_profile_note: str = ""


def read_text_file(*, path: Path) -> str:
    """Read one text file, failing loudly on a missing bundle component."""
    if not path.is_file():
        print(f"Error: bundle component missing: {path}", file=sys.stderr)
        raise SystemExit(EXIT_CODE_FAILURE)
    return path.read_text(encoding="utf-8")


def collect_decisions() -> list[tuple[str, str]]:
    """Return every ADR as (title, content), in numeric order."""
    decision_paths = sorted(DECISIONS_DIRECTORY_PATH.glob("adr-*.md"))
    decisions: list[tuple[str, str]] = []
    for decision_path in decision_paths:
        decision_title = decision_path.stem.replace("-", " ").capitalize()
        decisions.append((decision_title, decision_path.read_text(encoding="utf-8")))
    return decisions


def render_bundle(
    *,
    diff_text: str,
    description_text: str,
    decisions: Sequence[tuple[str, str]],
    commit_section: str | None = None,
    commit_section_title: str = "COMMIT UNDER REVIEW",
    memory_section: str | None = None,
    gate_record_text: str | None = None,
) -> str:
    """Assemble the bundle sections in a fixed, deterministic order.

    The optional gate record - the local machine gate's attestation of
    this head (issue #191) - sits before the commit; the optional
    memory section - the slot's frozen previous reviews (ADR-0026) -
    sits between the commit and its diff: the reviewer reads what this
    slot already went through before judging the current attempt.
    """
    sections: list[str] = []
    sections.append("## RULES AND CHECKLIST\n\n" + read_text_file(path=RULES_DOCUMENT_PATH))
    sections.append(
        "## ENGINEERING RULES AND CHECKLIST\n\n"
        + read_text_file(path=ENGINEERING_RULES_DOCUMENT_PATH)
    )
    for decision_title, decision_content in decisions:
        sections.append(f"## DECISION - {decision_title}\n\n{decision_content}")
    sections.append(f"## PULL REQUEST GOAL\n\n{description_text}")
    if gate_record_text is not None:
        sections.append("## GATE RECORD\n\n" + gate_record_text)
    if commit_section is not None:
        sections.append(f"## {commit_section_title}\n\n{commit_section}")
    if memory_section is not None:
        sections.append(memory_section)
    sections.append(f"## DIFF UNDER REVIEW\n\n{diff_text}")
    return SECTION_SEPARATOR.join(sections)


def review_preconditions_refusal(
    *,
    head_sha: str,
    local_head: str,
    pending_changes: str,
    check_runs: Sequence[dict[str, object]],
    base_ref: str,
) -> str | None:
    """Return the reason the review cannot start; None means: proceed.

    The review is the last gate: it never substitutes for a failing or
    unfinished local gate (ADR-0006). Every refusal exits with code 3
    (preconditions unmet): not a review verdict, not an attempt - the
    developer agent waits (or pushes), then re-runs ``make review``.
    The rebase-first guard (``GABARIT_REBASE_FIRST``, draft ADR-0022) is
    one of these preconditions: a stale base is refused before any
    reviewer session is paid.

    CI in flight is NOT a refusal: the review walk runs in parallel with
    running checks (queued/pending/in_progress are accepted), because the
    hard gate is the merge driver - ``merge-pr`` still requires every
    check run completed with conclusion ``success`` AND a clean review
    report. Only a check run that completed without success refuses the
    review here.
    """
    if head_sha != local_head:
        return (
            f"the pull request head {head_sha} is not the local HEAD"
            f" {local_head} - push, then re-run `make review`"
        )
    if pending_changes:
        return "uncommitted changes are present - commit, push, then re-run `make review`"
    if not check_runs:
        return "no CI check runs on the head yet - wait for CI, then re-run `make review`"
    for check_run in check_runs:
        name = str(check_run.get("name", "unnamed check"))
        if check_run.get("status") != "completed":
            # CI still running: the review proceeds in parallel; the merge
            # gate (merge.py check_runs_allow_merge) still demands green.
            continue
        if check_run.get("conclusion") != "success":
            return f"CI check {name} did not succeed - fix CI first, then re-run `make review`"
    return rebase_first_refusal(base_ref=base_ref)


def rebase_first_refusal(*, base_ref: str) -> str | None:
    """The stale-base refusal behind ``GABARIT_REBASE_FIRST``; None when current.

    The guard is flag-gated and default off (draft ADR-0022): a branch
    whose base has moved is refused before any reviewer session is paid.
    """
    if not rebase_first.rebase_first_enabled():
        return None
    return rebase_first.stale_base_refusal(base_ref=base_ref)


def commit_size_refusal(*, commit_shas: Sequence[str]) -> str | None:
    """Measure every commit before any session runs; warn, then refuse.

    Over R8's per-commit budget the walk proceeds with a warning (the
    Size-Exception trailer is the auditable escape, and the reviewer
    session judges its honesty); over twice the budget the review is
    refused before any reviewer session is paid, with the same remedy
    either way: split the commit. The count is the probe's own -
    additions plus deletions, tests excluded - so a commit that
    passes here is a commit the reviewer session can actually read
    within its turn budget.
    """
    for commit_sha in commit_shas:
        changed_lines = probe.commit_changed_lines(commit=commit_sha)
        subject = commit_subject(commit_sha=commit_sha)
        if changed_lines > SIZE_REFUSAL_LINES:
            return (
                f"commit {commit_sha[:SHORT_SHA_LENGTH]} ({subject}) changes"
                f" {changed_lines} lines, over the hard edge of"
                f" {SIZE_REFUSAL_LINES} (twice R8's per-commit budget of"
                f" {SIZE_WARNING_LINES}) - a reviewer session over a diff that"
                " size answers in prose, or ends before answering at all;"
                " split the commit into one-idea commits within the budget,"
                " push, then re-run `make review`"
            )
        if changed_lines > SIZE_WARNING_LINES:
            print(
                f"Warning: commit {commit_sha[:SHORT_SHA_LENGTH]}"
                f" ({subject}) changes {changed_lines} lines, over R8's"
                f" per-commit budget of {SIZE_WARNING_LINES} - declare a"
                " `Size-Exception: <reason>` trailer if the idea is genuinely"
                " indivisible, or split it; the reviewer session judges the"
                " declared exception's honesty."
            )
    return None


def walk_size_refusal(
    *,
    commit_shas: Sequence[str],
    pull_request_body: object,
) -> str | None:
    """Measure the whole walk against R8's pull-request budget; warn, then refuse.

    R8 carries a pull-request-level size rule the per-commit edge
    cannot see: a walk of many in-budget commits can still total a
    diff no composition pass reads well, and the rule only ever
    surfaced as a late composition finding. The count is the probe's
    own, summed over the walk (additions plus deletions, tests
    excluded): over the budget the walk proceeds with a warning,
    over twice the budget the review is refused before any reviewer
    session is paid. The remedy either way is the checklist's own
    escape made mechanical: split the pull request, or declare the
    split in the body with a `## PR-level size` section, which the
    door reads as the declared split and the reviewer sessions judge
    for honesty.
    """
    body_text = pull_request_body.strip() if isinstance(pull_request_body, str) else ""
    if any(line.strip().startswith(PR_SIZE_SECTION_MARKER) for line in body_text.splitlines()):
        return None
    changed_lines = sum(probe.commit_changed_lines(commit=commit_sha) for commit_sha in commit_shas)
    if changed_lines > PR_SIZE_REFUSAL_LINES:
        return (
            f"the walk changes {changed_lines} lines over {len(commit_shas)}"
            " commit(s), over the hard edge of"
            f" {PR_SIZE_REFUSAL_LINES} (twice R8's pull-request budget"
            f" of {PR_SIZE_WARNING_LINES}) - split the pull request, or"
            " declare the split in the body with a"
            f" `{PR_SIZE_SECTION_MARKER}` section, push, then re-run"
            " `make review`"
        )
    if changed_lines > PR_SIZE_WARNING_LINES:
        print(
            f"Warning: the walk changes {changed_lines} lines over"
            f" {len(commit_shas)} commit(s), over R8's pull-request"
            f" budget of {PR_SIZE_WARNING_LINES} - split the pull"
            " request, or declare the split in the body with a"
            f" `{PR_SIZE_SECTION_MARKER}` section; the reviewer"
            " sessions judge the declared split's honesty."
        )
    return None


def load_pr_goal(*, pull_request: dict[str, object]) -> str:
    """Return the pull request goal (title and description)."""
    title = pull_request.get("title")
    title_text = title.strip() if isinstance(title, str) else ""
    description = pull_request.get("body")
    description_text = description.strip() if isinstance(description, str) else ""
    if not description_text:
        description_text = NO_DESCRIPTION_TEXT
    if title_text:
        return f"# {title_text}\n\n{description_text}"
    return description_text


def write_pr_goal(*, goal_text: str, review_directory: Path) -> None:
    """Keep the pull request goal beside the bundles, for the audit."""
    review_directory.mkdir(parents=True, exist_ok=True)
    (review_directory / "pull-request-goal.md").write_text(goal_text, encoding="utf-8")


def extract_cited_paths(*, goal_text: str) -> list[str]:
    """Return the goal's backticked path-like tokens, deduplicated.

    A path-like token carries a file extension: branch names
    (``feat/6``) and commands (``make check``) are not file claims.
    """
    cited_paths: set[str] = set()
    for match in BACKTICKED_TOKEN_RE.finditer(goal_text):
        token = match.group(1).strip()
        if PATH_LIKE_TOKEN_RE.match(token):
            cited_paths.add(token)
    return sorted(cited_paths)


def extract_landed_issue_claims(*, goal_text: str) -> list[int]:
    """Return the issue numbers the goal claims as already landed."""
    claimed_numbers: set[int] = set()
    for match in LANDED_CLAIM_RE.finditer(goal_text):
        claimed_numbers.add(int(match.group(1)))
    return sorted(claimed_numbers)


def fetch_issue_state(*, repository_slug: str, issue_number: int) -> str | None:
    """Fetch the item's state through gh; None means the fetch refused."""
    completed_process = try_gh(arguments=["api", f"repos/{repository_slug}/issues/{issue_number}"])
    if completed_process.returncode != EXIT_CODE_SUCCESS:
        return None
    payload = json.loads(completed_process.stdout)
    state = payload.get("state") if isinstance(payload, dict) else None
    return state if isinstance(state, str) else None


def goal_evidence_finding(*, evidence: str) -> session.ReviewFinding:
    """Build one goal-evidence finding; the merge driver gates on it."""
    return session.ReviewFinding(
        file=GOAL_EVIDENCE_FILE,
        line=1,
        rule=GOAL_FINDING_RULE,
        evidence=evidence,
    )


def verify_goal_evidence(
    *,
    goal_text: str,
    repository_slug: str,
) -> list[session.ReviewFinding]:
    """Verify the goal's mechanical claims; every miss is a finding.

    The reviewer session sees only its bundle, so it cannot check a
    claim about another item; the driver can, and a goal citing a path
    the head tree does not carry, or claiming an open item as landed,
    is false evidence whatever the commits look like. An unverifiable
    claim blocks too: fail closed, never a benefit of the doubt.
    """
    findings: list[session.ReviewFinding] = []
    tracked_files = {line for line in run_git(arguments=["ls-files"]).splitlines() if line}
    for cited_path in extract_cited_paths(goal_text=goal_text):
        if cited_path not in tracked_files:
            findings.append(
                goal_evidence_finding(
                    evidence=(
                        f"cited path `{cited_path}` exists neither in the head tree nor in the diff"
                    ),
                )
            )
    for issue_number in extract_landed_issue_claims(goal_text=goal_text):
        issue_state = fetch_issue_state(repository_slug=repository_slug, issue_number=issue_number)
        if issue_state == "closed":
            continue
        findings.append(
            goal_evidence_finding(
                evidence=(
                    f"claims as landed issue #{issue_number}, whose state is"
                    f" {issue_state if issue_state is not None else 'unverifiable'}"
                ),
            )
        )
    return findings


def list_commit_shas(*, base_ref: str) -> list[str]:
    """List the branch's own commits over the base, oldest first.

    Rebase-only integration means no merge commits ever reach a pull
    request; ``--no-merges`` makes that an invariant instead of a hope.
    """
    run_git(arguments=["fetch", "origin", base_ref])
    raw_output = run_git(
        arguments=["rev-list", "--reverse", "--no-merges", f"origin/{base_ref}..HEAD"]
    )
    return [line.strip() for line in raw_output.splitlines() if line.strip()]


def commit_subject(*, commit_sha: str) -> str:
    """Return the commit's subject line."""
    return run_git(arguments=["show", "-s", "--format=%s", commit_sha]).strip()


def commit_message(*, commit_sha: str) -> str:
    """Return the commit's full message: the claim the reviewer judges."""
    return run_git(arguments=["show", "-s", "--format=%B", commit_sha]).strip()


def commit_diff(*, commit_sha: str) -> str:
    """The commit's diff against its parent, tests excluded.

    The review covers code and documents only, never tests
    (ADR-0026 amendment, R8): test files stay out of the bundle.
    """
    return run_git(
        arguments=[
            "show",
            "--no-color",
            "--format=",
            commit_sha,
            "--",
            ".",
            *review_path_excludes(),
        ]
    )


def touched_paths(*, base_ref: str) -> list[str]:
    """The paths the branch touches over the base, from git, never from a session."""
    raw_output = run_git(arguments=["diff", "--name-only", f"origin/{base_ref}..HEAD"])
    return [line.strip() for line in raw_output.splitlines() if line.strip()]


def commit_touched_paths(*, commit_sha: str) -> list[str]:
    """The reviewable paths one commit touches, from git, never from a session.

    Test files are excluded: the review covers code and documents only.
    """
    raw_output = run_git(
        arguments=[
            "diff-tree",
            "--no-commit-id",
            "--name-only",
            "-r",
            commit_sha,
            "--",
            ".",
            *review_path_excludes(),
        ]
    )
    return [line.strip() for line in raw_output.splitlines() if line.strip()]


def enforce_finding_closure(
    *,
    findings: Sequence[session.ReviewFinding],
    diff_paths: Sequence[str],
) -> tuple[list[session.ReviewFinding], list[str]]:
    """Refuse the findings outside the closed universe (ADR-0026).

    A finding must cite a rule and live on the diff under review:
    one without a rule, or anchored outside the diff, is not counted -
    it is named in a warning instead. The reviewer's answer stays on
    the record through the warning; the merge gate never sees it.
    """
    touched = set(diff_paths)
    accepted: list[session.ReviewFinding] = []
    refused: list[str] = []
    for finding in findings:
        if not finding.rule.strip():
            refused.append(
                f"a finding on {finding.file}:{finding.line} cites no rule -"
                " refused, not counted (ADR-0026)"
            )
        elif finding.file not in touched:
            refused.append(
                f"a finding on {finding.file}:{finding.line} ({finding.rule})"
                " is outside the diff under review - refused, not counted"
                " (ADR-0026)"
            )
        else:
            accepted.append(finding)
    return accepted, refused


def matches_any_pattern(*, path: str, patterns: Sequence[str]) -> bool:
    """Tell whether a touched path matches any of the section's patterns."""
    return any(fnmatch.fnmatch(path, pattern) for pattern in patterns)


def _reviewer_role_profile_name(
    *,
    review_section: dict[str, object],
    role: ReviewerRole,
) -> str | None:
    """Return the role's profile name, with the legacy core fallback."""
    profile_key = "commit_profile" if role == "commit" else "composition_profile"
    role_profile_name = review_section.get(profile_key)
    if isinstance(role_profile_name, str):
        return role_profile_name
    legacy_profile_name = review_section.get("core_profile")
    return legacy_profile_name if isinstance(legacy_profile_name, str) else None


def resolve_reviewer_profile(
    *,
    label_names: set[str],
    paths: Sequence[str],
    routing_table: dict[str, object] | None,
    role: ReviewerRole = "commit",
) -> ModelProfile | None:
    """Resolve one reviewer role's profile; None means: unrouted.

    ``commit`` covers per-commit, batch and birth reviews; ``pr`` covers
    the composition pass. New tables name ``commit_profile`` and
    ``composition_profile``; a legacy ``core_profile`` is the fallback for
    both. A hard label or path keeps the selected role profile, and only an
    all-mechanical surface selects the cheap profile. Mixed, empty or
    unknown surfaces therefore never silently downgrade the merge gate.
    """
    if routing_table is None:
        return None
    review_section: object = routing_table.get("review")
    if not isinstance(review_section, dict):
        print("Warning: the routing table has no [review] section - the reviewer runs unrouted.")
        return None
    role_profile_name = _reviewer_role_profile_name(review_section=review_section, role=role)
    mechanical_profile_name = review_section.get("mechanical_profile")
    if role_profile_name is None or not isinstance(mechanical_profile_name, str):
        print("Warning: the [review] section is incomplete - the reviewer runs unrouted.")
        return None
    hard_labels = set(section_string_list(section=review_section, key="hard_labels"))
    hard_patterns = section_string_list(section=review_section, key="hard_path_patterns")
    mechanical_patterns = section_string_list(
        section=review_section, key="mechanical_path_patterns"
    )
    hard_label_present = bool(hard_labels & label_names)
    hard_path_present = any(
        matches_any_pattern(path=path, patterns=hard_patterns) for path in paths
    )
    mechanical_only = bool(paths) and all(
        matches_any_pattern(path=path, patterns=mechanical_patterns) for path in paths
    )
    profile_name = role_profile_name
    if not hard_label_present and not hard_path_present and mechanical_only:
        profile_name = mechanical_profile_name
    profile = parse_model_profiles(routing_table=routing_table).get(profile_name)
    if profile is None:
        print(
            f"Warning: the routing table has no profile {profile_name}"
            " - the reviewer runs unrouted."
        )
        return None
    return profile


def build_commit_bundle(
    *,
    goal_text: str,
    commit_sha: str,
    commit_message_text: str,
    commit_diff_text: str,
    decisions: Sequence[tuple[str, str]],
    slot_memory_text: str | None = None,
    gate_record_text: str | None = None,
) -> str:
    """Build one commit's bundle: goal, message, diff, slot memory, gate record.

    The slot memory is the frozen extract of this slot's earlier
    reviews (ADR-0026): present only when the registry holds stop
    comments for this slot. The gate record is the local machine
    gate's attestation of this head (issue #191).
    """
    commit_section = f"Commit {commit_sha}\n\n{commit_message_text}"
    return render_bundle(
        diff_text=commit_diff_text,
        description_text=goal_text,
        decisions=decisions,
        commit_section=commit_section,
        memory_section=slot_memory_text,
        gate_record_text=gate_record_text,
    )


def build_batch_bundle(
    *,
    goal_text: str,
    commit_shas: Sequence[str],
    commit_messages: Sequence[str],
    commit_diffs: Sequence[str],
    decisions: Sequence[tuple[str, str]],
    slot_memory_texts: Sequence[str | None],
    gate_record_text: str | None = None,
) -> str:
    """Build one batch bundle: every member's message, memory, and diff.

    One session reviews the whole batch, so the bundle carries one
    section per member - its full SHA, its message, its frozen slot
    memory - and one diff section per member headed by the same SHA
    the session's findings must name (the batched walk, ADR-0021
    draft amendment): attribution is data, never guesswork.
    """
    commit_sections: list[str] = []
    for member_sha, member_message, member_memory in zip(
        commit_shas, commit_messages, slot_memory_texts, strict=True
    ):
        member_block = f"### Commit {member_sha}\n\n{member_message}"
        if member_memory is not None:
            member_block = f"{member_block}\n\n{member_memory}"
        commit_sections.append(member_block)
    diff_sections: list[str] = []
    for member_sha, member_diff in zip(commit_shas, commit_diffs, strict=True):
        diff_sections.append(f"### Diff of commit {member_sha}\n\n{member_diff}")
    return render_bundle(
        diff_text="\n\n".join(diff_sections),
        description_text=goal_text,
        decisions=decisions,
        commit_section="\n\n".join(commit_sections),
        commit_section_title="COMMITS UNDER REVIEW (ONE SESSION, WALK ORDER)",
        memory_section=None,
        gate_record_text=gate_record_text,
    )


def _load_gate_record(*, head_sha: str) -> dict[str, object] | None:
    """The parsed run record when it is readable and attests this head."""
    try:
        record_text = GATE_RECORD_PATH.read_text(encoding="utf-8")
    except OSError:
        return None
    try:
        record: object = json.loads(record_text)
    except json.JSONDecodeError:
        return None
    if not isinstance(record, dict):
        return None
    head: object = record.get("head")
    if not isinstance(head, str) or head != head_sha:
        return None
    return record


def _format_gate_entry(*, entry: object) -> str | None:
    """One record line for a well-formed gate entry; None when malformed."""
    if not isinstance(entry, dict):
        return None
    gate_id: object = entry.get("gate_id")
    tier: object = entry.get("tier")
    status: object = entry.get("status")
    if not (isinstance(gate_id, str) and isinstance(tier, str) and isinstance(status, str)):
        return None
    line = f"- {gate_id} [{status}] tier {tier}"
    detail: object = entry.get("detail")
    if isinstance(detail, str) and detail:
        line += f" - {detail}"
    return line


def read_gate_record_for_head(*, head_sha: str) -> str | None:
    """The local machine gate's run record when it attests this head (issue #191).

    A record that attests another head is not testimony for this
    one: it stays out of the bundle, like every unreadable record.
    """
    record = _load_gate_record(head_sha=head_sha)
    if record is None:
        return None
    entries: object = record.get("gates")
    if not isinstance(entries, list):
        return None
    lines = [line for entry in entries if (line := _format_gate_entry(entry=entry)) is not None]
    if not lines:
        return None
    tier_entry: object = record.get("tier")
    tier_text = tier_entry if isinstance(tier_entry, str) else "unknown"
    return "\n".join([f"Local machine gate run (tier {tier_text}), attesting this head:", *lines])


def render_walk_section(
    *,
    walk: Sequence[CommitWalkEntry],
    commit_reviews: Sequence[CommitReview],
) -> str:
    """Render the commit walk with each commit's per-commit findings.

    The composition session reads the sequence oldest first, with
    every per-commit finding indexed - the index is what a
    supersession cites, so it must match the finding's position in the
    session's own answer, exactly as the driver received it.
    """
    reviews_by_sha = {commit_review.sha: commit_review for commit_review in commit_reviews}
    walk_blocks: list[str] = []
    for entry in walk:
        block_parts = [f"Commit {entry.sha}", "", entry.message, ""]
        commit_review = reviews_by_sha.get(entry.sha)
        findings = commit_review.findings if commit_review is not None else []
        if findings:
            for finding_index, finding in enumerate(findings):
                block_parts.append(
                    f"- finding {finding_index}:"
                    f" {finding.file}:{finding.line} - {finding.rule} - {finding.evidence}"
                )
        else:
            block_parts.append("- (no per-commit findings)")
        walk_blocks.append("\n".join(block_parts))
    return "\n\n".join(walk_blocks)


def build_composition_bundle(
    *,
    goal_text: str,
    walk: Sequence[CommitWalkEntry],
    commit_reviews: Sequence[CommitReview],
    full_diff_text: str,
    decisions: Sequence[tuple[str, str]],
) -> str:
    """Build the composition pass bundle (issue #50).

    Same corpus as a per-commit bundle, but the commit section is the
    whole walk with the per-commit findings, and the diff is the whole
    base-to-head diff: the one session that sees the sequence.
    """
    commit_section = render_walk_section(walk=walk, commit_reviews=commit_reviews)
    return render_bundle(
        diff_text=full_diff_text,
        description_text=goal_text,
        decisions=decisions,
        commit_section=commit_section,
        commit_section_title=COMPOSITION_SECTION_TITLE,
    )


def apply_supersessions(
    *,
    commit_reviews: Sequence[CommitReview],
    supersessions: Sequence[session.Supersession],
) -> tuple[list[CommitReview], int]:
    """Resolve every supersession against the walk; fail closed.

    A supersession names (commit full SHA, finding index); one that
    cannot be resolved - an unknown commit, an out-of-range index -
    prints a warning and the finding stands. The first supersession
    for a given finding wins; a duplicate warns and changes nothing.
    Returns the rebuilt reviews - superseded findings annotated - and
    the number of findings superseded (issue #50).
    """
    superseded_evidence_by_key: dict[tuple[str, int], str] = {}
    findings_by_sha = {
        commit_review.sha: commit_review.findings for commit_review in commit_reviews
    }
    for supersession in supersessions:
        commit_findings = findings_by_sha.get(supersession.commit)
        if commit_findings is None:
            print(
                f"Warning: a supersession names commit {supersession.commit},"
                " which the walk does not carry - the finding stands."
            )
            continue
        if not 0 <= supersession.finding_index < len(commit_findings):
            print(
                f"Warning: a supersession names finding {supersession.finding_index}"
                f" of commit {supersession.commit[:SHORT_SHA_LENGTH]}, which"
                f" reported {len(commit_findings)} finding(s) - the finding stands."
            )
            continue
        key = (supersession.commit, supersession.finding_index)
        if key in superseded_evidence_by_key:
            print(
                f"Warning: finding {supersession.finding_index} of commit"
                f" {supersession.commit[:SHORT_SHA_LENGTH]} is superseded twice"
                " - the first supersession wins."
            )
            continue
        superseded_evidence_by_key[key] = supersession.evidence
    rebuilt_reviews: list[CommitReview] = []
    superseded_count = 0
    for commit_review in commit_reviews:
        rebuilt_findings: list[session.ReviewFinding] = []
        for finding_index, finding in enumerate(commit_review.findings):
            superseded_evidence = superseded_evidence_by_key.get((commit_review.sha, finding_index))
            if superseded_evidence is None:
                rebuilt_findings.append(finding)
            else:
                rebuilt_findings.append(replace(finding, superseded_evidence=superseded_evidence))
                superseded_count += 1
        rebuilt_reviews.append(
            CommitReview(
                sha=commit_review.sha,
                subject=commit_review.subject,
                findings=rebuilt_findings,
            )
        )
    return rebuilt_reviews, superseded_count


def finding_payload(*, finding: session.ReviewFinding) -> dict[str, object]:
    """Render one finding as plain JSON data."""
    payload: dict[str, object] = {
        "file": finding.file,
        "line": finding.line,
        "rule": finding.rule,
        "evidence": finding.evidence,
    }
    if finding.superseded_evidence is not None:
        payload["superseded_evidence"] = finding.superseded_evidence
    return payload


def assembly_review_enabled() -> bool:
    """Whether the walk consumes the registry's birth verdicts.

    Draft ADR-0021, engineering-rules N1: default off, and the
    assembly mode implies the incremental walk - consuming birth
    verdicts without checkpointing would lose them on the next
    run.
    """
    return read_flag_setting(variable_name=ASSEMBLY_REVIEW_VARIABLE)


def review_reset_enabled() -> bool:
    """Read ``GABARIT_REVIEW_RESET``: the explicit review reset (Decision 3).

    Fail-closed like every flag (sessions.read_flag_setting): absent or
    unrecognized is OFF - the driver never resets on its own.
    """
    return read_flag_setting(variable_name=REVIEW_RESET_VARIABLE)


def incremental_review_enabled() -> bool:
    """Read ``GABARIT_INCREMENTAL_REVIEW``: the fail-fast walk (ADR-0021 draft).

    Absent or unrecognized is off, the shared fail-closed flag contract:
    a typo never silently changes the review protocol
    (engineering-rules N1, issue #139).
    """
    return read_flag_setting(variable_name=INCREMENTAL_REVIEW_VARIABLE)


def review_batch_enabled() -> bool:
    """Read ``GABARIT_REVIEW_BATCH``: the batched walk (ADR-0021 draft).

    Fail-closed like every flag (sessions.read_flag_setting): absent or
    unrecognized is OFF - the walk never batches on its own
    (engineering-rules N1).
    """
    return read_flag_setting(variable_name=REVIEW_BATCH_VARIABLE)


def review_batch_max_lines() -> int:
    """Read ``GABARIT_REVIEW_BATCH_MAX_LINES``: the batch cap, default 350.

    The count is the probe's own (additions plus deletions, tests
    excluded) - the same lines R8 budgets, so a batch under the cap is a
    diff one reviewer session actually reads. An invalid value fails
    closed (exit 2, the shared reader contract): a typo never silently
    changes the review protocol. A value below 1 is invalid the same
    way - the owner's cap is a size, not a switch.
    """
    raw_value = os.environ.get(REVIEW_BATCH_MAX_LINES_VARIABLE, "").strip()
    if not raw_value:
        return DEFAULT_REVIEW_BATCH_MAX_LINES
    if not (raw_value.isascii() and raw_value.isdigit()) or int(raw_value) < 1:
        raise SystemExit(EXIT_CODE_PROTOCOL_FAILURE)
    return int(raw_value)


def resolve_checkpoint_path(*, pull_request_number: int) -> Path:
    """The per-pull-request checkpoint store, under the review directory."""
    return (
        REVIEW_DIRECTORY
        / CHECKPOINT_DIRECTORY_NAME
        / CHECKPOINT_FILE_TEMPLATE.format(pull_request_number=pull_request_number)
    )


def commit_review_payload(*, commit_review: CommitReview) -> dict[str, object]:
    """Render one clean reviewed commit as plain JSON data."""
    return {
        "sha": commit_review.sha,
        "subject": commit_review.subject,
        "findings": [finding_payload(finding=finding) for finding in commit_review.findings],
    }


def finding_from_payload(*, payload: object) -> session.ReviewFinding | None:
    """Rebuild one stored finding; None means: not a stored finding."""
    if not isinstance(payload, dict):
        return None
    file_name = payload.get("file")
    line = payload.get("line")
    rule = payload.get("rule")
    evidence = payload.get("evidence")
    superseded_evidence = payload.get("superseded_evidence")
    if not all(isinstance(value, str) for value in (file_name, rule, evidence)):
        return None
    if not isinstance(line, int) or isinstance(line, bool):
        return None
    return session.ReviewFinding(
        file=cast("str", file_name),
        line=line,
        rule=cast("str", rule),
        evidence=cast("str", evidence),
        superseded_evidence=(superseded_evidence if isinstance(superseded_evidence, str) else None),
    )


def commit_review_from_payload(*, payload: object) -> CommitReview | None:
    """Rebuild one stored review; None means: not a stored review.

    Every field is checked: a damaged entry is dropped by the loader,
    never guessed through (fail closed, issue #139).
    """
    if not isinstance(payload, dict):
        return None
    sha = payload.get("sha")
    subject = payload.get("subject")
    raw_findings = payload.get("findings")
    if not isinstance(sha, str) or not isinstance(subject, str):
        return None
    if not isinstance(raw_findings, list):
        return None
    findings: list[session.ReviewFinding] = []
    for raw_finding in raw_findings:
        finding = finding_from_payload(payload=raw_finding)
        if finding is None:
            return None
        findings.append(finding)
    return CommitReview(
        sha=sha,
        subject=subject,
        findings=findings,
    )


def read_checkpoint_payload(*, path: Path) -> dict[str, object] | None:
    """Read the raw checkpoint JSON object; None means: no usable store file."""
    if not path.is_file():
        return None
    try:
        payload: object = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as store_error:
        print(f"Warning: the checkpoint store {path.name} is unreadable ({store_error}).")
        return None
    if not isinstance(payload, dict):
        print(f"Warning: the checkpoint store {path.name} is not an object - starting over.")
        return None
    return payload


class PrefixRewrittenError(Exception):
    """The validated checkpoint prefix was rewritten under the walk (Decision 1).

    A checkpointed prefix is a contract, not a cache: a store that binds
    to this pull request and this base but whose stored SHAs are not the
    exact contiguous ancestry of the current head is never partially
    re-used - the run refuses (exit 3) before any reviewer session is paid.
    """


def validate_frozen_prefix(
    *,
    raw_entries: list[object],
    commit_shas: Sequence[str],
) -> None:
    """Raise PrefixRewrittenError unless the stored prefix is the exact walk prefix."""
    if not raw_entries:
        return
    stored_shas: list[str] = []
    for raw_entry in raw_entries:
        commit_review = commit_review_from_payload(payload=raw_entry)
        if commit_review is None or commit_review.findings:
            # A damaged entry is a malformed store, not a rewritten prefix:
            # the loud-drop path of issue #159 owns it.
            return
        stored_shas.append(commit_review.sha)
    if len(stored_shas) > len(commit_shas) or stored_shas != list(commit_shas[: len(stored_shas)]):
        raise PrefixRewrittenError(
            "the validated prefix was rewritten: the checkpointed commits are"
            " not the exact contiguous ancestry of the current head. Restore the"
            " prefix (reset the branch to the state before the rewrite and redo"
            " the fix without touching the prefix), or run the review reset"
            f" ({REVIEW_RESET_VARIABLE}=1)."
        )


def match_checkpoint_prefix(
    *,
    raw_entries: list[object],
    commit_shas: Sequence[str],
) -> list[CommitReview]:
    """The longest stored prefix whose SHAs still match the current walk."""
    prefix: list[CommitReview] = []
    for position, raw_entry in enumerate(raw_entries):
        if position >= len(commit_shas):
            break
        commit_review = commit_review_from_payload(payload=raw_entry)
        if commit_review is None or commit_review.sha != commit_shas[position]:
            break
        if commit_review.findings:
            # The stored prefix is clean by construction (the walk never
            # checkpoints a commit with findings): an entry that carries
            # findings is a damaged store - the prefix ends here.
            break
        prefix.append(commit_review)
    return prefix


def match_fix_cycles(
    *,
    raw_cycles: dict[object, object],
    prefix_complete: bool,
) -> dict[str, int]:
    """The fix-cycle counts, kept only with the exact prefix they belong to."""
    fix_cycles: dict[str, int] = {}
    if not prefix_complete:
        return fix_cycles
    for slot, raw_count in raw_cycles.items():
        if isinstance(slot, str) and isinstance(raw_count, int) and raw_count > 0:
            fix_cycles[slot] = raw_count
    return fix_cycles


def drop_stale_checkpoint_store(*, path: Path, reason: str) -> None:
    """Name and remove a checkpoint store that cannot bind to this walk (issue #159)."""
    print(
        f"Warning: the checkpoint store {path.name} is stale ({reason}) -"
        " removing it, the walk starts over."
    )
    path.unlink(missing_ok=True)


def parse_report_walk(*, comment_body: str) -> tuple[str, list[tuple[str, bool]]] | None:
    """Parse one aggregated report comment into its walk base and its commit slots.

    The registry is the record: the prefix guard reads the last
    posted report and needs its walk base and, per commit section,
    whether the report judged the slot clean (zero findings). A
    composition or goal section never dirties a commit slot. None
    when the comment is not an aggregated report or its binding
    lines are unreadable - never a guess.
    """
    if not comment_body.startswith(REPORT_COMMENT_HEADER):
        return None
    walk_base_sha: str | None = None
    commit_slots: list[tuple[str, bool]] = []
    in_commit_section = False
    for raw_line in comment_body.splitlines():
        stripped = raw_line.strip()
        if stripped.startswith("### "):
            in_commit_section = False
        walk_match = REPORT_WALK_LINE_RE.match(stripped)
        if walk_match is not None:
            walk_base_sha = walk_match.group(1)
            continue
        commit_match = REPORT_COMMIT_SECTION_RE.match(stripped)
        if commit_match is not None:
            commit_slots.append((commit_match.group(1), True))
            in_commit_section = True
            continue
        if not in_commit_section:
            continue
        findings_match = REPORT_FINDINGS_LINE_RE.match(stripped)
        if findings_match is not None and int(findings_match.group(1)) > 0:
            commit_slots[-1] = (commit_slots[-1][0], False)
    if walk_base_sha is None or not commit_slots:
        return None
    return walk_base_sha, commit_slots


def extract_last_report_body(
    *,
    registry_comments: Sequence[Mapping[str, object]],
) -> tuple[str, bool] | None:
    """The last aggregated report body, and whether a reset stands after it.

    None when no aggregated report is on the record. The registry is
    chronological: the last report is the record the guard defends,
    and a reset comment standing after it voids the guard.
    """
    last_report_body: str | None = None
    last_report_position = -1
    last_reset_position = -1
    for position, comment in enumerate(registry_comments):
        body = comment.get("body")
        body_text = body.strip() if isinstance(body, str) else ""
        if not body_text:
            continue
        if body_text.startswith(REPORT_COMMENT_HEADER):
            last_report_body = body_text
            last_report_position = position
        elif body_text.startswith(REVIEW_RESET_COMMENT_HEADER):
            last_reset_position = position
    if last_report_body is None:
        return None
    return last_report_body, last_reset_position > last_report_position


def clean_report_prefix(*, commit_slots: Sequence[tuple[str, bool]]) -> list[str]:
    """The SHAs of the report's leading clean slots, in walk order."""
    clean_prefix: list[str] = []
    for slot_sha, clean in commit_slots:
        if not clean:
            break
        clean_prefix.append(slot_sha)
    return clean_prefix


def prefix_divergence_reason(
    *,
    clean_prefix: Sequence[str],
    commit_shas: Sequence[str],
) -> str | None:
    """The refusal naming the first clean-reviewed commit the walk rewrote."""
    for position, slot_sha in enumerate(clean_prefix):
        if position >= len(commit_shas) or not commit_shas[position].startswith(slot_sha):
            return (
                f"commit {slot_sha[:SHORT_SHA_LENGTH]}, judged clean by the"
                " last report of this pull request, is not commit"
                f" {position + 1} of the current walk - the clean-reviewed"
                " prefix was rewritten. Restore the prefix (reset the branch"
                " to the state before the rewrite and redo the fix without"
                " touching the prefix), or cure the finding in the single"
                " Review-Fix trailer commit (Decision 2), or run the"
                f" explicit review reset ({REVIEW_RESET_VARIABLE}=1)."
            )
    return None


def registry_rewrite_refusal(
    *,
    registry_comments: Sequence[Mapping[str, object]],
    walk_base_sha: str,
    commit_shas: Sequence[str],
    pull_request_number: int,
) -> str | None:
    """Refuse a rewrite of the clean-reviewed prefix of the last report.

    The incremental walk holds its prefix contract in the checkpoint
    store (issue #139, Decision 1); the default walk held none - the
    last aggregated report named commits the sessions had already
    judged clean, a rewrite re-paid every one of them without a
    whisper, and the rework loop could churn the branch for free.
    The registry is the record (ADR-0005): this guard extends the
    same contract to every walk. A commit the last report judged
    clean may never be rewritten - a standing cure belongs to the
    single ``Review-Fix:`` trailer commit (Decision 2), which
    amends at the head without touching the prefix. Commits at or
    after the first faulted slot are rework territory, a moved walk
    base is a rebase (ADR-0022), never a refusal, and the explicit
    reset (Decision 3) voids the guard and posts the reset comment -
    never silent.
    """
    report = extract_last_report_body(registry_comments=registry_comments)
    if report is None or report[1]:
        # No report on the record, or an explicit reset (Decision 3)
        # stands after it: no guard.
        return None
    report_body = report[0]
    parsed = parse_report_walk(comment_body=report_body)
    if parsed is None:
        # A damaged report never refuses: fail open on parse, the
        # sessions still produce a fresh record.
        return None
    report_base_sha, commit_slots = parsed
    if report_base_sha != walk_base_sha:
        # The base moved: a rebase (ADR-0022), never a rewrite.
        return None
    clean_prefix = clean_report_prefix(commit_slots=commit_slots)
    reason = prefix_divergence_reason(clean_prefix=clean_prefix, commit_shas=commit_shas)
    if reason is None:
        return None
    if review_reset_enabled():
        post_comment_body(
            pull_request_number=pull_request_number,
            comment_text=(
                f"{REVIEW_RESET_COMMENT_HEADER}\n\n"
                f"Pull request #{pull_request_number}: the registry rewrite"
                f" guard was voided by {REVIEW_RESET_VARIABLE}=1 (explicit"
                " reset request). The walk starts over in full. This comment"
                " is registry memory: later slot reviews read it."
            ),
        )
        print("Review reset: the registry rewrite guard was voided - full walk.")
        return None
    return reason


def inspect_checkpoint_payload(
    *,
    payload: dict[str, object] | None,
    pull_request_number: int,
    walk_base_sha: str,
) -> tuple[str | None, list[object] | None, dict[object, object] | None]:
    """Validate a raw store: the drop reason, else its commits and fix_cycles."""
    if payload is None:
        return "unreadable or not a JSON object", None, None
    if payload.get("pr_number") != pull_request_number:
        return (
            f"it belongs to pull request {payload.get('pr_number')!r}, not #{pull_request_number}",
            None,
            None,
        )
    stored_base = payload.get("walk_base_sha")
    if stored_base != walk_base_sha:
        return (
            f"its walk base {str(stored_base)[:SHORT_SHA_LENGTH]} is not"
            f" the current base {walk_base_sha[:SHORT_SHA_LENGTH]}",
            None,
            None,
        )
    raw_entries = payload.get("commits")
    raw_cycles = payload.get("fix_cycles")
    if not isinstance(raw_entries, list) or not isinstance(raw_cycles, dict):
        return "its commits or fix_cycles section is malformed", None, None
    return None, raw_entries, raw_cycles


def load_checkpoint_store(
    *,
    path: Path,
    pull_request_number: int,
    walk_base_sha: str,
    commit_shas: Sequence[str],
) -> tuple[list[CommitReview], dict[str, int]]:
    """Load the reviewed prefix and its fix-cycle counts; damage starts over.

    A stored entry counts only when its SHA sits at the same position of
    the current walk: the longest matching prefix is kept, everything
    after the first mismatch is stale (a rewritten commit) and dropped.
    Another pull request, a moved base, an unreadable file or a commit
    list that no longer matches at all drops the store whole - and the
    stale file is named in a warning and removed, so it can never
    confuse a later run (issue #159). The fix-cycle counts survive only
    with the exact prefix they were recorded against - fail closed,
    never a benefit of the doubt (issue #139).
    """
    if not path.is_file():
        return [], {}
    reason, raw_entries, raw_cycles = inspect_checkpoint_payload(
        payload=read_checkpoint_payload(path=path),
        pull_request_number=pull_request_number,
        walk_base_sha=walk_base_sha,
    )
    if reason is not None or raw_entries is None or raw_cycles is None:
        drop_stale_checkpoint_store(path=path, reason=reason or "malformed")
        return [], {}
    # Decision 1: a readable store that binds to this pull request and this
    # base but whose prefix is not the exact ancestry of the current head is
    # refused by validate_frozen_prefix - never silently dropped, never
    # partially re-used.
    validate_frozen_prefix(raw_entries=raw_entries, commit_shas=commit_shas)
    prefix = match_checkpoint_prefix(raw_entries=raw_entries, commit_shas=commit_shas)
    fix_cycles = match_fix_cycles(
        raw_cycles=raw_cycles,
        prefix_complete=len(prefix) == len(raw_entries),
    )
    return prefix, fix_cycles


def save_checkpoint_store(
    *,
    path: Path,
    pull_request_number: int,
    walk_base_sha: str,
    commit_reviews: Sequence[CommitReview],
    fix_cycles: dict[str, int],
) -> None:
    """Persist the reviewed prefix after every clean commit (issue #139).

    A run that dies at any moment loses only the suffix: the binding
    rule of issue #41 stays intact, because a checkpoint is not a
    verdict - the verdict exists exactly when the aggregated report
    does.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(
            {
                "pr_number": pull_request_number,
                "walk_base_sha": walk_base_sha,
                "commits": [
                    commit_review_payload(commit_review=commit_review)
                    for commit_review in commit_reviews
                ],
                "fix_cycles": dict(sorted(fix_cycles.items())),
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )


def next_fix_cycle(
    *,
    fix_cycles: dict[str, int],
    parent_sha: str,
) -> int:
    """The slot's next fix-cycle number, kept for the record only.

    A slot is the child of one parent SHA: an amend keeps the parent,
    so the count follows the commit position, not the changing SHAs.
    Recorded stops mean corrections were tried; the count never
    parks anything - a faulted slot is reworked until it passes
    (owner directive of 2026-12-09, issue #185; issues #139, #154,
    ADR-0026).
    """
    return fix_cycles.get(parent_sha, 0) + 1


def render_goal_progress_comment(
    *,
    pull_request_number: int,
    goal_findings: Sequence[session.ReviewFinding],
) -> str:
    """The stop comment when the goal's own evidence fails (issue #139).

    Driver-verified findings cost no session, so the walk never starts
    on a goal that already blocks the merge.
    """
    return (
        "\n".join(
            [
                PROGRESS_COMMENT_HEADER,
                "",
                f"Pull request #{pull_request_number}: the incremental review"
                " stopped before any commit session - the pull request goal's"
                " own mechanical claims do not hold.",
                "",
                "This is not a review report: no verdict, no merge ticket.",
                "",
                session.render_commit_section(
                    commit_label="Pull request goal evidence (driver-verified)",
                    findings=list(goal_findings),
                ),
                "",
                "Fix the goal (a `gh pr edit` body correction, or the code a"
                " cited path names), then re-run `make review PR=...`: this"
                " check is driver-side and costs no session.",
            ]
        )
        + "\n"
    )


def review_fix_trailer_violations(*, commit_messages: Sequence[str]) -> list[str]:
    """Check the Review-Fix trailer class mechanically (Decision 2).

    At most one commit may carry the trailer, and it must be the last
    commit of the walk - anything else is a finding, never a silent pass.
    """
    positions = [
        index for index, message in enumerate(commit_messages) if REVIEW_FIX_TRAILER in message
    ]
    violations: list[str] = []
    if len(positions) > 1:
        violations.append(
            f"{len(positions)} commits carry the {REVIEW_FIX_TRAILER} trailer -"
            " at most one is legal, and it must be the last commit (Decision 2)."
        )
    elif positions and positions[0] != len(commit_messages) - 1:
        violations.append(
            f"the {REVIEW_FIX_TRAILER} trailer sits on commit {positions[0] + 1}"
            f" of {len(commit_messages)} - the review-fix commit must be the"
            " mutable tip (Decision 2)."
        )
    return violations


def single_commit_evidence_refusals(
    *,
    findings: Sequence[session.ReviewFinding],
    commit_touched_paths: dict[str, list[str]],
) -> tuple[list[session.ReviewFinding], list[str]]:
    """Refuse composition findings that live entirely inside one commit's diff.

    The mirror of the existing closure refusal: a composition-pass finding
    whose file is touched by exactly one walked commit is a slot finding,
    and its slot is already clean by construction - it can only be curable
    in the single review-fix commit or carving-faulty (Decision 2).
    """
    kept: list[session.ReviewFinding] = []
    refused: list[str] = []
    for finding in findings:
        owners = [sha for sha, paths in commit_touched_paths.items() if finding.file in paths]
        if len(owners) == 1:
            refused.append(
                f"composition finding {finding.file}:{finding.line} ({finding.rule})"
                " lies entirely within commit"
                f" {owners[0][:SHORT_SHA_LENGTH]}'s diff - a slot finding, refused"
                " (Decision 2); classify it carving-faulty or cure it in the"
                " review-fix commit."
            )
        else:
            kept.append(finding)
    return kept, refused


def render_progress_comment(
    *,
    pull_request_number: int,
    commit_reviews: Sequence[CommitReview],
    first_position: int,
    total_commits: int,
    fix_cycle: int,
) -> str:
    """The fail-fast stop comment: the findings now, never a merge ticket.

    One findings block per faulty commit of the stopping batch (a
    one-commit stop posts exactly one, as ever): the registry is the
    reviewer's memory (ADR-0026), so a finding a session saw is never
    dropped, batched or not. The header is deliberately not the
    aggregated report's, and no ``reviewed head:`` or ``Reviewed
    walk:`` line appears here: the merge driver and the sync gate
    parse those lines back, and a partial walk must never read as a
    verdict (issues #41, #50).
    """
    first_review = commit_reviews[0]
    lines: list[str] = [
        PROGRESS_COMMENT_HEADER,
        "",
        f"Pull request #{pull_request_number}: the incremental review"
        f" stopped at commit {first_position + 1} of {total_commits}"
        f" (`{first_review.sha[:SHORT_SHA_LENGTH]}`: {first_review.subject}).",
        "",
    ]
    if len(commit_reviews) > 1:
        lines.append(
            f"The stopping batch carries findings on {len(commit_reviews)}"
            " commit(s) - every finding is on the record below. The"
            " rework fixes each faulty commit itself (amend, rebase the"
            " rest of the branch on it), and every rewritten slot is"
            " re-reviewed against this record."
        )
        lines.append("")
    lines.append(
        "This is not a review report: no verdict, no merge ticket. The"
        " merge driver still requires the aggregated report of a"
        " completed walk over the current head."
    )
    lines.append("")
    for entry in commit_reviews:
        lines.append(
            session.render_commit_section(
                commit_label=(
                    f"Findings of commit {entry.sha[:SHORT_SHA_LENGTH]} ({entry.subject})"
                ),
                findings=entry.findings,
            )
        )
        lines.append("")
    lines.append(
        f"Progress: the first {first_position} commit(s) of the walk"
        " are reviewed clean and checkpointed by SHA - a re-run pays"
        " only the suffix, never the prefix."
    )
    lines.append("")
    lines.append(
        f"Fix cycle {fix_cycle} for this commit slot. Fix the"
        " commit itself (amend it, rebase the rest of the branch"
        " on it), push (force-with-lease), wait for CI, then"
        " re-run `make review PR=...`. Rewriting"
        " this feature branch before its merge is the incremental"
        " contract (ADR-0021); `daily` and `main` stay unwritable"
        " as ever. The validated commits below this faulty slot are"
        " FROZEN: fix this slot and anything above it only - a run"
        " whose head no longer carries the validated prefix is"
        " refused (exit 3, preconditions unmet), never silently"
        " re-walked (Decision 1)."
    )
    return "\n".join(lines) + "\n"


def post_comment_body(*, pull_request_number: int, comment_text: str) -> None:
    """Post one comment on the pull request; warn, never block."""
    completed_process = try_gh(
        arguments=[
            "pr",
            "comment",
            str(pull_request_number),
            "--body",
            comment_text,
        ]
    )
    if completed_process.returncode != EXIT_CODE_SUCCESS:
        print(
            f"Warning: could not post the progress comment"
            f" ({completed_process.stderr.strip()}); the stop is unchanged,"
            " but the audit trail is incomplete.",
            file=sys.stderr,
        )


def fetch_registry_comments(
    *,
    repository_slug: str,
    pull_request_number: int,
) -> list[dict[str, object]]:
    """Fetch the pull request's comment registry through ``gh``.

    The registry is the pull request's own comment history - the
    tamper-evident record the whole loop writes to. The fetch fails
    open: a warning, an empty registry, and the review proceeds
    without memory - never without a verdict.
    """
    completed_process = try_gh(
        arguments=[
            "api",
            f"repos/{repository_slug}/issues/{pull_request_number}/comments"
            f"?per_page={COMMENT_REGISTRY_PAGE_SIZE}",
        ],
    )
    if completed_process.returncode != EXIT_CODE_SUCCESS:
        print(
            "Warning: could not fetch the pull request's comment"
            f" registry ({completed_process.stderr.strip()}); the review"
            " proceeds without slot memory.",
            file=sys.stderr,
        )
        return []
    try:
        payload = json.loads(completed_process.stdout)
    except json.JSONDecodeError:
        print(
            "Warning: the pull request's comment registry did not"
            " answer JSON; the review proceeds without slot memory.",
            file=sys.stderr,
        )
        return []
    if not isinstance(payload, list):
        return []
    return [entry for entry in payload if isinstance(entry, dict)]


def parse_findings_table(*, comment_body: str) -> list[session.ReviewFinding]:
    """Parse the findings rows out of one rendered comment section."""
    findings: list[session.ReviewFinding] = []
    for line in comment_body.splitlines():
        stripped = line.strip()
        if not (stripped.startswith("|") and stripped.endswith("|")):
            continue
        cells = stripped[1:-1].split(" | ")
        if len(cells) != FINDING_TABLE_CELL_COUNT:
            continue
        location, rule, evidence = (cell.strip() for cell in cells)
        if location == "Location" or set(rule) == {"-"}:
            continue
        head, separator, line_number = location.rpartition(":")
        if not separator or not line_number.isdigit():
            continue
        findings.append(
            session.ReviewFinding(
                file=head,
                line=int(line_number),
                rule=rule.replace("\\|", "|"),
                evidence=evidence.replace("\\|", "|"),
            )
        )
    return findings


def parse_slot_stop_comment(
    *,
    comment_body: str,
    slot_position: int,
) -> SlotReviewRecord | None:
    """Parse one driver stop comment; None when it names another slot."""
    if not (
        comment_body.startswith(PROGRESS_COMMENT_HEADER)
        or comment_body.startswith(PROGRESS_CAP_HEADER)
    ):
        return None
    progress_slot = re.search(r"stopped at commit (\d+) of \d+", comment_body)
    cap_slot = re.search(r"commit slot (\d+) \(fix cycle (\d+)\)", comment_body)
    if progress_slot is not None and cap_slot is None:
        slot_position_found = int(progress_slot.group(1)) - 1
        cycle_match = re.search(r"Fix cycle (\d+) for this commit slot", comment_body) or re.search(
            r"Fix cycle (\d+) of at most \d+", comment_body
        )
        fix_cycle = int(cycle_match.group(1)) if cycle_match is not None else 0
    elif cap_slot is not None and progress_slot is None:
        slot_position_found = int(cap_slot.group(1)) - 1
        fix_cycle = int(cap_slot.group(2))
    else:
        return None
    if slot_position_found != slot_position or fix_cycle < 1:
        return None
    sha_match = re.search(r"commit `([0-9a-f]{7,40})`", comment_body) or re.search(
        r"\(`([0-9a-f]{7,40})`", comment_body
    )
    return SlotReviewRecord(
        fix_cycle=fix_cycle,
        short_sha=sha_match.group(1) if sha_match is not None else "",
        findings=parse_findings_table(comment_body=comment_body),
    )


def extract_slot_reviews(
    *,
    comments: Sequence[Mapping[str, object]],
    slot_position: int,
) -> list[SlotReviewRecord]:
    """Carve one commit slot's earlier stops out of the public registry.

    The registry is shared by every slot of the pull request; the
    driver extracts what this slot's session needs alone - its own
    earlier stop comments, with their findings verbatim. The
    registry is the memory, the driver is the editor (ADR-0026).
    """
    records: list[SlotReviewRecord] = []
    for comment in comments:
        body = comment.get("body")
        body_text = body if isinstance(body, str) else ""
        record = parse_slot_stop_comment(
            comment_body=body_text,
            slot_position=slot_position,
        )
        if record is not None:
            records.append(record)
    return records


def parse_birth_verdict_comment(
    *,
    comment_body: str,
) -> tuple[str, list[session.ReviewFinding]] | None:
    """Parse one birth verdict; None when the comment is not one.

    The full SHA line binds the verdict to one commit: a rewritten
    commit (its SHA changed) no longer matches, so its stale
    verdict can never be re-used (ADR-0021 draft).
    """
    if not comment_body.startswith(BIRTH_VERDICT_HEADER):
        return None
    sha_match = re.search(r"Reviewed commit: `([0-9a-f]{40})`", comment_body)
    if sha_match is None:
        return None
    return (
        sha_match.group(1),
        parse_findings_table(comment_body=comment_body),
    )


def extract_birth_verdicts(
    *,
    comments: Sequence[Mapping[str, object]],
) -> dict[str, list[session.ReviewFinding]]:
    """Collect the registry's birth verdicts by full commit SHA."""
    verdicts: dict[str, list[session.ReviewFinding]] = {}
    for comment in comments:
        body = comment.get("body")
        body_text = body if isinstance(body, str) else ""
        parsed = parse_birth_verdict_comment(comment_body=body_text)
        if parsed is not None:
            verdicts[parsed[0]] = parsed[1]
    return verdicts


def render_slot_memory(
    *,
    slot_records: Sequence[SlotReviewRecord],
) -> str | None:
    """Freeze the slot's earlier reviews into one bundle section."""
    if not slot_records:
        return None
    parts = [
        f"## {MEMORY_SECTION_TITLE}",
        "",
        "This commit slot was reviewed before and rewritten since. The",
        "records below are frozen copies of the driver's earlier stop",
        "comments on this pull request - the public registry, and nothing",
        "else. Judge the current attempt on the diff under review: a",
        "previous finding counts again only if it still stands there, and",
        "new findings are reported as on any first review.",
        "",
    ]
    for record in slot_records:
        parts.append(
            f"Fix cycle {record.fix_cycle} (commit `{record.short_sha}`):"
            f" {len(record.findings)} finding(s)."
        )
        for finding in record.findings:
            parts.append(
                f"- `{finding.file}:{finding.line}` - `{finding.rule}` - {finding.evidence}"
            )
        if not record.findings:
            parts.append("- (no findings parsed from the registry)")
        parts.append("")
    return "\n".join(parts).rstrip() + "\n"


def render_birth_verdict_comment(
    *,
    pull_request_number: int,
    commit_review: CommitReview,
    refused_findings: Sequence[str],
) -> str:
    """The birth verdict: one commit's review at assembly time.

    Deliberately none of the merge gate's lines (issues #41,
    #50): the birth verdict is the assembly loop's signal, not a
    merge ticket - the aggregated report of a completed walk over
    the current head stays the only gate record.
    """
    parts = [
        BIRTH_VERDICT_HEADER,
        "",
        f"Pull request #{pull_request_number}: birth verdict of commit"
        f" `{commit_review.sha[:SHORT_SHA_LENGTH]}`"
        f" ({commit_review.subject}) - assembled minutes ago, one"
        " isolated session over this commit's own bundle, before"
        " any walk (ADR-0026).",
        "",
        f"Reviewed commit: `{commit_review.sha}`",
        "",
        session.render_commit_section(
            commit_label=(
                f"Findings of commit {commit_review.sha[:SHORT_SHA_LENGTH]}"
                f" ({commit_review.subject})"
            ),
            findings=commit_review.findings,
        ),
    ]
    if refused_findings:
        parts.append("")
        parts.append("### Refused findings (not counted, ADR-0026)")
        parts.append("")
        for refusal in refused_findings:
            parts.append(f"- {refusal}.")
    parts.extend(
        [
            "",
            "This is a birth verdict, not a review report: no merge"
            " ticket, no gate line. The full walk over the assembled"
            " branch still runs before any merge (ADR-0005).",
        ]
    )
    return "\n".join(parts) + "\n"


def render_report_payload(
    *,
    commit_reviews: Sequence[CommitReview],
    goal_findings: Sequence[session.ReviewFinding],
    composition_findings: Sequence[session.ReviewFinding],
    refused_findings: Sequence[str],
    reviewer_model: str,
    pull_request_number: int,
    head_sha: str,
    composition_reviewer_model: str = "",
) -> dict[str, object]:
    """Aggregate the per-commit reports; the merge driver gates on the totals.

    The payload binds itself to this pull request and this head
    (issue #41): ``pr_number`` and ``head_sha`` are written with the
    counts, at aggregation time, so a binding exists exactly when a
    verdict does - a review run that dies mid-loop can never leave a
    fresh binding beside a stale report.

    The totals count only what stands at the head (issue #50): a
    superseded per-commit finding stays listed, with its superseding
    evidence, and leaves every gate count. The composition findings
    count like any other, and the findings the closure refused
    (ADR-0026) are named in the payload, never counted.
    """
    standing_findings = [
        finding
        for commit_review in commit_reviews
        for finding in commit_review.findings
        if finding.superseded_evidence is None
    ]
    all_findings = standing_findings + list(goal_findings) + list(composition_findings)
    superseded_count = sum(
        1
        for commit_review in commit_reviews
        for finding in commit_review.findings
        if finding.superseded_evidence is not None
    )
    return {
        "goal_findings": [finding_payload(finding=finding) for finding in goal_findings],
        "composition_findings": [
            finding_payload(finding=finding) for finding in composition_findings
        ],
        "refused_findings": list(refused_findings),
        "reviewer_model": reviewer_model,
        "composition_reviewer_model": composition_reviewer_model or reviewer_model,
        "pr_number": pull_request_number,
        "head_sha": head_sha,
        "superseded_count": superseded_count,
        "commits": [
            {
                "sha": commit_review.sha,
                "subject": commit_review.subject,
                "findings": [
                    finding_payload(finding=finding) for finding in commit_review.findings
                ],
            }
            for commit_review in commit_reviews
        ],
        "finding_count": session.count_standing_findings(findings=all_findings),
    }


def render_review_comment(*, report: ReviewReportContext) -> str:
    """Render the aggregated comment: binding, model, goal evidence, commits.

    The header line names the pull request, the exact head this report
    covers and the exact base-to-head walk the sessions walked (issue
    #41, ADR-0016); the merge driver reads the head line back, and the
    main sync gate reads the walk line back, so the record each gate
    audits is the one the sessions produced. Local files alone never
    gate a merge. The comment closes
    with the composition pass section (H5, issue #50) - always
    rendered, even at zero findings, so a report with no composition
    section is a stale one.
    """
    commit_reviews = report.commit_reviews
    goal_findings = report.goal_findings
    composition_findings = report.composition_findings
    refused_findings = report.refused_findings
    reviewer_model = report.reviewer_model
    profile_note = report.profile_note
    composition_reviewer_model = report.composition_reviewer_model or reviewer_model
    composition_profile_note = report.composition_profile_note or profile_note
    pull_request_number = report.pull_request_number
    head_sha = report.head_sha
    walk_base_sha = report.walk_base_sha
    standing_findings = [
        finding
        for commit_review in commit_reviews
        for finding in commit_review.findings
        if finding.superseded_evidence is None
    ]
    all_findings = standing_findings + list(goal_findings) + list(composition_findings)
    superseded_count = sum(
        1
        for commit_review in commit_reviews
        for finding in commit_review.findings
        if finding.superseded_evidence is not None
    )
    comment_parts: list[str] = []
    comment_parts.append("## Reviewer agent report")
    comment_parts.append("")
    comment_parts.append(f"Pull request #{pull_request_number}, reviewed head: `{head_sha}`.")
    comment_parts.append("")
    comment_parts.append(
        f"Reviewed walk: `{walk_base_sha}...{head_sha}` ({len(commit_reviews)} commit(s))."
    )
    comment_parts.append("")
    comment_parts.append(
        f"Reviewer model: `{reviewer_model or 'the CLI default'}` (profile: {profile_note})."
    )
    comment_parts.append(
        "Composition reviewer model:"
        f" `{composition_reviewer_model or 'the CLI default'}`"
        f" (profile: {composition_profile_note})."
    )
    comment_parts.append("")
    comment_parts.append(
        f"{len(commit_reviews)} commit(s) reviewed, each by one isolated"
        " reviewer session, plus one composition pass over the walk:"
        f" {session.count_standing_findings(findings=all_findings)} finding(s),"
        f" {superseded_count} superseded at head."
    )
    if refused_findings:
        comment_parts.append("")
        comment_parts.append("### Refused findings (not counted, ADR-0026)")
        comment_parts.append("")
        for refusal in refused_findings:
            comment_parts.append(f"- {refusal}.")
    if goal_findings:
        comment_parts.append("")
        comment_parts.append(
            session.render_commit_section(
                commit_label="Pull request goal evidence (driver-verified)",
                findings=goal_findings,
            )
        )
    for commit_review in commit_reviews:
        comment_parts.append("")
        comment_parts.append(
            session.render_commit_section(
                commit_label=(
                    f"Commit {commit_review.sha[:SHORT_SHA_LENGTH]}: {commit_review.subject}"
                ),
                findings=commit_review.findings,
            )
        )
    comment_parts.append("")
    comment_parts.append(
        session.render_commit_section(
            commit_label=COMPOSITION_SECTION_LABEL,
            findings=composition_findings,
        )
    )
    comment_parts.append("")
    comment_parts.append(
        "The reviewer never merges and never modifies code (ADR-0006)."
        " The merge driver (`make merge-pr`) refuses to merge while any"
        " finding stands (ADR-0005, ADR-0026)."
    )
    return "\n".join(comment_parts)


def write_review_context(
    *,
    pull_request_number: int,
    head_sha: str,
    reviewer_model: str,
    review_directory: Path,
    composition_reviewer_model: str = "",
) -> None:
    """Write the review context the merge driver will verify (ADR-0005).

    The report alone cannot prove which pull request it reviewed; this
    context binds it to the pull request number and the exact head SHA
    at review time, and records the reviewing model for the audit. The
    merge driver refuses to merge unless the number and the head still
    match - a report for another pull request, or for an older head,
    is stale and the merge is refused. Since issue #41 the report
    payload carries its own binding too; this context stays as audit
    metadata, written before the sessions run.
    """
    review_directory.mkdir(parents=True, exist_ok=True)
    (review_directory / "review-context.json").write_text(
        json.dumps(
            {
                "pr_number": pull_request_number,
                "head_sha": head_sha,
                "reviewer_model": reviewer_model,
                "composition_reviewer_model": composition_reviewer_model or reviewer_model,
            }
        ),
        encoding="utf-8",
    )


def post_review_comment(
    *,
    pull_request_number: int,
    review_directory: Path,
) -> None:
    """Post the review comment through gh; warn, never mask the verdict."""
    comment_path = review_directory / "review-comment.md"
    if not comment_path.is_file():
        print("Warning: no review comment was produced (protocol failure?).")
        return
    completed_process = try_gh(
        arguments=[
            "pr",
            "comment",
            str(pull_request_number),
            "--body-file",
            str(comment_path),
        ]
    )
    if completed_process.returncode != EXIT_CODE_SUCCESS:
        print(
            f"Warning: could not post the review comment"
            f" ({completed_process.stderr.strip()}); the verdict is unchanged,"
            " but the audit trail is incomplete.",
            file=sys.stderr,
        )


def register(subparsers: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    """Register the review subcommand."""
    subparser = subparsers.add_parser(
        "review",
        help="Run the per-commit local review and its composition pass (ADR-0006).",
        description="Run the per-commit local review and its composition pass (ADR-0006).",
    )
    subparser.add_argument(
        "--pr-number",
        type=int,
        required=True,
        help="Number of the pull request to review.",
    )
    subparser.set_defaults(runner=run_review)
    subparser = subparsers.add_parser(
        "review-commit",
        help="Post the birth verdict of the local HEAD commit (ADR-0026).",
        description="Post the birth verdict of the local HEAD commit (ADR-0026).",
    )
    subparser.add_argument(
        "--pr-number",
        type=int,
        required=True,
        help="Number of the pull request the assembled commit belongs to.",
    )
    subparser.set_defaults(runner=run_birth_review)


def review_commit_with_session(
    *,
    goal_text: str,
    commit_sha: str,
    commit_index: int,
    commit_message_text: str,
    decisions: Sequence[tuple[str, str]],
    slot_records: Sequence[SlotReviewRecord],
    reviewer_model: str,
    sessions_root: Path,
) -> tuple[list[session.ReviewFinding], list[str]]:
    """Pay one reviewer session for one commit and close its findings.

    Builds the commit's bundle (with its slot memory and gate record),
    runs the isolated session, and enforces the checklist closure
    (ADR-0026) against the commit's own diff. Returns the accepted
    findings and the closure refusals.
    """
    bundle_text = build_commit_bundle(
        goal_text=goal_text,
        commit_sha=commit_sha,
        commit_message_text=commit_message_text,
        commit_diff_text=commit_diff(commit_sha=commit_sha),
        decisions=decisions,
        slot_memory_text=render_slot_memory(slot_records=slot_records),
        gate_record_text=read_gate_record_for_head(head_sha=commit_sha),
    )
    bundle_path = REVIEW_DIRECTORY / f"commit-{commit_index:02d}.md"
    REVIEW_DIRECTORY.mkdir(parents=True, exist_ok=True)
    bundle_path.write_text(bundle_text, encoding="utf-8")
    answer_text = session.run_reviewer_session(
        model_name=reviewer_model,
        bundle_path=bundle_path,
        session_directory=sessions_root / f"commit-{commit_index:02d}",
    )
    try:
        findings = session.evaluate_answer(answer_text=answer_text)
    except session.ReviewProtocolError as protocol_error:
        raise session.ReviewProtocolError(
            f"the reviewer answer for commit {commit_sha} violated the contract: {protocol_error}"
        ) from protocol_error
    accepted_findings, commit_refused = enforce_finding_closure(
        findings=findings,
        diff_paths=commit_touched_paths(commit_sha=commit_sha),
    )
    return accepted_findings, commit_refused


def run_commit_walk(
    *,
    goal_text: str,
    commit_shas: Sequence[str],
    decisions: Sequence[tuple[str, str]],
    reviewer_model: str,
    sessions_root: Path,
    walk_inputs: WalkInputs | None = None,
) -> CommitWalkOutcome:
    """Run one isolated reviewer session per commit, oldest first.

    Collects the walk (every commit's full message) beside the
    reviews: the composition pass judges the sequence these sessions
    produced, each against its own bundle and nothing else. A
    reviewer answer that violates the contract raises
    ``ReviewProtocolError``; the driver turns that into protocol
    failure. The checklist closure (ADR-0026) runs per commit: a
    finding that cites no rule or lives outside that commit's diff
    is refused, named in a warning, and never counted.

    The incremental walk (flag on, ADR-0021 draft, issue #139) re-uses
    the checkpointed prefix without a session, checkpoints every clean
    commit after its session, and stops at the first commit carrying
    any finding: the stop is not a verdict, the faulty commit is never
    checkpointed, and the caller posts the progress comment. The
    default walk reviews every commit and always completes - the
    flag-off behavior is unchanged.

    When the driver carries a comment registry, each slot's bundle
    gains a frozen memory section - the slot's earlier stop comments
    carved out of the registry (ADR-0026) - so a rewritten slot is
    re-reviewed against its own past judgments, not blind.

    In the assembly mode (draft ADR-0021), the birth verdicts the
    driver extracted from the registry are consumed by full SHA: a
    clean verdict checkpoints its commit without a session, a
    verdict with findings stops the walk with those findings, and
    a commit without a matching verdict is reviewed as usual.
    """
    if review_batch_enabled():
        return run_batched_commit_walk(
            goal_text=goal_text,
            commit_shas=commit_shas,
            decisions=decisions,
            reviewer_model=reviewer_model,
            sessions_root=sessions_root,
            walk_inputs=walk_inputs,
        )
    inputs = walk_inputs if walk_inputs is not None else WalkInputs()
    incremental, incremental_state, registry_comments, birth_verdicts = (
        inputs.incremental,
        inputs.incremental_state,
        inputs.registry_comments,
        inputs.birth_verdicts,
    )
    state = incremental_state or IncrementalWalkState(
        checkpoint_path=None,
        pull_request_number=0,
        walk_base_sha="",
        fix_cycles={},
    )
    commit_reviews: list[CommitReview] = []
    walk: list[CommitWalkEntry] = []
    refused_walk_findings: list[str] = []
    for commit_index, commit_sha in enumerate(commit_shas, start=1):
        commit_position = commit_index - 1
        commit_subject_text = commit_subject(commit_sha=commit_sha)
        commit_message_text = commit_message(commit_sha=commit_sha)
        walk.append(
            CommitWalkEntry(
                sha=commit_sha,
                subject=commit_subject_text,
                message=commit_message_text,
            )
        )
        if commit_position < len(state.resume_reviews):
            resumed_review = state.resume_reviews[commit_position]
            if resumed_review.sha != commit_sha:
                print(
                    f"Warning: the checkpointed review at position {commit_position + 1}"
                    f" names {resumed_review.sha[:SHORT_SHA_LENGTH]} but the walk carries"
                    f" {commit_sha[:SHORT_SHA_LENGTH]} - the cache is stale for this slot,"
                    " the session is re-paid (issue #159)."
                )
            else:
                commit_reviews.append(resumed_review)
                print(
                    f"Commit {commit_sha[:SHORT_SHA_LENGTH]}:"
                    " re-used from the checkpoint - no session re-paid."
                )
                continue
        birth_findings = birth_verdicts.get(commit_sha) if birth_verdicts is not None else None
        accepted_findings: list[session.ReviewFinding]
        commit_refused: list[str] = []
        if birth_findings is None:
            slot_records = (
                extract_slot_reviews(
                    comments=registry_comments,
                    slot_position=commit_position,
                )
                if registry_comments is not None
                else []
            )
            accepted_findings, commit_refused = review_commit_with_session(
                goal_text=goal_text,
                commit_sha=commit_sha,
                commit_index=commit_index,
                commit_message_text=commit_message_text,
                decisions=decisions,
                slot_records=slot_records,
                reviewer_model=reviewer_model,
                sessions_root=sessions_root,
            )
            refused_walk_findings.extend(commit_refused)
            for refusal in commit_refused:
                print(f"Warning: {refusal}.")
        else:
            accepted_findings = list(birth_findings)
            if birth_findings:
                print(
                    f"Commit {commit_sha[:SHORT_SHA_LENGTH]}: the birth verdict"
                    f" on the registry carries {len(birth_findings)} finding(s)"
                    " - the walk stops here (ADR-0021 draft)."
                )
            else:
                print(
                    f"Commit {commit_sha[:SHORT_SHA_LENGTH]}: clean birth verdict"
                    " on the registry - no session re-paid."
                )
        commit_review = CommitReview(
            sha=commit_sha,
            subject=commit_subject_text,
            findings=accepted_findings,
        )
        if incremental and commit_review.findings:
            return CommitWalkOutcome(
                commit_reviews=commit_reviews,
                walk=walk,
                stopped_index=commit_position,
                stopped_review=commit_review,
                refused_findings=refused_walk_findings,
            )
        commit_reviews.append(commit_review)
        if incremental and state.checkpoint_path is not None:
            save_checkpoint_store(
                path=state.checkpoint_path,
                pull_request_number=state.pull_request_number,
                walk_base_sha=state.walk_base_sha,
                commit_reviews=commit_reviews,
                fix_cycles=state.fix_cycles,
            )
        print(
            f"Commit {commit_sha[:SHORT_SHA_LENGTH]}:"
            f" {len(accepted_findings)} finding(s),"
            f" {len(commit_refused)} refused by the closure."
        )
    return CommitWalkOutcome(
        commit_reviews=commit_reviews,
        walk=walk,
        stopped_index=None,
        stopped_review=None,
        refused_findings=refused_walk_findings,
    )


def next_batch_positions(
    *,
    commit_shas: Sequence[str],
    start_position: int,
    resume_reviews: Sequence[CommitReview],
    birth_verdicts: Mapping[str, list[session.ReviewFinding]] | None,
    max_lines: int,
) -> list[int]:
    """The consecutive positions sharing one batch session from a start.

    A member joins only when it would pay a session of its own (not a
    checkpointed resume, not a registry birth verdict) and only while
    the summed probe count stays within the cap. The starting commit
    always forms a batch, over the cap or not: admission is the size
    door's job (R8), never this cap's.
    """
    positions = [start_position]
    total_lines = probe.commit_changed_lines(commit=commit_shas[start_position])
    while positions[-1] + 1 < len(commit_shas):
        next_position = positions[-1] + 1
        if (
            next_position < len(resume_reviews)
            and resume_reviews[next_position].sha == commit_shas[next_position]
        ):
            break
        if birth_verdicts is not None and commit_shas[next_position] in birth_verdicts:
            break
        next_lines = probe.commit_changed_lines(commit=commit_shas[next_position])
        if total_lines + next_lines > max_lines:
            break
        positions.append(next_position)
        total_lines += next_lines
    return positions


def batched_sessionless_review(
    *,
    commit_shas: Sequence[str],
    position: int,
    resume_reviews: Sequence[CommitReview],
    birth_verdicts: Mapping[str, list[session.ReviewFinding]] | None,
) -> tuple[CommitReview, bool] | None:
    """The review consumed without a session, and whether it may stop the walk.

    None: this position pays a session (a stale cache, or no registry
    verdict). The bool says the review came from the registry's birth
    verdict: its findings stop the incremental walk (ADR-0021 draft).
    A checkpointed resume never stops - its review is settled data.
    """
    commit_sha = commit_shas[position]
    if position < len(resume_reviews):
        resumed_review = resume_reviews[position]
        if resumed_review.sha != commit_sha:
            print(
                f"Warning: the checkpointed review at position {position + 1}"
                f" names {resumed_review.sha[:SHORT_SHA_LENGTH]} but the walk carries"
                f" {commit_sha[:SHORT_SHA_LENGTH]} - the cache is stale for this slot,"
                " the session is re-paid (issue #159)."
            )
        else:
            print(
                f"Commit {commit_sha[:SHORT_SHA_LENGTH]}:"
                " re-used from the checkpoint - no session re-paid."
            )
            return resumed_review, False
    birth_findings = birth_verdicts.get(commit_sha) if birth_verdicts is not None else None
    if birth_findings is None:
        return None
    if birth_findings:
        print(
            f"Commit {commit_sha[:SHORT_SHA_LENGTH]}: the birth verdict"
            f" on the registry carries {len(birth_findings)} finding(s)"
            " - the walk stops here (ADR-0021 draft)."
        )
    else:
        print(
            f"Commit {commit_sha[:SHORT_SHA_LENGTH]}: clean birth verdict"
            " on the registry - no session re-paid."
        )
    return (
        CommitReview(
            sha=commit_sha,
            subject=commit_subject(commit_sha=commit_sha),
            findings=list(birth_findings),
        ),
        True,
    )


def run_batch_session(
    *,
    goal_text: str,
    commit_shas: Sequence[str],
    batch_positions: Sequence[int],
    registry_comments: Sequence[Mapping[str, object]] | None,
    decisions: Sequence[tuple[str, str]],
    reviewer_model: str,
    sessions_root: Path,
) -> tuple[dict[int, list[session.ReviewFinding]], list[str]]:
    """One batch's session: the bundle, the answer, the per-member closure.

    Returns every member's accepted findings keyed by position, and
    the closure's refusals (named, never counted, ADR-0026). An answer
    that names a commit outside the batch is a protocol violation:
    fail closed, never guess.
    """
    batch_label = f"batch-{batch_positions[0] + 1:02d}-{batch_positions[-1] + 1:02d}"
    slot_memory_texts: list[str | None] = []
    for batch_position in batch_positions:
        slot_records = (
            extract_slot_reviews(
                comments=registry_comments,
                slot_position=batch_position,
            )
            if registry_comments is not None
            else []
        )
        slot_memory_texts.append(render_slot_memory(slot_records=slot_records))
    bundle_text = build_batch_bundle(
        goal_text=goal_text,
        commit_shas=[commit_shas[batch_position] for batch_position in batch_positions],
        commit_messages=[
            commit_message(commit_sha=commit_shas[batch_position])
            for batch_position in batch_positions
        ],
        commit_diffs=[
            commit_diff(commit_sha=commit_shas[batch_position])
            for batch_position in batch_positions
        ],
        decisions=decisions,
        slot_memory_texts=slot_memory_texts,
        gate_record_text=read_gate_record_for_head(head_sha=commit_shas[batch_positions[-1]]),
    )
    REVIEW_DIRECTORY.mkdir(parents=True, exist_ok=True)
    bundle_path = REVIEW_DIRECTORY / f"{batch_label}.md"
    bundle_path.write_text(bundle_text, encoding="utf-8")
    answer_text = session.run_reviewer_batch_session(
        model_name=reviewer_model,
        bundle_path=bundle_path,
        session_directory=sessions_root / batch_label,
    )
    try:
        attributed_findings = session.parse_batch_report(answer_text=answer_text)
    except session.ReviewProtocolError as protocol_error:
        raise session.ReviewProtocolError(
            f"the reviewer answer for {batch_label} violated the contract: {protocol_error}"
        ) from protocol_error
    position_by_sha = {
        commit_shas[batch_position]: batch_position for batch_position in batch_positions
    }
    findings_by_position: dict[int, list[session.ReviewFinding]] = {
        batch_position: [] for batch_position in batch_positions
    }
    refused_findings: list[str] = []
    for finding_sha, finding in attributed_findings:
        finding_position = position_by_sha.get(finding_sha)
        if finding_position is None:
            raise session.ReviewProtocolError(
                f"the batch answer attributes a finding to"
                f" {finding_sha[:SHORT_SHA_LENGTH]}, a commit outside the"
                f" batch under review ({batch_label})"
            )
        accepted_findings, member_refused = enforce_finding_closure(
            findings=[finding],
            diff_paths=commit_touched_paths(commit_sha=commit_shas[finding_position]),
        )
        refused_findings.extend(member_refused)
        findings_by_position[finding_position].extend(accepted_findings)
    return findings_by_position, refused_findings


def batched_stop_outcome(
    *,
    commit_shas: Sequence[str],
    walk: list[CommitWalkEntry],
    batch_positions: Sequence[int],
    findings_by_position: Mapping[int, list[session.ReviewFinding]],
    commit_reviews: list[CommitReview],
    refused_walk_findings: list[str],
    checkpoint_prefix: Callable[[], None],
) -> CommitWalkOutcome:
    """The stop record when a batch carries findings in incremental mode.

    The first member carrying findings stops the walk; every member
    before it is checkpointed clean, and every faulty member of the
    batch is on the stopped batch's record - the registry is the
    memory, no finding a session saw is dropped.
    """
    faulty_positions = [
        batch_position for batch_position in batch_positions if findings_by_position[batch_position]
    ]
    first_faulty = faulty_positions[0]
    for batch_position in batch_positions:
        if batch_position >= first_faulty:
            break
        commit_reviews.append(
            CommitReview(
                sha=commit_shas[batch_position],
                subject=walk[batch_position].subject,
                findings=[],
            )
        )
        checkpoint_prefix()
    stopped_batch = tuple(
        CommitReview(
            sha=commit_shas[batch_position],
            subject=walk[batch_position].subject,
            findings=findings_by_position[batch_position],
        )
        for batch_position in faulty_positions
    )
    return CommitWalkOutcome(
        commit_reviews=commit_reviews,
        walk=walk,
        stopped_index=first_faulty,
        stopped_review=stopped_batch[0],
        refused_findings=refused_walk_findings,
        stopped_batch=stopped_batch,
    )


def run_batched_commit_walk(
    *,
    goal_text: str,
    commit_shas: Sequence[str],
    decisions: Sequence[tuple[str, str]],
    reviewer_model: str,
    sessions_root: Path,
    walk_inputs: WalkInputs | None = None,
) -> CommitWalkOutcome:
    """Run one isolated reviewer session per batch of consecutive commits.

    The batched walk (ADR-0021 draft amendment, owner directive of
    2026-12-15): consecutive commits that each need a session share
    ONE reviewer session while their summed probe count (additions
    plus deletions, tests excluded) stays within the cap - the
    measured session cost is fixed per session, not per line.

    Every finding names the commit it flags by full SHA; the
    checklist closure runs per member against that member's own diff
    (ADR-0026). The stop is the batch's: the first member carrying
    findings stops the walk, the members before it are checkpointed
    clean, and EVERY faulty member of the batch is on the stop
    comment's record - the registry is the memory, no finding a
    session saw is ever dropped.

    Everything else is the incremental walk's own contract
    (ADR-0021 draft): the checkpointed prefix is never re-paid, a
    birth verdict is consumed by SHA without a session, and the
    walk, not the verdicts, stays the only gate record.
    """
    inputs = walk_inputs if walk_inputs is not None else WalkInputs()
    incremental = inputs.incremental
    registry_comments = inputs.registry_comments
    birth_verdicts = inputs.birth_verdicts
    state = inputs.incremental_state or IncrementalWalkState(
        checkpoint_path=None,
        pull_request_number=0,
        walk_base_sha="",
        fix_cycles={},
    )
    max_lines = review_batch_max_lines()
    resume_reviews = list(state.resume_reviews)
    commit_reviews: list[CommitReview] = []
    walk: list[CommitWalkEntry] = []
    refused_walk_findings: list[str] = []

    def checkpoint_prefix() -> None:
        if incremental and state.checkpoint_path is not None:
            save_checkpoint_store(
                path=state.checkpoint_path,
                pull_request_number=state.pull_request_number,
                walk_base_sha=state.walk_base_sha,
                commit_reviews=commit_reviews,
                fix_cycles=state.fix_cycles,
            )

    index = 0
    while index < len(commit_shas):
        position = index
        commit_sha = commit_shas[position]
        walk.append(
            CommitWalkEntry(
                sha=commit_sha,
                subject=commit_subject(commit_sha=commit_sha),
                message=commit_message(commit_sha=commit_sha),
            )
        )
        consumed = batched_sessionless_review(
            commit_shas=commit_shas,
            position=position,
            resume_reviews=resume_reviews,
            birth_verdicts=birth_verdicts,
        )
        if consumed is not None:
            member_review, from_registry = consumed
            if incremental and from_registry and member_review.findings:
                return CommitWalkOutcome(
                    commit_reviews=commit_reviews,
                    walk=walk,
                    stopped_index=position,
                    stopped_review=member_review,
                    refused_findings=refused_walk_findings,
                    stopped_batch=(member_review,),
                )
            commit_reviews.append(member_review)
            checkpoint_prefix()
            index += 1
            continue
        batch_positions = next_batch_positions(
            commit_shas=commit_shas,
            start_position=position,
            resume_reviews=resume_reviews,
            birth_verdicts=birth_verdicts,
            max_lines=max_lines,
        )
        for batch_position in batch_positions[1:]:
            batch_sha = commit_shas[batch_position]
            walk.append(
                CommitWalkEntry(
                    sha=batch_sha,
                    subject=commit_subject(commit_sha=batch_sha),
                    message=commit_message(commit_sha=batch_sha),
                )
            )
        findings_by_position, batch_refused = run_batch_session(
            goal_text=goal_text,
            commit_shas=commit_shas,
            batch_positions=batch_positions,
            registry_comments=registry_comments,
            decisions=decisions,
            reviewer_model=reviewer_model,
            sessions_root=sessions_root,
        )
        refused_walk_findings.extend(batch_refused)
        for refusal in batch_refused:
            print(f"Warning: {refusal}.")
        batch_label = f"batch-{batch_positions[0] + 1:02d}-{batch_positions[-1] + 1:02d}"
        faulty_positions = [
            batch_position
            for batch_position in batch_positions
            if findings_by_position[batch_position]
        ]
        if faulty_positions and incremental:
            return batched_stop_outcome(
                commit_shas=commit_shas,
                walk=walk,
                batch_positions=batch_positions,
                findings_by_position=findings_by_position,
                commit_reviews=commit_reviews,
                refused_walk_findings=refused_walk_findings,
                checkpoint_prefix=checkpoint_prefix,
            )
        for batch_position in batch_positions:
            member_review = CommitReview(
                sha=commit_shas[batch_position],
                subject=walk[batch_position].subject,
                findings=findings_by_position[batch_position],
            )
            commit_reviews.append(member_review)
            checkpoint_prefix()
            print(
                f"Commit {member_review.sha[:SHORT_SHA_LENGTH]}:"
                f" {len(member_review.findings)} finding(s)"
                f" [reviewed in {batch_label}]."
            )
        index = batch_positions[-1] + 1
    return CommitWalkOutcome(
        commit_reviews=commit_reviews,
        walk=walk,
        stopped_index=None,
        stopped_review=None,
        refused_findings=refused_walk_findings,
    )


def run_composition_pass(
    *,
    goal_text: str,
    walk: Sequence[CommitWalkEntry],
    commit_reviews: Sequence[CommitReview],
    decisions: Sequence[tuple[str, str]],
    base_ref: str,
    reviewer_model: str,
    sessions_root: Path,
) -> tuple[list[CommitReview], list[session.ReviewFinding], list[str]]:
    """Run the composition session over the walk, then apply its supersessions.

    The one session that sees the whole sequence (H5, issue #50): its
    bundle carries the commit walk, the per-commit findings and the
    whole base-to-head diff. A malformed answer raises
    ``ReviewProtocolError`` (protocol failure); the supersessions it
    carries are resolved fail-closed against the walk, and the
    returned reviews count only the findings standing at the head.
    The checklist closure (ADR-0026) runs over the whole diff: a
    composition finding that cites no rule or lives outside the
    diff is refused, named in a warning, and never counted.
    """
    full_diff_text = run_git(arguments=["diff", "--no-color", f"origin/{base_ref}..HEAD"])
    composition_bundle_path = REVIEW_DIRECTORY / COMPOSITION_BUNDLE_FILE_NAME
    composition_bundle_path.write_text(
        build_composition_bundle(
            goal_text=goal_text,
            walk=walk,
            commit_reviews=commit_reviews,
            full_diff_text=full_diff_text,
            decisions=decisions,
        ),
        encoding="utf-8",
    )
    composition_answer_text = session.run_composition_session(
        model_name=reviewer_model,
        bundle_path=composition_bundle_path,
        session_directory=sessions_root / "composition",
    )
    try:
        composition_findings, supersessions = session.evaluate_composition_answer(
            answer_text=composition_answer_text
        )
    except session.ReviewProtocolError as protocol_error:
        raise session.ReviewProtocolError(
            f"the composition answer violated the contract: {protocol_error}"
        ) from protocol_error
    accepted_composition, composition_refused = enforce_finding_closure(
        findings=composition_findings,
        diff_paths=touched_paths(base_ref=base_ref),
    )
    for refusal in composition_refused:
        print(f"Warning: {refusal}.")
    rebuilt_reviews, superseded_count = apply_supersessions(
        commit_reviews=commit_reviews,
        supersessions=supersessions,
    )
    print(
        f"Composition pass: {len(accepted_composition)} finding(s),"
        f" {len(composition_refused)} refused by the closure,"
        f" {superseded_count} finding(s) superseded at head."
    )
    return rebuilt_reviews, accepted_composition, composition_refused


def resolve_reviewer_model(
    *,
    pull_request: dict[str, object],
    base_ref: str,
    role: ReviewerRole = "commit",
) -> tuple[str, str]:
    """Resolve one role's model and note: override, profile or default.

    The default remains the commit role for callers of the original API;
    the composition caller explicitly selects ``pr``. The environment
    override intentionally wins for both roles.
    """
    reviewer_profile = resolve_reviewer_profile(
        label_names=item_label_names(item=pull_request),
        paths=touched_paths(base_ref=base_ref),
        routing_table=load_routing_table(),
        role=role,
    )
    reviewer_model = session.load_model_name()
    if reviewer_model:
        return reviewer_model, "REVIEWER_MODEL override"
    if reviewer_profile is not None:
        return reviewer_profile.model, reviewer_profile.name
    return "", "unrouted"


def prepare_incremental_state(
    *,
    incremental: bool,
    goal_findings: Sequence[session.ReviewFinding],
    checkpoint_path: Path | None,
    pull_request_number: int,
    walk_base_sha: str,
    commit_shas: Sequence[str],
) -> tuple[list[CommitReview], dict[str, int], int | None]:
    """Load the checkpointed prefix; an exit code stands in when the goal blocks.

    Driver-verified goal findings cost no session, so the incremental
    walk never starts on a goal that already blocks the merge.
    """
    if not incremental:
        return [], {}, None
    if goal_findings:
        post_comment_body(
            pull_request_number=pull_request_number,
            comment_text=render_goal_progress_comment(
                pull_request_number=pull_request_number,
                goal_findings=goal_findings,
            ),
        )
        return [], {}, EXIT_CODE_CRITERIA_UNMET
    if checkpoint_path is None:
        return [], {}, None
    if review_reset_enabled():
        # Decision 3: the explicit review reset - never silent, never automatic.
        if checkpoint_path.is_file():
            checkpoint_path.unlink()
            post_comment_body(
                pull_request_number=pull_request_number,
                comment_text=(
                    f"{REVIEW_RESET_COMMENT_HEADER}\n\n"
                    f"Pull request #{pull_request_number}: the checkpoint store"
                    f" was voided by {REVIEW_RESET_VARIABLE}=1 (explicit reset"
                    " request). The walk starts over in full. This comment is"
                    " registry memory: later slot reviews read it."
                ),
            )
            print(f"Review reset: {checkpoint_path.name} voided - full walk.")
        return [], {}, None
    try:
        resume_reviews, fix_cycles = load_checkpoint_store(
            path=checkpoint_path,
            pull_request_number=pull_request_number,
            walk_base_sha=walk_base_sha,
            commit_shas=commit_shas,
        )
    except PrefixRewrittenError as rewritten:
        print(f"Review refused: {rewritten}", file=sys.stderr)
        return [], {}, EXIT_CODE_PRECONDITIONS_UNMET
    if resume_reviews:
        print(
            f"Resuming: {len(resume_reviews)} checkpointed commit(s) re-used - no session re-paid."
        )
    return resume_reviews, fix_cycles, None


def handle_stopped_walk(
    *,
    outcome: CommitWalkOutcome,
    checkpoint_path: Path | None,
    pull_request_number: int,
    walk_base_sha: str,
    fix_cycles: dict[str, int],
    total_commits: int,
) -> int | None:
    """Post an incremental walk's stop; None when the walk completed.

    The stop is not a verdict: the progress comment carries none of the
    lines the merge driver and the sync gate parse back (issues #41, #50).
    """
    if outcome.stopped_review is None or outcome.stopped_index is None:
        return None
    parent_sha = (
        outcome.walk[outcome.stopped_index - 1].sha if outcome.stopped_index > 0 else walk_base_sha
    )
    fix_cycle = next_fix_cycle(fix_cycles=fix_cycles, parent_sha=parent_sha)
    fix_cycles[parent_sha] = fix_cycle
    if checkpoint_path is not None:
        save_checkpoint_store(
            path=checkpoint_path,
            pull_request_number=pull_request_number,
            walk_base_sha=walk_base_sha,
            commit_reviews=outcome.commit_reviews,
            fix_cycles=fix_cycles,
        )
    post_comment_body(
        pull_request_number=pull_request_number,
        comment_text=render_progress_comment(
            pull_request_number=pull_request_number,
            commit_reviews=outcome.stopped_batch or (outcome.stopped_review,),
            first_position=outcome.stopped_index,
            total_commits=total_commits,
            fix_cycle=fix_cycle,
        ),
    )
    return EXIT_CODE_CRITERIA_UNMET


def write_review_artifacts(*, report: ReviewReportContext) -> None:
    """Write the report and the comment, then post the comment on the item."""
    commit_reviews = report.commit_reviews
    goal_findings = report.goal_findings
    composition_findings = report.composition_findings
    refused_findings = report.refused_findings
    reviewer_model = report.reviewer_model
    pull_request_number = report.pull_request_number
    head_sha = report.head_sha
    (REVIEW_DIRECTORY / "review-report.json").write_text(
        json.dumps(
            render_report_payload(
                commit_reviews=commit_reviews,
                goal_findings=goal_findings,
                composition_findings=composition_findings,
                refused_findings=refused_findings,
                reviewer_model=reviewer_model,
                pull_request_number=pull_request_number,
                head_sha=head_sha,
                composition_reviewer_model=report.composition_reviewer_model,
            ),
            indent=2,
        ),
        encoding="utf-8",
    )
    (REVIEW_DIRECTORY / "review-comment.md").write_text(
        render_review_comment(report=report),
        encoding="utf-8",
    )
    post_review_comment(
        pull_request_number=pull_request_number,
        review_directory=REVIEW_DIRECTORY,
    )


def verdict_exit_code(
    *,
    commit_reviews: Sequence[CommitReview],
    goal_findings: Sequence[session.ReviewFinding],
    composition_findings: Sequence[session.ReviewFinding],
    incremental: bool,
    checkpoint_path: Path | None,
) -> int:
    """The aggregated exit code; a clean verdict deletes the checkpoint store."""
    standing_findings = [
        finding
        for commit_review in commit_reviews
        for finding in commit_review.findings
        if finding.superseded_evidence is None
    ]
    all_findings = standing_findings + list(goal_findings) + list(composition_findings)
    if session.count_standing_findings(findings=all_findings) > 0:
        return EXIT_CODE_CRITERIA_UNMET
    if incremental and checkpoint_path is not None:
        checkpoint_path.unlink(missing_ok=True)
    return EXIT_CODE_SUCCESS


def rebase_onto_base(*, base_ref: str) -> None:
    """Fetch the base ref and rebase the current branch onto its tip.

    The review flow starts here: a branch left on a stale base wastes
    the whole walk (ADR-0022). The fetch is always fresh - a stale
    remote-tracking ref would hide the very staleness this fixes -
    and the rebase is a no-op when the branch is already current.
    When the rebase rewrites commits, the local HEAD changes and the
    head-matches-pushed precondition below refuses the review (exit
    3): push the rebased branch, wait for CI, re-run.
    """
    run_git(arguments=["fetch", "--quiet", "origin", base_ref])
    run_git(arguments=["rebase", f"origin/{base_ref}"])


def collect_door_refusals(
    *,
    commit_shas: list[str],
    size_refusal: str | None,
    precondition_refusal: str | None,
    repository_slug: str,
    pull_request_number: int,
    pull_request_body: object,
    walk_base_sha: str,
) -> tuple[list[dict[str, object]] | None, str | None]:
    """Gather the registry and size-door refusals; the first one wins.

    Returns the registry comments (the walk reuses them for the birth
    verdicts) and the first refusal found, if any, in door order:
    preconditions, registry rewrite, pull-request size, commit size.
    """
    if not commit_shas:
        return None, precondition_refusal
    registry_comments = fetch_registry_comments(
        repository_slug=repository_slug,
        pull_request_number=pull_request_number,
    )
    rewrite_refusal = registry_rewrite_refusal(
        registry_comments=registry_comments,
        walk_base_sha=walk_base_sha,
        commit_shas=commit_shas,
        pull_request_number=pull_request_number,
    )
    walk_size_text = walk_size_refusal(
        commit_shas=commit_shas,
        pull_request_body=pull_request_body,
    )
    for refusal in (precondition_refusal, rewrite_refusal, walk_size_text, size_refusal):
        if refusal is not None:
            return registry_comments, refusal
    return registry_comments, None


def run_review(*, arguments: argparse.Namespace) -> int:
    """Entry point: pull request number in, aggregated verdict out."""
    repository_slug = resolve_repository_slug()
    pull_request = fetch_pull_request(
        repository_slug=repository_slug,
        pull_request_number=arguments.pr_number,
    )
    head_sha = extract_head_sha(pull_request=pull_request)
    base_ref_container = pull_request.get("base")
    base_ref = (
        base_ref_container.get("ref", "daily") if isinstance(base_ref_container, dict) else "daily"
    )
    rebase_onto_base(base_ref=base_ref)
    refusal_reason = review_preconditions_refusal(
        head_sha=head_sha,
        local_head=run_git(arguments=["rev-parse", "HEAD"]).strip(),
        pending_changes=run_git(arguments=["status", "--porcelain"]).strip(),
        check_runs=fetch_check_runs(
            repository_slug=repository_slug,
            head_sha=head_sha,
        ),
        base_ref=base_ref,
    )
    commit_shas = list_commit_shas(base_ref=base_ref) if refusal_reason is None else []
    if not commit_shas and refusal_reason is None:
        print(
            "Review refused: the branch has no commits over its base - the"
            " pull request is empty (rebase it, or close it).",
            file=sys.stderr,
        )
        return EXIT_CODE_CRITERIA_UNMET
    walk_base_sha = run_git(arguments=["rev-parse", f"origin/{base_ref}"]).strip()
    size_refusal = commit_size_refusal(commit_shas=commit_shas) if commit_shas else None
    registry_comments, refusal = collect_door_refusals(
        commit_shas=commit_shas,
        size_refusal=size_refusal,
        precondition_refusal=refusal_reason,
        repository_slug=repository_slug,
        pull_request_number=arguments.pr_number,
        pull_request_body=pull_request.get("body"),
        walk_base_sha=walk_base_sha,
    )
    if refusal is not None:
        print(f"Review refused: {refusal}.", file=sys.stderr)
        return EXIT_CODE_PRECONDITIONS_UNMET
    goal_text = load_pr_goal(pull_request=pull_request)
    write_pr_goal(goal_text=goal_text, review_directory=REVIEW_DIRECTORY)
    reviewer_model, profile_note = resolve_reviewer_model(
        pull_request=pull_request,
        base_ref=base_ref,
        role="commit",
    )
    composition_reviewer_model, composition_profile_note = resolve_reviewer_model(
        pull_request=pull_request,
        base_ref=base_ref,
        role="pr",
    )
    write_review_context(
        pull_request_number=arguments.pr_number,
        head_sha=head_sha,
        reviewer_model=reviewer_model,
        review_directory=REVIEW_DIRECTORY,
        composition_reviewer_model=composition_reviewer_model,
    )
    goal_findings = verify_goal_evidence(goal_text=goal_text, repository_slug=repository_slug)
    if goal_findings:
        print(
            f"Pull request goal: {len(goal_findings)} goal-evidence"
            " finding(s) - the merge driver will refuse."
        )
    assembly = assembly_review_enabled()
    incremental = incremental_review_enabled() or assembly
    if not incremental:
        registry_comments = None
    birth_verdicts = (
        extract_birth_verdicts(comments=registry_comments)
        if assembly and registry_comments is not None
        else None
    )
    checkpoint_path = (
        resolve_checkpoint_path(pull_request_number=arguments.pr_number) if incremental else None
    )
    resume_reviews, fix_cycles, early_exit = prepare_incremental_state(
        incremental=incremental,
        goal_findings=goal_findings,
        checkpoint_path=checkpoint_path,
        pull_request_number=arguments.pr_number,
        walk_base_sha=walk_base_sha,
        commit_shas=commit_shas,
    )
    if early_exit is not None:
        return early_exit
    decisions = collect_decisions()
    print(
        f"Reviewing PR #{arguments.pr_number} against {base_ref}:"
        f" {len(commit_shas)} commit(s), one reviewer session each"
        f" (commit model `{reviewer_model or 'the CLI default'}`, profile {profile_note};"
        f" composition model `{composition_reviewer_model or 'the CLI default'}`,"
        f" profile {composition_profile_note})."
    )
    sessions_root = REVIEW_DIRECTORY / f"pr-{arguments.pr_number}"
    if sessions_root.exists():
        shutil.rmtree(sessions_root)
    try:
        walk_outcome = run_commit_walk(
            goal_text=goal_text,
            commit_shas=commit_shas,
            decisions=decisions,
            reviewer_model=reviewer_model,
            sessions_root=sessions_root,
            walk_inputs=WalkInputs(
                incremental=incremental,
                incremental_state=IncrementalWalkState(
                    checkpoint_path=checkpoint_path,
                    pull_request_number=arguments.pr_number,
                    walk_base_sha=walk_base_sha,
                    fix_cycles=fix_cycles,
                    resume_reviews=resume_reviews,
                ),
                registry_comments=registry_comments,
                birth_verdicts=birth_verdicts,
            ),
        )
        stop_exit = handle_stopped_walk(
            outcome=walk_outcome,
            checkpoint_path=checkpoint_path,
            pull_request_number=arguments.pr_number,
            walk_base_sha=walk_base_sha,
            fix_cycles=fix_cycles,
            total_commits=len(commit_shas),
        )
        if stop_exit is not None:
            return stop_exit
        commit_reviews, composition_findings, composition_refused = run_composition_pass(
            goal_text=goal_text,
            walk=walk_outcome.walk,
            commit_reviews=walk_outcome.commit_reviews,
            decisions=decisions,
            base_ref=base_ref,
            reviewer_model=composition_reviewer_model,
            sessions_root=sessions_root,
        )
        # Decision 2: the Review-Fix class is checked mechanically, and
        # composition findings that live inside one commit's diff are refused.
        commit_messages = [commit_message(commit_sha=sha) for sha in commit_shas]
        trailer_violations = review_fix_trailer_violations(commit_messages=commit_messages)
        touched = {sha: commit_touched_paths(commit_sha=sha) for sha in commit_shas}
        composition_findings, single_commit_refused = single_commit_evidence_refusals(
            findings=composition_findings,
            commit_touched_paths=touched,
        )
        composition_refused = [*composition_refused, *trailer_violations, *single_commit_refused]
    except session.ReviewProtocolError as protocol_error:
        print(f"Error: {protocol_error}.", file=sys.stderr)
        return EXIT_CODE_PROTOCOL_FAILURE
    write_review_artifacts(
        report=ReviewReportContext(
            commit_reviews=commit_reviews,
            goal_findings=goal_findings,
            composition_findings=composition_findings,
            refused_findings=[*walk_outcome.refused_findings, *composition_refused],
            reviewer_model=reviewer_model,
            profile_note=profile_note,
            pull_request_number=arguments.pr_number,
            head_sha=head_sha,
            walk_base_sha=walk_base_sha,
            composition_reviewer_model=composition_reviewer_model,
            composition_profile_note=composition_profile_note,
        )
    )
    return verdict_exit_code(
        commit_reviews=commit_reviews,
        goal_findings=goal_findings,
        composition_findings=composition_findings,
        incremental=incremental,
        checkpoint_path=checkpoint_path,
    )


def run_birth_review(*, arguments: argparse.Namespace) -> int:
    """Entry point of ``review-commit``: the birth verdict of the HEAD.

    The assembly loop calls this once per commit, at creation
    time (ADR-0026): one isolated reviewer session over the
    commit's own bundle - the PR goal, the commit's message, its
    diff - the closure applied, the verdict posted on the pull
    request. The walk over the assembled branch is a separate,
    later act: this primitive never writes a checkpoint, never
    parses a gate line, never merges anything.
    """
    repository_slug = resolve_repository_slug()
    pull_request = fetch_pull_request(
        repository_slug=repository_slug,
        pull_request_number=arguments.pr_number,
    )
    base_ref_container = pull_request.get("base")
    base_ref = (
        base_ref_container.get("ref", "daily") if isinstance(base_ref_container, dict) else "daily"
    )
    local_head = run_git(arguments=["rev-parse", "HEAD"]).strip()
    pending_changes = run_git(arguments=["status", "--porcelain"]).strip()
    if pending_changes:
        print(
            "Birth review refused: the tree is not clean - the"
            " commit is not assembled yet; finish the commit first"
            " (exit 3, preconditions unmet).",
            file=sys.stderr,
        )
        return EXIT_CODE_PRECONDITIONS_UNMET
    size_refusal = commit_size_refusal(commit_shas=[local_head])
    if size_refusal is not None:
        print(f"Birth review refused: {size_refusal}.", file=sys.stderr)
        return EXIT_CODE_PRECONDITIONS_UNMET
    goal_text = load_pr_goal(pull_request=pull_request)
    write_pr_goal(goal_text=goal_text, review_directory=REVIEW_DIRECTORY)
    reviewer_model, profile_note = resolve_reviewer_model(
        pull_request=pull_request,
        base_ref=base_ref,
    )
    decisions = collect_decisions()
    bundle_text = build_commit_bundle(
        goal_text=goal_text,
        commit_sha=local_head,
        commit_message_text=commit_message(commit_sha=local_head),
        commit_diff_text=commit_diff(commit_sha=local_head),
        decisions=decisions,
    )
    REVIEW_DIRECTORY.mkdir(parents=True, exist_ok=True)
    bundle_path = REVIEW_DIRECTORY / f"birth-pr-{arguments.pr_number}.md"
    bundle_path.write_text(bundle_text, encoding="utf-8")
    sessions_root = REVIEW_DIRECTORY / f"pr-{arguments.pr_number}"
    print(
        f"Birth review of commit {local_head[:SHORT_SHA_LENGTH]} for pull"
        f" request #{arguments.pr_number}"
        f" (model `{reviewer_model or 'the CLI default'}`, profile {profile_note})."
    )
    try:
        answer_text = session.run_reviewer_session(
            model_name=reviewer_model,
            bundle_path=bundle_path,
            session_directory=sessions_root / "birth",
        )
        findings = session.evaluate_answer(answer_text=answer_text)
    except session.ReviewProtocolError as protocol_error:
        print(f"Error: {protocol_error}.", file=sys.stderr)
        return EXIT_CODE_PROTOCOL_FAILURE
    accepted_findings, refused_findings = enforce_finding_closure(
        findings=findings,
        diff_paths=commit_touched_paths(commit_sha=local_head),
    )
    for refusal in refused_findings:
        print(f"Warning: {refusal}.")
    commit_review = CommitReview(
        sha=local_head,
        subject=commit_subject(commit_sha=local_head),
        findings=accepted_findings,
    )
    post_comment_body(
        pull_request_number=arguments.pr_number,
        comment_text=render_birth_verdict_comment(
            pull_request_number=arguments.pr_number,
            commit_review=commit_review,
            refused_findings=refused_findings,
        ),
    )
    print(
        f"Birth verdict: {len(accepted_findings)} finding(s),"
        f" {len(refused_findings)} refused by the closure."
    )
    if accepted_findings:
        return EXIT_CODE_CRITERIA_UNMET
    return EXIT_CODE_SUCCESS
