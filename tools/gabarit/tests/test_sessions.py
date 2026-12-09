"""Pin the session command, the cost trace, the deep session trace, and the model routing."""

from __future__ import annotations

import io
import json
import subprocess
import threading
from pathlib import Path
from typing import TYPE_CHECKING

from gabarit import sessions
from gabarit._shared import ModelProfile, item_label_names, section_string_list
from gabarit.sessions import (
    INFRASTRUCTURE_RETRY_VARIABLE,
    SESSION_EXPORT_FILE_NAME,
    SESSION_OUTPUT_FORMAT,
    SESSION_VERBOSE_OUTPUT_FORMAT,
    SESSION_VERBOSE_VARIABLE,
    SESSION_TRUST_FLAG,
    SessionJournal,
    build_session_command,
    export_stop_reason,
    extend_command_with_route,
    infrastructure_retry_enabled,
    is_infrastructure_failure,
    join_mirror_thread,
    log_session_prompt,
    mirror_output_stream,
    profile_strength,
    read_flag_setting,
    read_session_export,
    render_attempt_line,
    render_cost_comment,
    render_cost_summary,
    resolve_export_directory,
    resolve_profile_for_labels,
    session_verbose_enabled,
)

if TYPE_CHECKING:
    from collections.abc import Iterator
    import pytest

ROUTING_TABLE = {
    "profiles": {
        "core": {"model": "large", "thinking": "high"},
        "balanced": {"model": "large", "thinking": "medium"},
        "mechanical": {"model": "small", "thinking": "low"},
    },
    "session": {
        "hard_profile": "core",
        "mechanical_profile": "mechanical",
        "default_profile": "balanced",
        "hard_labels": ["area:kernel", "area:auth", "type:adr"],
        "mechanical_labels": ["area:devops", "type:harness"],
    },
}


def test_session_command_uses_text_output_and_an_export_directory() -> None:
    """The session prints only its final answer and exports its cost."""
    command = build_session_command(
        prompt_path=Path("session-1.md"),
        export_directory=Path("session-1-export"),
        maximum_session_turns=100,
        session_time_limit_seconds=3600,
    )
    assert SESSION_OUTPUT_FORMAT == "text"
    output_index = command.index("--output")
    assert command[output_index + 1] == "text"
    export_index = command.index("--output-dir")
    assert command[export_index + 1] == "session-1-export"
    assert "json" not in command


def test_session_command_trusts_the_project() -> None:
    """The headless session runs with the project's .vibe profile loaded."""
    command = build_session_command(
        prompt_path=Path("session-1.md"),
        export_directory=Path("exports"),
        maximum_session_turns=100,
        session_time_limit_seconds=3600,
    )
    assert SESSION_TRUST_FLAG == "--trust"
    assert SESSION_TRUST_FLAG in command


def test_resolve_export_directory_sits_beside_the_prompt() -> None:
    """The export directory is named after the session's prompt file."""
    prompt_path = Path(".loop/sessions/run/issue-12.md")
    assert resolve_export_directory(prompt_path=prompt_path) == Path(
        ".loop/sessions/run/issue-12-export"
    )


def test_render_cost_summary_lists_the_known_fields() -> None:
    """Model, tokens, cost and unrelated-field skipping are summarized."""
    summary = render_cost_summary(
        export_payload={
            "usage": {"prompt_tokens": 1000, "completion_tokens": 200},
            "cost": 0.42,
            "model": "large",
            "unrelated": "skipped",
        }
    )
    assert "tokens (usage): prompt tokens: 1000, completion tokens: 200" in summary
    assert "indicative cost (cost): 0.42" in summary
    assert "model: large" in summary
    assert "unrelated" not in summary


def test_render_cost_summary_distinguishes_cached_input_and_subagents() -> None:
    """Cached input is split out; subagents get a count and per-sub usage."""
    summary = render_cost_summary(
        export_payload={
            "usage": {"prompt_tokens": 1000, "completion_tokens": 200, "cached_input_tokens": 500},
            "model": "large",
            "stop_reason": "end_turn",
            "subagents": [
                {"name": "reviewer", "usage": {"prompt_tokens": 10, "completion_tokens": 2}}
            ],
        }
    )
    assert "cached input tokens: 500" in summary
    assert "prompt tokens: 1000" in summary
    assert "stop reason (stop_reason): end_turn" in summary
    assert "subagent count: 1" in summary
    assert "reviewer (prompt tokens: 10, completion tokens: 2)" in summary


def test_render_cost_summary_is_honest_without_known_fields() -> None:
    """An export with no known field says so instead of inventing numbers."""
    summary = render_cost_summary(export_payload={"surprise": 1})
    assert "no known usage field" in summary


def test_read_session_export_warns_and_continues(tmp_path: Path) -> None:
    """A missing or unreadable export is a warning, never a verdict change."""
    export_directory = tmp_path / "export"
    export_directory.mkdir()
    assert read_session_export(export_directory=export_directory) is None
    (export_directory / SESSION_EXPORT_FILE_NAME).write_text("not json", encoding="utf-8")
    assert read_session_export(export_directory=export_directory) is None
    (export_directory / SESSION_EXPORT_FILE_NAME).write_text(
        json.dumps({"usage": {}}), encoding="utf-8"
    )
    assert read_session_export(export_directory=export_directory) == {"usage": {}}


def test_render_cost_comment_labels_the_money_indicative() -> None:
    """The posted block distinguishes exact tokens from indicative money."""
    export_directory = Path(".loop/sessions/run/issue-12-export")
    comment = render_cost_comment(summary_text="cost: 0.42", export_directory=export_directory)
    assert "indicative" in comment
    assert str(export_directory / SESSION_EXPORT_FILE_NAME) in comment


def test_item_label_names_narrows_the_payload() -> None:
    """Label names are extracted; a missing or malformed list is empty."""
    assert item_label_names(
        item={"labels": [{"name": "area:kernel"}, {"name": "needs-human"}]}
    ) == {"area:kernel", "needs-human"}
    assert item_label_names(item={"labels": "not a list"}) == set()
    assert item_label_names(item={}) == set()


def test_section_string_list_reads_only_strings() -> None:
    """A routing list yields its strings; anything else is skipped."""
    section: dict[str, object] = {"hard_labels": ["area:auth", 42, None]}
    assert section_string_list(section=section, key="hard_labels") == ("area:auth",)
    assert section_string_list(section=section, key="absent") == ()


def test_resolve_profile_for_labels_applies_the_one_way_floor() -> None:
    """A hard label forces core even when mechanical labels are present."""
    route = resolve_profile_for_labels(
        label_names={"area:kernel", "area:devops"},
        routing_table=ROUTING_TABLE,
    )
    assert route == ModelProfile(name="core", model="large", thinking="high")


def test_resolve_profile_for_labels_routes_mechanical_and_default() -> None:
    """Mechanical labels select the cheap profile; the rest is balanced."""
    mechanical = resolve_profile_for_labels(
        label_names={"area:devops"},
        routing_table=ROUTING_TABLE,
    )
    default = resolve_profile_for_labels(label_names=set(), routing_table=ROUTING_TABLE)
    assert mechanical == ModelProfile(name="mechanical", model="small", thinking="low")
    assert default == ModelProfile(name="balanced", model="large", thinking="medium")


def test_resolve_profile_for_labels_without_a_table_is_unrouted() -> None:
    """No table (or an incomplete one) means unrouted, never a guess."""
    assert resolve_profile_for_labels(label_names={"area:auth"}, routing_table=None) is None
    assert resolve_profile_for_labels(label_names=set(), routing_table={"session": {}}) is None


def test_extend_command_with_route_respects_loop_model() -> None:
    """LOOP_MODEL wins over the route; the thinking level still applies."""
    route = ModelProfile(name="mechanical", model="small", thinking="low")
    overridden = extend_command_with_route(
        command=["vibe"],
        route=route,
        developer_model="flagship",
    )
    assert overridden == ["vibe", "--model", "flagship", "--thinking", "low"]
    routed = extend_command_with_route(command=["vibe"], route=route, developer_model="")
    assert routed == ["vibe", "--model", "small", "--thinking", "low"]
    unrouted = extend_command_with_route(command=["vibe"], route=None, developer_model="")
    assert unrouted == ["vibe"]


def test_profile_strength_is_conservative_for_unknown_names() -> None:
    """An unknown profile name is treated as the strongest, never the cheapest."""
    assert profile_strength(profile_name="mechanical") == 0
    assert profile_strength(profile_name="core") == 2
    assert profile_strength(profile_name="flagship") == 2


def test_the_heartbeat_beats_on_stdout_and_in_the_trace(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A live heartbeat line reaches the terminal and the verbose trace."""
    journal = SessionJournal(log_file=tmp_path / "loop.log")
    journal.beat(line="item 7: still running, 60s elapsed (budget 600s)", text="item 7: beat")
    captured = capsys.readouterr()
    assert captured.out == "item 7: still running, 60s elapsed (budget 600s)\n"
    assert journal.summary_lines == []
    assert "item 7: beat" in (tmp_path / "loop.log").read_text(encoding="utf-8")


def test_read_flag_setting_is_off_unless_explicitly_truthy(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A boolean flag fails closed: absent, empty or junk all mean OFF."""
    monkeypatch.delenv(INFRASTRUCTURE_RETRY_VARIABLE, raising=False)
    assert read_flag_setting(variable_name=INFRASTRUCTURE_RETRY_VARIABLE) is False
    monkeypatch.setenv(INFRASTRUCTURE_RETRY_VARIABLE, "0")
    assert read_flag_setting(variable_name=INFRASTRUCTURE_RETRY_VARIABLE) is False
    monkeypatch.setenv(INFRASTRUCTURE_RETRY_VARIABLE, "junk")
    assert read_flag_setting(variable_name=INFRASTRUCTURE_RETRY_VARIABLE) is False
    for truthy in ("1", "true", "YES", "On"):
        monkeypatch.setenv(INFRASTRUCTURE_RETRY_VARIABLE, truthy)
        assert read_flag_setting(variable_name=INFRASTRUCTURE_RETRY_VARIABLE) is True


def test_infrastructure_retry_flag_defaults_to_off(monkeypatch: pytest.MonkeyPatch) -> None:
    """ADR-0019 ships behind the flag, default off (engineering-rules N1)."""
    monkeypatch.delenv(INFRASTRUCTURE_RETRY_VARIABLE, raising=False)
    assert infrastructure_retry_enabled() is False
    monkeypatch.setenv(INFRASTRUCTURE_RETRY_VARIABLE, "1")
    assert infrastructure_retry_enabled() is True


def test_export_stop_reason_reads_the_known_scalar_keys() -> None:
    """The stop reason comes from stop_reason, stop or outcome, in order."""
    assert export_stop_reason(export_payload={"stop_reason": "end_turn"}) == "end_turn"
    assert export_stop_reason(export_payload={"stop": "max_turns"}) == "max_turns"
    assert export_stop_reason(export_payload={"outcome": "ok"}) == "ok"
    assert export_stop_reason(export_payload={"cost": 1.5}) is None
    assert export_stop_reason(export_payload={"stop_reason": 42}) is None


def test_is_infrastructure_failure_covers_both_crash_shapes() -> None:
    """Export naming infrastructure_failure, or nonzero exit with no export."""
    infra_export: dict[str, object] = {"stop_reason": "infrastructure_failure"}
    assert is_infrastructure_failure(exit_code=1, export_payload=infra_export) is True
    assert is_infrastructure_failure(exit_code=0, export_payload=infra_export) is True
    assert is_infrastructure_failure(exit_code=1, export_payload=None) is True
    assert is_infrastructure_failure(exit_code=0, export_payload=None) is False
    verdict_export: dict[str, object] = {"stop_reason": "end_turn"}
    assert is_infrastructure_failure(exit_code=1, export_payload=verdict_export) is False
    assert is_infrastructure_failure(exit_code=0, export_payload={"outcome": "ok"}) is False


def test_render_attempt_line_names_the_attempt_and_its_cost(tmp_path: Path) -> None:
    """One attempt renders as a named line; a crash names the missing export."""
    with_export = render_attempt_line(
        attempt_number=1,
        exit_code=0,
        elapsed_seconds=61,
        export_payload={"stop_reason": "end_turn"},
        export_directory=tmp_path,
    )
    assert with_export.startswith("attempt 1: exit 0 after 01:01, cost: ")
    assert "stop reason (stop_reason): end_turn" in with_export
    crashed = render_attempt_line(
        attempt_number=2,
        exit_code=1,
        elapsed_seconds=5,
        export_payload=None,
        export_directory=tmp_path,
    )
    assert crashed.startswith("attempt 2: exit 1 after 00:05, cost: no export.json in ")


def test_session_verbose_flag_defaults_to_off(monkeypatch: pytest.MonkeyPatch) -> None:
    """The deep session trace ships behind the flag, default off."""
    monkeypatch.delenv(SESSION_VERBOSE_VARIABLE, raising=False)
    assert session_verbose_enabled() is False
    monkeypatch.setenv(SESSION_VERBOSE_VARIABLE, "1")
    assert session_verbose_enabled() is True


def test_session_command_carries_the_deep_trace_output_format() -> None:
    """The deep trace swaps the session's output to the JSON transcript."""
    command = build_session_command(
        prompt_path=Path("session-1.md"),
        export_directory=Path("session-1-export"),
        maximum_session_turns=100,
        session_time_limit_seconds=3600,
        output_format=SESSION_VERBOSE_OUTPUT_FORMAT,
    )
    assert SESSION_VERBOSE_OUTPUT_FORMAT == "json"
    output_index = command.index("--output")
    assert command[output_index + 1] == "json"


def test_log_session_prompt_quotes_the_whole_prompt(tmp_path: Path) -> None:
    """The deep trace carries the prompt verbatim, not just its path."""
    prompt_path = tmp_path / "issue-7.md"
    prompt_path.write_text("# Issue #7: the work\n\ncriteria", encoding="utf-8")
    journal = SessionJournal(log_file=tmp_path / "trace.log")
    log_session_prompt(prompt_path=prompt_path, session_label="issue 7", journal=journal)
    trace_text = (tmp_path / "trace.log").read_text(encoding="utf-8")
    assert "issue 7: prompt (issue-7.md):" in trace_text
    assert "# Issue #7: the work" in trace_text


def test_log_session_prompt_names_an_unreadable_prompt(tmp_path: Path) -> None:
    """A prompt that cannot be read is named in the trace, never guessed."""
    journal = SessionJournal(log_file=tmp_path / "trace.log")
    log_session_prompt(prompt_path=tmp_path / "absent.md", session_label="issue 7", journal=journal)
    trace_text = (tmp_path / "trace.log").read_text(encoding="utf-8")
    assert "issue 7: prompt unreadable:" in trace_text


def test_log_session_prompt_names_a_non_utf8_prompt(tmp_path: Path) -> None:
    """A prompt that is not valid UTF-8 takes the same unreadable path."""
    prompt_path = tmp_path / "issue-7.md"
    prompt_path.write_bytes(b"\xff\xfe invalid utf-8")
    journal = SessionJournal(log_file=tmp_path / "trace.log")
    log_session_prompt(prompt_path=prompt_path, session_label="issue 7", journal=journal)
    trace_text = (tmp_path / "trace.log").read_text(encoding="utf-8")
    assert "issue 7: prompt unreadable:" in trace_text


def test_mirror_output_stream_appends_every_line(tmp_path: Path) -> None:
    """Each captured output line becomes one trace entry."""
    journal = SessionJournal(log_file=tmp_path / "trace.log")
    mirror_output_stream(
        stream=io.StringIO("line one\nline two\n"),
        session_label="issue 7",
        journal=journal,
    )
    trace_text = (tmp_path / "trace.log").read_text(encoding="utf-8")
    assert "issue 7: session output: line one" in trace_text
    assert "issue 7: session output: line two" in trace_text


def test_mirror_output_stream_survives_a_broken_trace(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """A failed trace write drops the lines but keeps draining the pipe."""

    def broken_write(*, log_file: Path, text: str) -> None:
        """Fail every trace write, like a full disk."""
        raise OSError("disk full")

    monkeypatch.setattr(sessions, "write_log_entry", broken_write)
    consumed: list[str] = []

    class _CountingStream:
        """An iterable that records every line it hands out."""

        def __iter__(self) -> Iterator[str]:
            """Yield three lines, recording each one."""
            for line in ("one\n", "two\n", "three\n"):
                consumed.append(line)
                yield line

    mirror_output_stream(
        stream=_CountingStream(),
        session_label="issue 7",
        journal=SessionJournal(log_file=tmp_path / "trace.log"),
    )
    assert consumed == ["one\n", "two\n", "three\n"]


class _FakeSessionProcess:
    """A stand-in session process: prints two lines, writes its export."""

    def __init__(self, command: list[str], **_kwargs: object) -> None:
        """Record the command; the captured stdout yields two lines."""
        self.command = command
        self.stdout = io.StringIO("line one\nline two\n")

    def poll(self) -> int | None:
        """The stand-in never reports liveness; the heartbeat stays off."""
        return None

    def wait(self) -> int:
        """Write the cost export where the command points, then exit clean."""
        export_index = self.command.index("--output-dir")
        export_directory = Path(self.command[export_index + 1])
        export_directory.mkdir(parents=True, exist_ok=True)
        (export_directory / SESSION_EXPORT_FILE_NAME).write_text(
            json.dumps({"stop_reason": "end_turn"}), encoding="utf-8"
        )
        return 0


def test_verbose_session_traces_prompt_output_and_export(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """One verbose session leaves its prompt, output, and export in the trace."""
    monkeypatch.setenv(SESSION_VERBOSE_VARIABLE, "1")
    commands: list[list[str]] = []
    popen_kwargs: list[dict[str, object]] = []

    def fake_popen(command: list[str], **kwargs: object) -> _FakeSessionProcess:
        """Record the command and its redirection, answer with the stand-in."""
        commands.append(command)
        popen_kwargs.append(kwargs)
        return _FakeSessionProcess(command)

    monkeypatch.setattr("gabarit.sessions.subprocess.Popen", fake_popen)
    prompt_path = tmp_path / "issue-7.md"
    prompt_path.write_text("the whole prompt", encoding="utf-8")
    journal = SessionJournal(log_file=tmp_path / "trace.log")
    exit_code, _elapsed, export_payload = sessions.run_developer_session(
        prompt_path=prompt_path,
        maximum_session_turns=10,
        session_time_limit_seconds=60,
        session_label="issue 7",
        journal=journal,
        heartbeat_seconds=0,
    )
    assert exit_code == 0
    assert export_payload == {"stop_reason": "end_turn"}
    assert commands[0][commands[0].index("--output") + 1] == "json"
    assert popen_kwargs[0]["stdout"] is subprocess.PIPE
    assert popen_kwargs[0]["stderr"] is subprocess.STDOUT
    trace_text = (tmp_path / "trace.log").read_text(encoding="utf-8")
    assert "issue 7: prompt (issue-7.md):" in trace_text
    assert "the whole prompt" in trace_text
    assert "issue 7: session output: line one" in trace_text
    assert "issue 7: session output: line two" in trace_text
    assert 'issue 7: export: {"stop_reason": "end_turn"}' in trace_text


def test_default_session_keeps_the_ordinary_trace(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """Off by default: text output, inherited stdout, no deep trace entries."""
    monkeypatch.delenv(SESSION_VERBOSE_VARIABLE, raising=False)
    commands: list[list[str]] = []

    def fake_popen(command: list[str], **_kwargs: object) -> _FakeSessionProcess:
        """Record the command and answer with the stand-in process."""
        commands.append(command)
        return _FakeSessionProcess(command)

    monkeypatch.setattr("gabarit.sessions.subprocess.Popen", fake_popen)
    prompt_path = tmp_path / "issue-7.md"
    prompt_path.write_text("the whole prompt", encoding="utf-8")
    journal = SessionJournal(log_file=tmp_path / "trace.log")
    exit_code, _elapsed, export_payload = sessions.run_developer_session(
        prompt_path=prompt_path,
        maximum_session_turns=10,
        session_time_limit_seconds=60,
        session_label="issue 7",
        journal=journal,
        heartbeat_seconds=0,
    )
    assert exit_code == 0
    assert export_payload == {"stop_reason": "end_turn"}
    assert commands[0][commands[0].index("--output") + 1] == "text"
    trace_text = (tmp_path / "trace.log").read_text(encoding="utf-8")
    assert "the whole prompt" not in trace_text
    assert "session output" not in trace_text
    assert "issue 7: export:" not in trace_text


def test_join_mirror_thread_names_a_stuck_mirror(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """A mirror still alive after the grace period is named in the trace."""
    release = threading.Event()

    def stuck_mirror() -> None:
        release.wait(timeout=30)

    mirror = threading.Thread(target=stuck_mirror, daemon=True)
    mirror.start()
    monkeypatch.setattr(sessions, "MIRROR_DRAIN_TIMEOUT_SECONDS", 0)
    journal = SessionJournal(log_file=tmp_path / "trace.log")
    join_mirror_thread(mirror_thread=mirror, session_label="issue 7", journal=journal)
    release.set()
    mirror.join(timeout=1)
    trace_text = (tmp_path / "trace.log").read_text(encoding="utf-8")
    assert "issue 7: the output mirror is still draining after 0s" in trace_text


def test_join_mirror_thread_quiet_when_the_mirror_drained(tmp_path: Path) -> None:
    """A mirror that finished within the grace period leaves no trace entry."""
    mirror = threading.Thread(target=lambda: None, daemon=True)
    mirror.start()
    journal = SessionJournal(log_file=tmp_path / "trace.log")
    join_mirror_thread(mirror_thread=mirror, session_label="issue 7", journal=journal)
    trace_path = tmp_path / "trace.log"
    trace_text = trace_path.read_text(encoding="utf-8") if trace_path.exists() else ""
    assert "still draining" not in trace_text
