"""Interactive menus: when they may appear, and what happens when they may not."""

from __future__ import annotations

import io
import types

import pytest

from harumi import interactive
from harumi.interactive import NonInteractiveError, Option, is_interactive, select


class _Stream(io.StringIO):
    def __init__(self, tty: bool) -> None:
        super().__init__()
        self._tty = tty

    def isatty(self) -> bool:
        return self._tty


def test_interactive_only_with_a_real_terminal_on_both_ends():
    assert is_interactive(_Stream(True), _Stream(True), {})
    assert not is_interactive(_Stream(False), _Stream(True), {})  # input piped in
    assert not is_interactive(_Stream(True), _Stream(False), {})  # output piped out


@pytest.mark.parametrize(
    "environ",
    [{"CI": "true"}, {"TERM": "dumb"}, {"HARUMI_NO_INTERACTIVE": "1"}, {"HARUMI_NO_INTERACTIVE": "TRUE"}],
)
def test_interactive_off_in_ci_dumb_terminals_and_when_disabled(environ):
    assert not is_interactive(_Stream(True), _Stream(True), environ)


def test_a_stream_that_cannot_say_is_treated_as_not_a_terminal():
    class Broken:
        def isatty(self):
            raise ValueError("I/O operation on closed file")

    assert not is_interactive(Broken(), _Stream(True), {})


def test_select_without_a_terminal_fails_with_the_choices_and_the_flag(monkeypatch):
    monkeypatch.setattr(interactive, "is_interactive", lambda *a, **k: False)
    options = [Option("Acme", "org_1", hint="id org_1"), Option("Globex", "org_2")]

    with pytest.raises(NonInteractiveError) as exc:
        select("Which organization?", options, flag="--org")

    message = str(exc.value)
    assert "Which organization?" in message
    assert "Acme" in message and "Globex" in message
    assert "id org_1" in message
    assert "--org" in message


def test_ctrl_c_in_a_menu_returns_none_instead_of_raising(monkeypatch):
    monkeypatch.setattr(interactive, "is_interactive", lambda *a, **k: True)

    class Fake:
        application = types.SimpleNamespace(erase_when_done=False)

        def unsafe_ask(self):
            raise KeyboardInterrupt

    monkeypatch.setattr("questionary.select", lambda *a, **k: Fake())
    assert select("Pick", [Option("a", 1)]) is None


def test_filterable_rows_have_plain_string_titles(monkeypatch):
    """questionary's type-to-filter calls `title.lower()`. A styled-fragment title
    (what short lists use for the dimmed hint) crashes it, and mocks of
    `questionary.select` can't see that, so check the real filtering contract."""
    from questionary import Choice

    monkeypatch.setattr(interactive, "is_interactive", lambda *a, **k: True)
    seen = {}

    class Fake:
        application = types.SimpleNamespace(erase_when_done=False)

        def unsafe_ask(self):
            return 0

    def fake_select(message, choices, **kwargs):
        seen["choices"] = choices
        return Fake()

    monkeypatch.setattr("questionary.select", fake_select)
    options = [Option(f"Project {i}", i, hint=f"proj-{i:02d}") for i in range(interactive.SEARCH_ABOVE + 1)]
    select("Pick", options)

    for choice in seen["choices"]:
        assert isinstance(choice, Choice)
        assert isinstance(choice.title, str)
    assert "proj-00" in seen["choices"][0].title  # the id is part of what you can filter on


# -- select_many: driven through the real prompt, with real key presses ------------------------------------


def _drive(keys: str, options, **kw):
    """Run select_many for real: questionary and prompt_toolkit, fed `keys` as if typed."""
    from prompt_toolkit.application import create_app_session
    from prompt_toolkit.input import create_pipe_input
    from prompt_toolkit.output import DummyOutput

    with create_pipe_input() as pipe:
        pipe.send_text(keys)
        with create_app_session(input=pipe, output=DummyOutput()):
            return interactive.select_many("Pick", options, **kw)


DOWN, SPACE, ENTER, CTRL_C = "\x1b[B", " ", "\r", "\x03"
ROWS = [Option("a", "run-a"), Option("b", "run-b"), Option("c", "run-c"), Option("d", "run-d")]


@pytest.fixture
def at_a_terminal(monkeypatch):
    monkeypatch.setattr(interactive, "is_interactive", lambda *a, **k: True)


def test_select_many_returns_what_was_ticked_in_list_order(at_a_terminal):
    # tick the first, move down twice, tick the third, confirm
    assert _drive(SPACE + DOWN + DOWN + SPACE + ENTER, ROWS, at_least=1) == ["run-a", "run-c"]


def test_enter_is_refused_until_enough_are_ticked(at_a_terminal):
    # Enter with nothing ticked does nothing; then tick one and confirm
    assert _drive(ENTER + SPACE + ENTER, ROWS, at_least=1) == ["run-a"]


def test_it_will_not_accept_more_than_the_maximum(at_a_terminal):
    # tick a, b and c with a limit of two: the first Enter is refused. The cursor is still on c,
    # so the next space unticks c, and the second Enter is accepted with a and b.
    keys = SPACE + DOWN + SPACE + DOWN + SPACE + ENTER + SPACE + ENTER
    assert _drive(keys, ROWS, at_least=1, at_most=2) == ["run-a", "run-b"]


def test_ctrl_c_quits_quietly(at_a_terminal):
    assert _drive(CTRL_C, ROWS) is None


def test_without_a_terminal_it_fails_with_the_choices_and_the_flag(monkeypatch):
    monkeypatch.setattr(interactive, "is_interactive", lambda *a, **k: False)
    monkeypatch.setattr("questionary.checkbox", lambda *a, **k: (_ for _ in ()).throw(AssertionError("prompted")))

    with pytest.raises(NonInteractiveError) as err:
        interactive.select_many("Pick runs", ROWS, flag="the RUN_ID arguments")

    text = str(err.value)
    assert "no interactive terminal" in text and "the RUN_ID arguments" in text
    assert all(o.label in text for o in ROWS)

