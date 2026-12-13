"""Tests for the reviewer session verdicts gabarit/session.py (ADR-0006)."""

import subprocess
from typing import TYPE_CHECKING

import pytest

from gabarit import session
from gabarit.session import (
    NonJsonAnswerError,
    ReviewFinding,
    ReviewProtocolError,
    Supersession,
)

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence
    from pathlib import Path


def test_narrow_json_answer_keeps_a_plain_object() -> None:
    """A plain JSON object answer passes through unchanged."""
    answer_text = '{"findings": []}'
    assert session.narrow_json_answer(answer_text=answer_text) == answer_text


def test_narrow_json_answer_strips_a_json_fence() -> None:
    """A ```json fenced answer narrows to its payload."""
    answer_text = '```json\n{"findings": []}\n```'
    assert session.narrow_json_answer(answer_text=answer_text) == '{"findings": []}'


def test_narrow_json_answer_strips_a_bare_fence() -> None:
    """A bare ``` fence narrows to its payload too."""
    answer_text = '```\n{"findings": []}\n```'
    assert session.narrow_json_answer(answer_text=answer_text) == '{"findings": []}'


def test_narrow_json_answer_carves_json_out_of_prose() -> None:
    """Prose around the object is carved away, keeping the object."""
    answer_text = 'Answer: {"findings": []} done'
    assert session.narrow_json_answer(answer_text=answer_text) == '{"findings": []}'


def test_narrow_json_answer_refuses_an_answer_without_object() -> None:
    """No JSON object anywhere: a protocol error, never a guess."""
    with pytest.raises(ReviewProtocolError):
        session.narrow_json_answer(answer_text="still nothing")


def test_parse_finding_valid() -> None:
    """A well-formed finding narrows to a typed ReviewFinding."""
    finding = session.parse_finding(
        finding_container={
            "file": "a.py",
            "line": 7,
            "rule": "r",
            "evidence": "e",
        }
    )
    assert finding.file == "a.py"
    assert finding.line == 7
    assert finding.rule == "r"
    assert finding.evidence == "e"


def test_parse_finding_ignores_a_severity_field() -> None:
    """An answer still carrying severity parses; the extra key is ignored (ADR-0026)."""
    finding = session.parse_finding(
        finding_container={
            "severity": "BLOCKING",
            "file": "a.py",
            "line": 7,
            "rule": "r",
            "evidence": "e",
        }
    )
    assert finding.rule == "r"


def test_parse_finding_accepts_a_blank_rule() -> None:
    """A blank rule parses; the driver-side closure owns its refusal (ADR-0026)."""
    finding = session.parse_finding(
        finding_container={
            "file": "a.py",
            "line": 7,
            "rule": "   ",
            "evidence": "e",
        }
    )
    assert finding.rule == "   "


def test_parse_finding_refuses_a_missing_field() -> None:
    """A finding without a field is a protocol error."""
    with pytest.raises(ReviewProtocolError):
        session.parse_finding(finding_container={"file": "a.py"})


def test_parse_finding_refuses_a_non_integer_line() -> None:
    """A finding with a non-integer line is a protocol error."""
    with pytest.raises(ReviewProtocolError):
        session.parse_finding(
            finding_container={
                "file": "a.py",
                "line": "7",
                "rule": "r",
                "evidence": "e",
            }
        )


def test_parse_report_refuses_non_json() -> None:
    """A non-JSON answer is a protocol error."""
    with pytest.raises(ReviewProtocolError):
        session.parse_report(answer_text="not json")


def test_parse_report_refuses_a_non_object() -> None:
    """A JSON non-object answer is a protocol error."""
    with pytest.raises(ReviewProtocolError):
        session.parse_report(answer_text="[1]")


def test_parse_report_refuses_a_missing_findings_list() -> None:
    """An object without findings is a protocol error."""
    with pytest.raises(ReviewProtocolError):
        session.parse_report(answer_text="{}")


def test_parse_report_returns_the_validated_findings() -> None:
    """A valid report parses into typed findings, in order."""
    findings = session.parse_report(
        answer_text=(
            '{"findings": ['
            '{"file": "a.py", "line": 7, "rule": "r", "evidence": "e"},'
            '{"file": "b.py", "line": 9, "rule": "s", "evidence": "f"}'
            "]}"
        )
    )
    assert len(findings) == 2
    assert findings[0].file == "a.py"
    assert findings[1].rule == "s"


def test_count_standing_findings_recomputes_locally() -> None:
    """The standing count is recomputed from the findings, never trusted."""
    standing = ReviewFinding(
        file="a.py",
        line=1,
        rule="r1",
        evidence="e1",
    )
    superseded = ReviewFinding(
        file="a.py",
        line=2,
        rule="r2",
        evidence="e2",
        superseded_evidence="dissolved at head",
    )
    assert session.count_standing_findings(findings=[standing, superseded]) == 1
    assert session.count_standing_findings(findings=[]) == 0


def test_extract_answer_text_returns_the_last_assistant_message() -> None:
    """The answer is the last assistant message, whatever came before."""
    raw_session_output = (
        '[{"role": "user", "content": "hi"},'
        ' {"role": "assistant", "content": "first"},'
        ' {"role": "assistant", "content": "final"}]'
    )
    assert session.extract_answer_text(raw_session_output=raw_session_output) == "final"


def test_extract_answer_text_joins_multiblock_content() -> None:
    """A multi-block assistant answer joins its textual blocks."""
    raw_session_output = (
        '[{"role": "assistant", "content": '
        '[{"text": "part one"}, {"type": "code"}, {"text": "part two"}]}]'
    )
    answer = session.extract_answer_text(raw_session_output=raw_session_output)
    assert answer == "part one\npart two"


def test_extract_answer_text_refuses_output_without_answer() -> None:
    """No assistant message: a protocol error."""
    raw_session_output = '[{"role": "user", "content": "hi"}]'
    with pytest.raises(ReviewProtocolError):
        session.extract_answer_text(raw_session_output=raw_session_output)


def test_render_commit_section_zero_findings() -> None:
    """Zero findings render as the explicit empty report."""
    section = session.render_commit_section(
        commit_label="Commit abc123: lift the gate", findings=[]
    )
    assert section.startswith("### Commit abc123: lift the gate")
    assert "Zero findings." in section


def test_render_commit_section_escapes_table_cells() -> None:
    """Pipes and newlines in evidence and rule never break the table."""
    findings = [
        ReviewFinding(
            file="a.py",
            line=7,
            rule="r1\nr2",
            evidence="a|b\nc",
        )
    ]
    section = session.render_commit_section(
        commit_label="Commit abc123: one idea", findings=findings
    )
    assert "a\\|b c" in section
    assert "r1 r2" in section


def test_parse_supersession_valid() -> None:
    """A well-formed supersession narrows to a typed Supersession."""
    supersession = session.parse_supersession(
        supersession_container={
            "commit": "a" * 40,
            "finding_index": 0,
            "evidence": "commit b rewrites the file the finding names",
        }
    )
    assert supersession == Supersession(
        commit="a" * 40,
        finding_index=0,
        evidence="commit b rewrites the file the finding names",
    )


def test_parse_supersession_refuses_a_missing_field() -> None:
    """A supersession without commit, index or evidence is a protocol error."""
    with pytest.raises(ReviewProtocolError):
        session.parse_supersession(supersession_container={"commit": "a" * 40})
    with pytest.raises(ReviewProtocolError):
        session.parse_supersession(
            supersession_container={"commit": "a" * 40, "evidence": "dissolved"}
        )
    with pytest.raises(ReviewProtocolError):
        session.parse_supersession(
            supersession_container={
                "commit": "a" * 40,
                "finding_index": 0,
                "evidence": "   ",
            }
        )


def test_evaluate_composition_answer_returns_findings_and_supersessions() -> None:
    """A valid composition answer parses into typed findings and supersessions."""
    findings, supersessions = session.evaluate_composition_answer(
        answer_text=(
            '```json\n{"findings": [{"file": "a.py",'
            ' "line": 7, "rule": "r", "evidence": "e"}], "supersessions":'
            ' [{"commit": "' + "b" * 40 + '", "finding_index": 0,'
            ' "evidence": "dissolved at head"}]}\n```'
        )
    )
    assert len(findings) == 1
    assert findings[0].rule == "r"
    assert len(supersessions) == 1
    assert supersessions[0].commit == "b" * 40
    assert supersessions[0].evidence == "dissolved at head"


def test_evaluate_composition_answer_requires_a_supersessions_list() -> None:
    """The supersessions list is part of the contract, even when empty."""
    with pytest.raises(ReviewProtocolError):
        session.evaluate_composition_answer(answer_text='{"findings": []}')


def test_the_session_prompts_state_the_finding_contract() -> None:
    """Both role contracts carry the one-level finding contract (ADR-0026)."""
    for prompt_text in (session.SYSTEM_PROMPT_TEXT, session.COMPOSITION_SYSTEM_PROMPT_TEXT):
        assert "a finding is an error" in prompt_text
        assert "severity" not in prompt_text
        assert "must cite a rule" in prompt_text


def test_render_commit_section_lists_superseded_findings_with_their_evidence() -> None:
    """A superseded finding renders with its head evidence and never counts."""
    findings = [
        ReviewFinding(
            file="a.py",
            line=2,
            rule="r2",
            evidence="the recorded design",
            superseded_evidence="commit c rewrites the design at head",
        )
    ]
    section = session.render_commit_section(
        commit_label="Commit abc123: one idea", findings=findings
    )
    assert "**Findings**: 0" in section
    assert "1 finding(s) superseded at head" in section
    assert "Superseded at head: commit c rewrites the design at head" in section
    assert "Original: the recorded design" in section


def test_prompts_carry_the_turn_budget_bound_to_the_constant() -> None:
    """Both task prompts state the turn budget, anchored to the constant.

    The stated number is the interpolated ``MAXIMUM_SESSION_TURNS`` and
    the last-turn clause keeps a session from dying before its answer
    is written (issue #54): losing either binding fails this anchor.
    """
    for prompt_text in (session.REVIEWER_PROMPT_TEXT, session.COMPOSITION_PROMPT_TEXT):
        assert f"at most {session.MAXIMUM_SESSION_TURNS} turns" in prompt_text
        assert "Reserve your final turn for the answer itself" in prompt_text


def test_the_reviewer_command_keeps_the_turn_bound_alone(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The reasoning-turn bound survives; the wall clock is gone (issue #185).

    A mistral-large session died mid-walk on a 600 s wall clock (the
    review of PR #44, 2026-12-02): the fix back then was a wider
    default, the fix now is no wall clock at all - the reasoning-turn
    bound alone decides when the session stops answering.
    """
    bundle_path = tmp_path / "bundle.md"
    bundle_path.write_text("the bundle", encoding="utf-8")
    commands: list[Sequence[str]] = []

    def fake_run(
        command: Sequence[str],
        *,
        cwd: Path,
        env: Mapping[str, str],
        capture_output: bool,
        text: bool,
        check: bool,
    ) -> subprocess.CompletedProcess[str]:
        commands.append(command)
        return subprocess.CompletedProcess(
            args=[],
            returncode=0,
            stdout='[{"role": "assistant", "content": "{\\"findings\\": []}"}]',
            stderr="",
        )

    monkeypatch.setattr(subprocess, "run", fake_run)
    session.run_headless_session(
        model_name="",
        bundle_path=bundle_path,
        system_prompt_text="system prompt",
        prompt_text="prompt",
        session_directory=tmp_path / "pr-1" / "commit-01",
    )
    assert "--max-turns" in commands[0]
    assert "--time-limit" not in commands[0]


def test_run_headless_session_keeps_its_scratch_inside_the_workdir(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The session runs in the given workdir directory, TMPDIR included."""
    bundle_path = tmp_path / "bundle.md"
    bundle_path.write_text("the bundle", encoding="utf-8")
    session_directory = tmp_path / "pr-1" / "commit-01"
    captured: list[tuple[Sequence[str], Path, Mapping[str, str]]] = []

    def fake_run(
        command: Sequence[str],
        *,
        cwd: Path,
        env: Mapping[str, str],
        capture_output: bool,
        text: bool,
        check: bool,
    ) -> subprocess.CompletedProcess[str]:
        captured.append((command, cwd, env))
        return subprocess.CompletedProcess(
            args=[],
            returncode=0,
            stdout='[{"role": "assistant", "content": "{\\"findings\\": []}"}]',
            stderr="",
        )

    monkeypatch.setattr(subprocess, "run", fake_run)
    answer_text = session.run_headless_session(
        model_name="",
        bundle_path=bundle_path,
        system_prompt_text="system prompt",
        prompt_text="prompt",
        session_directory=session_directory,
    )
    assert answer_text == '{"findings": []}'
    command, cwd, env = captured[0]
    assert command[0] == session.REVIEWER_CLI_COMMAND
    assert cwd == session_directory
    assert env["TMPDIR"] == str(session_directory)
    bundle_copy_path = session_directory / session.BUNDLE_FILE_NAME
    assert bundle_copy_path.read_text(encoding="utf-8") == "the bundle"
    assert (session_directory / session.PROMPT_FILE_NAME).exists()
    assert (session_directory / session.SYSTEM_PROMPT_FILE_NAME).exists()


def test_non_json_answer_error_is_a_protocol_error() -> None:
    """The non-JSON failure stays a contract violation: fail closed."""
    assert issubclass(NonJsonAnswerError, ReviewProtocolError)


def test_non_json_failures_carry_the_oversized_commit_explanation() -> None:
    """Every non-JSON failure explains the usual cause and the remedy.

    A developer agent that only sees "protocol failure" cannot know
    that the dominant cause is a commit too large for the reviewer
    session (engineering-rules R8): the message says it, with the
    remedy (split the commit, re-run make review) and the audit
    artifacts it can read.
    """
    with pytest.raises(NonJsonAnswerError) as caught:
        session.narrow_json_answer(answer_text="prose without any object")
    message = str(caught.value)
    assert "too large" in message
    assert "R8" in message
    assert "make review" in message


def test_extract_answer_text_explains_a_session_without_an_answer() -> None:
    """A session that never produced an answer names the likely cause."""
    with pytest.raises(NonJsonAnswerError) as caught:
        session.extract_answer_text(raw_session_output="not a message list")
    assert "too large" in str(caught.value)


def test_run_headless_session_keeps_the_answer_for_the_audit(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The extracted answer sits beside the bundle (answer.txt)."""
    bundle_path = tmp_path / "bundle.md"
    bundle_path.write_text("the bundle", encoding="utf-8")

    def fake_run(
        command: Sequence[str],
        *,
        cwd: Path,
        env: Mapping[str, str],
        capture_output: bool,
        text: bool,
        check: bool,
    ) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(
            args=[],
            returncode=0,
            stdout='[{"role": "assistant", "content": "{\\"findings\\": []}"}]',
            stderr="",
        )

    monkeypatch.setattr(subprocess, "run", fake_run)
    session_directory = tmp_path / "pr-1" / "commit-01"
    answer_text = session.run_headless_session(
        model_name="",
        bundle_path=bundle_path,
        system_prompt_text="system prompt",
        prompt_text="prompt",
        session_directory=session_directory,
    )
    assert answer_text == '{"findings": []}'
    assert (session_directory / session.RAW_ANSWER_FILE_NAME).read_text(
        encoding="utf-8"
    ) == '{"findings": []}'


def test_run_headless_session_keeps_the_raw_output_when_extraction_fails(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A session output that is not JSON stays beside the bundle."""
    bundle_path = tmp_path / "bundle.md"
    bundle_path.write_text("the bundle", encoding="utf-8")

    def fake_run(
        command: Sequence[str],
        *,
        cwd: Path,
        env: Mapping[str, str],
        capture_output: bool,
        text: bool,
        check: bool,
    ) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(
            args=[],
            returncode=0,
            stdout="the session died mid-prose, no messages",
            stderr="",
        )

    monkeypatch.setattr(subprocess, "run", fake_run)
    session_directory = tmp_path / "pr-1" / "commit-01"
    with pytest.raises(NonJsonAnswerError) as caught:
        session.run_headless_session(
            model_name="",
            bundle_path=bundle_path,
            system_prompt_text="system prompt",
            prompt_text="prompt",
            session_directory=session_directory,
        )
    assert "too large" in str(caught.value)
    assert (session_directory / session.RAW_SESSION_OUTPUT_FILE_NAME).read_text(
        encoding="utf-8"
    ) == "the session died mid-prose, no messages"


def test_run_headless_session_keeps_the_raw_output_when_the_cli_fails(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A nonzero CLI exit keeps its raw output and carries the explanation."""
    bundle_path = tmp_path / "bundle.md"
    bundle_path.write_text("the bundle", encoding="utf-8")

    def fake_run(
        command: Sequence[str],
        *,
        cwd: Path,
        env: Mapping[str, str],
        capture_output: bool,
        text: bool,
        check: bool,
    ) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(
            args=[], returncode=1, stdout="partial output", stderr="boom"
        )

    monkeypatch.setattr(subprocess, "run", fake_run)
    session_directory = tmp_path / "pr-1" / "commit-01"
    with pytest.raises(SystemExit) as caught:
        session.run_headless_session(
            model_name="",
            bundle_path=bundle_path,
            system_prompt_text="system prompt",
            prompt_text="prompt",
            session_directory=session_directory,
        )
    assert caught.value.code == session.EXIT_CODE_PROTOCOL_FAILURE
    assert (session_directory / session.RAW_SESSION_OUTPUT_FILE_NAME).read_text(
        encoding="utf-8"
    ) == "partial output"
