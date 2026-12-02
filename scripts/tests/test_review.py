"""Tests for the review bundle scripts/review.py (ADR-0008 H1)."""

from typing import TYPE_CHECKING

import pytest

from scripts import review, session
from scripts._shared import EXIT_CODE_CRITERIA_UNMET, ModelProfile

if TYPE_CHECKING:
    from pathlib import Path


REVIEW_ROUTING_TABLE = {
    "profiles": {
        "core": {"model": "large", "thinking": "high"},
        "mechanical": {"model": "small", "thinking": "low"},
    },
    "review": {
        "core_profile": "core",
        "mechanical_profile": "mechanical",
        "hard_labels": ["area:kernel", "area:auth"],
        "hard_path_patterns": ["src/domain/*", "server/*"],
        "mechanical_path_patterns": ["docs/*", "*.md", "*.toml"],
    },
}


def _write_component(directory: Path, name: str, content: str) -> Path:
    """Write one bundle component file into the temporary directory."""
    component_path = directory / name
    component_path.write_text(content, encoding="utf-8")
    return component_path


def test_render_bundle_includes_engineering_rules(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The engineering rules document sits between the rules and the ADRs."""
    rules_path = _write_component(tmp_path, name="rules.md", content="RULES")
    engineering_path = _write_component(
        tmp_path, name="engineering-rules.md", content="ENGINEERING"
    )
    monkeypatch.setattr(review, "RULES_DOCUMENT_PATH", rules_path)
    monkeypatch.setattr(review, "ENGINEERING_RULES_DOCUMENT_PATH", engineering_path)
    bundle = review.render_bundle(
        diff_text="DIFF",
        description_text="SPECIFICATION",
        decisions=[("adr 0008", "DECISION")],
    )
    assert bundle == "\n\n---\n\n".join(
        [
            "## RULES AND CHECKLIST\n\nRULES",
            "## ENGINEERING RULES AND CHECKLIST\n\nENGINEERING",
            "## DECISION - adr 0008\n\nDECISION",
            "## PULL REQUEST GOAL\n\nSPECIFICATION",
            "## DIFF UNDER REVIEW\n\nDIFF",
        ]
    )


def test_render_bundle_places_the_commit_between_goal_and_diff(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The commit under review sits between the PR goal and the diff."""
    rules_path = _write_component(tmp_path, name="rules.md", content="RULES")
    engineering_path = _write_component(
        tmp_path, name="engineering-rules.md", content="ENGINEERING"
    )
    monkeypatch.setattr(review, "RULES_DOCUMENT_PATH", rules_path)
    monkeypatch.setattr(review, "ENGINEERING_RULES_DOCUMENT_PATH", engineering_path)
    bundle = review.render_bundle(
        diff_text="DIFF",
        description_text="GOAL",
        decisions=[],
        commit_section="Commit abc123\n\nfix: one idea",
    )
    assert bundle == "\n\n---\n\n".join(
        [
            "## RULES AND CHECKLIST\n\nRULES",
            "## ENGINEERING RULES AND CHECKLIST\n\nENGINEERING",
            "## PULL REQUEST GOAL\n\nGOAL",
            "## COMMIT UNDER REVIEW\n\nCommit abc123\n\nfix: one idea",
            "## DIFF UNDER REVIEW\n\nDIFF",
        ]
    )


def test_render_bundle_refuses_a_missing_engineering_document(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A missing engineering rules document fails loudly instead of skipping."""
    rules_path = _write_component(tmp_path, name="rules.md", content="RULES")
    monkeypatch.setattr(review, "RULES_DOCUMENT_PATH", rules_path)
    monkeypatch.setattr(review, "ENGINEERING_RULES_DOCUMENT_PATH", tmp_path / "missing.md")
    with pytest.raises(SystemExit) as exit_information:
        review.render_bundle(diff_text="DIFF", description_text="SPECIFICATION", decisions=[])
    assert exit_information.value.code == EXIT_CODE_CRITERIA_UNMET


def test_extract_cited_paths_picks_backticked_paths_only() -> None:
    """Plain commands and branch names are not file claims."""
    goal = (
        "Run `make check` on `feat/6`; the rule lives in `docs/rules.md`"
        " and the driver in `scripts/review.py`."
    )
    assert review.extract_cited_paths(goal_text=goal) == ["docs/rules.md", "scripts/review.py"]


def test_extract_landed_issue_claims_reads_the_numbers() -> None:
    """Landed claims name their issue, whatever the conjugation."""
    goal = "landed with issue #6 and lands with issue #12; a plain #9 mention stays out."
    assert review.extract_landed_issue_claims(goal_text=goal) == [6, 12]


def test_verify_goal_evidence_blocks_a_cited_path_nobody_carries(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A cited path missing from the head tree is false evidence."""
    monkeypatch.setattr(review, "run_git", lambda *, arguments: "docs/rules.md\n")
    monkeypatch.setattr(review, "fetch_issue_state", lambda **keywords: "closed")
    findings = review.verify_goal_evidence(
        goal_text="Touches `docs/rules.md`; missing `crates/store/src/contract.rs`.",
        repository_slug="owner/repository",
    )
    assert len(findings) == 1
    assert findings[0].severity is session.FindingSeverity.BLOCKING
    assert "contract.rs" in findings[0].evidence


def test_verify_goal_evidence_blocks_an_open_landed_claim(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Claiming an open item as landed blocks the merge."""
    monkeypatch.setattr(review, "run_git", lambda *, arguments: "")
    monkeypatch.setattr(review, "fetch_issue_state", lambda **keywords: "open")
    findings = review.verify_goal_evidence(
        goal_text="landed with issue #6",
        repository_slug="owner/repository",
    )
    assert len(findings) == 1
    assert "#6" in findings[0].evidence


def test_verify_goal_evidence_fails_closed_on_an_unverifiable_claim(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An unfetchable state is never a pass."""
    monkeypatch.setattr(review, "run_git", lambda *, arguments: "")
    monkeypatch.setattr(review, "fetch_issue_state", lambda **keywords: None)
    findings = review.verify_goal_evidence(
        goal_text="landed with issue #6",
        repository_slug="owner/repository",
    )
    assert len(findings) == 1
    assert "unverifiable" in findings[0].evidence


def test_verify_goal_evidence_passes_true_claims(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A carried path and a closed landed claim find nothing."""
    monkeypatch.setattr(review, "run_git", lambda *, arguments: "docs/rules.md\n")
    monkeypatch.setattr(review, "fetch_issue_state", lambda **keywords: "closed")
    assert (
        review.verify_goal_evidence(
            goal_text="Touches `docs/rules.md`; landed with issue #6.",
            repository_slug="owner/repository",
        )
        == []
    )


def _blocking_goal_finding() -> session.ReviewFinding:
    return session.ReviewFinding(
        severity=session.FindingSeverity.BLOCKING,
        file="docs/rules.md",
        line=1,
        rule="Checklist §5",
        evidence="A cited path nobody carries.",
    )


def _empty_commit_review() -> review.CommitReview:
    return review.CommitReview(
        sha="0" * 40,
        subject="test: a commit",
        findings=[],
        counts=session.count_by_severity(findings=[]),
    )


def test_render_report_payload_counts_goal_findings_as_blocking() -> None:
    """Goal findings land in the report's top-level blocking_count."""
    payload = review.render_report_payload(
        commit_reviews=[_empty_commit_review()],
        goal_findings=[_blocking_goal_finding()],
        reviewer_model="large",
        pull_request_number=41,
        head_sha="abc123",
    )
    assert payload["blocking_count"] == 1
    assert payload["goal_findings"] == [
        {
            "severity": "BLOCKING",
            "file": "docs/rules.md",
            "line": 1,
            "rule": "Checklist §5",
            "evidence": "A cited path nobody carries.",
        }
    ]


def test_render_report_payload_carries_its_own_binding() -> None:
    """The report names the pull request and the head it covers (issue #41)."""
    payload = review.render_report_payload(
        commit_reviews=[],
        goal_findings=[],
        reviewer_model="large",
        pull_request_number=41,
        head_sha="abc123def456",
    )
    assert payload["pr_number"] == 41
    assert payload["head_sha"] == "abc123def456"


def test_render_review_comment_renders_the_goal_evidence_section() -> None:
    """The comment carries a driver-verified goal section when findings exist."""
    comment = review.render_review_comment(
        commit_reviews=[_empty_commit_review()],
        goal_findings=[_blocking_goal_finding()],
        reviewer_model="large",
        profile_note="core",
        pull_request_number=41,
        head_sha="abc123",
    )
    assert "Pull request goal evidence (driver-verified)" in comment
    assert "**BLOCKING** 1" in comment


def test_render_review_comment_declares_the_reviewed_head() -> None:
    """The posted report names the head it covers; the merge driver reads it back."""
    comment = review.render_review_comment(
        commit_reviews=[],
        goal_findings=[],
        reviewer_model="large",
        profile_note="core",
        pull_request_number=41,
        head_sha="abc123def456",
    )
    assert "Pull request #41, reviewed head: `abc123def456`." in comment


def test_resolve_reviewer_profile_forces_core_on_hard_labels() -> None:
    """A hard label forces the core profile even on a mechanical surface."""
    profile = review.resolve_reviewer_profile(
        label_names={"area:kernel"},
        paths=["docs/rules.md"],
        routing_table=REVIEW_ROUTING_TABLE,
    )
    assert profile == ModelProfile(name="core", model="large", thinking="high")


def test_resolve_reviewer_profile_forces_core_on_hard_paths() -> None:
    """A hard touched path forces the core profile whatever the labels."""
    profile = review.resolve_reviewer_profile(
        label_names={"area:devops"},
        paths=["docs/rules.md", "src/domain/space.ts"],
        routing_table=REVIEW_ROUTING_TABLE,
    )
    assert profile is not None
    assert profile.name == "core"


def test_resolve_reviewer_profile_reviews_all_mechanical_surfaces_cheaply() -> None:
    """An all-mechanical change surface reviews on the cheap profile."""
    profile = review.resolve_reviewer_profile(
        label_names={"area:devops"},
        paths=["docs/rules.md", "pyproject.toml"],
        routing_table=REVIEW_ROUTING_TABLE,
    )
    assert profile == ModelProfile(name="mechanical", model="small", thinking="low")


def test_resolve_reviewer_profile_stays_core_on_mixed_or_empty_surfaces() -> None:
    """Mixed paths, unknown paths and empty diffs stay on the core profile."""
    mixed = review.resolve_reviewer_profile(
        label_names=set(),
        paths=["docs/rules.md", "src/unknown.ts"],
        routing_table=REVIEW_ROUTING_TABLE,
    )
    empty = review.resolve_reviewer_profile(
        label_names=set(),
        paths=[],
        routing_table=REVIEW_ROUTING_TABLE,
    )
    assert mixed is not None
    assert mixed.name == "core"
    assert empty is not None
    assert empty.name == "core"


def test_resolve_reviewer_profile_without_a_table_is_unrouted() -> None:
    """No routing table (or an incomplete section) means unrouted, never a guess."""
    assert (
        review.resolve_reviewer_profile(
            label_names={"area:auth"},
            paths=["server/routes.ts"],
            routing_table=None,
        )
        is None
    )
    assert (
        review.resolve_reviewer_profile(
            label_names=set(),
            paths=[],
            routing_table={"review": {}},
        )
        is None
    )


def test_render_review_comment_names_the_reviewing_model() -> None:
    """The posted report names the model and profile that produced it."""
    comment = review.render_review_comment(
        commit_reviews=[],
        goal_findings=[],
        reviewer_model="small",
        profile_note="mechanical",
        pull_request_number=41,
        head_sha="abc123",
    )
    assert "Reviewer model: `small` (profile: mechanical)." in comment
