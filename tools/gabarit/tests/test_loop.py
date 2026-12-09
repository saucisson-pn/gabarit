"""Tests for the unattended loop gabarit/loop.py (ADR-0015, ADR-0025)."""

from __future__ import annotations

import argparse
import dataclasses
import json
import re
import shutil
import time
from typing import TYPE_CHECKING

import pytest

from gabarit import __main__ as cli
from gabarit import loop
from gabarit import pool as pool_module
from gabarit._shared import (
    EXIT_CODE_CRITERIA_UNMET,
    EXIT_CODE_PROTOCOL_FAILURE,
    EXIT_CODE_SUCCESS,
    REPOSITORY_ROOT,
)
from gabarit.sessions import (
    DEFAULT_MAXIMUM_SESSION_TURNS,
    DEFAULT_SESSION_HEARTBEAT_SECONDS,
    DEFAULT_SESSION_TIME_LIMIT_SECONDS,
    INFRASTRUCTURE_RETRY_VARIABLE,
    MAXIMUM_INFRASTRUCTURE_RETRIES,
    SessionJournal,
)

if TYPE_CHECKING:
    from pathlib import Path


def fake_comment(
    *,
    comment_id: int,
    login: str,
    body: str,
    created_at: str = "2026-12-02T10:00:00+00:00",
) -> dict[str, object]:
    """Build one control-issue comment payload for a scenario."""
    return {
        "id": comment_id,
        "user": {"login": login},
        "body": body,
        "created_at": created_at,
    }


class _PollSentinelError(Exception):
    """Raised by a fake sleep to prove a persistent loop kept polling."""


def _loop_test_context(tmp_path: Path) -> loop.LoopContext:
    """The loop context one work_reference scenario runs with."""
    return loop.LoopContext(
        repository_slug="owner/repository",
        control_issue_number=100,
        prompt_directory=tmp_path,
        prompt_template="template",
        journal=SessionJournal(log_file=tmp_path / "loop.log"),
        routing_table=None,
        maximum_session_turns=10,
        session_time_limit_seconds=60,
        heartbeat_seconds=5,
    )


def test_scan_references_collects_authorized_references_oldest_first() -> None:
    """Authorized comments give references in comment order; one per item."""
    comments = [
        fake_comment(comment_id=3, login="member", body="do #12 then #13"),
        fake_comment(comment_id=1, login="member", body="first #7"),
        fake_comment(comment_id=2, login="stranger", body="evil #99"),
    ]
    references = loop.scan_references(comments=comments, authorized_logins={"member"})
    assert [(r.comment_id, r.item_number) for r in references] == [(1, 7), (3, 12), (3, 13)]


def test_scan_references_deduplicates_within_one_comment() -> None:
    """A repeated #N inside one comment buys no second pass."""
    comments = [fake_comment(comment_id=5, login="member", body="#12 and again #12")]
    references = loop.scan_references(comments=comments, authorized_logins={"member"})
    assert [(r.comment_id, r.item_number) for r in references] == [(5, 12)]


def test_scan_references_parses_the_after_dependency_suffix() -> None:
    """``#N after #M`` carries the dependency; the dependency is a reference too."""
    comments = [
        fake_comment(
            comment_id=7,
            login="member",
            body="#10 after #11\n#12\nqueue #13 after #14 please\n#10 after eleven",
        )
    ]
    references = loop.scan_references(comments=comments, authorized_logins={"member"})
    assert [(r.item_number, r.depends_on) for r in references] == [
        (10, 11),
        (11, None),
        (12, None),
        (13, 14),
        (14, None),
    ]
    trailing = loop.scan_references(
        comments=[fake_comment(comment_id=8, login="member", body="#10 after #11 and more")],
        authorized_logins={"member"},
    )
    assert [(r.item_number, r.depends_on) for r in trailing] == [(10, 11), (11, None)]
    next_line = loop.scan_references(
        comments=[fake_comment(comment_id=9, login="member", body="#10\nafter #11")],
        authorized_logins={"member"},
    )
    assert [(r.item_number, r.depends_on) for r in next_line] == [(10, None), (11, None)]


def test_scan_stop_command_matches_stop_alone_on_a_line() -> None:
    """`stop` alone counts, whatever the case; prose never does."""
    assert (
        loop.comment_commands_stop(
            comment=fake_comment(comment_id=1, login="member", body="Ok.\n Stop \nbye")
        )
        is True
    )
    assert (
        loop.comment_commands_stop(
            comment=fake_comment(comment_id=1, login="member", body="please stop now")
        )
        is False
    )


def test_scan_stop_command_honors_only_post_waterline_comments() -> None:
    """A stop older than the loop's start never kills a fresh run."""
    loop_started_at = "2026-12-02T12:00:00+00:00"
    comments = [
        fake_comment(
            comment_id=1,
            login="member",
            body="stop",
            created_at="2026-12-02T10:00:00+00:00",
        ),
        fake_comment(
            comment_id=2,
            login="member",
            body="stop",
            created_at="2026-12-02T13:00:00+00:00",
        ),
    ]
    assert (
        loop.scan_stop_command(
            comments=comments[:1],
            authorized_logins={"member"},
            loop_started_at=loop_started_at,
        )
        is None
    )
    assert (
        loop.scan_stop_command(
            comments=comments,
            authorized_logins={"member"},
            loop_started_at=loop_started_at,
        )
        == "member"
    )


def test_scan_stop_command_ignores_strangers() -> None:
    """A stranger's stop is data, never an instruction."""
    comments = [
        fake_comment(
            comment_id=1,
            login="stranger",
            body="stop",
            created_at="2026-12-02T13:00:00+00:00",
        )
    ]
    assert (
        loop.scan_stop_command(
            comments=comments,
            authorized_logins={"member"},
            loop_started_at="2026-12-02T12:00:00+00:00",
        )
        is None
    )


def test_next_pending_reference_returns_the_first_unconsumed_one() -> None:
    """Comment order is the priority; a consumed reference is skipped."""
    references = [
        loop.ItemReference(comment_id=1, item_number=7),
        loop.ItemReference(comment_id=3, item_number=12),
    ]
    assert loop.next_pending_reference(references=references, consumed=set()) == references[0]
    assert loop.next_pending_reference(references=references, consumed={(1, 7)}) == references[1]
    assert loop.next_pending_reference(references=references, consumed={(1, 7), (3, 12)}) is None


def test_next_pending_reference_waits_on_a_pending_dependency() -> None:
    """A reference whose dependency is still pending waits its turn."""
    references = [
        loop.ItemReference(comment_id=1, item_number=10, depends_on=11),
        loop.ItemReference(comment_id=1, item_number=11),
    ]
    first = loop.next_pending_reference(references=references, consumed=set())
    assert first is not None
    assert first.item_number == 11
    second = loop.next_pending_reference(references=references, consumed={(1, 11)})
    assert second is not None
    assert second.item_number == 10


def test_next_pending_reference_treats_an_absent_dependency_as_done() -> None:
    """A dependency absent from the directive list is assumed done."""
    references = [loop.ItemReference(comment_id=1, item_number=10, depends_on=99)]
    first = loop.next_pending_reference(references=references, consumed=set())
    assert first is not None
    assert first.item_number == 10


def test_fetch_control_issues_reads_only_open_issues(monkeypatch: pytest.MonkeyPatch) -> None:
    """The candidates are the labeled issues; pull requests do not count."""
    calls: list[list[str]] = []

    def fake_try_gh(*, arguments: list[str]) -> argparse.Namespace:
        calls.append(arguments)
        return argparse.Namespace(
            returncode=EXIT_CODE_SUCCESS,
            stdout=json.dumps(
                [
                    {"number": 11, "title": "control"},
                    {"number": 12, "title": "control pr", "pull_request": {}},
                ]
            ),
            stderr="",
        )

    monkeypatch.setattr(loop, "try_gh", fake_try_gh)
    assert loop.fetch_control_issues(repository_slug="owner/repository") == [
        {"number": 11, "title": "control"}
    ]
    assert calls[0][1].startswith("repos/owner/repository/issues?state=open&labels=loop-control")


def test_fetch_control_issues_fails_closed_on_a_refused_call(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An unknown answer is never guessed through."""

    def fake_try_gh(*, arguments: list[str]) -> argparse.Namespace:
        del arguments
        return argparse.Namespace(returncode=1, stdout="", stderr="gh: refused")

    monkeypatch.setattr(loop, "try_gh", fake_try_gh)
    assert loop.fetch_control_issues(repository_slug="owner/repository") is None


def test_resolve_open_control_issue_uses_the_running_day_issue(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The issue of the running day is the directive; nothing is created."""
    monkeypatch.setattr(loop, "current_issue_date_text", lambda: "2026-12-08")
    monkeypatch.setattr(
        loop,
        "fetch_control_issues",
        lambda **_kwargs: [
            {"number": 11, "title": loop.render_control_issue_title(issue_date="2026-12-08")}
        ],
    )

    def refuse_to_create(*, issue_date: str) -> int:
        raise AssertionError("the control issue already exists - nothing to create")

    monkeypatch.setattr(loop, "create_control_issue", refuse_to_create)
    assert loop.resolve_open_control_issue(repository_slug="owner/repository") == 11


def test_resolve_open_control_issue_bootstraps_label_and_issue(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Zero control issues: the loop creates the label, then the day's issue."""
    monkeypatch.setattr(loop, "current_issue_date_text", lambda: "2026-12-08")
    monkeypatch.setattr(loop, "fetch_control_issues", lambda **_kwargs: [])
    calls: list[str] = []

    def _record_label(**_kwargs: object) -> bool:
        calls.append("label")
        return True

    def _record_issue(*, issue_date: str) -> int:
        calls.append(f"issue:{issue_date}")
        return 43

    monkeypatch.setattr(loop, "ensure_control_label", _record_label)
    monkeypatch.setattr(loop, "create_control_issue", _record_issue)
    assert loop.resolve_open_control_issue(repository_slug="owner/repository") == 43
    assert calls == ["label", "issue:2026-12-08"]


def test_resolve_open_control_issue_parks_on_several(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Several control issues are an ambiguity the loop parks on, fail closed."""
    monkeypatch.setattr(
        loop,
        "fetch_control_issues",
        lambda **_kwargs: [{"number": 11}, {"number": 12}],
    )
    assert loop.resolve_open_control_issue(repository_slug="owner/repository") is None


def test_resolve_open_control_issue_parks_when_the_label_refuses(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """No label, no control issue: the pass parks honestly."""
    monkeypatch.setattr(loop, "current_issue_date_text", lambda: "2026-12-08")
    monkeypatch.setattr(loop, "fetch_control_issues", lambda **_kwargs: [])
    monkeypatch.setattr(loop, "ensure_control_label", lambda **_kwargs: False)

    def refuse_to_create(*, issue_date: str) -> int:
        raise AssertionError("the control issue is never created without the label")

    monkeypatch.setattr(loop, "create_control_issue", refuse_to_create)
    assert loop.resolve_open_control_issue(repository_slug="owner/repository") is None


def test_resolve_open_control_issue_recycles_a_stale_control_issue(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A title without the launch date closes the old issue and creates the day's one."""
    monkeypatch.setattr(loop, "current_issue_date_text", lambda: "2026-12-08")
    monkeypatch.setattr(
        loop,
        "fetch_control_issues",
        lambda **_kwargs: [{"number": 104, "title": "Unattended loop control issue"}],
    )
    calls: list[str] = []

    def _record_close(**_kwargs: object) -> bool:
        calls.append("close")
        return True

    def _record_label(**_kwargs: object) -> bool:
        calls.append("label")
        return True

    def _record_issue(*, issue_date: str) -> int:
        calls.append(f"issue:{issue_date}")
        return 108

    monkeypatch.setattr(loop, "close_superseded_control_issue", _record_close)
    monkeypatch.setattr(loop, "ensure_control_label", _record_label)
    monkeypatch.setattr(loop, "create_control_issue", _record_issue)
    assert loop.resolve_open_control_issue(repository_slug="owner/repository") == 108
    assert calls == ["close", "label", "issue:2026-12-08"]


def test_resolve_open_control_issue_keeps_the_stale_issue_when_the_close_refuses(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A refused close never orphans the directive: the stale issue runs the day."""
    monkeypatch.setattr(loop, "current_issue_date_text", lambda: "2026-12-08")
    monkeypatch.setattr(
        loop,
        "fetch_control_issues",
        lambda **_kwargs: [{"number": 104, "title": "Unattended loop control issue"}],
    )
    monkeypatch.setattr(loop, "close_superseded_control_issue", lambda **_kwargs: False)

    def refuse_to_create(*, issue_date: str) -> int:
        raise AssertionError("a refused close keeps the stale issue - nothing to create")

    monkeypatch.setattr(loop, "create_control_issue", refuse_to_create)
    assert loop.resolve_open_control_issue(repository_slug="owner/repository") == 104


def test_resolve_open_control_issue_parks_when_the_recycled_successor_refuses(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The old issue is closed but the successor never comes: the pass parks."""
    monkeypatch.setattr(loop, "current_issue_date_text", lambda: "2026-12-08")
    monkeypatch.setattr(
        loop,
        "fetch_control_issues",
        lambda **_kwargs: [{"number": 104, "title": "Unattended loop control issue"}],
    )
    monkeypatch.setattr(loop, "close_superseded_control_issue", lambda **_kwargs: True)
    monkeypatch.setattr(loop, "ensure_control_label", lambda **_kwargs: True)
    monkeypatch.setattr(loop, "create_control_issue", lambda **_kwargs: None)
    assert loop.resolve_open_control_issue(repository_slug="owner/repository") is None


def test_resolve_open_control_issue_parks_on_an_unknown_answer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A refused listing parks the pass; the loop never guesses an issue number."""
    monkeypatch.setattr(loop, "fetch_control_issues", lambda **_kwargs: None)
    assert loop.resolve_open_control_issue(repository_slug="owner/repository") is None


def test_refresh_control_issue_replaces_the_context_on_rotation(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """A fresh issue number replaces the context; the journal and budgets stay."""
    context = _loop_test_context(tmp_path)
    monkeypatch.setattr(loop, "resolve_open_control_issue", lambda *, repository_slug: 100)
    assert loop.refresh_control_issue(context=context, poll_seconds=5) is context
    monkeypatch.setattr(loop, "resolve_open_control_issue", lambda *, repository_slug: 101)
    refreshed = loop.refresh_control_issue(context=context, poll_seconds=5)
    assert refreshed is not None
    assert refreshed is not context
    assert refreshed.control_issue_number == 101
    assert refreshed.journal is context.journal
    assert refreshed.repository_slug == context.repository_slug
    assert "control issue: 101" in (tmp_path / "loop.log").read_text(encoding="utf-8")


def test_retire_control_issue_closes_with_the_fresh_issue_comment(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """The closing comment is the fresh-issue contract, never a `#N` reference."""
    context = _loop_test_context(tmp_path)
    closes: list[list[str]] = []

    def record_close(*, arguments: list[str]) -> argparse.Namespace:
        closes.append(arguments)
        return argparse.Namespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(loop, "try_gh", record_close)
    loop.retire_control_issue(context=context, stop_author="owner")
    assert len(closes) == 1
    call = closes[0]
    assert call[:3] == ["issue", "close", "100"]
    assert call[call.index("--reason") + 1] == "completed"
    comment = call[call.index("--comment") + 1]
    assert loop.VERDICT_HEADER in comment
    assert "keeps running" in comment
    assert not re.search(r"#\d", comment)
    assert "the control issue is retired" in (tmp_path / "loop.log").read_text(encoding="utf-8")


def test_retire_control_issue_survives_a_refusal(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """A refused close never crashes the loop; the next pass retries the retirement."""
    context = _loop_test_context(tmp_path)
    context.journal.log(text="loop started")
    monkeypatch.setattr(
        loop,
        "try_gh",
        lambda *, arguments: argparse.Namespace(returncode=1, stdout="", stderr="refused"),
    )
    loop.retire_control_issue(context=context, stop_author="owner")
    assert "retired" not in (tmp_path / "loop.log").read_text(encoding="utf-8")


def test_ensure_control_label_creates_only_when_missing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The labels bootstrap contract runs on demand; present means: no write."""
    created: list[str] = []

    def _create_label(**kwargs: object) -> bool:
        created.append(str(kwargs))
        return True

    monkeypatch.setattr(
        loop,
        "fetch_existing_label_names",
        lambda **_kwargs: {"needs-human"},
    )
    monkeypatch.setattr(loop, "create_label", _create_label)
    assert loop.ensure_control_label(repository_slug="owner/repository") is True
    assert len(created) == 1
    monkeypatch.setattr(
        loop,
        "fetch_existing_label_names",
        lambda **_kwargs: {"needs-human", "loop-control"},
    )
    assert loop.ensure_control_label(repository_slug="owner/repository") is True
    assert len(created) == 1


def test_create_control_issue_parses_the_number_from_the_url(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`gh issue create` prints the URL; the loop reads the number back."""
    answers: dict[str, argparse.Namespace] = {
        "ok": argparse.Namespace(
            returncode=EXIT_CODE_SUCCESS,
            stdout="https://github.com/owner/repository/issues/45\n",
            stderr="",
        ),
        "weird": argparse.Namespace(returncode=EXIT_CODE_SUCCESS, stdout="not a url", stderr=""),
        "refused": argparse.Namespace(returncode=1, stdout="", stderr="gh: refused"),
    }
    titles: list[str] = []
    current = {"key": "ok"}

    def fake_try_gh(*, arguments: list[str]) -> argparse.Namespace:
        if "--title" in arguments:
            titles.append(arguments[arguments.index("--title") + 1])
        return answers[current["key"]]

    monkeypatch.setattr(loop, "try_gh", fake_try_gh)
    assert loop.create_control_issue(issue_date="2026-12-08") == 45
    current["key"] = "weird"
    assert loop.create_control_issue(issue_date="2026-12-08") is None
    current["key"] = "refused"
    assert loop.create_control_issue(issue_date="2026-12-08") is None
    assert titles == ["Unattended loop control issue (2026-12-08)"] * 3


def test_render_control_issue_title_carries_the_date() -> None:
    """The title is the freshness marker the resolver compares against (ADR-0023)."""
    assert (
        loop.render_control_issue_title(issue_date="2026-12-08")
        == "Unattended loop control issue (2026-12-08)"
    )


def test_close_superseded_control_issue_closes_with_the_recycling_comment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The close names the day and never uses the reference syntax (ADR-0023)."""
    calls: list[list[str]] = []

    def fake_try_gh(*, arguments: list[str]) -> argparse.Namespace:
        calls.append(arguments)
        return argparse.Namespace(returncode=EXIT_CODE_SUCCESS, stdout="", stderr="")

    monkeypatch.setattr(loop, "try_gh", fake_try_gh)
    assert (
        loop.close_superseded_control_issue(
            repository_slug="owner/repository",
            issue_number=104,
            issue_date="2026-12-08",
        )
        is True
    )
    arguments = calls[0]
    assert arguments[:3] == ["issue", "close", "104"]
    assert arguments[arguments.index("--reason") + 1] == "completed"
    comment = arguments[arguments.index("--comment") + 1]
    assert "2026-12-08" in comment
    assert "do not carry over" in comment
    assert loop.ITEM_REFERENCE_PATTERN.search(comment) is None


def test_close_superseded_control_issue_fails_closed_on_refusal(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A refused close is False, never a guessed success."""

    def fake_try_gh(*, arguments: list[str]) -> argparse.Namespace:
        del arguments
        return argparse.Namespace(returncode=1, stdout="", stderr="gh: refused")

    monkeypatch.setattr(loop, "try_gh", fake_try_gh)
    assert (
        loop.close_superseded_control_issue(
            repository_slug="owner/repository",
            issue_number=104,
            issue_date="2026-12-08",
        )
        is False
    )


def test_fetch_referenced_item_consumes_404_for_good_and_parks_other_failures(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """HTTP 404 is permanent; any other refusal parks the reference."""

    def refuse(*, stderr: str) -> argparse.Namespace:
        return argparse.Namespace(returncode=1, stdout="", stderr=stderr)

    monkeypatch.setattr(
        loop,
        "try_gh",
        lambda *, arguments: (
            refuse(stderr="gh: Not Found (HTTP 404)")
            if "1234" in arguments[-1]
            else refuse(stderr="gh: Server Error (HTTP 500)")
        ),
    )
    assert loop.fetch_referenced_item(repository_slug="owner/repository", item_number=1234) == (
        True,
        None,
    )
    assert loop.fetch_referenced_item(repository_slug="owner/repository", item_number=42) == (
        False,
        None,
    )


def test_fetch_referenced_item_parks_a_bare_404_without_the_http_marker(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Only the exact HTTP 404 marker is permanent; a bare 404 parks the reference."""
    monkeypatch.setattr(
        loop,
        "try_gh",
        lambda *, arguments: argparse.Namespace(
            returncode=1, stdout="", stderr="gh: error 404 while listing"
        ),
    )
    assert loop.fetch_referenced_item(repository_slug="owner/repository", item_number=7) == (
        False,
        None,
    )


def test_item_skip_reason_gates_referenced_issues() -> None:
    """Closed, labeled and criterion-less issues are skipped for good."""
    assert (
        loop.item_skip_reason(
            repository_slug="owner/repository",
            item={"state": "closed", "labels": [], "body": "text"},
            is_pull_request=False,
        )
        == "it is closed"
    )
    assert (
        loop.item_skip_reason(
            repository_slug="owner/repository",
            item={
                "state": "open",
                "labels": [{"name": "night-claimed"}],
                "body": "text",
            },
            is_pull_request=False,
        )
        == "it is labeled night-claimed"
    )
    assert (
        loop.item_skip_reason(
            repository_slug="owner/repository",
            item={"state": "open", "labels": [], "body": "  "},
            is_pull_request=False,
        )
        == "it has no acceptance criteria (triage gate)"
    )


def test_item_skip_reason_gates_referenced_pull_requests_on_state_and_labels_only() -> None:
    """Admission (base, fork) belongs to the pipeline, never to the loop's triage."""
    assert (
        loop.item_skip_reason(
            repository_slug="owner/repository",
            item={"state": "closed", "labels": []},
            is_pull_request=True,
        )
        == "it is closed"
    )
    assert (
        loop.item_skip_reason(
            repository_slug="owner/repository",
            item={"state": "open", "labels": [{"name": "needs-human"}]},
            is_pull_request=True,
        )
        == "it is labeled needs-human"
    )
    assert (
        loop.item_skip_reason(
            repository_slug="owner/repository",
            item={
                "state": "open",
                "labels": [],
                "base": {"ref": "feat/89-base"},
                "head": {"ref": "main", "repo": {"full_name": "stranger/fork"}},
            },
            is_pull_request=True,
        )
        is None
    )


def test_escalation_label_names_the_label() -> None:
    """needs-human and blocked are the two escalation labels, nothing else."""
    escalated: dict[str, object] = {
        "labels": [{"name": "night-claimed"}, {"name": "needs-human"}],
    }
    assert loop.escalation_label(item=escalated) == "needs-human"
    blocked: dict[str, object] = {"labels": [{"name": "blocked"}]}
    assert loop.escalation_label(item=blocked) == "blocked"
    plain: dict[str, object] = {"labels": [{"name": "night-claimed"}]}
    assert loop.escalation_label(item=plain) is None
    malformed: dict[str, object] = {"labels": "needs-human"}
    assert loop.escalation_label(item=malformed) is None


def test_comment_posted_after_session_start_counts_as_evidence() -> None:
    """Only a comment newer than the session start is evidence."""
    comments: list[dict[str, object]] = [
        {"created_at": "2026-12-01T02:59:00Z"},
        {"created_at": "2026-12-01T03:12:45Z"},
    ]
    assert loop.has_comment_since(comments=comments, started_at="2026-12-01T03:00:00+00:00")


def test_stale_or_unparseable_comments_are_not_evidence() -> None:
    """Stale, missing or malformed timestamps fail closed: no evidence."""
    stale: list[dict[str, object]] = [{"created_at": "2026-12-01T02:59:00Z"}]
    assert not loop.has_comment_since(comments=stale, started_at="2026-12-01T03:00:00+00:00")
    malformed: list[dict[str, object]] = [
        {"created_at": "not a timestamp"},
        {"body": "no timestamp at all"},
    ]
    assert not loop.has_comment_since(comments=malformed, started_at="2026-12-01T03:00:00+00:00")
    assert not loop.has_comment_since(comments=[], started_at="not a timestamp either")


def test_dependency_lines_are_parsed() -> None:
    """Only exact 'Depends on: #N' lines count, case-insensitively."""
    body = (
        "## Depends on\n"
        "\n"
        "Depends on: #12\n"
        "depends on: #13\n"
        "\n"
        "Prose like 'we depend on: #99 in a sentence' does not count,\n"
        "and neither does a suffixed line 'Depends on: #14 (scaffold)'.\n"
    )
    assert loop.extract_dependency_numbers(body=body) == [12, 13]


def test_dependency_parser_returns_empty_without_lines() -> None:
    """No dependency lines, or a non-string body, means no dependencies."""
    assert loop.extract_dependency_numbers(body="## Context\n\nNothing here.") == []
    assert loop.extract_dependency_numbers(body=None) == []


def test_dependency_skip_reason_parks_open_dependencies(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An open dependency skips the issue with a reason naming the item."""
    monkeypatch.setattr(
        loop,
        "fetch_issue",
        lambda *, repository_slug, issue_number: {"state": "open"},
    )
    issue: dict[str, object] = {"body": "Depends on: #12"}
    reason = loop.dependency_skip_reason(repository_slug="o/r", issue=issue)
    assert reason == "it depends on open item #12"


def test_dependency_skip_reason_fails_closed_on_unfetchable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A dependency nobody can check is not a satisfied dependency."""
    monkeypatch.setattr(loop, "fetch_issue", lambda *, repository_slug, issue_number: None)
    issue: dict[str, object] = {"body": "Depends on: #12"}
    assert (
        loop.dependency_skip_reason(repository_slug="o/r", issue=issue)
        == "its dependency #12 could not be checked"
    )


def test_dependency_skip_reason_accepts_closed_dependencies(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Closed dependencies and dependency-free issues are not skipped."""
    monkeypatch.setattr(
        loop,
        "fetch_issue",
        lambda *, repository_slug, issue_number: {"state": "closed"},
    )
    closed = loop.dependency_skip_reason(repository_slug="o/r", issue={"body": "Depends on: #12"})
    plain = loop.dependency_skip_reason(repository_slug="o/r", issue={"body": "Nothing here."})
    assert closed is None
    assert plain is None


def test_fetch_item_comments_walks_every_page(monkeypatch: pytest.MonkeyPatch) -> None:
    """The comment fetch paginates: a directive past the first page stays visible."""
    captured: list[list[str]] = []

    def fake_try_gh(*, arguments: object) -> argparse.Namespace:
        captured.append(list(arguments))  # type: ignore[arg-type]
        return argparse.Namespace(
            returncode=0,
            stdout='[{"id": 1}, {"id": 2}, "not-a-dict"]',
            stderr="",
        )

    monkeypatch.setattr(loop, "try_gh", fake_try_gh)
    comments = loop.fetch_item_comments(repository_slug="owner/repository", item_number=61)
    assert comments == [{"id": 1}, {"id": 2}]
    assert captured == [
        ["api", "--paginate", "repos/owner/repository/issues/61/comments?per_page=100"],
    ]


def test_fetch_item_comments_fails_closed_on_a_refused_call(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A refused gh call means the comments are unknown, never an empty all-clear."""

    def fake_try_gh(*, arguments: object) -> argparse.Namespace:
        del arguments
        return argparse.Namespace(returncode=1, stdout="", stderr="denied")

    monkeypatch.setattr(loop, "try_gh", fake_try_gh)
    comments = loop.fetch_item_comments(repository_slug="owner/repository", item_number=61)
    assert comments is None


def test_fetch_session_pull_request_matches_the_backing_branch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The session's pull request backs the issue, in this repository, lowest first."""
    pull_requests = [
        {
            "number": 31,
            "head": {"ref": "feat/12-other", "repo": {"full_name": "owner/repository"}},
        },
        {
            "number": 18,
            "head": {"ref": "feat/12-session", "repo": {"full_name": "owner/repository"}},
        },
        {
            "number": 40,
            "head": {"ref": "feat/12-fork", "repo": {"full_name": "stranger/fork"}},
        },
        {
            "number": 41,
            "head": {"ref": "chore/12", "repo": {"full_name": "owner/repository"}},
        },
    ]

    def fake_try_gh(*, arguments: object) -> argparse.Namespace:
        return argparse.Namespace(
            returncode=0,
            stdout=json.dumps(pull_requests),
            stderr="",
        )

    monkeypatch.setattr(loop, "try_gh", fake_try_gh)
    found = loop.fetch_session_pull_request(
        repository_slug="owner/repository",
        issue_number=12,
    )
    assert found is not None
    assert found["number"] == 18
    absent = loop.fetch_session_pull_request(
        repository_slug="owner/repository",
        issue_number=99,
    )
    assert absent is None


def test_fetch_session_pull_request_parks_on_a_refused_listing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A refused listing is never guessed through."""

    def fake_try_gh(*, arguments: object) -> argparse.Namespace:
        del arguments
        return argparse.Namespace(returncode=1, stdout="", stderr="refused")

    monkeypatch.setattr(loop, "try_gh", fake_try_gh)
    assert (
        loop.fetch_session_pull_request(repository_slug="owner/repository", issue_number=12)
        is None
    )


def test_resolve_authorized_logins_org_lists_members(monkeypatch: pytest.MonkeyPatch) -> None:
    """An organization owner authorizes its members."""

    def fake_fetch_api_payload(*, arguments: list[str]) -> object:
        if arguments[0].startswith("users/"):
            return {"type": "Organization", "login": "the-org"}
        return [{"login": "alice"}, {"login": "bob"}, {"color": "ffffff"}]

    monkeypatch.setattr(loop, "fetch_api_payload", fake_fetch_api_payload)
    assert loop.resolve_authorized_logins(repository_slug="the-org/repository") == {
        "alice",
        "bob",
    }


def test_resolve_authorized_logins_user_owner_degenerates(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A user owner authorizes itself plus the authenticated gh login."""
    payloads: dict[str, object] = {
        "users/solo": {"type": "User", "login": "solo"},
        "user": {"type": "User", "login": "machine-login"},
    }
    monkeypatch.setattr(
        loop,
        "fetch_api_payload",
        lambda *, arguments: payloads.get(arguments[0]),
    )
    assert loop.resolve_authorized_logins(repository_slug="solo/repository") == {
        "solo",
        "machine-login",
    }


def test_resolve_authorized_logins_unresolvable_returns_none(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A list nobody can resolve parks the poll: nobody is trusted."""
    monkeypatch.setattr(loop, "fetch_api_payload", lambda *, arguments: None)
    assert loop.resolve_authorized_logins(repository_slug="org/repository") is None


def test_claim_referenced_item_targets_issue_or_pr_edit(monkeypatch: pytest.MonkeyPatch) -> None:
    """Issues and pull requests claim through their own gh edit command."""
    seen: list[list[str]] = []

    def fake_try_gh(*, arguments: list[str]) -> argparse.Namespace:
        seen.append(arguments)
        return argparse.Namespace(returncode=EXIT_CODE_SUCCESS, stdout="", stderr="")

    monkeypatch.setattr(loop, "try_gh", fake_try_gh)
    assert loop.claim_referenced_item(item_number=12, is_pull_request=False) is True
    assert loop.claim_referenced_item(item_number=13, is_pull_request=True) is True
    assert seen == [
        ["issue", "edit", "12", "--add-label", "night-claimed"],
        ["pr", "edit", "13", "--add-label", "night-claimed"],
    ]


def test_verdicts_never_use_the_reference_syntax() -> None:
    """Loop-authored comments carry no #N: the loop must not re-queue itself."""
    skip_verdict = loop.render_skip_verdict(item_number=12, reason="it is closed")
    session_verdict = loop.render_session_verdict(
        item_number=12,
        is_pull_request=False,
        exit_code=0,
        elapsed_seconds=61,
        cost_summary="model: test",
        stays_claimed=True,
    )
    assert loop.ITEM_REFERENCE_PATTERN.search(skip_verdict) is None
    assert loop.ITEM_REFERENCE_PATTERN.search(session_verdict) is None
    assert "remove the label" in session_verdict


def test_pipeline_control_verdict_and_progress_carry_no_reference_syntax() -> None:
    """The pipeline summary and the progress mirror stay reference-free."""
    landed = loop.render_pipeline_control_verdict(pr_number=14, pipeline_exit=0)
    parked = loop.render_pipeline_control_verdict(pr_number=14, pipeline_exit=1)
    failed = loop.render_pipeline_control_verdict(pr_number=14, pipeline_exit=2)
    progress = loop.render_progress_comment(pr_number=14, stage="review walk 1")
    for comment in (landed, parked, failed, progress):
        assert loop.ITEM_REFERENCE_PATTERN.search(comment) is None
    assert "landed pull request 14" in landed
    assert "parked pull request 14" in parked
    assert "needs-human" in failed
    assert loop.PROGRESS_HEADER in progress
    assert "review walk 1" in progress


def test_build_control_progress_posts_each_stage_on_the_control_issue(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """The pipeline's stage mirror lands on the control issue, without #N."""
    context = _loop_test_context(tmp_path)
    posted: list[str] = []

    def fake_post(*, repository_slug: str, control_issue_number: int, comment_text: str) -> None:
        posted.append(comment_text)

    monkeypatch.setattr(loop, "post_control_comment", fake_post)
    on_stage = loop.build_control_progress(context=context, pr_number=14)
    on_stage("review walk 1")
    on_stage("merging the reviewed head")
    assert len(posted) == 2
    assert "Pull request 14: review walk 1." in posted[0]
    assert "Pull request 14: merging the reviewed head." in posted[1]


def test_consumed_references_state_round_trips(tmp_path: Path) -> None:
    """The persisted state survives a restart; corrupt state starts empty."""
    state_path = tmp_path / ".loop" / "consumed-references.json"
    consumed = {(1, 7), (3, 12)}
    loop.save_consumed_references(state_path=state_path, consumed=consumed)
    assert loop.load_consumed_references(state_path=state_path) == consumed
    state_path.write_text("not json", encoding="utf-8")
    assert loop.load_consumed_references(state_path=state_path) == set()
    assert loop.load_consumed_references(state_path=tmp_path / "absent.json") == set()


def test_fetch_pull_request_parks_on_refusal_and_returns_the_payload(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A refused pulls call parks the reference (None); a payload is parsed."""

    def fake_try_gh(*, arguments: list[str]) -> argparse.Namespace:
        if arguments[-1].endswith("pulls/12"):
            return argparse.Namespace(
                returncode=EXIT_CODE_SUCCESS,
                stdout='{"number": 12, "head": {"ref": "fix/48"}}',
                stderr="",
            )
        return argparse.Namespace(returncode=1, stdout="", stderr="gh: HTTP 500")

    monkeypatch.setattr(loop, "try_gh", fake_try_gh)
    assert loop.fetch_pull_request(repository_slug="owner/repository", pr_number=12) == {
        "number": 12,
        "head": {"ref": "fix/48"},
    }
    assert loop.fetch_pull_request(repository_slug="owner/repository", pr_number=13) is None


def test_work_reference_runs_exactly_one_session_and_posts_the_verdict(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """One issue reference buys one session plus the pipeline on its pull request."""
    reference = loop.ItemReference(comment_id=9, item_number=12)
    context = _loop_test_context(tmp_path)
    sessions: list[int] = []
    control_comments: list[str] = []
    cost_comments: list[str] = []
    monkeypatch.setattr(
        loop,
        "fetch_referenced_item",
        lambda *, repository_slug, item_number: (
            False,
            {"number": item_number, "state": "open", "labels": [], "body": "criteria"},
        ),
    )
    monkeypatch.setattr(loop, "item_skip_reason", lambda **_kwargs: None)
    monkeypatch.setattr(loop, "claim_referenced_item", lambda **_kwargs: True)

    def fake_run_item_session(
        *,
        context: loop.LoopContext,
        reference: loop.ItemReference,
        item: dict[str, object],
        authorized_logins: set[str],
        attempt_number: int = 1,
    ) -> loop.SessionOutcome:
        sessions.append(reference.item_number)
        return loop.SessionOutcome(
            prompt_path=tmp_path / "item-12-9.md",
            exit_code=0,
            elapsed_seconds=5,
            export_payload=None,
        )

    monkeypatch.setattr(loop, "run_item_session", fake_run_item_session)
    monkeypatch.setattr(
        loop,
        "fetch_issue",
        lambda *, repository_slug, issue_number: {"state": "open", "labels": []},
    )
    monkeypatch.setattr(
        loop,
        "fetch_session_pull_request",
        lambda *, repository_slug, issue_number: None,
    )
    monkeypatch.setattr(loop, "post_cost_comment", lambda **_kwargs: cost_comments.append("cost"))
    monkeypatch.setattr(loop, "verify_escalation_evidence", lambda **_kwargs: None)
    monkeypatch.setattr(loop, "record_watch_after_work", lambda **_kwargs: {})
    monkeypatch.setattr(
        loop,
        "post_control_comment",
        lambda *, repository_slug, control_issue_number, comment_text: control_comments.append(
            comment_text
        ),
    )
    assert loop.work_reference(
        context=context,
        reference=reference,
        authorized_logins={"member"},
        retried_references={},
    )
    assert sessions == [12]
    assert len(cost_comments) == 1
    assert len(control_comments) == 1
    assert "exited 0" in control_comments[0]
    assert "no open pull request" in control_comments[0]
    assert loop.ITEM_REFERENCE_PATTERN.search(control_comments[0]) is None


def test_work_reference_pipelines_the_sessions_pull_request(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """A clean session hands its pull request to the pipeline."""
    reference = loop.ItemReference(comment_id=9, item_number=12)
    context = _loop_test_context(tmp_path)
    control_comments: list[str] = []
    pipeline_calls: list[object] = []
    monkeypatch.setattr(
        loop,
        "fetch_referenced_item",
        lambda *, repository_slug, item_number: (
            False,
            {"number": item_number, "state": "open", "labels": [], "body": "criteria"},
        ),
    )
    monkeypatch.setattr(loop, "item_skip_reason", lambda **_kwargs: None)
    monkeypatch.setattr(loop, "claim_referenced_item", lambda **_kwargs: True)
    monkeypatch.setattr(
        loop,
        "run_item_session",
        lambda **_kwargs: loop.SessionOutcome(
            prompt_path=tmp_path / "item-12.md",
            exit_code=0,
            elapsed_seconds=5,
            export_payload=None,
        ),
    )
    monkeypatch.setattr(
        loop,
        "fetch_issue",
        lambda *, repository_slug, issue_number: {"state": "open", "labels": []},
    )
    monkeypatch.setattr(
        loop,
        "fetch_session_pull_request",
        lambda *, repository_slug, issue_number: {"number": 14},
    )

    def fake_run_pipeline(*, context: loop.LoopContext, pr_number: int, progress: object) -> int:
        pipeline_calls.append((pr_number, progress))
        return EXIT_CODE_SUCCESS

    monkeypatch.setattr(loop, "run_pipeline", fake_run_pipeline)
    monkeypatch.setattr(loop, "post_cost_comment", lambda **_kwargs: None)
    monkeypatch.setattr(loop, "verify_escalation_evidence", lambda **_kwargs: None)
    monkeypatch.setattr(loop, "record_watch_after_work", lambda **_kwargs: {})
    monkeypatch.setattr(
        loop,
        "post_control_comment",
        lambda *, repository_slug, control_issue_number, comment_text: control_comments.append(
            comment_text
        ),
    )
    assert loop.work_reference(
        context=context,
        reference=reference,
        authorized_logins={"member"},
        retried_references={},
    )
    assert pipeline_calls == [(14, pipeline_calls[0][1])]
    assert pipeline_calls[0][1] is not None
    assert len(control_comments) == 1
    assert "landed the session's pull request 14" in control_comments[0]


def test_work_reference_dispatches_a_pull_request_to_the_pipeline(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """A pull request reference runs the pipeline directly, claimed first."""
    reference = loop.ItemReference(comment_id=9, item_number=13)
    context = _loop_test_context(tmp_path)
    control_comments: list[str] = []
    claims: list[bool] = []
    monkeypatch.setattr(
        loop,
        "fetch_referenced_item",
        lambda *, repository_slug, item_number: (
            False,
            {"number": item_number, "state": "open", "labels": [], "pull_request": {}},
        ),
    )
    monkeypatch.setattr(
        loop,
        "fetch_pull_request",
        lambda *, repository_slug, pr_number: {
            "number": pr_number,
            "state": "open",
            "labels": [],
        },
    )
    monkeypatch.setattr(loop, "item_skip_reason", lambda **_kwargs: None)

    def fake_claim(*, item_number: int, is_pull_request: bool) -> bool:
        claims.append(is_pull_request)
        return True

    monkeypatch.setattr(loop, "claim_referenced_item", fake_claim)

    def fake_run_pipeline(*, context: loop.LoopContext, pr_number: int, progress: object) -> int:
        return EXIT_CODE_CRITERIA_UNMET

    monkeypatch.setattr(loop, "run_pipeline", fake_run_pipeline)
    monkeypatch.setattr(loop, "record_watch_after_work", lambda **_kwargs: {})
    monkeypatch.setattr(
        loop,
        "post_control_comment",
        lambda *, repository_slug, control_issue_number, comment_text: control_comments.append(
            comment_text
        ),
    )
    assert loop.work_reference(
        context=context,
        reference=reference,
        authorized_logins={"member"},
        retried_references={},
    )
    assert claims == [True]
    assert len(control_comments) == 1
    assert "parked pull request 13" in control_comments[0]
    assert "read the pipeline verdict comment" in control_comments[0]


def test_comment_created_after_returns_false_on_a_naive_aware_comparison() -> None:
    """A naive timestamp against an aware waterline never counts (TypeError path)."""
    comment = fake_comment(
        comment_id=1, login="owner", body="stop", created_at="2026-12-03T10:00:00"
    )
    assert (
        loop.comment_created_after(comment=comment, started_at="2026-12-03T09:00:00+00:00") is False
    )


def test_announce_loop_start_reads_the_poll_interval_and_logs_the_start(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """The poll interval comes from the setting; the start lands in the trace."""
    log_file = tmp_path / "loop.log"
    journal = SessionJournal(log_file=log_file)
    monkeypatch.setattr(
        loop,
        "read_integer_setting",
        lambda *, variable_name, default_value: 42,
    )
    interval = loop.announce_loop_start(repository_slug="owner/repository", journal=journal)
    assert interval == 42
    assert "loop started" in log_file.read_text(encoding="utf-8")


def test_build_loop_context_assembles_prompts_and_shared_budgets(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """The context wires the prompt directory, template and the shared budgets."""
    monkeypatch.setattr(loop, "REPOSITORY_ROOT", tmp_path)
    monkeypatch.setattr(loop, "load_loop_prompt_template", lambda: "template text")
    monkeypatch.setattr(loop, "load_routing_table", lambda: None)
    monkeypatch.setattr(
        loop,
        "read_integer_setting",
        lambda *, variable_name, default_value: default_value + 1,
    )
    journal = SessionJournal(log_file=tmp_path / "loop.log")
    context = loop.build_loop_context(
        repository_slug="owner/repository", control_issue_number=100, journal=journal
    )
    assert context.repository_slug == "owner/repository"
    assert context.control_issue_number == 100
    assert context.prompt_template == "template text"
    assert context.prompt_directory.parent == tmp_path / ".loop" / "sessions"
    assert context.maximum_session_turns == DEFAULT_MAXIMUM_SESSION_TURNS + 1
    assert context.session_time_limit_seconds == DEFAULT_SESSION_TIME_LIMIT_SECONDS + 1
    assert context.heartbeat_seconds == DEFAULT_SESSION_HEARTBEAT_SECONDS + 1


def test_register_wires_the_loop_subcommand_to_the_runner() -> None:
    """`loop` parses to the polling entry point, with no option of its own."""
    parser = argparse.ArgumentParser()
    subparsers = parser.add_subparsers()
    loop.register(subparsers)
    arguments = parser.parse_args(["loop"])
    assert arguments.runner is loop.run


def test_run_retires_the_control_issue_on_stop_and_keeps_polling(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """A stop retires the polled issue; the next pass opens a fresh one (ADR-0024)."""
    context = _loop_test_context(tmp_path)
    passes: list[loop.LoopContext] = []

    def fake_refresh(*, context: loop.LoopContext, poll_seconds: int) -> loop.LoopContext:
        refreshed = (
            context if len(passes) == 0 else dataclasses.replace(context, control_issue_number=101)
        )
        passes.append(refreshed)
        return refreshed

    def fake_scan_stop(**_kwargs: object) -> str | None:
        return "owner" if len(passes) == 1 else None

    sleeps: list[float] = []

    def fake_sleep(seconds: float) -> None:
        sleeps.append(seconds)
        if len(sleeps) >= 3:
            raise _PollSentinelError

    def record_close(*, arguments: list[str]) -> argparse.Namespace:
        closes.append(arguments)
        return argparse.Namespace(returncode=0, stdout="", stderr="")

    closes: list[list[str]] = []
    monkeypatch.setattr(shutil, "which", lambda _command: "/usr/bin/vibe")
    monkeypatch.setattr(loop, "resolve_repository_slug", lambda: "owner/repository")
    monkeypatch.setattr(loop, "resolve_log_file_path", lambda: tmp_path / "loop.log")
    monkeypatch.setattr(loop, "read_integer_setting", lambda *, variable_name, default_value: 1)
    monkeypatch.setattr(loop, "resolve_open_control_issue", lambda *, repository_slug: 100)
    monkeypatch.setattr(loop, "build_loop_context", lambda **_kwargs: context)
    monkeypatch.setattr(loop, "refresh_control_issue", fake_refresh)
    monkeypatch.setattr(loop, "load_consumed_references", lambda **_kwargs: set())
    monkeypatch.setattr(loop, "load_retried_references", lambda *, state_path: {})
    monkeypatch.setattr(loop, "load_answered_watches", lambda *, state_path: {})
    monkeypatch.setattr(loop, "watches_state_path", lambda: tmp_path / "answered-watches.json")
    monkeypatch.setattr(
        loop,
        "fetch_item_comments",
        lambda *, repository_slug, item_number: [{"id": 1}] if item_number == 100 else [],
    )
    monkeypatch.setattr(loop, "resolve_authorized_logins", lambda *, repository_slug: {"owner"})
    monkeypatch.setattr(loop, "scan_stop_command", fake_scan_stop)
    monkeypatch.setattr(loop, "scan_references", lambda *, comments, authorized_logins: [])
    monkeypatch.setattr(loop, "next_pending_reference", lambda *, references, consumed: None)
    monkeypatch.setattr(time, "sleep", fake_sleep)
    monkeypatch.setattr(loop, "try_gh", record_close)
    with pytest.raises(_PollSentinelError):
        loop.run(arguments=argparse.Namespace())
    assert len(closes) == 1
    assert closes[0][:3] == ["issue", "close", "100"]
    comment = closes[0][closes[0].index("--comment") + 1]
    assert "keeps running" in comment
    assert not re.search(r"#\d", comment)
    assert [polled.control_issue_number for polled in passes] == [100, 101, 101]
    assert len(sleeps) == 3


def test_run_once_mode_stop_retires_and_ends_the_pass(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """Once mode: a stop retires the issue; nothing is worked; the exit is criteria unmet."""
    context = _loop_test_context(tmp_path)
    monkeypatch.setenv(loop.LOOP_ONCE_VARIABLE, "1")
    closes: list[list[str]] = []

    def record_close(*, arguments: list[str]) -> argparse.Namespace:
        closes.append(arguments)
        return argparse.Namespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(shutil, "which", lambda _command: "/usr/bin/vibe")
    monkeypatch.setattr(loop, "resolve_repository_slug", lambda: "owner/repository")
    monkeypatch.setattr(loop, "resolve_log_file_path", lambda: tmp_path / "loop.log")
    monkeypatch.setattr(loop, "read_integer_setting", lambda *, variable_name, default_value: 1)
    monkeypatch.setattr(loop, "resolve_open_control_issue", lambda *, repository_slug: 100)
    monkeypatch.setattr(loop, "build_loop_context", lambda **_kwargs: context)
    monkeypatch.setattr(loop, "refresh_control_issue", lambda *, context, poll_seconds: context)
    monkeypatch.setattr(loop, "load_consumed_references", lambda **_kwargs: set())
    monkeypatch.setattr(loop, "load_retried_references", lambda *, state_path: {})
    monkeypatch.setattr(loop, "load_answered_watches", lambda *, state_path: {})
    monkeypatch.setattr(
        loop,
        "fetch_item_comments",
        lambda *, repository_slug, item_number: [
            fake_comment(comment_id=1, login="owner", body="stop")
        ],
    )
    monkeypatch.setattr(loop, "resolve_authorized_logins", lambda *, repository_slug: {"owner"})
    monkeypatch.setattr(loop, "scan_stop_command", lambda **_kwargs: "owner")
    monkeypatch.setattr(loop, "try_gh", record_close)
    assert loop.run(arguments=argparse.Namespace()) == EXIT_CODE_CRITERIA_UNMET
    assert len(closes) == 1
    assert closes[0][:3] == ["issue", "close", "100"]


def test_session_verdict_names_every_attempt_when_retried() -> None:
    """A retried reference's verdict names both attempts (ADR-0019 draft)."""
    attempts = [
        "attempt 1: exit 1 after 00:05, cost: no export.json in /tmp/x",
        "attempt 2: exit 0 after 12:03, cost: model: test",
    ]
    verdict = loop.render_session_verdict(
        item_number=12,
        is_pull_request=False,
        exit_code=0,
        elapsed_seconds=723,
        cost_summary="model: test",
        stays_claimed=False,
        attempts=attempts,
    )
    assert "Attempts: attempt 1: exit 1" in verdict
    assert "attempt 2: exit 0 after 12:03" in verdict
    assert loop.ITEM_REFERENCE_PATTERN.search(verdict) is None
    plain = loop.render_session_verdict(
        item_number=12,
        is_pull_request=False,
        exit_code=0,
        elapsed_seconds=723,
        cost_summary="model: test",
        stays_claimed=False,
    )
    assert "Attempts:" not in plain


def test_retried_references_state_round_trips(tmp_path: Path) -> None:
    """The retry cap persists across restarts (ADR-0019 draft)."""
    state_path = tmp_path / ".loop" / "retried-references.json"
    retried = {(9, 21): 1}
    loop.save_retried_references(state_path=state_path, retried=retried)
    assert loop.load_retried_references(state_path=state_path) == {
        (9, 21): MAXIMUM_INFRASTRUCTURE_RETRIES
    }
    assert loop.load_retried_references(state_path=tmp_path / "absent.json") == {}


def test_work_reference_retries_once_on_infrastructure_failure(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Flag on + infra crash: a second session runs, the verdict names both."""
    monkeypatch.setenv(INFRASTRUCTURE_RETRY_VARIABLE, "1")
    reference = loop.ItemReference(comment_id=9, item_number=12)
    context = _loop_test_context(tmp_path)
    sessions: list[int] = []
    control_comments: list[str] = []
    monkeypatch.setattr(
        loop,
        "fetch_referenced_item",
        lambda *, repository_slug, item_number: (
            False,
            {"number": item_number, "state": "open", "labels": [], "body": "criteria"},
        ),
    )
    monkeypatch.setattr(loop, "item_skip_reason", lambda **_kwargs: None)
    monkeypatch.setattr(loop, "claim_referenced_item", lambda **_kwargs: True)

    def fake_run_item_session(
        *,
        context: loop.LoopContext,
        reference: loop.ItemReference,
        item: dict[str, object],
        authorized_logins: set[str],
        attempt_number: int = 1,
    ) -> loop.SessionOutcome:
        sessions.append(attempt_number)
        if attempt_number == 1:
            return loop.SessionOutcome(
                prompt_path=tmp_path / "p1.md", exit_code=1, elapsed_seconds=5, export_payload=None
            )
        return loop.SessionOutcome(
            prompt_path=tmp_path / "p2.md",
            exit_code=0,
            elapsed_seconds=60,
            export_payload={"stop_reason": "end_turn"},
        )

    monkeypatch.setattr(loop, "run_item_session", fake_run_item_session)
    monkeypatch.setattr(
        loop,
        "fetch_issue",
        lambda *, repository_slug, issue_number: {"state": "open", "labels": []},
    )
    monkeypatch.setattr(
        loop,
        "fetch_session_pull_request",
        lambda *, repository_slug, issue_number: None,
    )
    monkeypatch.setattr(
        loop,
        "post_control_comment",
        lambda *, repository_slug, control_issue_number, comment_text: control_comments.append(
            comment_text
        ),
    )
    monkeypatch.setattr(loop, "post_cost_comment", lambda **_kwargs: None)
    monkeypatch.setattr(loop, "verify_escalation_evidence", lambda **_kwargs: None)
    monkeypatch.setattr(loop, "record_watch_after_work", lambda **_kwargs: {})
    retried: dict[tuple[int, int], int] = {}
    assert loop.work_reference(
        context=context,
        reference=reference,
        authorized_logins={"member"},
        retried_references=retried,
    )
    assert sessions == [1, 2]
    assert retried == {(9, 12): 1}
    assert "Attempts:" in control_comments[0]
    assert "attempt 1: exit 1" in control_comments[0]
    assert "attempt 2: exit 0" in control_comments[0]


def test_work_reference_caps_at_one_retry_per_reference(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A reference already at the cap gets no second retry, even on a new crash."""
    monkeypatch.setenv(INFRASTRUCTURE_RETRY_VARIABLE, "1")
    reference = loop.ItemReference(comment_id=9, item_number=12)
    context = _loop_test_context(tmp_path)
    sessions: list[int] = []
    monkeypatch.setattr(
        loop,
        "fetch_referenced_item",
        lambda *, repository_slug, item_number: (
            False,
            {"number": item_number, "state": "open", "labels": [], "body": "criteria"},
        ),
    )
    monkeypatch.setattr(loop, "item_skip_reason", lambda **_kwargs: None)
    monkeypatch.setattr(loop, "claim_referenced_item", lambda **_kwargs: True)

    def fake_crashing_session(
        *,
        context: loop.LoopContext,
        reference: loop.ItemReference,
        item: dict[str, object],
        authorized_logins: set[str],
        attempt_number: int = 1,
    ) -> loop.SessionOutcome:
        sessions.append(attempt_number)
        return loop.SessionOutcome(
            prompt_path=tmp_path / f"p{attempt_number}.md",
            exit_code=1,
            elapsed_seconds=5,
            export_payload=None,
        )

    monkeypatch.setattr(loop, "run_item_session", fake_crashing_session)
    monkeypatch.setattr(
        loop,
        "fetch_issue",
        lambda *, repository_slug, issue_number: {"state": "open", "labels": []},
    )
    monkeypatch.setattr(loop, "post_control_comment", lambda **_kwargs: None)
    monkeypatch.setattr(loop, "post_cost_comment", lambda **_kwargs: None)
    monkeypatch.setattr(loop, "verify_escalation_evidence", lambda **_kwargs: None)
    monkeypatch.setattr(loop, "record_watch_after_work", lambda **_kwargs: {})
    retried = {(9, 12): MAXIMUM_INFRASTRUCTURE_RETRIES}
    assert loop.work_reference(
        context=context,
        reference=reference,
        authorized_logins={"member"},
        retried_references=retried,
    )
    assert sessions == [1]


def test_answered_watches_state_round_trips(tmp_path: Path) -> None:
    """The watch state survives a restart; corrupt state starts empty."""
    state_path = tmp_path / "answered-watches.json"
    watches = {
        12: loop.AnsweredWatch(number=12, is_pull_request=False, last_comment_id=77),
    }
    loop.save_answered_watches(state_path=state_path, watches=watches)
    assert loop.load_answered_watches(state_path=state_path) == watches
    state_path.write_text("not json", encoding="utf-8")
    assert loop.load_answered_watches(state_path=state_path) == {}
    assert loop.load_answered_watches(state_path=tmp_path / "absent.json") == {}


def test_record_watch_after_work_watches_an_escalated_item(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """A parked escalation enters the watch list, watermarked past the loop's comments."""
    context = _loop_test_context(tmp_path)
    monkeypatch.setattr(loop, "watches_state_path", lambda: tmp_path / "answered-watches.json")
    monkeypatch.setattr(
        loop,
        "fetch_issue",
        lambda *, repository_slug, issue_number: {
            "state": "open",
            "labels": [{"name": "needs-human"}],
        },
    )
    monkeypatch.setattr(
        loop,
        "fetch_item_comments",
        lambda *, repository_slug, item_number: [{"id": 76}, {"id": 77}],
    )
    watches = loop.record_watch_after_work(
        context=context,
        item_number=12,
        is_pull_request=False,
    )
    assert watches == {12: loop.AnsweredWatch(number=12, is_pull_request=False, last_comment_id=77)}


def test_record_watch_after_work_drops_the_watch_without_a_label(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """An item without an escalation label leaves the watch list."""
    context = _loop_test_context(tmp_path)
    state_path = tmp_path / "answered-watches.json"
    loop.save_answered_watches(
        state_path=state_path,
        watches={12: loop.AnsweredWatch(number=12, is_pull_request=False, last_comment_id=77)},
    )
    monkeypatch.setattr(loop, "watches_state_path", lambda: state_path)
    monkeypatch.setattr(
        loop,
        "fetch_issue",
        lambda *, repository_slug, issue_number: {"state": "open", "labels": []},
    )
    watches = loop.record_watch_after_work(
        context=context,
        item_number=12,
        is_pull_request=False,
    )
    assert watches == {}


def test_next_answered_watch_picks_up_an_authorized_answer(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """A post-watermark authorized comment is the answer; a stranger's is not."""
    context = _loop_test_context(tmp_path)
    monkeypatch.setattr(loop, "watches_state_path", lambda: tmp_path / "answered-watches.json")
    monkeypatch.setattr(
        loop,
        "fetch_issue",
        lambda *, repository_slug, issue_number: {
            "state": "open",
            "labels": [{"name": "needs-human"}],
        },
    )
    watch = loop.AnsweredWatch(number=12, is_pull_request=False, last_comment_id=50)
    watches = {12: watch}

    def comments_with(login: str) -> list[dict[str, object]]:
        return [
            {"id": 49, "user": {"login": "member"}},
            {"id": 51, "user": {"login": login}},
        ]

    monkeypatch.setattr(
        loop,
        "fetch_item_comments",
        lambda *, repository_slug, item_number: comments_with("member"),
    )
    answered = loop.next_answered_watch(
        context=context,
        authorized_logins={"member"},
        watches=dict(watches),
    )
    assert answered == watch
    monkeypatch.setattr(
        loop,
        "fetch_item_comments",
        lambda *, repository_slug, item_number: comments_with("stranger"),
    )
    assert (
        loop.next_answered_watch(
            context=context,
            authorized_logins={"member"},
            watches=dict(watches),
        )
        is None
    )


def test_next_answered_watch_drops_a_closed_or_unlabeled_item(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """A closed item, or a human-removed label, leaves the watch list."""
    context = _loop_test_context(tmp_path)
    state_path = tmp_path / "answered-watches.json"
    monkeypatch.setattr(loop, "watches_state_path", lambda: state_path)
    items = {
        12: {"state": "closed", "labels": [{"name": "needs-human"}]},
        13: {"state": "open", "labels": []},
    }
    monkeypatch.setattr(
        loop,
        "fetch_issue",
        lambda *, repository_slug, issue_number: items[issue_number],
    )
    watches = {
        12: loop.AnsweredWatch(number=12, is_pull_request=False, last_comment_id=50),
        13: loop.AnsweredWatch(number=13, is_pull_request=True, last_comment_id=51),
    }
    assert (
        loop.next_answered_watch(context=context, authorized_logins={"member"}, watches=watches)
        is None
    )
    assert loop.load_answered_watches(state_path=state_path) == {}


def test_read_once_mode_follows_the_fail_closed_flag_contract(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """LOOP_ONCE uses the shared flag contract: explicit truthy only."""
    monkeypatch.delenv(loop.LOOP_ONCE_VARIABLE, raising=False)
    assert loop.read_once_mode() is False
    for truthy in ("1", "true", "YES", "On"):
        monkeypatch.setenv(loop.LOOP_ONCE_VARIABLE, truthy)
        assert loop.read_once_mode() is True
    for falsy in ("", "0", "false", "maybe"):
        monkeypatch.setenv(loop.LOOP_ONCE_VARIABLE, falsy)
        assert loop.read_once_mode() is False


def test_read_waterline_falls_back_when_unset_or_empty(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """No explicit waterline means the caller's fallback wins."""
    fallback = "2026-12-05T09:00:00+00:00"
    monkeypatch.delenv(loop.LOOP_WATERLINE_VARIABLE, raising=False)
    assert loop.read_waterline(fallback=fallback) == fallback
    monkeypatch.setenv(loop.LOOP_WATERLINE_VARIABLE, "  ")
    assert loop.read_waterline(fallback=fallback) == fallback


def test_read_waterline_returns_a_valid_timestamp(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A parseable ISO 8601 waterline passes through unchanged."""
    monkeypatch.setenv(loop.LOOP_WATERLINE_VARIABLE, "2026-12-05T08:17:00+00:00")
    assert loop.read_waterline(fallback="fallback") == "2026-12-05T08:17:00+00:00"


def test_read_waterline_fails_closed_on_garbage(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An unparseable waterline aborts instead of guessing the stop window."""
    monkeypatch.setenv(loop.LOOP_WATERLINE_VARIABLE, "not-a-timestamp")
    try:
        loop.read_waterline(fallback="2026-12-05T09:00:00+00:00")
    except SystemExit as error:
        assert error.code == EXIT_CODE_PROTOCOL_FAILURE
    else:
        raise AssertionError("an invalid waterline must fail closed")


def test_run_poll_loop_once_mode_works_one_reference_then_exits(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Once mode: one worked reference ends the pass with count 1 (exit contract anchor)."""
    reference = loop.ItemReference(comment_id=9, item_number=12)
    context = _loop_test_context(tmp_path)
    monkeypatch.setattr(loop, "refresh_control_issue", lambda *, context, poll_seconds: context)
    monkeypatch.setattr(
        loop,
        "fetch_item_comments",
        lambda *, repository_slug, item_number: [{"id": 9}],
    )
    monkeypatch.setattr(loop, "resolve_authorized_logins", lambda *, repository_slug: {"member"})
    monkeypatch.setattr(loop, "scan_stop_command", lambda **_kwargs: None)
    monkeypatch.setattr(loop, "load_answered_watches", lambda *, state_path: {})
    monkeypatch.setattr(loop, "next_answered_watch", lambda **_kwargs: None)
    monkeypatch.setattr(loop, "scan_references", lambda *, comments, authorized_logins: [reference])
    monkeypatch.setattr(
        loop,
        "next_pending_reference",
        lambda *, references, consumed: reference if reference not in consumed else None,
    )
    monkeypatch.setattr(loop, "work_pending_reference", lambda **_kwargs: True)
    worked = loop.run_poll_loop(
        context=context,
        consumed=set(),
        retried={},
        state_path=tmp_path / "consumed.json",
        retried_state_path=tmp_path / "retried.json",
        once_mode=True,
        poll_seconds=0,
        loop_started_at="2026-12-05T10:00:00+00:00",
    )
    assert worked == 1


def test_run_poll_loop_once_mode_works_an_answered_watch_first(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """Once mode: an answered watch is worked ahead of a pending reference."""
    context = _loop_test_context(tmp_path)
    watch = loop.AnsweredWatch(number=12, is_pull_request=False, last_comment_id=50)
    monkeypatch.setattr(loop, "refresh_control_issue", lambda *, context, poll_seconds: context)
    monkeypatch.setattr(
        loop,
        "fetch_item_comments",
        lambda *, repository_slug, item_number: [{"id": 9}],
    )
    monkeypatch.setattr(loop, "resolve_authorized_logins", lambda *, repository_slug: {"member"})
    monkeypatch.setattr(loop, "scan_stop_command", lambda **_kwargs: None)
    monkeypatch.setattr(loop, "load_answered_watches", lambda *, state_path: {12: watch})
    monkeypatch.setattr(loop, "next_answered_watch", lambda **_kwargs: watch)
    monkeypatch.setattr(loop, "scan_references", lambda *, comments, authorized_logins: [])
    worked_watch: list[object] = []

    def fake_work_answered_watch(**kwargs: object) -> bool:
        worked_watch.append(kwargs["watch"])
        return True

    monkeypatch.setattr(loop, "work_answered_watch", fake_work_answered_watch)
    monkeypatch.setattr(loop, "record_watch_after_work", lambda **_kwargs: {})
    worked = loop.run_poll_loop(
        context=context,
        consumed=set(),
        retried={},
        state_path=tmp_path / "consumed.json",
        retried_state_path=tmp_path / "retried.json",
        once_mode=True,
        poll_seconds=0,
        loop_started_at="2026-12-05T10:00:00+00:00",
    )
    assert worked == 1
    assert worked_watch == [watch]


def test_run_once_mode_idle_returns_criteria_unmet(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """Once mode with nothing worked exits CRITERIA_UNMET (the honest idle verdict)."""
    monkeypatch.setenv(loop.LOOP_ONCE_VARIABLE, "1")
    monkeypatch.setattr(shutil, "which", lambda _command: "/usr/bin/vibe")
    monkeypatch.setattr(loop, "resolve_repository_slug", lambda: "owner/repository")
    monkeypatch.setattr(loop, "resolve_log_file_path", lambda: tmp_path / "loop.log")
    monkeypatch.setattr(loop, "resolve_open_control_issue", lambda *, repository_slug: 100)

    def fake_announce(**_kwargs: object) -> int:
        return 0

    def fake_build_context(**_kwargs: object) -> loop.LoopContext:
        return _loop_test_context(tmp_path)

    def fake_poll_loop(**_kwargs: object) -> int:
        return 0

    monkeypatch.setattr(loop, "announce_loop_start", fake_announce)
    monkeypatch.setattr(loop, "build_loop_context", fake_build_context)
    monkeypatch.setattr(loop, "load_consumed_references", lambda **_kwargs: set())
    monkeypatch.setattr(loop, "load_retried_references", lambda *, state_path: {})
    monkeypatch.setattr(loop, "run_poll_loop", fake_poll_loop)
    assert loop.run(arguments=argparse.Namespace()) == EXIT_CODE_CRITERIA_UNMET


def test_pool_wiring_is_pinned() -> None:
    """The loop/loop-pool make targets and the CLI registration are pinned."""
    makefile = (REPOSITORY_ROOT / "Makefile").read_text(encoding="utf-8")
    assert "loop:" in makefile
    assert "loop-pool:" in makefile
    assert pool_module in cli.COMMAND_MODULES
    assert loop in cli.COMMAND_MODULES
    registered = argparse.ArgumentParser()
    subparsers = registered.add_subparsers(dest="command", required=True)
    pool_module.register(subparsers)
    assert set(subparsers.choices) >= {"loop-pool"}
    cli_parser = cli.build_argument_parser()
    assert cli_parser.parse_args(["loop"]).runner is loop.run
    assert cli_parser.parse_args(["loop-pool"]).runner is pool_module.run
