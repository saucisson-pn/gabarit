"""Pin the ADR sequence gate: unique, gap-free, well-named (issue #21)."""

from scripts import adr_sequence


def test_a_contiguous_unique_series_passes() -> None:
    """Two neighbors of one series carry no problem."""
    problems = adr_sequence.audit_decisions(
        file_names=["adr-0001-toolchain-and-tooling.md", "adr-0002-architecture.md"]
    )
    assert problems == []


def test_a_duplicate_number_fails() -> None:
    """Two files over one number is the collision the gate exists for."""
    problems = adr_sequence.audit_decisions(file_names=["adr-0001-a.md", "adr-0001-b.md"])
    assert problems == ["duplicate ADR number 0001 (2 files)"]


def test_a_gap_inside_a_series_fails() -> None:
    """A missing number in one series is a broken audit trail."""
    problems = adr_sequence.audit_decisions(file_names=["adr-0001-a.md", "adr-0003-b.md"])
    assert problems == ["gap in the ADR series between 0001 and 0003"]


def test_the_two_series_are_independent() -> None:
    """The first project decision is 0100, never 0014."""
    problems = adr_sequence.audit_decisions(
        file_names=["adr-0001-a.md", "adr-0002-b.md", "adr-0100-rust-workspace.md"]
    )
    assert problems == []


def test_a_misnamed_decision_file_fails() -> None:
    """A file without its slug is not a decision the index can carry."""
    problems = adr_sequence.audit_decisions(file_names=["adr-0100.md"])
    assert problems == ["misnamed decision file: adr-0100.md"]


def test_a_number_outside_the_template_series_fails() -> None:
    """0000 is not a template decision."""
    problems = adr_sequence.audit_decisions(file_names=["adr-0000-void.md"])
    assert problems == [
        "ADR number 0000 is outside the template series (0001-0099): adr-0000-void.md"
    ]


def test_a_project_series_missing_its_floor_fails() -> None:
    """A project series starting above 0100 has gaps at the floor."""
    problems = adr_sequence.audit_decisions(file_names=["adr-0102-a.md", "adr-0103-b.md"])
    assert problems == ["gap in the ADR series between 0099 and 0102"]


def test_a_template_series_missing_its_floor_fails() -> None:
    """A template series starting above 0001 has gaps at the floor."""
    problems = adr_sequence.audit_decisions(file_names=["adr-0002-a.md", "adr-0003-b.md"])
    assert problems == ["gap in the ADR series between 0000 and 0002"]
