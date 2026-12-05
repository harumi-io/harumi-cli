"""runs list / get / cancel / download and check: readable, and no id needed where one can be inferred."""

from __future__ import annotations

import httpx
import pytest
from typer.testing import CliRunner

from harumi import cli, config, interactive
from harumi.client import Client

runner = CliRunner()
P = "proj-1"


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch, isolate_harumi_home):
    isolate_harumi_home(tmp_path)
    config.save_credentials(access_token="a", refresh_token="r", email="ana@example.com")


def run_row(id_, status="completed", **extra):
    return {"id": id_, "project_id": P, "status": status, "created_at": "2026-10-15T12:00:00Z", **extra}


class Server:
    def __init__(self, runs=None, readiness=None):
        self.runs = runs or []
        self.readiness = readiness
        self.cancelled: list[str] = []
        self.requests: list[str] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(f"{request.method} {request.url.path}")
        path = request.url.path
        if path.endswith("/readiness"):
            return httpx.Response(200, json=self.readiness)
        if path.endswith("/cancel"):
            rid = path.split("/")[-2]
            self.cancelled.append(rid)
            row = next(r for r in self.runs if r["id"] == rid)
            return httpx.Response(200, json={**row, "status": "cancelled"} if row["status"] in ("queued", "running") else row)
        if path.endswith("/runs"):
            return httpx.Response(200, json={"runs": self.runs})
        if "/runs/" in path:
            rid = path.split("/")[-1]
            row = next((r for r in self.runs if r["id"] == rid), None)
            return httpx.Response(200, json=row) if row else httpx.Response(404, json={"detail": "no such run"})
        return httpx.Response(404, json={"detail": "not routed"})


@pytest.fixture
def server(monkeypatch):
    holder = {}

    def make(**kw):
        holder["s"] = Server(**kw)
        monkeypatch.setattr(
            cli,
            "_get_client",
            lambda *a, **k: Client(api_url="https://api-gcp.harumi.io/api", transport=httpx.MockTransport(holder["s"].handler)),
        )
        return holder["s"]

    return make


def invoke(*args):
    return runner.invoke(cli.app, [*args, "--project", P])


# -- runs list -----------------------------------------------------------------------


# -- runs get -------------------------------------------------------------------------


def test_runs_get_with_no_id_shows_the_latest_run(server):
    s = server(runs=[run_row("newest", exit_code=0), run_row("older")])

    result = invoke("runs", "get")

    assert result.exit_code == 0, result.output
    assert "newest" in result.output and "older" not in result.output
    assert s.requests == [f"GET /api/projects/{P}/runs"]


# -- runs cancel -------------------------------------------------------------------------


def test_cancel_with_an_id_cancels_that_run_with_no_questions(server):
    s = server(runs=[run_row("run-1", "running")])

    result = invoke("runs", "cancel", "run-1")

    assert result.exit_code == 0, result.output
    assert s.cancelled == ["run-1"]
    assert "cancelled" in result.output


def test_cancel_without_an_id_picks_from_the_runs_still_going(server, monkeypatch):
    s = server(runs=[run_row("done"), run_row("a-running", "running"), run_row("b-queued", "queued")])
    seen = {}

    def select(message, options, *, flag=None, default=None):
        seen["values"] = [o.value for o in options]
        seen["flag"] = flag
        return "b-queued"

    monkeypatch.setattr(interactive, "select", select)

    result = invoke("runs", "cancel")

    assert result.exit_code == 0, result.output
    assert seen["values"] == ["a-running", "b-queued"]  # finished runs are not offered
    assert seen["flag"] == "the RUN_ID argument"
    assert s.cancelled == ["b-queued"]


def test_cancel_picker_backed_out_cancels_nothing(server, monkeypatch):
    s = server(runs=[run_row("a", "running")])
    monkeypatch.setattr(interactive, "select", lambda *a, **k: None)

    result = invoke("runs", "cancel")

    assert result.exit_code == 0
    assert s.cancelled == []


def test_cancel_without_an_id_or_a_terminal_lists_the_runs_and_the_argument(server, monkeypatch):
    s = server(runs=[run_row("aaaaaaaa-1111", "running")])
    monkeypatch.setattr(interactive, "is_interactive", lambda *a, **k: False)

    result = invoke("runs", "cancel")

    assert result.exit_code == 1
    assert "aaaaaaaa" in result.output and "RUN_ID" in result.output
    assert s.cancelled == []


def test_cancelling_a_run_that_already_finished_is_not_reported_as_a_cancellation(server):
    server(runs=[run_row("run-1", "completed")])

    result = invoke("runs", "cancel", "run-1")

    assert result.exit_code == 0
    assert "had already completed" in result.output
    assert "now cancelled" not in result.output


# -- runs download -------------------------------------------------------------------------


def test_download_refuses_a_run_that_has_not_finished_and_says_to_wait(server):
    server(runs=[run_row("run-1", "running")])

    result = invoke("runs", "download", "run-1")

    assert result.exit_code == 1
    assert "still running" in result.output and "harumi runs get run-1" in result.output


def test_download_of_a_finished_run_with_no_output_says_what_to_look_at_instead(server):
    server(runs=[run_row("run-1", "completed")])

    result = invoke("runs", "download", "run-1")

    assert result.exit_code == 1
    assert "without leaving any output" in " ".join(result.output.split())


# -- check -------------------------------------------------------------------------------------


def readiness(ready, checks, ref="main"):
    return {"project_id": P, "ref": ref, "ready": ready, "checks": checks}


def test_check_exits_one_and_counts_the_problems_so_a_script_can_stop(server):
    server(
        readiness=readiness(
            False,
            [
                {"id": "repo", "ok": True},
                {"id": "manifest_valid", "ok": False, "detail": "missing entrypoint"},
                {"id": "kernel", "ok": False, "detail": "kernel not allowed [gurobi]"},
            ],
        )
    )

    result = runner.invoke(cli.app, ["check", "--project", P])

    assert result.exit_code == 1
    assert "2 problems" in result.output
    assert "missing entrypoint" in result.output
    assert "[gurobi]" in result.output  # server text is not read as markup

