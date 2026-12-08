"""`harumi run` and `run --watch`: what is printed, and what the exit code says."""

from __future__ import annotations

import json
from types import SimpleNamespace

import httpx
import pytest
from typer.testing import CliRunner

from harumi import cli, config, execution
from harumi.client import Client

runner = CliRunner()
PROJECT = "proj-bound"


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch, isolate_harumi_home):
    isolate_harumi_home(tmp_path)
    config.save_credentials(access_token="a", refresh_token="r", email="ana@example.com")
    config.save_git_token("gitea", username="u-1")
    workdir = tmp_path / "work"
    (workdir / ".harumi").mkdir(parents=True)
    (workdir / ".harumi" / "config.json").write_text(
        json.dumps(
            {
                "project_id": PROJECT,
                "repo": {"owner": "acme", "name": "s", "clone_url": "https://g/acme/s.git", "default_branch": "main"},
            }
        )
    )
    monkeypatch.chdir(workdir)
    monkeypatch.setattr(cli, "is_dirty", lambda: False)
    monkeypatch.setattr(cli, "has_unpushed_commits", lambda: False)
    monkeypatch.setattr(cli, "current_branch", lambda: "main")
    monkeypatch.setattr(execution.time, "sleep", lambda s: None)  # never really wait


class Backend:
    """harmumi-api's run endpoints, replaying a scripted sequence of run states."""

    def __init__(self, states, *, execute=None):
        self.states = list(states)
        self.execute = execute or (200, {"execution_log_id": "log-1", "project_run_id": "run-1", "status": "queued"})
        self.requests: list[str] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(f"{request.method} {request.url.path}")
        if request.url.path.endswith("/execute"):
            return httpx.Response(self.execute[0], json=self.execute[1])
        if "/runs/run-1" in request.url.path:
            state = self.states.pop(0) if len(self.states) > 1 else self.states[0]
            return httpx.Response(200, json={"id": "run-1", "project_id": PROJECT, **state})
        return httpx.Response(404, json={"detail": "not routed"})


@pytest.fixture
def backend(monkeypatch):
    holder = {}

    def make(states, **kw):
        holder["b"] = Backend(states, **kw)
        monkeypatch.setattr(
            cli,
            "_get_client",
            lambda *a, **k: Client(api_url="https://api-gcp.harumi.io/api", transport=httpx.MockTransport(holder["b"].handler)),
        )
        return holder["b"]

    return make


def _run(*args):
    return runner.invoke(cli.app, ["run", *args])


# -- starting ------------------------------------------------------------------


# -- being told "check" when the server refuses ---------------------------------


@pytest.mark.parametrize("status", [400, 404, 409, 422])
def test_a_refused_run_points_at_harumi_check(backend, status):
    backend([{"status": "queued"}], execute=(status, {"detail": "harumi.toml is invalid"}))

    result = _run()

    assert result.exit_code == 1
    assert "harumi.toml is invalid" in " ".join(result.output.split())
    assert "harumi check" in result.output


@pytest.mark.parametrize("status", [401, 403, 500])
def test_other_failures_are_not_blamed_on_the_project(backend, status):
    backend([{"status": "queued"}], execute=(status, {"detail": "nope"}))

    result = _run()

    assert result.exit_code == 1
    assert "harumi check" not in result.output


# -- watching ---------------------------------------------------------------------


# -- failing ------------------------------------------------------------------------


def _failed(**extra):
    return {
        "status": "failed",
        "exit_code": 1,
        "started": "2026-10-15T12:00:00Z",
        "ended": "2026-10-15T12:00:45Z",
        **extra,
    }


def test_a_failed_run_exits_one_and_names_the_cause_first(backend):
    backend([_failed(error="solver crashed", stderr="Traceback...\nValueError: infeasible model")])

    result = _run("--watch")

    assert result.exit_code == 1
    assert "Run failed after 45s (exit code 1)." in result.output
    assert "solver crashed" in result.output
    assert "ValueError: infeasible model" in result.output
    assert "harumi runs get run-1" in result.output


@pytest.mark.parametrize("status", ["cancelled", "timeout"])
def test_cancelled_and_timed_out_runs_also_exit_one(backend, status):
    backend([{"status": status}])

    result = _run("--watch")

    assert result.exit_code == 1
    assert f"Run {status}" in result.output


# -- Ctrl-C -------------------------------------------------------------------------


def test_ctrl_c_while_watching_leaves_the_run_alone_and_says_how_to_cancel(backend, monkeypatch):
    b = backend([{"status": "running"}])

    def interrupted(*a, **k):
        raise KeyboardInterrupt

    monkeypatch.setattr(execution, "wait_for_run", interrupted)

    result = _run("--watch")

    assert result.exit_code == 130
    assert "The run is still going" in result.output
    assert "harumi runs cancel run-1" in result.output
    assert not any("cancel" in r for r in b.requests), "stopping the watch must not cancel the run"


def test_the_temporary_branch_is_still_cleaned_up_after_ctrl_c(backend, monkeypatch):
    backend([{"status": "running"}])
    monkeypatch.setattr(cli, "is_dirty", lambda: True)
    deleted = []
    monkeypatch.setattr(cli, "push_scratch", lambda username: ("harumi-scratch-xyz", "sha"))
    monkeypatch.setattr(cli, "delete_remote_scratch", deleted.append)
    monkeypatch.setattr(execution, "wait_for_run", lambda *a, **k: (_ for _ in ()).throw(KeyboardInterrupt()))

    _run("--watch")

    assert deleted == ["harumi-scratch-xyz"]


# -- helpers ----------------------------------------------------------------------------


def test_a_forced_colour_environment_does_not_get_the_animated_line(backend, monkeypatch):
    """rich treats any FORCE_COLOR as a terminal, and CI sets it for colour. The
    animated line must follow the real TTY, or build logs fill with control codes."""
    backend([{"status": "queued"}, {"status": "running"}, {"status": "completed", "exit_code": 0}])
    monkeypatch.setenv("FORCE_COLOR", "1")
    monkeypatch.setattr(cli.console, "_force_terminal", True)  # rich says "terminal"...
    assert cli.console.is_terminal is True
    assert cli._live_display_ok() is False  # ...but stdout here is not a TTY

    result = _run("--watch")

    assert result.exit_code == 0, result.output
    assert "Waiting for run run-1" in result.output  # the plain, log-friendly path
    assert "running" in result.output


# -- a login problem is never blamed on the project ------------------------------------------------------


@pytest.mark.parametrize("refresh_status", [400, 403, 404, 409, 422, 500])
def test_a_failed_token_refresh_is_never_blamed_on_the_project(monkeypatch, refresh_status):
    """The token refresh that runs before `execute` can fail with any status. If it came
    back 404 or 422, `run` used to read that as "something is wrong with the project" and
    send the user to `harumi check`, when it was their login (or a firewall in front of the
    API) all along."""
    from harumi import auth
    from harumi.errors import SessionRefreshError

    def refresh_fails(config_, token, transport=None):
        raise SessionRefreshError(refresh_status, "refresh went wrong")

    monkeypatch.setattr(auth, "refresh_session", refresh_fails)
    config.save_credentials(access_token="stale", refresh_token="r", email="ana@example.com", expires_at=1)
    monkeypatch.setattr(
        cli,
        "_get_client",
        lambda *a, **k: Client(
            api_url="https://api-gcp.harumi.io/api",
            transport=httpx.MockTransport(lambda r: httpx.Response(401, json={"detail": "expired"})),
        ),
    )

    result = _run()

    out = " ".join(result.output.split())
    assert result.exit_code == 1
    assert "Could not renew your login" in out
    assert "harumi check" not in out, "blamed the project for a login problem"


# -- --json: the result as data, for a pipeline ------------------------------------------------------------

try:  # click 8.1 mixes stderr into the output unless told not to; 8.2 removed the switch
    split_runner = CliRunner(mix_stderr=False)  # type: ignore[call-arg]
except TypeError:
    split_runner = CliRunner()


def _run_json(*args):
    return split_runner.invoke(cli.app, ["run", "--json", *args])


def test_run_json_prints_the_run_id_as_data_and_the_talk_on_stderr(backend):
    backend([{"status": "queued"}])

    result = _run_json()

    assert result.exit_code == 0, result.stderr
    assert json.loads(result.stdout) == {
        "run_id": "run-1", "status": "queued", "exit_code": None, "succeeded": None, "took_seconds": None, "error": None, "watched": False,
    }
    assert "Queued run run-1" in result.stderr and "Queued" not in result.stdout


def test_a_watched_run_json_reports_the_verdict_and_exits_zero(backend):
    backend([{"status": "queued"}, {"status": "running"}, {"status": "completed", "exit_code": 0, "output_url": "s3://x"}])

    result = _run_json("--watch")

    done = json.loads(result.stdout)  # the whole of stdout: no progress line before or after it
    assert result.exit_code == 0 and done["succeeded"] is True and done["status"] == "completed" and done["exit_code"] == 0 and done["watched"] is True
    assert "Run completed" in result.stderr


def test_a_failed_watched_run_json_still_exits_one_and_says_why_as_data(backend):
    backend([{"status": "queued"}, {"status": "failed", "exit_code": 2, "error": "solver crashed"}])

    result = _run_json("--watch")

    done = json.loads(result.stdout)
    assert result.exit_code == 1 and done["succeeded"] is False and done["exit_code"] == 2 and done["error"] == "solver crashed"
    assert "Run failed" in result.stderr


def test_a_refused_run_json_prints_no_document(backend):
    backend([{"status": "queued"}], execute=(400, {"detail": "harumi.toml is invalid"}))

    result = _run_json()

    assert result.exit_code == 1 and result.stdout == "" and "harumi.toml is invalid" in " ".join(result.stderr.split())


def test_a_json_run_that_dies_early_still_restores_stdout(backend, monkeypatch):
    import sys

    backend([{"status": "queued"}])
    monkeypatch.setattr(cli, "is_dirty", lambda: (_ for _ in ()).throw(cli.GitError("git broke")))
    before = sys.stdout

    result = _run_json()

    assert result.exit_code == 1 and sys.stdout is before and cli._json_stream == []


# -- a flaky connection while watching ---------------------------------------------------------------------


class Flaky(Backend):
    """A backend whose polls fail on a script: an exception to raise, or a status to answer with."""

    def __init__(self, states, faults, **kw):
        super().__init__(states, **kw)
        self.faults = list(faults)
        self.polls = 0

    def handler(self, request):
        if "/runs/run-1" in request.url.path and request.method == "GET":
            self.polls += 1
            if self.faults:
                fault = self.faults.pop(0)
                if isinstance(fault, Exception):
                    raise fault
                if fault is not None:  # None = a healthy poll
                    return httpx.Response(fault, text="<html>gateway</html>", headers={"content-type": "text/html"})
        return super().handler(request)


@pytest.fixture
def flaky(monkeypatch):
    holder = {}

    def make(states, faults, **kw):
        holder["b"] = Flaky(states, faults, **kw)
        monkeypatch.setattr(
            cli,
            "_get_client",
            lambda *a, **k: Client(api_url="https://api-gcp.harumi.io/api", transport=httpx.MockTransport(holder["b"].handler)),
        )
        return holder["b"]

    return make


DOWN = httpx.ConnectError("[Errno 61] Connection refused", request=httpx.Request("GET", "https://api-gcp.harumi.io/api/x"))
DONE = [{"status": "queued"}, {"status": "completed", "exit_code": 0, "output_url": "s3://x"}]


def test_a_dropped_poll_does_not_end_the_watch(flaky):
    b = flaky(DONE, [DOWN])

    result = _run("--watch")

    assert result.exit_code == 0 and "Run completed" in result.output
    assert b.polls >= 3  # the failed one was retried


def test_a_long_outage_ends_the_watch_and_says_the_run_is_still_going(flaky):
    b = flaky(DONE, [DOWN] * 20)

    result = _run("--watch")

    out = " ".join(result.output.split())
    assert result.exit_code == 1
    assert "still going" in out and "harumi runs get run-1" in out
    assert 4 <= b.polls <= 10  # it tried for a while, and did not retry forever


def test_a_long_outage_in_json_mode_says_the_outcome_is_unknown(flaky):
    flaky(DONE, [DOWN] * 20)

    result = _run_json("--watch")

    done = json.loads(result.stdout)
    assert result.exit_code == 1 and done["run_id"] == "run-1" and done["status"] == "unknown" and done["succeeded"] is None
    assert "still going" in " ".join(result.stderr.split())


def test_an_error_that_retrying_cannot_fix_ends_the_watch_at_once(flaky):
    b = flaky(DONE, [404, 404, 404])

    result = _run("--watch")

    assert result.exit_code == 1 and b.polls == 1  # a 404 is not a blip
    assert "still going" not in result.output


def test_a_request_to_start_a_run_that_timed_out_says_to_look_before_running_again(backend, monkeypatch):
    backend([{"status": "queued"}])
    boom = httpx.ReadTimeout("timed out", request=httpx.Request("POST", "https://api-gcp.harumi.io/api/projects/proj-bound/execute"))

    def handler(request):
        raise boom

    monkeypatch.setattr(cli, "_get_client", lambda *a, **k: Client(api_url="https://api-gcp.harumi.io/api", transport=httpx.MockTransport(handler)))

    out = " ".join(_run().output.split())

    assert "may have" in out and "To see whether a run was queued: harumi runs list" in out


def test_a_refused_connection_when_starting_a_run_cannot_have_queued_one(backend, monkeypatch):
    backend([{"status": "queued"}])

    def handler(request):
        raise httpx.ConnectError("[Errno 61] Connection refused", request=request)

    monkeypatch.setattr(cli, "_get_client", lambda *a, **k: Client(api_url="https://api-gcp.harumi.io/api", transport=httpx.MockTransport(handler)))

    assert "may have" not in " ".join(_run().output.split())


def test_riding_out_failures_does_not_outlive_the_callers_deadline(monkeypatch):
    from harumi import execution
    from harumi.errors import ApiUnreachableError, HarumiError

    clock = {"now": 0.0}
    monkeypatch.setattr(execution.time, "monotonic", lambda: clock["now"])
    monkeypatch.setattr(execution.time, "sleep", lambda s: clock.__setitem__("now", clock["now"] + s))
    monkeypatch.setattr(execution, "get_run", lambda *a, **k: (_ for _ in ()).throw(ApiUnreachableError("down", kind="refused")))

    with pytest.raises(HarumiError, match="Timed out after 8.0s"):
        execution.wait_for_run(None, "p", "run-1", poll_interval=5.0, timeout=8.0, max_poll_failures=50)


def _fake_clock(monkeypatch):
    from harumi import execution

    clock = {"now": 0.0}
    sleeps: list[float] = []

    def sleep(seconds):
        sleeps.append(seconds)
        clock["now"] += seconds

    monkeypatch.setattr(execution.time, "monotonic", lambda: clock["now"])
    monkeypatch.setattr(execution.time, "sleep", sleep)
    return clock, sleeps


def test_polling_is_fast_for_the_first_30_seconds_then_backs_off(monkeypatch):
    from harumi import execution

    clock, sleeps = _fake_clock(monkeypatch)
    polls = {"n": 0}

    def get_run(*_a, **_k):
        polls["n"] += 1
        return SimpleNamespace(finished=clock["now"] >= 40)

    monkeypatch.setattr(execution, "get_run", get_run)

    execution.wait_for_run(None, "p", "run-1")

    assert sleeps[:30] == [1.0] * 30
    assert set(sleeps[30:]) == {5.0}


def test_a_failed_poll_in_the_first_30_seconds_is_retried_after_5_seconds(monkeypatch):
    from harumi import execution
    from harumi.errors import ApiUnreachableError
    from harumi.execution import WatchLostError

    _clock, sleeps = _fake_clock(monkeypatch)
    monkeypatch.setattr(
        execution, "get_run", lambda *a, **k: (_ for _ in ()).throw(ApiUnreachableError("down", kind="refused"))
    )

    with pytest.raises(WatchLostError):
        execution.wait_for_run(None, "p", "run-1", max_poll_failures=4)

    assert sleeps == [5.0] * 4
