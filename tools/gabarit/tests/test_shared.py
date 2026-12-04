"""Tests of the shared driver plumbing (ADR-0001)."""

from typing import TYPE_CHECKING

from gabarit._shared import resolve_repository_root

if TYPE_CHECKING:
    from pathlib import Path


def test_the_root_is_the_nearest_enclosing_checkout(tmp_path: Path) -> None:
    """The root resolves from the invocation directory, not the package file."""
    checkout = tmp_path / "instance"
    working_directory = checkout / "tools" / "workdir"
    working_directory.mkdir(parents=True)
    (checkout / ".git").mkdir()
    assert resolve_repository_root(working_directory) == checkout


def test_the_root_is_the_invocation_directory_outside_any_checkout(tmp_path: Path) -> None:
    """Without an enclosing .git the invocation directory is the root."""
    assert resolve_repository_root(tmp_path) == tmp_path
