"""Shared plumbing for every driver command (ADR-0001).

Each module of this package is one driver domain; the plumbing every
driver repeats - the ``.env`` loader, the repository slug, the git
and GitHub runners and the protocol exit codes - lives here once,
so a driver module carries only its own protocol.

Stdlib only, on purpose: every driver imports this module and must
run without any third-party package anywhere (ADR-0001). The GitHub
transport is the ``gh`` CLI called over subprocess: the drivers
inherit its authentication instead of carrying tokens and HTTP
clients of their own.
"""

import json
import os
import re
import subprocess
import sys
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Sequence

ENVIRONMENT_FILE_NAME = ".env"
CLAIM_LABEL_NAME = "night-claimed"


def resolve_repository_root(*, invocation_directory: Path | None = None) -> Path:
    """Return the working repository root from the invocation directory.

    The package can be installed (ADR-0018): its own ``__file__`` then
    lives inside site-packages, not inside a repository, so the root is
    the nearest enclosing git checkout of the invocation directory, or
    the invocation directory itself when none encloses it.
    """
    start = invocation_directory if invocation_directory is not None else Path.cwd()
    resolved = start.resolve()
    for candidate in (resolved, *resolved.parents):
        if (candidate / ".git").exists():
            return candidate
    return resolved


REPOSITORY_ROOT = resolve_repository_root()

ROUTING_TABLE_PATH = REPOSITORY_ROOT / ".vibe" / "routing.toml"

EXIT_CODE_SUCCESS = 0
EXIT_CODE_CRITERIA_UNMET = 1
EXIT_CODE_PROTOCOL_FAILURE = 2

# Test trees never reach the reviewer (R8): the review covers code and
# documents only, so every size count and every diff shown to a session
# excludes them with this pathspec.
EXCLUDE_PATHSPEC_PREFIX = ":(exclude)"
TEST_PATH_EXCLUDE = f"{EXCLUDE_PATHSPEC_PREFIX}**/tests/**"

# A repository can exclude further paths from the review bundle (measurement
# deposits, generated files) through a config file at its root. The flag
# is off by default: with no config and no environment override the
# exclusion list is exactly the test trees, and the behavior is unchanged.
REVIEW_EXCLUDE_CONFIG_PATH = REPOSITORY_ROOT / ".gabarit-review.toml"
REVIEW_EXCLUDE_ENVIRONMENT = "GABARIT_REVIEW_EXCLUDE"
REVIEW_CONFIG_TABLE_NAME = "review"
REVIEW_CONFIG_EXCLUDE_KEY = "exclude"


class ReviewExcludeConfigError(ValueError):
    """The repository's ``.gabarit-review.toml`` is unreadable or not the documented schema."""


def _read_exclude_config_globs() -> list[str]:
    """The ``[review] exclude`` globs of the config file; typed error when malformed.

    Parse don't validate (C3): an unreadable file, invalid TOML, a
    non-table ``[review]`` section or a non-string-list ``exclude`` key
    all raise ``ReviewExcludeConfigError`` with the cause preserved -
    a wrong-shaped config must never silently lose exclusions.
    """
    try:
        table = tomllib.loads(REVIEW_EXCLUDE_CONFIG_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise ReviewExcludeConfigError(
            f"cannot read {REVIEW_EXCLUDE_CONFIG_PATH}: {error}"
        ) from error
    review_table = table.get(REVIEW_CONFIG_TABLE_NAME, {})
    if not isinstance(review_table, dict):
        raise ReviewExcludeConfigError(
            f"{REVIEW_EXCLUDE_CONFIG_PATH}: [{REVIEW_CONFIG_TABLE_NAME}] must be a table"
        )
    declared = review_table.get(REVIEW_CONFIG_EXCLUDE_KEY, [])
    if not isinstance(declared, list) or any(not isinstance(glob, str) for glob in declared):
        raise ReviewExcludeConfigError(
            f"{REVIEW_EXCLUDE_CONFIG_PATH}: [{REVIEW_CONFIG_TABLE_NAME}]"
            f" {REVIEW_CONFIG_EXCLUDE_KEY} must be a list of strings"
        )
    return [glob.strip() for glob in declared if glob.strip()]


def review_path_excludes() -> list[str]:
    """Pathspecs excluded from review bundles and from the size counts.

    Always the test trees (R8), plus the repository-configured globs:
    ``.gabarit-review.toml`` with ``[review] exclude = ["bench/traces/**"]``.
    The environment variable ``GABARIT_REVIEW_EXCLUDE`` (comma-separated
    globs) wins over the config file, for CI: when it declares at least
    one glob, the config file is not read. Each glob becomes one
    ``:(exclude)`` pathspec. A malformed config file is a protocol
    failure, never a criteria verdict: the driver fails closed.
    """
    excludes = [TEST_PATH_EXCLUDE]
    raw_environment = os.environ.get(REVIEW_EXCLUDE_ENVIRONMENT, "")
    globs = [part.strip() for part in raw_environment.split(",") if part.strip()]
    if not globs and REVIEW_EXCLUDE_CONFIG_PATH.is_file():
        try:
            globs = _read_exclude_config_globs()
        except ReviewExcludeConfigError as config_error:
            print(f"Error: {config_error}", file=sys.stderr)
            raise SystemExit(EXIT_CODE_PROTOCOL_FAILURE) from config_error
    excludes.extend(f"{EXCLUDE_PATHSPEC_PREFIX}{glob}" for glob in globs)
    return excludes


def load_environment_file() -> None:
    """Read KEY=VALUE pairs from .env into the environment if unset.

    The local Vibe Code sessions read the same settings from the
    environment. Existing environment variables always win.
    """
    environment_path = REPOSITORY_ROOT / ENVIRONMENT_FILE_NAME
    if not environment_path.is_file():
        return
    for raw_line in environment_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        os.environ.setdefault(key.strip(), value.strip())


def resolve_repository_slug() -> str:
    """Return "owner/repository" from the origin remote, or fail closed."""
    remote_url = try_git(arguments=["remote", "get-url", "origin"]).stdout.strip()
    marker = "github.com"
    separator_index = remote_url.find(marker)
    if separator_index == -1:
        print(
            f"Error: the origin remote is not on GitHub: {remote_url}",
            file=sys.stderr,
        )
        raise SystemExit(EXIT_CODE_PROTOCOL_FAILURE)
    slug = remote_url[separator_index + len(marker) :]
    slug = slug.removeprefix(":").removeprefix("/").removesuffix(".git").strip("/")
    owner, separator, repository = slug.partition("/")
    if not owner or not separator or not repository.strip("/"):
        print(
            f"Error: cannot parse owner/repository from remote: {remote_url}",
            file=sys.stderr,
        )
        raise SystemExit(EXIT_CODE_PROTOCOL_FAILURE)
    return f"{owner}/{repository.strip('/')}"


def try_git(*, arguments: Sequence[str]) -> subprocess.CompletedProcess[str]:
    """Run one git command in the repository; the caller checks the exit."""
    return subprocess.run(
        ["git", *arguments],
        cwd=REPOSITORY_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )


def run_git(*, arguments: Sequence[str]) -> str:
    """Run git in the repository, capturing stdout; fail closed."""
    completed_process = try_git(arguments=arguments)
    if completed_process.returncode != EXIT_CODE_SUCCESS:
        print(
            f"Error: git {' '.join(arguments)} failed: {completed_process.stderr.strip()}",
            file=sys.stderr,
        )
        raise SystemExit(EXIT_CODE_PROTOCOL_FAILURE)
    return completed_process.stdout


def try_gh(*, arguments: Sequence[str]) -> subprocess.CompletedProcess[str]:
    """Run one gh command in the repository; the caller checks the exit.

    The caller owns the failure policy: a refuse-to-work driver fails
    closed (see ``run_gh_json``), while a warn-and-continue path
    warns and proceeds.
    """
    return subprocess.run(
        ["gh", *arguments],
        cwd=REPOSITORY_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )


def run_gh_json(*, arguments: Sequence[str]) -> object:
    """Run one gh api query and parse its JSON; fail closed."""
    completed_process = try_gh(arguments=arguments)
    if completed_process.returncode != EXIT_CODE_SUCCESS:
        print(
            f"Error: gh {' '.join(arguments)} failed: {completed_process.stderr.strip()}",
            file=sys.stderr,
        )
        raise SystemExit(EXIT_CODE_PROTOCOL_FAILURE)
    try:
        return json.loads(completed_process.stdout)
    except json.JSONDecodeError as error:
        print(
            f"Error: gh {' '.join(arguments)} did not answer JSON: {error}",
            file=sys.stderr,
        )
        raise SystemExit(EXIT_CODE_PROTOCOL_FAILURE) from error


def fetch_pull_request(
    *,
    repository_slug: str,
    pull_request_number: int,
) -> dict[str, object]:
    """Fetch the pull request through gh, or fail closed."""
    pull_request = run_gh_json(
        arguments=["api", f"repos/{repository_slug}/pulls/{pull_request_number}"]
    )
    if not isinstance(pull_request, dict):
        raise SystemExit(EXIT_CODE_PROTOCOL_FAILURE)
    return pull_request


BACKING_BRANCH_PATTERN = re.compile(r"^(?:feat|fix)/(\d+)(?:-.*)?$")


def parse_backing_issue_number(*, head_ref: object) -> int | None:
    """Return the backing issue number of a ``feat/N`` or ``fix/N`` branch.

    A descriptive suffix after the number (``feat/12-canonical-hash``)
    is tolerated: agents name branches that way, and the number alone
    decides the backing issue.
    """
    if not isinstance(head_ref, str):
        return None
    match = BACKING_BRANCH_PATTERN.match(head_ref)
    return int(match.group(1)) if match else None


def fetch_check_runs(
    *,
    repository_slug: str,
    head_sha: str,
) -> list[dict[str, object]]:
    """List the CI check runs of the pull request head, or fail closed."""
    payload = run_gh_json(
        arguments=["api", f"repos/{repository_slug}/commits/{head_sha}/check-runs"]
    )
    check_runs = payload.get("check_runs", []) if isinstance(payload, dict) else []
    if not isinstance(check_runs, list):
        return []
    return [entry for entry in check_runs if isinstance(entry, dict)]


def extract_head_sha(*, pull_request: dict[str, object]) -> str:
    """Return the pull request head SHA, or fail closed."""
    head_container = pull_request.get("head")
    head_sha = head_container.get("sha", "") if isinstance(head_container, dict) else ""
    if not head_sha:
        print("Error: the pull request has no head SHA.", file=sys.stderr)
        raise SystemExit(EXIT_CODE_PROTOCOL_FAILURE)
    return head_sha


def extract_head_ref(*, pull_request: dict[str, object]) -> str:
    """Return the pull request head branch name, empty when unknown."""
    head_container = pull_request.get("head")
    return head_container.get("ref", "") if isinstance(head_container, dict) else ""


DEPENDABOT_AUTHOR_MARKER = "dependabot"
GABARIT_UPDATE_BRANCH_PREFIXES = ("gabarit/", "gabarit-sync/", "sync/gabarit/")


def extract_author_login(*, pull_request: dict[str, object]) -> str:
    """Return the pull request author's login, empty when unreadable."""
    user = pull_request.get("user")
    login = user.get("login") if isinstance(user, dict) else None
    return login if isinstance(login, str) else ""


def bot_pull_request_reason(*, pull_request: dict[str, object]) -> str | None:
    """Why this pull request is a mechanical bot PR; None means: review it.

    The review-free merge class (ADR-0005 amendment, owner directive
    2026-12-11): Dependabot pull requests (dependency maintenance,
    ADR-0013) and gabarit template-update pull requests (ADR-0018).
    Detection is fail-closed: an unreadable author or head ref is
    never a bot PR, so it gets the full review.
    """
    author_login = extract_author_login(pull_request=pull_request)
    if DEPENDABOT_AUTHOR_MARKER in author_login.lower():
        return f"authored by {author_login} (Dependabot dependency maintenance, ADR-0013)"
    head_ref = extract_head_ref(pull_request=pull_request)
    if head_ref.startswith(GABARIT_UPDATE_BRANCH_PREFIXES):
        return f"head branch `{head_ref}` is a gabarit template update (ADR-0018)"
    return None


@dataclass(frozen=True)
class ModelProfile:
    """One routing profile: a model alias and a thinking level (ADR-0014)."""

    name: str
    model: str
    thinking: str


def load_routing_table(*, table_path: Path | None = None) -> dict[str, object] | None:
    """Load the routing table; None means absent - routing is an optimization, not protocol."""
    resolved_path = table_path if table_path is not None else ROUTING_TABLE_PATH
    if not resolved_path.is_file():
        print(
            f"Warning: no routing table at {resolved_path}"
            " - sessions run on the configured default model."
        )
        return None
    try:
        raw_table: object = tomllib.loads(resolved_path.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError) as table_error:
        print(
            f"Warning: the routing table is unreadable: {table_error}"
            " - sessions run on the configured default model."
        )
        return None
    if not isinstance(raw_table, dict):
        print(
            "Warning: the routing table is not an object"
            " - sessions run on the configured default model."
        )
        return None
    return raw_table


def parse_model_profiles(*, routing_table: dict[str, object]) -> dict[str, ModelProfile]:
    """Narrow the [profiles] section into validated profiles; empty when absent."""
    profiles_container: object = routing_table.get("profiles")
    if not isinstance(profiles_container, dict):
        print("Warning: the routing table has no [profiles] section.")
        return {}
    profiles: dict[str, ModelProfile] = {}
    for profile_name, profile_entry in profiles_container.items():
        if not isinstance(profile_entry, dict):
            print(f"Warning: the profile {profile_name} is not an object - skipped.")
            continue
        model = profile_entry.get("model")
        if not isinstance(model, str) or not model.strip():
            print(f"Warning: the profile {profile_name} has no model - skipped.")
            continue
        thinking = profile_entry.get("thinking")
        thinking_text = thinking if isinstance(thinking, str) else ""
        profiles[profile_name] = ModelProfile(
            name=profile_name,
            model=model.strip(),
            thinking=thinking_text.strip(),
        )
    return profiles


def item_label_names(*, item: dict[str, object]) -> set[str]:
    """The item's label names, empty when the payload carries none."""
    labels = item.get("labels", [])
    if not isinstance(labels, list):
        return set()
    label_names: set[str] = set()
    for entry in labels:
        if isinstance(entry, dict):
            name = entry.get("name", "")
            if isinstance(name, str):
                label_names.add(name)
    return label_names


def section_string_list(*, section: dict[str, object], key: str) -> tuple[str, ...]:
    """Read a list of strings from a routing section; empty when absent."""
    values = section.get(key)
    if not isinstance(values, list):
        return ()
    return tuple(value for value in values if isinstance(value, str))
