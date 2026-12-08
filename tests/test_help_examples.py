"""An example in `--help` is parsed by the real command, so a renamed flag breaks the build, not a user."""

from __future__ import annotations

import re
import shlex

import pytest
from typer.main import get_command
from typer.testing import CliRunner

from harumi import cli

try:
    runner = CliRunner(mix_stderr=False)  # type: ignore[call-arg]
except TypeError:
    runner = CliRunner()

@pytest.fixture(autouse=True)
def quiet(tmp_path, monkeypatch):
    monkeypatch.setattr("harumi.config.HARUMI_HOME", tmp_path / "home")
    monkeypatch.setattr("harumi.config.CONFIG_PATH", tmp_path / "home" / "config.json")
    monkeypatch.setattr("harumi.config.CREDENTIALS_PATH", tmp_path / "home" / "credentials.json")


def leaves():
    """(path, click command) for every visible command that takes no sub-command."""
    out = []

    def walk(command, path):
        for name, sub in getattr(command, "commands", {}).items():
            if sub.hidden:
                continue
            if hasattr(sub, "commands"):
                walk(sub, path + [name])
            else:
                out.append((" ".join(path + [name]), sub))

    walk(get_command(cli.app), [])
    return out


def split_shell(line: str) -> list[str]:
    """The words of one example, without a trailing comment, pipe or redirect."""
    line = re.sub(r"\s+#.*$", "", line)
    line = re.split(r"\s+(?:\||>|>>|2>)\s+", line)[0]
    return shlex.split(line)


def parse_with_click(line: str) -> None:
    """Have the real command parse the example: unknown flags, missing required values and bad
    choices all raise. The command body never runs."""
    root = get_command(cli.app)
    words = split_shell(line)[1:]
    ctx = root.make_context("harumi", [], resilient_parsing=True)
    command = root
    name = "harumi"
    while words and hasattr(command, "commands") and words[0] in command.commands:
        name = words[0]
        command = command.commands[words.pop(0)]
        if not hasattr(command, "commands"):
            break
    command.make_context(name, list(words), parent=ctx)


# -- examples in --help -----------------------------------------------------------------------------------------


def examples():
    out = []
    for path, example, _comment in cli._iter_examples():
        out.append(pytest.param(path, example, id=example[:70]))
    return out


@pytest.mark.parametrize("path, example", examples())
def test_every_example_parses_against_the_real_command(path, example):
    assert example.startswith(f"harumi {path}"), "an example sits in the help of the command it shows"
    parse_with_click(example)


def test_a_command_with_no_example_in_the_table_is_not_a_surprise():
    """Hidden aliases and groups stay out of the table; if a name in it stops existing, this says so."""
    known = {path for path, _ in leaves()}
    unknown = sorted({p for p, _, _ in cli._iter_examples()} - known)

    assert unknown == []
