"""Pin the escalation-evidence checks of the unattended loop.

A session that labels an item without leaving the structured comment
is a protocol violation the loop must name; a session command without
the trust flag silently ignores the project's runtime profile.
"""

from pathlib import Path

from gabarit.night import (
    SESSION_TRUST_FLAG,
    build_session_command,
    escalation_label,
    has_comment_since,
)


def test_session_command_trusts_the_project() -> None:
    """The headless session runs with the project's .vibe profile loaded."""
    command = build_session_command(
        prompt_path=Path("session-1.md"),
        export_directory=Path("exports"),
        maximum_session_turns=100,
        session_time_limit_seconds=3600,
    )
    assert SESSION_TRUST_FLAG == "--trust"
    assert SESSION_TRUST_FLAG in command


def test_escalation_label_names_the_label() -> None:
    """needs-human and blocked are the two escalation labels, nothing else."""
    escalated: dict[str, object] = {
        "labels": [{"name": "night-claimed"}, {"name": "needs-human"}],
    }
    assert escalation_label(item=escalated) == "needs-human"
    blocked: dict[str, object] = {"labels": [{"name": "blocked"}]}
    assert escalation_label(item=blocked) == "blocked"
    plain: dict[str, object] = {"labels": [{"name": "night-claimed"}]}
    assert escalation_label(item=plain) is None
    malformed: dict[str, object] = {"labels": "needs-human"}
    assert escalation_label(item=malformed) is None


def test_comment_posted_after_session_start_counts_as_evidence() -> None:
    """Only a comment newer than the session start is evidence."""
    comments: list[dict[str, object]] = [
        {"created_at": "2026-12-01T02:59:00Z"},
        {"created_at": "2026-12-01T03:12:45Z"},
    ]
    assert has_comment_since(comments=comments, started_at="2026-12-01T03:00:00+00:00")


def test_stale_or_unparseable_comments_are_not_evidence() -> None:
    """Stale, missing or malformed timestamps fail closed: no evidence."""
    stale: list[dict[str, object]] = [{"created_at": "2026-12-01T02:59:00Z"}]
    assert not has_comment_since(comments=stale, started_at="2026-12-01T03:00:00+00:00")
    malformed: list[dict[str, object]] = [
        {"created_at": "not a timestamp"},
        {"body": "no timestamp at all"},
    ]
    assert not has_comment_since(comments=malformed, started_at="2026-12-01T03:00:00+00:00")
    assert not has_comment_since(comments=[], started_at="not a timestamp either")
