"""ADR sequence gate: the decision series stays unique, gap-free and role-clean.

The constitution's decisions live in ``docs/decisions/`` as
``adr-NNNN-slug.md``. ``docs/rules.md`` fixes the numbering by
repository role: 0001-0099 belong to the template, and an instance
numbers its own decisions from 0100 upward. Nothing checked the series
mechanically, and the instance family paid for it twice: the original
repository collided two adr-0108s, and a rebuild drafted adr-0100 on
one branch for a merged-scope decision while another branch drafted
adr-0101 for a number the plan reserved for a different decision
(issue #21). adr-0100 stayed on the template itself - template
material parked in the instance series, colliding with every
instance's own 0100 - until the 2026-12-04 renumbering.

The role comes from the flat top-level ``role`` key of ``gates.yaml``
(a line scan of that one documented key: the drivers are stdlib-only,
so no YAML dependency rides along). Per ``docs/rules.md``:

- ``template``: every decision numbers 0001-0099, contiguous from
  0001. An adr-0100 or higher on the template is a category error:
  template material parked where every instance's own series starts.
- ``instance``: every committed decision numbers 0100 upward,
  contiguous from the floor. A committed 0001-0099 file is template
  material; an instance commits only its own decisions.

The gate fails (exit 1) on a duplicate number, on a gap inside the
repository's series, on a number outside the repository's role, or on
an ``adr-`` file whose name is not ``adr-NNNN-slug.md``; a missing or
ambiguous ``role`` key is a protocol failure (exit 2). A pull request
head carries only its own drafts, so two branches drafting the same
number collide at rebase time and this gate catches the residue -
named as a limitation, not hidden.
"""

import itertools
import re
import sys
from typing import TYPE_CHECKING, Literal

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

# Runtime value, not an annotation-only alias: the role is a closed
# two-value set, and evaluating the annotations must not depend on
# PEP 649 being the interpreter's default.
RepositoryRole = Literal["template", "instance"]

DECISIONS_DIRECTORY_PATH = REPOSITORY_ROOT / "docs" / "decisions"
DECISION_FILE_NAME_RE = re.compile(r"^adr-(\d{4})-[a-z0-9-]+\.md$")
GATES_FILE_NAME = "gates.yaml"
ROLE_LINE_RE = re.compile(r"^role:[ \t]*(template|instance)[ \t]*$", re.MULTILINE)
ROLE_TEMPLATE: RepositoryRole = "template"
ROLE_INSTANCE: RepositoryRole = "instance"
TEMPLATE_SERIES_FLOOR = 1  # docs/rules.md: the template's series is 0001-0099
TEMPLATE_SERIES_MAXIMUM = 99
PROJECT_SERIES_FLOOR = 100  # docs/rules.md: an instance numbers from 0100 upward
DECISION_FILE_PREFIX = "adr-"
MARKDOWN_SUFFIX = ".md"


def read_repository_role() -> RepositoryRole | None:
    """Read the repository role from the flat top-level gates.yaml key."""
    gates_path = REPOSITORY_ROOT / GATES_FILE_NAME
    try:
        gates_text = gates_path.read_text(encoding="utf-8")
    except OSError:
        print(f"Error: cannot read {gates_path}.", file=sys.stderr)
        return None
    roles: list[RepositoryRole] = ROLE_LINE_RE.findall(gates_text)
    if len(roles) != 1:
        print(
            "Error: gates.yaml must carry exactly one top-level"
            " 'role: template' or 'role: instance' line (docs/rules.md).",
            file=sys.stderr,
        )
        return None
    return roles[0]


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


def audit_decisions(*, file_names: Sequence[str], role: RepositoryRole) -> list[str]:
    """Audit the decision series; every entry names one broken invariant."""
    problems: list[str] = []
    role_numbers: list[int] = []
    floor = TEMPLATE_SERIES_FLOOR if role == ROLE_TEMPLATE else PROJECT_SERIES_FLOOR
    for file_name in file_names:
        number = parse_decision_file_name(file_name=file_name)
        if number is None:
            problems.append(f"misnamed decision file: {file_name}")
            continue
        if number < TEMPLATE_SERIES_FLOOR:
            problems.append(
                f"ADR number {number:04d} is outside the decision series"
                f" (docs/rules.md): {file_name}"
            )
        elif role == ROLE_TEMPLATE and number > TEMPLATE_SERIES_MAXIMUM:
            problems.append(
                f"ADR number {number:04d} does not belong on the template: the"
                " template carries only template decisions, 0001-0099"
                f" (docs/rules.md): {file_name}"
            )
        elif role == ROLE_INSTANCE and number <= TEMPLATE_SERIES_MAXIMUM:
            problems.append(
                f"ADR number {number:04d} is a template decision: an instance"
                " commits only its own decisions, numbered from 0100 upward"
                f" (docs/rules.md): {file_name}"
            )
        else:
            role_numbers.append(number)
    problems.extend(find_series_problems(numbers=role_numbers, floor=floor))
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
    role = read_repository_role()
    if role is None:
        return EXIT_CODE_PROTOCOL_FAILURE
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
    problems = audit_decisions(file_names=file_names, role=role)
    for problem in problems:
        print(f"adr-sequence: {problem}")
    if problems:
        print(
            f"adr-sequence: {len(problems)} problem(s): the decision series"
            " is unique, gap-free and role-clean (docs/rules.md)."
        )
        return EXIT_CODE_CRITERIA_UNMET
    return EXIT_CODE_SUCCESS
