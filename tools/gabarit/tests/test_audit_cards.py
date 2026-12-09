"""Pin the end-of-day card audit (issue #22)."""

from gabarit import audit_cards


def test_resolve_base_ref_picks_the_newest_restore_point() -> None:
    """The audit walks from the morning tag, the newest one."""
    assert (
        audit_cards.resolve_base_ref(
            tag_names=["daily-2026-11-27", "daily-2026-12-01", "night-claims"]
        )
        == "daily-2026-12-01"
    )


def test_resolve_base_ref_refuses_a_window_without_restore_points() -> None:
    """No morning tag means the audit cannot state its window."""
    assert audit_cards.resolve_base_ref(tag_names=["v1", "main"]) is None


def test_classify_commits_reports_only_the_unaccounted() -> None:
    """Card-carrying and pull-request-covered commits stay out of the report."""
    window = [
        ("aa1", "feat: covered by its pull request", False),
        ("bb2", "feat(M1-1): instantiate CODEOWNERS", False),
        ("cc3", "worklog: PR #23", True),
    ]
    unaccounted = audit_cards.classify_commits(
        window_commits=window,
        pull_request_subjects={"feat: covered by its pull request"},
    )
    assert unaccounted == [("bb2", "feat(M1-1): instantiate CODEOWNERS")]


def test_render_finding_names_sha_subject_and_rule() -> None:
    """One line carries the what and the why for the end-of-day audit."""
    finding = audit_cards.render_finding(
        commit_sha="abcdef1234567890",
        subject="feat(M1-1): instantiate CODEOWNERS",
    )
    assert "abcdef123456" in finding
    assert "abcdef1234567" not in finding
    assert "instantiate CODEOWNERS" in finding
    assert "neither a merged pull request commit nor carrying its worklog card" in finding
