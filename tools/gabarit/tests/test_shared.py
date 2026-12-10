"""Tests of the shared driver plumbing (ADR-0001)."""

from typing import TYPE_CHECKING

import pytest

from gabarit._shared import parse_backing_issue_number, resolve_repository_root

if TYPE_CHECKING:
    from pathlib import Path


def test_the_root_is_the_nearest_enclosing_checkout(tmp_path: Path) -> None:
    """The root resolves from the invocation directory, not the package file."""
    checkout = tmp_path / "instance"
    working_directory = checkout / "tools" / "workdir"
    working_directory.mkdir(parents=True)
    (checkout / ".git").mkdir()
    assert resolve_repository_root(invocation_directory=working_directory) == checkout


def test_the_root_is_the_invocation_directory_outside_any_checkout(tmp_path: Path) -> None:
    """Without an enclosing .git the invocation directory is the root."""
    assert resolve_repository_root(invocation_directory=tmp_path) == tmp_path


def test_the_root_defaults_to_the_current_working_directory(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """No argument: the invocation directory is the process cwd."""
    monkeypatch.chdir(tmp_path)
    assert resolve_repository_root() == tmp_path.resolve()


def test_the_invocation_directory_is_keyword_only(tmp_path: Path) -> None:
    """A positional call is a TypeError; the keyword-only rule is pinned."""
    with pytest.raises(TypeError):
        resolve_repository_root(tmp_path)  # type: ignore[call-arg]


def test_parse_backing_issue_number_reads_feat_and_fix_branches() -> None:
    """feat/N and fix/N both yield the backing issue number."""
    assert parse_backing_issue_number(head_ref="feat/167-slot-memory") == 167
    assert parse_backing_issue_number(head_ref="fix/123") == 123


def test_parse_backing_issue_number_tolerates_a_descriptive_suffix() -> None:
    """feat/12-canonical-hash yields 12 - the number alone decides."""
    assert parse_backing_issue_number(head_ref="feat/12-canonical-hash") == 12


def test_parse_backing_issue_number_refuses_other_shapes() -> None:
    """A non-branch ref or a non-string input yields None."""
    assert parse_backing_issue_number(head_ref="daily") is None
    assert parse_backing_issue_number(head_ref="feat/abc") is None
    assert parse_backing_issue_number(head_ref=None) is None
    assert parse_backing_issue_number(head_ref=167) is None
