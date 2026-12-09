"""Headless developer sessions: the machinery every loop spends (ADR-0007).

One loop, one session actor contract: this module owns everything a
driver needs to run ONE headless developer session and read its cost
back - the bounded command (trust flag, budgets, cost export), the
two-channel journal, the prompt assembly, the model routing, and the
infrastructure-failure verdict (issue #118). The loop (gabarit/loop.py)
spends sessions on referenced items; the review pipeline
(gabarit/pipeline.py) spends rework sessions on findings. Neither
carries session machinery of its own.

Nobody answers approvals while a session runs: sessions get the
project's runtime profile (``.vibe/``, ADR-0006) through the one-shot
``--trust`` flag, and a denied call is a stop signal the session
escalates honestly - never an obstacle to route around.

Model routing (ADR-0014) is data in ``.vibe/routing.toml``: hard labels
force the hard profile, mechanical labels select the cheap profile,
everything else routes at the default; ``LOOP_MODEL`` keeps the last
word on the model. A missing or unreadable table warns once and
disables routing for the run - fail-open on an optimization, never on
the protocol.

Every session exports its cost (``--output-dir``: token usage,
indicative cost, stop reason, the per-subagent breakdown) beside its
prompt; the summary lands in both output channels and in a comment on
the worked item - warn-and-continue: a missing export or a failed
posting never masks the verdict.

A third channel exists behind the ``LOOP_SESSION_VERBOSE`` flag (issue
#134, default off): the deep session trace. On runs that carry the
flag, every session quotes its whole prompt in the trace, switches to
the JSON output format so it prints its whole transcript instead of
its final answer, has that transcript mirrored into the trace line by
line, and appends its cost export verbatim. The terminal keeps its
terse contract either way (issue 110).
"""

import dataclasses
import json
import os
import re
import subprocess
import sys
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Literal

from gabarit._shared import (
    EXIT_CODE_PROTOCOL_FAILURE,
    EXIT_CODE_SUCCESS,
    REPOSITORY_ROOT,
    ModelProfile,
    parse_model_profiles,
    section_string_list,
    try_gh,
)

if TYPE_CHECKING:
    from collections.abc import Iterable, Sequence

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
MODEL_VARIABLE = "LOOP_MODEL"
MAX_TURNS_VARIABLE = "LOOP_MAX_TURNS"
SESSION_TIME_LIMIT_VARIABLE = "LOOP_TIME_LIMIT_SECONDS"
LOG_FILE_VARIABLE = "LOOP_LOG_FILE"
HEARTBEAT_VARIABLE = "LOOP_HEARTBEAT_SECONDS"
# ADR-0019 (draft): one automatic retry of a session that died of a
# provider-side failure (issue #118). Behind this flag, default OFF
# (engineering-rules N1) until the draft ADR is accepted.
INFRASTRUCTURE_RETRY_VARIABLE = "GABARIT_INFRA_RETRY"
# The deep session trace (issue #134): one opt-in flag turns every
# developer session into a fully traced one - the prompt is quoted in
# the trace, the session prints its whole transcript instead of its
# final answer, and the captured output is mirrored into the trace
# line by line. Default OFF (engineering-rules N1): a normal run
# keeps exactly the trace ADR-0007 defines.
SESSION_VERBOSE_VARIABLE = "LOOP_SESSION_VERBOSE"
SESSION_VERBOSE_OUTPUT_FORMAT: SessionOutputFormat = "json"
# The mirror thread gets a bounded grace period once the session process
# exits: a pipe-inheriting descendant holding stdout must not hang the
# loop, so a thread still alive after it is named in the trace and its
# remaining lines are dropped (issue #134).
MIRROR_DRAIN_TIMEOUT_SECONDS = 30
STOP_REASON_INFRASTRUCTURE_FAILURE = "infrastructure_failure"
STOP_REASON_KEYS = ("stop_reason", "stop", "outcome")
MAXIMUM_INFRASTRUCTURE_RETRIES = 1
DEFAULT_LOG_FILE_NAME = ".loop/loop.log"
LOG_TIMESTAMP_FORMAT = "%Y-%m-%d %H:%M:%S"
DEFAULT_MAXIMUM_SESSION_TURNS = 100
DEFAULT_SESSION_TIME_LIMIT_SECONDS = 3600
DEFAULT_SESSION_HEARTBEAT_SECONDS = 60
RUN_DIRECTORY_FORMAT = "%Y%m%d-%H%M%S"
# The routing strength order, weakest first: a routed session picks the
# strongest profile its item resolves to - never the reverse.
PROFILE_STRENGTH_ORDER = ("mechanical", "balanced", "core")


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
    journal: SessionJournal,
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
    journal: SessionJournal,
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
    journal: SessionJournal,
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
    return exit_code != 0


def load_prompt_template(*, template_path: str) -> str:
    """Load a versioned session prompt (ADR-0007); missing fails closed."""
    resolved_path = REPOSITORY_ROOT / template_path
    if not resolved_path.is_file():
        print(
            f"Error: the session prompt is missing: {template_path}.",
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
    session_section: object = routing_table.get("session")
    if not isinstance(session_section, dict):
        print("Warning: the routing table has no [session] section - sessions run unrouted.")
        return None
    hard_profile_name = session_section.get("hard_profile")
    mechanical_profile_name = session_section.get("mechanical_profile")
    default_profile_name = session_section.get("default_profile")
    if (
        not isinstance(hard_profile_name, str)
        or not isinstance(mechanical_profile_name, str)
        or not isinstance(default_profile_name, str)
    ):
        print("Warning: the [session] section is incomplete - sessions run unrouted.")
        return None
    hard_labels = set(section_string_list(section=session_section, key="hard_labels"))
    mechanical_labels = set(section_string_list(section=session_section, key="mechanical_labels"))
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


def extend_command_with_route(
    *,
    command: Sequence[str],
    route: ModelProfile | None,
    developer_model: str,
) -> list[str]:
    """Apply the route to the session command; the human's LOOP_MODEL wins."""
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
    journal: SessionJournal,
    heartbeat_seconds: int,
    route: ModelProfile | None = None,
) -> tuple[int, int, dict[str, object] | None]:
    """Run one headless developer session; return (exit code, seconds, export).

    The session runs with ``--output text``: only the final answer is
    printed, as readable text - ``--output json`` would dump the whole
    session as one JSON block on stdout, which the driver never parses.
    The cost export lands in its own ``--output-dir`` instead. The
    session's stdout is inherited: what the agent prints lands in the
    driver's terminal as it happens. The heartbeat keeps the trace
    alive while the session itself stays silent: every
    ``heartbeat_seconds`` (0 disables it) the driver logs that the
    session is still running and how much of its budget is spent. The
    route, when the routing table resolves one, names the session's
    model and thinking level in the trace before the session starts.

    With ``LOOP_SESSION_VERBOSE`` on (issue #134), the same function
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
        developer_model=os.environ.get(MODEL_VARIABLE, "").strip(),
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
    configured_path = os.environ.get(LOG_FILE_VARIABLE, "").strip()
    log_file = Path(configured_path) if configured_path else Path(DEFAULT_LOG_FILE_NAME)
    if log_file.is_absolute():
        return log_file
    return REPOSITORY_ROOT / log_file


def write_log_entry(*, log_file: Path, text: str) -> None:
    """Append one timestamped line to the verbose trace."""
    log_file.parent.mkdir(parents=True, exist_ok=True)
    with log_file.open("a", encoding="utf-8") as log_stream:
        log_stream.write(f"[{time.strftime(LOG_TIMESTAMP_FORMAT)}] {text}\n")


@dataclasses.dataclass
class SessionJournal:
    """The driver's two output channels (ADR-0007).

    ``record`` pairs one short stdout line for the audit with its
    verbose log counterpart; ``log`` writes to the trace only.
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
