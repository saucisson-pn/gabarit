"""Tests for the incremental review walk (gabarit/review.py, issue #139).

The incremental walk is the flag-gated mode of ADR-0021 (draft):
checkpoint by SHA, resume the prefix, stop at the first commit with
any finding, cap the fix cycles per slot. The default walk stays
byte-for-byte the previous behavior - tested here only at the seam
where the two modes meet.
"""

from typing import TYPE_CHECKING

import pytest

from gabarit import review, session

if TYPE_CHECKING:
    from pathlib import Path

WALK_BASE_SHA = "b" * 40
PULL_REQUEST_NUMBER = 41


def _write_component(directory: Path, name: str, content: str) -> Path:
    """Write one bundle component file into the temporary directory."""
    component_path = directory / name
    component_path.write_text(content, encoding="utf-8")
    return component_path


def _clean_review(sha: str, subject: str = "feat: one idea") -> review.CommitReview:
    """One clean commit review, as the walk checkpoints them."""
    return review.CommitReview(
        sha=sha,
        subject=subject,
        findings=[],
        counts=session.count_by_severity(findings=[]),
    )


def _faulty_review(sha: str, subject: str = "feat: one idea") -> review.CommitReview:
    """One commit review carrying a single TO-FIX finding."""
    finding = session.ReviewFinding(
        severity=session.FindingSeverity.TO_FIX,
        file="gabarit/review.py",
        line=10,
        rule="D7",
        evidence="A trailing blank line.",
    )
    return review.CommitReview(
        sha=sha,
        subject=subject,
        findings=[finding],
        counts=session.count_by_severity(findings=[finding]),
    )


def _store_path(tmp_path: Path) -> Path:
    """One checkpoint store path under a temporary review directory."""
    return tmp_path / "checkpoints" / "pr-41.json"


def test_checkpoint_store_round_trips_the_prefix_and_cycles(tmp_path: Path) -> None:
    """A saved store loads back with its reviews and its fix-cycle counts."""
    path = _store_path(tmp_path)
    commit_reviews = [_clean_review("1" * 40), _clean_review("2" * 40, "feat: two")]
    review.save_checkpoint_store(
        path=path,
        pull_request_number=PULL_REQUEST_NUMBER,
        walk_base_sha=WALK_BASE_SHA,
        commit_reviews=commit_reviews,
        fix_cycles={WALK_BASE_SHA: 2},
    )
    prefix, fix_cycles = review.load_checkpoint_store(
        path=path,
        pull_request_number=PULL_REQUEST_NUMBER,
        walk_base_sha=WALK_BASE_SHA,
        commit_shas=["1" * 40, "2" * 40, "3" * 40],
    )
    assert [(entry.sha, entry.subject) for entry in prefix] == [
        ("1" * 40, "feat: one idea"),
        ("2" * 40, "feat: two"),
    ]
    assert all(not entry.findings for entry in prefix)
    assert fix_cycles == {WALK_BASE_SHA: 2}


def test_checkpoint_store_starts_over_on_a_moved_base(tmp_path: Path) -> None:
    """A moved base drops the store whole - positions are a different world."""
    path = _store_path(tmp_path)
    review.save_checkpoint_store(
        path=path,
        pull_request_number=PULL_REQUEST_NUMBER,
        walk_base_sha=WALK_BASE_SHA,
        commit_reviews=[_clean_review("1" * 40)],
        fix_cycles={},
    )
    prefix, fix_cycles = review.load_checkpoint_store(
        path=path,
        pull_request_number=PULL_REQUEST_NUMBER,
        walk_base_sha="c" * 40,
        commit_shas=["1" * 40],
    )
    assert prefix == []
    assert fix_cycles == {}


def test_checkpoint_store_starts_over_on_another_pull_request(tmp_path: Path) -> None:
    """A store belongs to its pull request; nothing else reads as a prefix."""
    path = _store_path(tmp_path)
    review.save_checkpoint_store(
        path=path,
        pull_request_number=PULL_REQUEST_NUMBER,
        walk_base_sha=WALK_BASE_SHA,
        commit_reviews=[_clean_review("1" * 40)],
        fix_cycles={},
    )
    prefix, fix_cycles = review.load_checkpoint_store(
        path=path,
        pull_request_number=42,
        walk_base_sha=WALK_BASE_SHA,
        commit_shas=["1" * 40],
    )
    assert prefix == []
    assert fix_cycles == {}


def test_checkpoint_store_keeps_the_longest_matching_prefix(tmp_path: Path) -> None:
    """A rewritten suffix keeps the matching ancestors; the cycles do not survive."""
    path = _store_path(tmp_path)
    review.save_checkpoint_store(
        path=path,
        pull_request_number=PULL_REQUEST_NUMBER,
        walk_base_sha=WALK_BASE_SHA,
        commit_reviews=[
            _clean_review("1" * 40),
            _clean_review("2" * 40),
            _clean_review("3" * 40),
        ],
        fix_cycles={"2" * 40: 1},
    )
    prefix, fix_cycles = review.load_checkpoint_store(
        path=path,
        pull_request_number=PULL_REQUEST_NUMBER,
        walk_base_sha=WALK_BASE_SHA,
        commit_shas=["1" * 40, "2" * 40, "9" * 40, "8" * 40],
    )
    assert [entry.sha for entry in prefix] == ["1" * 40, "2" * 40]
    assert fix_cycles == {}


def test_checkpoint_store_starts_over_on_an_unreadable_file(tmp_path: Path) -> None:
    """A damaged store is dropped, never guessed through."""
    path = _store_path(tmp_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("not json at all", encoding="utf-8")
    prefix, fix_cycles = review.load_checkpoint_store(
        path=path,
        pull_request_number=PULL_REQUEST_NUMBER,
        walk_base_sha=WALK_BASE_SHA,
        commit_shas=["1" * 40],
    )
    assert prefix == []
    assert fix_cycles == {}


def test_checkpoint_store_ends_the_prefix_at_an_entry_with_findings(tmp_path: Path) -> None:
    """The stored prefix is clean by construction; a finding ends it."""
    path = _store_path(tmp_path)
    review.save_checkpoint_store(
        path=path,
        pull_request_number=PULL_REQUEST_NUMBER,
        walk_base_sha=WALK_BASE_SHA,
        commit_reviews=[_clean_review("1" * 40), _faulty_review("2" * 40)],
        fix_cycles={},
    )
    prefix, _fix_cycles = review.load_checkpoint_store(
        path=path,
        pull_request_number=PULL_REQUEST_NUMBER,
        walk_base_sha=WALK_BASE_SHA,
        commit_shas=["1" * 40, "2" * 40],
    )
    assert [entry.sha for entry in prefix] == ["1" * 40]
