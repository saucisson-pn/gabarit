"""Tests for the pipeline driver gabarit/pipeline.py (ADR-0025)."""

from typing import TYPE_CHECKING, cast

import pytest

from gabarit import merge, pipeline, review, sessions
from gabarit._shared import EXIT_CODE_CRITERIA_UNMET, EXIT_CODE_PROTOCOL_FAILURE, EXIT_CODE_SUCCESS
from gabarit.sessions import SessionJournal

if TYPE_CHECKING:
    from pathlib import Path

REVIEW_PRECONDITIONS_UNMET = 3


def _admitted_pull_request() -> dict[str, object]:
    """An open, same-repository pull request targeting daily."""
    return {
        "state": "open",
        "title": "One coherent change",
        "body": "The goal, as the author stated it.",
        "base": {"ref": "daily", "repo": {"full_name": "saucisson-pn/gabarit"}},
        "head": {"ref": "feat/90-demo", "repo": {"full_name": "saucisson-pn/gabarit"}},
    }


def _journal(tmp_path: Path) -> SessionJournal:
    """A journal writing its trace into the test's own directory."""
    return SessionJournal(log_file=tmp_path / "pipeline.log")


def test_admission_accepts_an_open_daily_same_repo_pull_request() -> None:
    """Open, base daily, head in this repository: admitted."""
    assert pipeline.evaluate_admission(pull_request=_admitted_pull_request()) is None


def test_admission_refuses_a_closed_pull_request() -> None:
    """A merged or closed pull request is never worked again."""
    pull_request = _admitted_pull_request()
    pull_request["state"] = "closed"
    reason = pipeline.evaluate_admission(pull_request=pull_request)
    assert reason is not None
    assert "closed" in reason


def test_admission_refuses_a_foreign_base() -> None:
    """A stacked pull request parks until its base lands and retargets it."""
    pull_request = _admitted_pull_request()
    pull_request["base"] = {"ref": "feat/89-base", "repo": {"full_name": "saucisson-pn/gabarit"}}
    reason = pipeline.evaluate_admission(pull_request=pull_request)
    assert reason is not None
    assert "feat/89-base" in reason
    assert "daily" in reason


def test_admission_refuses_a_fork_head() -> None:
    """A fork's branch never runs in the sessions."""
    pull_request = _admitted_pull_request()
    pull_request["head"] = {"ref": "main", "repo": {"full_name": "stranger/fork"}}
    reason = pipeline.evaluate_admission(pull_request=pull_request)
    assert reason is not None
    assert "fork" in reason


def test_admission_refuses_an_unreadable_head_repository() -> None:
    """A payload without readable repositories fails closed."""
    reason = pipeline.evaluate_admission(pull_request={"state": "open", "base": {"ref": "daily"}})
    assert reason is not None
    assert "fork" in reason


def test_a_clean_walk_lands_the_pull_request(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A clean review lands through the merge driver; no rework is spent."""
    calls: list[str] = []

    def fake_review(*, arguments: object) -> int:
        calls.append("review")
        return EXIT_CODE_SUCCESS

    def fake_merge(*, arguments: object) -> int:
        calls.append("merge")
        return EXIT_CODE_SUCCESS

    monkeypatch.setattr(review, "run_review", fake_review)
    monkeypatch.setattr(merge, "run", fake_merge)
    outcome = pipeline.process_pull_request(
        pr_number=90,
        pull_request=_admitted_pull_request(),
        journal=_journal(tmp_path),
        heartbeat_seconds=0,
    )
    assert outcome.merged
    assert outcome.exit_code == EXIT_CODE_SUCCESS
    assert calls == ["review", "merge"]


def test_findings_spawn_one_rework_session_then_land(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Findings buy one rework session, then the re-run walk lands the head."""
    calls: list[str] = []

    def fake_review(*, arguments: object) -> int:
        calls.append("review")
        return EXIT_CODE_CRITERIA_UNMET if len(calls) == 1 else EXIT_CODE_SUCCESS

    def fake_rework(**keyword_arguments: object) -> tuple[int, int, None]:
        calls.append("rework")
        return EXIT_CODE_SUCCESS, 12, None

    def fake_checks(*, pr_number: int) -> int:
        calls.append("checks")
        return EXIT_CODE_SUCCESS

    def fake_merge(*, arguments: object) -> int:
        calls.append("merge")
        return EXIT_CODE_SUCCESS

    monkeypatch.setattr(review, "run_review", fake_review)
    monkeypatch.setattr(sessions, "run_developer_session", fake_rework)
    monkeypatch.setattr(pipeline, "wait_for_checks", fake_checks)
    monkeypatch.setattr(merge, "run", fake_merge)
    outcome = pipeline.process_pull_request(
        pr_number=90,
        pull_request=_admitted_pull_request(),
        journal=_journal(tmp_path),
        heartbeat_seconds=0,
    )
    assert outcome.merged
    assert calls == ["review", "rework", "checks", "review", "merge"]


def test_nothing_parks_on_a_count_the_rework_loop_runs_to_the_clean_walk(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Five review rounds land: no count parks the pull request (issue #185)."""

    review_count: list[int] = []

    def counted_review(*, arguments: object) -> int:
        review_count.append(1)
        return EXIT_CODE_CRITERIA_UNMET if len(review_count) < 5 else EXIT_CODE_SUCCESS

    rework_count = []

    def fake_rework(**keyword_arguments: object) -> tuple[int, int, None]:
        rework_count.append(1)
        return EXIT_CODE_SUCCESS, 12, None

    def fake_checks(*, pr_number: int) -> int:
        return EXIT_CODE_SUCCESS

    def fake_merge(*, arguments: object) -> int:
        return EXIT_CODE_SUCCESS

    monkeypatch.setattr(review, "run_review", counted_review)
    monkeypatch.setattr(sessions, "run_developer_session", fake_rework)
    monkeypatch.setattr(merge, "run", fake_merge)
    monkeypatch.setattr(pipeline, "wait_for_checks", fake_checks)
    outcome = pipeline.process_pull_request(
        pr_number=90,
        pull_request=_admitted_pull_request(),
        journal=_journal(tmp_path),
        heartbeat_seconds=0,
    )
    assert outcome.merged
    assert len(rework_count) == 4
    assert len(review_count) == 5


def test_a_failed_rework_session_parks_without_re_review(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A rework session that fails parks the pull request; no walk is re-paid."""
    review_count = []

    def fake_review(*, arguments: object) -> int:
        review_count.append(1)
        return EXIT_CODE_CRITERIA_UNMET

    def fake_rework(**keyword_arguments: object) -> tuple[int, int, None]:
        return 3, 5, None

    monkeypatch.setattr(review, "run_review", fake_review)
    monkeypatch.setattr(sessions, "run_developer_session", fake_rework)
    outcome = pipeline.process_pull_request(
        pr_number=90,
        pull_request=_admitted_pull_request(),
        journal=_journal(tmp_path),
        heartbeat_seconds=0,
    )
    assert not outcome.merged
    assert outcome.exit_code == EXIT_CODE_CRITERIA_UNMET
    assert len(review_count) == 1
    assert any("state comment" in line for line in outcome.verdict_lines)


def test_red_ci_after_rework_parks_the_pull_request(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A reworked head whose checks fail parks on its CI verdict."""

    def fake_review(*, arguments: object) -> int:
        return EXIT_CODE_CRITERIA_UNMET

    def fake_rework(**keyword_arguments: object) -> tuple[int, int, None]:
        return EXIT_CODE_SUCCESS, 12, None

    def fake_checks(*, pr_number: int) -> int:
        return 1

    monkeypatch.setattr(review, "run_review", fake_review)
    monkeypatch.setattr(sessions, "run_developer_session", fake_rework)
    monkeypatch.setattr(pipeline, "wait_for_checks", fake_checks)
    outcome = pipeline.process_pull_request(
        pr_number=90,
        pull_request=_admitted_pull_request(),
        journal=_journal(tmp_path),
        heartbeat_seconds=0,
    )
    assert not outcome.merged
    assert any("checks did not conclude success" in line for line in outcome.verdict_lines)


def test_preconditions_wait_for_ci_then_land(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Exit 3 is not a verdict: the pipeline waits, then re-runs the walk."""
    calls: list[str] = []

    def fake_review(*, arguments: object) -> int:
        calls.append("review")
        return REVIEW_PRECONDITIONS_UNMET if len(calls) == 1 else EXIT_CODE_SUCCESS

    def fake_checks(*, pr_number: int) -> int:
        calls.append("checks")
        return EXIT_CODE_SUCCESS

    def fake_merge(*, arguments: object) -> int:
        calls.append("merge")
        return EXIT_CODE_SUCCESS

    monkeypatch.setattr(review, "run_review", fake_review)
    monkeypatch.setattr(pipeline, "wait_for_checks", fake_checks)
    monkeypatch.setattr(merge, "run", fake_merge)
    outcome = pipeline.process_pull_request(
        pr_number=90,
        pull_request=_admitted_pull_request(),
        journal=_journal(tmp_path),
        heartbeat_seconds=0,
    )
    assert outcome.merged
    assert calls == ["review", "checks", "review", "merge"]


def test_preconditions_with_failing_ci_park_the_pull_request(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A head whose checks stay red parks; the walk never started."""
    review_count = []

    def fake_review(*, arguments: object) -> int:
        review_count.append(1)
        return REVIEW_PRECONDITIONS_UNMET

    def fake_checks(*, pr_number: int) -> int:
        return 1

    monkeypatch.setattr(review, "run_review", fake_review)
    monkeypatch.setattr(pipeline, "wait_for_checks", fake_checks)
    outcome = pipeline.process_pull_request(
        pr_number=90,
        pull_request=_admitted_pull_request(),
        journal=_journal(tmp_path),
        heartbeat_seconds=0,
    )
    assert not outcome.merged
    assert len(review_count) == 1
    assert any("review never started" in line for line in outcome.verdict_lines)


def test_a_protocol_failure_parks_with_the_failure_named(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Exit 2 parks as a protocol failure, never retried blindly."""

    def fake_review(*, arguments: object) -> int:
        return EXIT_CODE_PROTOCOL_FAILURE

    monkeypatch.setattr(review, "run_review", fake_review)
    outcome = pipeline.process_pull_request(
        pr_number=90,
        pull_request=_admitted_pull_request(),
        journal=_journal(tmp_path),
        heartbeat_seconds=0,
    )
    assert not outcome.merged
    assert outcome.exit_code == EXIT_CODE_PROTOCOL_FAILURE
    assert any("protocol error" in line for line in outcome.verdict_lines)


def test_a_crashed_review_driver_counts_as_a_protocol_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A driver that dies mid-flight is a protocol failure, not a clean exit."""

    def crashing_review(*, arguments: object) -> int:
        raise SystemExit(EXIT_CODE_PROTOCOL_FAILURE)

    monkeypatch.setattr(review, "run_review", crashing_review)
    assert pipeline.run_review_driver(pr_number=90) == EXIT_CODE_PROTOCOL_FAILURE


def test_a_merge_refusal_parks_the_pull_request(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The merge driver owns the last word; a refusal parks, never bypasses."""

    def fake_review(*, arguments: object) -> int:
        return EXIT_CODE_SUCCESS

    def fake_merge(*, arguments: object) -> int:
        return EXIT_CODE_CRITERIA_UNMET

    monkeypatch.setattr(review, "run_review", fake_review)
    monkeypatch.setattr(merge, "run", fake_merge)
    outcome = pipeline.process_pull_request(
        pr_number=90,
        pull_request=_admitted_pull_request(),
        journal=_journal(tmp_path),
        heartbeat_seconds=0,
    )
    assert not outcome.merged
    assert outcome.exit_code == EXIT_CODE_CRITERIA_UNMET
    assert any("merge driver refused" in line for line in outcome.verdict_lines)


def test_the_verdict_comment_carries_no_gate_lines_and_no_reference_syntax() -> None:
    """The verdict never impersonates a review report or a directive."""
    comment = pipeline.render_verdict_comment(
        pr_number=90,
        outcome=pipeline.PipelineOutcome(
            exit_code=EXIT_CODE_SUCCESS,
            merged=True,
            verdict_lines=["The reviewed head landed on daily, branch deleted."],
        ),
    )
    assert comment.startswith("## Pipeline verdict")
    assert "## Reviewer agent report" not in comment
    assert "reviewed head:" not in comment
    assert "reviewed walk:" not in comment
    assert "#90" not in comment
    assert "pull request 90" in comment


def test_the_verdict_comment_names_a_parked_outcome() -> None:
    """A parked pull request is named parked, with its reason."""
    comment = pipeline.render_verdict_comment(
        pr_number=90,
        outcome=pipeline.PipelineOutcome(
            exit_code=EXIT_CODE_CRITERIA_UNMET,
            merged=False,
            verdict_lines=["Admission refused: the pull request is closed."],
        ),
    )
    assert "parked" in comment
    assert "Admission refused" in comment


def test_the_rework_prompt_replaces_the_placeholder() -> None:
    """The rendered prompt carries the pull request section, not the template."""
    prompt = pipeline.build_rework_prompt(
        template_text="Header text.\n\n{{pull_request}}\n",
        pull_request=_admitted_pull_request(),
        pr_number=90,
    )
    assert "{{pull_request}}" not in prompt
    assert "One coherent change" in prompt
    assert "Pull request #90" in prompt


def test_a_missing_rework_template_fails_closed(tmp_path: Path) -> None:
    """No template means no rework actor: a protocol failure, never a guess."""
    with pytest.raises(SystemExit) as exit_info:
        pipeline.load_rework_template(template_path=tmp_path / "absent.md")
    assert exit_info.value.code == EXIT_CODE_PROTOCOL_FAILURE


def test_spawn_rework_session_writes_the_prompt_and_spends_the_session(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The session runs on the written prompt, and its exit code comes back."""
    template_path = tmp_path / "rework-session.md"
    template_path.write_text("Contract text.\n\n{{pull_request}}\n", encoding="utf-8")
    spent: dict[str, object] = {}

    def fake_session(**keyword_arguments: object) -> tuple[int, int, None]:
        spent.update(keyword_arguments)
        prompt_path = cast("Path", keyword_arguments["prompt_path"])
        spent["prompt_text"] = prompt_path.read_text(encoding="utf-8")
        return 0, 12, None

    monkeypatch.setattr(pipeline, "REPOSITORY_ROOT", tmp_path)
    monkeypatch.setattr(sessions, "run_developer_session", fake_session)
    exit_code = pipeline.spawn_rework_session(
        pull_request=_admitted_pull_request(),
        pr_number=90,
        cycle_index=1,
        journal=_journal(tmp_path),
        heartbeat_seconds=0,
        template_path=template_path,
    )
    assert exit_code == EXIT_CODE_SUCCESS
    assert "maximum_session_turns" not in spent
    assert "session_time_limit_seconds" not in spent
    assert "Contract text." in str(spent["prompt_text"])
    assert "One coherent change" in str(spent["prompt_text"])


def test_the_stage_mirror_reports_each_transition(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The on_stage mirror sees the walk, then the merge; nothing else."""

    def fake_review(*, arguments: object) -> int:
        return EXIT_CODE_SUCCESS

    def fake_merge(*, arguments: object) -> int:
        return EXIT_CODE_SUCCESS

    monkeypatch.setattr(review, "run_review", fake_review)
    monkeypatch.setattr(merge, "run", fake_merge)
    stages: list[str] = []
    outcome = pipeline.process_pull_request(
        pr_number=90,
        pull_request=_admitted_pull_request(),
        journal=_journal(tmp_path),
        heartbeat_seconds=0,
        on_stage=stages.append,
    )
    assert outcome.merged
    assert stages == ["review walk 1", "merging the reviewed head"]


def test_a_refused_admission_never_reaches_the_stage_mirror(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A refused admission parks before any stage is mirrored."""

    def unreachable_review(*, arguments: object) -> int:
        raise AssertionError("a refused admission never pays a review walk")

    monkeypatch.setattr(review, "run_review", unreachable_review)
    stages: list[str] = []
    outcome = pipeline.process_pull_request(
        pr_number=90,
        pull_request={
            "state": "closed",
            "base": {"ref": "daily", "repo": {"full_name": "saucisson-pn/gabarit"}},
            "head": {"ref": "feat/90-demo", "repo": {"full_name": "saucisson-pn/gabarit"}},
        },
        journal=_journal(tmp_path),
        heartbeat_seconds=0,
        on_stage=stages.append,
    )
    assert not outcome.merged
    assert stages == []


def test_the_pipeline_refuses_a_push_when_the_frozen_prefix_was_rewritten(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Decision 1: the stored prefix SHAs must be ancestors of the new head."""
    store = tmp_path / "checkpoints" / "pr-90.json"
    store.parent.mkdir(parents=True)
    store.write_text(
        '{"pr_number": 90, "walk_base_sha": "b",'
        ' "commits": [{"sha": "1111111111111111111111111111111111111111",'
        ' "subject": "feat: one", "findings": []}], "fix_cycles": {}}',
        encoding="utf-8",
    )
    monkeypatch.setattr(pipeline, "checkpoint_path_for_pr", lambda *, pr_number: store)
    monkeypatch.setattr(
        pipeline,
        "run_git",
        lambda *, arguments: (
            "2222222222222222222222222222222222222222" if arguments == ["rev-parse", "HEAD"] else ""
        ),
    )
    monkeypatch.setattr(
        "gabarit.pipeline.subprocess.run",
        lambda *a, **k: type("R", (), {"returncode": 1})(),  # not an ancestor
    )
    review_count = []

    def counted_review(*, arguments: object) -> int:
        review_count.append(1)
        return EXIT_CODE_CRITERIA_UNMET

    monkeypatch.setattr(review, "run_review", counted_review)
    monkeypatch.setattr(pipeline, "wait_for_checks", lambda *, pr_number: EXIT_CODE_SUCCESS)
    outcome = pipeline.process_pull_request(
        pr_number=90,
        pull_request=_admitted_pull_request(),
        journal=_journal(tmp_path),
        heartbeat_seconds=0,
    )
    assert outcome.merged is False
    assert outcome.exit_code == review.EXIT_CODE_PRECONDITIONS_UNMET
    assert "frozen prefix was rewritten" in outcome.verdict_lines[0]


def test_the_pipeline_refuses_a_push_when_the_store_is_unreadable(tmp_path: Path) -> None:
    """Decision 1: an unreadable checkpoint store fails closed, never open."""
    store = tmp_path / "checkpoints" / "pr-90.json"
    store.parent.mkdir(parents=True)
    store.write_text("{not json", encoding="utf-8")
    refusal = pipeline.frozen_prefix_ancestry_refusal(
        checkpoint_path=store, head_sha="2222222222222222222222222222222222222222"
    )
    assert refusal is not None
    assert "unreadable" in refusal


def test_the_pipeline_allows_a_push_with_no_store(tmp_path: Path) -> None:
    """No store means no validated prefix yet - nothing to verify."""
    assert (
        pipeline.frozen_prefix_ancestry_refusal(
            checkpoint_path=tmp_path / "absent.json",
            head_sha="2222222222222222222222222222222222222222",
        )
        is None
    )


def test_review_skip_reason_is_none_for_a_human_pull_request() -> None:
    """A human-authored feature pull request gets the full review walk."""
    assert pipeline.review_skip_reason(pull_request=_admitted_pull_request()) is None


def test_review_skip_reason_names_dependabot_prs() -> None:
    """A dependabot-authored pull request skips the review walk."""
    pull_request = _admitted_pull_request()
    pull_request["user"] = {"login": "dependabot[bot]"}
    pull_request["head"] = {
        "ref": "dependabot/uv/daily/non-major-77a443fdd2",
        "repo": {"full_name": "saucisson-pn/gabarit"},
    }
    reason = pipeline.review_skip_reason(pull_request=pull_request)
    assert reason is not None
    assert "dependabot" in reason.lower()


def test_review_skip_reason_names_gabarit_update_prs() -> None:
    """A gabarit template-sync branch skips the review walk."""
    pull_request = _admitted_pull_request()
    pull_request["head"] = {
        "ref": "gabarit-sync/2026-12-10",
        "repo": {"full_name": "saucisson-pn/gabarit"},
    }
    reason = pipeline.review_skip_reason(pull_request=pull_request)
    assert reason is not None
    assert "gabarit" in reason.lower()


def test_a_dependabot_pr_merges_without_a_review_walk(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A bot pull request waits for CI then lands - no reviewer session is paid."""

    def unreachable_review(*, arguments: object) -> int:
        raise AssertionError("a dependabot pull request never pays a review walk")

    monkeypatch.setattr(review, "run_review", unreachable_review)
    monkeypatch.setattr(pipeline, "wait_for_checks", lambda *, pr_number: EXIT_CODE_SUCCESS)
    monkeypatch.setattr(pipeline, "run_merge_driver", lambda *, pr_number: EXIT_CODE_SUCCESS)
    stages: list[str] = []
    pull_request = _admitted_pull_request()
    pull_request["user"] = {"login": "dependabot[bot]"}
    outcome = pipeline.process_pull_request(
        pr_number=90,
        pull_request=pull_request,
        journal=_journal(tmp_path),
        heartbeat_seconds=0,
        on_stage=stages.append,
    )
    assert outcome.merged
    assert any("review skipped" in stage for stage in stages)


def test_a_gabarit_update_pr_merges_without_a_review_walk(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A gabarit template-sync pull request also skips the review walk."""

    def unreachable_review(*, arguments: object) -> int:
        raise AssertionError("a gabarit update never pays a review walk")

    monkeypatch.setattr(review, "run_review", unreachable_review)
    monkeypatch.setattr(pipeline, "wait_for_checks", lambda *, pr_number: EXIT_CODE_SUCCESS)
    monkeypatch.setattr(pipeline, "run_merge_driver", lambda *, pr_number: EXIT_CODE_SUCCESS)
    pull_request = _admitted_pull_request()
    pull_request["head"] = {
        "ref": "gabarit/sync-2026-12-10",
        "repo": {"full_name": "saucisson-pn/gabarit"},
    }
    outcome = pipeline.process_pull_request(
        pr_number=90,
        pull_request=pull_request,
        journal=_journal(tmp_path),
        heartbeat_seconds=0,
    )
    assert outcome.merged
