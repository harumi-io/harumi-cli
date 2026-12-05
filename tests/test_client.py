"""Offline tests for ApiClient/Client using httpx.MockTransport — no live
backend or network required.
"""

from __future__ import annotations

import json

import httpx
import pytest

from harumi.client import ApiClient, Client
from harumi.config import Config
from harumi.models import LoggedUser
from harumi.errors import ApiError, ApiUnreachableError, HarumiError, NotAuthenticatedError


@pytest.fixture(autouse=True)
def isolated_harumi_home(tmp_path, monkeypatch):
    """Redirect ~/.harumi to a temp dir so tests never touch the real
    machine's stored credentials, and never hit the real network.
    """
    monkeypatch.setattr("harumi.config.HARUMI_HOME", tmp_path)
    monkeypatch.setattr("harumi.config.CREDENTIALS_PATH", tmp_path / "credentials.json")
    monkeypatch.setattr("harumi.config.CONFIG_PATH", tmp_path / "config.json")
    monkeypatch.setattr("harumi.config._ACTIVE_ENV", None)
    monkeypatch.setattr("harumi.config._RESOLVED_API_URL", None)
    monkeypatch.delenv("HARUMI_ENV", raising=False)
    monkeypatch.delenv("HARUMI_API_URL", raising=False)
    monkeypatch.delenv("HARUMI_STATUS_URL", raising=False)
    monkeypatch.delenv("HARUMI_GIT_URL", raising=False)
    monkeypatch.delenv("HARUMI_ORG", raising=False)
    yield


def _write_credentials(access_token: str = "token-1", refresh_token: str | None = None, expires_at=None):
    from harumi.config import save_credentials

    extra = {}
    if expires_at is not None:
        extra["expires_at"] = expires_at
    save_credentials(access_token=access_token, refresh_token=refresh_token or "", **extra)


def _config() -> Config:
    return Config.load(api_url="https://harumi-api.test/api")


def test_request_injects_auth_and_org_headers():
    _write_credentials(access_token="secret-token")
    config = _config()
    config.org_id = "org-123"

    captured = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["authorization"] = request.headers.get("authorization")
        captured["x_organization"] = request.headers.get("x-organization")
        return httpx.Response(200, json={"ok": True})

    api = ApiClient(config, transport=httpx.MockTransport(handler))
    response = api.request("GET", "/health")

    assert response.json() == {"ok": True}
    assert captured["authorization"] == "Bearer secret-token"
    assert captured["x_organization"] == "org-123"


def test_request_raises_api_error_on_4xx():
    _write_credentials()
    config = _config()

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(404, json={"detail": "Notebook not found"})

    api = ApiClient(config, transport=httpx.MockTransport(handler))

    with pytest.raises(ApiError) as exc_info:
        api.request("GET", "/notebooks/missing")

    assert exc_info.value.status_code == 404
    assert "Notebook not found" in str(exc_info.value)


def test_request_retries_once_after_401_via_refresh():
    _write_credentials(access_token="stale-token", refresh_token="refresh-abc")
    config = _config()

    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append((str(request.url), request.headers.get("authorization")))

        if request.url.path == "/api/users/refresh":
            body = json.loads(request.content)
            assert body["refresh_token"] == "refresh-abc"
            return httpx.Response(
                200,
                json={
                    "access_token": "fresh-token",
                    "refresh_token": "refresh-def",
                    "id": "user-1",
                    "email": "dev@example.com",
                },
            )

        if request.headers.get("authorization") == "Bearer stale-token":
            return httpx.Response(401, json={"detail": "expired"})

        assert request.headers.get("authorization") == "Bearer fresh-token"
        return httpx.Response(200, json={"ok": True})

    api = ApiClient(config, transport=httpx.MockTransport(handler))
    response = api.request("GET", "/notebooks")

    assert response.json() == {"ok": True}
    # First attempt (401), then a refresh call, then the retried request.
    assert len(calls) == 3


def test_request_without_refresh_token_raises_not_authenticated_on_401():
    _write_credentials(access_token="stale-token", refresh_token=None)
    config = _config()

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, json={"detail": "expired"})

    api = ApiClient(config, transport=httpx.MockTransport(handler))

    with pytest.raises(NotAuthenticatedError):
        api.request("GET", "/notebooks")


def test_client_list_projects_parses_projects_envelope():
    _write_credentials()

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/projects"
        return httpx.Response(
            200,
            json={
                "projects": [
                    {"id": "p1", "name": "Routing", "notebook_ids": ["nb1"]},
                ],
                "total_count": 1,
            },
        )

    client = Client(api_url="https://harumi-api.test/api", transport=httpx.MockTransport(handler))
    projects = client.list_projects()

    assert len(projects) == 1
    assert projects[0].id == "p1"
    assert projects[0].name == "Routing"


def test_client_execute_project_queues_run():
    _write_credentials()

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/projects/proj-1/execute"
        body = json.loads(request.content)
        assert body["branch"] == "main"
        return httpx.Response(
            202,
            json={
                "execution_log_id": "log-1",
                "status": "queued",
                "workflow_run_id": "wf-1",
                "project_run_id": "run-1",
            },
        )

    client = Client(api_url="https://harumi-api.test/api", transport=httpx.MockTransport(handler))
    response = client.execute_project("proj-1", branch="main")

    assert response.execution_log_id == "log-1"
    assert response.project_run_id == "run-1"


def test_client_create_project_fetches_repo_separately():
    """POST /projects returns a bare project; the repo is a separate GET."""
    _write_credentials()

    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.path)
        if request.url.path == "/api/projects":
            body = json.loads(request.content)
            assert body["name"] == "New Project"
            return httpx.Response(
                201, json={"id": "proj-2", "name": "New Project", "notebook_ids": []}
            )
        assert request.url.path == "/api/projects/proj-2/repo"
        return httpx.Response(
            200,
            json={
                "project_id": "proj-2",
                "owner": "dev-alice",
                "name": "new-project",
                "clone_url": "https://git-gcp.dev.harumi.io/dev-alice/new-project.git",
                "default_branch": "main",
            },
        )

    client = Client(api_url="https://harumi-api.test/api", transport=httpx.MockTransport(handler))
    project = client.create_project("New Project")

    assert project.id == "proj-2"
    assert project.repo is not None
    assert project.repo.clone_url == "https://git-gcp.dev.harumi.io/dev-alice/new-project.git"
    assert calls == ["/api/projects", "/api/projects/proj-2/repo"]


def test_client_create_project_repo_none_when_not_provisioned():
    """A 404 fetching the repo (Harumi Git unconfigured) leaves repo=None, not an error."""
    _write_credentials()

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/projects":
            return httpx.Response(
                201, json={"id": "proj-3", "name": "Bare Project", "notebook_ids": []}
            )
        return httpx.Response(404, json={"detail": "No repository provisioned for this project"})

    client = Client(api_url="https://harumi-api.test/api", transport=httpx.MockTransport(handler))
    project = client.create_project("Bare Project")

    assert project.id == "proj-3"
    assert project.repo is None


def _create_project_transport(captured: dict) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/projects":
            captured["body"] = json.loads(request.content)
            captured["header"] = request.headers.get("x-organization")
            return httpx.Response(
                201,
                json={
                    "id": "proj-4",
                    "name": "Scoped Project",
                    "customer_id": captured["body"].get("customer_id"),
                    "notebook_ids": [],
                },
            )
        return httpx.Response(404, json={"detail": "No repository provisioned for this project"})

    return httpx.MockTransport(handler)


def test_client_create_project_defaults_customer_id_to_configured_org():
    """A configured org must reach the POST body, not just the header.

    POST /projects reads the owning workspace from `customer_id` in the body and
    ignores X-Organization, so sending only the header created the project in the
    caller's personal workspace despite `harumi config set-org`.
    """
    _write_credentials()
    captured: dict = {}

    client = Client(
        api_url="https://harumi-api.test/api",
        org_id="org-acme",
        transport=_create_project_transport(captured),
    )
    project = client.create_project("Scoped Project")

    assert captured["body"]["customer_id"] == "org-acme"
    assert captured["header"] == "org-acme"
    assert project.customer_id == "org-acme"


def test_client_create_project_explicit_customer_id_wins_over_configured_org():
    _write_credentials()
    captured: dict = {}

    client = Client(
        api_url="https://harumi-api.test/api",
        org_id="org-acme",
        transport=_create_project_transport(captured),
    )
    client.create_project("Scoped Project", customer_id="org-other")
    assert captured["body"]["customer_id"] == "org-other"


def test_client_create_project_personal_omits_customer_id_despite_configured_org():
    """`--personal` opts out of the configured org so private projects stay private."""
    _write_credentials()
    captured: dict = {}

    client = Client(
        api_url="https://harumi-api.test/api",
        org_id="org-acme",
        transport=_create_project_transport(captured),
    )
    project = client.create_project("Scoped Project", personal=True)

    assert "customer_id" not in captured["body"]
    assert project.customer_id is None


def test_client_create_project_rejects_personal_with_explicit_customer_id():
    """`Client` is public API, so the contradiction must fail loudly here too.

    The CLI guards this before calling, but a library caller passing both would
    otherwise have `customer_id` silently dropped and land the project in the
    personal workspace it asked to override.
    """
    _write_credentials()
    captured: dict = {}

    client = Client(
        api_url="https://harumi-api.test/api",
        org_id="org-acme",
        transport=_create_project_transport(captured),
    )
    with pytest.raises(ValueError, match="mutually exclusive"):
        client.create_project("Scoped Project", customer_id="org-other", personal=True)

    # Rejected before any request went out.
    assert "body" not in captured


def test_client_get_credit_usage_parses_the_allowance():
    _write_credentials()

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/billing/usage"
        return httpx.Response(
            200,
            json={
                "billing_account_id": "acct-1",
                "plan_code": "free",
                "balance_credits": 1500,
                "included_credits": 2000,
                "period_start": "2026-09-01T00:00:00Z",
                "period_end": "2026-10-01T00:00:00Z",
                "overage_enabled": False,
                "overage_cap_credits": 0,
                "entries": [
                    {
                        "id": "led-1",
                        "kind": "debit",
                        "delta_credits": -500,
                        "source_kind": "chat_turn",
                        "source_id": "msg-1",
                        "created_at": "2026-09-05T00:00:00Z",
                    }
                ],
            },
        )

    client = Client(api_url="https://harumi-api.test/api", transport=httpx.MockTransport(handler))
    usage = client.get_credit_usage()

    assert usage.plan_code == "free"
    assert usage.balance_credits == 1500
    assert usage.included_credits == 2000
    assert usage.entries[0].delta_credits == -500


def test_client_get_git_token_calls_credentials_endpoint():
    _write_credentials()

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/git/credentials"
        assert request.method == "POST"
        return httpx.Response(
            200,
            json={
                "username": "harumi-alice",
                "token": "gitea-token-abc",
                "git_url": "https://git-gcp.dev.harumi.io",
            },
        )

    client = Client(api_url="https://harumi-api.test/api", transport=httpx.MockTransport(handler))
    creds = client.get_git_token()

    assert creds.username == "harumi-alice"
    assert creds.token == "gitea-token-abc"


def test_client_apply_repo_changes_sends_operations():
    _write_credentials()

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/projects/proj-1/repo/changes"
        body = json.loads(request.content)
        assert body["operations"] == [
            {"action": "update", "path": "main.py", "content": "aGVsbG8="}
        ]
        return httpx.Response(200, json={"commit_sha": "deadbeef", "changed": 1})

    client = Client(api_url="https://harumi-api.test/api", transport=httpx.MockTransport(handler))
    result = client.apply_repo_changes(
        "proj-1", [{"action": "update", "path": "main.py", "content": "aGVsbG8="}]
    )

    assert result.commit_sha == "deadbeef"
    assert result.changed == 1


def test_client_list_runs_parses_envelope():
    _write_credentials()

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/projects/proj-1/runs"
        return httpx.Response(
            200,
            json={
                "runs": [
                    {
                        "id": "run-1",
                        "project_id": "proj-1",
                        "status": "completed",
                        "created_at": "2026-01-01T00:00:00Z",
                        "updated_at": "2026-01-01T00:05:00Z",
                    }
                ]
            },
        )

    client = Client(api_url="https://harumi-api.test/api", transport=httpx.MockTransport(handler))
    runs = client.list_runs("proj-1")

    assert len(runs) == 1
    assert runs[0].id == "run-1"
    assert runs[0].succeeded is True
    assert runs[0].finished is True


def test_client_get_run_surfaces_stdout_and_error():
    _write_credentials()

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/projects/proj-1/runs/run-1"
        return httpx.Response(
            200,
            json={
                "id": "run-1",
                "project_id": "proj-1",
                "status": "failed",
                "stdout": "hello\n",
                "stderr": "",
                "error": "boom",
                "created_at": "2026-01-01T00:00:00Z",
                "updated_at": "2026-01-01T00:05:00Z",
            },
        )

    client = Client(api_url="https://harumi-api.test/api", transport=httpx.MockTransport(handler))
    run = client.get_run("proj-1", "run-1")

    assert run.stdout == "hello\n"
    assert run.error == "boom"
    assert run.succeeded is False
    assert run.finished is True


def test_client_get_run_output_reads_parsed_json():
    _write_credentials()

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/projects/proj-1/runs/run-1/output"
        return httpx.Response(200, json={"makespan": 42})

    client = Client(api_url="https://harumi-api.test/api", transport=httpx.MockTransport(handler))
    output = client.get_run_output("proj-1", "run-1")

    assert output == {"makespan": 42}


def test_client_get_run_output_raises_harumi_error_on_404():
    _write_credentials()

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(404, json={"detail": "No output.json for this run"})

    client = Client(api_url="https://harumi-api.test/api", transport=httpx.MockTransport(handler))

    with pytest.raises(HarumiError):
        client.get_run_output("proj-1", "run-1")


def test_client_list_datasources_parses_envelope():
    _write_credentials()

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/datasources/proj-1"
        assert request.url.params["limit"] == "100"
        assert request.url.params["offset"] == "0"
        return httpx.Response(
            200,
            json={
                "datasources": [
                    {
                        "id": "ds-1",
                        "project_id": "proj-1",
                        "name": "sales_db",
                        "type": "postgresql",
                        "host": "db.internal",
                        "port": 5432,
                        "database": "sales",
                        "username": "reader",
                        "use_proxy": False,
                        "ssm_parameter_name": "/harumi/projects/proj-1/datasources/sales_db",
                        "created_at": "2026-01-01T00:00:00Z",
                        "updated_at": "2026-01-01T00:00:00Z",
                    }
                ],
                "total_count": 1,
            },
        )

    client = Client(api_url="https://harumi-api.test/api", transport=httpx.MockTransport(handler))
    result = client.list_datasources("proj-1")

    assert result.total_count == 1
    assert result.datasources[0].name == "sales_db"
    assert result.datasources[0].type == "postgresql"
    # Credentials must never be present on the response model.
    assert not hasattr(result.datasources[0], "credentials")


def test_client_get_datasource_url_encodes_name():
    _write_credentials()

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.raw_path == b"/api/datasources/proj-1/sales%20db"
        return httpx.Response(
            200,
            json={
                "id": "ds-1",
                "project_id": "proj-1",
                "name": "sales db",
                "type": "postgresql",
            },
        )

    client = Client(api_url="https://harumi-api.test/api", transport=httpx.MockTransport(handler))
    ds = client.get_datasource("proj-1", "sales db")

    assert ds.name == "sales db"


def test_client_execute_datasource_query_parses_result_shape():
    _write_credentials()

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/datasources/proj-1/sales_db/execute"
        body = json.loads(request.content)
        assert body["query"] == "SELECT * FROM orders"
        assert body["limit"] == 10000
        return httpx.Response(
            200,
            json={
                "columns": ["id", "total"],
                "data": [[1, 100], [2, 250]],
                "rowCount": 2,
                "wasLimited": False,
                "maxRows": 10000,
                "dataframe_name": "df",
            },
        )

    client = Client(api_url="https://harumi-api.test/api", transport=httpx.MockTransport(handler))
    result = client.execute_datasource_query("proj-1", "sales_db", "SELECT * FROM orders")

    assert result.columns == ["id", "total"]
    assert result.row_count == 2
    assert result.was_limited is False
    assert result.data == [[1, 100], [2, 250]]


def test_client_list_schedules_parses_schedule_array():
    _write_credentials()

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/projects/proj-1/schedules"
        return httpx.Response(
            200,
            json={
                "schedules": [
                    {
                        "id": "sched-1",
                        "project_id": "proj-1",
                        "cron": "0 9 * * *",
                        "start_at": "2026-01-22T09:00:00Z",
                        "git_branch": "main",
                        "kernel_spec": "or_python_small",
                        "last_executed_at": None,
                        "created_at": "2026-01-01T00:00:00Z",
                        "updated_at": "2026-01-01T00:00:00Z",
                    }
                ]
            },
        )

    client = Client(api_url="https://harumi-api.test/api", transport=httpx.MockTransport(handler))
    schedules = client.list_schedules("proj-1")

    assert len(schedules) == 1
    assert schedules[0].id == "sched-1"
    assert schedules[0].cron == "0 9 * * *"
    assert schedules[0].git_branch == "main"
    assert schedules[0].kernel_spec == "or_python_small"


def test_client_create_secret_sends_name_and_value():
    _write_credentials()

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/projects/proj-1/secrets"
        body = json.loads(request.content)
        assert body == {"name": "API_KEY", "value": "s3cr3t"}
        return httpx.Response(200, json={"name": "API_KEY", "value": "s3cr3t"})

    client = Client(api_url="https://harumi-api.test/api", transport=httpx.MockTransport(handler))
    secret = client.create_secret("proj-1", "API_KEY", "s3cr3t")

    assert secret.name == "API_KEY"


def test_client_delete_secret_uses_name_as_secret_id():
    _write_credentials()

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/projects/proj-1/secrets/API_KEY"
        assert request.method == "DELETE"
        return httpx.Response(204)

    client = Client(api_url="https://harumi-api.test/api", transport=httpx.MockTransport(handler))
    client.delete_secret("proj-1", "API_KEY")


# ---------------------------------------------------------------------------
# Project files — presigned upload/download must never carry this client's
# Authorization/X-Organization headers (they'd invalidate the signature).
# ---------------------------------------------------------------------------

def test_client_create_file_upload_url_sends_the_size_only_when_given():
    _write_credentials()
    bodies = []

    def handler(request: httpx.Request) -> httpx.Response:
        bodies.append(json.loads(request.content))
        return httpx.Response(200, json={"url": "https://s3.test/x", "key": "k", "expires_in": 900})

    client = Client(api_url="https://harumi-api.test/api", transport=httpx.MockTransport(handler))
    client.create_file_upload_url("proj-1", "a.csv", "text/csv", size_bytes=1234)
    client.create_file_upload_url("proj-1", "a.csv", "text/csv")

    assert bodies[0] == {"path": "a.csv", "content_type": "text/csv", "size_bytes": 1234}
    assert bodies[1] == {"path": "a.csv", "content_type": "text/csv"}  # an older caller is unchanged


def test_client_create_file_upload_url_sends_a_zero_byte_size_too():
    """An empty file is size 0, which is falsy: it must still be sent."""
    _write_credentials()
    bodies = []

    def handler(request: httpx.Request) -> httpx.Response:
        bodies.append(json.loads(request.content))
        return httpx.Response(200, json={"url": "https://s3.test/x", "key": "k", "expires_in": 900})

    client = Client(api_url="https://harumi-api.test/api", transport=httpx.MockTransport(handler))
    client.create_file_upload_url("proj-1", "empty.txt", size_bytes=0)

    assert bodies[0]["size_bytes"] == 0


def test_client_upload_file_to_presigned_url_carries_no_auth_header(tmp_path):
    """The presigned URL's query string is the only auth it accepts — adding
    this client's Authorization/X-Organization headers would invalidate the
    signature, so the PUT must go out with neither."""
    _write_credentials()
    local = tmp_path / "data.csv"
    local.write_text("a,b\n1,2\n")

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/proj-1/data.csv"
        assert "authorization" not in {k.lower() for k in request.headers}
        assert "x-organization" not in {k.lower() for k in request.headers}
        assert request.content == b"a,b\n1,2\n"
        return httpx.Response(200)

    client = Client(api_url="https://harumi-api.test/api", transport=httpx.MockTransport(handler))
    from harumi.models import FileUploadUrl

    upload_url = FileUploadUrl(
        url="https://uploads.test.s3.amazonaws.com/proj-1/data.csv?X-Amz-Signature=abc",
        key="proj-1/data.csv",
        expires_in=900,
    )
    client.upload_file_to_presigned_url(upload_url, local, "text/csv")


def test_client_upload_file_to_presigned_url_streams_with_a_content_length(tmp_path):
    """The body is streamed from the open file, not read into memory — but it
    must still carry a Content-Length: S3 rejects a chunked presigned PUT."""
    _write_credentials()
    local = tmp_path / "data.csv"
    local.write_bytes(b"0" * 4096)

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["content-length"] == "4096"
        assert "transfer-encoding" not in {k.lower() for k in request.headers}
        assert request.content == b"0" * 4096
        return httpx.Response(200)

    client = Client(api_url="https://harumi-api.test/api", transport=httpx.MockTransport(handler))
    from harumi.models import FileUploadUrl

    upload_url = FileUploadUrl(url="https://uploads.test/proj-1/data.csv", key="proj-1/data.csv", expires_in=900)
    client.upload_file_to_presigned_url(upload_url, local, "text/csv")


def test_client_upload_file_to_presigned_url_raises_on_error_status(tmp_path):
    _write_credentials()
    local = tmp_path / "data.csv"
    local.write_text("x")

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(403, text="Forbidden")

    client = Client(api_url="https://harumi-api.test/api", transport=httpx.MockTransport(handler))
    from harumi.models import FileUploadUrl

    upload_url = FileUploadUrl(url="https://uploads.test/proj-1/data.csv", key="proj-1/data.csv", expires_in=900)
    with pytest.raises(ApiError):
        client.upload_file_to_presigned_url(upload_url, local, "text/csv")


def test_client_upload_file_to_presigned_url_wraps_a_dropped_connection(tmp_path):
    """Same reasoning as the download side: a bare httpx exception must not
    escape past `_handle_errors` as a raw traceback."""
    _write_credentials()
    local = tmp_path / "data.csv"
    local.write_text("x")

    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused")

    client = Client(api_url="https://harumi-api.test/api", transport=httpx.MockTransport(handler))
    from harumi.models import FileUploadUrl

    upload_url = FileUploadUrl(url="https://uploads.test/proj-1/data.csv", key="proj-1/data.csv", expires_in=900)
    with pytest.raises(ApiError):
        client.upload_file_to_presigned_url(upload_url, local, "text/csv")


def test_client_download_file_from_presigned_url_carries_no_auth_header(tmp_path):
    _write_credentials()

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/proj-1/data.csv"
        assert "authorization" not in {k.lower() for k in request.headers}
        return httpx.Response(200, content=b"a,b\n1,2\n")

    client = Client(api_url="https://harumi-api.test/api", transport=httpx.MockTransport(handler))
    from harumi.models import FileDownloadUrl

    dest = tmp_path / "nested" / "data.csv"
    download_url = FileDownloadUrl(url="https://uploads.test.s3.amazonaws.com/proj-1/data.csv", expires_in=900)
    client.download_file_from_presigned_url(download_url, dest)

    assert dest.read_bytes() == b"a,b\n1,2\n"


def test_client_download_file_from_presigned_url_leaves_no_partial_file_on_a_dropped_connection(tmp_path):
    """A network failure mid-transfer must not leave a truncated, silently
    corrupt file at dest_path, and must raise ApiError (which
    `_handle_errors` has a clause for) rather than a bare httpx exception."""
    _write_credentials()

    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadError("connection reset")

    client = Client(api_url="https://harumi-api.test/api", transport=httpx.MockTransport(handler))
    from harumi.models import FileDownloadUrl

    dest = tmp_path / "data.csv"
    download_url = FileDownloadUrl(url="https://uploads.test.s3.amazonaws.com/proj-1/data.csv", expires_in=900)

    with pytest.raises(ApiError):
        client.download_file_from_presigned_url(download_url, dest)

    assert not dest.exists()
    assert not dest.with_name(dest.name + ".part").exists()


@pytest.mark.parametrize("exc", [httpx.ConnectError("refused"), httpx.ReadTimeout("slow")])
def test_request_reports_a_transport_failure_as_an_api_error(exc):
    """A request that never gets an answer must surface as `ApiError(0, ...)`, not a
    bare httpx exception that escapes `_handle_errors` as a traceback."""
    _write_credentials()

    def handler(request: httpx.Request) -> httpx.Response:
        raise exc

    api = ApiClient(_config(), transport=httpx.MockTransport(handler))

    with pytest.raises(ApiError) as caught:
        api.request("GET", "/users/me")

    assert caught.value.status_code == 0


def test_stream_reports_a_transport_failure_as_an_api_error():
    """`stream()` (file/export downloads) had the same raw-traceback gap as `request()`."""
    _write_credentials()

    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused")

    api = ApiClient(_config(), transport=httpx.MockTransport(handler))

    with pytest.raises(ApiUnreachableError):
        with api.stream("GET", "/projects/p/files/x"):
            pass


def test_stream_reports_a_mid_download_drop_as_an_interrupted_transfer_not_an_outage():
    """The connection worked, so this must not read as "could not reach harumi-api" (which
    is what earns the status-page hint)."""
    _write_credentials()

    class Drops(httpx.SyncByteStream):
        def __iter__(self):
            yield b"part"
            raise httpx.ReadError("connection dropped")

    api = ApiClient(_config(), transport=httpx.MockTransport(lambda r: httpx.Response(200, stream=Drops())))

    with pytest.raises(ApiError) as caught:
        with api.stream("GET", "/projects/p/files/x") as response:
            for _ in response.iter_bytes():
                pass

    assert not isinstance(caught.value, ApiUnreachableError)
    assert "Transfer interrupted" in str(caught.value)


def test_stream_retries_once_after_a_401_with_the_refreshed_token(monkeypatch):
    """Guards the ExitStack restructure of the refresh path, including that the retry really
    carries the new token rather than replaying the stale one."""
    from harumi.config import save_credentials

    _write_credentials(access_token="stale", refresh_token="refresh-1")
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.headers.get("authorization"))
        return httpx.Response(401 if len(seen) == 1 else 200, content=b"ok")

    def fake_refresh(config, refresh_token, transport=None):
        # Rotates like the real thing: the new session has a new refresh token.
        save_credentials(access_token="fresh", refresh_token="refresh-2")
        return LoggedUser(access_token="fresh", refresh_token="refresh-2")

    api = ApiClient(_config(), transport=httpx.MockTransport(handler))
    monkeypatch.setattr("harumi.auth.refresh_session", fake_refresh)

    with api.stream("GET", "/x") as response:
        assert response.read() == b"ok"

    assert seen == ["Bearer stale", "Bearer fresh"]


def test_stream_closes_the_401_response_before_retrying(monkeypatch):
    """Both attempts used to be entered on one ExitStack, so the rejected response (and
    its connection) stayed open for the whole download. It must be closed before the
    retry is opened."""
    from harumi.config import save_credentials

    _write_credentials(access_token="stale", refresh_token="refresh-1")
    events = []

    class Tracked(httpx.SyncByteStream):
        def __init__(self, label):
            self.label = label

        def __iter__(self):
            yield b"ok"

        def close(self):
            events.append(f"closed {self.label}")

    def handler(request: httpx.Request) -> httpx.Response:
        first = request.headers.get("authorization") == "Bearer stale"
        events.append("opened 401" if first else "opened 200")
        return httpx.Response(401 if first else 200, stream=Tracked("401" if first else "200"))

    def fake_refresh(config, refresh_token, transport=None):
        events.append("refreshed")
        save_credentials(access_token="fresh", refresh_token="refresh-2")
        return LoggedUser(access_token="fresh", refresh_token="refresh-2")

    api = ApiClient(_config(), transport=httpx.MockTransport(handler))
    monkeypatch.setattr("harumi.auth.refresh_session", fake_refresh)

    with api.stream("GET", "/x") as response:
        assert response.read() == b"ok"
        events.append("body read")

    assert events.index("closed 401") < events.index("refreshed") < events.index("opened 200")
    assert events.index("opened 200") < events.index("body read")


# ---------------------------------------------------------------------------
# Memories
# ---------------------------------------------------------------------------

_MEMORY_JSON = {
    "id": "mem-1",
    "scope": "project",
    "project_id": "proj-1",
    "content": "Use metric units",
    "source": "cli",
    "retrieval_mode": "on_demand",
    "created_at": "2026-01-01T00:00:00Z",
    "updated_at": "2026-01-01T00:00:00Z",
}


def test_client_list_memories_parses_array_and_forwards_filters():
    _write_credentials()

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "GET"
        assert request.url.path == "/api/projects/proj-1/memories"
        assert dict(request.url.params) == {"q": "units", "retrieval_mode": "always"}
        return httpx.Response(200, json={"memories": [_MEMORY_JSON]})

    client = Client(api_url="https://harumi-api.test/api", transport=httpx.MockTransport(handler))
    memories = client.list_memories("proj-1", query="units", retrieval_mode="always")

    assert [m.id for m in memories] == ["mem-1"]
    assert memories[0].scope == "project"


def test_client_update_memory_patches_only_given_fields():
    _write_credentials()

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "PATCH"
        assert request.url.path == "/api/projects/proj-1/memories/mem-1"
        assert json.loads(request.content) == {"content": "New text"}
        return httpx.Response(200, json={**_MEMORY_JSON, "content": "New text"})

    client = Client(api_url="https://harumi-api.test/api", transport=httpx.MockTransport(handler))
    memory = client.update_memory("proj-1", "mem-1", content="New text")

    assert memory.content == "New text"


# ---------------------------------------------------------------------------
# Skill library
# ---------------------------------------------------------------------------

_SKILL_JSON = {
    "slug": "vrp-modeling",
    "name": "VRP modeling",
    "description": "Routes.",
    "category": "modeling",
    "tags": ["vrp"],
    "version": 2,
}


def test_client_get_skill_library_returns_the_raw_skill_md_and_quotes_the_slug():
    _write_credentials()
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.url.raw_path.decode())
        return httpx.Response(200, json={**_SKILL_JSON, "content": "---\nname: x\n---\nbody\n"})

    client = Client(api_url="https://harumi-api.test/api", transport=httpx.MockTransport(handler))
    detail = client.get_skill_library("vrp-modeling")
    client.get_skill_library("a/b")

    assert detail.content.startswith("---")
    assert seen == ["/api/skill-library/vrp-modeling", "/api/skill-library/a%2Fb"]
