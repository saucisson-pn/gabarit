"""Tests for the incremental review walk (gabarit/review.py, issue #139).

The incremental walk is the flag-gated mode of ADR-0021 (draft):
checkpoint by SHA, resume the prefix, stop at the first commit with
any finding, cap the fix cycles per slot. The default walk stays
byte-for-byte the previous behavior - tested here only at the seam
where the two modes meet.
"""

import argparse
import subprocess
from typing import TYPE_CHECKING

import pytest

from gabarit import review, session
from gabarit._shared import EXIT_CODE_CRITERIA_UNMET, EXIT_CODE_PROTOCOL_FAILURE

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
    )


def _faulty_review(sha: str, subject: str = "feat: one idea") -> review.CommitReview:
    """One commit review carrying a single finding."""
    finding = session.ReviewFinding(
        file="gabarit/review.py",
        line=10,
        rule="D7",
        evidence="A trailing blank line.",
    )
    return review.CommitReview(
        sha=sha,
        subject=subject,
        findings=[finding],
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


def test_checkpoint_store_names_and_removes_a_store_with_a_moved_base(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A moved base: the stale store is named in a warning and removed (issue #159)."""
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
    assert not path.exists()
    assert "stale" in capsys.readouterr().out


def test_checkpoint_store_names_and_removes_a_fully_rewritten_walk(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A force-push that rewrites every commit: the store is named and removed (issue #159)."""
    path = _store_path(tmp_path)
    review.save_checkpoint_store(
        path=path,
        pull_request_number=PULL_REQUEST_NUMBER,
        walk_base_sha=WALK_BASE_SHA,
        commit_reviews=[_clean_review("1" * 40), _clean_review("2" * 40)],
        fix_cycles={},
    )
    prefix, _fix_cycles = review.load_checkpoint_store(
        path=path,
        pull_request_number=PULL_REQUEST_NUMBER,
        walk_base_sha=WALK_BASE_SHA,
        commit_shas=["9" * 40, "8" * 40],
    )
    assert prefix == []
    assert not path.exists()
    assert "stale" in capsys.readouterr().out


def test_checkpoint_store_names_and_removes_a_store_of_another_pull_request(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A store from another pull request is named and removed (issue #159)."""
    path = _store_path(tmp_path)
    review.save_checkpoint_store(
        path=path,
        pull_request_number=PULL_REQUEST_NUMBER,
        walk_base_sha=WALK_BASE_SHA,
        commit_reviews=[_clean_review("1" * 40)],
        fix_cycles={},
    )
    prefix, _fix_cycles = review.load_checkpoint_store(
        path=path,
        pull_request_number=42,
        walk_base_sha=WALK_BASE_SHA,
        commit_shas=["1" * 40],
    )
    assert prefix == []
    assert not path.exists()
    assert "stale" in capsys.readouterr().out


def test_checkpoint_store_names_and_removes_an_unreadable_store(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A damaged store is named and removed, never guessed through (issue #159)."""
    path = _store_path(tmp_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("not json at all", encoding="utf-8")
    prefix, _fix_cycles = review.load_checkpoint_store(
        path=path,
        pull_request_number=PULL_REQUEST_NUMBER,
        walk_base_sha=WALK_BASE_SHA,
        commit_shas=["1" * 40],
    )
    assert prefix == []
    assert not path.exists()
    assert "stale" in capsys.readouterr().out


def test_checkpoint_store_keeps_the_file_while_a_prefix_still_matches(
    tmp_path: Path,
) -> None:
    """A rewritten suffix keeps the file: the matching prefix is still re-used (issue #159)."""
    path = _store_path(tmp_path)
    review.save_checkpoint_store(
        path=path,
        pull_request_number=PULL_REQUEST_NUMBER,
        walk_base_sha=WALK_BASE_SHA,
        commit_reviews=[_clean_review("1" * 40), _clean_review("2" * 40)],
        fix_cycles={},
    )
    prefix, _fix_cycles = review.load_checkpoint_store(
        path=path,
        pull_request_number=PULL_REQUEST_NUMBER,
        walk_base_sha=WALK_BASE_SHA,
        commit_shas=["1" * 40, "9" * 40],
    )
    assert [entry.sha for entry in prefix] == ["1" * 40]
    assert path.exists()


def test_resolve_fix_cycle_counts_the_slot_and_flags_the_cap() -> None:
    """Three recorded stops cap the slot; the fourth demands a strategy change."""
    first_cycle, first_capped = review.resolve_fix_cycle(
        fix_cycles={},
        parent_sha=WALK_BASE_SHA,
        maximum_fix_cycles=3,
    )
    second_cycle, second_capped = review.resolve_fix_cycle(
        fix_cycles={WALK_BASE_SHA: 1},
        parent_sha=WALK_BASE_SHA,
        maximum_fix_cycles=3,
    )
    third_cycle, third_capped = review.resolve_fix_cycle(
        fix_cycles={WALK_BASE_SHA: 2},
        parent_sha=WALK_BASE_SHA,
        maximum_fix_cycles=3,
    )
    fourth_cycle, fourth_capped = review.resolve_fix_cycle(
        fix_cycles={WALK_BASE_SHA: 3},
        parent_sha=WALK_BASE_SHA,
        maximum_fix_cycles=3,
    )
    assert (first_cycle, first_capped) == (1, False)
    assert (second_cycle, second_capped) == (2, False)
    assert (third_cycle, third_capped) == (3, False)
    assert (fourth_cycle, fourth_capped) == (4, True)


def test_render_progress_comment_posts_findings_without_gating_lines() -> None:
    """The stop comment carries the findings and none of the gate's lines."""
    comment = review.render_progress_comment(
        pull_request_number=PULL_REQUEST_NUMBER,
        commit_review=_faulty_review("2" * 40),
        commit_position=2,
        total_commits=5,
        fix_cycle=1,
        maximum_fix_cycles=3,
    )
    assert "stopped at commit 3 of 5" in comment
    assert "Fix cycle 1 of at most 3" in comment
    assert "push (force-with-lease)" in comment
    assert "A trailing blank line." in comment
    assert "## Reviewer agent report" not in comment
    assert "reviewed head:" not in comment
    assert "Reviewed walk:" not in comment
    assert "not a review report" in comment


def test_handle_stopped_walk_names_the_full_walk_in_the_comment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The stop comment's total is the walk's length, not the partial prefix."""
    posted: list[str] = []
    monkeypatch.setattr(
        review,
        "post_comment_body",
        lambda *, pull_request_number, comment_text: posted.append(comment_text),
    )
    outcome = review.CommitWalkOutcome(
        commit_reviews=[],
        walk=[review.CommitWalkEntry(sha="1" * 40, subject="s", message="m")],
        stopped_index=0,
        stopped_review=_faulty_review("1" * 40),
        refused_findings=[],
    )
    exit_code = review.handle_stopped_walk(
        outcome=outcome,
        checkpoint_path=None,
        pull_request_number=PULL_REQUEST_NUMBER,
        walk_base_sha=WALK_BASE_SHA,
        fix_cycles={},
        total_commits=4,
    )
    assert exit_code == EXIT_CODE_CRITERIA_UNMET
    assert len(posted) == 1
    assert "stopped at commit 1 of 4" in posted[0]


def test_render_fix_cycle_cap_comment_demands_a_strategy_change() -> None:
    """The cap comment names the slot, the cycle, the strategy change."""
    comment = review.render_fix_cycle_cap_comment(
        pull_request_number=PULL_REQUEST_NUMBER,
        commit_review=_faulty_review("2" * 40),
        commit_position=1,
        fix_cycle=4,
        maximum_fix_cycles=3,
    )
    assert "after 3 fix cycles" in comment
    assert "commit slot 2" in comment
    assert "(fix cycle 4)" in comment
    assert "Rewrite the commit differently" in comment
    assert "needs-human" not in comment
    assert "A trailing blank line." in comment
    assert "## Reviewer agent report" not in comment


def _patch_walk_edges(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    *,
    faulty_positions: set[int],
) -> list[str]:
    """Patch the walk's edges; return the log of the session calls made."""
    calls: list[str] = []
    monkeypatch.setattr(review, "RULES_DOCUMENT_PATH", _write_component(tmp_path, "rules.md", "R"))
    monkeypatch.setattr(
        review,
        "ENGINEERING_RULES_DOCUMENT_PATH",
        _write_component(tmp_path, "engineering-rules.md", "E"),
    )
    monkeypatch.setattr(review, "REVIEW_DIRECTORY", tmp_path / "review")
    monkeypatch.setattr(review, "commit_subject", lambda *, commit_sha: f"subject {commit_sha[:1]}")
    monkeypatch.setattr(review, "commit_message", lambda *, commit_sha: f"subject {commit_sha[:1]}")
    monkeypatch.setattr(review, "commit_diff", lambda *, commit_sha: f"diff {commit_sha[:1]}")
    monkeypatch.setattr(review, "commit_touched_paths", lambda *, commit_sha: ["gabarit/review.py"])

    def fake_session(*, model_name: str, bundle_path: Path, session_directory: Path) -> str:
        commit_number = bundle_path.name.removeprefix("commit-").removesuffix(".md")
        calls.append(commit_number)
        return f"answer-{commit_number}"

    monkeypatch.setattr(session, "run_reviewer_session", fake_session)

    def fake_evaluate(*, answer_text: str) -> list[session.ReviewFinding]:
        position = int(answer_text.removeprefix("answer-")) - 1
        if position in faulty_positions:
            return [
                session.ReviewFinding(
                    file="gabarit/review.py",
                    line=10,
                    rule="D7",
                    evidence="A trailing blank line.",
                )
            ]
        return []

    monkeypatch.setattr(session, "evaluate_answer", fake_evaluate)
    return calls


def test_walk_without_the_flag_completes_over_findings(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Flag off: a faulty commit does not stop the walk - the previous behavior."""
    calls = _patch_walk_edges(monkeypatch, tmp_path, faulty_positions={1})
    shas = ["1" * 40, "2" * 40, "3" * 40]
    outcome = review.run_commit_walk(
        goal_text="GOAL",
        commit_shas=shas,
        decisions=[],
        reviewer_model="large",
        sessions_root=tmp_path / "sessions",
    )
    assert calls == ["01", "02", "03"]
    assert outcome.stopped_index is None
    assert outcome.stopped_review is None
    assert [entry.sha for entry in outcome.commit_reviews] == shas
    assert outcome.commit_reviews[1].findings


def test_incremental_walk_stops_at_the_first_commit_with_any_finding(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Flag on: the walk stops at the first faulty commit, un-checkpointed."""
    calls = _patch_walk_edges(monkeypatch, tmp_path, faulty_positions={1})
    checkpoint_path = _store_path(tmp_path)
    outcome = review.run_commit_walk(
        goal_text="GOAL",
        commit_shas=["1" * 40, "2" * 40, "3" * 40],
        decisions=[],
        reviewer_model="large",
        sessions_root=tmp_path / "sessions",
        incremental=True,
        incremental_state=review.IncrementalWalkState(
            checkpoint_path=checkpoint_path,
            pull_request_number=PULL_REQUEST_NUMBER,
            walk_base_sha=WALK_BASE_SHA,
            fix_cycles={},
        ),
    )
    assert calls == ["01", "02"]
    assert outcome.stopped_index == 1
    assert outcome.stopped_review is not None
    assert outcome.stopped_review.sha == "2" * 40
    assert outcome.stopped_review.findings
    assert [entry.sha for entry in outcome.commit_reviews] == ["1" * 40]
    prefix, fix_cycles = review.load_checkpoint_store(
        path=checkpoint_path,
        pull_request_number=PULL_REQUEST_NUMBER,
        walk_base_sha=WALK_BASE_SHA,
        commit_shas=["1" * 40, "2" * 40, "3" * 40],
    )
    assert [entry.sha for entry in prefix] == ["1" * 40]
    assert fix_cycles == {}


def test_incremental_walk_checkpoints_every_clean_commit(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Flag on: a clean walk persists the whole prefix by SHA."""
    _patch_walk_edges(monkeypatch, tmp_path, faulty_positions=set())
    checkpoint_path = _store_path(tmp_path)
    shas = ["1" * 40, "2" * 40, "3" * 40]
    outcome = review.run_commit_walk(
        goal_text="GOAL",
        commit_shas=shas,
        decisions=[],
        reviewer_model="large",
        sessions_root=tmp_path / "sessions",
        incremental=True,
        incremental_state=review.IncrementalWalkState(
            checkpoint_path=checkpoint_path,
            pull_request_number=PULL_REQUEST_NUMBER,
            walk_base_sha=WALK_BASE_SHA,
            fix_cycles={},
        ),
    )
    assert outcome.stopped_index is None
    prefix, fix_cycles = review.load_checkpoint_store(
        path=checkpoint_path,
        pull_request_number=PULL_REQUEST_NUMBER,
        walk_base_sha=WALK_BASE_SHA,
        commit_shas=shas,
    )
    assert [entry.sha for entry in prefix] == shas
    assert fix_cycles == {}


def test_incremental_walk_resumes_the_checkpointed_prefix(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Flag on: the checkpointed prefix runs no session - only the suffix is paid."""
    calls = _patch_walk_edges(monkeypatch, tmp_path, faulty_positions=set())
    shas = ["1" * 40, "2" * 40, "3" * 40]
    outcome = review.run_commit_walk(
        goal_text="GOAL",
        commit_shas=shas,
        decisions=[],
        reviewer_model="large",
        sessions_root=tmp_path / "sessions",
        incremental=True,
        incremental_state=review.IncrementalWalkState(
            checkpoint_path=_store_path(tmp_path),
            pull_request_number=PULL_REQUEST_NUMBER,
            walk_base_sha=WALK_BASE_SHA,
            fix_cycles={},
            resume_reviews=[_clean_review("1" * 40), _clean_review("2" * 40)],
        ),
    )
    assert calls == ["03"]
    assert [entry.sha for entry in outcome.commit_reviews] == shas
    assert all(not entry.findings for entry in outcome.commit_reviews)


def test_incremental_walk_re_pays_a_slot_whose_cached_sha_does_not_match(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The resume is SHA-verified at the point of use: a stale cache re-pays (issue #159)."""
    calls = _patch_walk_edges(monkeypatch, tmp_path, faulty_positions=set())
    shas = ["1" * 40, "2" * 40]
    outcome = review.run_commit_walk(
        goal_text="GOAL",
        commit_shas=shas,
        decisions=[],
        reviewer_model="large",
        sessions_root=tmp_path / "sessions",
        incremental=True,
        incremental_state=review.IncrementalWalkState(
            checkpoint_path=_store_path(tmp_path),
            pull_request_number=PULL_REQUEST_NUMBER,
            walk_base_sha=WALK_BASE_SHA,
            fix_cycles={},
            resume_reviews=[_clean_review("0" * 40)],
        ),
    )
    assert calls == ["01", "02"]
    assert [entry.sha for entry in outcome.commit_reviews] == shas
    assert "stale" in capsys.readouterr().out


def test_the_fix_cycle_cap_keeps_three_without_the_variable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """No variable: the cap stays the default three (issue #154)."""
    monkeypatch.delenv(review.FIX_CYCLE_CAP_VARIABLE, raising=False)
    resolved = review.resolve_maximum_fix_cycles()
    assert resolved == review.DEFAULT_MAXIMUM_FIX_CYCLES == 3


def test_the_fix_cycle_cap_treats_an_empty_value_as_absent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An empty variable keeps the default three, like an absent one (issue #154)."""
    monkeypatch.setenv(review.FIX_CYCLE_CAP_VARIABLE, "")
    assert review.resolve_maximum_fix_cycles() == review.DEFAULT_MAXIMUM_FIX_CYCLES == 3


def test_the_fix_cycle_cap_reads_an_explicit_value(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An explicit integer overrides the default for this run (issue #154)."""
    monkeypatch.setenv(review.FIX_CYCLE_CAP_VARIABLE, "7")
    assert review.resolve_maximum_fix_cycles() == 7


def test_the_fix_cycle_cap_fails_closed_on_an_invalid_value(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Junk in the variable fails closed: exit 2, never a silent clamp (issue #154)."""
    monkeypatch.setenv(review.FIX_CYCLE_CAP_VARIABLE, "many")
    with pytest.raises(SystemExit) as excinfo:
        review.resolve_maximum_fix_cycles()
    assert excinfo.value.code == EXIT_CODE_PROTOCOL_FAILURE


def test_the_registry_round_trips_progress_and_cap_comments() -> None:
    """The driver parses back exactly what it renders: its own registry."""
    faulty = _faulty_review("2" * 40)
    comments: list[dict[str, object]] = [
        {"body": "## Reviewer agent report\n\nNot a stop comment."},
        {
            "body": review.render_progress_comment(
                pull_request_number=PULL_REQUEST_NUMBER,
                commit_review=faulty,
                commit_position=2,
                total_commits=5,
                fix_cycle=1,
                maximum_fix_cycles=3,
            )
        },
        {
            "body": review.render_fix_cycle_cap_comment(
                pull_request_number=PULL_REQUEST_NUMBER,
                commit_review=faulty,
                commit_position=2,
                fix_cycle=4,
                maximum_fix_cycles=3,
            )
        },
    ]
    records = review.extract_slot_reviews(comments=comments, slot_position=2)
    assert [record.fix_cycle for record in records] == [1, 4]
    for record in records:
        assert record.short_sha == faulty.sha[: review.SHORT_SHA_LENGTH]
        assert len(record.findings) == 1
        assert record.findings[0].file == "gabarit/review.py"
        assert record.findings[0].line == 10
        assert record.findings[0].rule == "D7"
        assert record.findings[0].evidence == "A trailing blank line."
    assert review.extract_slot_reviews(comments=comments, slot_position=0) == []
    assert review.extract_slot_reviews(comments=[], slot_position=2) == []


def test_the_registry_unescapes_pipe_cells() -> None:
    """A rendered pipe in a cell parses back as the pipe it escapes."""
    commit_review = review.CommitReview(
        sha="2" * 40,
        subject="feat: one idea",
        findings=[
            session.ReviewFinding(
                file="gabarit/review.py",
                line=10,
                rule="D7",
                evidence="a | b.",
            )
        ],
    )
    comment: dict[str, object] = {
        "body": review.render_progress_comment(
            pull_request_number=PULL_REQUEST_NUMBER,
            commit_review=commit_review,
            commit_position=0,
            total_commits=1,
            fix_cycle=1,
            maximum_fix_cycles=3,
        )
    }
    records = review.extract_slot_reviews(comments=[comment], slot_position=0)
    assert len(records) == 1
    assert records[0].findings[0].evidence == "a | b."


def test_render_slot_memory_freezes_the_records_verbatim() -> None:
    """The memory section quotes the records and instructs the reviewer."""
    faulty = _faulty_review("2" * 40)
    record = review.parse_slot_stop_comment(
        comment_body=review.render_progress_comment(
            pull_request_number=PULL_REQUEST_NUMBER,
            commit_review=faulty,
            commit_position=0,
            total_commits=1,
            fix_cycle=1,
            maximum_fix_cycles=3,
        ),
        slot_position=0,
    )
    assert record is not None
    memory = review.render_slot_memory(slot_records=[record])
    assert memory is not None
    assert f"## {review.MEMORY_SECTION_TITLE}" in memory
    assert "Fix cycle 1" in memory
    assert "- `gabarit/review.py:10` - `D7` - A trailing blank line." in memory
    assert "Judge the current attempt on the diff under review" in memory
    assert review.render_slot_memory(slot_records=[]) is None


def test_the_walk_feeds_the_slot_memory_into_the_bundle(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A slot with registry history reviews with its memory in the bundle."""
    _patch_walk_edges(monkeypatch, tmp_path, faulty_positions=set())
    bundles: list[str] = []

    def capture_session(*, model_name: str, bundle_path: Path, session_directory: Path) -> str:
        bundles.append(bundle_path.read_text(encoding="utf-8"))
        return "answer-01"

    monkeypatch.setattr(session, "run_reviewer_session", capture_session)
    stop_comment: dict[str, object] = {
        "body": review.render_progress_comment(
            pull_request_number=PULL_REQUEST_NUMBER,
            commit_review=_faulty_review("9" * 40),
            commit_position=0,
            total_commits=1,
            fix_cycle=1,
            maximum_fix_cycles=3,
        )
    }
    outcome = review.run_commit_walk(
        goal_text="GOAL",
        commit_shas=["1" * 40],
        decisions=[],
        reviewer_model="large",
        sessions_root=tmp_path / "sessions",
        registry_comments=[stop_comment],
    )
    assert outcome.stopped_index is None
    assert len(bundles) == 1
    assert f"## {review.MEMORY_SECTION_TITLE}" in bundles[0]
    assert "Fix cycle 1" in bundles[0]


def test_the_walk_refuses_a_finding_that_cites_no_rule(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A ruleless finding is refused by the closure and never gates (ADR-0026)."""
    _patch_walk_edges(monkeypatch, tmp_path, faulty_positions=set())
    monkeypatch.setattr(
        session,
        "evaluate_answer",
        lambda *, answer_text: [
            session.ReviewFinding(
                file="gabarit/review.py",
                line=10,
                rule="",
                evidence="Something felt wrong.",
            )
        ],
    )
    outcome = review.run_commit_walk(
        goal_text="GOAL",
        commit_shas=["1" * 40, "2" * 40],
        decisions=[],
        reviewer_model="large",
        sessions_root=tmp_path / "sessions",
    )
    assert outcome.stopped_index is None
    assert all(not entry.findings for entry in outcome.commit_reviews)
    assert len(outcome.refused_findings) == 2


def test_fetch_registry_comments_fails_open_on_a_gh_failure(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A gh failure warns and returns an empty registry - never aborts (issue #167)."""

    def failing_gh(*, arguments: object) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(args=["gh"], returncode=1, stdout="", stderr="boom")

    monkeypatch.setattr(review, "try_gh", failing_gh)
    registry = review.fetch_registry_comments(
        repository_slug="saucisson-pn/gabarit", pull_request_number=41
    )
    assert registry == []
    assert "proceeds without slot memory" in capsys.readouterr().err


def test_fetch_registry_comments_parses_the_registry_payload(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A JSON list of comment objects loads as-is; junk loads as empty."""

    def ok_gh(*, arguments: object) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(
            args=["gh"], returncode=0, stdout='[{"body": "stop"}]', stderr=""
        )

    monkeypatch.setattr(review, "try_gh", ok_gh)
    registry = review.fetch_registry_comments(
        repository_slug="saucisson-pn/gabarit", pull_request_number=41
    )
    assert registry == [{"body": "stop"}]

    def junk_gh(*, arguments: object) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(
            args=["gh"], returncode=0, stdout='{"not": "a list"}', stderr=""
        )

    monkeypatch.setattr(review, "try_gh", junk_gh)
    assert (
        review.fetch_registry_comments(
            repository_slug="saucisson-pn/gabarit", pull_request_number=41
        )
        == []
    )


def test_fetch_registry_comments_fails_open_on_malformed_json(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Malformed registry JSON warns and returns empty - never aborts (issue #167)."""

    def malformed_gh(*, arguments: object) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(
            args=["gh"], returncode=0, stdout='{"broken": ', stderr=""
        )

    monkeypatch.setattr(review, "try_gh", malformed_gh)
    registry = review.fetch_registry_comments(
        repository_slug="saucisson-pn/gabarit", pull_request_number=41
    )
    assert registry == []
    assert "proceeds without slot memory" in capsys.readouterr().err


def test_run_review_fetches_the_registry_only_in_incremental_mode(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The registry fetch is gated on the incremental flag (issue #167)."""

    fetches: list[int] = []
    head = "a" * 40
    monkeypatch.setattr(review, "resolve_repository_slug", lambda: "saucisson-pn/gabarit")
    monkeypatch.setattr(
        review,
        "fetch_pull_request",
        lambda *, repository_slug, pull_request_number: {
            "head": {"sha": head},
            "base": {"ref": "daily"},
            "title": "GOAL",
            "body": "cites `missing-file.py` so the goal blocks early",
        },
    )
    monkeypatch.setattr(
        review,
        "fetch_check_runs",
        lambda **kw: [{"name": "gate", "status": "completed", "conclusion": "success"}],
    )
    monkeypatch.setattr(
        review,
        "run_git",
        lambda *, arguments: (
            head
            if arguments[:2] == ["rev-parse", "HEAD"]
            else ""
            if arguments[:2] == ["status", "--porcelain"]
            else "docs/rules.md\n"
            if arguments[:1] == ["ls-files"]
            else f"{head}\n"
            if arguments[:1] == ["rev-list"]
            else "b" * 40
        ),
    )
    monkeypatch.setattr(review, "REVIEW_DIRECTORY", tmp_path / "review")
    monkeypatch.setattr(review, "resolve_reviewer_model", lambda **kw: ("large", "core"))

    def _fake_fetch(**kw: object) -> list[object]:
        fetches.append(1)
        return []

    monkeypatch.setattr(review, "fetch_registry_comments", _fake_fetch)
    monkeypatch.setattr(review, "post_comment_body", lambda **kw: None)
    monkeypatch.setattr(review, "collect_decisions", lambda: [])
    monkeypatch.setattr(
        session,
        "run_reviewer_session",
        lambda **kw: '{"findings": []}',
    )
    monkeypatch.setattr(
        session,
        "run_composition_session",
        lambda **kw: '{"findings": [], "supersessions": []}',
    )
    arguments = argparse.Namespace(pr_number=41)

    monkeypatch.setenv(review.INCREMENTAL_REVIEW_VARIABLE, "1")
    assert review.run_review(arguments=arguments) == EXIT_CODE_CRITERIA_UNMET
    assert fetches == [1]

    monkeypatch.delenv(review.INCREMENTAL_REVIEW_VARIABLE, raising=False)
    assert review.run_review(arguments=arguments) == EXIT_CODE_CRITERIA_UNMET
    assert fetches == [1]
