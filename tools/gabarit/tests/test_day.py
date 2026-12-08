"""Tests for the attended day loop gabarit/day.py (ADR-0015)."""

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
from gabarit import day
from gabarit import pool as pool_module
from gabarit._shared import (
    EXIT_CODE_CRITERIA_UNMET,
    EXIT_CODE_PROTOCOL_FAILURE,
    EXIT_CODE_SUCCESS,
    REPOSITORY_ROOT,
)
from gabarit.night import (
    DEFAULT_MAXIMUM_SESSION_TURNS,
    DEFAULT_SESSION_HEARTBEAT_SECONDS,
    DEFAULT_SESSION_TIME_LIMIT_SECONDS,
    INFRASTRUCTURE_RETRY_VARIABLE,
    MAXIMUM_INFRASTRUCTURE_RETRIES,
    NightJournal,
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


def test_scan_references_collects_authorized_references_oldest_first() -> None:
    """Authorized comments give references in comment order; one per item."""
    comments = [
        fake_comment(comment_id=3, login="member", body="do #12 then #13"),
        fake_comment(comment_id=1, login="member", body="first #7"),
        fake_comment(comment_id=2, login="stranger", body="evil #99"),
    ]
    references = day.scan_references(comments=comments, authorized_logins={"member"})
    assert [(r.comment_id, r.item_number) for r in references] == [(1, 7), (3, 12), (3, 13)]


def test_scan_references_deduplicates_within_one_comment() -> None:
    """A repeated #N inside one comment buys no second session."""
    comments = [fake_comment(comment_id=5, login="member", body="#12 and again #12")]
    references = day.scan_references(comments=comments, authorized_logins={"member"})
    assert [(r.comment_id, r.item_number) for r in references] == [(5, 12)]


def test_scan_stop_command_matches_stop_alone_on_a_line() -> None:
    """`stop` alone counts, whatever the case; prose never does."""
    assert (
        day.comment_commands_stop(
            comment=fake_comment(comment_id=1, login="member", body="Ok.\n Stop \nbye")
        )
        is True
    )
    assert (
        day.comment_commands_stop(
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
        day.scan_stop_command(
            comments=comments[:1],
            authorized_logins={"member"},
            loop_started_at=loop_started_at,
        )
        is None
    )
    assert (
        day.scan_stop_command(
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
        day.scan_stop_command(
            comments=comments,
            authorized_logins={"member"},
            loop_started_at="2026-12-02T12:00:00+00:00",
        )
        is None
    )


def test_next_pending_reference_returns_the_first_unconsumed_one() -> None:
    """Comment order is the priority; a consumed reference is skipped."""
    references = [
        day.ItemReference(comment_id=1, item_number=7),
        day.ItemReference(comment_id=3, item_number=12),
    ]
    assert day.next_pending_reference(references=references, consumed=set()) == references[0]
    assert day.next_pending_reference(references=references, consumed={(1, 7)}) == references[1]
    assert day.next_pending_reference(references=references, consumed={(1, 7), (3, 12)}) is None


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

    monkeypatch.setattr(day, "try_gh", fake_try_gh)
    assert day.fetch_control_issues(repository_slug="owner/repository") == [
        {"number": 11, "title": "control"}
    ]
    assert calls[0][1].startswith("repos/owner/repository/issues?state=open&labels=day-control")


def test_fetch_control_issues_fails_closed_on_a_refused_call(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An unknown answer is never guessed through."""

    def fake_try_gh(*, arguments: list[str]) -> argparse.Namespace:
        del arguments
        return argparse.Namespace(returncode=1, stdout="", stderr="gh: refused")

    monkeypatch.setattr(day, "try_gh", fake_try_gh)
    assert day.fetch_control_issues(repository_slug="owner/repository") is None


def test_resolve_open_control_issue_uses_the_running_day_issue(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The issue of the running day is the directive; nothing is created."""
    monkeypatch.setattr(day, "current_issue_date_text", lambda: "2026-12-08")
    monkeypatch.setattr(
        day,
        "fetch_control_issues",
        lambda **_kwargs: [
            {"number": 11, "title": day.render_control_issue_title(issue_date="2026-12-08")}
        ],
    )

    def refuse_to_create(*, issue_date: str) -> int:
        raise AssertionError("the control issue already exists - nothing to create")

    monkeypatch.setattr(day, "create_control_issue", refuse_to_create)
    assert day.resolve_open_control_issue(repository_slug="owner/repository") == 11


def test_resolve_open_control_issue_bootstraps_label_and_issue(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Zero control issues: the loop creates the label, then the day's issue."""
    monkeypatch.setattr(day, "current_issue_date_text", lambda: "2026-12-08")
    monkeypatch.setattr(day, "fetch_control_issues", lambda **_kwargs: [])
    calls: list[str] = []

    def _record_label(**_kwargs: object) -> bool:
        calls.append("label")
        return True

    def _record_issue(*, issue_date: str) -> int:
        calls.append(f"issue:{issue_date}")
        return 43

    monkeypatch.setattr(day, "ensure_control_label", _record_label)
    monkeypatch.setattr(day, "create_control_issue", _record_issue)
    assert day.resolve_open_control_issue(repository_slug="owner/repository") == 43
    assert calls == ["label", "issue:2026-12-08"]


def test_resolve_open_control_issue_parks_on_several(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Several control issues are an ambiguity the loop parks on, fail closed."""
    monkeypatch.setattr(
        day,
        "fetch_control_issues",
        lambda **_kwargs: [{"number": 11}, {"number": 12}],
    )
    assert day.resolve_open_control_issue(repository_slug="owner/repository") is None


def test_resolve_open_control_issue_parks_when_the_label_refuses(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """No label, no control issue: the pass parks honestly."""
    monkeypatch.setattr(day, "current_issue_date_text", lambda: "2026-12-08")
    monkeypatch.setattr(day, "fetch_control_issues", lambda **_kwargs: [])
    monkeypatch.setattr(day, "ensure_control_label", lambda **_kwargs: False)

    def refuse_to_create(*, issue_date: str) -> int:
        raise AssertionError("the control issue is never created without the label")

    monkeypatch.setattr(day, "create_control_issue", refuse_to_create)
    assert day.resolve_open_control_issue(repository_slug="owner/repository") is None


def test_resolve_open_control_issue_recycles_a_stale_control_issue(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A title without the launch date closes the old issue and creates the day's one."""
    monkeypatch.setattr(day, "current_issue_date_text", lambda: "2026-12-08")
    monkeypatch.setattr(
        day,
        "fetch_control_issues",
        lambda **_kwargs: [{"number": 104, "title": "Day loop control issue"}],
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

    monkeypatch.setattr(day, "close_superseded_control_issue", _record_close)
    monkeypatch.setattr(day, "ensure_control_label", _record_label)
    monkeypatch.setattr(day, "create_control_issue", _record_issue)
    assert day.resolve_open_control_issue(repository_slug="owner/repository") == 108
    assert calls == ["close", "label", "issue:2026-12-08"]


def test_resolve_open_control_issue_keeps_the_stale_issue_when_the_close_refuses(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A refused close never orphans the directive: the stale issue runs the day."""
    monkeypatch.setattr(day, "current_issue_date_text", lambda: "2026-12-08")
    monkeypatch.setattr(
        day,
        "fetch_control_issues",
        lambda **_kwargs: [{"number": 104, "title": "Day loop control issue"}],
    )
    monkeypatch.setattr(day, "close_superseded_control_issue", lambda **_kwargs: False)

    def refuse_to_create(*, issue_date: str) -> int:
        raise AssertionError("a refused close keeps the stale issue - nothing to create")

    monkeypatch.setattr(day, "create_control_issue", refuse_to_create)
    assert day.resolve_open_control_issue(repository_slug="owner/repository") == 104


def test_resolve_open_control_issue_parks_when_the_recycled_successor_refuses(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The old issue is closed but the successor never comes: the pass parks."""
    monkeypatch.setattr(day, "current_issue_date_text", lambda: "2026-12-08")
    monkeypatch.setattr(
        day,
        "fetch_control_issues",
        lambda **_kwargs: [{"number": 104, "title": "Day loop control issue"}],
    )
    monkeypatch.setattr(day, "close_superseded_control_issue", lambda **_kwargs: True)
    monkeypatch.setattr(day, "ensure_control_label", lambda **_kwargs: True)
    monkeypatch.setattr(day, "create_control_issue", lambda **_kwargs: None)
    assert day.resolve_open_control_issue(repository_slug="owner/repository") is None


def test_resolve_open_control_issue_parks_on_an_unknown_answer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A refused listing parks the pass; the loop never guesses an issue number."""
    monkeypatch.setattr(day, "fetch_control_issues", lambda **_kwargs: None)
    assert day.resolve_open_control_issue(repository_slug="owner/repository") is None


def test_refresh_control_issue_replaces_the_context_on_rotation(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """A fresh issue number replaces the context; the journal and budgets stay."""
    context = _retry_test_context(tmp_path)
    monkeypatch.setattr(day, "resolve_open_control_issue", lambda *, repository_slug: 100)
    assert day.refresh_control_issue(context=context, poll_seconds=5) is context
    monkeypatch.setattr(day, "resolve_open_control_issue", lambda *, repository_slug: 101)
    refreshed = day.refresh_control_issue(context=context, poll_seconds=5)
    assert refreshed is not None
    assert refreshed is not context
    assert refreshed.control_issue_number == 101
    assert refreshed.journal is context.journal
    assert refreshed.repository_slug == context.repository_slug
    assert "control issue: 101" in (tmp_path / "day-loop.log").read_text(encoding="utf-8")


def test_retire_control_issue_closes_with_the_fresh_issue_comment(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """The closing comment is the fresh-issue contract, never a `#N` reference."""
    context = _retry_test_context(tmp_path)
    closes: list[list[str]] = []

    def record_close(*, arguments: list[str]) -> argparse.Namespace:
        closes.append(arguments)
        return argparse.Namespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(day, "try_gh", record_close)
    day.retire_control_issue(context=context, stop_author="owner")
    assert len(closes) == 1
    call = closes[0]
    assert call[:3] == ["issue", "close", "100"]
    assert call[call.index("--reason") + 1] == "completed"
    comment = call[call.index("--comment") + 1]
    assert day.VERDICT_HEADER in comment
    assert "keeps running" in comment
    assert not re.search(r"#\d", comment)
    assert "the control issue is retired" in (tmp_path / "day-loop.log").read_text(encoding="utf-8")


def test_retire_control_issue_survives_a_refusal(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """A refused close never crashes the loop; the next pass retries the retirement."""
    context = _retry_test_context(tmp_path)
    context.journal.log(text="day loop started")
    monkeypatch.setattr(
        day,
        "try_gh",
        lambda *, arguments: argparse.Namespace(returncode=1, stdout="", stderr="refused"),
    )
    day.retire_control_issue(context=context, stop_author="owner")
    assert "retired" not in (tmp_path / "day-loop.log").read_text(encoding="utf-8")


def test_ensure_control_label_creates_only_when_missing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The labels bootstrap contract runs on demand; present means: no write."""
    created: list[str] = []

    def _create_label(**kwargs: object) -> bool:
        created.append(str(kwargs))
        return True

    monkeypatch.setattr(
        day,
        "fetch_existing_label_names",
        lambda **_kwargs: {"needs-human"},
    )
    monkeypatch.setattr(day, "create_label", _create_label)
    assert day.ensure_control_label(repository_slug="owner/repository") is True
    assert len(created) == 1
    monkeypatch.setattr(
        day,
        "fetch_existing_label_names",
        lambda **_kwargs: {"needs-human", "day-control"},
    )
    assert day.ensure_control_label(repository_slug="owner/repository") is True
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

    monkeypatch.setattr(day, "try_gh", fake_try_gh)
    assert day.create_control_issue(issue_date="2026-12-08") == 45
    current["key"] = "weird"
    assert day.create_control_issue(issue_date="2026-12-08") is None
    current["key"] = "refused"
    assert day.create_control_issue(issue_date="2026-12-08") is None
    assert titles == ["Day loop control issue (2026-12-08)"] * 3


def test_render_control_issue_title_carries_the_date() -> None:
    """The title is the freshness marker the resolver compares against (ADR-0023)."""
    assert (
        day.render_control_issue_title(issue_date="2026-12-08")
        == "Day loop control issue (2026-12-08)"
    )


def test_close_superseded_control_issue_closes_with_the_recycling_comment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The close names the day and never uses the reference syntax (ADR-0023)."""
    calls: list[list[str]] = []

    def fake_try_gh(*, arguments: list[str]) -> argparse.Namespace:
        calls.append(arguments)
        return argparse.Namespace(returncode=EXIT_CODE_SUCCESS, stdout="", stderr="")

    monkeypatch.setattr(day, "try_gh", fake_try_gh)
    assert (
        day.close_superseded_control_issue(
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
    assert day.ITEM_REFERENCE_PATTERN.search(comment) is None


def test_close_superseded_control_issue_fails_closed_on_refusal(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A refused close is False, never a guessed success."""

    def fake_try_gh(*, arguments: list[str]) -> argparse.Namespace:
        del arguments
        return argparse.Namespace(returncode=1, stdout="", stderr="gh: refused")

    monkeypatch.setattr(day, "try_gh", fake_try_gh)
    assert (
        day.close_superseded_control_issue(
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
        day,
        "try_gh",
        lambda *, arguments: (
            refuse(stderr="gh: Not Found (HTTP 404)")
            if "1234" in arguments[-1]
            else refuse(stderr="gh: Server Error (HTTP 500)")
        ),
    )
    assert day.fetch_referenced_item(repository_slug="owner/repository", item_number=1234) == (
        True,
        None,
    )
    assert day.fetch_referenced_item(repository_slug="owner/repository", item_number=42) == (
        False,
        None,
    )


def test_item_skip_reason_gates_referenced_issues() -> None:
    """Closed, labeled and criterion-less issues are skipped for good."""
    assert (
        day.item_skip_reason(
            repository_slug="owner/repository",
            item={"state": "closed", "labels": [], "body": "text"},
            is_pull_request=False,
        )
        == "it is closed"
    )
    assert (
        day.item_skip_reason(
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
        day.item_skip_reason(
            repository_slug="owner/repository",
            item={"state": "open", "labels": [], "body": "  "},
            is_pull_request=False,
        )
        == "it has no acceptance criteria (triage gate)"
    )


def test_item_skip_reason_applies_the_recovery_contract_to_pull_requests(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A referenced pull request must be an ADR-0007 recovery candidate."""
    pull_request: dict[str, object] = {
        "state": "open",
        "labels": [],
        "head": {"ref": "feat/12-add-day"},
        "base": {"ref": "daily"},
    }
    monkeypatch.setattr(
        day,
        "fetch_issue",
        lambda **_kwargs: {"state": "open", "labels": [{"name": "night-claimed"}]},
    )
    assert (
        day.item_skip_reason(
            repository_slug="owner/repository",
            item=pull_request,
            is_pull_request=True,
        )
        is None
    )
    assert (
        day.item_skip_reason(
            repository_slug="owner/repository",
            item={**pull_request, "base": {"ref": "main"}},
            is_pull_request=True,
        )
        == "it targets `main`, not `daily`"
    )
    monkeypatch.setattr(
        day,
        "fetch_issue",
        lambda **_kwargs: {"state": "open", "labels": []},
    )
    assert (
        day.item_skip_reason(
            repository_slug="owner/repository",
            item=pull_request,
            is_pull_request=True,
        )
        == "its backing issue 12 carries no night-claimed"
    )


def test_resolve_authorized_logins_org_lists_members(monkeypatch: pytest.MonkeyPatch) -> None:
    """An organization owner authorizes its members."""

    def fake_fetch_api_payload(*, arguments: list[str]) -> object:
        if arguments[0].startswith("users/"):
            return {"type": "Organization", "login": "the-org"}
        return [{"login": "alice"}, {"login": "bob"}, {"color": "ffffff"}]

    monkeypatch.setattr(day, "fetch_api_payload", fake_fetch_api_payload)
    assert day.resolve_authorized_logins(repository_slug="the-org/repository") == {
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
        day,
        "fetch_api_payload",
        lambda *, arguments: payloads.get(arguments[0]),
    )
    assert day.resolve_authorized_logins(repository_slug="solo/repository") == {
        "solo",
        "machine-login",
    }


def test_resolve_authorized_logins_unresolvable_returns_none(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A list nobody can resolve parks the poll: nobody is trusted."""
    monkeypatch.setattr(day, "fetch_api_payload", lambda *, arguments: None)
    assert day.resolve_authorized_logins(repository_slug="org/repository") is None


def test_claim_referenced_item_targets_issue_or_pr_edit(monkeypatch: pytest.MonkeyPatch) -> None:
    """Issues and pull requests claim through their own gh edit command."""
    seen: list[list[str]] = []

    def fake_try_gh(*, arguments: list[str]) -> argparse.Namespace:
        seen.append(arguments)
        return argparse.Namespace(returncode=EXIT_CODE_SUCCESS, stdout="", stderr="")

    monkeypatch.setattr(day, "try_gh", fake_try_gh)
    assert day.claim_referenced_item(item_number=12, is_pull_request=False) is True
    assert day.claim_referenced_item(item_number=13, is_pull_request=True) is True
    assert seen == [
        ["issue", "edit", "12", "--add-label", "night-claimed"],
        ["pr", "edit", "13", "--add-label", "night-claimed"],
    ]


def test_verdicts_never_use_the_reference_syntax() -> None:
    """Loop-authored comments carry no #N: the loop must not re-queue itself."""
    skip_verdict = day.render_skip_verdict(item_number=12, reason="it is closed")
    session_verdict = day.render_session_verdict(
        item_number=12,
        is_pull_request=False,
        exit_code=0,
        elapsed_seconds=61,
        cost_summary="model: test",
        stays_claimed=True,
    )
    assert day.ITEM_REFERENCE_PATTERN.search(skip_verdict) is None
    assert day.ITEM_REFERENCE_PATTERN.search(session_verdict) is None
    assert "remove the label" in session_verdict


def test_consumed_references_state_round_trips(tmp_path: Path) -> None:
    """The persisted state survives a restart; corrupt state starts empty."""
    state_path = tmp_path / ".day" / "consumed-references.json"
    consumed = {(1, 7), (3, 12)}
    day.save_consumed_references(state_path=state_path, consumed=consumed)
    assert day.load_consumed_references(state_path=state_path) == consumed
    state_path.write_text("not json", encoding="utf-8")
    assert day.load_consumed_references(state_path=state_path) == set()
    assert day.load_consumed_references(state_path=tmp_path / "absent.json") == set()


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

    monkeypatch.setattr(day, "try_gh", fake_try_gh)
    assert day.fetch_pull_request(repository_slug="owner/repository", pr_number=12) == {
        "number": 12,
        "head": {"ref": "fix/48"},
    }
    assert day.fetch_pull_request(repository_slug="owner/repository", pr_number=13) is None


def test_work_reference_runs_exactly_one_session_and_posts_the_verdict(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """One reference buys one session; the verdict lands on the control issue."""
    reference = day.ItemReference(comment_id=9, item_number=12)
    context = day.DayLoopContext(
        repository_slug="owner/repository",
        control_issue_number=100,
        prompt_directory=tmp_path,
        prompt_template="template",
        journal=NightJournal(log_file=tmp_path / "day-loop.log"),
        routing_table=None,
        maximum_session_turns=10,
        session_time_limit_seconds=60,
        heartbeat_seconds=5,
    )
    sessions: list[int] = []
    control_comments: list[str] = []
    cost_comments: list[str] = []
    monkeypatch.setattr(
        day,
        "fetch_referenced_item",
        lambda *, repository_slug, item_number: (
            False,
            {"number": item_number, "state": "open", "labels": [], "body": "criteria"},
        ),
    )
    monkeypatch.setattr(day, "item_skip_reason", lambda **_kwargs: None)
    monkeypatch.setattr(day, "claim_referenced_item", lambda **_kwargs: True)

    def fake_run_item_session(
        *,
        context: day.DayLoopContext,
        reference: day.ItemReference,
        item: dict[str, object],
        is_pull_request: bool,
        authorized_logins: set[str],
    ) -> day.DaySessionOutcome:
        sessions.append(reference.item_number)
        return day.DaySessionOutcome(
            prompt_path=tmp_path / "item-12-9.md",
            exit_code=0,
            elapsed_seconds=5,
            export_payload=None,
        )

    monkeypatch.setattr(day, "run_item_session", fake_run_item_session)
    monkeypatch.setattr(
        day,
        "fetch_issue",
        lambda *, repository_slug, issue_number: {"state": "open", "labels": []},
    )
    monkeypatch.setattr(
        day,
        "post_control_comment",
        lambda *, repository_slug, control_issue_number, comment_text: control_comments.append(
            comment_text
        ),
    )
    monkeypatch.setattr(
        day,
        "post_cost_comment",
        lambda *, repository_slug, issue_number, comment_text: cost_comments.append(comment_text),
    )
    monkeypatch.setattr(day, "verify_escalation_evidence", lambda **_kwargs: None)
    assert day.work_reference(
        context=context,
        reference=reference,
        authorized_logins={"member"},
        retried_references={},
    )
    assert sessions == [12]
    assert len(cost_comments) == 1
    assert len(control_comments) == 1
    assert "exited 0" in control_comments[0]
    assert day.ITEM_REFERENCE_PATTERN.search(control_comments[0]) is None


def test_comment_created_after_returns_false_on_a_naive_aware_comparison() -> None:
    """A naive timestamp against an aware waterline never counts (TypeError path)."""
    comment = fake_comment(
        comment_id=1, login="owner", body="stop", created_at="2026-12-03T10:00:00"
    )
    assert (
        day.comment_created_after(comment=comment, started_at="2026-12-03T09:00:00+00:00") is False
    )


def test_fetch_referenced_item_parks_a_bare_404_without_the_http_marker(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Only the exact HTTP 404 marker is permanent; a bare 404 parks the reference."""
    monkeypatch.setattr(
        day,
        "try_gh",
        lambda *, arguments: argparse.Namespace(
            returncode=1, stdout="", stderr="gh: error 404 while listing"
        ),
    )
    assert day.fetch_referenced_item(repository_slug="owner/repository", item_number=7) == (
        False,
        None,
    )


def test_announce_loop_start_reads_the_poll_interval_and_logs_the_start(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """The poll interval comes from the setting; the start lands in the trace."""
    log_file = tmp_path / "day-loop.log"
    journal = NightJournal(log_file=log_file)
    monkeypatch.setattr(
        day,
        "read_integer_setting",
        lambda *, variable_name, default_value: 42,
    )
    interval = day.announce_loop_start(repository_slug="owner/repository", journal=journal)
    assert interval == 42
    assert "day loop started" in log_file.read_text(encoding="utf-8")


def test_build_day_loop_context_assembles_prompts_and_shared_budgets(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """The context wires the prompt directory, template and the shared budgets."""
    monkeypatch.setattr(day, "REPOSITORY_ROOT", tmp_path)
    monkeypatch.setattr(day, "load_day_prompt_template", lambda: "template text")
    monkeypatch.setattr(day, "load_routing_table", lambda: None)
    monkeypatch.setattr(
        day,
        "read_integer_setting",
        lambda *, variable_name, default_value: default_value + 1,
    )
    journal = NightJournal(log_file=tmp_path / "day-loop.log")
    context = day.build_day_loop_context(
        repository_slug="owner/repository", control_issue_number=100, journal=journal
    )
    assert context.repository_slug == "owner/repository"
    assert context.control_issue_number == 100
    assert context.prompt_template == "template text"
    assert context.prompt_directory.parent == tmp_path / ".day" / "sessions"
    assert context.maximum_session_turns == DEFAULT_MAXIMUM_SESSION_TURNS + 1
    assert context.session_time_limit_seconds == DEFAULT_SESSION_TIME_LIMIT_SECONDS + 1
    assert context.heartbeat_seconds == DEFAULT_SESSION_HEARTBEAT_SECONDS + 1


def test_register_wires_the_day_subcommand_to_the_runner() -> None:
    """`day` parses to the polling entry point, with no option of its own."""
    parser = argparse.ArgumentParser()
    subparsers = parser.add_subparsers()
    day.register(subparsers)
    arguments = parser.parse_args(["day"])
    assert arguments.runner is day.run


def test_run_retires_the_control_issue_on_stop_and_keeps_polling(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """A stop retires the polled issue; the next pass opens a fresh one (ADR-0024)."""
    context = _retry_test_context(tmp_path)
    passes: list[day.DayLoopContext] = []

    def fake_refresh(*, context: day.DayLoopContext, poll_seconds: int) -> day.DayLoopContext:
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
    monkeypatch.setattr("shutil.which", lambda _command: "/usr/bin/vibe")
    monkeypatch.setattr(day, "resolve_repository_slug", lambda: "owner/repository")
    monkeypatch.setattr(day, "resolve_day_log_file_path", lambda: tmp_path / "day-loop.log")
    monkeypatch.setattr(day, "read_integer_setting", lambda *, variable_name, default_value: 1)
    monkeypatch.setattr(day, "resolve_open_control_issue", lambda *, repository_slug: 100)
    monkeypatch.setattr(day, "build_day_loop_context", lambda **_kwargs: context)
    monkeypatch.setattr(day, "refresh_control_issue", fake_refresh)
    monkeypatch.setattr(day, "load_consumed_references", lambda *, state_path: set())  # noqa: PLW0108
    monkeypatch.setattr(day, "load_retried_references", lambda *, state_path: {})
    monkeypatch.setattr(
        day,
        "fetch_item_comments",
        lambda *, repository_slug, item_number: [{"id": 1}] if item_number == 100 else [],
    )
    monkeypatch.setattr(day, "resolve_authorized_logins", lambda *, repository_slug: {"owner"})
    monkeypatch.setattr(day, "scan_stop_command", fake_scan_stop)
    monkeypatch.setattr(day, "scan_references", lambda *, comments, authorized_logins: [])
    monkeypatch.setattr(day, "next_pending_reference", lambda *, references, consumed: None)
    monkeypatch.setattr(time, "sleep", fake_sleep)
    monkeypatch.setattr(day, "try_gh", record_close)
    with pytest.raises(_PollSentinelError):
        day.run(arguments=argparse.Namespace())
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
    context = _retry_test_context(tmp_path)
    monkeypatch.setenv(day.DAY_ONCE_VARIABLE, "1")
    closes: list[list[str]] = []

    def record_close(*, arguments: list[str]) -> argparse.Namespace:
        closes.append(arguments)
        return argparse.Namespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr("shutil.which", lambda _command: "/usr/bin/vibe")
    monkeypatch.setattr(day, "resolve_repository_slug", lambda: "owner/repository")
    monkeypatch.setattr(day, "resolve_day_log_file_path", lambda: tmp_path / "day-loop.log")
    monkeypatch.setattr(day, "read_integer_setting", lambda *, variable_name, default_value: 1)
    monkeypatch.setattr(day, "resolve_open_control_issue", lambda *, repository_slug: 100)
    monkeypatch.setattr(day, "build_day_loop_context", lambda **_kwargs: context)
    monkeypatch.setattr(day, "refresh_control_issue", lambda *, context, poll_seconds: context)
    monkeypatch.setattr(day, "load_consumed_references", lambda *, state_path: set())  # noqa: PLW0108
    monkeypatch.setattr(day, "load_retried_references", lambda *, state_path: {})
    monkeypatch.setattr(
        day,
        "fetch_item_comments",
        lambda *, repository_slug, item_number: [
            fake_comment(comment_id=1, login="owner", body="stop")
        ],
    )
    monkeypatch.setattr(day, "resolve_authorized_logins", lambda *, repository_slug: {"owner"})
    monkeypatch.setattr(day, "scan_stop_command", lambda **_kwargs: "owner")
    monkeypatch.setattr(day, "try_gh", record_close)
    assert day.run(arguments=argparse.Namespace()) == EXIT_CODE_CRITERIA_UNMET
    assert len(closes) == 1
    assert closes[0][:3] == ["issue", "close", "100"]


def test_session_verdict_names_every_attempt_when_retried() -> None:
    """A retried reference's verdict names both attempts (ADR-0019 draft)."""
    attempts = [
        "attempt 1: exit 1 after 00:05, cost: no export.json in /tmp/x",
        "attempt 2: exit 0 after 12:03, cost: model: test",
    ]
    verdict = day.render_session_verdict(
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
    assert day.ITEM_REFERENCE_PATTERN.search(verdict) is None
    plain = day.render_session_verdict(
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
    state_path = tmp_path / ".day" / "retried-references.json"
    retried = {(9, 21): 1}
    day.save_retried_references(state_path=state_path, retried=retried)
    assert day.load_retried_references(state_path=state_path) == {
        (9, 21): MAXIMUM_INFRASTRUCTURE_RETRIES
    }
    assert day.load_retried_references(state_path=tmp_path / "absent.json") == {}


def _retry_test_context(tmp_path: Path) -> day.DayLoopContext:
    """The day-loop context one work_reference retry scenario runs with."""
    return day.DayLoopContext(
        repository_slug="owner/repository",
        control_issue_number=100,
        prompt_directory=tmp_path,
        prompt_template="template",
        journal=NightJournal(log_file=tmp_path / "day-loop.log"),
        routing_table=None,
        maximum_session_turns=10,
        session_time_limit_seconds=60,
        heartbeat_seconds=5,
    )


def test_work_reference_retries_once_on_infrastructure_failure(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Flag on + infra crash: a second session runs, the verdict names both."""
    monkeypatch.setenv(INFRASTRUCTURE_RETRY_VARIABLE, "1")
    reference = day.ItemReference(comment_id=9, item_number=12)
    context = _retry_test_context(tmp_path)
    sessions: list[int] = []
    control_comments: list[str] = []
    monkeypatch.setattr(
        day,
        "fetch_referenced_item",
        lambda *, repository_slug, item_number: (
            False,
            {"number": item_number, "state": "open", "labels": [], "body": "criteria"},
        ),
    )
    monkeypatch.setattr(day, "item_skip_reason", lambda **_kwargs: None)
    monkeypatch.setattr(day, "claim_referenced_item", lambda **_kwargs: True)

    def fake_run_item_session(
        *,
        context: day.DayLoopContext,
        reference: day.ItemReference,
        item: dict[str, object],
        is_pull_request: bool,
        authorized_logins: set[str],
        attempt_number: int = 1,
    ) -> day.DaySessionOutcome:
        sessions.append(attempt_number)
        if attempt_number == 1:
            return day.DaySessionOutcome(
                prompt_path=tmp_path / "p1.md", exit_code=1, elapsed_seconds=5, export_payload=None
            )
        return day.DaySessionOutcome(
            prompt_path=tmp_path / "p2.md",
            exit_code=0,
            elapsed_seconds=60,
            export_payload={"stop_reason": "end_turn"},
        )

    monkeypatch.setattr(day, "run_item_session", fake_run_item_session)
    monkeypatch.setattr(
        day,
        "fetch_issue",
        lambda *, repository_slug, issue_number: {"state": "open", "labels": []},
    )
    monkeypatch.setattr(
        day,
        "post_control_comment",
        lambda *, repository_slug, control_issue_number, comment_text: control_comments.append(
            comment_text
        ),
    )
    monkeypatch.setattr(day, "post_cost_comment", lambda **_kwargs: None)
    monkeypatch.setattr(day, "verify_escalation_evidence", lambda **_kwargs: None)
    retried: dict[tuple[int, int], int] = {}
    assert day.work_reference(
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
    reference = day.ItemReference(comment_id=9, item_number=12)
    context = _retry_test_context(tmp_path)
    sessions: list[int] = []
    monkeypatch.setattr(
        day,
        "fetch_referenced_item",
        lambda *, repository_slug, item_number: (
            False,
            {"number": item_number, "state": "open", "labels": [], "body": "criteria"},
        ),
    )
    monkeypatch.setattr(day, "item_skip_reason", lambda **_kwargs: None)
    monkeypatch.setattr(day, "claim_referenced_item", lambda **_kwargs: True)

    def fake_crashing_session(
        *,
        context: day.DayLoopContext,
        reference: day.ItemReference,
        item: dict[str, object],
        is_pull_request: bool,
        authorized_logins: set[str],
        attempt_number: int = 1,
    ) -> day.DaySessionOutcome:
        sessions.append(attempt_number)
        return day.DaySessionOutcome(
            prompt_path=tmp_path / f"p{attempt_number}.md",
            exit_code=1,
            elapsed_seconds=5,
            export_payload=None,
        )

    monkeypatch.setattr(day, "run_item_session", fake_crashing_session)
    monkeypatch.setattr(
        day,
        "fetch_issue",
        lambda *, repository_slug, issue_number: {"state": "open", "labels": []},
    )
    monkeypatch.setattr(day, "post_control_comment", lambda **_kwargs: None)
    monkeypatch.setattr(day, "post_cost_comment", lambda **_kwargs: None)
    monkeypatch.setattr(day, "verify_escalation_evidence", lambda **_kwargs: None)
    retried = {(9, 12): MAXIMUM_INFRASTRUCTURE_RETRIES}
    assert day.work_reference(
        context=context,
        reference=reference,
        authorized_logins={"member"},
        retried_references=retried,
    )
    assert sessions == [1]


def test_read_once_mode_follows_the_fail_closed_flag_contract(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """DAY_ONCE uses the shared flag contract: explicit truthy only."""
    monkeypatch.delenv(day.DAY_ONCE_VARIABLE, raising=False)
    assert day.read_once_mode() is False
    for truthy in ("1", "true", "YES", "On"):
        monkeypatch.setenv(day.DAY_ONCE_VARIABLE, truthy)
        assert day.read_once_mode() is True
    for falsy in ("", "0", "false", "maybe"):
        monkeypatch.setenv(day.DAY_ONCE_VARIABLE, falsy)
        assert day.read_once_mode() is False


def test_read_waterline_falls_back_when_unset_or_empty(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """No explicit waterline means the caller's fallback wins."""
    fallback = "2026-12-05T09:00:00+00:00"
    monkeypatch.delenv(day.DAY_WATERLINE_VARIABLE, raising=False)
    assert day.read_waterline(fallback=fallback) == fallback
    monkeypatch.setenv(day.DAY_WATERLINE_VARIABLE, "  ")
    assert day.read_waterline(fallback=fallback) == fallback


def test_read_waterline_returns_a_valid_timestamp(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A parseable ISO 8601 waterline passes through unchanged."""
    monkeypatch.setenv(day.DAY_WATERLINE_VARIABLE, "2026-12-05T08:17:00+00:00")
    assert day.read_waterline(fallback="fallback") == "2026-12-05T08:17:00+00:00"


def test_read_waterline_fails_closed_on_garbage(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An unparseable waterline aborts instead of guessing the stop window."""
    monkeypatch.setenv(day.DAY_WATERLINE_VARIABLE, "not-a-timestamp")
    try:
        day.read_waterline(fallback="2026-12-05T09:00:00+00:00")
    except SystemExit as error:
        assert error.code == EXIT_CODE_PROTOCOL_FAILURE
    else:
        raise AssertionError("an invalid waterline must fail closed")


def test_run_poll_loop_once_mode_works_one_reference_then_exits(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Once mode: one worked reference ends the pass with count 1 (exit contract anchor)."""
    reference = day.ItemReference(comment_id=9, item_number=12)
    context = _retry_test_context(tmp_path)
    monkeypatch.setattr(day, "refresh_control_issue", lambda *, context, poll_seconds: context)
    monkeypatch.setattr(
        day,
        "fetch_item_comments",
        lambda *, repository_slug, item_number: [{"id": 9}],
    )
    monkeypatch.setattr(day, "resolve_authorized_logins", lambda *, repository_slug: {"member"})
    monkeypatch.setattr(day, "scan_stop_command", lambda **_kwargs: None)
    monkeypatch.setattr(day, "scan_references", lambda *, comments, authorized_logins: [reference])
    monkeypatch.setattr(
        day,
        "next_pending_reference",
        lambda *, references, consumed: reference if reference not in consumed else None,
    )
    monkeypatch.setattr(day, "work_pending_reference", lambda **_kwargs: True)
    worked = day.run_poll_loop(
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


def test_run_once_mode_idle_returns_criteria_unmet(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Once mode with nothing worked exits CRITERIA_UNMET (the honest idle verdict)."""
    monkeypatch.setenv(day.DAY_ONCE_VARIABLE, "1")
    monkeypatch.setattr(shutil, "which", lambda _command: "/usr/bin/vibe")
    monkeypatch.setattr(day, "resolve_repository_slug", lambda: "owner/repository")
    monkeypatch.setattr(day, "resolve_day_log_file_path", lambda: tmp_path / "day.log")
    monkeypatch.setattr(day, "resolve_open_control_issue", lambda *, repository_slug: 100)

    def fake_announce(**_kwargs: object) -> int:
        return 0

    def fake_build_context(**_kwargs: object) -> day.DayLoopContext:
        return _retry_test_context(tmp_path)

    def fake_poll_loop(**_kwargs: object) -> int:
        return 0

    monkeypatch.setattr(day, "announce_loop_start", fake_announce)
    monkeypatch.setattr(day, "build_day_loop_context", fake_build_context)
    monkeypatch.setattr(day, "load_consumed_references", lambda *, state_path: set())  # noqa: PLW0108
    monkeypatch.setattr(day, "load_retried_references", lambda *, state_path: {})
    monkeypatch.setattr(day, "run_poll_loop", fake_poll_loop)
    assert day.run(arguments=argparse.Namespace()) == EXIT_CODE_CRITERIA_UNMET


def test_pool_wiring_is_pinned() -> None:
    """The day-pool/night-pool make targets and the CLI registration are pinned."""
    makefile = (REPOSITORY_ROOT / "Makefile").read_text(encoding="utf-8")
    assert "day-pool:" in makefile
    assert "night-pool:" in makefile
    assert pool_module in cli.COMMAND_MODULES
    registered = argparse.ArgumentParser()
    subparsers = registered.add_subparsers(dest="command", required=True)
    pool_module.register(subparsers)
    assert set(subparsers.choices) >= {"day-pool", "night-pool"}
