"""Pin the console script: the ``gabarit`` command is the invocation surface."""

from __future__ import annotations

from importlib import metadata

import pytest

from gabarit import __main__ as cli_module


def test_the_console_script_entry_point_is_registered() -> None:
    """[project.scripts] exposes ``gabarit`` pointing at the CLI entry."""
    entry_points = list(metadata.entry_points(group="console_scripts", name="gabarit"))
    assert len(entry_points) == 1
    assert entry_points[0].value == "gabarit.__main__:cli"
    assert entry_points[0].load() is cli_module.cli


def test_a_registered_subcommand_dispatches_into_its_argument_parser() -> None:
    """``gabarit <subcommand> --help`` reaches the driver's own parser."""
    with pytest.raises(SystemExit) as exit_info:
        cli_module.main(command_line_arguments=["adr-sequence", "--help"])
    assert exit_info.value.code == 0
