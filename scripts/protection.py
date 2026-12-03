"""Protection gate: the GitHub settings match the merge protocol (ADR-0016).

The merge protocol constrains the GitHub merge-method settings and
the branch protections, and a setting that drifts silently unwrites
the protocol: the repository's merge
methods (a rebase or squash button anywhere rewrites the SHAs the
records name), and the branch protections: force pushes are
forbidden and the quality and security gates are required on both
branches, and neither branch requires linear history (owner
directive, protections option A) - the agent path into ``daily``
is the fast-forward push, linear by construction, and a
linear-history requirement would refuse the human's merge button,
the one allowed method, which preserves every SHA.

This driver reads the settings through ``gh`` and fails closed -
every mismatch printed with the exact setting to fix, every refused
fetch a protocol failure, never a pass. It verifies the classic
branch-protection API surface; rulesets are named as a limitation,
not guessed at. It never changes a setting: fixing a protection is
a human action by definition.
"""

import json
import sys
from typing import TYPE_CHECKING

from scripts._shared import (
    EXIT_CODE_CRITERIA_UNMET,
    EXIT_CODE_PROTOCOL_FAILURE,
    EXIT_CODE_SUCCESS,
    resolve_repository_slug,
    try_gh,
)

if TYPE_CHECKING:
    import argparse

BASE_BRANCH_NAME = "daily"
MAIN_BRANCH_NAME = "main"
REQUIRED_CHECK_CONTEXTS = ("quality gate", "security gates")


def evaluate_repository_settings(*, repository: dict[str, object]) -> list[str]:
    """Return the problems of the repository-level merge settings (ADR-0016)."""
    problems: list[str] = []
    if repository.get("allow_rebase_merge") is not False:
        problems.append(
            "the repository allows rebase merges - disable them"
            " (Settings > General > Pull Requests): a rebase button rewrites"
            " the SHAs every review record names (ADR-0016)"
        )
    if repository.get("allow_squash_merge") is not False:
        problems.append(
            "the repository allows squash merges - disable them"
            " (Settings > General > Pull Requests): a squash button rewrites"
            " the SHAs every review record names (ADR-0016)"
        )
    if repository.get("allow_merge_commit") is not True:
        problems.append(
            "the repository forbids merge commits - enable them"
            " (Settings > General > Pull Requests): the human's merge button"
            " on `main` issues a merge commit, the one method that preserves"
            " every SHA (ADR-0016)"
        )
    return problems


def protection_flag(*, protection: dict[str, object], key: str) -> bool:
    """Read a boolean flag of the classic protection payload; absent is off."""
    container = protection.get(key)
    return isinstance(container, dict) and container.get("enabled") is True


def required_check_contexts(*, protection: dict[str, object]) -> tuple[str, ...]:
    """Read the required status check contexts, old and new payload shapes."""
    checks_container = protection.get("required_status_checks")
    if not isinstance(checks_container, dict):
        return ()
    contexts: list[str] = []
    raw_contexts = checks_container.get("contexts")
    if isinstance(raw_contexts, list):
        contexts.extend(str(entry) for entry in raw_contexts)
    raw_checks = checks_container.get("checks")
    if isinstance(raw_checks, list):
        for entry in raw_checks:
            if isinstance(entry, dict):
                context = entry.get("context")
                if isinstance(context, str):
                    contexts.append(context)
    return tuple(contexts)


def evaluate_branch_protection(
    *,
    branch_name: str,
    protection: dict[str, object] | None,
    expected_linear_history: bool,
) -> list[str]:
    """Return the problems of one branch's protection; None means unprotected."""
    if protection is None:
        return [f"`{branch_name}` is not protected - protect it (Settings > Branches)"]
    problems: list[str] = []
    if protection_flag(protection=protection, key="allow_force_pushes"):
        problems.append(
            f"`{branch_name}` allows force pushes - forbid them"
            " (Settings > Branches): a rewritten branch unwrites every"
            " record that names its SHAs (ADR-0016)"
        )
    linear_history = protection_flag(protection=protection, key="required_linear_history")
    if linear_history is not expected_linear_history:
        expected_text = "required" if expected_linear_history else "not required"
        problems.append(
            f"`{branch_name}` has required linear history {linear_history}"
            f" - it must be {expected_text} (Settings > Branches): the"
            " agent path into `daily` is a fast-forward push - linear by"
            " construction - and a linear-history requirement would"
            " refuse the human's merge button, the one allowed method"
            " on both branches (ADR-0016, protections option A)"
        )
    contexts = required_check_contexts(protection=protection)
    for required_context in REQUIRED_CHECK_CONTEXTS:
        if required_context not in contexts:
            problems.append(
                f"`{branch_name}` does not require the check"
                f" `{required_context}` - require it (Settings > Branches):"
                " a merge the quality or security gates refused must not"
                " reach a protected branch (ADR-0016)"
            )
    return problems


def fetch_branch_protection(
    *,
    repository_slug: str,
    branch_name: str,
) -> dict[str, object] | None:
    """Fetch one branch's protection; None means unprotected (HTTP 404)."""
    completed_process = try_gh(
        arguments=["api", f"repos/{repository_slug}/branches/{branch_name}/protection"]
    )
    if completed_process.returncode == EXIT_CODE_SUCCESS:
        payload: object = json.loads(completed_process.stdout)
        return payload if isinstance(payload, dict) else None
    if "404" in completed_process.stderr:
        return None
    print(
        f"Error: fetching the `{branch_name}` protection refused:"
        f" {completed_process.stderr.strip()}",
        file=sys.stderr,
    )
    raise SystemExit(EXIT_CODE_PROTOCOL_FAILURE)


def fetch_repository_settings(*, repository_slug: str) -> dict[str, object]:
    """Fetch the repository settings; fail closed on any refusal."""
    completed_process = try_gh(arguments=["api", f"repos/{repository_slug}"])
    if completed_process.returncode != EXIT_CODE_SUCCESS:
        print(
            f"Error: fetching the repository settings refused: {completed_process.stderr.strip()}",
            file=sys.stderr,
        )
        raise SystemExit(EXIT_CODE_PROTOCOL_FAILURE)
    payload: object = json.loads(completed_process.stdout)
    if not isinstance(payload, dict):
        raise SystemExit(EXIT_CODE_PROTOCOL_FAILURE)
    return payload


def register(subparsers: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    """Register the protection subcommand."""
    subparser = subparsers.add_parser(
        "protection",
        help="Verify the GitHub merge settings and branch protections (ADR-0016).",
        description="Verify the GitHub merge settings and branch protections (ADR-0016).",
    )
    subparser.set_defaults(runner=run)


def run(*, arguments: argparse.Namespace) -> int:
    """Entry point: settings read, every mismatch reported, fail closed."""
    repository_slug = resolve_repository_slug()
    repository = fetch_repository_settings(repository_slug=repository_slug)
    problems = evaluate_repository_settings(repository=repository)
    for branch_name, expected_linear_history in (
        (BASE_BRANCH_NAME, False),
        (MAIN_BRANCH_NAME, False),
    ):
        protection = fetch_branch_protection(
            repository_slug=repository_slug,
            branch_name=branch_name,
        )
        problems.extend(
            evaluate_branch_protection(
                branch_name=branch_name,
                protection=protection,
                expected_linear_history=expected_linear_history,
            )
        )
    for problem in problems:
        print(f"protection: {problem}")
    if problems:
        print(
            f"protection: {len(problems)} problem(s) - the GitHub settings"
            " must match the merge protocol (ADR-0016); fixing them is a"
            " human action."
        )
        return EXIT_CODE_CRITERIA_UNMET
    print("protection: repository settings and branch protections match the protocol (ADR-0016).")
    return EXIT_CODE_SUCCESS
