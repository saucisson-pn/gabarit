"""Tests for the protection gate scripts/protection.py (ADR-0016)."""

import argparse
import subprocess

import pytest

from scripts import protection
from scripts._shared import EXIT_CODE_CRITERIA_UNMET, EXIT_CODE_PROTOCOL_FAILURE, EXIT_CODE_SUCCESS


def _clean_repository_settings() -> dict[str, object]:
    """Repository settings that forbid every SHA-rewriting merge method."""
    return {
        "allow_merge_commit": True,
        "allow_rebase_merge": False,
        "allow_squash_merge": False,
    }


def _clean_protection(*, linear_history: bool) -> dict[str, object]:
    """One branch protection matching the protocol for its branch."""
    return {
        "allow_force_pushes": {"enabled": False},
        "required_linear_history": {"enabled": linear_history},
        "required_status_checks": {
            "contexts": ["quality gate", "security gates"],
        },
    }


def test_evaluate_repository_settings_accepts_the_protocol_settings() -> None:
    """Merge commits only: no button can rewrite a reviewed SHA."""
    assert protection.evaluate_repository_settings(repository=_clean_repository_settings()) == []


def test_evaluate_repository_settings_reports_every_drift() -> None:
    """Rebase, squash and a missing merge-commit allowance each name their fix."""
    problems = protection.evaluate_repository_settings(
        repository={
            "allow_merge_commit": False,
            "allow_rebase_merge": True,
            "allow_squash_merge": True,
        }
    )
    assert len(problems) == 3
    assert all("Settings > General > Pull Requests" in problem for problem in problems)


def test_protection_flag_reads_the_enabled_container_only() -> None:
    """An absent flag or a non-container value is off, never a guess."""
    enabled = protection.protection_flag(
        protection={"allow_force_pushes": {"enabled": True}}, key="allow_force_pushes"
    )
    absent = protection.protection_flag(protection={}, key="allow_force_pushes")
    bare = protection.protection_flag(
        protection={"allow_force_pushes": True}, key="allow_force_pushes"
    )
    assert enabled
    assert not absent
    assert not bare


def test_required_check_contexts_reads_both_payload_shapes() -> None:
    """The classic contexts list and the newer checks list both count."""
    contexts_only = protection.required_check_contexts(
        protection={"required_status_checks": {"contexts": ["quality gate"]}}
    )
    checks_only = protection.required_check_contexts(
        protection={
            "required_status_checks": {
                "checks": [{"context": "quality gate"}, {"context": "security gates"}]
            }
        }
    )
    assert contexts_only == ("quality gate",)
    assert checks_only == ("quality gate", "security gates")


def test_evaluate_branch_protection_refuses_an_unprotected_branch() -> None:
    """An unprotected branch is one problem, whatever else would follow."""
    problems = protection.evaluate_branch_protection(
        branch_name="daily",
        protection=None,
        expected_linear_history=True,
    )
    assert problems == ["`daily` is not protected - protect it (Settings > Branches)"]


def test_evaluate_branch_protection_accepts_a_daily_matching_protection() -> None:
    """daily: no force pushes, linear history required, both gates required."""
    assert (
        protection.evaluate_branch_protection(
            branch_name="daily",
            protection=_clean_protection(linear_history=True),
            expected_linear_history=True,
        )
        == []
    )


def test_evaluate_branch_protection_accepts_a_main_matching_protection() -> None:
    """main: merge commits stay possible, so linear history is not required."""
    assert (
        protection.evaluate_branch_protection(
            branch_name="main",
            protection=_clean_protection(linear_history=False),
            expected_linear_history=False,
        )
        == []
    )


def test_evaluate_branch_protection_reports_every_drift() -> None:
    """Force pushes, a linear-history mismatch and a missing check all report."""
    problems = protection.evaluate_branch_protection(
        branch_name="daily",
        protection={
            "allow_force_pushes": {"enabled": True},
            "required_linear_history": {"enabled": False},
            "required_status_checks": {"contexts": []},
        },
        expected_linear_history=True,
    )
    assert len(problems) == 4
    assert any("force pushes" in problem for problem in problems)
    assert any("linear history" in problem for problem in problems)
    assert any("`quality gate`" in problem for problem in problems)
    assert any("`security gates`" in problem for problem in problems)


def test_fetch_branch_protection_returns_none_on_a_404(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An unprotected branch answers 404 - that is the honest None."""
    refusal = subprocess.CompletedProcess(
        args=[], returncode=1, stdout="", stderr="HTTP 404: Branch not protected"
    )
    monkeypatch.setattr(protection, "try_gh", lambda *, arguments: refusal)
    assert (
        protection.fetch_branch_protection(
            repository_slug="owner/repository",
            branch_name="daily",
        )
        is None
    )


def test_fetch_branch_protection_fails_closed_on_other_refusals(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Any other refusal is a protocol failure, never a pass."""
    refusal = subprocess.CompletedProcess(
        args=[], returncode=1, stdout="", stderr="HTTP 401: Bad credentials"
    )
    monkeypatch.setattr(protection, "try_gh", lambda *, arguments: refusal)
    with pytest.raises(SystemExit) as exit_information:
        protection.fetch_branch_protection(
            repository_slug="owner/repository",
            branch_name="daily",
        )
    assert exit_information.value.code == EXIT_CODE_PROTOCOL_FAILURE


def test_run_fails_closed_on_protection_problems(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every problem prints; a mismatched setting fails the gate."""
    monkeypatch.setattr(protection, "resolve_repository_slug", lambda: "owner/repository")
    monkeypatch.setattr(
        protection,
        "fetch_repository_settings",
        lambda *, repository_slug: {"allow_rebase_merge": True},
    )
    monkeypatch.setattr(
        protection,
        "fetch_branch_protection",
        lambda *, repository_slug, branch_name: None,
    )
    exit_code = protection.run(arguments=argparse.Namespace())
    assert exit_code == EXIT_CODE_CRITERIA_UNMET


def test_run_passes_when_every_surface_matches(monkeypatch: pytest.MonkeyPatch) -> None:
    """A protocol-matching repository passes with the summary on stdout."""
    monkeypatch.setattr(protection, "resolve_repository_slug", lambda: "owner/repository")

    def clean_settings(*, repository_slug: str) -> dict[str, object]:
        return _clean_repository_settings()

    monkeypatch.setattr(protection, "fetch_repository_settings", clean_settings)
    monkeypatch.setattr(
        protection,
        "fetch_branch_protection",
        lambda *, repository_slug, branch_name: _clean_protection(
            linear_history=(branch_name == "daily")
        ),
    )
    exit_code = protection.run(arguments=argparse.Namespace())
    assert exit_code == EXIT_CODE_SUCCESS
