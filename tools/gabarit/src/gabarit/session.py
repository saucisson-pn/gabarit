r"""The reviewer session machinery (ADR-0006).

One headless Vibe Code session (``vibe --prompt-file``) per commit
of the pull request, plus one composition pass over the whole walk
after them (engineering rule H5), launched by the review driver
(``make review``) in an ISOLATED empty directory whose only content
is that session's bundle. A per-commit bundle is the pull request
goal, the commit's own message, and that commit's diff; the
composition bundle adds every commit message in order, the
per-commit findings, and the whole base..head diff. Isolation is
enforced by construction: the session sees no repository, no
AGENTS.md and no session history - only the bundle (ADR-0006). Each
session answers with a JSON report; this module recomputes every
count locally, fails closed on anything it cannot verify, and is
internal to the review driver (no CLI subcommand). A session that
ends without a JSON answer is a protocol failure carrying a standing
explanation: the usual cause is a commit too large for the session
budget (engineering-rules R8), and the driver says so, because a
developer agent that only sees the exit code cannot know it.

The composition pass is the only session that sees the sequence: it
judges the goal at the head state, whether one commit undoes what
another sets, and which per-commit findings the head state
dissolves. A supersession carries its head evidence; the superseded
finding stays on the record and stops counting toward the merge
gate (issue #50).

The session spends the INCLUDED usage of the local Vibe Code plan,
not pay-per-token API calls - that is the point of ADR-0006.
"""

import json
import os
import shutil
import subprocess
import sys
from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

REVIEWER_CLI_COMMAND = "vibe"
REVIEWER_MODEL_VARIABLE = "REVIEWER_MODEL"
REVIEWER_MAX_TOKENS_VARIABLE = "REVIEWER_MAX_TOKENS"
# A session must be able to read its whole bundle before judging: a
# Size-Exception commit (engineering-rules R8) can carry a multi-
# thousand-line diff, and paging a ~14k-line bundle in 2000-line reads
# alone costs more turns than 8, so the session would die at the turn
# limit without ever answering. The budget bounds session cost, not the
# verdict: the findings are unchanged.
MAXIMUM_SESSION_TURNS = 32

SESSION_TRUST_FLAG = "--trust"

BUNDLE_FILE_NAME = "bundle.md"
SYSTEM_PROMPT_FILE_NAME = "system-prompt.md"
PROMPT_FILE_NAME = "prompt.md"
RAW_ANSWER_FILE_NAME = "answer.txt"
RAW_SESSION_OUTPUT_FILE_NAME = "session-output.txt"

# The standing explanation attached to every non-JSON reviewer
# failure (the session output is not JSON, the session wrote no
# answer, or the answer is not JSON). The dominant cause is a commit
# too large for the session budget (engineering-rules R8): the
# session must read its whole bundle before answering, and one that
# spends its turns paging a multi-thousand-line diff answers in
# prose, or ends before writing any answer at all. A developer agent
# that only sees "protocol failure" cannot know this, so every raise
# and every session-exit error carries the explanation.
NON_JSON_ANSWER_EXPLANATION = (
    "This usually means the commit under review is too large for the"
    " reviewer session, not that the model is flaky: the session must"
    " read its whole bundle (rules, decisions, pull request goal,"
    " commit message, diff) before answering, a Size-Exception commit"
    " (engineering-rules R8) can carry a multi-thousand-line diff, and"
    f" the session ends after at most {MAXIMUM_SESSION_TURNS} turns - it then"
    " answers in prose, or ends before writing any answer at all."
    " Check the failing commit's size (git show --stat <sha>), split"
    " an oversized commit into one-idea commits within the R8 budget,"
    " then re-run `make review`. The session's working directory under"
    " .review/ keeps the bundle and the prompts, the extracted answer"
    f" in `{RAW_ANSWER_FILE_NAME}` when there is one, and the raw output"
    f" in `{RAW_SESSION_OUTPUT_FILE_NAME}` when there is none."
)

EXIT_CODE_PROTOCOL_FAILURE = 2


class ReviewProtocolError(RuntimeError):
    """The reviewer answer violated the report contract."""


class NonJsonAnswerError(ReviewProtocolError):
    """The reviewer session ended without a JSON answer.

    Usually a commit too large for the session budget (engineering-
    rules R8), not a flaky model: the session must read its whole
    bundle before answering, and one that spends its turns paging a
    multi-thousand-line diff answers in prose, or ends before
    writing any answer at all. Every raise carries the standing
    explanation, because a developer agent that only sees "protocol
    failure" cannot know this.
    """


def non_json_answer_error(message: str) -> NonJsonAnswerError:
    """One non-JSON failure carrying the standing explanation."""
    return NonJsonAnswerError(f"{message}. {NON_JSON_ANSWER_EXPLANATION}")


@dataclass(frozen=True)
class ReviewFinding:
    """One finding: a rule, a place, and the evidence for it.

    There is one finding level: a finding is an error (ADR-0026).
    ``superseded_evidence`` is set only by the composition pass, when
    the head state dissolves the finding: the finding keeps its
    evidence - the record of what the per-commit session saw - and
    stops counting toward the merge gate (issue #50).
    """

    file: str
    line: int
    rule: str
    evidence: str
    superseded_evidence: str | None = None


@dataclass(frozen=True)
class Supersession:
    """One per-commit finding the head state dissolves, with its evidence.

    ``commit`` is the full SHA of the commit whose session reported
    the finding and ``finding_index`` its position in that session's
    findings, so the driver can resolve the reference fail-closed.
    """

    commit: str
    finding_index: int
    evidence: str


SYSTEM_PROMPT_TEXT = """You are the reviewer agent of this project. You judge \
ONLY the material given to you in this bundle: the pull request goal, \
the commit message of the commit under review, and that commit's diff, \
measured against the role contract, the architecture rules, the review \
checklist and the decisions (ADRs) included below. The commit's own \
message states what it does: judge the diff against that stated \
intent, seeking what the message promises but the diff does not \
deliver, and what the diff does that the message does not own. You do \
not guess what the author meant; you seek counterexamples. Every \
finding must carry file, line, the violated rule, and concrete \
evidence (a counterexample, a quote, a missing assertion). \
A checklist item you cannot verify from the bundle is a finding, not a \
benefit of the doubt.

Answer with a single JSON object, nothing else, in exactly this shape:

{
  "findings": [
    {
      "file": "path from the diff",
      "line": 42,
      "rule": "the violated rule, in a few words",
      "evidence": "the counterexample or evidence, one or two sentences"
    }
  ],
  "recommendation": "merge" | "iterate"
}

Finding contract: a finding is an error - one level, no severities \
(ADR-0026). Every finding must cite a rule of the review checklist \
and live on the diff of the commit under review: a problem you cannot \
attach to a checklist rule or to a line of this diff is not a finding. \
Zero findings is a valid answer. You never merge, never modify code, \
and never soften a violation.\""""


REVIEWER_PROMPT_TEXT = f"""You are reviewing one commit of a pull \
request. The file `bundle.md` in this directory is your ENTIRE context: \
the role contract, the architecture rules, the review checklist, the \
decisions (ADRs), the pull request goal, the commit message of the \
commit under review, and that commit's diff. There is nothing else in \
this directory, and nothing else exists for you.

Read `bundle.md`, judge ONLY the diff of the commit under review \
against its own message and the pull request's goal, seeking \
counterexamples, then answer with a single JSON object, nothing else, \
in exactly the shape the role contract in the bundle defines (findings \
with file, line, rule, evidence, then recommendation). Zero findings \
is a valid answer.
Budget your session: it ends after at most {MAXIMUM_SESSION_TURNS} \
turns, whatever you have found by then. Reserve your final turn for \
the answer itself - a session that ends before its JSON answer is \
written produces no review at all, and nothing it found along the way \
is kept."""


COMPOSITION_SYSTEM_PROMPT_TEXT = """You are the reviewer agent of this \
project, running the composition pass that closes the commit walk of a \
pull request (engineering rule H5). You judge ONLY the material given \
to you in this bundle: the role contract, the architecture rules, the \
review checklist and the decisions (ADRs) included below, plus the \
pull request goal, the commit walk (every commit message in order), \
the per-commit findings of the isolated sessions that ran before you, \
and the WHOLE pull request diff, base to head.

The per-commit sessions each saw one commit in isolation; you are the \
only session that sees the sequence. Seek what that isolation cannot \
see:

- whether the pull request goal is reached at the HEAD state the \
whole diff adds up to;
- whether any commit undoes or contradicts what another commit sets;
- the pull request level checklist items a one-commit bundle cannot \
verify (the worklog entry among the changed files, the R8 size \
budget against a split proposal in the goal);
- which per-commit findings do not stand at the head: supersede a \
finding only when later commits in this same walk dissolve it (the \
file, rule or contradiction it cites no longer exists at head), and \
cite the exact head evidence, naming the resolving commit. A \
finding that still stands at head is NEVER superseded - when in \
doubt, it stands.

Every finding and every supersession must carry concrete evidence (a \
counterexample, a quote, the resolving commit). You do not guess \
what the author meant; you seek counterexamples.

Answer with a single JSON object, nothing else, in exactly this shape:

{
  "findings": [
    {
      "file": "path from the whole diff",
      "line": 42,
      "rule": "the violated rule, in a few words",
      "evidence": "the counterexample or evidence, one or two sentences"
    }
  ],
  "supersessions": [
    {
      "commit": "the full SHA of the commit whose session reported the finding",
      "finding_index": 0,
      "evidence": "the head evidence that dissolves the finding, one or two sentences"
    }
  ],
  "recommendation": "merge" | "iterate"
}

Finding contract: a finding is an error - one level, no severities \
(ADR-0026). Every finding must cite a rule of the review checklist \
and live on the whole base-to-head diff: a problem you cannot attach \
to a checklist rule or to a line of that diff is not a finding. Zero \
findings and zero supersessions are valid answers. You never merge, \
never modify code, never soften a violation, and never supersede a \
finding the head state still carries."""


COMPOSITION_PROMPT_TEXT = f"""You are closing the review of a pull \
request with its composition pass. The file `bundle.md` in this \
directory is your ENTIRE context: the role contract, the architecture \
rules, the review checklist, the decisions (ADRs), the pull request \
goal, the commit walk, the per-commit findings, and the whole diff \
from base to head. There is nothing else in this directory, and \
nothing else exists for you.

Read `bundle.md`, judge the whole walk at its head state and the \
per-commit findings against it, seeking counterexamples, then answer \
with a single JSON object, nothing else, in exactly the shape the role \
contract in the bundle defines (findings, then supersessions, then \
recommendation). Zero findings and zero supersessions are valid \
answers.
Budget your session: it ends after at most {MAXIMUM_SESSION_TURNS} \
turns, whatever you have found by then. Reserve your final turn for \
the answer itself - a session that ends before its JSON answer is \
written produces no review at all, and nothing it found along the way \
is kept."""


BATCH_SYSTEM_PROMPT_TEXT = """You are the reviewer agent of this project. You judge \
ONLY the material given to you in this bundle: the pull request goal, \
the commit message of EVERY commit under review, and each commit's own \
diff, measured against the role contract, the architecture rules, the \
review checklist and the decisions (ADRs) included below. This session \
reviews SEVERAL consecutive commits of one pull request, in order. \
Each commit's own message states what it does: judge each diff against \
its own stated intent, seeking what the message promises but the diff \
does not deliver, and what the diff does that the message does not \
own. You do not guess what the author meant; you seek counterexamples. \
Every finding must carry the commit it flags (the full SHA named in \
that commit's section), file, line, the violated rule, and concrete \
evidence (a counterexample, a quote, a missing assertion). A checklist \
item you cannot verify from the bundle is a finding, not a benefit of \
the doubt.

Answer with a single JSON object, nothing else, in exactly this shape:

{
  "findings": [
    {
      "commit": "the full SHA of the commit this finding flags",
      "file": "path from that commit's diff",
      "line": 42,
      "rule": "the violated rule, in a few words",
      "evidence": "the counterexample or evidence, one or two sentences"
    }
  ],
  "recommendation": "merge" | "iterate"
}

Finding contract: a finding is an error - one level, no severities \
(ADR-0026). Every finding must cite a rule of the review checklist \
and live on the diff of the commit it names: a problem you cannot \
attach to a checklist rule, to a commit of this batch, or to a line of \
that commit's diff is not a finding. Zero findings is a valid answer. \
You never merge, never modify code, and never soften a violation."""


REVIEWER_BATCH_PROMPT_TEXT = f"""You are reviewing several consecutive \
commits of a pull request in one session. The file `bundle.md` in this \
directory is your ENTIRE context: the role contract, the architecture \
rules, the review checklist, the decisions (ADRs), the pull request \
goal, every commit's message, and every commit's diff - one section \
per commit, in walk order, each headed by its full SHA. There is \
nothing else in this directory, and nothing else exists for you.

Read `bundle.md`, judge EACH commit's diff against its own message and \
the pull request's goal, seeking counterexamples, then answer with a \
single JSON object, nothing else, in exactly the shape the role contract \
in the bundle defines (findings each naming the commit it flags by the \
full SHA of that commit's section, with file, line, rule, evidence, \
then recommendation). Zero findings is a valid answer.
Budget your session: it ends after at most {MAXIMUM_SESSION_TURNS} \
turns, whatever you have found by then. Reserve your final turn for \
the answer itself - a session that ends before its JSON answer is \
written produces no review at all, and nothing it found along the way \
is kept."""


def load_model_name() -> str:
    """The reviewing model; empty means the CLI's active model (ADR-0006).

    Set ``REVIEWER_MODEL`` to point the session at a different model
    family than the developer agent - the model-diversity lever of
    ADR-0006 survives the move to local sessions.
    """
    return os.environ.get(REVIEWER_MODEL_VARIABLE, "").strip()


def load_max_tokens() -> str:
    """Optional hard cap on the session's total tokens; empty = uncapped."""
    return os.environ.get(REVIEWER_MAX_TOKENS_VARIABLE, "").strip()


def run_reviewer_session(*, model_name: str, bundle_path: Path, session_directory: Path) -> str:
    """Run the headless per-commit reviewer session; return its final answer text."""
    return run_headless_session(
        model_name=model_name,
        bundle_path=bundle_path,
        system_prompt_text=SYSTEM_PROMPT_TEXT,
        prompt_text=REVIEWER_PROMPT_TEXT,
        session_directory=session_directory,
    )


def run_reviewer_batch_session(
    *, model_name: str, bundle_path: Path, session_directory: Path
) -> str:
    """Run the headless batch reviewer session; return its final answer text.

    Same isolation, same budget, same fail-closed contract as one
    per-commit session: only the role contract differs - the session
    judges several consecutive commits, and every finding names the
    commit it flags by the full SHA (the batched walk, ADR-0021 draft).
    """
    return run_headless_session(
        model_name=model_name,
        bundle_path=bundle_path,
        system_prompt_text=BATCH_SYSTEM_PROMPT_TEXT,
        prompt_text=REVIEWER_BATCH_PROMPT_TEXT,
        session_directory=session_directory,
    )


def run_composition_session(*, model_name: str, bundle_path: Path, session_directory: Path) -> str:
    """Run the headless composition-pass session; return its final answer text.

    Same isolation, same budget, same fail-closed contract as a
    per-commit session: only the bundle and the role contract differ
    (engineering rule H5, issue #50).
    """
    return run_headless_session(
        model_name=model_name,
        bundle_path=bundle_path,
        system_prompt_text=COMPOSITION_SYSTEM_PROMPT_TEXT,
        prompt_text=COMPOSITION_PROMPT_TEXT,
        session_directory=session_directory,
    )


def run_headless_session(
    *,
    model_name: str,
    bundle_path: Path,
    system_prompt_text: str,
    prompt_text: str,
    session_directory: Path,
) -> str:
    """Run one headless reviewer session; return its final answer text.

    The session runs in the given directory of the repository
    workdir, which holds only the bundle and the two prompt files
    - isolation by construction: no repository, no session history.
    The directory sits inside the repository, so the CLI discovers
    the project config upward from the cwd; ``--trust`` makes
    programmatic mode honor it (the model aliases of
    ``.vibe/config.toml`` must resolve for ``--model`` to work).
    TMPDIR points inside the same directory, so the CLI's own
    scratch stays in the workdir too (auditable after a session
    that dies mid-run, swept by `make clean` like every review
    artifact) instead of the system temp directory. The session
    cannot spend approval prompts either: programmatic mode denies
    any tool call that would need one, so the review answers from
    the bundle alone.
    """
    session_directory.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(bundle_path, session_directory / BUNDLE_FILE_NAME)
    (session_directory / SYSTEM_PROMPT_FILE_NAME).write_text(system_prompt_text, encoding="utf-8")
    (session_directory / PROMPT_FILE_NAME).write_text(prompt_text, encoding="utf-8")
    command = [
        REVIEWER_CLI_COMMAND,
        SESSION_TRUST_FLAG,
        "--prompt-file",
        str(session_directory / PROMPT_FILE_NAME),
        "--system-prompt-file",
        str(session_directory / SYSTEM_PROMPT_FILE_NAME),
        "--output",
        "json",
        "--max-turns",
        str(MAXIMUM_SESSION_TURNS),
    ]
    if model_name:
        command += ["--model", model_name]
    if load_max_tokens():
        command += ["--max-tokens", load_max_tokens()]
    completed_process = subprocess.run(
        command,
        cwd=session_directory,
        env={**os.environ, "TMPDIR": str(session_directory)},
        capture_output=True,
        text=True,
        check=False,
    )
    if completed_process.returncode != 0:  # 0: the CLI finished the run
        raw_output_path = session_directory / RAW_SESSION_OUTPUT_FILE_NAME
        raw_output_path.write_text(completed_process.stdout, encoding="utf-8")
        print(
            f"Error: the reviewer session exited with code"
            f" {completed_process.returncode} (not started, runtime failure,"
            f" or the turn limit reached): {completed_process.stderr.strip()}."
            f" {NON_JSON_ANSWER_EXPLANATION}",
            file=sys.stderr,
        )
        raise SystemExit(EXIT_CODE_PROTOCOL_FAILURE)
    try:
        answer_text = extract_answer_text(raw_session_output=completed_process.stdout)
    except ReviewProtocolError:
        (session_directory / RAW_SESSION_OUTPUT_FILE_NAME).write_text(
            completed_process.stdout, encoding="utf-8"
        )
        raise
    (session_directory / RAW_ANSWER_FILE_NAME).write_text(answer_text, encoding="utf-8")
    return answer_text


def extract_answer_text(*, raw_session_output: str) -> str:
    """Narrow the CLI's session messages down to the final answer text.

    The ``--output json`` format is a JSON array of session messages;
    the answer is the last assistant message. Fails closed on any other
    shape.
    """
    try:
        session_messages: object = json.loads(raw_session_output)
    except json.JSONDecodeError as json_error:
        raise non_json_answer_error(
            f"the session output is not valid JSON: {json_error}"
        ) from json_error
    if not isinstance(session_messages, list):
        raise non_json_answer_error("the session output is not a message list")
    for message_container in reversed(session_messages):
        if not isinstance(message_container, dict):
            continue
        if message_container.get("role") != "assistant":
            continue
        content_container: object = message_container.get("content")
        if isinstance(content_container, str) and content_container.strip():
            return content_container
        if isinstance(content_container, list):
            answer_text = joined_block_text(blocks=content_parts(blocks=content_container))
            if answer_text is not None:
                return answer_text
    raise non_json_answer_error("the session output has no assistant answer")


def content_parts(*, blocks: object) -> list[dict[str, object]]:
    """Narrow message content blocks to objects, ignoring the rest."""
    if not isinstance(blocks, list):
        return []
    return [block for block in blocks if isinstance(block, dict)]


def joined_block_text(*, blocks: list[dict[str, object]]) -> str | None:
    """Join the textual blocks of a multi-block assistant answer, if any."""
    text_parts: list[str] = []
    for block in blocks:
        text = block.get("text")
        if isinstance(text, str) and text:
            text_parts.append(text)
    if not text_parts:
        return None
    return "\n".join(text_parts)


def narrow_json_answer(*, answer_text: str) -> str:
    """Narrow a possibly fenced answer down to its JSON object."""
    cleaned_text = answer_text.strip()
    if cleaned_text.startswith("```"):
        # ```json ... ``` fences are common; keep only the payload.
        first_newline = cleaned_text.find("\n")
        closing_fence = cleaned_text.rfind("```")
        if first_newline != -1 and closing_fence > first_newline:
            cleaned_text = cleaned_text[first_newline + 1 : closing_fence].strip()
    try:
        json.loads(cleaned_text)
    except json.JSONDecodeError:
        opening_brace = cleaned_text.find("{")
        closing_brace = cleaned_text.rfind("}")
        if opening_brace == -1 or closing_brace <= opening_brace:
            raise non_json_answer_error("the answer contains no JSON object") from None
        cleaned_text = cleaned_text[opening_brace : closing_brace + 1]
    return cleaned_text


def parse_finding(*, finding_container: object) -> ReviewFinding:
    """Validate and narrow one finding entry, or fail closed."""
    if not isinstance(finding_container, dict):
        raise ReviewProtocolError("a finding is not an object")
    file_container: object = finding_container.get("file")
    line_container: object = finding_container.get("line")
    rule_container: object = finding_container.get("rule")
    evidence_container: object = finding_container.get("evidence")
    if not isinstance(file_container, str):
        raise ReviewProtocolError("a finding has no file")
    if not isinstance(rule_container, str):
        raise ReviewProtocolError("a finding has no rule")
    if not isinstance(evidence_container, str):
        raise ReviewProtocolError("a finding has no evidence")
    if not isinstance(line_container, int):
        raise ReviewProtocolError("a finding has no integer line")
    return ReviewFinding(
        file=file_container,
        line=line_container,
        rule=rule_container,
        evidence=evidence_container,
    )


def parse_report(*, answer_text: str) -> list[ReviewFinding]:
    """Parse the JSON answer into validated findings; counts are recomputed here."""
    try:
        report_container: object = json.loads(answer_text)
    except json.JSONDecodeError as json_error:
        raise non_json_answer_error(f"the answer is not valid JSON: {json_error}") from json_error
    if not isinstance(report_container, dict):
        raise ReviewProtocolError("the report is not an object")
    findings_container: object = report_container.get("findings")
    if not isinstance(findings_container, list):
        raise ReviewProtocolError("the report has no findings list")
    return [parse_finding(finding_container=entry) for entry in findings_container]


def parse_batch_report(*, answer_text: str) -> list[tuple[str, ReviewFinding]]:
    """Parse one batch session's JSON answer into commit-attributed findings.

    Same fail-closed contract as ``parse_report``, plus the batch's own:
    every finding must name the commit it flags (a string, non-empty) -
    a finding with no commit is a protocol violation, never a guess.
    The caller verifies the SHA belongs to the batch.
    """
    try:
        report_container: object = json.loads(answer_text)
    except json.JSONDecodeError as json_error:
        raise non_json_answer_error(f"the answer is not valid JSON: {json_error}") from json_error
    if not isinstance(report_container, dict):
        raise ReviewProtocolError("the report is not an object")
    findings_container: object = report_container.get("findings")
    if not isinstance(findings_container, list):
        raise ReviewProtocolError("the report has no findings list")
    attributed: list[tuple[str, ReviewFinding]] = []
    for entry in findings_container:
        if not isinstance(entry, dict):
            raise ReviewProtocolError("a finding is not an object")
        commit_container: object = entry.get("commit")
        if not isinstance(commit_container, str) or not commit_container.strip():
            raise ReviewProtocolError("a batch finding names no commit")
        attributed.append((commit_container.strip(), parse_finding(finding_container=entry)))
    return attributed


def parse_supersession(*, supersession_container: object) -> Supersession:
    """Validate and narrow one supersession entry, or fail closed."""
    if not isinstance(supersession_container, dict):
        raise ReviewProtocolError("a supersession is not an object")
    commit_container: object = supersession_container.get("commit")
    finding_index_container: object = supersession_container.get("finding_index")
    evidence_container: object = supersession_container.get("evidence")
    if not isinstance(commit_container, str) or not commit_container.strip():
        raise ReviewProtocolError("a supersession has no commit")
    if not isinstance(finding_index_container, int):
        raise ReviewProtocolError("a supersession has no integer finding_index")
    if not isinstance(evidence_container, str) or not evidence_container.strip():
        raise ReviewProtocolError("a supersession has no evidence")
    return Supersession(
        commit=commit_container,
        finding_index=finding_index_container,
        evidence=evidence_container,
    )


def parse_composition_report(*, answer_text: str) -> tuple[list[ReviewFinding], list[Supersession]]:
    """Parse the composition answer into findings and supersessions."""
    try:
        report_container: object = json.loads(answer_text)
    except json.JSONDecodeError as json_error:
        raise non_json_answer_error(f"the answer is not valid JSON: {json_error}") from json_error
    if not isinstance(report_container, dict):
        raise ReviewProtocolError("the report is not an object")
    findings_container: object = report_container.get("findings")
    if not isinstance(findings_container, list):
        raise ReviewProtocolError("the report has no findings list")
    supersessions_container: object = report_container.get("supersessions")
    if not isinstance(supersessions_container, list):
        raise ReviewProtocolError("the report has no supersessions list")
    findings = [parse_finding(finding_container=entry) for entry in findings_container]
    supersessions = [
        parse_supersession(supersession_container=entry) for entry in supersessions_container
    ]
    return findings, supersessions


def count_standing_findings(*, findings: Sequence[ReviewFinding]) -> int:
    """Recompute the standing count locally - never trust the session's own.

    A superseded finding stays on the record and stops counting toward
    the merge gate (issue #50); with one finding level (ADR-0026) the
    standing count is the whole verdict.
    """
    return sum(1 for finding in findings if finding.superseded_evidence is None)


def render_commit_section(*, commit_label: str, findings: Sequence[ReviewFinding]) -> str:
    """Render one commit's block of the pull request review comment."""
    section_parts: list[str] = []
    section_parts.append(f"### {commit_label}")
    section_parts.append("")
    section_parts.append(f"- **Findings**: {count_standing_findings(findings=findings)}")
    section_parts.append("")
    superseded_count = sum(1 for finding in findings if finding.superseded_evidence is not None)
    if superseded_count:
        section_parts.append(
            f"- {superseded_count} finding(s) superseded at head by the"
            " composition pass - listed below, not counted."
        )
        section_parts.append("")
    if findings:
        section_parts.append("| Location | Rule | Evidence |")
        section_parts.append("| --- | --- | --- |")
        for finding in findings:
            safe_evidence = finding.evidence.replace("|", "\\|").replace("\n", " ")
            if finding.superseded_evidence is not None:
                safe_supersession = finding.superseded_evidence.replace("|", "\\|").replace(
                    "\n", " "
                )
                safe_evidence = (
                    f"Superseded at head: {safe_supersession}. Original: {safe_evidence}"
                )
            safe_rule = finding.rule.replace("|", "\\|").replace("\n", " ")
            section_parts.append(
                f"| {finding.file}:{finding.line} | {safe_rule} | {safe_evidence} |"
            )
    else:
        section_parts.append("Zero findings.")
    return "\n".join(section_parts)


def evaluate_answer(*, answer_text: str) -> list[ReviewFinding]:
    """Narrow and parse one reviewer answer, in one place.

    The findings are validated here, never trusted raw from the
    session (ADR-0006); every count is recomputed locally at the
    gate. Raises ReviewProtocolError on any contract violation;
    the review driver turns that into protocol failure.
    """
    return parse_report(answer_text=narrow_json_answer(answer_text=answer_text))


def evaluate_composition_answer(
    *,
    answer_text: str,
) -> tuple[list[ReviewFinding], list[Supersession]]:
    """Narrow, parse and validate one composition answer, in one place.

    The findings and supersessions are validated here, never trusted
    raw from the session; the driver recomputes every count and
    resolves every supersession reference fail-closed (issue #50).
    Raises ReviewProtocolError on any contract violation; the review
    driver turns that into protocol failure.
    """
    return parse_composition_report(answer_text=narrow_json_answer(answer_text=answer_text))
