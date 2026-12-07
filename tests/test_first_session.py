"""The first session: a mistyped login code, `harumi help`, `start` and `logout`."""

from __future__ import annotations

import os
import re

import pytest
from typer.testing import CliRunner

from harumi import auth, cli, config, interactive
from harumi.errors import ApiError
from harumi.models import LoggedUser

runner = CliRunner()

_ANSI = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")


def plain_lines(text: str) -> str:
    """Styling removed but line structure kept, for tests that read a table row by row."""
    return _ANSI.sub("", text)


def plain(text: str) -> str:
    """Output as a person reads it: styling codes removed, whitespace collapsed.

    Whether rich emits colour depends on the environment (CI sets GITHUB_ACTIONS; a
    developer's shell may set NO_COLOR), so assertions about wording must not see it.
    """
    return " ".join(_ANSI.sub("", text).split())


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch, isolate_harumi_home):
    real_home = os.path.expanduser("~/.harumi")
    isolate_harumi_home(tmp_path)
    monkeypatch.setattr(cli, "_resolve_and_store_org", lambda c: None)
    monkeypatch.setattr(cli, "_provision_git_token", lambda c: None)
    monkeypatch.setattr(cli, "_quickstart", lambda **k: None)
    assert not str(config.credentials_path()).startswith(real_home)
    yield tmp_path
    assert not str(config.credentials_path()).startswith(real_home), "a test escaped to the real HARUMI_HOME"


class Mail:
    """The login endpoints: a code that works once, and everything else is refused."""

    def __init__(self, good="123456", refuse_with=422):
        self.good = good
        self.refuse_with = refuse_with
        self.tried: list[str] = []

    def install(self, monkeypatch):
        monkeypatch.setattr(auth, "request_otp", lambda cfg, email, sign_up=False, transport=None: None)

        def verify(cfg, email, token, transport=None):
            self.tried.append(token)
            if token != self.good:
                raise ApiError(self.refuse_with, "Token has expired or is invalid")
            config.save_credentials(access_token="a", refresh_token="r", email=email, replace=True)
            return LoggedUser(id="u1", email=email, access_token="a", refresh_token="r")

        monkeypatch.setattr(auth, "verify_otp", verify)


@pytest.fixture
def mail(monkeypatch):
    m = Mail()
    m.install(monkeypatch)
    return m


@pytest.fixture
def at_terminal(monkeypatch):
    monkeypatch.setattr(interactive, "is_interactive", lambda *a, **k: True)


@pytest.fixture
def no_terminal(monkeypatch):
    monkeypatch.setattr(interactive, "is_interactive", lambda *a, **k: False)


def login(*inputs):
    return runner.invoke(cli.app, ["login", "--email", "ana@example.com"], input="".join(f"{i}\n" for i in inputs))


# -- a wrong code ------------------------------------------------------------------------------


def test_a_wrong_code_at_a_terminal_can_be_retyped(mail, at_terminal):
    result = login("999999", "123456")

    assert result.exit_code == 0, result.output
    assert mail.tried == ["999999", "123456"]
    assert "That code was not accepted" in result.output
    assert "Logged in" in result.output
    assert "HTTP" not in result.output and "422" not in result.output


def test_three_wrong_codes_end_with_how_to_get_a_new_one(mail, at_terminal):
    result = login("1", "2", "3")

    assert result.exit_code == 1
    assert mail.tried == ["1", "2", "3"]
    assert "harumi login" in result.output and "new one" in result.output
    assert "HTTP" not in result.output


def test_without_a_terminal_a_wrong_code_fails_once_and_does_not_eat_piped_input(mail, no_terminal):
    """Retrying would read further lines of whatever was piped in."""
    result = login("999999", "123456")  # the second line must NOT be tried

    assert result.exit_code == 1
    assert mail.tried == ["999999"]
    assert "HTTP" not in result.output


def test_too_many_attempts_says_to_wait_and_stops_asking(monkeypatch, at_terminal):
    m = Mail(refuse_with=429)
    m.install(monkeypatch)

    result = login("1", "2", "3")

    assert result.exit_code == 1
    assert m.tried == ["1"], "kept hammering a rate-limited endpoint"
    assert "Wait a minute" in result.output


def test_an_outage_while_checking_the_code_is_not_called_a_wrong_code(monkeypatch, at_terminal):
    m = Mail(refuse_with=503)
    m.install(monkeypatch)
    result = login("000000", "000000", "000000")  # none of these is the good code, so the 503 is what answers
    assert result.exit_code == 1
    assert m.tried == ["000000"], "retried through an outage"
    assert "not accepted" not in result.output


def test_spaces_in_a_pasted_code_are_ignored(mail, at_terminal):
    result = login("123 456")
    assert result.exit_code == 0, result.output
    assert mail.tried == ["123456"]


# -- an email with no account -------------------------------------------------------------------


def test_signup_uses_browser_then_existing_email_login(mail, at_terminal, monkeypatch):
    opened = []
    monkeypatch.setattr(cli.webbrowser, "open", lambda url: opened.append(url))
    monkeypatch.setattr(cli.typer, "confirm", lambda *a, **k: True)
    monkeypatch.setattr(auth, "request_otp", lambda *a, **k: pytest.fail("requested another OTP"))

    result = runner.invoke(cli.app, ["login", "--signup", "--email", "ana@example.com"], input="123456\n")

    assert result.exit_code == 0, result.output
    assert opened == ["https://app-gcp.harumi.io/auth/register?email=ana%40example.com"]
    assert mail.tried == ["123456"]


def test_signup_without_terminal_does_not_open_browser_or_request_otp(no_terminal, monkeypatch):
    monkeypatch.setattr(cli.webbrowser, "open", lambda *a: pytest.fail("opened a browser"))
    monkeypatch.setattr(auth, "request_otp", lambda *a, **k: pytest.fail("requested an OTP"))

    result = runner.invoke(cli.app, ["login", "--signup", "--email", "ana@example.com"])

    assert result.exit_code == 1
    assert "/auth/register?email=ana%40example.com" in result.output


@pytest.mark.parametrize("source", ["flag", "environment"])
def test_custom_api_signup_requires_a_matching_web_app(source, at_terminal, monkeypatch):
    monkeypatch.delenv("HARUMI_PLATFORM_URL", raising=False)
    monkeypatch.setattr(cli.webbrowser, "open", lambda *a: pytest.fail("opened a browser"))
    monkeypatch.setattr(auth, "request_otp", lambda *a, **k: pytest.fail("requested an OTP"))
    args = ["login", "--signup", "--email", "ana@example.com"]
    if source == "flag":
        args += ["--api-url", "http://localhost:8000/api"]
    else:
        monkeypatch.setenv("HARUMI_API_URL", "http://localhost:8000/api")

    result = runner.invoke(cli.app, args)

    assert result.exit_code == 1
    assert "HARUMI_PLATFORM_URL" in result.output


def test_custom_api_signup_uses_configured_web_app(mail, at_terminal, monkeypatch):
    opened = []
    monkeypatch.setenv("HARUMI_PLATFORM_URL", "http://localhost:3000")
    monkeypatch.setattr(cli.webbrowser, "open", lambda url: opened.append(url))
    monkeypatch.setattr(cli.typer, "confirm", lambda *a, **k: True)

    result = runner.invoke(cli.app, ["login", "--signup", "--email", "ana@example.com", "--api-url", "http://localhost:8000/api"], input="123456\n")

    assert result.exit_code == 0, result.output
    assert opened == ["http://localhost:3000/auth/register?email=ana%40example.com"]


def test_an_unknown_email_says_so_in_words_and_offers_signup(monkeypatch):
    def refused(cfg, email, sign_up=False, transport=None):
        raise ApiError(422, "Signups not allowed for otp")

    monkeypatch.setattr(auth, "request_otp", refused)

    result = login()

    assert result.exit_code == 1
    out = plain(result.output)
    assert "no Harumi account for ana@example.com" in out and "harumi login --signup" in out
    assert "HTTP" not in out and "Signups not allowed" not in out


def test_other_refusals_of_the_email_are_not_mistaken_for_a_missing_account(monkeypatch):
    def refused(cfg, email, sign_up=False, transport=None):
        raise ApiError(422, "Unable to validate email address: invalid format")

    monkeypatch.setattr(auth, "request_otp", refused)

    result = login()

    assert result.exit_code == 1
    assert "invalid format" in plain(result.output)
    assert "no Harumi account" not in result.output


# -- help ---------------------------------------------------------------------------------------


def test_help_for_a_command_is_that_commands_help():
    got = runner.invoke(cli.app, ["help", "run"])
    assert got.exit_code == 0 and plain(got.output) == plain(runner.invoke(cli.app, ["run", "--help"]).output)


def test_help_for_something_that_does_not_exist_says_so():
    got = runner.invoke(cli.app, ["help", "frobnicate"])
    assert got.exit_code != 0 and "frobnicate" in got.output


# -- start --------------------------------------------------------------------------------------


def test_start_without_a_login_fails_before_asking_anything(monkeypatch):
    asked = []
    monkeypatch.setattr(cli.typer, "prompt", lambda *a, **k: asked.append(a) or "1")

    result = runner.invoke(cli.app, ["start"])

    assert result.exit_code == 1
    assert "harumi login" in result.output
    assert "--env" not in result.output
    assert asked == [], "asked a question before checking that the answers could be used"
    assert "What do you have" not in result.output


# -- logout -------------------------------------------------------------------------------------


def test_logout_says_it_logged_you_out_and_how_to_come_back():
    config.save_credentials(access_token="a", refresh_token="r", email="ana@example.com", replace=True)

    result = runner.invoke(cli.app, ["logout"])

    assert result.exit_code == 0
    assert "Logged out" in result.output and "harumi login" in result.output
    assert config.load_credentials() is None
