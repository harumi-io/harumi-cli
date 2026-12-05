"""Google IAP access for the GCP dev environment (`*-gcp.dev.harumi.io`).

IAP sits in front of every dev host, so each request needs an IAP token, sent as `Proxy-Authorization: Bearer <token>`
(the `Authorization` header stays Harumi's own login). A token is good for one host and one hour, and is signed by the
person's own IAP service account through `gcloud`, the same way `harumi-infra-gcp/scripts/iap-token.sh` does it.
Hosts outside IAP get nothing.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import tempfile
import time
from pathlib import Path
from urllib.parse import urlsplit

import httpx

from harumi.errors import HarumiError

IAP_HOST_SUFFIX = "-gcp.dev.harumi.io"
_SA_PROJECT = "harumi-513717"
_TOKEN_TTL = 3600
# A token handed out within this many seconds of expiring is minted again.
_RENEW_SKEW = 300

_cache: dict[str, tuple[str, float]] = {}


def _gcloud(*args: str) -> str:
    # `which` follows PATHEXT: on Windows the Cloud SDK is gcloud.cmd, which a bare "gcloud" does not find.
    exe = shutil.which("gcloud")
    if exe is None:
        raise HarumiError("The staging environment sits behind Google IAP, which needs `gcloud`. Install it and run `gcloud auth login`.")
    try:
        result = subprocess.run([exe, *args], capture_output=True, text=True, check=True)
    except subprocess.CalledProcessError as exc:
        raise HarumiError(
            "Could not get an IAP token from gcloud. Check `gcloud auth login` and that you have an IAP service "
            f"account (harumi-infra-gcp stacks/identity).\n{exc.stderr.strip()}"
        )
    return result.stdout.strip()


def _mint(host: str) -> str:
    account = _gcloud("config", "get-value", "account")
    if not account:
        raise HarumiError("No gcloud account is signed in, and the staging environment needs one for Google IAP. Run `gcloud auth login`.")
    sa = f"harumi-iap-{account.partition('@')[0].replace('.', '-')}@{_SA_PROJECT}.iam.gserviceaccount.com"
    now = int(time.time())
    claims = {"iss": sa, "sub": sa, "aud": f"https://{host}/*", "iat": now, "exp": now + _TOKEN_TTL}
    with tempfile.TemporaryDirectory() as tmp:
        claims_file, token_file = Path(tmp, "claims.json"), Path(tmp, "token")
        claims_file.write_text(json.dumps(claims))
        _gcloud("iam", "service-accounts", "sign-jwt", f"--iam-account={sa}", str(claims_file), str(token_file))
        return token_file.read_text().strip()


def token_for(url: str) -> str | None:
    """The IAP token for the host of `url`, or `None` if that host is not behind IAP."""
    host = _host(url)
    if not host.endswith(IAP_HOST_SUFFIX):
        return None
    cached = _cache.get(host)
    if cached and cached[1] - time.time() > _RENEW_SKEW:
        return cached[0]
    token = _mint(host)
    _cache[host] = (token, time.time() + _TOKEN_TTL)
    return token


def _host(url: str) -> str:
    return (urlsplit(url).hostname or "").lower()


def raise_if_refused(url: str, response: httpx.Response) -> None:
    """Raise if IAP itself turned the request away, so the caller does not read it as harumi-api's answer.

    IAP's own replies carry `x-goog-iap-generated-response`; harumi-api's never do. Without this a rejected token
    (wrong audience, bad signature, clock skew) is a 401 like an expired Harumi login, and the CLI would renew a
    session that was never the problem. The cached token is dropped so the next command mints a fresh one."""
    if response.status_code not in (401, 403) or not response.headers.get("x-goog-iap-generated-response"):
        return
    _cache.pop(_host(url), None)
    raise HarumiError(
        f"Google IAP refused the request (HTTP {response.status_code}). "
        "Check `gcloud auth login` and that you have an IAP service account."
    )


def headers(url: str) -> dict[str, str]:
    """The request headers IAP needs for `url`: empty for a host that is not behind it."""
    token = token_for(url)
    return {"Proxy-Authorization": f"Bearer {token}"} if token else {}


def git_env(url: str, environ: dict[str, str]) -> dict[str, str]:
    """Environment variables that make git send the IAP header to `url`'s host.

    Passed as `GIT_CONFIG_*` rather than `-c`, so the token is in neither the command line nor a `GitError` message.
    `environ` is the environment git will run in: an entry the user already set in `GIT_CONFIG_COUNT` is kept."""
    token = token_for(url)
    if not token:
        return {}
    parts = urlsplit(url)
    count = int(environ.get("GIT_CONFIG_COUNT") or 0)
    return {
        "GIT_CONFIG_COUNT": str(count + 1),
        f"GIT_CONFIG_KEY_{count}": f"http.{parts.scheme}://{parts.hostname}/.extraHeader",
        f"GIT_CONFIG_VALUE_{count}": f"Proxy-Authorization: Bearer {token}",
    }
