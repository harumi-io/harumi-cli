"""Command grammar: the words people guess, the help they ask for, and the completion they press TAB for.

The verb vocabulary is mostly regular (`list`, `get`, `add`, `rm`, `update`), with four irregular groups
(`files ls/put`, `org create`, `memories edit`, `secrets/profile set`). Renaming them would need a
deprecation window, so a wrong guess is answered instead: with the command that exists, and the list.
"""

from __future__ import annotations

import os
import subprocess
import sys

import pytest
from typer.main import get_command
from typer.testing import CliRunner

from harumi import cli

try:  # click 8.1 mixes stderr into the output unless told not to; 8.2 removed the switch
    runner = CliRunner(mix_stderr=False)  # type: ignore[call-arg]
except TypeError:
    runner = CliRunner()


@pytest.fixture(autouse=True)
def quiet(tmp_path, monkeypatch):
    monkeypatch.setattr("harumi.config.HARUMI_HOME", tmp_path / "home")
    monkeypatch.setattr("harumi.config.CONFIG_PATH", tmp_path / "home" / "config.json")
    monkeypatch.setattr("harumi.config.CREDENTIALS_PATH", tmp_path / "home" / "credentials.json")
    monkeypatch.setattr(cli.console, "_width", 100)
    monkeypatch.setattr(cli.console, "_height", 50)
    monkeypatch.setattr(cli.err_console, "_width", 100)
    monkeypatch.setattr(cli.err_console, "_height", 50)


def plain(text: str) -> str:
    return " ".join(text.split())


def said(args) -> tuple[int, str]:
    result = runner.invoke(cli.app, args)
    return result.exit_code, plain(result.stdout + result.stderr)


# -- -h -------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("args", [["-h"], ["projects", "-h"], ["projects", "rm", "-h"], ["share", "update", "-h"], ["org", "role", "-h"]])
def test_dash_h_asks_for_help_everywhere(args):
    code, out = said(args)

    assert code == 0 and "Usage:" in out and "No such option" not in out


def test_dash_h_does_not_steal_a_flag_that_means_something_else():
    """No command may use -h for anything but help; if one ever does, this fails and says which."""
    clashes: list[str] = []

    def walk(command, path):
        for name, sub in getattr(command, "commands", {}).items():
            if hasattr(sub, "commands"):
                walk(sub, path + [name])
            elif any("-h" in getattr(p, "opts", []) for p in sub.params):
                clashes.append(" ".join(path + [name]))

    walk(get_command(cli.app), [])
    assert clashes == []


# -- wrong verbs ------------------------------------------------------------------------------------------------


def test_dash_v_is_the_version_too():
    result = runner.invoke(cli.app, ["-v"])

    assert result.exit_code == 0 and result.stdout.strip().split()[-1] == cli.__version__


def test_a_wrong_verb_never_runs_anything(monkeypatch):
    """A hint is not an alias: `secrets create X` must not create a secret by guessing."""
    called = []
    monkeypatch.setattr(cli, "_get_client", lambda *a, **k: called.append("client") or (_ for _ in ()).throw(AssertionError("ran")))

    code, _ = said(["secrets", "create", "API_KEY"])

    assert code == 2 and called == []


# -- the help list ----------------------------------------------------------------------------------------------


def test_every_visible_command_is_in_a_named_group():
    """Typer's "no panel" is a placeholder object, not None, so a command left out of `_PANELS` would be listed
    under a default "Commands" heading; this makes that an error instead of an untidy help."""
    root = get_command(cli.app)
    ungrouped = [
        name for name, cmd in root.commands.items()
        if not cmd.hidden and not isinstance(getattr(cmd, "rich_help_panel", None), str)
    ]

    assert ungrouped == []


def test_the_visible_commands_are_exactly_the_ones_in_the_panel_table():
    root = get_command(cli.app)
    visible = {name for name, cmd in root.commands.items() if not cmd.hidden}

    assert visible == {name for names in cli._PANELS.values() for name in names}


# -- the options nobody needs every day ---------------------------------------------------------------------------


def test_they_are_still_part_of_the_contract_and_still_work():
    """Hidden flags would be dropped from cli-surface.json, which harumi-docs diffs against. These are only
    moved to another panel in the help, so the contract still lists them."""
    root = get_command(cli.app)
    opts = {o for p in root.commands["projects"].commands["rm"].params for o in getattr(p, "opts", [])}

    assert {"--api-url", "--org"} <= opts
    assert not any(getattr(p, "hidden", False) for p in root.commands["projects"].commands["rm"].params)


def test_every_command_that_has_these_flags_puts_them_in_the_same_place():
    root = get_command(cli.app)
    stray = []

    def walk(command, path):
        for name, sub in getattr(command, "commands", {}).items():
            if hasattr(sub, "commands"):
                walk(sub, path + [name])
                continue
            for p in sub.params:
                if any(o in ("--api-url", "--org", "--git-url") for o in getattr(p, "opts", [])) and getattr(p, "rich_help_panel", None) != "Advanced":
                    stray.append(f"{' '.join(path + [name])} {p.opts}")

    walk(root, [])
    # `usage --org` is the subject of the command ("show this organization's allowance"), not an override of
    # where it runs, so it is deliberately an everyday option. Anything else is a flag that was missed.
    assert stray == ["usage ['--org']"]


# -- completion --------------------------------------------------------------------------------------------------


def complete(line: str) -> list[str]:
    """What the zsh completion script would be shown for `line` + TAB, run in a real subprocess."""
    # The real entry point, not `python -c`: Typer decides the program name (and so which variable to read)
    # from how it was started, and under `-c` it is "-c", so completion silently runs the normal command.
    entry = os.path.join(os.path.dirname(sys.executable), "harumi")
    env = {**os.environ, "_HARUMI_COMPLETE": "complete_zsh", "_TYPER_COMPLETE_ARGS": f"harumi {line}", "HARUMI_NO_UPDATE_CHECK": "1"}
    out = subprocess.run([entry], env=env, capture_output=True, text=True, timeout=60).stdout
    return [piece.split('":"')[0].strip('"( ') for piece in out.replace("_arguments '*: :((", "").replace("))'", "").split("\n") if piece.strip()]


@pytest.mark.parametrize(
    "line, expected",
    [
        ("datasources add wh --type ", {"postgresql", "mysql", "sqlserver", "oracle"}),
        ("datasources update wh --type ", {"postgresql", "mysql", "sqlserver", "oracle"}),
        ("datasources test --type ", {"postgresql", "mysql", "sqlserver", "oracle"}),
        ("org invite acme --email a@b.c --role ", {"admin", "member", "viewer"}),
        ("org role acme bo --role ", {"admin", "member", "viewer"}),
        ("memories add hi --mode ", {"always", "on_demand"}),
        ("memories edit abc --mode ", {"always", "on_demand"}),
        ("memories list --mode ", {"always", "on_demand"}),
    ],
)
def test_a_value_with_a_fixed_set_completes_to_that_set(line, expected):
    got = set(complete(line))

    assert expected <= got and "_files" not in got


def test_commands_and_flags_still_complete():
    assert "share" in complete("sh")
    assert {"--yes", "--api-url"} <= set(complete("projects rm --"))

