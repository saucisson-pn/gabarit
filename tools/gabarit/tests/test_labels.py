"""Tests for the label bootstrap gabarit/labels.py (AGENTS.md, issue #38)."""

import argparse
from typing import TYPE_CHECKING

from gabarit import labels
from gabarit._shared import (
    EXIT_CODE_PROTOCOL_FAILURE,
    EXIT_CODE_SUCCESS,
)

if TYPE_CHECKING:
    import pytest


def test_protocol_labels_cover_the_documented_vocabulary() -> None:
    """The data set is exactly the four labels the protocol commands."""
    assert {label.name for label in labels.PROTOCOL_LABELS} == {
        "needs-human",
        "blocked",
        "night-claimed",
        "loop-control",
    }


def test_missing_labels_returns_only_the_absent_ones() -> None:
    """Existing labels stay untouched; only the absent ones bootstrap."""
    existing = {"needs-human", "night-claimed", "loop-control", "some-instance-label"}
    missing = labels.missing_labels(existing_names=existing)
    assert [label.name for label in missing] == ["blocked"]


def test_missing_labels_is_empty_when_every_label_exists() -> None:
    """A bootstrapped repository creates nothing."""
    existing = {label.name for label in labels.PROTOCOL_LABELS}
    assert labels.missing_labels(existing_names=existing) == []


def test_fetch_existing_label_names_reads_only_the_names(monkeypatch: pytest.MonkeyPatch) -> None:
    """Names come from the API payload; malformed entries are ignored."""
    monkeypatch.setattr(
        labels,
        "run_gh_json",
        lambda **_kwargs: [{"name": "needs-human"}, {"color": "ffffff"}, "not-a-dict"],
    )
    fetched = labels.fetch_existing_label_names(repository_slug="owner/repository")
    assert fetched == {"needs-human"}


def test_run_creates_the_missing_labels(monkeypatch: pytest.MonkeyPatch) -> None:
    """Each missing label is created exactly once; the run succeeds."""
    monkeypatch.setattr(labels, "resolve_repository_slug", lambda: "owner/repository")
    monkeypatch.setattr(labels, "fetch_existing_label_names", lambda **_kwargs: {"needs-human"})
    created: list[str] = []

    def fake_create(*, repository_slug: str, label: labels.ProtocolLabel) -> bool:
        del repository_slug
        created.append(label.name)
        return True

    monkeypatch.setattr(labels, "create_label", fake_create)
    verdict = labels.run(arguments=argparse.Namespace())
    assert verdict == EXIT_CODE_SUCCESS
    assert sorted(created) == ["blocked", "loop-control", "night-claimed"]


def test_run_creates_nothing_when_every_label_exists(monkeypatch: pytest.MonkeyPatch) -> None:
    """A complete vocabulary creates nothing and still succeeds."""
    monkeypatch.setattr(labels, "resolve_repository_slug", lambda: "owner/repository")
    existing = {label.name for label in labels.PROTOCOL_LABELS}
    monkeypatch.setattr(labels, "fetch_existing_label_names", lambda **_kwargs: existing)

    def refuse(*, repository_slug: str, label: labels.ProtocolLabel) -> bool:
        del repository_slug, label
        raise AssertionError("create_label must not run when nothing is missing")

    monkeypatch.setattr(labels, "create_label", refuse)
    assert labels.run(arguments=argparse.Namespace()) == EXIT_CODE_SUCCESS


def test_run_fails_closed_when_a_creation_refuses(monkeypatch: pytest.MonkeyPatch) -> None:
    """A refused creation fails the run: the vocabulary stays incomplete."""
    monkeypatch.setattr(labels, "resolve_repository_slug", lambda: "owner/repository")
    monkeypatch.setattr(labels, "fetch_existing_label_names", lambda **_kwargs: set())

    def refuse(*, repository_slug: str, label: labels.ProtocolLabel) -> bool:
        del repository_slug, label
        return False

    monkeypatch.setattr(labels, "create_label", refuse)
    assert labels.run(arguments=argparse.Namespace()) == EXIT_CODE_PROTOCOL_FAILURE
