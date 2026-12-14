"""Tests for the review bundle gabarit/review.py (ADR-0008 H1)."""

import argparse
import json
from typing import TYPE_CHECKING

import pytest

from gabarit import probe, review, session
from gabarit._shared import EXIT_CODE_CRITERIA_UNMET, EXIT_CODE_SUCCESS, ModelProfile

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
        " and the driver in `gabarit/review.py`."
    )
    assert review.extract_cited_paths(goal_text=goal) == ["docs/rules.md", "gabarit/review.py"]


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
    assert findings[0].rule == review.GOAL_FINDING_RULE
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


def _goal_finding() -> session.ReviewFinding:
    return session.ReviewFinding(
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
    )


def test_render_report_payload_counts_goal_findings() -> None:
    """Goal findings land in the report's top-level finding_count."""
    payload = review.render_report_payload(
        commit_reviews=[_empty_commit_review()],
        goal_findings=[_goal_finding()],
        composition_findings=[],
        refused_findings=[],
        reviewer_model="large",
        pull_request_number=41,
        head_sha="abc123",
    )
    assert payload["finding_count"] == 1
    assert payload["refused_findings"] == []
    assert payload["goal_findings"] == [
        {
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
        composition_findings=[],
        refused_findings=[],
        reviewer_model="large",
        pull_request_number=41,
        head_sha="abc123def456",
    )
    assert payload["pr_number"] == 41
    assert payload["head_sha"] == "abc123def456"


def test_render_review_comment_renders_the_goal_evidence_section() -> None:
    """The comment carries a driver-verified goal section when findings exist."""
    comment = review.render_review_comment(
        report=review.ReviewReportContext(
            commit_reviews=[_empty_commit_review()],
            goal_findings=[_goal_finding()],
            composition_findings=[],
            refused_findings=[],
            reviewer_model="large",
            profile_note="core",
            pull_request_number=41,
            head_sha="abc123",
            walk_base_sha="0" * 40,
        ),
    )
    assert "Pull request goal evidence (driver-verified)" in comment
    assert "**Findings**: 1" in comment


def test_render_review_comment_declares_the_reviewed_head() -> None:
    """The posted report names the head it covers; the merge driver reads it back."""
    comment = review.render_review_comment(
        report=review.ReviewReportContext(
            commit_reviews=[],
            goal_findings=[],
            composition_findings=[],
            refused_findings=[],
            reviewer_model="large",
            profile_note="core",
            pull_request_number=41,
            head_sha="abc123def456",
            walk_base_sha="0" * 40,
        ),
    )
    assert "Pull request #41, reviewed head: `abc123def456`." in comment


def test_render_review_comment_declares_the_reviewed_walk() -> None:
    """The posted report names the base-to-head walk; the sync gate reads it back."""
    base_sha = "0" * 39 + "1"
    comment = review.render_review_comment(
        report=review.ReviewReportContext(
            commit_reviews=[_empty_commit_review()],
            goal_findings=[],
            composition_findings=[],
            refused_findings=[],
            reviewer_model="large",
            profile_note="core",
            pull_request_number=41,
            head_sha="abc123def456",
            walk_base_sha=base_sha,
        ),
    )
    assert f"Reviewed walk: `{base_sha}...abc123def456` (1 commit(s))." in comment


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
        report=review.ReviewReportContext(
            commit_reviews=[],
            goal_findings=[],
            composition_findings=[],
            refused_findings=[],
            reviewer_model="small",
            profile_note="mechanical",
            pull_request_number=41,
            head_sha="abc123",
            walk_base_sha="0" * 40,
        ),
    )
    assert "Reviewer model: `small` (profile: mechanical)." in comment


def _walk_entry(sha: str, subject: str, message: str) -> review.CommitWalkEntry:
    """One walk entry, oldest first by construction in every caller."""
    return review.CommitWalkEntry(sha=sha, subject=subject, message=message)


def _finding(*, rule: str, evidence: str) -> session.ReviewFinding:
    """One finding at a fixed place, for count and supersession tests."""
    return session.ReviewFinding(
        file="gabarit/probe.py",
        line=10,
        rule=rule,
        evidence=evidence,
    )


def _commit_review(
    *, sha: str, subject: str, findings: list[session.ReviewFinding]
) -> review.CommitReview:
    """One commit review, as the driver builds them."""
    return review.CommitReview(
        sha=sha,
        subject=subject,
        findings=findings,
    )


def test_render_bundle_uses_the_composition_section_title(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The composition bundle labels its section for what it is: the walk."""
    rules_path = _write_component(tmp_path, name="rules.md", content="RULES")
    engineering_path = _write_component(
        tmp_path, name="engineering-rules.md", content="ENGINEERING"
    )
    monkeypatch.setattr(review, "RULES_DOCUMENT_PATH", rules_path)
    monkeypatch.setattr(review, "ENGINEERING_RULES_DOCUMENT_PATH", engineering_path)
    bundle = review.render_bundle(
        diff_text="WHOLE DIFF",
        description_text="GOAL",
        decisions=[],
        commit_section="Commit walk",
        commit_section_title=review.COMPOSITION_SECTION_TITLE,
    )
    assert "## COMMIT WALK AND PER-COMMIT FINDINGS\n\nCommit walk" in bundle
    assert "COMMIT UNDER REVIEW" not in bundle


def test_build_composition_bundle_walks_the_sequence_with_indexed_findings(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The composition bundle carries the walk, the findings, the whole diff."""
    rules_path = _write_component(tmp_path, name="rules.md", content="RULES")
    engineering_path = _write_component(
        tmp_path, name="engineering-rules.md", content="ENGINEERING"
    )
    monkeypatch.setattr(review, "RULES_DOCUMENT_PATH", rules_path)
    monkeypatch.setattr(review, "ENGINEERING_RULES_DOCUMENT_PATH", engineering_path)
    sha_one = "1" * 40
    sha_two = "2" * 40
    oversized = _finding(
        rule="D5",
        evidence="An oversized commit.",
    )
    expected_walk = (
        "## COMMIT WALK AND PER-COMMIT FINDINGS\n\n"
        f"Commit {sha_one}\n\nfeat: one\n\nThe first idea.\n\n"
        "- finding 0: gabarit/probe.py:10 - D5"
        " - An oversized commit.\n\n"
        f"Commit {sha_two}\n\nfix: two\n\nThe second idea.\n\n"
        "- (no per-commit findings)"
    )
    bundle = review.build_composition_bundle(
        goal_text="GOAL",
        walk=[
            _walk_entry(sha=sha_one, subject="feat: one", message="feat: one\n\nThe first idea."),
            _walk_entry(sha=sha_two, subject="fix: two", message="fix: two\n\nThe second idea."),
        ],
        commit_reviews=[
            _commit_review(sha=sha_one, subject="feat: one", findings=[oversized]),
            _commit_review(sha=sha_two, subject="fix: two", findings=[]),
        ],
        full_diff_text="WHOLE DIFF",
        decisions=[],
    )
    assert bundle == "\n\n---\n\n".join(
        [
            "## RULES AND CHECKLIST\n\nRULES",
            "## ENGINEERING RULES AND CHECKLIST\n\nENGINEERING",
            "## PULL REQUEST GOAL\n\nGOAL",
            expected_walk,
            "## DIFF UNDER REVIEW\n\nWHOLE DIFF",
        ]
    )


def test_apply_supersessions_marks_the_finding_and_it_stops_counting() -> None:
    """A resolved supersession annotates the finding; it stops counting."""
    oversized = _finding(
        rule="D5",
        evidence="An oversized commit.",
    )
    supersession = session.Supersession(
        commit="1" * 40,
        finding_index=0,
        evidence="Commit 222222 dissolves it at head.",
    )
    rebuilt, superseded_count = review.apply_supersessions(
        commit_reviews=[_commit_review(sha="1" * 40, subject="feat: one", findings=[oversized])],
        supersessions=[supersession],
    )
    assert superseded_count == 1
    assert rebuilt[0].findings[0].superseded_evidence == "Commit 222222 dissolves it at head."
    assert session.count_standing_findings(findings=rebuilt[0].findings) == 0


def test_apply_supersessions_fails_closed_on_an_unresolvable_reference() -> None:
    """An unknown commit or an out-of-range index warns; the finding stands."""
    oversized = _finding(
        rule="D5",
        evidence="An oversized commit.",
    )
    unknown_commit = session.Supersession(
        commit="9" * 40,
        finding_index=0,
        evidence="No such commit.",
    )
    out_of_range = session.Supersession(
        commit="1" * 40,
        finding_index=3,
        evidence="No such finding.",
    )
    rebuilt, superseded_count = review.apply_supersessions(
        commit_reviews=[_commit_review(sha="1" * 40, subject="feat: one", findings=[oversized])],
        supersessions=[unknown_commit, out_of_range],
    )
    assert superseded_count == 0
    assert rebuilt[0].findings[0].superseded_evidence is None
    assert session.count_standing_findings(findings=rebuilt[0].findings) == 1


def test_apply_supersessions_keeps_the_first_supersession() -> None:
    """A finding superseded twice keeps the first superseding evidence."""
    oversized = _finding(
        rule="D5",
        evidence="An oversized commit.",
    )
    first = session.Supersession(commit="1" * 40, finding_index=0, evidence="First evidence.")
    second = session.Supersession(commit="1" * 40, finding_index=0, evidence="Second evidence.")
    rebuilt, superseded_count = review.apply_supersessions(
        commit_reviews=[_commit_review(sha="1" * 40, subject="feat: one", findings=[oversized])],
        supersessions=[first, second],
    )
    assert superseded_count == 1
    assert rebuilt[0].findings[0].superseded_evidence == "First evidence."


def test_render_report_payload_counts_only_standing_findings() -> None:
    """Superseded findings stay listed but leave every gate count (issue #50)."""
    superseded = session.ReviewFinding(
        file="gabarit/probe.py",
        line=10,
        rule="D5",
        evidence="An oversized commit.",
        superseded_evidence="Resolved at head",
    )
    standing = _finding(
        rule="D7",
        evidence="A trailing blank line.",
    )
    commit_review = review.CommitReview(
        sha="1" * 40,
        subject="feat: one",
        findings=[superseded, standing],
    )
    composition = session.ReviewFinding(
        file="docs/rules.md",
        line=5,
        rule="R8",
        evidence="No split proposal in the goal.",
    )
    payload = review.render_report_payload(
        commit_reviews=[commit_review],
        goal_findings=[],
        composition_findings=[composition],
        refused_findings=[],
        reviewer_model="large",
        pull_request_number=50,
        head_sha="abc123",
    )
    assert payload["finding_count"] == 2
    assert payload["superseded_count"] == 1
    assert payload["refused_findings"] == []
    assert payload["commits"] == [
        {
            "sha": "1" * 40,
            "subject": "feat: one",
            "findings": [
                {
                    "file": "gabarit/probe.py",
                    "line": 10,
                    "rule": "D5",
                    "evidence": "An oversized commit.",
                    "superseded_evidence": "Resolved at head",
                },
                {
                    "file": "gabarit/probe.py",
                    "line": 10,
                    "rule": "D7",
                    "evidence": "A trailing blank line.",
                },
            ],
        }
    ]
    assert payload["composition_findings"] == [
        {
            "file": "docs/rules.md",
            "line": 5,
            "rule": "R8",
            "evidence": "No split proposal in the goal.",
        }
    ]


def test_render_review_comment_closes_with_the_composition_pass_section() -> None:
    """The summary names the pass and the comment carries its section, always."""
    comment = review.render_review_comment(
        report=review.ReviewReportContext(
            commit_reviews=[_empty_commit_review()],
            goal_findings=[],
            composition_findings=[],
            refused_findings=[],
            reviewer_model="large",
            profile_note="core",
            pull_request_number=50,
            head_sha="abc123",
            walk_base_sha="0" * 40,
        ),
    )
    assert "plus one composition pass over the walk" in comment
    assert f"### {review.COMPOSITION_SECTION_LABEL}" in comment
    assert "0 finding(s), 0 superseded at head." in comment


def test_render_review_comment_annotates_superseded_findings() -> None:
    """A superseded finding renders with its head evidence, on the record."""
    superseded = session.ReviewFinding(
        file="gabarit/probe.py",
        line=10,
        rule="D5",
        evidence="An oversized commit.",
        superseded_evidence="Resolved at head",
    )
    commit_review = review.CommitReview(
        sha="1" * 40,
        subject="feat: one",
        findings=[superseded],
    )
    comment = review.render_review_comment(
        report=review.ReviewReportContext(
            commit_reviews=[commit_review],
            goal_findings=[],
            composition_findings=[],
            refused_findings=[],
            reviewer_model="large",
            profile_note="core",
            pull_request_number=50,
            head_sha="abc123",
            walk_base_sha="0" * 40,
        ),
    )
    assert "Superseded at head: Resolved at head. Original: An oversized commit." in comment
    assert "0 finding(s), 1 superseded at head." in comment
    assert "**Findings**: 0" in comment


def test_the_closure_refuses_a_finding_that_cites_no_rule() -> None:
    """A ruleless finding is refused and named, never counted (ADR-0026)."""
    finding = session.ReviewFinding(
        file="gabarit/probe.py",
        line=10,
        rule="",
        evidence="Something felt wrong.",
    )
    accepted, refused = review.enforce_finding_closure(
        findings=[finding],
        diff_paths=["gabarit/probe.py"],
    )
    assert accepted == []
    assert len(refused) == 1
    assert "cites no rule" in refused[0]


def test_the_closure_refuses_a_finding_outside_the_diff() -> None:
    """A finding anchored outside the diff under review is refused (ADR-0026)."""
    finding = session.ReviewFinding(
        file="docs/other.md",
        line=3,
        rule="D7",
        evidence="A trailing blank line.",
    )
    accepted, refused = review.enforce_finding_closure(
        findings=[finding],
        diff_paths=["gabarit/probe.py"],
    )
    assert accepted == []
    assert len(refused) == 1
    assert "outside the diff" in refused[0]


def test_the_closure_keeps_a_finding_with_a_rule_on_the_diff() -> None:
    """A rule-citing finding anchored on the diff passes the closure unchanged."""
    finding = session.ReviewFinding(
        file="gabarit/probe.py",
        line=10,
        rule="D7",
        evidence="A trailing blank line.",
    )
    accepted, refused = review.enforce_finding_closure(
        findings=[finding],
        diff_paths=["gabarit/probe.py", "docs/rules.md"],
    )
    assert accepted == [finding]
    assert refused == []


def test_render_bundle_places_the_slot_memory_between_the_commit_and_its_diff(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The frozen memory sits between the commit and the diff it judges."""
    rules_path = _write_component(tmp_path, name="rules.md", content="RULES")
    engineering_path = _write_component(
        tmp_path, name="engineering-rules.md", content="ENGINEERING"
    )
    monkeypatch.setattr(review, "RULES_DOCUMENT_PATH", rules_path)
    monkeypatch.setattr(review, "ENGINEERING_RULES_DOCUMENT_PATH", engineering_path)
    bundle = review.render_bundle(
        diff_text="THE DIFF",
        description_text="GOAL",
        decisions=[],
        commit_section="Commit abc",
        memory_section="## " + review.MEMORY_SECTION_TITLE,
    )
    assert bundle.index("COMMIT UNDER REVIEW") < bundle.index(review.MEMORY_SECTION_TITLE)
    assert bundle.index(review.MEMORY_SECTION_TITLE) < bundle.index("DIFF UNDER REVIEW")


def test_build_commit_bundle_carries_the_slot_memory(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The commit bundle freezes the memory in when the driver provides it."""
    rules_path = _write_component(tmp_path, name="rules.md", content="RULES")
    engineering_path = _write_component(
        tmp_path, name="engineering-rules.md", content="ENGINEERING"
    )
    monkeypatch.setattr(review, "RULES_DOCUMENT_PATH", rules_path)
    monkeypatch.setattr(review, "ENGINEERING_RULES_DOCUMENT_PATH", engineering_path)
    bundle_with_memory = review.build_commit_bundle(
        goal_text="GOAL",
        commit_sha="abc",
        commit_message_text="feat: one",
        commit_diff_text="THE DIFF",
        decisions=[],
        slot_memory_text="## " + review.MEMORY_SECTION_TITLE,
    )
    assert review.MEMORY_SECTION_TITLE in bundle_with_memory
    bundle_without_memory = review.build_commit_bundle(
        goal_text="GOAL",
        commit_sha="abc",
        commit_message_text="feat: one",
        commit_diff_text="THE DIFF",
        decisions=[],
    )
    assert review.MEMORY_SECTION_TITLE not in bundle_without_memory


def test_render_birth_verdict_comment_carries_no_gate_lines() -> None:
    """The birth verdict is readable on the record but gates nothing."""
    comment = review.render_birth_verdict_comment(
        pull_request_number=50,
        commit_review=review.CommitReview(
            sha="2" * 40,
            subject="feat: one idea",
            findings=[
                session.ReviewFinding(
                    file="gabarit/probe.py",
                    line=10,
                    rule="D5",
                    evidence="An oversized commit.",
                )
            ],
        ),
        refused_findings=["a finding cites no rule"],
    )
    assert comment.startswith(review.BIRTH_VERDICT_HEADER)
    assert "Findings of commit 222222222222" in comment
    assert "A trailing blank" not in comment
    assert "An oversized commit." in comment
    assert "### Refused findings (not counted, ADR-0026)" in comment
    assert "birth verdict, not a review report" in comment
    assert "## Reviewer agent report" not in comment
    assert "reviewed head:" not in comment
    assert "Reviewed walk:" not in comment
    assert f"Reviewed commit: `{'2' * 40}`" in comment


def _patch_birth_edges(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> list[str]:
    """Patch the birth review's edges; return the posted comments."""
    posted: list[str] = []
    monkeypatch.setattr(review, "resolve_repository_slug", lambda: "owner/repo")
    monkeypatch.setattr(review, "RULES_DOCUMENT_PATH", _write_component(tmp_path, "rules.md", "R"))
    monkeypatch.setattr(
        review,
        "ENGINEERING_RULES_DOCUMENT_PATH",
        _write_component(tmp_path, "engineering-rules.md", "E"),
    )
    monkeypatch.setattr(review, "REVIEW_DIRECTORY", tmp_path / "review")
    monkeypatch.setattr(
        review,
        "fetch_pull_request",
        lambda *, repository_slug, pull_request_number: {
            "title": "The title",
            "body": "The goal body",
            "base": {"ref": "daily"},
            "labels": [],
        },
    )
    monkeypatch.setattr(review, "touched_paths", lambda *, base_ref: [])
    monkeypatch.setattr(review, "load_routing_table", lambda: {})
    monkeypatch.setattr(session, "load_model_name", lambda: "")
    monkeypatch.setattr(
        review,
        "run_git",
        lambda *, arguments: {
            ("rev-parse", "HEAD"): "2" * 40,
            ("status", "--porcelain"): "",
        }.get(tuple(arguments), ""),
    )
    monkeypatch.setattr(review, "commit_subject", lambda *, commit_sha: "feat: one idea")
    monkeypatch.setattr(probe, "commit_changed_lines", lambda *, commit: 0)
    monkeypatch.setattr(
        review,
        "commit_message",
        lambda *, commit_sha: "feat: one idea\n\nThe body.",
    )
    monkeypatch.setattr(review, "commit_diff", lambda *, commit_sha: "THE DIFF")
    monkeypatch.setattr(review, "commit_touched_paths", lambda *, commit_sha: ["gabarit/probe.py"])
    monkeypatch.setattr(
        session,
        "run_reviewer_session",
        lambda *, model_name, bundle_path, session_directory: "ANSWER",
    )
    monkeypatch.setattr(
        review,
        "post_comment_body",
        lambda *, pull_request_number, comment_text: posted.append(comment_text),
    )
    return posted


def test_run_birth_review_posts_the_verdict_and_fails_on_findings(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A finding-bearing commit posts its birth verdict and fails (exit 1)."""
    posted = _patch_birth_edges(monkeypatch, tmp_path)
    monkeypatch.setattr(
        session,
        "evaluate_answer",
        lambda *, answer_text: [
            session.ReviewFinding(
                file="gabarit/probe.py",
                line=10,
                rule="D5",
                evidence="An oversized commit.",
            )
        ],
    )
    exit_code = review.run_birth_review(
        arguments=argparse.Namespace(pr_number=50),
    )
    assert exit_code == EXIT_CODE_CRITERIA_UNMET
    assert len(posted) == 1
    assert posted[0].startswith(review.BIRTH_VERDICT_HEADER)
    assert "An oversized commit." in posted[0]


def test_run_birth_review_returns_zero_on_a_clean_commit(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A clean commit posts a zero-findings birth verdict and exits zero."""
    posted = _patch_birth_edges(monkeypatch, tmp_path)
    monkeypatch.setattr(session, "evaluate_answer", lambda *, answer_text: [])
    exit_code = review.run_birth_review(
        arguments=argparse.Namespace(pr_number=50),
    )
    assert exit_code == EXIT_CODE_SUCCESS
    assert len(posted) == 1
    assert "Zero findings." in posted[0]


def test_run_birth_review_refuses_a_dirty_tree(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """An unassembled commit is refused before any session runs (exit 3)."""
    _patch_birth_edges(monkeypatch, tmp_path)
    monkeypatch.setattr(
        review,
        "run_git",
        lambda *, arguments: {
            ("rev-parse", "HEAD"): "2" * 40,
            ("status", "--porcelain"): " M gabarit/probe.py",
        }.get(tuple(arguments), ""),
    )
    monkeypatch.setattr(session, "run_reviewer_session", None)
    exit_code = review.run_birth_review(
        arguments=argparse.Namespace(pr_number=50),
    )
    assert exit_code == 3


def test_parse_birth_verdict_comment_round_trips() -> None:
    """The driver parses back the birth verdict, bound by full SHA."""
    comment = review.render_birth_verdict_comment(
        pull_request_number=50,
        commit_review=review.CommitReview(
            sha="2" * 40,
            subject="feat: one idea",
            findings=[
                session.ReviewFinding(
                    file="gabarit/probe.py",
                    line=10,
                    rule="D5",
                    evidence="An oversized commit.",
                )
            ],
        ),
        refused_findings=[],
    )
    parsed = review.parse_birth_verdict_comment(comment_body=comment)
    assert parsed is not None
    sha, findings = parsed
    assert sha == "2" * 40
    assert len(findings) == 1
    assert findings[0].file == "gabarit/probe.py"
    assert findings[0].rule == "D5"
    assert review.parse_birth_verdict_comment(comment_body="## Not a verdict") is None


def test_extract_birth_verdicts_collects_by_sha() -> None:
    """The registry's birth verdicts land in one dict keyed by full SHA."""
    comment = {
        "body": review.render_birth_verdict_comment(
            pull_request_number=50,
            commit_review=review.CommitReview(
                sha="2" * 40,
                subject="feat: one idea",
                findings=[],
            ),
            refused_findings=[],
        )
    }
    noise = {"body": "## Reviewer agent report\n\nNot a birth verdict."}
    verdicts = review.extract_birth_verdicts(comments=[noise, comment])
    assert list(verdicts) == ["2" * 40]
    assert verdicts["2" * 40] == []


def test_render_bundle_carries_the_gate_record_between_goal_and_commit(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The gate record renders between the goal and the commit when present."""
    rules_path = _write_component(tmp_path, name="rules.md", content="RULES")
    engineering_path = _write_component(
        tmp_path, name="engineering-rules.md", content="ENGINEERING"
    )
    monkeypatch.setattr(review, "RULES_DOCUMENT_PATH", rules_path)
    monkeypatch.setattr(review, "ENGINEERING_RULES_DOCUMENT_PATH", engineering_path)
    bundle = review.render_bundle(
        diff_text="DIFF",
        description_text="SPECIFICATION",
        decisions=[],
        commit_section="COMMIT",
        gate_record_text="RECORD",
    )
    assert bundle == "\n\n---\n\n".join(
        [
            "## RULES AND CHECKLIST\n\nRULES",
            "## ENGINEERING RULES AND CHECKLIST\n\nENGINEERING",
            "## PULL REQUEST GOAL\n\nSPECIFICATION",
            "## GATE RECORD\n\nRECORD",
            "## COMMIT UNDER REVIEW\n\nCOMMIT",
            "## DIFF UNDER REVIEW\n\nDIFF",
        ]
    )


def test_the_gate_record_enters_only_when_it_attests_the_head(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A stale, broken or missing record stays out of the bundle."""
    record_path = tmp_path / "last-run.json"
    monkeypatch.setattr(review, "GATE_RECORD_PATH", record_path)
    record = {
        "tier": "full",
        "head": "abc123",
        "gates": [
            {
                "gate_id": "english-only",
                "tier": "fast",
                "flavor": "agnostic",
                "status": "green",
                "duration_seconds": 0.2,
                "detail": "",
            }
        ],
    }
    record_path.write_text(json.dumps(record), encoding="utf-8")
    gate_record_text = review.read_gate_record_for_head(head_sha="abc123")
    assert gate_record_text is not None
    assert "Local machine gate run (tier full), attesting this head:" in gate_record_text
    assert "- english-only [green] tier fast" in gate_record_text
    assert review.read_gate_record_for_head(head_sha="stale") is None
    record_path.write_text("{broken", encoding="utf-8")
    assert review.read_gate_record_for_head(head_sha="abc123") is None
    record_path.unlink()
    assert review.read_gate_record_for_head(head_sha="abc123") is None


def test_the_reviewer_session_command_trusts_the_project(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The headless reviewer runs with --trust so the project's .vibe
    config (model aliases) is honored in programmatic mode; the cwd is
    inside the repository, and without trust the config is ignored."""
    captured: list[list[str]] = []

    def fake_run(command: list[str], **kwargs: object) -> object:
        captured.append(command)
        answer = json.dumps([{"role": "assistant", "content": "clean"}])
        return type("Completed", (), {"returncode": 0, "stdout": answer, "stderr": ""})()

    monkeypatch.setattr("gabarit.session.subprocess.run", fake_run)
    bundle = tmp_path / "bundle.md"
    bundle.write_text("bundle", encoding="utf-8")
    session.run_headless_session(
        model_name="large-medium",
        bundle_path=bundle,
        system_prompt_text="system",
        prompt_text="prompt",
        session_directory=tmp_path / "session",
    )
    assert captured, "the reviewer session never spawned"
    assert session.SESSION_TRUST_FLAG == "--trust"
    assert session.SESSION_TRUST_FLAG in captured[0]


def _refusal_for_check_runs(*, check_runs: list[dict[str, object]]) -> str | None:
    """Preconditions with everything satisfied except the CI checks."""
    return review.review_preconditions_refusal(
        head_sha="abc123",
        local_head="abc123",
        pending_changes="",
        check_runs=check_runs,
        base_ref="daily",
    )


def test_preconditions_allow_ci_still_running() -> None:
    """queued/pending/in_progress check runs do not refuse the review:
    the walk runs in parallel with CI; the merge gate stays hard."""
    for status in ("queued", "pending", "in_progress"):
        check_runs: list[dict[str, object]] = [
            {"name": "quality gate", "status": status, "conclusion": None},
        ]
        reason = _refusal_for_check_runs(check_runs=check_runs)
        assert reason is None, f"status {status} must not refuse the review"


def test_preconditions_allow_green_ci() -> None:
    """Completed-with-success check runs let the review start."""
    check_runs: list[dict[str, object]] = [
        {"name": "quality gate", "status": "completed", "conclusion": "success"},
    ]
    assert _refusal_for_check_runs(check_runs=check_runs) is None


def test_preconditions_refuse_a_failed_ci_check() -> None:
    """A completed check run without success still refuses (exit 3)."""
    check_runs: list[dict[str, object]] = [
        {"name": "quality gate", "status": "completed", "conclusion": "failure"},
    ]
    reason = _refusal_for_check_runs(check_runs=check_runs)
    assert reason is not None
    assert "did not succeed" in reason


def test_preconditions_refuse_a_completed_check_without_conclusion() -> None:
    """A completed run with no conclusion is not a success: refused."""
    check_runs: list[dict[str, object]] = [
        {"name": "quality gate", "status": "completed", "conclusion": None},
    ]
    reason = _refusal_for_check_runs(check_runs=check_runs)
    assert reason is not None
    assert "did not succeed" in reason


def test_preconditions_refuse_when_no_check_runs_exist() -> None:
    """No check runs at all on the head is still a refusal."""
    reason = _refusal_for_check_runs(check_runs=[])
    assert reason is not None
    assert "no CI check runs" in reason


def test_commit_size_refusal_allows_a_commit_within_the_budget(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A commit inside R8's budget neither warns nor refuses."""
    monkeypatch.setattr(probe, "commit_changed_lines", lambda *, commit: 500)
    monkeypatch.setattr(review, "commit_subject", lambda *, commit_sha: "one idea")
    assert review.commit_size_refusal(commit_shas=["a" * 40]) is None


def test_commit_size_refusal_warns_over_the_budget(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Over R8's budget the walk proceeds, the warning on the record."""
    monkeypatch.setattr(probe, "commit_changed_lines", lambda *, commit: 700)
    monkeypatch.setattr(review, "commit_subject", lambda *, commit_sha: "one idea")
    assert review.commit_size_refusal(commit_shas=["a" * 40]) is None
    assert "Size-Exception" in capsys.readouterr().out


def test_commit_size_refusal_refuses_over_twice_the_budget(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Over twice R8's budget the review is refused before any session."""
    monkeypatch.setattr(probe, "commit_changed_lines", lambda *, commit: 1001)
    monkeypatch.setattr(review, "commit_subject", lambda *, commit_sha: "one idea")
    reason = review.commit_size_refusal(commit_shas=["a" * 40])
    assert reason is not None
    assert "split the commit" in reason
    assert str(review.SIZE_REFUSAL_LINES) in reason


def _report_comment(
    *,
    walk_base_sha: str,
    commit_reviews: list[review.CommitReview],
    composition_findings: list[session.ReviewFinding] | None = None,
) -> str:
    """One aggregated report comment as the driver posts it."""
    return review.render_review_comment(
        report=review.ReviewReportContext(
            commit_reviews=commit_reviews,
            goal_findings=[],
            composition_findings=composition_findings or [],
            refused_findings=[],
            reviewer_model="large",
            profile_note="core",
            pull_request_number=50,
            head_sha=commit_reviews[-1].sha,
            walk_base_sha=walk_base_sha,
        ),
    )


def _registry(*bodies: str) -> list[dict[str, object]]:
    """One comment registry, chronological: one comment per body."""
    registry: list[dict[str, object]] = []
    for body in bodies:
        registry.append({"body": body})
    return registry


def _registry_guard(
    *,
    registry_comments: list[dict[str, object]],
    walk_base_sha: str,
    commit_shas: list[str],
) -> str | None:
    """The registry prefix guard with the reset flag off, as the default walk runs it."""
    return review.registry_rewrite_refusal(
        registry_comments=registry_comments,
        walk_base_sha=walk_base_sha,
        commit_shas=commit_shas,
        pull_request_number=50,
    )


def test_parse_report_walk_reads_the_binding_and_the_clean_slots() -> None:
    """The guard reads the last report: the walk base and, per commit, clean or faulted."""
    base_sha = "a" * 40
    clean = _commit_review(sha="1" * 40, subject="feat: one", findings=[])
    faulted = _commit_review(
        sha="2" * 40,
        subject="fix: two",
        findings=[_finding(rule="D5", evidence="An oversized commit.")],
    )
    comment = _report_comment(walk_base_sha=base_sha, commit_reviews=[clean, faulted])
    parsed = review.parse_report_walk(comment_body=comment)
    assert parsed is not None
    parsed_base, commit_slots = parsed
    assert parsed_base == base_sha
    assert commit_slots == [("111111111111", True), ("222222222222", False)]


def test_parse_report_walk_keeps_composition_findings_off_the_commit_slots() -> None:
    """A composition section is not a commit: its findings dirty no slot."""
    base_sha = "a" * 40
    clean = _commit_review(sha="1" * 40, subject="feat: one", findings=[])
    composition = session.ReviewFinding(
        file="docs/rules.md",
        line=5,
        rule="R8",
        evidence="No split proposal in the goal.",
    )
    comment = _report_comment(
        walk_base_sha=base_sha,
        commit_reviews=[clean],
        composition_findings=[composition],
    )
    parsed = review.parse_report_walk(comment_body=comment)
    assert parsed is not None
    assert parsed[1] == [("111111111111", True)]


def test_parse_report_walk_refuses_to_guess_outside_reports() -> None:
    """A non-report comment parses to nothing, never a guess."""
    assert review.parse_report_walk(comment_body="## Review driver reset\n\nVoided.") is None


def test_registry_guard_passes_without_a_report(monkeypatch: pytest.MonkeyPatch) -> None:
    """A first review has no record to defend yet."""
    monkeypatch.setattr(review, "review_reset_enabled", lambda: False)
    assert (
        _registry_guard(
            registry_comments=[],
            walk_base_sha="a" * 40,
            commit_shas=["1" * 40],
        )
        is None
    )


def test_registry_guard_passes_an_extended_clean_prefix(monkeypatch: pytest.MonkeyPatch) -> None:
    """The walk appends commits to the reviewed prefix: nothing was rewritten."""
    monkeypatch.setattr(review, "review_reset_enabled", lambda: False)
    base_sha = "a" * 40
    clean = _commit_review(sha="1" * 40, subject="feat: one", findings=[])
    report = _report_comment(walk_base_sha=base_sha, commit_reviews=[clean])
    assert (
        _registry_guard(
            registry_comments=_registry(report),
            walk_base_sha=base_sha,
            commit_shas=["1" * 40, "2" * 40],
        )
        is None
    )


def test_registry_guard_refuses_a_rewritten_clean_commit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A clean-reviewed commit keeps its SHA; the standing cure is the Review-Fix commit."""
    monkeypatch.setattr(review, "review_reset_enabled", lambda: False)
    base_sha = "a" * 40
    clean = _commit_review(sha="1" * 40, subject="feat: one", findings=[])
    report = _report_comment(walk_base_sha=base_sha, commit_reviews=[clean])
    reason = _registry_guard(
        registry_comments=_registry(report),
        walk_base_sha=base_sha,
        commit_shas=["9" * 40],
    )
    assert reason is not None
    assert "111111111111" in reason
    assert "Review-Fix" in reason
    assert review.REVIEW_RESET_VARIABLE in reason


def test_registry_guard_leaves_rework_territory_free(monkeypatch: pytest.MonkeyPatch) -> None:
    """Commits at or after the first faulted slot are rework territory."""
    monkeypatch.setattr(review, "review_reset_enabled", lambda: False)
    base_sha = "a" * 40
    clean = _commit_review(sha="1" * 40, subject="feat: one", findings=[])
    faulted = _commit_review(
        sha="2" * 40,
        subject="fix: two",
        findings=[_finding(rule="D5", evidence="An oversized commit.")],
    )
    report = _report_comment(walk_base_sha=base_sha, commit_reviews=[clean, faulted])
    assert (
        _registry_guard(
            registry_comments=_registry(report),
            walk_base_sha=base_sha,
            commit_shas=["1" * 40, "3" * 40],
        )
        is None
    )


def test_registry_guard_passes_a_moved_walk_base(monkeypatch: pytest.MonkeyPatch) -> None:
    """A moved walk base is a rebase (ADR-0022), never a rewrite."""
    monkeypatch.setattr(review, "review_reset_enabled", lambda: False)
    base_sha = "a" * 40
    clean = _commit_review(sha="1" * 40, subject="feat: one", findings=[])
    report = _report_comment(walk_base_sha=base_sha, commit_reviews=[clean])
    assert (
        _registry_guard(
            registry_comments=_registry(report),
            walk_base_sha="b" * 40,
            commit_shas=["9" * 40],
        )
        is None
    )


def test_registry_guard_honors_the_reset_standing_after_the_report(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A reset comment standing after the last report voids the guard on the record."""
    monkeypatch.setattr(review, "review_reset_enabled", lambda: False)
    base_sha = "a" * 40
    clean = _commit_review(sha="1" * 40, subject="feat: one", findings=[])
    report = _report_comment(walk_base_sha=base_sha, commit_reviews=[clean])
    reset = f"{review.REVIEW_RESET_COMMENT_HEADER}\n\nVoided by the owner."
    assert (
        _registry_guard(
            registry_comments=_registry(report, reset),
            walk_base_sha=base_sha,
            commit_shas=["9" * 40],
        )
        is None
    )


def test_registry_guard_reset_flag_posts_the_record(monkeypatch: pytest.MonkeyPatch) -> None:
    """GABARIT_REVIEW_RESET voids the guard and posts the reset comment, never silent."""
    posted: list[str] = []
    monkeypatch.setattr(review, "review_reset_enabled", lambda: True)
    monkeypatch.setattr(
        review,
        "post_comment_body",
        lambda *, pull_request_number, comment_text: posted.append(comment_text),
    )
    base_sha = "a" * 40
    clean = _commit_review(sha="1" * 40, subject="feat: one", findings=[])
    report = _report_comment(walk_base_sha=base_sha, commit_reviews=[clean])
    assert (
        _registry_guard(
            registry_comments=_registry(report),
            walk_base_sha=base_sha,
            commit_shas=["9" * 40],
        )
        is None
    )
    assert len(posted) == 1
    assert posted[0].startswith(review.REVIEW_RESET_COMMENT_HEADER)


def test_registry_guard_refuses_a_shortened_clean_prefix(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Dropping a clean-reviewed commit is a rewrite of the prefix."""
    monkeypatch.setattr(review, "review_reset_enabled", lambda: False)
    base_sha = "a" * 40
    first = _commit_review(sha="1" * 40, subject="feat: one", findings=[])
    second = _commit_review(sha="2" * 40, subject="feat: two", findings=[])
    report = _report_comment(walk_base_sha=base_sha, commit_reviews=[first, second])
    reason = _registry_guard(
        registry_comments=_registry(report),
        walk_base_sha=base_sha,
        commit_shas=["1" * 40],
    )
    assert reason is not None
    assert "222222222222" in reason


def test_walk_size_refusal_allows_a_walk_within_the_budget(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A walk inside R8's pull-request budget neither warns nor refuses."""
    monkeypatch.setattr(probe, "commit_changed_lines", lambda *, commit: 250)
    assert (
        review.walk_size_refusal(commit_shas=["a" * 40, "b" * 40], pull_request_body=None) is None
    )


def test_walk_size_refusal_warns_over_the_budget(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Over R8's pull-request budget the walk warns and proceeds."""
    monkeypatch.setattr(probe, "commit_changed_lines", lambda *, commit: 300)
    assert review.walk_size_refusal(commit_shas=["a" * 40, "b" * 40], pull_request_body="") is None
    assert review.PR_SIZE_SECTION_MARKER in capsys.readouterr().out


def test_walk_size_refusal_refuses_over_twice_the_budget(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Over twice R8's pull-request budget the review is refused before any session."""
    monkeypatch.setattr(probe, "commit_changed_lines", lambda *, commit: 600)
    reason = review.walk_size_refusal(commit_shas=["a" * 40, "b" * 40], pull_request_body=None)
    assert reason is not None
    assert review.PR_SIZE_SECTION_MARKER in reason
    assert str(review.PR_SIZE_REFUSAL_LINES) in reason


def test_walk_size_refusal_honors_the_declared_split(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A declared split section in the body is the auditable escape: the door steps aside."""
    monkeypatch.setattr(probe, "commit_changed_lines", lambda *, commit: 600)
    body = "## Summary\n\nThe goal.\n\n## PR-level size (R8)\n\nThe split plan.\n"
    assert review.walk_size_refusal(commit_shas=["a" * 40], pull_request_body=body) is None
    assert capsys.readouterr().out == ""
