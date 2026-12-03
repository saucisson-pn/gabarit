"""Pin the ADR sequence gate: unique, gap-free, role-clean."""

from __future__ import annotations

import argparse
from typing import TYPE_CHECKING

from scripts import adr_sequence
from scripts._shared import EXIT_CODE_PROTOCOL_FAILURE

if TYPE_CHECKING:
    from pathlib import Path

    import pytest


def test_a_contiguous_template_series_passes() -> None:
    """Two template neighbors carry no problem."""
    problems = adr_sequence.audit_decisions(
        file_names=["adr-0001-toolchain-and-tooling.md", "adr-0002-architecture.md"],
        role="template",
    )
    assert problems == []


def test_a_duplicate_number_fails() -> None:
    """Two files over one number is the collision the gate exists for."""
    problems = adr_sequence.audit_decisions(
        file_names=["adr-0001-a.md", "adr-0001-b.md"], role="template"
    )
    assert problems == ["duplicate ADR number 0001 (2 files)"]


def test_a_gap_inside_the_template_series_fails() -> None:
    """A missing template number is a broken audit trail."""
    problems = adr_sequence.audit_decisions(
        file_names=["adr-0001-a.md", "adr-0003-b.md"], role="template"
    )
    assert problems == ["gap in the ADR series between 0001 and 0003"]


def test_the_template_series_missing_its_floor_fails() -> None:
    """A template series starting above 0001 has gaps at the floor."""
    problems = adr_sequence.audit_decisions(
        file_names=["adr-0002-a.md", "adr-0003-b.md"], role="template"
    )
    assert problems == ["gap in the ADR series between 0000 and 0002"]


def test_a_number_outside_the_decision_series_fails() -> None:
    """0000 is not a decision number for either role."""
    problems = adr_sequence.audit_decisions(file_names=["adr-0000-void.md"], role="template")
    assert problems == [
        "ADR number 0000 is outside the decision series (docs/rules.md): adr-0000-void.md"
    ]


def test_template_material_in_the_instance_series_fails() -> None:
    """adr-0100 on the template parks material in every instance's series."""
    problems = adr_sequence.audit_decisions(
        file_names=[
            "adr-0001-a.md",
            "adr-0002-b.md",
            "adr-0100-depends-on-triage-gate.md",
        ],
        role="template",
    )
    assert problems == [
        "ADR number 0100 does not belong on the template: the template carries"
        " only template decisions, 0001-0099 (docs/rules.md):"
        " adr-0100-depends-on-triage-gate.md"
    ]


def test_a_contiguous_instance_series_passes() -> None:
    """An instance commits only its own decisions, from 0100 upward."""
    problems = adr_sequence.audit_decisions(
        file_names=["adr-0100-a.md", "adr-0101-b.md"], role="instance"
    )
    assert problems == []


def test_the_instance_series_missing_its_floor_fails() -> None:
    """An instance series starting above 0100 has gaps at the floor."""
    problems = adr_sequence.audit_decisions(
        file_names=["adr-0102-a.md", "adr-0103-b.md"], role="instance"
    )
    assert problems == ["gap in the ADR series between 0099 and 0102"]


def test_a_template_decision_on_an_instance_fails() -> None:
    """A committed 0001-0099 file is template material, not the instance's."""
    problems = adr_sequence.audit_decisions(
        file_names=["adr-0100-a.md", "adr-0001-b.md"], role="instance"
    )
    assert problems == [
        "ADR number 0001 is a template decision: an instance commits only its"
        " own decisions, numbered from 0100 upward (docs/rules.md): adr-0001-b.md"
    ]


def test_a_misnamed_decision_file_fails() -> None:
    """A file without its slug is not a decision the index can carry."""
    problems = adr_sequence.audit_decisions(file_names=["adr-0100.md"], role="template")
    assert problems == ["misnamed decision file: adr-0100.md"]


def test_read_repository_role_reads_the_flat_gates_key(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """One top-level role line declares the repository role."""
    (tmp_path / "gates.yaml").write_text("role: instance\n", encoding="utf-8")
    monkeypatch.setattr(adr_sequence, "REPOSITORY_ROOT", tmp_path)
    assert adr_sequence.read_repository_role() == "instance"


def test_read_repository_role_fails_closed_without_a_role_key(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """No role key, or an unknown one, means: protocol failure, not a guess."""
    (tmp_path / "gates.yaml").write_text("gates:\n  - english-only\n", encoding="utf-8")
    monkeypatch.setattr(adr_sequence, "REPOSITORY_ROOT", tmp_path)
    assert adr_sequence.read_repository_role() is None


def test_read_repository_role_fails_closed_on_an_ambiguous_role(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Two role lines disagree; the gate never picks one silently."""
    (tmp_path / "gates.yaml").write_text("role: template\nrole: instance\n", encoding="utf-8")
    monkeypatch.setattr(adr_sequence, "REPOSITORY_ROOT", tmp_path)
    assert adr_sequence.read_repository_role() is None


def test_run_fails_closed_without_a_role(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """run() turns a missing role into a protocol failure, never a guess."""
    (tmp_path / "gates.yaml").write_text("gates:\n  - english-only\n", encoding="utf-8")
    monkeypatch.setattr(adr_sequence, "REPOSITORY_ROOT", tmp_path)
    arguments = argparse.Namespace()
    assert adr_sequence.run(arguments=arguments) == EXIT_CODE_PROTOCOL_FAILURE
