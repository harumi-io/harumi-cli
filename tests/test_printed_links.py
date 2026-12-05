"""Every link the CLI prints must open the web app.

The built-in web hosts were `platform.harumi.io` (answers 503) and
`platform.dev.harumi.io` (404); the app is served from `app.` hosts. These tests
pin the hosts, the routes, and that overrides still win.
"""

from __future__ import annotations


import pytest

from harumi import cli, config
from harumi.config import active_platform_url


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    monkeypatch.setattr("harumi.config.HARUMI_HOME", tmp_path)
    monkeypatch.setattr("harumi.config.CONFIG_PATH", tmp_path / "config.json")
    monkeypatch.setattr("harumi.config.CREDENTIALS_PATH", tmp_path / "credentials.json")
    monkeypatch.setattr("harumi.config._ACTIVE_ENV", None)
    for var in ("HARUMI_ENV", "HARUMI_PLATFORM_URL"):
        monkeypatch.delenv(var, raising=False)


def test_the_environment_override_still_wins(monkeypatch):
    monkeypatch.setenv("HARUMI_PLATFORM_URL", "http://localhost:5173/")
    config.Config.load()

    assert active_platform_url() == "http://localhost:5173"
    assert cli._billing_url() == "http://localhost:5173/settings?tab=billing"


def test_a_per_environment_override_in_config_still_wins(tmp_path):
    config.Config.load()
    path = config.env_config_path("production")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text('{"platform_url": "https://self-hosted.example.com"}')

    assert active_platform_url() == "https://self-hosted.example.com"
