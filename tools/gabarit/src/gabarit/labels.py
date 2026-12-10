"""Protocol label bootstrap (AGENTS.md, docs/protocol.md).

The protocol commands four labels - ``needs-human``, ``blocked``,
``night-claimed`` and ``loop-control`` - and every command that applies
one fails when the
repository was never given it: the 2026-12-01 fix/10 session skipped
its mandated escalation step because ``gh pr edit --add-label
needs-human`` met a repository without the label (issue #38). This
driver is the missing bootstrap: it creates the protocol labels that
do not exist and leaves the existing ones untouched, through ``gh``
(ADR-0001), fail closed - a label nobody could verify is never
reported present.

The label set is data, not constitution: an instance extends the set
in its own copy, and the colors and descriptions are presentation.
"""

import sys
from dataclasses import dataclass
from typing import TYPE_CHECKING

from gabarit._shared import (
    EXIT_CODE_PROTOCOL_FAILURE,
    EXIT_CODE_SUCCESS,
    resolve_repository_slug,
    run_gh_json,
    try_gh,
)

if TYPE_CHECKING:
    import argparse

LABEL_PAGE_SIZE = 100


@dataclass(frozen=True)
class ProtocolLabel:
    """One label the protocol commands: name, color, description."""

    name: str
    color: str
    description: str


PROTOCOL_LABELS: tuple[ProtocolLabel, ...] = (
    ProtocolLabel(
        name="needs-human",
        color="d93f0b",
        description="The human must decide or answer (AGENTS.md escalation list).",
    ),
    ProtocolLabel(
        name="blocked",
        color="b60205",
        description="Parked with its reason on the record: the human must unblock (AGENTS.md).",
    ),
    ProtocolLabel(
        name="night-claimed",
        color="1d76db",
        description="The unattended loop claimed this item (ADR-0007).",
    ),
    ProtocolLabel(
        name="loop-control",
        color="0e8a16",
        description="The permanent unattended-loop control issue (ADR-0007).",
    ),
)


def fetch_existing_label_names(*, repository_slug: str) -> set[str]:
    """Return the repository's label names, or fail closed.

    One page of the labels API is the bootstrap contract: the
    protocol needs three labels; a repository with a hundred labels
    has other problems first.
    """
    payload = run_gh_json(
        arguments=["api", f"repos/{repository_slug}/labels?per_page={LABEL_PAGE_SIZE}"]
    )
    if not isinstance(payload, list):
        print("Error: the labels API did not answer a list.", file=sys.stderr)
        raise SystemExit(EXIT_CODE_PROTOCOL_FAILURE)
    names: set[str] = set()
    for entry in payload:
        if isinstance(entry, dict) and isinstance(entry.get("name"), str):
            names.add(entry["name"])
    return names


def create_label(*, repository_slug: str, label: ProtocolLabel) -> bool:
    """Create one label through gh; True when created, False refused."""
    completed_process = try_gh(
        arguments=[
            "api",
            f"repos/{repository_slug}/labels",
            "-f",
            f"name={label.name}",
            "-f",
            f"color={label.color}",
            "-f",
            f"description={label.description}",
        ]
    )
    return completed_process.returncode == EXIT_CODE_SUCCESS


def missing_labels(*, existing_names: set[str]) -> list[ProtocolLabel]:
    """Return the protocol labels the repository does not carry."""
    return [label for label in PROTOCOL_LABELS if label.name not in existing_names]


def register(subparsers: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    """Register the labels subcommand: no option, fail closed."""
    subparser = subparsers.add_parser(
        "labels",
        help="Create the protocol labels on GitHub when missing (AGENTS.md).",
        description=(
            "Protocol label bootstrap: creates the labels the protocol"
            " commands (needs-human, blocked, night-claimed, loop-control)"
            " through gh, leaving existing labels untouched. Fail closed:"
            " a refused fetch or creation exits protocol-failure, never"
            " a silent skip."
        ),
    )
    subparser.set_defaults(runner=run)


def run(*, arguments: argparse.Namespace) -> int:
    """Entry point: create the missing protocol labels, fail closed."""
    del arguments  # The bootstrap takes no option, on purpose.
    repository_slug = resolve_repository_slug()
    existing_names = fetch_existing_label_names(repository_slug=repository_slug)
    missing = missing_labels(existing_names=existing_names)
    if not missing:
        print("labels: every protocol label already exists - nothing to create.")
        return EXIT_CODE_SUCCESS
    created: list[str] = []
    refused: list[str] = []
    for label in missing:
        if create_label(repository_slug=repository_slug, label=label):
            created.append(label.name)
            print(f"labels: created {label.name} - {label.description}")
        else:
            refused.append(label.name)
            print(f"Error: gh refused to create the label {label.name}.", file=sys.stderr)
    if refused:
        print(
            f"labels: {len(refused)} label(s) refused - the protocol vocabulary"
            " is incomplete; rerun `make labels` once gh can write labels.",
            file=sys.stderr,
        )
        return EXIT_CODE_PROTOCOL_FAILURE
    print(f"labels: {len(created)} label(s) created, every protocol label present.")
    return EXIT_CODE_SUCCESS
