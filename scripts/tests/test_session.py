"""Tests for the reviewer session verdicts scripts/session.py (ADR-0006)."""

import subprocess
from typing import TYPE_CHECKING

import pytest

from scripts import session
from scripts.session import (
    UNKNOWN_SEVERITY_NOTE,
    FindingSeverity,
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
            "severity": "TO-FIX",
            "file": "a.py",
            "line": 7,
            "rule": "r",
            "evidence": "e",
        }
    )
    assert finding.severity is FindingSeverity.TO_FIX
    assert finding.file == "a.py"
    assert finding.line == 7
    assert finding.rule == "r"
    assert finding.evidence == "e"


def test_parse_finding_unknown_severity_fails_closed() -> None:
    """An unreadable severity is BLOCKING, with the raw value as the rule."""
    finding = session.parse_finding(
        finding_container={
            "severity": "SEVERE-BEYOND",
            "file": "a.py",
            "line": 7,
            "rule": "r",
            "evidence": "e",
        }
    )
    assert finding.severity is FindingSeverity.BLOCKING
    assert finding.rule == "SEVERE-BEYOND"
    assert finding.evidence == UNKNOWN_SEVERITY_NOTE


def test_parse_finding_refuses_a_missing_field() -> None:
    """A finding without a field is a protocol error."""
    with pytest.raises(ReviewProtocolError):
        session.parse_finding(finding_container={"severity": "TO-FIX"})


def test_parse_finding_refuses_a_non_integer_line() -> None:
    """A finding with a non-integer line is a protocol error."""
    with pytest.raises(ReviewProtocolError):
        session.parse_finding(
            finding_container={
                "severity": "TO-FIX",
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
            '{"severity": "BLOCKING", "file": "a.py", "line": 7, "rule": "r", "evidence": "e"},'
            '{"severity": "SUGGESTION", "file": "b.py", "line": 9, "rule": "s", "evidence": "f"}'
            "]}"
        )
    )
    assert len(findings) == 2
    assert findings[0].severity is FindingSeverity.BLOCKING
    assert findings[1].severity is FindingSeverity.SUGGESTION


def test_count_by_severity_recomputes_locally() -> None:
    """The counts are recomputed from the findings, never trusted."""
    findings = [
        ReviewFinding(
            severity=FindingSeverity.BLOCKING,
            file="a.py",
            line=1,
            rule="r1",
            evidence="e1",
        ),
        ReviewFinding(
            severity=FindingSeverity.TO_FIX,
            file="a.py",
            line=2,
            rule="r2",
            evidence="e2",
        ),
        ReviewFinding(
            severity=FindingSeverity.TO_FIX,
            file="a.py",
            line=3,
            rule="r3",
            evidence="e3",
        ),
    ]
    counts = session.count_by_severity(findings=findings)
    assert counts == {
        FindingSeverity.BLOCKING: 1,
        FindingSeverity.TO_FIX: 2,
        FindingSeverity.SUGGESTION: 0,
    }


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
    counts = session.count_by_severity(findings=[])
    section = session.render_commit_section(
        commit_label="Commit abc123: lift the gate", findings=[], counts=counts
    )
    assert section.startswith("### Commit abc123: lift the gate")
    assert "Zero findings." in section


def test_render_commit_section_escapes_table_cells() -> None:
    """Pipes and newlines in evidence and rule never break the table."""
    findings = [
        ReviewFinding(
            severity=FindingSeverity.TO_FIX,
            file="a.py",
            line=7,
            rule="r1\nr2",
            evidence="a|b\nc",
        )
    ]
    counts = session.count_by_severity(findings=findings)
    section = session.render_commit_section(
        commit_label="Commit abc123: one idea", findings=findings, counts=counts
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
            '```json\n{"findings": [{"severity": "TO-FIX", "file": "a.py",'
            ' "line": 7, "rule": "r", "evidence": "e"}], "supersessions":'
            ' [{"commit": "' + "b" * 40 + '", "finding_index": 0,'
            ' "evidence": "dissolved at head"}]}\n```'
        )
    )
    assert len(findings) == 1
    assert findings[0].severity is FindingSeverity.TO_FIX
    assert len(supersessions) == 1
    assert supersessions[0].commit == "b" * 40
    assert supersessions[0].evidence == "dissolved at head"


def test_evaluate_composition_answer_requires_a_supersessions_list() -> None:
    """The supersessions list is part of the contract, even when empty."""
    with pytest.raises(ReviewProtocolError):
        session.evaluate_composition_answer(answer_text='{"findings": []}')


def test_evaluate_composition_answer_fails_closed_on_an_unknown_severity() -> None:
    """An unknown severity in a composition finding is BLOCKING, never a pass."""
    findings, supersessions = session.evaluate_composition_answer(
        answer_text=(
            '{"findings": [{"severity": "SEVERE-BEYOND", "file": "a.py",'
            ' "line": 7, "rule": "r", "evidence": "e"}], "supersessions": []}'
        )
    )
    assert findings[0].severity is FindingSeverity.BLOCKING
    assert findings[0].evidence == UNKNOWN_SEVERITY_NOTE
    assert supersessions == []


def test_count_standing_by_severity_excludes_superseded_findings() -> None:
    """A superseded finding stays on the record but stops counting."""
    standing = ReviewFinding(
        severity=FindingSeverity.BLOCKING,
        file="a.py",
        line=1,
        rule="r1",
        evidence="e1",
    )
    superseded = ReviewFinding(
        severity=FindingSeverity.BLOCKING,
        file="a.py",
        line=2,
        rule="r2",
        evidence="e2",
        superseded_evidence="dissolved at head",
    )
    counts = session.count_standing_by_severity(findings=[standing, superseded])
    assert counts[FindingSeverity.BLOCKING] == 1
    assert session.count_by_severity(findings=[standing, superseded])[FindingSeverity.BLOCKING] == 2


def test_render_commit_section_lists_superseded_findings_with_their_evidence() -> None:
    """A superseded finding renders with its head evidence and never counts."""
    findings = [
        ReviewFinding(
            severity=FindingSeverity.BLOCKING,
            file="a.py",
            line=2,
            rule="r2",
            evidence="the recorded design",
            superseded_evidence="commit c rewrites the design at head",
        )
    ]
    counts = session.count_standing_by_severity(findings=findings)
    section = session.render_commit_section(
        commit_label="Commit abc123: one idea", findings=findings, counts=counts
    )
    assert "**BLOCKING**: 0" in section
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


def test_default_session_time_limit_clears_a_large_model_walk() -> None:
    """The default wall-clock budget stays wide enough for a large model.

    A mistral-large session died on the old 600 s default mid-walk (the
    review of PR #44, 2026-12-02), wasting the whole run: lowering the
    default must be a visible decision that changes this anchor too
    (issue #54).
    """
    assert session.DEFAULT_SESSION_TIME_LIMIT_SECONDS == 1800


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

    monkeypatch.setattr(session.subprocess, "run", fake_run)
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
