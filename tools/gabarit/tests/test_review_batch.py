"""Tests for the batched review walk (gabarit/review.py, ADR-0021 amendment).

The batched walk is the flag-gated amendment of ADR-0021 (draft): one
reviewer session per batch of consecutive commits, capped by the
probe's own line count (additions plus deletions, tests excluded) -
the owner's cap of 350. Every finding names its commit by full SHA,
the checklist closure runs per member against that member's diff, and
the stop is the batch's: the first faulty member stops the walk with
every faulty member's findings on the record, the members before it
checkpointed clean. Flag off, the walk stays byte-for-byte the
previous behavior - pinned here at the dispatch seam.
"""

import json
from typing import TYPE_CHECKING

import pytest

from gabarit import probe, review, session

if TYPE_CHECKING:
    from pathlib import Path

WALK_BASE_SHA = "b" * 40
PULL_REQUEST_NUMBER = 41


def _write_component(directory: Path, name: str, content: str) -> Path:
    """Write one bundle component file into the temporary directory."""
    component_path = directory / name
    component_path.write_text(content, encoding="utf-8")
    return component_path


def _finding() -> session.ReviewFinding:
    """One valid finding, as a reviewer session reports it."""
    return session.ReviewFinding(
        file="gabarit/review.py",
        line=10,
        rule="D7",
        evidence="A trailing blank line.",
    )


def _patch_walk_edges(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    *,
    changed_lines: dict[str, int] | None = None,
) -> list[str]:
    """Patch the walk's edges; return the log of the batch sessions made."""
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
    sizes = changed_lines or {}
    monkeypatch.setattr(
        probe,
        "commit_changed_lines",
        lambda *, commit: sizes.get(commit, 100),
    )

    def fake_session(*, model_name: str, bundle_path: Path, session_directory: Path) -> str:
        calls.append(bundle_path.name)
        return "answer"

    monkeypatch.setattr(session, "run_reviewer_batch_session", fake_session)
    return calls


def _answer(findings: list[tuple[str, session.ReviewFinding]]) -> str:
    """One batch answer: the findings, attributed by full SHA."""
    return json.dumps(
        {
            "findings": [
                {
                    "commit": sha,
                    "file": finding.file,
                    "line": finding.line,
                    "rule": finding.rule,
                    "evidence": finding.evidence,
                }
                for sha, finding in findings
            ],
            "recommendation": "iterate",
        }
    )


def test_the_flag_reads_fail_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    """Absent or unrecognized is OFF; only the on values batch the walk."""
    monkeypatch.delenv(review.REVIEW_BATCH_VARIABLE, raising=False)
    assert review.review_batch_enabled() is False
    monkeypatch.setenv(review.REVIEW_BATCH_VARIABLE, "1")
    assert review.review_batch_enabled() is True


def test_the_cap_defaults_to_350_and_fails_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    """The owner's cap is the default; a typo or a zero never passes."""
    monkeypatch.delenv(review.REVIEW_BATCH_MAX_LINES_VARIABLE, raising=False)
    assert review.review_batch_max_lines() == 350
    monkeypatch.setenv(review.REVIEW_BATCH_MAX_LINES_VARIABLE, "120")
    assert review.review_batch_max_lines() == 120
    monkeypatch.setenv(review.REVIEW_BATCH_MAX_LINES_VARIABLE, "0")
    with pytest.raises(SystemExit):
        review.review_batch_max_lines()
    monkeypatch.setenv(review.REVIEW_BATCH_MAX_LINES_VARIABLE, "many")
    with pytest.raises(SystemExit):
        review.review_batch_max_lines()
    monkeypatch.setenv(review.REVIEW_BATCH_MAX_LINES_VARIABLE, "²")
    with pytest.raises(SystemExit):
        review.review_batch_max_lines()


def test_the_batch_bundle_carries_one_section_per_member(tmp_path: Path) -> None:
    """The bundle names every member by full SHA, message, and diff."""
    monkeypatch = pytest.MonkeyPatch()
    monkeypatch.setattr(review, "RULES_DOCUMENT_PATH", _write_component(tmp_path, "rules.md", "R"))
    monkeypatch.setattr(
        review,
        "ENGINEERING_RULES_DOCUMENT_PATH",
        _write_component(tmp_path, "engineering-rules.md", "E"),
    )
    shas = ["1" * 40, "2" * 40]
    bundle = review.build_batch_bundle(
        goal_text="GOAL",
        commit_shas=shas,
        commit_messages=["message one", "message two"],
        commit_diffs=["diff one", "diff two"],
        decisions=[],
        slot_memory_texts=[None, None],
    )
    assert "### Commit " + shas[0] in bundle
    assert "### Commit " + shas[1] in bundle
    assert "message one" in bundle
    assert "message two" in bundle
    assert "### Diff of commit " + shas[0] in bundle
    assert "### Diff of commit " + shas[1] in bundle
    assert "diff one" in bundle
    assert "diff two" in bundle
    assert "COMMITS UNDER REVIEW" in bundle
    monkeypatch.undo()


def test_parse_batch_report_attributes_every_finding() -> None:
    """A valid batch answer parses into commit-attributed findings."""
    sha = "1" * 40
    attributed = session.parse_batch_report(answer_text=_answer([(sha, _finding())]))
    assert len(attributed) == 1
    assert attributed[0][0] == sha
    assert attributed[0][1].rule == "D7"


def test_parse_batch_report_refuses_a_finding_without_a_commit() -> None:
    """A finding that names no commit is a protocol violation, never a guess."""
    answer = json.dumps(
        {
            "findings": [
                {
                    "file": "gabarit/review.py",
                    "line": 10,
                    "rule": "D7",
                    "evidence": "A trailing blank line.",
                }
            ],
            "recommendation": "iterate",
        }
    )
    with pytest.raises(session.ReviewProtocolError):
        session.parse_batch_report(answer_text=answer)


def test_parse_batch_report_refuses_a_non_json_answer() -> None:
    """A prose answer is the standing non-JSON failure, batched or not."""
    with pytest.raises(session.ReviewProtocolError):
        session.parse_batch_report(answer_text="looks good to me")


def test_the_batched_walk_groups_under_the_cap(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Consecutive commits share one session while the summed cap holds."""
    monkeypatch.setenv(review.REVIEW_BATCH_VARIABLE, "1")
    shas = ["1" * 40, "2" * 40, "3" * 40]
    # 100 + 100 <= 350: one batch; the third stops a second batch only
    # when the cap says so - here 300 stays under, so all three share.
    calls = _patch_walk_edges(monkeypatch, tmp_path)
    monkeypatch.setattr(
        session,
        "parse_batch_report",
        lambda *, answer_text: [],
    )
    outcome = review.run_batched_commit_walk(
        goal_text="GOAL",
        commit_shas=shas,
        decisions=[],
        reviewer_model="large",
        sessions_root=tmp_path / "sessions",
    )
    assert calls == ["batch-01-03.md"]
    assert outcome.stopped_index is None
    assert [entry.sha for entry in outcome.commit_reviews] == shas
    assert len(outcome.walk) == 3


def test_the_batched_walk_splits_at_the_cap(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The cap splits the walk into batches, never through a commit."""
    monkeypatch.setenv(review.REVIEW_BATCH_VARIABLE, "1")
    shas = ["1" * 40, "2" * 40, "3" * 40]
    # 200 + 200 exceeds 350: three one-member batches.
    calls = _patch_walk_edges(
        monkeypatch,
        tmp_path,
        changed_lines=dict.fromkeys(shas, 200),
    )
    monkeypatch.setattr(session, "parse_batch_report", lambda *, answer_text: [])
    outcome = review.run_batched_commit_walk(
        goal_text="GOAL",
        commit_shas=shas,
        decisions=[],
        reviewer_model="large",
        sessions_root=tmp_path / "sessions",
    )
    assert calls == ["batch-01-01.md", "batch-02-02.md", "batch-03-03.md"]
    assert [entry.sha for entry in outcome.commit_reviews] == shas


def test_the_batched_walk_groups_by_the_probe_count_tests_excluded(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The cap counts the probe's own lines, the ones R8 budgets."""
    monkeypatch.setenv(review.REVIEW_BATCH_VARIABLE, "1")
    shas = ["1" * 40, "2" * 40]
    calls = _patch_walk_edges(monkeypatch, tmp_path, changed_lines={"1" * 40: 300, "2" * 40: 50})
    monkeypatch.setattr(session, "parse_batch_report", lambda *, answer_text: [])
    review.run_batched_commit_walk(
        goal_text="GOAL",
        commit_shas=shas,
        decisions=[],
        reviewer_model="large",
        sessions_root=tmp_path / "sessions",
    )
    assert calls == ["batch-01-02.md"]
    # 300 + 60 still exceeds 350: the cap splits where the count says.
    calls.clear()
    monkeypatch.setattr(
        probe,
        "commit_changed_lines",
        lambda *, commit: {"1" * 40: 300, "2" * 40: 60}[commit],
    )
    review.run_batched_commit_walk(
        goal_text="GOAL",
        commit_shas=shas,
        decisions=[],
        reviewer_model="large",
        sessions_root=tmp_path / "sessions",
    )
    assert calls == ["batch-01-01.md", "batch-02-02.md"]


def test_the_stopped_batch_carries_every_faulty_member(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A finding on the second member stops the walk with the whole record."""
    monkeypatch.setenv(review.REVIEW_BATCH_VARIABLE, "1")
    shas = ["1" * 40, "2" * 40, "3" * 40]
    calls = _patch_walk_edges(monkeypatch, tmp_path)
    finding = _finding()
    monkeypatch.setattr(
        session,
        "parse_batch_report",
        lambda *, answer_text: [(shas[1], finding), (shas[2], finding)],
    )
    outcome = review.run_batched_commit_walk(
        goal_text="GOAL",
        commit_shas=shas,
        decisions=[],
        reviewer_model="large",
        sessions_root=tmp_path / "sessions",
        walk_inputs=review.WalkInputs(incremental=True),
    )
    assert calls == ["batch-01-03.md"]
    assert outcome.stopped_index == 1
    assert outcome.stopped_review is not None
    assert outcome.stopped_review.sha == shas[1]
    assert [entry.sha for entry in outcome.stopped_batch] == [shas[1], shas[2]]
    # The clean member before the first faulty one is checkpointed.
    assert [entry.sha for entry in outcome.commit_reviews] == [shas[0]]


def test_the_stop_comment_carries_every_faulty_member_of_the_batch() -> None:
    """The stop comment posts one findings block per faulty member."""
    shas = ["2" * 40, "3" * 40]
    comment = review.render_progress_comment(
        pull_request_number=PULL_REQUEST_NUMBER,
        commit_reviews=[
            review.CommitReview(sha=shas[0], subject="feat: two", findings=[_finding()]),
            review.CommitReview(sha=shas[1], subject="feat: three", findings=[_finding()]),
        ],
        first_position=1,
        total_commits=5,
        fix_cycle=1,
    )
    assert "stopped at commit 2 of 5" in comment
    assert "carries findings on 2" in comment
    assert shas[0][: review.SHORT_SHA_LENGTH] in comment
    assert shas[1][: review.SHORT_SHA_LENGTH] in comment
    assert comment.count("A trailing blank line.") == 2
    assert "## Reviewer agent report" not in comment
    assert "reviewed head:" not in comment
    assert "Reviewed walk:" not in comment
    assert "not a review report" in comment


def test_a_birth_verdict_breaks_the_batch_not_the_walk(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A verdict-carrying commit never joins a batch: it is consumed alone."""
    monkeypatch.setenv(review.REVIEW_BATCH_VARIABLE, "1")
    shas = ["1" * 40, "2" * 40, "3" * 40]
    calls = _patch_walk_edges(monkeypatch, tmp_path)
    monkeypatch.setattr(session, "parse_batch_report", lambda *, answer_text: [])
    outcome = review.run_batched_commit_walk(
        goal_text="GOAL",
        commit_shas=shas,
        decisions=[],
        reviewer_model="large",
        sessions_root=tmp_path / "sessions",
        walk_inputs=review.WalkInputs(
            incremental=True,
            birth_verdicts={shas[1]: []},
        ),
    )
    # The middle commit is consumed by its clean birth verdict: the
    # first and the last cannot batch across it.
    assert calls == ["batch-01-01.md", "batch-03-03.md"]
    assert [entry.sha for entry in outcome.commit_reviews] == shas


def test_a_single_commit_over_the_cap_is_its_own_batch(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The cap never refuses a commit: admission is the size door's job."""
    monkeypatch.setenv(review.REVIEW_BATCH_VARIABLE, "1")
    shas = ["1" * 40, "2" * 40]
    calls = _patch_walk_edges(monkeypatch, tmp_path, changed_lines={"1" * 40: 400, "2" * 40: 100})
    monkeypatch.setattr(session, "parse_batch_report", lambda *, answer_text: [])
    outcome = review.run_batched_commit_walk(
        goal_text="GOAL",
        commit_shas=shas,
        decisions=[],
        reviewer_model="large",
        sessions_root=tmp_path / "sessions",
    )
    assert calls == ["batch-01-01.md", "batch-02-02.md"]
    assert [entry.sha for entry in outcome.commit_reviews] == shas


def test_a_finding_outside_the_batch_is_a_protocol_violation(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """An answer naming a foreign commit fails closed, never guesses."""
    monkeypatch.setenv(review.REVIEW_BATCH_VARIABLE, "1")
    shas = ["1" * 40, "2" * 40]
    _patch_walk_edges(monkeypatch, tmp_path)
    monkeypatch.setattr(
        session,
        "parse_batch_report",
        lambda *, answer_text: [("9" * 40, _finding())],
    )
    with pytest.raises(session.ReviewProtocolError):
        review.run_batched_commit_walk(
            goal_text="GOAL",
            commit_shas=shas,
            decisions=[],
            reviewer_model="large",
            sessions_root=tmp_path / "sessions",
        )


def test_the_closure_refuses_a_finding_outside_its_members_diff(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A finding lives on the diff of the commit it flags, batched or not."""
    monkeypatch.setenv(review.REVIEW_BATCH_VARIABLE, "1")
    shas = ["1" * 40, "2" * 40]
    _patch_walk_edges(monkeypatch, tmp_path)
    monkeypatch.setattr(
        review,
        "commit_touched_paths",
        lambda *, commit_sha: (
            ["gabarit/other.py"] if commit_sha == shas[1] else ["gabarit/review.py"]
        ),
    )
    finding = _finding()
    monkeypatch.setattr(
        session,
        "parse_batch_report",
        lambda *, answer_text: [(shas[0], finding), (shas[1], finding)],
    )
    outcome = review.run_batched_commit_walk(
        goal_text="GOAL",
        commit_shas=shas,
        decisions=[],
        reviewer_model="large",
        sessions_root=tmp_path / "sessions",
    )
    # The first member's finding stands; the second's lives outside its
    # diff - refused, named, never counted.
    assert [entry.sha for entry in outcome.commit_reviews] == shas
    assert len(outcome.commit_reviews[0].findings) == 1
    assert not outcome.commit_reviews[1].findings
    assert len(outcome.refused_findings) == 1
    assert "outside the diff" in outcome.refused_findings[0]


def test_flag_off_the_walk_stays_one_session_per_commit(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Flag off: the dispatch never batches - the previous behavior, whole."""
    monkeypatch.delenv(review.REVIEW_BATCH_VARIABLE, raising=False)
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
        calls.append(bundle_path.name)
        return "answer"

    monkeypatch.setattr(session, "run_reviewer_session", fake_session)
    monkeypatch.setattr(session, "evaluate_answer", lambda *, answer_text: [])
    shas = ["1" * 40, "2" * 40, "3" * 40]
    outcome = review.run_commit_walk(
        goal_text="GOAL",
        commit_shas=shas,
        decisions=[],
        reviewer_model="large",
        sessions_root=tmp_path / "sessions",
    )
    assert calls == ["commit-01.md", "commit-02.md", "commit-03.md"]
    assert outcome.stopped_index is None
    assert [entry.sha for entry in outcome.commit_reviews] == shas
    assert outcome.stopped_batch == ()
