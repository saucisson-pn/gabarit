"""Tests for the merge probe gabarit/probe.py (ADR-0008 N5, H5; R8)."""

import argparse
import subprocess
from typing import TYPE_CHECKING

import pytest

from gabarit import probe
from gabarit._shared import (
    EXIT_CODE_CRITERIA_UNMET,
    EXIT_CODE_SUCCESS,
    TEST_PATH_EXCLUDE,
)

if TYPE_CHECKING:
    from pathlib import Path


def _passing_front() -> subprocess.CompletedProcess[str]:
    """A fast front that passes."""
    return subprocess.CompletedProcess(args=[], returncode=0, stdout="", stderr="")


def test_fast_fronts_delegate_to_the_probed_trees_make_targets() -> None:
    """No fast front hardcodes the template's tools/ paths (issue #117).

    The probe runs inside an instance's worktree too, and an instance
    carries no `tools/` (ADR-0018): each front must be the probed
    tree's own make target, never a template path baked into the driver.
    """
    front_names = [front_name for front_name, _ in probe.FAST_FRONT_COMMANDS]
    assert front_names == ["lint", "typecheck", "imports"]
    for _, command in probe.FAST_FRONT_COMMANDS:
        assert command[0] == "make"
        assert not any("tools/" in argument for argument in command)


def test_list_commits_parses_rev_list_oldest_first(monkeypatch: pytest.MonkeyPatch) -> None:
    """rev-list output becomes the oldest-first commit list."""
    monkeypatch.setattr(probe, "run_git", lambda *, arguments: "aaa\nbbb\n\n")
    assert probe.list_commits(base_commit="base", head_commit="head") == ["aaa", "bbb"]


def test_ensure_clean_work_tree_refuses_a_dirty_tree(monkeypatch: pytest.MonkeyPatch) -> None:
    """Uncommitted changes never replay; the probe refuses them."""
    dirty_status = subprocess.CompletedProcess(args=[], returncode=0, stdout="M file", stderr="")
    monkeypatch.setattr(probe, "try_git", lambda *, arguments: dirty_status)
    with pytest.raises(SystemExit) as exit_information:
        probe.ensure_clean_work_tree()
    assert exit_information.value.code == EXIT_CODE_CRITERIA_UNMET


def test_resolve_commit_refuses_an_unresolvable_ref(monkeypatch: pytest.MonkeyPatch) -> None:
    """An unresolvable base ref is a refusal (criteria unmet)."""
    unresolvable = subprocess.CompletedProcess(args=[], returncode=128, stdout="", stderr="bad ref")
    monkeypatch.setattr(probe, "try_git", lambda *, arguments: unresolvable)
    with pytest.raises(SystemExit) as exit_information:
        probe.resolve_commit(commitish="origin/nowhere")
    assert exit_information.value.code == EXIT_CODE_CRITERIA_UNMET


def test_commit_changed_lines_sums_numstat_and_skips_binary(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Changed lines are additions plus deletions; binary dashes carry none."""
    numstat_output = "1073\t0\tgabarit/day.py\n-\t-\tassets/logo.png\n7\t3\tgabarit/labels.py\n"
    monkeypatch.setattr(probe, "run_git", lambda *, arguments: numstat_output)
    assert probe.commit_changed_lines(commit="aaa") == 1083


def test_commit_changed_lines_excludes_test_trees(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The count carries the tests pathspec: the reviewer never sees tests (R8)."""
    captured: list[list[str]] = []

    def fake_run_git(*, arguments: list[str]) -> str:
        captured.append(arguments)
        return "10\t2\tgabarit/day.py\n"

    monkeypatch.setattr(probe, "run_git", fake_run_git)
    assert probe.commit_changed_lines(commit="aaa") == 12
    assert TEST_PATH_EXCLUDE in captured[0]


def test_declares_size_exception_reads_the_trailer(monkeypatch: pytest.MonkeyPatch) -> None:
    """A trailer with a reason declares the exception; prose does not."""
    messages = {
        "declared": "feat: one idea\n\nSize-Exception: one indivisible driver.\n",
        "reasonless": "feat: one idea\n\nSize-Exception:\n",
        "prose": "feat: one idea\n\nA big commit for a big reason.\n",
    }
    monkeypatch.setattr(probe, "run_git", lambda *, arguments: messages[arguments[-1]])
    assert probe.declares_size_exception(commit="declared") is True
    assert probe.declares_size_exception(commit="reasonless") is False
    assert probe.declares_size_exception(commit="prose") is False


def test_check_commit_size_passes_a_commit_within_the_budget(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A commit at or under the budget is not the gate's business."""
    monkeypatch.setattr(probe, "commit_changed_lines", lambda *, commit: probe.SIZE_BUDGET_LINES)
    probe.check_commit_size(commit="aaa")


def test_check_commit_size_allows_a_declared_exception(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """An oversized commit with a declared trailer passes the gate."""
    monkeypatch.setattr(probe, "commit_changed_lines", lambda *, commit: 1543)
    monkeypatch.setattr(probe, "declares_size_exception", lambda *, commit: True)
    monkeypatch.setattr(probe, "commit_subject", lambda *, commit: "feat: a driver")
    probe.check_commit_size(commit="aaa")
    assert "declared Size-Exception: allowed" in capsys.readouterr().out


def test_check_commit_size_refuses_an_undeclared_oversized_commit(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """An oversized commit without a trailer is refused before any review."""
    monkeypatch.setattr(probe, "commit_changed_lines", lambda *, commit: 1543)
    monkeypatch.setattr(probe, "declares_size_exception", lambda *, commit: False)
    monkeypatch.setattr(probe, "commit_subject", lambda *, commit: "feat: a driver")
    with pytest.raises(SystemExit) as exit_information:
        probe.check_commit_size(commit="aaa")
    assert exit_information.value.code == EXIT_CODE_CRITERIA_UNMET
    assert "re-carved into several meaningful smaller commits" in capsys.readouterr().err


def test_probe_single_commit_passes_when_every_front_is_green(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Every front green: the verdict carries no failing front."""
    checkout_succeeded = subprocess.CompletedProcess(args=[], returncode=0, stdout="", stderr="")
    monkeypatch.setattr(probe, "try_git", lambda *, arguments: checkout_succeeded)
    monkeypatch.setattr(probe, "commit_subject", lambda *, commit: "docs: the contract")

    def fake_run_command(
        *, command: tuple[str, ...], directory: Path
    ) -> subprocess.CompletedProcess[str]:
        return _passing_front()

    monkeypatch.setattr(probe, "run_command", fake_run_command)
    verdict = probe.probe_single_commit(
        context=probe.WorktreeContext(directory=tmp_path, probe_branch="probe-merge/1"),
        commit="aaa",
    )
    assert verdict.failing_front is None
    assert verdict.subject == "docs: the contract"


def test_probe_single_commit_stops_at_the_first_red_front(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A red front ends the walk and is captured with its output."""
    checkout_succeeded = subprocess.CompletedProcess(args=[], returncode=0, stdout="", stderr="")
    monkeypatch.setattr(probe, "try_git", lambda *, arguments: checkout_succeeded)
    monkeypatch.setattr(probe, "commit_subject", lambda *, commit: "feat: a thing")
    front_commands: list[tuple[str, ...]] = []

    def fake_run_command(
        *, command: tuple[str, ...], directory: Path
    ) -> subprocess.CompletedProcess[str]:
        front_commands.append(command)
        if "typecheck" in command:
            return subprocess.CompletedProcess(
                args=list(command), returncode=1, stdout="type error\n", stderr=""
            )
        return _passing_front()

    monkeypatch.setattr(probe, "run_command", fake_run_command)
    verdict = probe.probe_single_commit(
        context=probe.WorktreeContext(directory=tmp_path, probe_branch="probe-merge/1"),
        commit="aaa",
    )
    assert verdict.failing_front == "typecheck"
    assert "type error" in verdict.failure_output
    assert len(front_commands) == 2


def test_run_returns_success_when_every_commit_is_green(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A green branch probes to success and cleans the worktree up."""

    calls: list[str] = []

    def fake_ensure_clean_work_tree() -> None:
        return None

    def fake_prepare_worktree(*, head_commit: str) -> probe.WorktreeContext:
        calls.append("prepare")
        return probe.WorktreeContext(directory=tmp_path, probe_branch="probe-merge/test")

    def fake_replay_onto_base(*, context: probe.WorktreeContext, base_commit: str) -> None:
        calls.append("replay")

    def fake_replayed_commits(*, context: probe.WorktreeContext, base_commit: str) -> list[str]:
        return ["xxx"]

    def fake_probe_single_commit(
        *, context: probe.WorktreeContext, commit: str
    ) -> probe.CommitVerdict:
        return probe.CommitVerdict(
            commit=commit, subject="docs: a thing", failing_front=None, failure_output=""
        )

    def fake_cleanup_worktree(*, context: probe.WorktreeContext) -> None:
        calls.append("cleanup")

    monkeypatch.setattr(probe, "ensure_clean_work_tree", fake_ensure_clean_work_tree)
    monkeypatch.setattr(probe, "resolve_commit", lambda *, commitish: "sha")
    monkeypatch.setattr(probe, "list_commits", lambda *, base_commit, head_commit: ["aaa"])
    monkeypatch.setattr(probe, "check_commit_size", lambda *, commit: None)
    monkeypatch.setattr(probe, "prepare_worktree", fake_prepare_worktree)
    monkeypatch.setattr(probe, "replay_onto_base", fake_replay_onto_base)
    monkeypatch.setattr(probe, "replayed_commits", fake_replayed_commits)
    monkeypatch.setattr(probe, "probe_single_commit", fake_probe_single_commit)
    monkeypatch.setattr(probe, "cleanup_worktree", fake_cleanup_worktree)
    arguments = argparse.Namespace(base_ref="origin/daily")
    assert probe.run(arguments=arguments) == EXIT_CODE_SUCCESS
    assert calls == ["prepare", "replay", "cleanup"]


def test_run_refuses_when_a_commit_is_red(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """One red commit makes the whole probe verdict unmet."""

    def fake_prepare_worktree(*, head_commit: str) -> probe.WorktreeContext:
        return probe.WorktreeContext(directory=tmp_path, probe_branch="probe-merge/test")

    def fake_replayed_commits(*, context: probe.WorktreeContext, base_commit: str) -> list[str]:
        return ["xxx"]

    def fake_probe_single_commit(
        *, context: probe.WorktreeContext, commit: str
    ) -> probe.CommitVerdict:
        return probe.CommitVerdict(
            commit="xxx", subject="feat: a thing", failing_front="typecheck", failure_output="e"
        )

    monkeypatch.setattr(probe, "ensure_clean_work_tree", lambda: None)
    monkeypatch.setattr(probe, "resolve_commit", lambda *, commitish: "sha")
    monkeypatch.setattr(probe, "list_commits", lambda *, base_commit, head_commit: ["aaa"])
    monkeypatch.setattr(probe, "check_commit_size", lambda *, commit: None)
    monkeypatch.setattr(probe, "prepare_worktree", fake_prepare_worktree)
    monkeypatch.setattr(probe, "replay_onto_base", lambda *, context, base_commit: None)
    monkeypatch.setattr(probe, "replayed_commits", fake_replayed_commits)
    monkeypatch.setattr(probe, "probe_single_commit", fake_probe_single_commit)
    monkeypatch.setattr(probe, "cleanup_worktree", lambda *, context: None)
    arguments = argparse.Namespace(base_ref="origin/daily")
    assert probe.run(arguments=arguments) == EXIT_CODE_CRITERIA_UNMET


def test_run_refuses_an_oversized_commit_before_the_worktree(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The size gate fires before any replay; no worktree is prepared."""

    calls: list[str] = []

    def fake_prepare_worktree(*, head_commit: str) -> probe.WorktreeContext:
        calls.append("prepare")
        raise AssertionError("the size gate must fire before the worktree")

    monkeypatch.setattr(probe, "ensure_clean_work_tree", lambda: None)
    monkeypatch.setattr(probe, "resolve_commit", lambda *, commitish: "sha")
    monkeypatch.setattr(probe, "list_commits", lambda *, base_commit, head_commit: ["aaa"])
    monkeypatch.setattr(probe, "commit_changed_lines", lambda *, commit: 1543)
    monkeypatch.setattr(probe, "declares_size_exception", lambda *, commit: False)
    monkeypatch.setattr(probe, "commit_subject", lambda *, commit: "feat: a driver")
    monkeypatch.setattr(probe, "prepare_worktree", fake_prepare_worktree)
    monkeypatch.setattr(probe, "cleanup_worktree", lambda *, context: None)
    arguments = argparse.Namespace(base_ref="origin/daily")
    with pytest.raises(SystemExit) as exit_information:
        probe.run(arguments=arguments)
    assert exit_information.value.code == EXIT_CODE_CRITERIA_UNMET
    assert calls == []


def test_run_refuses_a_head_at_the_base(monkeypatch: pytest.MonkeyPatch) -> None:
    """HEAD at the base has nothing to probe: refusal, no worktree."""
    calls: list[str] = []

    def fake_prepare_worktree(*, head_commit: str) -> probe.WorktreeContext:
        calls.append("prepare")
        raise AssertionError("prepare_worktree must not run on an empty range")

    monkeypatch.setattr(probe, "ensure_clean_work_tree", lambda: None)
    monkeypatch.setattr(probe, "resolve_commit", lambda *, commitish: "sha")
    monkeypatch.setattr(probe, "list_commits", lambda *, base_commit, head_commit: [])
    monkeypatch.setattr(probe, "prepare_worktree", fake_prepare_worktree)
    arguments = argparse.Namespace(base_ref="origin/daily")
    assert probe.run(arguments=arguments) == EXIT_CODE_CRITERIA_UNMET
    assert calls == []
