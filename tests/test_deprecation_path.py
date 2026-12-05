"""The way out for deprecated names: warn on stderr while they work, and explain once they are gone.

A script that still calls `harumi push` is told it was removed and what to use, from the same table (`_RETIRED`)
that drove the warnings, instead of a bare "No such command".
"""

from __future__ import annotations

import re

import pytest
from typer.main import get_command
from typer.testing import CliRunner

from harumi import cli

try:
    runner = CliRunner(mix_stderr=False)  # type: ignore[call-arg]
except TypeError:
    runner = CliRunner()

NOT_DEPRECATED = {("help",), ("env",), ("git-credential",)}  # git-credential is run by git, not by people


@pytest.fixture(autouse=True)
def quiet(tmp_path, monkeypatch):
    monkeypatch.setattr("harumi.config.HARUMI_HOME", tmp_path / "home")
    monkeypatch.setattr("harumi.config.CONFIG_PATH", tmp_path / "home" / "config.json")
    monkeypatch.setattr("harumi.config.CREDENTIALS_PATH", tmp_path / "home" / "credentials.json")


def version_tuple(text: str):
    return tuple(int(part) for part in re.findall(r"\d+", text)[:3])


def due_by(path, release: str) -> bool:
    """Is the old name at `path` removed by `release`? Most go at the default removal version; a few, deprecated later
    (`blueprints`), go at their own, and are still here after the release that renamed them."""
    return version_tuple(cli._removal_version("harumi " + " ".join(path))) <= version_tuple(release)


def hidden_leaves(root=None, by=None):
    """(path, command) for every command that is hidden itself or sits under a hidden group. With `by`, only the
    ones the release `by` removes."""
    root = root or get_command(cli.app)
    found = []

    def walk(command, path, hidden):
        for name, sub in getattr(command, "commands", {}).items():
            here = hidden or sub.hidden
            if hasattr(sub, "commands"):
                walk(sub, path + (name,), here)
            elif here and path + (name,) not in NOT_DEPRECATED and (by is None or due_by(path + (name,), by)):
                found.append((path + (name,), sub))

    walk(root, (), False)
    return found


def test_a_stand_in_deprecated_command_warns_on_stderr_only_and_says_so_in_its_help(monkeypatch):
    """The two tests above have no real name to run on while nothing is deprecated. This registers one, the way the next
    deprecation will (`_deprecated` + `_REMOVED_IN`), so the warning and the help line are still proven to work."""
    before = list(cli.app.registered_commands)
    monkeypatch.setitem(cli._REMOVED_IN, "harumi zzz-old", "9.9.0")
    cli.app.command("zzz-old", hidden=True)(cli._deprecated("harumi zzz-old", "harumi new")(lambda: print("ran")))
    try:
        result = runner.invoke(cli.app, ["zzz-old"])
    finally:
        cli.app.registered_commands[:] = before
        cli._RETIRED.pop("harumi zzz-old", None)

    assert "deprecated:" in result.stderr and "9.9.0" in result.stderr and "harumi new" in result.stderr
    assert "deprecated" not in result.stdout and "ran" in result.stdout

def harumi_commands_in(text: str):
    """The `harumi ...` command lines inside a replacement hint. A hint may also hold git commands."""
    for piece in re.split(r"&&|/ | \(", text):
        piece = piece.strip(" )")
        if piece.startswith("harumi "):
            yield piece


def resolves(line: str):
    words = re.sub(r"<[^>]*>|\[[^\]]*\]", "", line).split()
    command = get_command(cli.app)
    i = 1
    while i < len(words) and not words[i].startswith("-") and hasattr(command, "commands"):
        if words[i] not in command.commands:
            return f"no command {words[i]!r}"
        command = command.commands[words[i]]
        i += 1
    known = {"--help"} | {o for p in command.params for o in list(getattr(p, "opts", [])) + list(getattr(p, "secondary_opts", []))}
    return next((f"no option {w}" for w in words[i:] if w.startswith("-") and w not in known), None)


@pytest.mark.parametrize("key", sorted(cli._RETIRED))
def test_every_replacement_a_warning_names_exists(key):
    problems = [(line, why) for line in harumi_commands_in(cli._RETIRED[key]) if (why := resolves(line))]

    assert problems == []


def test_a_replacement_is_never_itself_retired():
    """Pointing at a name that is also going away would send a user round in a circle."""
    retired = {key.removeprefix("harumi ") for key in cli._RETIRED}
    loops = [(key, line) for key, use in cli._RETIRED.items() for line in harumi_commands_in(use) if line.removeprefix("harumi ") in retired]

    assert loops == []

# -- the day after it is removed -----------------------------------------------------------------------------------------


def with_the_old_names_gone(release=None):
    """The command tree as `release` (default: 1.0.0) will have it: every hidden command that release removes
    taken out. The ones renamed in 1.0.0 itself (`blueprints`) are still there, warning, until 1.1.0."""
    root = get_command(cli.app)
    for path, _ in hidden_leaves(root, by=release or cli._REMOVAL_VERSION):
        parent = root
        for name in path[:-1]:
            parent = parent.commands[name]
        parent.commands.pop(path[-1], None)
    for name in [n for n, c in root.commands.items() if c.hidden and hasattr(c, "commands") and not c.commands]:
        root.commands.pop(name)
    return root
def what_it_says(args, release=None):
    root = with_the_old_names_gone(release)
    try:
        root.main(args=list(args), standalone_mode=False)
    except Exception as exc:  # click's UsageError, whichever click typer vendors
        return getattr(exc, "message", str(exc))
    raise AssertionError(f"{args} did not fail")


def test_a_removed_command_in_a_group_is_answered_by_that_group():
    message = what_it_says(["projects", "create", "Demo"])

    assert "`harumi projects create` was removed in " + cli._REMOVAL_VERSION in message
    assert "harumi new <NAME> --no-clone" in message
    assert "Did you mean" not in message  # a guess would be worse than the answer


def test_a_removed_top_level_command_is_answered():
    message = what_it_says(["push", "."])

    assert "`harumi push` was removed in " + cli._REMOVAL_VERSION in message and "harumi import" in message

@pytest.mark.parametrize("group, hint", [("skill", "harumi agent-skills install"), ("config", "harumi org use")])
def test_a_bare_retired_group_is_answered_too(group, hint):
    message = what_it_says([group])

    assert f"`harumi {group}` was removed" in message and hint in message


def test_a_flag_after_the_name_does_not_stop_it_being_recognised():
    message = what_it_says(["projects", "create", "Demo", "--no-such-flag"])

    assert "`harumi projects create` was removed" in message


def test_a_removed_name_gets_the_answer_even_when_it_is_close_to_a_real_command():
    """`outputs` is near `runs`; a spelling guess would hide the answer."""
    message = what_it_says(["outputs"])

    assert "was removed" in message and "harumi runs download" in message


def test_a_name_that_never_existed_is_not_given_a_made_up_history():
    message = what_it_says(["frobnicate"])

    assert "was removed" not in message


def test_a_name_that_is_still_a_real_command_is_untouched():
    result = runner.invoke(cli.app, ["runs", "list", "--help"])

    assert result.exit_code == 0 and "was removed" not in result.stdout

