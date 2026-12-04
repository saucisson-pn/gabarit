"""Tests for the license gate gabarit/license_gate.py (ADR-0008 N2)."""

from __future__ import annotations

import argparse
import subprocess
import sys
from typing import TYPE_CHECKING

from gabarit import license_gate
from gabarit._shared import (
    EXIT_CODE_CRITERIA_UNMET,
    EXIT_CODE_SUCCESS,
)

if TYPE_CHECKING:
    from pathlib import Path

    import pytest


def test_expression_or_passes_when_one_operand_is_allowed() -> None:
    """Dual licensing: one allowed operand is enough."""
    assert license_gate.expression_is_allowed("MIT OR Apache-2.0")


def test_expression_or_fails_when_no_operand_is_allowed() -> None:
    """Every operand off-list fails the expression."""
    assert not license_gate.expression_is_allowed("GPL-3.0-only OR AGPL-3.0-only")


def test_expression_and_fails_when_one_operand_is_off_list() -> None:
    """AND multiplies: one off-list operand fails the whole branch."""
    assert not license_gate.expression_is_allowed("MIT AND GPL-3.0-only")


def test_expression_parentheses_are_honored() -> None:
    """Parentheses bind before OR and AND apply."""
    assert license_gate.expression_is_allowed("GPL-3.0-only OR (MIT AND Apache-2.0)")
    assert not license_gate.expression_is_allowed("(MIT OR Apache-2.0) AND GPL-3.0-only")


def test_expression_with_exception_binds_to_the_operand() -> None:
    """A WITH exception binds to the operand before it."""
    assert license_gate.expression_is_allowed("Apache-2.0 WITH LLVM-exception")


def test_expression_is_case_insensitive() -> None:
    """SPDX identifiers compare casefolded."""
    assert license_gate.expression_is_allowed("mit")


def test_license_violation_expression_decides_first() -> None:
    """A present expression decides, classifiers stay unread."""
    assert (
        license_gate.license_violation(
            expression="GPL-3.0-only", license_classifiers=("MIT License",), legacy_license=""
        )
        == "GPL-3.0-only"
    )
    assert (
        license_gate.license_violation(
            expression="MIT", license_classifiers=("GPL License",), legacy_license=""
        )
        is None
    )


def test_license_violation_classifiers_pass_on_any_allowed_name() -> None:
    """M
    ultiple classifier names pass when one is allowed."""
    assert (
        license_gate.license_violation(
            expression="", license_classifiers=("MIT License", "GPL License"), legacy_license=""
        )
        is None
    )


def test_license_violation_fails_closed_without_any_metadata() -> None:
    """No expression, no classifier, no field: fail closed."""
    assert (
        license_gate.license_violation(expression="", license_classifiers=(), legacy_license="")
        == "no license metadata at all"
    )


def test_license_violation_legacy_field_passes_on_a_known_name() -> None:
    """The legacy License field passes when it matches the set."""
    assert (
        license_gate.license_violation(expression="", license_classifiers=(), legacy_license="MIT")
        is None
    )
    assert (
        license_gate.license_violation(
            expression="", license_classifiers=(), legacy_license="Some custom EULA text"
        )
        == "Some custom EULA text"
    )


def test_allowlist_file_is_sorted_bare_spdx() -> None:
    """The shared allowlist carries bare SPDX identifiers, sorted (docs/gates.md)."""
    lines = [
        line.split("#", 1)[0].strip()
        for line in license_gate.ALLOWLIST_PATH.read_text(encoding="utf-8").splitlines()
    ]
    entries = [line for line in lines if line]
    assert entries == sorted(entries)
    assert entries == sorted(entries, key=str.casefold)
    assert all(entry == entry.casefold() for entry in entries)


def test_load_allowed_licenses_reads_the_shared_file() -> None:
    """The allowed set comes from license-allowlist.txt, not from code."""
    allowed = license_gate.load_allowed_licenses()
    assert "mit" in allowed
    assert "gpl-3.0-only" not in allowed
    assert allowed == license_gate.allowed_licenses()


def test_classifier_names_normalize_to_spdx_before_matching() -> None:
    """PyPI classifier display names map to SPDX, then match the allowlist."""
    assert (
        license_gate.license_violation(
            expression="", license_classifiers=("Apache Software License",), legacy_license=""
        )
        is None
    )
    assert (
        license_gate.license_violation(
            expression="", license_classifiers=("GPL License",), legacy_license=""
        )
        == "GPL License"
    )


def test_run_fails_when_one_distribution_is_off_list(monkeypatch: pytest.MonkeyPatch) -> None:
    """One offender line per distribution; the verdict is fail."""
    monkeypatch.setattr(license_gate, "scan_offenders", lambda: ["fake-pkg 1.0: GPL-3.0-only"])
    assert license_gate.run(arguments=argparse.Namespace()) == EXIT_CODE_CRITERIA_UNMET


def test_run_succeeds_when_every_distribution_is_listed(monkeypatch: pytest.MonkeyPatch) -> None:
    """No offender: success."""
    monkeypatch.setattr(license_gate, "scan_offenders", lambda: [])
    assert license_gate.run(arguments=argparse.Namespace()) == EXIT_CODE_SUCCESS


def test_the_allowlist_loads_once_on_first_use(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The file is read on first use and cached; imports stay read-free."""
    allowlist = tmp_path / "license-allowlist.txt"
    allowlist.write_text("mit\n", encoding="utf-8")
    license_gate.allowed_licenses.cache_clear()
    monkeypatch.setattr(license_gate, "ALLOWLIST_PATH", allowlist)
    assert license_gate.allowed_licenses() == frozenset({"mit"})
    allowlist.write_text("apache-2.0\n", encoding="utf-8")
    assert license_gate.allowed_licenses() == frozenset({"mit"})
    license_gate.allowed_licenses.cache_clear()


def test_importing_the_module_never_reads_the_allowlist(tmp_path: Path) -> None:
    """Issue #99 regression: an installed wheel imports outside any checkout.

    The allowlist is read at call time, not import time, so importing
    the module from a directory with no license-allowlist.txt and no
    enclosing .git must succeed - the exact condition that crashed
    the installed console script.
    """
    completed_process = subprocess.run(
        [sys.executable, "-c", "import gabarit.license_gate"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
    )
    assert completed_process.returncode == 0, completed_process.stderr
