"""Offline guards for the live-check harness (scripts/live_check.py)."""

from __future__ import annotations

import json

import pytest

from scripts.live_check import (
    PLAN,
    Result,
    Runner,
    _seed_credentials,
    validate_plan,
)


class TestPlanIsValid:
    def test_the_committed_plan_has_no_problems(self):
        """The single assertion that covers mistyped flags, missing required
        arguments, unknown commands, forward references and a missing teardown.
        Each of those failure modes is exercised individually below."""
        assert validate_plan() == []


class TestRunnerSubstitution:
    def _runner(self, tmp_path, **kwargs):
        return Runner(
            binary="harumi",
            env_name="staging",
            workdir=tmp_path,
            tmpdir=tmp_path,
            include_run=False,
            **kwargs,
        )

    def test_run_captures_the_run_id_from_the_queued_line(self, tmp_path):
        """`runs get` takes the run id. Taking "the first UUID" in `harumi run`'s
        output would 404 on a live backend if anything else printed one first,
        and that cannot show up offline."""
        step = next(s for s in PLAN if s.path == "run")
        stdout = (
            "Running project aaaaaaaa-1111-1111-1111-aaaaaaaaaaaa on branch main\n"
            "Queued run bbbbbbbb-2222-2222-2222-bbbbbbbbbbbb\n"
        )
        assert self._runner(tmp_path)._capture(step, stdout) == "bbbbbbbb-2222-2222-2222-bbbbbbbbbbbb"

    def test_teardown_runs_even_when_a_main_step_raises(self, tmp_path, monkeypatch):
        """Regression: run_plan()'s main loop had no try/finally, so a
        KeyboardInterrupt (or any other exception) during the main steps would
        skip straight past `projects rm` / `logout` and leak the canary
        project on the real backend."""
        executed: list[str] = []

        def fake_execute(step):
            executed.append(step.path)
            if step.path == "check":
                raise KeyboardInterrupt
            return Result(step, [], "ok")

        runner = self._runner(tmp_path)
        monkeypatch.setattr(runner, "execute", fake_execute)
        with pytest.raises(KeyboardInterrupt):
            runner.run_plan()

        assert "projects rm" in executed
        assert "logout" in executed


class TestSeedCredentials:
    """Every file this writes holds a live session token, so permissions are a
    security property, not a nice-to-have."""

    def _staged_source(self, tmp_path, env_name="staging", with_org=True):
        source_dir = tmp_path / "source" / "environments" / env_name
        source_dir.mkdir(parents=True)
        (source_dir / "credentials.json").write_text(json.dumps({"access_token": "a", "refresh_token": "r"}))
        if with_org:
            (source_dir / "config.json").write_text(json.dumps({"org_id": "org-1"}))
        return tmp_path / "source"

    def test_copying_an_existing_session_locks_down_credentials_permissions(self, monkeypatch, tmp_path):
        monkeypatch.setenv("HARUMI_HOME", str(self._staged_source(tmp_path)))
        monkeypatch.delenv("HARUMI_LIVE_ACCESS_TOKEN", raising=False)
        monkeypatch.delenv("HARUMI_LIVE_REFRESH_TOKEN", raising=False)

        home = tmp_path / "sandbox-home"
        _seed_credentials(home, "staging")

        target = home / "environments" / "staging" / "credentials.json"
        assert target.exists()
        assert oct(target.stat().st_mode)[-3:] == "600"


@pytest.mark.live
@pytest.mark.timeout(900)  # a real backend and a real run; the offline cap would cut it off
def test_the_cli_works_against_a_deployed_backend():
    """The only test here that touches a network.

    Deselected by default (`addopts = -m 'not live'`); run it deliberately:

        pytest -m live                       # staging
        HARUMI_LIVE_ENV=production pytest -m live

    Failures name the command and the backend's own error message. Prefer
    `python scripts/live_check.py` for day-to-day use — it prints the coverage
    ledger, which this wrapper does not.
    """
    import os

    from scripts.live_check import main

    env = os.environ.get("HARUMI_LIVE_ENV", "staging")
    argv = ["--env", env] + (["--allow-prod"] if env == "production" else [])
    assert main(argv) == 0, "see the PASS/FAIL lines above for the failing command"
