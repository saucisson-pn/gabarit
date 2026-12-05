"""Instance pool: one working agent across sibling repositories.

Several gabarit instances live as sibling checkouts under one parent
directory (this repository plus its product instances: infrastructure,
layered-data, ...). The pool runs ONE attended day agent across all of
them: `make day-pool` from any instance visits every instance in turn
and runs `make day` there with ``DAY_ONCE=1``, so at most one session
runs at any time, over the whole pool - the sequential rotation is the
single-agent guarantee, no lock needed.

The pool is pure composition (ADR-0015's day loop keeps the whole
directive protocol): it never calls ``gh``, never reads a control
issue, never posts a verdict. The alternation stays a human act - the
human references ``#N`` on the control issue of the repository they
want worked, in comment order, and each pool pass works at most one
reference per instance. A ``stop`` comment on an instance's control
issue excludes that instance for the rest of the pool run: the pool
pins ``DAY_WATERLINE`` to its own start time, so the stop stays fresh
pass after pass (the day loop's waterline rule).

An instance is a subdirectory of the parent whose Makefile exposes the
``day:`` and ``night:`` targets (discovery, alphabetical); a narrower
or reordered rotation comes from ``POOL_ROTATION`` (comma-separated
directory names, fail-closed on a name that is not an instance).

The pool's own trace lands in ``.day/pool.log`` (override:
``POOL_LOG_FILE``); between two idle passes it waits
``POOL_POLL_SECONDS`` (default 120).

``night-pool`` runs every instance's ``make night`` in sequence - the
night is finite, no poll. The environment passes through with
``ISSUES`` and ``MILESTONES`` pinned empty: the pool runs
auto-discovery only. An instance that needs an explicit night
directive runs it by hand.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING

from gabarit._shared import (
    EXIT_CODE_CRITERIA_UNMET,
    EXIT_CODE_PROTOCOL_FAILURE,
    EXIT_CODE_SUCCESS,
    REPOSITORY_ROOT,
)
from gabarit.day import (
    DAY_ONCE_VARIABLE,
    DAY_WATERLINE_VARIABLE,
)
from gabarit.night import (
    NightJournal,
    read_flag_setting,
    read_integer_setting,
)

if TYPE_CHECKING:
    import argparse

POOL_ROTATION_VARIABLE = "POOL_ROTATION"
POOL_POLL_SECONDS_VARIABLE = "POOL_POLL_SECONDS"
DEFAULT_POOL_POLL_SECONDS = 120
POOL_LOG_FILE_VARIABLE = "POOL_LOG_FILE"
DEFAULT_POOL_LOG_FILE_NAME = ".day/pool.log"
DAY_POOL_COMMAND = "day-pool"
NIGHT_POOL_COMMAND = "night-pool"
DAY_TARGET_NAME = "day"
NIGHT_TARGET_NAME = "night"
# ADR-0020 (draft): the pool ships behind this flag, default OFF
# (engineering-rules N1) until the draft ADR is accepted.
POOL_VARIABLE = "GABARIT_POOL"


def pool_enabled() -> bool:
    """The flag gate of the instance pool (ADR-0020, draft)."""
    return read_flag_setting(variable_name=POOL_VARIABLE)


DAY_TARGET_PATTERN = re.compile(r"^day:", re.MULTILINE)
NIGHT_TARGET_PATTERN = re.compile(r"^night:", re.MULTILINE)
MAKEFILE_NAME = "Makefile"


def has_pool_targets(*, repository: Path) -> bool:
    """True when the directory's Makefile exposes the day and night targets."""
    makefile = repository / MAKEFILE_NAME
    if not makefile.is_file():
        return False
    makefile_text = makefile.read_text(encoding="utf-8")
    return bool(DAY_TARGET_PATTERN.search(makefile_text)) and bool(
        NIGHT_TARGET_PATTERN.search(makefile_text)
    )


def discover_pool_repositories(*, parent: Path) -> list[Path]:
    """List the sibling instances: subdirectories whose Makefile has both targets."""
    return [
        entry
        for entry in sorted(parent.iterdir())
        if entry.is_dir() and has_pool_targets(repository=entry)
    ]


def resolve_pool_repositories(*, parent: Path) -> list[Path] | None:
    """Resolve the rotation: explicit ``POOL_ROTATION``, else discovery.

    An explicit rotation is checked name by name; a name that is not a
    pool instance fails closed (``None``) instead of being skipped - a
    typo must never silently shrink the pool.
    """
    raw_rotation = os.environ.get(POOL_ROTATION_VARIABLE, "").strip()
    if not raw_rotation:
        return discover_pool_repositories(parent=parent)
    repositories: list[Path] = []
    for name in [part.strip() for part in raw_rotation.split(",") if part.strip()]:
        candidate = parent / name
        if not has_pool_targets(repository=candidate):
            print(
                f"Error: {POOL_ROTATION_VARIABLE} names {name!r}, which is not"
                f" a pool instance under {parent} (no Makefile with the day and"
                " night targets).",
                file=sys.stderr,
            )
            return None
        repositories.append(candidate)
    return repositories


def resolve_pool_log_file_path() -> Path:
    """Resolve the pool trace location: stdout stays for the human."""
    configured_path = os.environ.get(POOL_LOG_FILE_VARIABLE, "").strip()
    log_file = Path(configured_path) if configured_path else Path(DEFAULT_POOL_LOG_FILE_NAME)
    if log_file.is_absolute():
        return log_file
    return REPOSITORY_ROOT / log_file


def run_make_target(*, repository: Path, target: str, environment: dict[str, str]) -> int:
    """Run ``make <target>`` in one instance; the environment passes through."""
    completed_process = subprocess.run(
        ["make", target],
        cwd=repository,
        env=os.environ | environment,
        check=False,
    )
    return completed_process.returncode


def resolve_rotation_or_fail(*, parent: Path, journal: NightJournal) -> list[Path] | None:
    """Resolve the rotation once, log it; ``None`` means the pool cannot start."""
    repositories = resolve_pool_repositories(parent=parent)
    if not repositories:
        print(
            f"Error: no pool instance found under {parent} - a subdirectory"
            " counts when its Makefile exposes the day and night targets"
            f" ({POOL_ROTATION_VARIABLE} names must all be instances).",
            file=sys.stderr,
        )
        return None
    names = ", ".join(repository.name for repository in repositories)
    print(f"Pool instances ({len(repositories)}): {names}")
    journal.log(text=f"pool instances ({len(repositories)}): {names}")
    return repositories


def run_day_pool(*, parent: Path, journal: NightJournal) -> int:
    """Rotate the instances forever: one day pass each, sleep only when idle."""
    repositories = resolve_rotation_or_fail(parent=parent, journal=journal)
    if repositories is None:
        return EXIT_CODE_PROTOCOL_FAILURE
    poll_seconds = read_integer_setting(
        variable_name=POOL_POLL_SECONDS_VARIABLE,
        default_value=DEFAULT_POOL_POLL_SECONDS,
    )
    pool_started_at = datetime.now(UTC).isoformat()
    worked_per_repository: dict[Path, int] = dict.fromkeys(repositories, 0)
    journal.log(text=f"day pool started: waterline {pool_started_at}, poll {poll_seconds}s")
    try:
        while True:
            worked_this_pass = 0
            for repository in repositories:
                return_code = run_make_target(
                    repository=repository,
                    target=DAY_TARGET_NAME,
                    environment={
                        DAY_ONCE_VARIABLE: "1",
                        DAY_WATERLINE_VARIABLE: pool_started_at,
                    },
                )
                if return_code == EXIT_CODE_SUCCESS:
                    worked_per_repository[repository] += 1
                    worked_this_pass += 1
                    journal.log(text=f"{repository.name}: day pass worked one reference")
                elif return_code == EXIT_CODE_CRITERIA_UNMET:
                    journal.log(
                        text=f"{repository.name}: day pass idle (stopped or nothing to work)"
                    )
                else:
                    journal.log(
                        text=(f"{repository.name}: day pass failed closed (exit {return_code})")
                    )
            if worked_this_pass == 0:
                time.sleep(poll_seconds)
    except KeyboardInterrupt:
        print("\nDay pool interrupted - here is where the day stands:")
    print("\n=== Day pool summary ===")
    for repository, worked in worked_per_repository.items():
        print(f"- {repository.name}: {worked} reference(s) worked")
    total_worked = sum(worked_per_repository.values())
    journal.log(text=f"day pool finished: {total_worked} reference(s) worked")
    return EXIT_CODE_SUCCESS


def run_night_pool(*, parent: Path, journal: NightJournal) -> int:
    """Run every instance's night in sequence; a failure fails closed per instance."""
    repositories = resolve_rotation_or_fail(parent=parent, journal=journal)
    if repositories is None:
        return EXIT_CODE_PROTOCOL_FAILURE
    journal.log(text="night pool started: auto-discovery only (ISSUES pinned empty)")
    failed_names: list[str] = []
    for repository in repositories:
        return_code = run_make_target(
            repository=repository,
            target=NIGHT_TARGET_NAME,
            environment={"ISSUES": "", "MILESTONES": ""},
        )
        if return_code == EXIT_CODE_SUCCESS:
            journal.log(text=f"{repository.name}: night finished")
        else:
            failed_names.append(repository.name)
            journal.log(text=f"{repository.name}: night failed closed (exit {return_code})")
    print("\n=== Night pool summary ===")
    for repository in repositories:
        verdict = "failed" if repository.name in failed_names else "finished"
        print(f"- {repository.name}: night {verdict}")
    journal.log(
        text=f"night pool finished: {len(failed_names)} failure(s)"
        f" over {len(repositories)} instance(s)"
    )
    if failed_names:
        return EXIT_CODE_PROTOCOL_FAILURE
    return EXIT_CODE_SUCCESS


def refuse_when_disabled() -> bool:
    """True (and a printed refusal) when the pool flag is OFF."""
    if pool_enabled():
        return False
    print(
        f"Error: the instance pool is behind {POOL_VARIABLE} (ADR-0020 draft),"
        " default OFF - set it explicitly to run it.",
        file=sys.stderr,
    )
    return True


def run(*, arguments: argparse.Namespace) -> int:
    """Entry point for ``day-pool``: one agent, every instance, until Ctrl-C."""
    if refuse_when_disabled():
        return EXIT_CODE_PROTOCOL_FAILURE
    journal = NightJournal(log_file=resolve_pool_log_file_path())
    print(f"Verbose trace: {journal.log_file}")
    return run_day_pool(parent=arguments.parent, journal=journal)


def run_night(*, arguments: argparse.Namespace) -> int:
    """Entry point for ``night-pool``: every instance's night, in sequence."""
    if refuse_when_disabled():
        return EXIT_CODE_PROTOCOL_FAILURE
    journal = NightJournal(log_file=resolve_pool_log_file_path())
    print(f"Verbose trace: {journal.log_file}")
    return run_night_pool(parent=arguments.parent, journal=journal)


def register(subparsers: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    """Register the pool subcommands: ``day-pool`` and ``night-pool``."""
    for command, help_text, runner in (
        (
            DAY_POOL_COMMAND,
            "Run ONE day agent across the sibling instances (ADR-0015 once mode).",
            run,
        ),
        (
            NIGHT_POOL_COMMAND,
            "Run every sibling instance's night in sequence (auto-discovery only).",
            run_night,
        ),
    ):
        subparser = subparsers.add_parser(command, help=help_text, description=help_text)
        subparser.add_argument(
            "--parent",
            type=Path,
            default=REPOSITORY_ROOT.parent,
            help="The parent directory of the sibling instances (default: the checkout's parent).",
        )
        subparser.set_defaults(runner=runner)
