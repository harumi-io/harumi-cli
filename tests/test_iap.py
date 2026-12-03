"""The GCP dev hosts sit behind Google IAP: the CLI mints a per-host token with gcloud and sends it as
`Proxy-Authorization`, on api and git calls. Hosts outside IAP get nothing, and gcloud is never run for them."""

from __future__ import annotations

import json
import subprocess

import httpx
import pytest

from harumi import auth, iap
from harumi.client import ApiClient
from harumi.config import Config
from harumi.errors import NotAuthenticatedError


REAL_MINT = iap._mint  # conftest replaces it for every test; these tests need the real one


@pytest.fixture(autouse=True)
def fake_gcloud(monkeypatch):
    """Records the gcloud calls and answers like gcloud does: the account, then a token written to the output file."""
    calls = []

    def run(cmd, **kwargs):
        calls.append(cmd)
        if cmd[1:4] == ["config", "get-value", "account"]:
            return subprocess.CompletedProcess(cmd, 0, stdout="ana.maria@harumi.io\n", stderr="")
        claims = json.loads(open(cmd[-2]).read())
        open(cmd[-1], "w").write(f"jwt-for-{claims['aud']}")
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    monkeypatch.setattr(iap.shutil, "which", lambda name: "/usr/bin/gcloud")
    monkeypatch.setattr(iap.subprocess, "run", run)
    monkeypatch.setattr(iap, "_cache", {})
    monkeypatch.setattr(iap, "_mint", REAL_MINT)
    return calls


def test_a_dev_host_gets_a_token_signed_for_that_host_by_the_persons_service_account(fake_gcloud):
    assert iap.headers("https://api-gcp.dev.harumi.io/api") == {
        "Proxy-Authorization": "Bearer jwt-for-https://api-gcp.dev.harumi.io/*"
    }
    sign = fake_gcloud[-1]
    assert "--iam-account=harumi-iap-ana-maria@harumi-513717.iam.gserviceaccount.com" in sign


def test_a_host_outside_iap_gets_nothing_and_gcloud_is_not_run(fake_gcloud):
    for url in ("https://api-gcp.harumi.io/api", "https://git-gcp.harumi.io", "http://localhost:8000"):
        assert iap.headers(url) == {}
    assert fake_gcloud == []


def test_a_token_is_made_once_per_host_and_reused(fake_gcloud):
    iap.headers("https://api-gcp.dev.harumi.io/api")
    iap.headers("https://api-gcp.dev.harumi.io/api/projects")
    assert len(fake_gcloud) == 2  # the account, then one signature

    assert iap.headers("https://git-gcp.dev.harumi.io")["Proxy-Authorization"].endswith("https://git-gcp.dev.harumi.io/*")
    assert len(fake_gcloud) == 4


def test_an_expiring_token_is_made_again(fake_gcloud, monkeypatch):
    iap.headers("https://api-gcp.dev.harumi.io/api")
    now = iap.time.time()
    monkeypatch.setattr(iap.time, "time", lambda: now + iap._TOKEN_TTL - 10)
    iap.headers("https://api-gcp.dev.harumi.io/api")
    assert len(fake_gcloud) == 4


def test_without_a_gcloud_account_the_error_says_to_log_in(monkeypatch):
    monkeypatch.setattr(iap.subprocess, "run", lambda cmd, **kw: subprocess.CompletedProcess(cmd, 0, stdout="\n", stderr=""))
    with pytest.raises(iap.HarumiError, match="gcloud auth login"):
        iap.headers("https://api-gcp.dev.harumi.io/api")


def test_without_gcloud_the_error_says_what_to_install(monkeypatch):
    monkeypatch.setattr(iap.shutil, "which", lambda name: None)
    with pytest.raises(iap.HarumiError, match="gcloud"):
        iap.headers("https://api-gcp.dev.harumi.io/api")


def test_git_gets_the_header_through_the_environment_and_keeps_what_the_user_set():
    env = iap.git_env("https://git-gcp.dev.harumi.io/org/repo.git", {"GIT_CONFIG_COUNT": "1"})

    assert env == {
        "GIT_CONFIG_COUNT": "2",
        "GIT_CONFIG_KEY_1": "http.https://git-gcp.dev.harumi.io/.extraHeader",
        "GIT_CONFIG_VALUE_1": "Proxy-Authorization: Bearer jwt-for-https://git-gcp.dev.harumi.io/*",
    }
    assert iap.git_env("https://git-gcp.harumi.io/org/repo.git", {}) == {}


def test_api_requests_to_the_dev_api_carry_the_token_and_the_login(monkeypatch):
    seen = []

    def handler(request):
        seen.append(request.headers)
        return httpx.Response(200, json={})

    monkeypatch.setattr("harumi.auth.signing_session", lambda *a, **k: ("login-token", "refresh"))
    config = Config(api_url="https://api-gcp.dev.harumi.io/api", git_url="https://git-gcp.dev.harumi.io", platform_url="x")
    ApiClient(config, transport=httpx.MockTransport(handler)).request("GET", "/projects")

    assert seen[0]["Authorization"] == "Bearer login-token"
    assert seen[0]["Proxy-Authorization"] == "Bearer jwt-for-https://api-gcp.dev.harumi.io/*"


def test_api_requests_to_prod_have_no_iap_header():
    seen = []

    def handler(request):
        seen.append(request.headers)
        return httpx.Response(200, json={})

    config = Config(api_url="https://api-gcp.harumi.io/api", git_url="https://git-gcp.harumi.io", platform_url="x")
    ApiClient(config, transport=httpx.MockTransport(handler), token="tok").request("GET", "/projects")

    assert "Proxy-Authorization" not in seen[0]


def staging_config():
    return Config(api_url="https://api-gcp.dev.harumi.io/api", git_url="https://git-gcp.dev.harumi.io", platform_url="x")


IAP_401 = httpx.Response(401, headers={"x-goog-iap-generated-response": "true"}, text="Invalid IAP credentials: empty token")


def test_an_iap_rejection_is_not_read_as_an_expired_login_and_drops_the_cached_token(monkeypatch):
    paths = []

    def handler(request):
        paths.append(request.url.path)
        return IAP_401

    monkeypatch.setattr("harumi.auth.signing_session", lambda *a, **k: ("login-token", "refresh"))
    iap.headers("https://api-gcp.dev.harumi.io/api")
    assert "api-gcp.dev.harumi.io" in iap._cache

    with pytest.raises(iap.HarumiError, match="Google IAP refused") as caught:
        ApiClient(staging_config(), transport=httpx.MockTransport(handler)).request("GET", "/projects")

    assert not isinstance(caught.value, NotAuthenticatedError)
    assert paths == ["/api/projects"]  # no /users/refresh
    assert "api-gcp.dev.harumi.io" not in iap._cache


def test_an_iap_rejection_of_a_streamed_download_says_iap(monkeypatch):
    monkeypatch.setattr("harumi.auth.signing_session", lambda *a, **k: ("login-token", "refresh"))
    with pytest.raises(iap.HarumiError, match="Google IAP refused"):
        with ApiClient(staging_config(), transport=httpx.MockTransport(lambda r: IAP_401)).stream("GET", "/files/x"):
            pass


def test_an_iap_rejection_of_the_session_renewal_is_not_a_logout():
    with pytest.raises(iap.HarumiError, match="Google IAP refused") as caught:
        auth.refresh_session(staging_config(), "r", transport=httpx.MockTransport(lambda r: IAP_401))
    assert not isinstance(caught.value, NotAuthenticatedError)


def test_a_harumi_api_401_on_staging_still_renews_the_session(monkeypatch):
    renewed = []
    monkeypatch.setattr("harumi.auth.signing_session", lambda *a, **k: ("login-token", "refresh"))
    monkeypatch.setattr("harumi.auth.renew_session", lambda *a, **k: renewed.append(1) or "new")
    answers = iter([httpx.Response(401, json={"detail": "Invalid authentication credentials"}), httpx.Response(200, json={})])

    ApiClient(staging_config(), transport=httpx.MockTransport(lambda r: next(answers))).request("GET", "/projects")

    assert renewed == [1]


def test_gcloud_is_found_the_way_windows_names_it(monkeypatch):
    ran = []
    monkeypatch.setattr(iap.shutil, "which", lambda name: r"C:\SDK\bin\gcloud.cmd")
    monkeypatch.setattr(iap.subprocess, "run", lambda cmd, **kw: ran.append(cmd) or subprocess.CompletedProcess(cmd, 0, stdout="x", stderr=""))

    iap._gcloud("version")

    assert ran == [[r"C:\SDK\bin\gcloud.cmd", "version"]]
