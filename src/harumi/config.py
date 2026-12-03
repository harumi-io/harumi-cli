"""Configuration: base URL, credential/config file paths, org resolution.

Precedence for every setting: explicit constructor arg > environment
variable > ~/.harumi/config.json > hardcoded default.

Project binding (.harumi/config.json in the working directory) stores the
project_id, the environment and owning workspace (customer_id) of the project,
and Gitea repo metadata, written by `harumi new`/`harumi import`/
`harumi clone`/`harumi link`. It is searched from the cwd upward so it works
from subdirectories of the project.
"""

from __future__ import annotations

import contextlib
import contextvars
import errno
import json
import os
import shutil
import tempfile
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterator, Optional

from harumi.errors import CredentialsLockError

try:  # POSIX
    import fcntl
except ImportError:  # Windows
    fcntl = None  # type: ignore[assignment]
try:
    import msvcrt
except ImportError:  # POSIX
    msvcrt = None  # type: ignore[assignment]


@dataclass(frozen=True)
class Environment:
    """A named Harumi backend environment (its api + git endpoints)."""

    name: str
    api_url: str
    git_url: str
    # Where the Harumi web app lives for this environment — used to print
    # user-facing project links. Never print `git_url` directly to the user;
    # Gitea is an implementation detail, not something we surface.
    platform_url: str
    # Public status page (Gatus) for this environment, linked from network-error
    # hints and read by `harumi status`.
    status_url: str
    # Internal envs are behind Google IAP, and `harumi login` only offers the choice to
    # people with a Harumi email (see `is_internal_email`). This is UX only —
    # real access is gated by needing an account in that environment's Supabase
    # plus an IAP token (see `harumi.iap`).
    internal: bool = False
    description: str = ""


# Built-in environments. Auth always flows through harumi-api (/users/otp,
# /users/refresh), so an environment is fully defined by its api + git URLs;
# each harumi-api is wired to its own Supabase.
ENVIRONMENTS: dict[str, Environment] = {
    "production": Environment(
        name="production",
        api_url="https://api-gcp.harumi.io/api",
        git_url="https://git-gcp.harumi.io",
        platform_url="https://app-gcp.harumi.io",
        status_url="https://status-gcp.harumi.io",
        internal=False,
        description="Public production environment.",
    ),
    "staging": Environment(
        name="staging",
        api_url="https://api-gcp.dev.harumi.io/api",
        git_url="https://git-gcp.dev.harumi.io",
        platform_url="https://app-gcp.dev.harumi.io",
        status_url="https://status-gcp.dev.harumi.io",
        internal=True,
        description="Internal staging/dev environment (behind Google IAP).",
    ),
}
DEFAULT_ENVIRONMENT = "production"

# Staff sign in with a Harumi address; clients never see an environment choice.
# A convenience for whom to ask, not a security boundary.
INTERNAL_EMAIL_DOMAIN = "harumi.io"


def is_internal_email(email: str) -> bool:
    """Whether `email` is a Harumi staff address (exactly `@harumi.io`)."""
    local, at, domain = email.strip().rpartition("@")
    return bool(local) and bool(at) and domain.lower() == INTERNAL_EMAIL_DOMAIN

HARUMI_HOME = Path(os.environ.get("HARUMI_HOME", Path.home() / ".harumi"))
# Global (cross-environment) config: only stores the selected environment name.
CONFIG_PATH = HARUMI_HOME / "config.json"
# Legacy flat credential/config files (pre-environments). Kept for one-time
# migration into the per-environment layout below.
CREDENTIALS_PATH = HARUMI_HOME / "credentials.json"

# Name of the per-project binding file, searched upward from cwd.
PROJECT_CONFIG_NAME = ".harumi/config.json"

# Active environment for this process. Set by Config.load() (which every CLI
# command funnels through); credential/env-config helpers resolve against it.
# ponytail: process-global mutable state — fine for a single-shot CLI process,
# and it keeps credential helpers callable without threading env everywhere.
_ACTIVE_ENV: Optional[str] = None

# The environment one `Client` is working in, for the duration of one of its calls. The global above is "the
# last Config loaded", which is right for a CLI that runs one command and wrong for a library: a second `Client`
# for another environment replaced it, and the first then read (and refreshed) the second's login. A context
# variable is also per thread, so clients on different threads do not see each other's.
#
# `Config.load()` still sets the global, on purpose: the CLI is built on it and a Client built last is as good a
# "current environment" as any for code that asks outside a call. What a Client does never depends on it.
_ENV_SCOPE: contextvars.ContextVar[Optional[str]] = contextvars.ContextVar("harumi_environment_scope", default=None)


@contextlib.contextmanager
def environment_scope(name: str) -> Iterator[None]:
    """Resolve credentials and settings against `name` inside the block, whatever the process-wide
    active environment is. Nests, and restores on the way out even if the block raises."""
    token = _ENV_SCOPE.set(name)
    try:
        yield
    finally:
        _ENV_SCOPE.reset(token)


def _read_json(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    try:
        return json.loads(path.read_text())
    except (json.JSONDecodeError, OSError):
        return {}


def _write_json(path: Path, data: dict[str, Any]) -> None:
    """Write `data` to `path` so a reader (or a crash) never sees half a file.

    Writes to a temporary file in the same directory, then renames it over the
    target, which is atomic. `mkstemp` creates the file owner-only (0600) from the
    start, so the secrets inside are never readable by others, not even briefly.
    """
    # Write to what a symlink points at, so a credentials file kept in a dotfiles repo
    # and linked into ~/.harumi stays a link instead of being replaced by a copy.
    path = path.resolve() if path.is_symlink() else path
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(data, indent=2, default=str)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=path.name + ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "w") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise
    with contextlib.suppress(OSError):
        # Best-effort on platforms without POSIX permission bits (e.g. some Windows filesystems).
        path.chmod(0o600)


# One lock for the credentials file, shared by every harumi process on the machine.
# A refresh token can be used once, so two processes that refresh at the same moment
# would log each other out; this makes them take turns.
_lock_state = threading.local()
LOCK_TIMEOUT_SECONDS = 30.0


def _lock_file(path: Path):
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        return open(path, "a+b")
    except OSError:
        return None


def _try_lock(handle, timeout: float) -> bool:
    deadline = time.monotonic() + timeout
    while True:
        try:
            if fcntl is not None:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            elif msvcrt is not None:
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                return False
            return True
        except OSError as exc:
            if exc.errno not in (errno.EACCES, errno.EAGAIN, errno.EWOULDBLOCK, errno.EINTR):
                raise CredentialsLockError(
                    "Could not lock your Harumi login. Check that the credentials filesystem supports file locking."
                ) from exc
            if time.monotonic() >= deadline:
                return False
            time.sleep(0.02)


def _unlock(handle) -> None:
    with contextlib.suppress(OSError):
        if fcntl is not None:
            fcntl.flock(handle, fcntl.LOCK_UN)
        elif msvcrt is not None:
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)


@contextlib.contextmanager
def credentials_lock(timeout: float = LOCK_TIMEOUT_SECONDS) -> Iterator[None]:
    """Hold the credentials lock. Re-entrant within a thread.

    Never enter without the lock: another process could spend the same refresh
    token or overwrite the replacement. Fail instead of silently risking a logout.
    """
    depth = getattr(_lock_state, "depth", 0)
    if depth:
        _lock_state.depth = depth + 1
        try:
            yield
        finally:
            _lock_state.depth -= 1
        return

    handle = _lock_file(credentials_path().with_name("credentials.json.lock"))
    if handle is None:
        raise CredentialsLockError(
            "Could not lock your Harumi login. Check that the Harumi credentials directory is writable, then retry."
        )
    try:
        if fcntl is None and msvcrt is None:
            raise CredentialsLockError("Could not lock your Harumi login: file locking is not supported on this platform.")
        if not _try_lock(handle, timeout):
            raise CredentialsLockError(
                "Could not lock your Harumi login; another command may be using it. Wait a moment and retry."
            )
        _lock_state.depth = 1
        try:
            yield
        finally:
            _lock_state.depth = 0
            _unlock(handle)
    finally:
        handle.close()


def _find_project_config(start: Optional[Path] = None) -> Optional[Path]:
    """Walk upward from `start` (default: cwd) looking for .harumi/config.json."""
    current = (start or Path.cwd()).resolve()
    while True:
        candidate = current / PROJECT_CONFIG_NAME
        if candidate.exists():
            return candidate
        parent = current.parent
        if parent == current:
            return None
        current = parent


# ---------------------------------------------------------------------------
# Environments
# ---------------------------------------------------------------------------

def resolve_environment(explicit: Optional[str] = None) -> str:
    """Resolve the active environment name.

    Precedence: explicit arg > HARUMI_ENV env var > global config.json
    `environment` > DEFAULT_ENVIRONMENT. Raises ValueError on an unknown name.
    """
    name = (
        explicit
        or os.environ.get("HARUMI_ENV")
        or _read_json(CONFIG_PATH).get("environment")
        or DEFAULT_ENVIRONMENT
    )
    # `isinstance` first: a hand-edited non-string in config.json (a list is unhashable)
    # would otherwise raise a TypeError from the `in` test instead of this message.
    if not isinstance(name, str) or name not in ENVIRONMENTS:
        known = ", ".join(sorted(ENVIRONMENTS))
        raise ValueError(f"Unknown environment {name!r}. Known environments: {known}.")
    return name


# The API URL the most recent `Config.load` resolved, *with the environment it was resolved
# for* -- including a one-off `--api-url` flag, which never touches the environment or
# config.json. The unreachable-API hint reads it to tell a stock stack from a local one.
# Keyed to the environment so switching environments can't judge one env's URL against
# another's stock URL.
_RESOLVED_API_URL: Optional[tuple[str, str]] = None


def set_active_environment(name: str) -> None:
    global _ACTIVE_ENV
    _ACTIVE_ENV = name


def active_environment() -> str:
    return _ENV_SCOPE.get() or _ACTIVE_ENV or resolve_environment()


def active_platform_url(*, use_stored: bool = True) -> str:
    """Harumi web app URL for the active environment (honors the same
    HARUMI_PLATFORM_URL / env config.json override as Config.load).

    `use_stored=False` leaves the saved config.json out, as `Config.load(use_stored=False)` does."""
    name = active_environment()
    env_config = _read_json(env_config_path(name)) if use_stored else {}
    url = (
        os.environ.get("HARUMI_PLATFORM_URL")
        or _str_setting(env_config, "platform_url")
        or ENVIRONMENTS[name].platform_url
    )
    return url.rstrip("/")


def _str_setting(env_config: dict[str, Any], key: str) -> Optional[str]:
    """A string from an env config.json, or `None` for anything else -- a hand-edited
    `"status_url": 5` should fall back to the default, not crash the error path."""
    value = env_config.get(key)
    return value if isinstance(value, str) and value else None


def active_status_url() -> str:
    """Status page URL for the active environment (honors the same
    HARUMI_STATUS_URL / env config.json `status_url` override as
    `active_platform_url`)."""
    name = active_environment()
    env_config = _read_json(env_config_path(name))
    url = (
        os.environ.get("HARUMI_STATUS_URL")
        or _str_setting(env_config, "status_url")
        or ENVIRONMENTS[name].status_url
    )
    return url.rstrip("/")


def status_hint_url() -> Optional[str]:
    """The status page to point an unreachable-API error at, or `None`.

    The stock status page says nothing about a self-hosted or local stack, so when the API
    URL in use is not the environment's own (`--api-url`, HARUMI_API_URL, or `api_url` in
    config.json) the hint is only shown if a `status_url` override says where that stack's
    status lives.
    """
    name = active_environment()
    env_config = _read_json(env_config_path(name))
    resolved = _RESOLVED_API_URL[1] if _RESOLVED_API_URL and _RESOLVED_API_URL[0] == name else None
    api_in_use = resolved or os.environ.get("HARUMI_API_URL") or _str_setting(env_config, "api_url")
    api_is_stock = not api_in_use or api_in_use.rstrip("/") == ENVIRONMENTS[name].api_url.rstrip("/")
    status_override = os.environ.get("HARUMI_STATUS_URL") or _str_setting(env_config, "status_url")
    return active_status_url() if (api_is_stock or status_override) else None


def save_environment(name: str) -> None:
    """Persist the selected environment in the global config.json."""
    if name not in ENVIRONMENTS:
        known = ", ".join(sorted(ENVIRONMENTS))
        raise ValueError(f"Unknown environment {name!r}. Known environments: {known}.")
    global_config = _read_json(CONFIG_PATH)
    global_config["environment"] = name
    _write_json(CONFIG_PATH, global_config)


def _env_dir(name: Optional[str] = None) -> Path:
    return HARUMI_HOME / "environments" / (name or active_environment())


def credentials_path(name: Optional[str] = None) -> Path:
    return _env_dir(name) / "credentials.json"


def env_config_path(name: Optional[str] = None) -> Path:
    return _env_dir(name) / "config.json"


def _migrate_legacy_credentials(name: str) -> None:
    """One-time migration of the pre-environments flat files into `name`'s dir.

    Existing installs stored credentials at ~/.harumi/credentials.json and
    org_id/api_url in ~/.harumi/config.json, all pointed at production. Move
    them into the default environment so upgrading users stay logged in.
    """
    if name != DEFAULT_ENVIRONMENT:
        return
    new_creds = credentials_path(name)
    if new_creds.exists() or not CREDENTIALS_PATH.exists():
        return

    new_creds.parent.mkdir(parents=True, exist_ok=True)
    shutil.move(str(CREDENTIALS_PATH), str(new_creds))
    try:
        new_creds.chmod(0o600)
    except OSError:
        pass

    # Carry over any legacy org_id from the old global config into the env config.
    legacy_global = _read_json(CONFIG_PATH)
    legacy_org = legacy_global.get("org_id")
    if legacy_org:
        env_cfg = _read_json(env_config_path(name))
        env_cfg.setdefault("org_id", legacy_org)
        _write_json(env_config_path(name), env_cfg)
    # Drop stale keys from the global config; it only tracks `environment` now.
    for stale in ("org_id", "api_url", "git_url"):
        legacy_global.pop(stale, None)
    _write_json(CONFIG_PATH, legacy_global)


@dataclass
class RepoBinding:
    """Gitea repo metadata stored in the per-project .harumi/config.json."""

    owner: str
    name: str
    clone_url: str
    default_branch: str = "main"

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "RepoBinding":
        return cls(
            owner=d["owner"],
            name=d["name"],
            clone_url=d["clone_url"],
            default_branch=d.get("default_branch", "main"),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "owner": self.owner,
            "name": self.name,
            "clone_url": self.clone_url,
            "default_branch": self.default_branch,
        }


def _host(url: str) -> str:
    """The lowercased host of `url`, without credentials or port; "" if it has none."""
    from urllib.parse import urlsplit

    try:
        return (urlsplit(url).hostname or "").lower()
    except ValueError:
        return ""


def environment_for_git_url(url: str) -> Optional[str]:
    """The environment whose git host serves `url`, or `None` if no known one does.

    Checks each environment's saved `git_url` override first (a local or self-hosted stack),
    then the built-in hosts. Used to place a binding written before bindings recorded their
    environment: its clone URL still says which Gitea it came from."""
    host = _host(url)
    if not host:
        return None
    for name in ENVIRONMENTS:
        override = _str_setting(_read_json(env_config_path(name)), "git_url")
        if override and _host(override) == host:
            return name
    for name, env in ENVIRONMENTS.items():
        if _host(env.git_url) == host:
            return name
    return None


@dataclass
class ProjectBinding:
    """Contents of .harumi/config.json in the working directory.

    Besides the project and its repo, a binding records where the project lives, so the
    folder can say which environment and workspace a command is about:

    - `environment`: the Harumi environment the project is in (`production`, `staging`).
      A binding written by an older CLI has none; `effective_environment` falls back to
      the one its clone URL points at.
    - `customer_id`: the organization that owns the project, `None` for a personal one.
      Only meaningful when `workspace_known`: an older binding has no `customer_id` key at
      all, which is different from a personal project's `null`. `ensure_workspace` fills
      it in.
    """

    project_id: str
    repo: RepoBinding
    # Absolute path of the .harumi/config.json that was loaded.
    config_path: Path = field(default_factory=Path)
    environment: Optional[str] = None
    customer_id: Optional[str] = None
    workspace_known: bool = False

    @classmethod
    def load(cls, start: Optional[Path] = None) -> Optional["ProjectBinding"]:
        path = _find_project_config(start)
        if path is None:
            return None
        data = _read_json(path)
        if not data.get("project_id") or not data.get("repo"):
            return None
        try:
            customer_id = data.get("customer_id")
            environment = data.get("environment")
            return cls(
                project_id=data["project_id"],
                repo=RepoBinding.from_dict(data["repo"]),
                config_path=path,
                # A hand-edited value of the wrong type counts as not recorded, never as a crash.
                environment=environment if isinstance(environment, str) and environment in ENVIRONMENTS else None,
                customer_id=customer_id if isinstance(customer_id, str) and customer_id else None,
                workspace_known="customer_id" in data and (customer_id is None or isinstance(customer_id, str)),
            )
        except (KeyError, TypeError):
            return None

    @property
    def effective_environment(self) -> Optional[str]:
        """The recorded environment, else the one the clone URL's host belongs to, else `None`."""
        return self.environment or environment_for_git_url(self.repo.clone_url)

    @classmethod
    def write(
        cls,
        directory: Path,
        project_id: str,
        repo: RepoBinding,
        *,
        environment: Optional[str] = None,
        customer_id: Optional[str] = None,
        workspace_known: bool = False,
    ) -> "ProjectBinding":
        """Write the binding. `customer_id` is recorded only when `workspace_known` (a `None` then means personal).

        Keys this version does not know about are kept when the folder is re-bound to the same
        project, so a newer CLI's additions survive an older one re-linking; binding another
        project starts from a clean file."""
        path = directory / PROJECT_CONFIG_NAME
        existing = _read_json(path)
        data: dict[str, Any] = existing if existing.get("project_id") == project_id else {}
        data.update({"project_id": project_id, "repo": repo.to_dict()})
        if environment:
            data["environment"] = environment
        if workspace_known:
            data["customer_id"] = customer_id
        else:
            data.pop("customer_id", None)
        _write_json(path, data)
        return cls(
            project_id=project_id,
            repo=repo,
            config_path=path,
            environment=environment or None,
            customer_id=customer_id if workspace_known else None,
            workspace_known=workspace_known,
        )

    def ensure_workspace(self, fetch_customer_id: Callable[[str], Optional[str]]) -> "ProjectBinding":
        """Fill in the workspace (and environment) of a binding written before they were recorded.

        `fetch_customer_id(project_id)` asks the server who owns the project (`None` = personal)
        and may raise. Any failure (offline, no access, a read-only folder) leaves the file as it
        was and returns the binding unchanged: a binding that can't be completed still works the
        way it always did. A binding that already knows its workspace is returned without a call."""
        if self.workspace_known:
            return self
        try:
            customer_id = fetch_customer_id(self.project_id)
        except Exception:  # noqa: BLE001 - best effort by design; the caller carries on without it
            return self
        environment = self.effective_environment
        data = _read_json(self.config_path)
        if data.get("project_id") != self.project_id:
            return self  # the file changed under us (re-linked); don't write the old project's owner into it
        data["customer_id"] = customer_id
        if environment and not data.get("environment"):
            data["environment"] = environment
        try:
            _write_json(self.config_path, data)
        except OSError:
            pass  # still use what we learned for this command
        return ProjectBinding(
            project_id=self.project_id,
            repo=self.repo,
            config_path=self.config_path,
            environment=environment,
            customer_id=customer_id,
            workspace_known=True,
        )


@dataclass
class Config:
    """Resolved runtime configuration for the harumi client/CLI."""

    api_url: str
    git_url: str
    platform_url: str
    org_id: Optional[str] = None
    environment: str = DEFAULT_ENVIRONMENT

    @classmethod
    def load(
        cls,
        api_url: Optional[str] = None,
        git_url: Optional[str] = None,
        org_id: Optional[str] = None,
        environment: Optional[str] = None,
        *,
        use_stored: bool = True,
    ) -> "Config":
        """`use_stored=False` ignores what `harumi login` and `harumi org use` saved: no legacy credentials are moved
        into place and the stored `api_url`, `git_url` and `org_id` are not read, so only what the caller passed and
        the `HARUMI_*` variables decide the result. The library uses it when it is given a token, because the host a
        bearer token is sent to must be the caller's choice, not whatever an old `~/.harumi` holds."""
        env_name = resolve_environment(environment)
        set_active_environment(env_name)
        if use_stored:
            _migrate_legacy_credentials(env_name)

        env = ENVIRONMENTS[env_name]
        env_config = _read_json(env_config_path(env_name)) if use_stored else {}

        resolved_api_url = (
            api_url
            or os.environ.get("HARUMI_API_URL")
            or _str_setting(env_config, "api_url")
            or env.api_url
        )
        global _RESOLVED_API_URL
        _RESOLVED_API_URL = (env_name, resolved_api_url.rstrip("/"))
        resolved_git_url = (
            git_url
            or os.environ.get("HARUMI_GIT_URL")
            or _str_setting(env_config, "git_url")
            or env.git_url
        )
        resolved_org_id = (
            org_id
            or os.environ.get("HARUMI_ORG")
            or _str_setting(env_config, "org_id")
        )
        return cls(
            api_url=resolved_api_url.rstrip("/"),
            git_url=resolved_git_url.rstrip("/"),
            platform_url=active_platform_url(use_stored=use_stored),
            org_id=resolved_org_id,
            environment=env_name,
        )

    def save_org_id(self, org_id: str) -> None:
        """Persist the resolved org id (scoped to this environment) so future
        invocations don't need it."""
        path = env_config_path(self.environment)
        env_config = _read_json(path)
        env_config["org_id"] = org_id
        _write_json(path, env_config)
        self.org_id = org_id

    def clear_org_id(self) -> None:
        """Forget the saved organization, so requests go to the personal workspace."""
        path = env_config_path(self.environment)
        env_config = _read_json(path)
        if "org_id" in env_config:
            del env_config["org_id"]
            _write_json(path, env_config)
        self.org_id = None


def load_credentials() -> Optional[dict[str, Any]]:
    data = _read_json(credentials_path())
    return data or None


def save_credentials(
    access_token: str,
    refresh_token: str,
    git_token: Optional[str] = None,
    *,
    replace: bool = False,
    **extra: Any,
) -> None:
    """Store the session.

    By default only the session keys are updated and everything else in the file
    (the git token, its URL and username) is kept, so a token refresh does not
    log the user out of git. A fresh login passes `replace=True` so nothing from
    a previous account survives.
    """
    with credentials_lock():
        data: dict[str, Any] = {} if replace else _read_json(credentials_path())
        data.update({"access_token": access_token, "refresh_token": refresh_token, **extra})
        if git_token is not None:
            data["git_token"] = git_token
        _write_json(credentials_path(), data)


def save_git_token(git_token: str, git_url: Optional[str] = None, username: Optional[str] = None) -> None:
    """Persist a Gitea personal access token (and its git_url/username) for the
    current user, scoped to the active environment.

    `username` is the real Gitea account name (e.g. `u-<user_id>`) — the git
    credential username. Callers must never substitute the Harumi account
    email here: emails contain `@`, which breaks unescaped basic-auth URLs
    (`https://user:token@host/...`) by introducing a second `@`.
    """
    with credentials_lock():
        path = credentials_path()
        creds = _read_json(path)
        creds["git_token"] = git_token
        if git_url:
            creds["git_url"] = git_url
        if username:
            creds["git_username"] = username
        _write_json(path, creds)


def load_git_token() -> Optional[str]:
    creds = _read_json(credentials_path())
    return creds.get("git_token") or None


def load_git_username() -> Optional[str]:
    """Return the persisted Gitea username, or None if not yet provisioned
    (e.g. a token saved by a CLI version predating this field)."""
    creds = _read_json(credentials_path())
    return creds.get("git_username") or None


def clear_credentials() -> None:
    path = credentials_path()
    if path.exists():
        path.unlink()
