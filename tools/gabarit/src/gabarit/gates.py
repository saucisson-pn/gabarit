"""The local machine gate: the catalog runs where the work happens (issue #191).

CI replays the gates; it is never the first place one runs. A check
that exists to catch a problem while it is still cheap to fix - in
the middle of a session, on the branch, before the review is paid -
must run on the machine the session works on, or every finding costs
a full round trip: push, wait, read, fix, push again. This driver
runs the gate catalog (docs/gates.md) on the local machine, tiered:

- the fast tier (``make check-fast``) runs the seconds-cheap gates
  between pushes and before every review;
- the full tier (``make gates``) runs every activated gate - the
  pre-push and pre-review state.

Availability is a third state, never silence: a gate whose required
tool is missing from the machine is reported ``unavailable`` with its
reason, and the run can still exit green - a loud waiver the sessions
must name in their worklog cards - while a red gate fails the run
whatever the unavailable ones say (the review never substitutes for
a failing gate, ADR-0006). Every run writes
``.gates/last-run.json`` (gitignored) with the head SHA it attests,
so the review bundle can carry the record (review.py reads it).

Activation stays with ``gates.yaml`` (ADR-0012); this driver only
reads it, by the stdlib line-scan precedent of adr_sequence.py (no
YAML dependency rides along). The manifest rows gain single-line
override keys for the instances whose commands differ from the
template defaults: ``command:`` (one shlex line), ``requires:`` (the
tool names, space-separated), ``timeout:`` (seconds), ``tier:`` (the
tier of a gate the catalog does not know).

Stdlib only (ADR-0001).
"""

from __future__ import annotations

import json
import re
import shlex
import shutil
import subprocess
import sys
import time
from dataclasses import asdict, dataclass
from typing import TYPE_CHECKING, Literal, NewType, cast, get_args

from gabarit._shared import (
    EXIT_CODE_CRITERIA_UNMET,
    EXIT_CODE_PROTOCOL_FAILURE,
    EXIT_CODE_SUCCESS,
    resolve_repository_root,
)

if TYPE_CHECKING:
    import argparse
    from collections.abc import Sequence
    from pathlib import Path

GateTier = Literal["fast", "full"]

GateStatus = Literal["green", "red", "unavailable"]

GateFlavor = Literal["agnostic", "python", "react", "rust"]

EnvironmentName = Literal["python", "react", "rust"]

GateId = NewType("GateId", str)

FAST_TIER: GateTier = "fast"

FULL_TIER: GateTier = "full"

GATE_MANIFEST_FILE_NAME = "gates.yaml"

RECORD_DIRECTORY_NAME = ".gates"

RECORD_FILE_NAME = "last-run.json"

ALLOWED_ROOT_FILE_NAME = "allowed-root.txt"

DEFAULT_TIMEOUT_SECONDS = 300

SLOW_GATE_TIMEOUT_SECONDS = 3600
FILE_READ_ERRORS = (OSError, UnicodeDecodeError)  # unreadable file: skipped, not fatal
TYPECHECK_GATE_TIMEOUT_SECONDS = 600  # mypy over both source trees is slower than a lint

AGNOSTIC_FLAVOR: GateFlavor = "agnostic"

CONFLICT_MARKERS_GATE_ID = "conflict-markers"

ROOT_INVENTORY_GATE_ID = "root-inventory"

NATIVE_GATE_IDS = frozenset({CONFLICT_MARKERS_GATE_ID, ROOT_INVENTORY_GATE_ID})

NO_RUNNER_DEFAULT_DETAIL = "no runner default; override the command in gates.yaml"

GIT_REFUSAL_DETAIL = "git refused to list the tracked files"

OFFENDING_LINE_COUNT = 3

OFFENDING_DETAIL_LENGTH = 240

CONFLICT_MARKER_OPENINGS = ("<<<<<<<", ">>>>>>>", "|||||||")

CONFLICT_MARKER_MIDDLE = "======="

GATE_ROW_ID_RE = re.compile(r"^  - id: (\S+)$")

GATE_ROW_KEY_RE = re.compile(r"^    ([a-z-]+): (.*)$")

GATE_ENVIRONMENTS_RE = re.compile(r"^environments: \[(.*)\]$")


@dataclass(frozen=True)
class GateSpec:
    """One catalog entry: the default way a gate runs on a machine."""

    tier: GateTier
    command: tuple[str, ...] | None
    requires: tuple[str, ...]
    timeout: int


GATE_CATALOG: dict[str, GateSpec] = {
    "english-only": GateSpec(
        tier=FAST_TIER,
        command=(sys.executable, "-m", "gabarit", "english-only"),
        requires=(),
        timeout=DEFAULT_TIMEOUT_SECONDS,
    ),
    "adr-sequence": GateSpec(
        tier=FAST_TIER,
        command=(sys.executable, "-m", "gabarit", "adr-sequence"),
        requires=(),
        timeout=DEFAULT_TIMEOUT_SECONDS,
    ),
    "ruff-lint": GateSpec(
        tier=FAST_TIER,
        command=("uv", "run", "ruff", "check", "."),
        requires=("uv",),
        timeout=DEFAULT_TIMEOUT_SECONDS,
    ),
    "ruff-format": GateSpec(
        tier=FAST_TIER,
        command=("uv", "run", "ruff", "format", "--check", "."),
        requires=("uv",),
        timeout=DEFAULT_TIMEOUT_SECONDS,
    ),
    "mypy-strict": GateSpec(
        tier=FAST_TIER,
        command=(
            "uv",
            "run",
            "mypy",
            "tools/gabarit/src",
            "tools/gabarit/tests",
        ),
        requires=("uv",),
        timeout=TYPECHECK_GATE_TIMEOUT_SECONDS,
    ),
    "import-linter-onion": GateSpec(
        tier=FAST_TIER,
        command=("uv", "run", "lint-imports"),
        requires=("uv",),
        timeout=DEFAULT_TIMEOUT_SECONDS,
    ),
    "pytest-coverage-floor": GateSpec(
        tier=FULL_TIER,
        command=("uv", "run", "pytest"),
        requires=("uv",),
        timeout=SLOW_GATE_TIMEOUT_SECONDS,
    ),
    "gitleaks": GateSpec(
        tier=FULL_TIER,
        command=("gitleaks", "git", "--no-banner", "--redact", "."),
        requires=("gitleaks",),
        timeout=SLOW_GATE_TIMEOUT_SECONDS,
    ),
    "pip-audit": GateSpec(
        tier=FULL_TIER,
        command=("uvx", "pip-audit"),
        requires=("uvx",),
        timeout=SLOW_GATE_TIMEOUT_SECONDS,
    ),
    "n2-license": GateSpec(
        tier=FULL_TIER,
        command=(sys.executable, "-m", "gabarit", "license-gate"),
        requires=(),
        timeout=DEFAULT_TIMEOUT_SECONDS,
    ),
    "n2-license-node": GateSpec(
        tier=FULL_TIER,
        command=("node", "tools/gates/react/n2_license.mjs"),
        requires=("node",),
        timeout=DEFAULT_TIMEOUT_SECONDS,
    ),
    "platform-pin-verify": GateSpec(
        tier=FULL_TIER,
        command=None,  # no driver exists yet (ADR-0010); the state stays loud
        requires=(),
        timeout=DEFAULT_TIMEOUT_SECONDS,
    ),
    "root-inventory": GateSpec(
        tier=FAST_TIER,
        command=None,  # native: the tracked top level against allowed-root.txt
        requires=("git",),
        timeout=DEFAULT_TIMEOUT_SECONDS,
    ),
    "conflict-markers": GateSpec(
        tier=FAST_TIER,
        command=None,  # native: a scan of the tracked files (docs/gates.md)
        requires=("git",),
        timeout=DEFAULT_TIMEOUT_SECONDS,
    ),
}


@dataclass(frozen=True)
class ManifestRow:
    """One gates.yaml gate row: activation, flavor, local overrides."""

    gate_id: GateId
    flavor: GateFlavor
    enabled: bool
    command: tuple[str, ...] | None
    requires: tuple[str, ...] | None
    timeout: int | None
    tier: GateTier | None


@dataclass(frozen=True)
class Manifest:
    """The parsed activation manifest: environments and gate rows."""

    environments: tuple[EnvironmentName, ...]
    rows: tuple[ManifestRow, ...]


class ManifestFormatError(ValueError):
    """The manifest is not the documented format; the runner fails closed."""


def parse_gate_manifest(*, manifest_text: str) -> Manifest:
    """Parse gates.yaml by line scan (the adr_sequence.py precedent).

    Only the keys the runner needs are read: the ``environments`` list
    and, per gate row, ``id``, ``flavor``, ``enabled`` and the
    override keys ``command``, ``requires``, ``timeout``, ``tier``.
    Everything else - the ``role``, the ``reason`` prose, any other
    parameter - belongs to other drivers and is skipped, including
    its continuation lines.
    """
    environments: tuple[str, ...] = ()
    raw_rows: list[tuple[str, dict[str, str]]] = []
    current_keys: dict[str, str] | None = None
    in_gates_list = False
    for raw_line in manifest_text.splitlines():
        line = raw_line.rstrip()
        row_id_match = GATE_ROW_ID_RE.match(line)
        if row_id_match is not None:
            in_gates_list = True
            raw_rows.append((row_id_match.group(1), {}))
            current_keys = raw_rows[-1][1]
            continue
        row_key_match = GATE_ROW_KEY_RE.match(line)
        if row_key_match is not None and in_gates_list and current_keys is not None:
            current_keys[row_key_match.group(1)] = row_key_match.group(2).strip()
            continue
        environments_match = GATE_ENVIRONMENTS_RE.match(line)
        if environments_match is not None:
            environments = tuple(
                environment.strip()
                for environment in environments_match.group(1).split(",")
                if environment.strip()
            )
    rows: list[ManifestRow] = []
    seen_gate_ids: set[str] = set()
    for raw_gate_id, keys in raw_rows:
        if raw_gate_id in seen_gate_ids:
            raise ManifestFormatError(f"the gate id {raw_gate_id} appears twice")
        seen_gate_ids.add(raw_gate_id)
        rows.append(_build_manifest_row(gate_id=GateId(raw_gate_id), keys=keys))
    for environment in environments:
        if environment not in get_args(EnvironmentName):
            raise ManifestFormatError(
                f"the manifest declares an unknown environment: {environment}"
            )
    typed_environments = tuple(cast("EnvironmentName", environment) for environment in environments)
    return Manifest(environments=typed_environments, rows=tuple(rows))


def _build_manifest_row(*, gate_id: GateId, keys: dict[str, str]) -> ManifestRow:
    """Validate one raw row into a manifest row; fail closed on the format."""
    flavor = keys.get("flavor", "")
    if flavor not in get_args(GateFlavor):
        raise ManifestFormatError(f"the gate {gate_id} carries an unknown flavor: {flavor!r}")
    enabled_text = keys.get("enabled", "")
    if enabled_text not in ("true", "false"):
        raise ManifestFormatError(f"the gate {gate_id} must state enabled: true or enabled: false")
    return ManifestRow(
        gate_id=gate_id,
        flavor=cast("GateFlavor", flavor),
        enabled=enabled_text == "true",
        command=_parse_command_override(gate_id=gate_id, keys=keys),
        requires=_parse_requires_override(gate_id=gate_id, keys=keys),
        timeout=_parse_timeout_override(gate_id=gate_id, keys=keys),
        tier=_parse_tier_override(gate_id=gate_id, keys=keys),
    )


def _parse_command_override(*, gate_id: str, keys: dict[str, str]) -> tuple[str, ...] | None:
    """Parse the single-line command override; None means: use the default."""
    command_text = keys.get("command")
    if command_text is None:
        return None
    try:
        command = tuple(shlex.split(command_text))
    except ValueError as error:
        raise ManifestFormatError(
            f"the gate {gate_id} has an unparseable command: {error}"
        ) from error
    if not command:
        raise ManifestFormatError(f"the gate {gate_id} has an empty command")
    return command


def _parse_requires_override(*, gate_id: str, keys: dict[str, str]) -> tuple[str, ...] | None:
    """Parse the requires override (tool names); None means: use the default."""
    requires_text = keys.get("requires")
    if requires_text is None:
        return None
    requires = tuple(requires_text.split())
    if not requires:
        raise ManifestFormatError(f"the gate {gate_id} has an empty requires list")
    return requires


def _parse_timeout_override(*, gate_id: str, keys: dict[str, str]) -> int | None:
    """Parse the timeout override (seconds); None means: use the default."""
    timeout_text = keys.get("timeout")
    if timeout_text is None:
        return None
    try:
        timeout = int(timeout_text)
    except ValueError as error:
        raise ManifestFormatError(
            f"the gate {gate_id} has a timeout that is not a number of seconds"
        ) from error
    if timeout <= 0:
        raise ManifestFormatError(f"the gate {gate_id} has a non-positive timeout")
    return timeout


def _parse_tier_override(*, gate_id: str, keys: dict[str, str]) -> GateTier | None:
    """Parse the tier override of a gate the catalog does not know."""
    tier_text = keys.get("tier")
    if tier_text is None:
        return None
    if tier_text not in (FAST_TIER, FULL_TIER):
        raise ManifestFormatError(
            f"the gate {gate_id} carries a tier that is neither fast nor full"
        )
    return tier_text


STATUS_GREEN: GateStatus = "green"

STATUS_RED: GateStatus = "red"

STATUS_UNAVAILABLE: GateStatus = "unavailable"


@dataclass(frozen=True)
class GateRecord:
    """One attempted gate: status, duration, and the reason when not green."""

    gate_id: GateId
    tier: GateTier
    flavor: GateFlavor
    status: GateStatus
    duration_seconds: float
    detail: str


def effective_tier(*, row: ManifestRow) -> GateTier:
    """The tier a gate runs at: the catalog's, or the manifest override."""
    if row.tier is not None:
        return row.tier
    spec = GATE_CATALOG.get(row.gate_id)
    return spec.tier if spec is not None else FULL_TIER


def is_selected(*, row: ManifestRow, tier: GateTier) -> bool:
    """Whether a run of this tier attempts the row.

    The full tier runs every activated gate; the fast tier runs the
    fast rows only. A disabled gate is never attempted - its manifest
    reason already speaks for it (ADR-0012).
    """
    if not row.enabled:
        return False
    return tier == FULL_TIER or effective_tier(row=row) == FAST_TIER


def attempt_gate(
    *,
    row: ManifestRow,
    manifest: Manifest,
    repository_root: Path,
) -> GateRecord:
    """Run one activated gate and classify the outcome."""
    started = time.monotonic()
    status, detail = _attempt(row=row, manifest=manifest, repository_root=repository_root)
    return GateRecord(
        gate_id=row.gate_id,
        tier=effective_tier(row=row),
        flavor=row.flavor,
        status=status,
        duration_seconds=round(time.monotonic() - started, 3),
        detail=detail,
    )


def _resolve_command(*, row: ManifestRow, spec: GateSpec | None) -> tuple[str, ...] | None:
    """The row's command override wins over the catalog default."""
    if row.command is not None:
        return row.command
    if spec is not None:
        return spec.command
    return None


def _resolve_requires(*, row: ManifestRow, spec: GateSpec | None) -> tuple[str, ...]:
    """The row's requires override wins over the catalog default."""
    if row.requires is not None:
        return row.requires
    if spec is not None:
        return spec.requires
    return ()


def _resolve_timeout(*, row: ManifestRow, spec: GateSpec | None) -> int:
    """The row's timeout override wins over the catalog default."""
    if row.timeout is not None:
        return row.timeout
    if spec is not None:
        return spec.timeout
    return DEFAULT_TIMEOUT_SECONDS


def _run_command(
    *,
    command: tuple[str, ...],
    repository_root: Path,
    timeout: int,
) -> tuple[GateStatus, str]:
    """Run one external gate command and classify its exit."""
    try:
        completed_process = subprocess.run(
            list(command),
            cwd=repository_root,
            capture_output=True,
            text=True,
            check=False,
            timeout=timeout,
        )
    except subprocess.TimeoutExpired:
        return STATUS_RED, f"exceeded the {timeout}s timeout"
    except OSError:
        return STATUS_UNAVAILABLE, f"the command {command[0]} is not runnable"
    if completed_process.returncode == EXIT_CODE_SUCCESS:
        return STATUS_GREEN, ""
    return STATUS_RED, _offending_lines(completed_process=completed_process)


def _attempt(
    *,
    row: ManifestRow,
    manifest: Manifest,
    repository_root: Path,
) -> tuple[GateStatus, str]:
    """Classify one gate: green, red, or unavailable with its reason."""
    if row.flavor != AGNOSTIC_FLAVOR and row.flavor not in manifest.environments:
        return (STATUS_UNAVAILABLE, f"the {row.flavor} flavor is not a declared environment")
    spec = GATE_CATALOG.get(row.gate_id)
    required_tools = _resolve_requires(row=row, spec=spec)
    missing_tools = [tool for tool in required_tools if shutil.which(tool) is None]
    if missing_tools:
        return (STATUS_UNAVAILABLE, "required tool missing: " + ", ".join(missing_tools))
    if row.gate_id in NATIVE_GATE_IDS:
        return _attempt_native_gate(gate_id=row.gate_id, repository_root=repository_root)
    command = _resolve_command(row=row, spec=spec)
    if command is None:
        return STATUS_UNAVAILABLE, NO_RUNNER_DEFAULT_DETAIL
    return _run_command(
        command=command,
        repository_root=repository_root,
        timeout=_resolve_timeout(row=row, spec=spec),
    )


def _attempt_native_gate(*, gate_id: str, repository_root: Path) -> tuple[GateStatus, str]:
    """Run one of the runner's own scans (docs/gates.md)."""
    if gate_id == CONFLICT_MARKERS_GATE_ID:
        findings = scan_conflict_markers(repository_root=repository_root)
    else:
        findings = scan_root_inventory(repository_root=repository_root)
    if findings is None:
        return STATUS_RED, GIT_REFUSAL_DETAIL
    if findings:
        return STATUS_RED, "; ".join(findings[:OFFENDING_LINE_COUNT])
    return STATUS_GREEN, ""


def list_tracked_paths(*, repository_root: Path) -> list[str] | None:
    """The tracked file paths, sorted; None means git refused."""
    try:
        completed_process = subprocess.run(
            ["git", "ls-files"],
            cwd=repository_root,
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError:
        return None
    if completed_process.returncode != EXIT_CODE_SUCCESS:
        return None
    return sorted(
        tracked_path for tracked_path in completed_process.stdout.splitlines() if tracked_path
    )


def scan_conflict_markers(*, repository_root: Path) -> list[str] | None:
    """Scan the tracked files for conflict markers, naming file and line."""
    tracked_paths = list_tracked_paths(repository_root=repository_root)
    if tracked_paths is None:
        return None
    findings: list[str] = []
    for tracked_path in tracked_paths:
        file_path = repository_root / tracked_path
        if not file_path.is_file():
            continue
        try:
            text = file_path.read_text(encoding="utf-8")
        except FILE_READ_ERRORS:
            continue
        findings.extend(scan_text_for_conflict_markers(tracked_path=tracked_path, text=text))
    return findings


def scan_text_for_conflict_markers(*, tracked_path: str, text: str) -> list[str]:
    """The conflict markers of one text, as file:line findings.

    The markers are git's own shapes: a line opening with
    ``<<<<<<<``, ``>>>>>>>`` or ``|||||||``, or a line that is
    exactly ``=======``. A seven-equals setext underline would
    false-positive; this family writes ATX headings (a named limit,
    docs/gates.md).
    """
    findings: list[str] = []
    for line_number, line in enumerate(text.splitlines(), start=1):
        stripped = line.strip()
        if stripped.startswith(CONFLICT_MARKER_OPENINGS) or stripped == CONFLICT_MARKER_MIDDLE:
            findings.append(f"{tracked_path}:{line_number}")
    return findings


def scan_root_inventory(*, repository_root: Path) -> list[str] | None:
    """Compare the tracked top level against allowed-root.txt (ADR-0012)."""
    tracked_paths = list_tracked_paths(repository_root=repository_root)
    if tracked_paths is None:
        return None
    allowed_path = repository_root / ALLOWED_ROOT_FILE_NAME
    try:
        allowed_text = allowed_path.read_text(encoding="utf-8")
    except OSError:
        return [f"{ALLOWED_ROOT_FILE_NAME} is missing or unreadable"]
    allowed_entries = {
        entry.strip()
        for entry in allowed_text.splitlines()
        if entry.strip() and not entry.strip().startswith("#")
    }
    actual_entries = {tracked_path.split("/", 1)[0] for tracked_path in tracked_paths}
    return [
        f"unknown top-level entry: {entry}" for entry in sorted(actual_entries - allowed_entries)
    ]


def _offending_lines(*, completed_process: subprocess.CompletedProcess[str]) -> str:
    """The first offending output lines, so the report names the failure."""
    lines = [
        line.strip()
        for line in (completed_process.stderr + completed_process.stdout).splitlines()
        if line.strip()
    ]
    return "; ".join(lines[:OFFENDING_LINE_COUNT])[:OFFENDING_DETAIL_LENGTH]


def read_head_sha(*, repository_root: Path) -> str | None:
    """The head SHA this run attests; None outside a checkout."""
    try:
        completed_process = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=repository_root,
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError:
        return None
    if completed_process.returncode != EXIT_CODE_SUCCESS:
        return None
    return completed_process.stdout.strip() or None


def write_run_record(
    *,
    repository_root: Path,
    tier: GateTier,
    records: Sequence[GateRecord],
) -> dict[str, object]:
    """Write .gates/last-run.json with the head SHA this run attests."""
    report: dict[str, object] = {
        "tier": tier,
        "head": read_head_sha(repository_root=repository_root),
        "gates": [asdict(record) for record in records],
    }
    record_directory = repository_root / RECORD_DIRECTORY_NAME
    record_directory.mkdir(parents=True, exist_ok=True)
    record_path = record_directory / RECORD_FILE_NAME
    record_path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    return report


def print_human_summary(*, records: Sequence[GateRecord], tier: GateTier) -> None:
    """One line per gate, then the tier's tally - unavailable stays loud."""
    for record in records:
        line = f"gates: {record.gate_id} [{record.status}] {record.duration_seconds:.1f}s"
        if record.detail:
            line += f" - {record.detail}"
        print(line)
    counts: dict[str, int] = {}
    for record in records:
        counts[record.status] = counts.get(record.status, 0) + 1
    tally = ", ".join(f"{count} {status}" for status, count in sorted(counts.items()))
    print(f"gates ({tier} tier): {tally}.")


def run(*, arguments: argparse.Namespace) -> int:
    """Entry point: run the activated gates of the tier, report, record."""
    repository_root = resolve_repository_root()
    manifest_path = repository_root / GATE_MANIFEST_FILE_NAME
    try:
        manifest_text = manifest_path.read_text(encoding="utf-8")
    except OSError:
        print(
            f"Error: cannot read {manifest_path} - the activation manifest is required (ADR-0012).",
            file=sys.stderr,
        )
        return EXIT_CODE_PROTOCOL_FAILURE
    try:
        manifest = parse_gate_manifest(manifest_text=manifest_text)
    except ManifestFormatError as error:
        print(f"Error: {manifest_path}: {error}", file=sys.stderr)
        return EXIT_CODE_PROTOCOL_FAILURE
    tier = cast("GateTier", arguments.tier)
    records: tuple[GateRecord, ...] = tuple(
        attempt_gate(row=row, manifest=manifest, repository_root=repository_root)
        for row in manifest.rows
        if is_selected(row=row, tier=tier)
    )
    if not records:
        print(
            f"Error: no activated gate in the {tier} tier - silence is not green.",
            file=sys.stderr,
        )
        return EXIT_CODE_PROTOCOL_FAILURE
    report = write_run_record(repository_root=repository_root, tier=tier, records=records)
    json_output: bool = arguments.json
    if json_output:
        print(json.dumps(report, indent=2))
    else:
        print_human_summary(records=records, tier=tier)
    red_count = sum(record.status == STATUS_RED for record in records)
    if red_count:
        print(f"gates: {red_count} red gate(s) in the {tier} tier.")
        return EXIT_CODE_CRITERIA_UNMET
    return EXIT_CODE_SUCCESS


def register(subparsers: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    """Register the gates subcommand: the tiered local gate runner."""
    subparser = subparsers.add_parser(
        "gates",
        help="Run the activated gates locally, tiered (issue #191).",
        description=(
            "Local machine gate (issue #191): run the gates activated in"
            " gates.yaml (ADR-0012) on this machine - the fast tier between"
            " pushes, the full tier before one. A gate whose required tool is"
            " missing is reported unavailable, a loud waiver that never turns"
            " green; a red gate fails the run. Every run writes"
            " .gates/last-run.json with the head SHA it attests, and the"
            " review bundle carries the record when it attests the head."
        ),
    )
    subparser.add_argument(
        "--tier",
        choices=(FAST_TIER, FULL_TIER),
        default=FULL_TIER,
        help="Which tier of the catalog runs (default: full).",
    )
    subparser.add_argument(
        "--json",
        action="store_true",
        help="Print the run record as JSON instead of the human summary.",
    )
    subparser.set_defaults(runner=run)
