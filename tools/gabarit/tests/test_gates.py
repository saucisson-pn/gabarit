"""Tests of the local machine gate runner (issue #191)."""

import argparse
import json
import sys
from typing import TYPE_CHECKING

import pytest

if TYPE_CHECKING:
    from pathlib import Path

from gabarit import gates
from gabarit._shared import (
    EXIT_CODE_CRITERIA_UNMET,
    EXIT_CODE_PROTOCOL_FAILURE,
    EXIT_CODE_SUCCESS,
    REPOSITORY_ROOT,
)


def _write_manifest(tmp_path: Path, text: str) -> None:
    """Write one activation manifest into the temporary root."""
    (tmp_path / "gates.yaml").write_text(text, encoding="utf-8")


def _run_gates(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    *,
    manifest_text: str,
    tier: str,
) -> int:
    """Run the driver against one manifest in a temporary root."""
    monkeypatch.chdir(tmp_path)
    _write_manifest(tmp_path, manifest_text)
    return gates.run(arguments=argparse.Namespace(tier=tier, json=False))


def _read_record(tmp_path: Path) -> object:
    """Read the run record the driver wrote in the temporary root."""
    record_path = tmp_path / ".gates" / "last-run.json"
    return json.loads(record_path.read_text(encoding="utf-8"))


def _record_entries(record: object) -> list[dict[str, object]]:
    """Narrow the record into its gate entries, asserting the shape."""
    assert isinstance(record, dict)
    entries = record["gates"]
    assert isinstance(entries, list)
    return [entry for entry in entries if isinstance(entry, dict)]


def test_the_manifest_parses_rows_environments_and_overrides() -> None:
    """Ids, flavors, enabled flags and every override key parse by line scan."""
    manifest = gates.parse_gate_manifest(
        manifest_text=(
            "role: template\n"
            "environments: [python]\n"
            "gates:\n"
            "  - id: english-only\n"
            "    flavor: agnostic\n"
            "    enabled: true\n"
            "  - id: custom-gate\n"
            "    flavor: python\n"
            "    enabled: true\n"
            f"    command: \"{sys.executable}\" -c ''\n"
            "    requires: python git\n"
            "    timeout: 60\n"
            "    tier: fast\n"
            "  - id: gitleaks\n"
            "    flavor: agnostic\n"
            "    enabled: false\n"
            "    reason: a disabled gate carries prose\n"
            "      over continuation lines the scan must skip\n"
        )
    )
    assert manifest.environments == ("python",)
    assert [row.gate_id for row in manifest.rows] == [
        "english-only",
        "custom-gate",
        "gitleaks",
    ]
    custom_row = manifest.rows[1]
    assert custom_row.enabled
    assert custom_row.command == (sys.executable, "-c", "")
    assert custom_row.requires == ("python", "git")
    assert custom_row.timeout == 60
    assert custom_row.tier == "fast"
    assert not manifest.rows[2].enabled


def test_a_duplicate_gate_id_fails_closed() -> None:
    """A repeated id is a manifest error, never a silent last-wins."""
    gate_row = "  - id: english-only\n    flavor: agnostic\n    enabled: true\n"
    with pytest.raises(gates.ManifestFormatError):
        gates.parse_gate_manifest(manifest_text="gates:\n" + gate_row + gate_row)


def test_a_malformed_command_override_fails_closed() -> None:
    """An unparseable command line is a manifest error."""
    with pytest.raises(gates.ManifestFormatError):
        gates.parse_gate_manifest(
            manifest_text=(
                "gates:\n"
                "  - id: custom-gate\n"
                "    flavor: agnostic\n"
                "    enabled: true\n"
                '    command: uv run "unclosed\n'
            )
        )


def test_a_missing_manifest_fails_closed(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Without gates.yaml the runner refuses to pretend it ran the catalog."""
    monkeypatch.chdir(tmp_path)
    exit_code = gates.run(arguments=argparse.Namespace(tier="full", json=False))
    assert exit_code == EXIT_CODE_PROTOCOL_FAILURE


GREEN_GATE_ROW = (
    "  - id: custom-gate\n"
    "    flavor: agnostic\n"
    "    enabled: true\n"
    f"    command: \"{sys.executable}\" -c ''\n"
    "    tier: fast\n"
)


def test_a_green_gate_exits_green_and_writes_the_record(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A green run exits 0 and the record attests the gates that ran."""
    exit_code = _run_gates(
        monkeypatch,
        tmp_path,
        manifest_text="environments: []\ngates:\n" + GREEN_GATE_ROW,
        tier="fast",
    )
    assert exit_code == EXIT_CODE_SUCCESS
    record = _read_record(tmp_path)
    assert isinstance(record, dict)
    assert record["tier"] == "fast"
    assert record["head"] is None  # the temporary root is no checkout
    entries = _record_entries(record)
    assert len(entries) == 1
    assert entries[0]["gate_id"] == "custom-gate"
    assert entries[0]["status"] == "green"


def test_a_red_gate_fails_the_run(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """A red gate fails the run and the record carries the offending lines."""
    exit_code = _run_gates(
        monkeypatch,
        tmp_path,
        manifest_text=(
            "environments: []\n"
            "gates:\n"
            "  - id: custom-gate\n"
            "    flavor: agnostic\n"
            "    enabled: true\n"
            f'    command: "{sys.executable}" -c \'import sys;'
            ' print("offending line"); sys.exit(1)\'\n'
        ),
        tier="full",
    )
    assert exit_code == EXIT_CODE_CRITERIA_UNMET
    entries = _record_entries(_read_record(tmp_path))
    assert len(entries) == 1
    assert entries[0]["status"] == "red"
    assert "offending line" in str(entries[0]["detail"])


def test_a_missing_tool_is_unavailable_and_the_run_stays_green(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A missing required tool is a loud waiver, never a red and never a green."""
    exit_code = _run_gates(
        monkeypatch,
        tmp_path,
        manifest_text=(
            "environments: []\n"
            "gates:\n"
            "  - id: custom-gate\n"
            "    flavor: agnostic\n"
            "    enabled: true\n"
            f"    command: \"{sys.executable}\" -c ''\n"
            "    requires: surely-missing-tool-913\n"
        ),
        tier="full",
    )
    assert exit_code == EXIT_CODE_SUCCESS
    entries = _record_entries(_read_record(tmp_path))
    assert entries[0]["status"] == "unavailable"
    assert "surely-missing-tool-913" in str(entries[0]["detail"])


def test_an_unknown_gate_without_a_command_override_is_unavailable(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A gate with no catalog default and no command is unavailable, loudly."""
    exit_code = _run_gates(
        monkeypatch,
        tmp_path,
        manifest_text=(
            "environments: []\n"
            "gates:\n"
            "  - id: never-cataloged-gate\n"
            "    flavor: agnostic\n"
            "    enabled: true\n"
        ),
        tier="full",
    )
    assert exit_code == EXIT_CODE_SUCCESS
    entries = _record_entries(_read_record(tmp_path))
    assert entries[0]["status"] == "unavailable"
    assert entries[0]["detail"] == gates.NO_RUNNER_DEFAULT_DETAIL


def test_a_flavor_outside_the_declared_environments_is_unavailable(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """An enabled gate of an undeclared environment waives, never runs."""
    exit_code = _run_gates(
        monkeypatch,
        tmp_path,
        manifest_text=(
            "environments: [python]\n"
            "gates:\n"
            "  - id: custom-gate\n"
            "    flavor: react\n"
            "    enabled: true\n"
            f"    command: \"{sys.executable}\" -c ''\n"
        ),
        tier="full",
    )
    assert exit_code == EXIT_CODE_SUCCESS
    entries = _record_entries(_read_record(tmp_path))
    assert entries[0]["status"] == "unavailable"
    assert "react" in str(entries[0]["detail"])


def test_the_fast_tier_skips_the_full_gates(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A fast run attempts the fast rows only; a full run attempts both."""
    manifest_text = (
        "environments: []\n"
        "gates:\n" + GREEN_GATE_ROW + "  - id: pytest-coverage-floor\n"
        "    flavor: agnostic\n"
        "    enabled: true\n"
        f"    command: \"{sys.executable}\" -c ''\n"
    )
    exit_code = _run_gates(monkeypatch, tmp_path, manifest_text=manifest_text, tier="fast")
    assert exit_code == EXIT_CODE_SUCCESS
    assert [entry["gate_id"] for entry in _record_entries(_read_record(tmp_path))] == [
        "custom-gate"
    ]
    exit_code = _run_gates(monkeypatch, tmp_path, manifest_text=manifest_text, tier="full")
    assert exit_code == EXIT_CODE_SUCCESS
    assert [entry["gate_id"] for entry in _record_entries(_read_record(tmp_path))] == [
        "custom-gate",
        "pytest-coverage-floor",
    ]


def test_a_tier_with_no_activated_gate_fails_closed(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Silence is not green: a tier that attempts nothing is a protocol failure."""
    exit_code = _run_gates(
        monkeypatch,
        tmp_path,
        manifest_text=(
            "environments: []\n"
            "gates:\n"
            "  - id: pytest-coverage-floor\n"
            "    flavor: agnostic\n"
            "    enabled: true\n"
            f"    command: \"{sys.executable}\" -c ''\n"
        ),
        tier="fast",
    )
    assert exit_code == EXIT_CODE_PROTOCOL_FAILURE


def test_the_conflict_marker_scan_names_file_and_line() -> None:
    """The scan finds git's own marker shapes, as file:line findings."""
    findings = gates.scan_text_for_conflict_markers(
        tracked_path="src/example.ts",
        text="<<<<<<< HEAD\nkept\n=======\n>>>>>>> branch\n||||||| base\n",
    )
    assert findings == [
        "src/example.ts:1",
        "src/example.ts:3",
        "src/example.ts:4",
        "src/example.ts:5",
    ]


def test_the_native_scans_refuse_outside_a_checkout(tmp_path: Path) -> None:
    """Without a git listing the native gates refuse; refusal is red."""
    assert gates.scan_conflict_markers(repository_root=tmp_path) is None
    assert gates.scan_root_inventory(repository_root=tmp_path) is None


def test_the_root_inventory_names_the_unknown_entries(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The tracked top level is compared against allowed-root.txt (ADR-0012)."""
    (tmp_path / "allowed-root.txt").write_text("# comment\n\nsrc\ndocs\n", encoding="utf-8")
    monkeypatch.setattr(
        gates,
        "list_tracked_paths",
        lambda *, repository_root: ["src/a.py", "docs/b.md", "rogue/c.py"],
    )
    findings = gates.scan_root_inventory(repository_root=tmp_path)
    assert findings == ["unknown top-level entry: rogue"]


def test_the_native_gates_without_git_are_unavailable(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Without the git binary the native gates waive loudly, not green."""
    monkeypatch.setattr("gabarit.gates.shutil.which", lambda tool: None)
    exit_code = _run_gates(
        monkeypatch,
        tmp_path,
        manifest_text=(
            "environments: []\n"
            "gates:\n"
            "  - id: conflict-markers\n"
            "    flavor: agnostic\n"
            "    enabled: true\n"
        ),
        tier="fast",
    )
    assert exit_code == EXIT_CODE_SUCCESS
    entries = _record_entries(_read_record(tmp_path))
    assert entries[0]["status"] == "unavailable"
    assert "git" in str(entries[0]["detail"])


def test_the_template_makefile_carries_the_gate_targets() -> None:
    """Template conformance: the runner's surface is make targets (ADR-0001)."""
    makefile_text = (REPOSITORY_ROOT / "Makefile").read_text(encoding="utf-8")
    assert "gates:" in makefile_text
    assert "check-fast:" in makefile_text
