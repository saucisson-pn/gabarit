"""ADR sequence gate: the decision series stays unique and gap-free.

The constitution's decisions live in ``docs/decisions/`` as
``adr-NNNN-slug.md``. ``docs/rules.md`` fixes the numbering: 0001-0099
belong to the template, an instance numbers its own decisions from
0100 upward. Nothing checked the series mechanically, and the instance
family paid for it twice: the original repository collided two
adr-0108s, and a rebuild drafted adr-0100 on one branch for a
merged-scope decision while another branch drafted adr-0101 for a
number the plan reserved for a different decision (issue #21).

The gate fails (exit 1) on a duplicate number, on a gap inside a
series, or on an ``adr-`` file whose name is not ``adr-NNNN-slug.md``.
The two series are checked independently: the first project decision
is 0100, never 0014, so an instance carrying the template's 0001-0013
plus its own 0100 is contiguous in both series. A pull request head
carries only its own drafts, so two branches drafting the same number
collide at rebase time and this gate catches the residue - named as
a limitation, not hidden.
"""

import itertools
import re
import sys
from typing import TYPE_CHECKING

from scripts._shared import (
    EXIT_CODE_CRITERIA_UNMET,
    EXIT_CODE_PROTOCOL_FAILURE,
    EXIT_CODE_SUCCESS,
    REPOSITORY_ROOT,
)

if TYPE_CHECKING:
    import argparse
    from collections.abc import Sequence
    from pathlib import Path

DECISIONS_DIRECTORY_PATH = REPOSITORY_ROOT / "docs" / "decisions"
DECISION_FILE_NAME_RE = re.compile(r"^adr-(\d{4})-[a-z0-9-]+\.md$")
TEMPLATE_SERIES_FLOOR = 1  # docs/rules.md: the template's series is 0001-0099
TEMPLATE_SERIES_MAXIMUM = 99
PROJECT_SERIES_FLOOR = 100  # docs/rules.md: an instance numbers from 0100 upward
DECISION_FILE_PREFIX = "adr-"
MARKDOWN_SUFFIX = ".md"


def parse_decision_file_name(*, file_name: str) -> int | None:
    """Return the ADR number of a conforming name; None means misnamed."""
    match = DECISION_FILE_NAME_RE.match(file_name)
    return int(match.group(1)) if match else None


def find_series_problems(*, numbers: Sequence[int], floor: int) -> list[str]:
    """Check one series: duplicates and gaps, anchored at the series floor."""
    counts: dict[int, int] = {}
    for number in numbers:
        counts[number] = counts.get(number, 0) + 1
    problems: list[str] = []
    for number, count in sorted(counts.items()):
        if count > 1:
            problems.append(f"duplicate ADR number {number:04d} ({count} files)")
    ordered_numbers = sorted(counts)
    if ordered_numbers and ordered_numbers[0] > floor:
        problems.append(
            f"gap in the ADR series between {floor - 1:04d} and {ordered_numbers[0]:04d}"
        )
    for previous_number, current_number in itertools.pairwise(ordered_numbers):
        if current_number != previous_number + 1:
            problems.append(
                f"gap in the ADR series between {previous_number:04d} and {current_number:04d}"
            )
    return problems


def audit_decisions(*, file_names: Sequence[str]) -> list[str]:
    """Audit the decision series; every entry names one broken invariant."""
    problems: list[str] = []
    template_numbers: list[int] = []
    project_numbers: list[int] = []
    for file_name in file_names:
        number = parse_decision_file_name(file_name=file_name)
        if number is None:
            problems.append(f"misnamed decision file: {file_name}")
        elif number < TEMPLATE_SERIES_FLOOR:
            problems.append(
                f"ADR number {number:04d} is outside the template series (0001-0099): {file_name}"
            )
        elif number <= TEMPLATE_SERIES_MAXIMUM:
            template_numbers.append(number)
        else:
            project_numbers.append(number)
    problems.extend(find_series_problems(numbers=template_numbers, floor=TEMPLATE_SERIES_FLOOR))
    problems.extend(find_series_problems(numbers=project_numbers, floor=PROJECT_SERIES_FLOOR))
    return problems


def list_decision_file_names(*, directory_path: Path) -> list[str]:
    """List the decision files of the directory, sorted by name."""
    return sorted(
        entry.name
        for entry in directory_path.iterdir()
        if entry.is_file()
        and entry.name.startswith(DECISION_FILE_PREFIX)
        and entry.name.endswith(MARKDOWN_SUFFIX)
    )


def register(subparsers: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    """Register the adr-sequence subcommand."""
    subparser = subparsers.add_parser(
        "adr-sequence",
        help="Fail on a broken ADR series (docs/rules.md).",
        description="Fail on a broken ADR series (docs/rules.md).",
    )
    subparser.set_defaults(runner=run)


def run(*, arguments: argparse.Namespace) -> int:
    """Entry point: audit the decision series, report, fail closed."""
    if not DECISIONS_DIRECTORY_PATH.is_dir():
        print(
            f"Error: the decisions directory is missing: {DECISIONS_DIRECTORY_PATH}.",
            file=sys.stderr,
        )
        return EXIT_CODE_PROTOCOL_FAILURE
    file_names = list_decision_file_names(directory_path=DECISIONS_DIRECTORY_PATH)
    if not file_names:
        print("Error: no decision file found under docs/decisions/.", file=sys.stderr)
        return EXIT_CODE_PROTOCOL_FAILURE
    problems = audit_decisions(file_names=file_names)
    for problem in problems:
        print(f"adr-sequence: {problem}")
    if problems:
        print(
            f"adr-sequence: {len(problems)} problem(s): the decision series"
            " is unique and gap-free per series (docs/rules.md)."
        )
        return EXIT_CODE_CRITERIA_UNMET
    return EXIT_CODE_SUCCESS
