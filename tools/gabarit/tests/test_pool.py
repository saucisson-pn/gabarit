"""Tests for the instance pool gabarit/pool.py (composition over the day loop)."""

from __future__ import annotations

import argparse
import subprocess
import time
from datetime import datetime
from typing import TYPE_CHECKING

from gabarit import pool
from gabarit._shared import EXIT_CODE_PROTOCOL_FAILURE, EXIT_CODE_SUCCESS
from gabarit.night import NightJournal

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

    import pytest

INSTANCE_MAKEFILE = "day:\n\techo day\n\nnight:\n\techo night\n"
PLAIN_MAKEFILE = "help:\n\techo help\n"


def make_instance(parent: Path, name: str, *, makefile: str = INSTANCE_MAKEFILE) -> Path:
    """Create one sibling directory under the parent, with the given Makefile."""
    instance = parent / name
    instance.mkdir()
    (instance / "Makefile").write_text(makefile, encoding="utf-8")
    return instance


def test_discovery_lists_only_directories_with_both_targets(tmp_path: Path) -> None:
    """A subdirectory counts when its Makefile exposes the day and night targets."""
    make_instance(tmp_path, "alpha")
    make_instance(tmp_path, "beta")
    make_instance(tmp_path, "partial", makefile="day:\n\techo day\n")
    make_instance(tmp_path, "plain", makefile=PLAIN_MAKEFILE)
    (tmp_path / "empty").mkdir()
    (tmp_path / "notes.txt").write_text("not a directory", encoding="utf-8")
    discovered = pool.discover_pool_repositories(parent=tmp_path)
    assert [repository.name for repository in discovered] == ["alpha", "beta"]


def test_rotation_defaults_to_discovery_when_unset(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No POOL_ROTATION means discovery."""
    monkeypatch.delenv(pool.POOL_ROTATION_VARIABLE, raising=False)
    make_instance(tmp_path, "alpha")
    repositories = pool.resolve_pool_repositories(parent=tmp_path)
    assert repositories is not None
    assert [repository.name for repository in repositories] == ["alpha"]


def test_rotation_override_wins_and_keeps_its_order(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """POOL_ROTATION lists exactly the instances to visit, in the given order."""
    make_instance(tmp_path, "alpha")
    make_instance(tmp_path, "beta")
    monkeypatch.setenv(pool.POOL_ROTATION_VARIABLE, "beta, alpha")
    repositories = pool.resolve_pool_repositories(parent=tmp_path)
    assert repositories is not None
    assert [repository.name for repository in repositories] == ["beta", "alpha"]


def test_rotation_fails_closed_on_a_non_instance(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A name that is not an instance aborts the pool instead of shrinking it."""
    make_instance(tmp_path, "alpha")
    make_instance(tmp_path, "partial", makefile=PLAIN_MAKEFILE)
    for rotation in ("ghost", "partial", "alpha,ghost"):
        monkeypatch.setenv(pool.POOL_ROTATION_VARIABLE, rotation)
        assert pool.resolve_pool_repositories(parent=tmp_path) is None


def test_run_make_target_invokes_make_in_the_instance(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`make <target>` runs in the instance, environment passthrough plus override."""
    recorded_commands: list[list[str]] = []
    recorded_cwds: list[Path] = []
    recorded_envs: list[dict[str, str]] = []

    class _FakeCompletedProcess:
        returncode: int

        def __init__(self, *, returncode: int) -> None:
            self.returncode = returncode

    def fake_run(
        command: Sequence[str],
        *,
        cwd: Path,
        env: dict[str, str],
        check: bool,
    ) -> _FakeCompletedProcess:
        del check  # The pool never asks make to raise on failure.
        recorded_commands.append(list(command))
        recorded_cwds.append(cwd)
        recorded_envs.append(env)
        return _FakeCompletedProcess(returncode=0)

    monkeypatch.setattr(subprocess, "run", fake_run)
    monkeypatch.setenv("POOL_TEST_MARKER", "present")
    instance = make_instance(tmp_path, "alpha")
    exit_code = pool.run_make_target(
        repository=instance,
        target="day",
        environment={"DAY_ONCE": "1"},
    )
    assert exit_code == 0
    assert recorded_commands == [["make", "day"]]
    assert recorded_cwds == [instance]
    assert recorded_envs[0]["DAY_ONCE"] == "1"
    assert recorded_envs[0]["POOL_TEST_MARKER"] == "present"


def test_day_pool_composes_the_once_mode_contract(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Each pass runs `make day` per instance with DAY_ONCE and the shared waterline."""
    make_instance(tmp_path, "alpha")
    make_instance(tmp_path, "beta")
    monkeypatch.delenv(pool.POOL_ROTATION_VARIABLE, raising=False)
    recorded: list[dict[str, str]] = []

    def fake_run_make_target(*, repository: Path, target: str, environment: dict[str, str]) -> int:
        del target
        recorded.append(environment)
        return 1  # Idle everywhere: the pool must sleep, then be interruptible.

    monkeypatch.setattr(pool, "run_make_target", fake_run_make_target)

    def fake_sleep(*_arguments: object, **_keywords: object) -> None:
        raise KeyboardInterrupt

    monkeypatch.setattr(time, "sleep", fake_sleep)
    journal = NightJournal(log_file=tmp_path / "pool.log")
    exit_code = pool.run_day_pool(parent=tmp_path, journal=journal)
    assert exit_code == EXIT_CODE_SUCCESS
    assert len(recorded) == 2
    for environment in recorded:
        assert environment["DAY_ONCE"] == "1"
        datetime.fromisoformat(environment["DAY_WATERLINE"])
    assert recorded[0]["DAY_WATERLINE"] == recorded[1]["DAY_WATERLINE"]


def test_day_pool_counts_worked_references_per_instance(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An exit 0 pass is one worked reference; the pool keeps rotating after it."""
    make_instance(tmp_path, "alpha")
    monkeypatch.delenv(pool.POOL_ROTATION_VARIABLE, raising=False)
    return_codes = [0, 1]

    def fake_run_make_target(*, repository: Path, target: str, environment: dict[str, str]) -> int:
        del repository, target, environment
        return return_codes.pop(0)

    monkeypatch.setattr(pool, "run_make_target", fake_run_make_target)

    def fake_sleep(*_arguments: object, **_keywords: object) -> None:
        raise KeyboardInterrupt

    monkeypatch.setattr(time, "sleep", fake_sleep)
    journal = NightJournal(log_file=tmp_path / "pool.log")
    exit_code = pool.run_day_pool(parent=tmp_path, journal=journal)
    assert exit_code == EXIT_CODE_SUCCESS
    assert return_codes == []
    log_text = (tmp_path / "pool.log").read_text(encoding="utf-8")
    assert "alpha: day pass worked one reference" in log_text


def test_pool_commands_refuse_when_the_flag_is_off(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADR-0020 draft ships behind GABARIT_POOL, default OFF (engineering-rules N1)."""
    monkeypatch.delenv(pool.POOL_VARIABLE, raising=False)

    def forbidden_rotation(**_kwargs: object) -> int:
        raise AssertionError("must refuse before rotating")

    monkeypatch.setattr(pool, "run_day_pool", forbidden_rotation)
    arguments = argparse.Namespace(parent=tmp_path)
    assert pool.run(arguments=arguments) == EXIT_CODE_PROTOCOL_FAILURE
    monkeypatch.setenv(pool.POOL_VARIABLE, "1")
    monkeypatch.setattr(pool, "run_day_pool", lambda **_kwargs: EXIT_CODE_SUCCESS)
    assert pool.run(arguments=arguments) == EXIT_CODE_SUCCESS


def test_day_pool_fails_closed_without_instances(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No instance under the parent means the pool never starts."""
    monkeypatch.delenv(pool.POOL_ROTATION_VARIABLE, raising=False)
    journal = NightJournal(log_file=tmp_path / "pool.log")
    assert pool.run_day_pool(parent=tmp_path, journal=journal) == EXIT_CODE_PROTOCOL_FAILURE


def test_night_pool_pins_auto_discovery_and_reports_failures(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """night-pool runs every instance once, ISSUES and MILESTONES pinned empty."""
    make_instance(tmp_path, "alpha")
    make_instance(tmp_path, "beta")
    monkeypatch.delenv(pool.POOL_ROTATION_VARIABLE, raising=False)
    recorded: list[tuple[str, dict[str, str]]] = []

    def fake_run_make_target(*, repository: Path, target: str, environment: dict[str, str]) -> int:
        del target
        recorded.append((repository.name, environment))
        return EXIT_CODE_SUCCESS if repository.name == "alpha" else EXIT_CODE_PROTOCOL_FAILURE

    monkeypatch.setattr(pool, "run_make_target", fake_run_make_target)
    journal = NightJournal(log_file=tmp_path / "pool.log")
    exit_code = pool.run_night_pool(parent=tmp_path, journal=journal)
    assert exit_code == EXIT_CODE_PROTOCOL_FAILURE
    assert [name for name, _environment in recorded] == ["alpha", "beta"]
    for _name, environment in recorded:
        assert environment == {"ISSUES": "", "MILESTONES": ""}
