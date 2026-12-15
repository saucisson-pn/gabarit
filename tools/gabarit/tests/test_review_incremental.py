"""Tests for the incremental review walk (gabarit/review.py, issue #139).

The incremental walk is the flag-gated mode of ADR-0021 (draft):
checkpoint by SHA, resume the prefix, stop at the first commit with
any finding, count the fix cycles per slot for the record. The
default walk stays
byte-for-byte the previous behavior - tested here only at the seam
where the two modes meet.
"""

from typing import TYPE_CHECKING

import pytest

from gabarit import review, session
from gabarit._shared import EXIT_CODE_CRITERIA_UNMET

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


def test_checkpoint_store_refuses_a_rewritten_suffix_behind_a_match(tmp_path: Path) -> None:
    """Decision 1: a matching head with a rewritten suffix is a refusal, not a partial re-use."""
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
    with pytest.raises(review.PrefixRewrittenError):
        review.load_checkpoint_store(
            path=path,
            pull_request_number=PULL_REQUEST_NUMBER,
            walk_base_sha=WALK_BASE_SHA,
            commit_shas=["1" * 40, "2" * 40, "9" * 40, "8" * 40],
        )
    assert path.is_file()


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


def test_checkpoint_store_refuses_a_fully_rewritten_walk(
    tmp_path: Path,
) -> None:
    """Decision 1: a rewritten prefix is refused, never dropped (was issue #159 drop)."""
    path = _store_path(tmp_path)
    review.save_checkpoint_store(
        path=path,
        pull_request_number=PULL_REQUEST_NUMBER,
        walk_base_sha=WALK_BASE_SHA,
        commit_reviews=[_clean_review("1" * 40), _clean_review("2" * 40)],
        fix_cycles={},
    )
    with pytest.raises(review.PrefixRewrittenError, match="validated prefix was rewritten"):
        review.load_checkpoint_store(
            path=path,
            pull_request_number=PULL_REQUEST_NUMBER,
            walk_base_sha=WALK_BASE_SHA,
            commit_shas=["9" * 40, "8" * 40],
        )
    assert path.is_file()  # the store is kept: the refusal names it, never deletes it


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


def test_checkpoint_store_refuses_a_partially_rewritten_prefix(
    tmp_path: Path,
) -> None:
    """Decision 1: even a matching head entry with a rewritten tail refuses."""
    path = _store_path(tmp_path)
    review.save_checkpoint_store(
        path=path,
        pull_request_number=PULL_REQUEST_NUMBER,
        walk_base_sha=WALK_BASE_SHA,
        commit_reviews=[_clean_review("1" * 40), _clean_review("2" * 40)],
        fix_cycles={},
    )
    with pytest.raises(review.PrefixRewrittenError):
        review.load_checkpoint_store(
            path=path,
            pull_request_number=PULL_REQUEST_NUMBER,
            walk_base_sha=WALK_BASE_SHA,
            commit_shas=["1" * 40, "9" * 40],
        )
    assert path.is_file()


def test_next_fix_cycle_counts_the_slot_and_never_caps() -> None:
    """The count follows the slot position and parks nothing (issue #185)."""
    assert review.next_fix_cycle(fix_cycles={}, parent_sha=WALK_BASE_SHA) == 1
    assert review.next_fix_cycle(fix_cycles={WALK_BASE_SHA: 1}, parent_sha=WALK_BASE_SHA) == 2
    assert review.next_fix_cycle(fix_cycles={WALK_BASE_SHA: 9}, parent_sha=WALK_BASE_SHA) == 10


def test_render_progress_comment_posts_findings_without_gating_lines() -> None:
    """The stop comment carries the findings and none of the gate's lines."""
    comment = review.render_progress_comment(
        pull_request_number=PULL_REQUEST_NUMBER,
        commit_reviews=[_faulty_review("2" * 40)],
        first_position=2,
        total_commits=5,
        fix_cycle=1,
    )
    assert "stopped at commit 3 of 5" in comment
    assert "Fix cycle 1 for this commit slot" in comment
    assert "of at most" not in comment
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


def test_the_registry_still_reads_the_historical_cap_comments() -> None:
    """A cap comment posted before issue #185 stays readable memory."""
    faulty = _faulty_review("2" * 40)
    comment = (
        "## Review driver progress - fix-cycle cap reached (ADR-0021 draft)\n\n"
        f"Pull request #90: commit `{faulty.sha[: review.SHORT_SHA_LENGTH]}`"
        " (faulty subject), commit slot 3 (fix cycle 4), still carries"
        " findings after 3 fix cycles - the per-slot cap (issues #139,"
        " #154).\n\n"
        "### Findings of a commit slot, last review\n\n"
        "- **Findings**: 1\n\n"
        "| Location | Rule | Evidence |\n"
        "| --- | --- | --- |\n"
        "| gabarit/review.py:10 | D7 | A trailing blank line. |\n"
    )
    records = review.extract_slot_reviews(comments=[{"body": comment}], slot_position=2)
    assert [record.fix_cycle for record in records] == [4]
    assert records[0].short_sha == faulty.sha[: review.SHORT_SHA_LENGTH]
    assert len(records[0].findings) == 1
    assert records[0].findings[0].rule == "D7"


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
        walk_inputs=review.WalkInputs(
            incremental=True,
            incremental_state=review.IncrementalWalkState(
                checkpoint_path=checkpoint_path,
                pull_request_number=PULL_REQUEST_NUMBER,
                walk_base_sha=WALK_BASE_SHA,
                fix_cycles={},
            ),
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
        walk_inputs=review.WalkInputs(
            incremental=True,
            incremental_state=review.IncrementalWalkState(
                checkpoint_path=checkpoint_path,
                pull_request_number=PULL_REQUEST_NUMBER,
                walk_base_sha=WALK_BASE_SHA,
                fix_cycles={},
            ),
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
        walk_inputs=review.WalkInputs(
            incremental=True,
            incremental_state=review.IncrementalWalkState(
                checkpoint_path=_store_path(tmp_path),
                pull_request_number=PULL_REQUEST_NUMBER,
                walk_base_sha=WALK_BASE_SHA,
                fix_cycles={},
                resume_reviews=[_clean_review("1" * 40), _clean_review("2" * 40)],
            ),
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
        walk_inputs=review.WalkInputs(
            incremental=True,
            incremental_state=review.IncrementalWalkState(
                checkpoint_path=_store_path(tmp_path),
                pull_request_number=PULL_REQUEST_NUMBER,
                walk_base_sha=WALK_BASE_SHA,
                fix_cycles={},
                resume_reviews=[_clean_review("0" * 40)],
            ),
        ),
    )
    assert calls == ["01", "02"]
    assert [entry.sha for entry in outcome.commit_reviews] == shas
    assert "stale" in capsys.readouterr().out


def test_the_registry_round_trips_the_progress_comments() -> None:
    """The driver parses back exactly what it renders: its own registry."""
    faulty = _faulty_review("2" * 40)
    comments = [
        {"body": "## Reviewer agent report\n\nNot a stop comment."},
        {
            "body": review.render_progress_comment(
                pull_request_number=PULL_REQUEST_NUMBER,
                commit_reviews=[faulty],
                first_position=2,
                total_commits=5,
                fix_cycle=1,
            )
        },
    ]
    records = review.extract_slot_reviews(comments=comments, slot_position=2)
    assert [record.fix_cycle for record in records] == [1]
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
    comment = {
        "body": review.render_progress_comment(
            pull_request_number=PULL_REQUEST_NUMBER,
            commit_reviews=[commit_review],
            first_position=0,
            total_commits=1,
            fix_cycle=1,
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
            commit_reviews=[faulty],
            first_position=0,
            total_commits=1,
            fix_cycle=1,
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
    stop_comment = {
        "body": review.render_progress_comment(
            pull_request_number=PULL_REQUEST_NUMBER,
            commit_reviews=[_faulty_review("9" * 40)],
            first_position=0,
            total_commits=1,
            fix_cycle=1,
        )
    }
    outcome = review.run_commit_walk(
        goal_text="GOAL",
        commit_shas=["1" * 40],
        decisions=[],
        reviewer_model="large",
        sessions_root=tmp_path / "sessions",
        walk_inputs=review.WalkInputs(
            registry_comments=[stop_comment],
        ),
    )
    assert outcome.stopped_index is None
    assert len(bundles) == 1
    assert f"## {review.MEMORY_SECTION_TITLE}" in bundles[0]
    assert "Fix cycle 1" in bundles[0]


def test_assembly_review_reads_the_flag(monkeypatch: pytest.MonkeyPatch) -> None:
    """GABARIT_ASSEMBLY_REVIEW gates the assembly mode, default off."""
    monkeypatch.delenv(review.ASSEMBLY_REVIEW_VARIABLE, raising=False)
    assert review.assembly_review_enabled() is False
    monkeypatch.setenv(review.ASSEMBLY_REVIEW_VARIABLE, "1")
    assert review.assembly_review_enabled() is True


def test_the_assembly_walk_reuses_a_clean_birth_verdict(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A clean birth verdict checkpoints its commit - no session re-paid."""
    calls = _patch_walk_edges(monkeypatch, tmp_path, faulty_positions=set())
    outcome = review.run_commit_walk(
        goal_text="GOAL",
        commit_shas=["1" * 40, "2" * 40],
        decisions=[],
        reviewer_model="large",
        sessions_root=tmp_path / "sessions",
        walk_inputs=review.WalkInputs(
            incremental=True,
            incremental_state=review.IncrementalWalkState(
                checkpoint_path=_store_path(tmp_path),
                pull_request_number=PULL_REQUEST_NUMBER,
                walk_base_sha=WALK_BASE_SHA,
                fix_cycles={},
            ),
            birth_verdicts={"1" * 40: []},
        ),
    )
    assert calls == ["02"]
    assert outcome.stopped_index is None
    assert [entry.sha for entry in outcome.commit_reviews] == ["1" * 40, "2" * 40]
    assert outcome.commit_reviews[0].findings == []


def test_the_assembly_walk_stops_on_a_birth_verdict_with_findings(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A birth verdict carrying findings stops the walk with them."""
    calls = _patch_walk_edges(monkeypatch, tmp_path, faulty_positions=set())
    finding = session.ReviewFinding(
        file="gabarit/review.py",
        line=10,
        rule="D7",
        evidence="A trailing blank line.",
    )
    outcome = review.run_commit_walk(
        goal_text="GOAL",
        commit_shas=["1" * 40, "2" * 40],
        decisions=[],
        reviewer_model="large",
        sessions_root=tmp_path / "sessions",
        walk_inputs=review.WalkInputs(
            incremental=True,
            incremental_state=review.IncrementalWalkState(
                checkpoint_path=_store_path(tmp_path),
                pull_request_number=PULL_REQUEST_NUMBER,
                walk_base_sha=WALK_BASE_SHA,
                fix_cycles={},
            ),
            birth_verdicts={"2" * 40: [finding]},
        ),
    )
    assert calls == ["01"]
    assert outcome.stopped_index == 1
    assert outcome.stopped_review is not None
    assert outcome.stopped_review.sha == "2" * 40
    assert outcome.stopped_review.findings == [finding]


def test_the_walk_ignores_birth_verdicts_without_the_mode(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Without verdicts passed down, every commit pays its session."""
    calls = _patch_walk_edges(monkeypatch, tmp_path, faulty_positions=set())
    outcome = review.run_commit_walk(
        goal_text="GOAL",
        commit_shas=["1" * 40],
        decisions=[],
        reviewer_model="large",
        sessions_root=tmp_path / "sessions",
    )
    assert calls == ["01"]
    assert outcome.stopped_index is None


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


def _write_store(tmp_path: Path, shas: list[str]) -> Path:
    """Write a valid checkpoint store whose prefix is the given SHAs."""
    path = _store_path(tmp_path)
    review.save_checkpoint_store(
        path=path,
        pull_request_number=PULL_REQUEST_NUMBER,
        walk_base_sha=WALK_BASE_SHA,
        commit_reviews=[_clean_review(sha) for sha in shas],
        fix_cycles={},
    )
    return path


def test_a_rewritten_prefix_is_refused_with_exit_3_and_pays_no_session(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Decision 1: a store whose prefix is not the exact ancestry refuses (exit 3)."""
    path = _write_store(tmp_path, ["1" * 40, "2" * 40])

    def forbidden_session(**kwargs: object) -> str:
        raise AssertionError("no reviewer session may be paid on a rewritten prefix")

    monkeypatch.setattr(session, "run_reviewer_session", forbidden_session)
    _, _, early_exit = review.prepare_incremental_state(
        incremental=True,
        goal_findings=[],
        checkpoint_path=path,
        pull_request_number=PULL_REQUEST_NUMBER,
        walk_base_sha=WALK_BASE_SHA,
        commit_shas=["9" * 40, "8" * 40, "7" * 40],  # the prefix was rewritten
    )
    assert early_exit == review.EXIT_CODE_PRECONDITIONS_UNMET
    assert path.is_file()  # the store is not silently dropped


def test_a_matching_prefix_resumes_with_no_session_repaid(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Decision 1: the exact prefix resumes - clean, no refusal."""
    path = _write_store(tmp_path, ["1" * 40, "2" * 40])

    def forbidden_session(**kwargs: object) -> str:
        raise AssertionError("the prefix must be re-used, not re-paid")

    monkeypatch.setattr(session, "run_reviewer_session", forbidden_session)
    prefix, _, early_exit = review.prepare_incremental_state(
        incremental=True,
        goal_findings=[],
        checkpoint_path=path,
        pull_request_number=PULL_REQUEST_NUMBER,
        walk_base_sha=WALK_BASE_SHA,
        commit_shas=["1" * 40, "2" * 40, "3" * 40],
    )
    assert early_exit is None
    assert [entry.sha for entry in prefix] == ["1" * 40, "2" * 40]


def test_an_unreadable_store_still_drops_loudly(tmp_path: Path) -> None:
    """Decision 1 regression: unreadable store keeps the issue-#159 loud drop."""
    path = _store_path(tmp_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{not json", encoding="utf-8")
    prefix, fix_cycles = review.load_checkpoint_store(
        path=path,
        pull_request_number=PULL_REQUEST_NUMBER,
        walk_base_sha=WALK_BASE_SHA,
        commit_shas=["1" * 40],
    )
    assert prefix == [] and fix_cycles == {}
    assert not path.exists()  # named and removed, never confusing a later run


def test_the_reset_flag_voids_the_store_and_posts_the_reset_comment(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Decision 3: GABARIT_REVIEW_RESET=1 deletes the store and posts the header."""
    path = _write_store(tmp_path, ["1" * 40])
    posted: list[str] = []
    monkeypatch.setattr(
        review,
        "post_comment_body",
        lambda *, pull_request_number, comment_text: posted.append(comment_text),
    )
    monkeypatch.setenv(review.REVIEW_RESET_VARIABLE, "1")
    prefix, _, early_exit = review.prepare_incremental_state(
        incremental=True,
        goal_findings=[],
        checkpoint_path=path,
        pull_request_number=PULL_REQUEST_NUMBER,
        walk_base_sha=WALK_BASE_SHA,
        commit_shas=["1" * 40],
    )
    assert early_exit is None and prefix == []
    assert not path.exists()
    assert len(posted) == 1
    assert posted[0].startswith(review.REVIEW_RESET_COMMENT_HEADER)


def test_an_unset_reset_flag_changes_nothing(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Decision 3: fail-closed - absent or unrecognized flag is OFF."""
    path = _write_store(tmp_path, ["1" * 40])
    monkeypatch.delenv(review.REVIEW_RESET_VARIABLE, raising=False)
    monkeypatch.setattr(review, "post_comment_body", lambda **kwargs: None)
    prefix, _, early_exit = review.prepare_incremental_state(
        incremental=True,
        goal_findings=[],
        checkpoint_path=path,
        pull_request_number=PULL_REQUEST_NUMBER,
        walk_base_sha=WALK_BASE_SHA,
        commit_shas=["1" * 40],
    )
    assert early_exit is None and len(prefix) == 1 and path.exists()
    monkeypatch.setenv(review.REVIEW_RESET_VARIABLE, "banana")
    assert review.review_reset_enabled() is False


def test_review_fix_trailer_is_at_most_one_and_last() -> None:
    """Decision 2: the Review-Fix class is enforced mechanically."""
    assert review.review_fix_trailer_violations(commit_messages=["feat: a", "fix: b"]) == []
    assert (
        review.review_fix_trailer_violations(
            commit_messages=["feat: a", "fix: b\n\nReview-Fix: report#3 finding 2"]
        )
        == []
    )
    assert (
        len(
            review.review_fix_trailer_violations(
                commit_messages=["feat: a\n\nReview-Fix: x", "fix: b\n\nReview-Fix: y"]
            )
        )
        == 1
    )
    assert (
        len(
            review.review_fix_trailer_violations(
                commit_messages=["feat: a\n\nReview-Fix: x", "fix: b"]
            )
        )
        == 1
    )


def test_single_commit_evidence_composition_findings_are_refused() -> None:
    """Decision 2: a composition finding inside one commit's diff is refused."""
    finding = session.ReviewFinding(
        file="gabarit/review.py", line=10, rule="D5", evidence="single-commit evidence"
    )
    kept, refused = review.single_commit_evidence_refusals(
        findings=[finding],
        commit_touched_paths={"1" * 40: ["gabarit/review.py"], "2" * 40: ["gabarit/loop.py"]},
    )
    assert kept == []
    assert len(refused) == 1 and "slot finding" in refused[0]
