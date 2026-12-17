"""Tests for the repository-configured review-bundle exclusions (ADR-0114 draft).

The test trees are always excluded (R8); a repository can add its own
globs (measurement deposits, generated files) via ``.gabarit-review.toml``
or the ``GABARIT_REVIEW_EXCLUDE`` environment variable. Off by default:
with neither set, the list is exactly the test-tree pathspec.
"""

from typing import TYPE_CHECKING

import pytest

from gabarit import _shared
from gabarit._shared import TEST_PATH_EXCLUDE, review_path_excludes

if TYPE_CHECKING:
    from pathlib import Path


@pytest.fixture(autouse=True)
def _clean_exclusion_sources(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Isolate every test from the ambient env and config file."""
    monkeypatch.delenv(_shared.REVIEW_EXCLUDE_ENVIRONMENT, raising=False)
    monkeypatch.setattr(_shared, "REVIEW_EXCLUDE_CONFIG_PATH", tmp_path / ".gabarit-review.toml")


def test_default_excludes_only_the_test_trees() -> None:
    assert review_path_excludes() == [TEST_PATH_EXCLUDE]


def test_config_file_adds_pathspecs(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    config = tmp_path / ".gabarit-review.toml"
    config.write_text(
        '[review]\nexclude = ["bench/traces/**", "bench/results/**"]\n',
        encoding="utf-8",
    )
    monkeypatch.setattr(_shared, "REVIEW_EXCLUDE_CONFIG_PATH", config)
    assert review_path_excludes() == [
        TEST_PATH_EXCLUDE,
        ":(exclude)bench/traces/**",
        ":(exclude)bench/results/**",
    ]


def test_environment_variable_wins_for_ci(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    config = tmp_path / ".gabarit-review.toml"
    config.write_text('[review]\nexclude = ["bench/results/**"]\n', encoding="utf-8")
    monkeypatch.setattr(_shared, "REVIEW_EXCLUDE_CONFIG_PATH", config)
    monkeypatch.setenv(_shared.REVIEW_EXCLUDE_ENVIRONMENT, "bench/traces/**")
    assert review_path_excludes() == [
        TEST_PATH_EXCLUDE,
        ":(exclude)bench/traces/**",
    ]


@pytest.mark.parametrize(
    "config_text",
    [
        "[review]\nexclude = 42\n",
        '[review]\nexclude = ["bench/traces/**", 42]\n',
        "review = 42\n",
    ],
    ids=["wrong-typed-exclude", "non-string-item", "non-table-review"],
)
def test_wrong_shaped_config_fails_closed(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, config_text: str
) -> None:
    config = tmp_path / ".gabarit-review.toml"
    config.write_text(config_text, encoding="utf-8")
    monkeypatch.setattr(_shared, "REVIEW_EXCLUDE_CONFIG_PATH", config)
    with pytest.raises(SystemExit) as exit_info:
        review_path_excludes()
    assert exit_info.value.code == _shared.EXIT_CODE_PROTOCOL_FAILURE
    assert isinstance(exit_info.value.__cause__, _shared.ReviewExcludeConfigError)


def test_invalid_toml_config_fails_closed(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    config = tmp_path / ".gabarit-review.toml"
    config.write_text("[review\n", encoding="utf-8")
    monkeypatch.setattr(_shared, "REVIEW_EXCLUDE_CONFIG_PATH", config)
    with pytest.raises(SystemExit) as exit_info:
        review_path_excludes()
    assert exit_info.value.code == _shared.EXIT_CODE_PROTOCOL_FAILURE
    assert isinstance(exit_info.value.__cause__, _shared.ReviewExcludeConfigError)


def test_non_utf8_config_fails_closed(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    config = tmp_path / ".gabarit-review.toml"
    config.write_bytes(b'[review]\nexclude = ["\xff\xfe"]\n')
    monkeypatch.setattr(_shared, "REVIEW_EXCLUDE_CONFIG_PATH", config)
    with pytest.raises(SystemExit) as exit_info:
        review_path_excludes()
    assert exit_info.value.code == _shared.EXIT_CODE_PROTOCOL_FAILURE
    assert isinstance(exit_info.value.__cause__, _shared.ReviewExcludeConfigError)
