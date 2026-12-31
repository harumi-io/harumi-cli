"""`harumi` command-line interface.

    harumi login [--signup]
    harumi logout
    harumi whoami
    harumi status
    harumi whats-new [--all]
    harumi profile set
    harumi specs
    harumi examples
    harumi start
    harumi new <NAME> [--example <slug>] [--personal] [--customer-id <id>] [--dir <path>] [--no-clone]
    harumi import [path] [--from-git <url>] [--project-name <name>]
    harumi clone <PROJECT_ID> [--dir <path>]
    harumi link --project <id> [--api-url <url>] [--git-url <url>]
    harumi run [--branch <b> | --tag <t>] [--commit <sha>] [--command <c>] [--kernel <k>] [--watch]
    harumi runs list|get|cancel|download [--project <id>]
    harumi tags list|set|rm [--project <id>]
    harumi compare <run-id>... [--json] [--project <id>]
    harumi check [--ref <ref>] [--project <id>]
    harumi agent-skills install
    harumi skills library|add
    harumi projects list|get|rename|rm
    harumi files ls|put|get|rm [--project <id>]
    harumi dashboard widgets|validate [--project <id>]
    harumi share list|get|add|update|rm|rotate [--project <id>]
    harumi datasources list|get|add|update|rm|test|query [--project <id>]
    harumi schedules list|get|add|update|rm [--project <id>]
    harumi secrets list|set|rm [--project <id>]
    harumi memories list|add|edit|rm [--project <id>]
    harumi issues list|view|create|edit|move|close|reopen|comment [--project <id>]
    harumi org list|create|rename|use|rm|members|roles|invite|role|rm-member|leave
    harumi org invitations [accept|decline]

Names removed in 1.0.0 (`push`, `repo`, `outputs`, `projects create`, `config
set-org`, `skill`, `profile show`, `... remove`/`delete`,
`share set-password`/`rm-password`, `run --output-dir`) answer with what to use
instead, and so do `blueprints` and `new --blueprint` (removed in 1.1.0, now `examples` and `--example`).

Onboarding — three journeys, three commands
---------------------------------------------
Every project starts one of three ways, and each has its own verb:

* Nothing yet: `harumi new <NAME>` creates the project, then clones its
  freshly-provisioned (and scaffold-seeded) repo into a local directory.
* An existing local folder of code: `harumi import [PATH]` creates a project
  and force-pushes the folder's contents as its first commit.
* A project that already exists in Harumi (created via the web app, or by a
  teammate): `harumi clone <PROJECT_ID>` fetches its repo into a local
  directory.

`harumi start` asks which of the three applies and dispatches to it — the
one entry point to point a confused user at. `harumi link` is the narrower
primitive underneath `clone`: it binds the *current* directory to a project
without cloning, for the rare case where the code is already checked out
by hand.

Git-ref execution model
-----------------------
Every run goes through the project's Harumi Git (Gitea) repo.  If the
working tree is dirty or has unpushed commits, the CLI auto-pushes a
throwaway scratch branch so the run still executes without forcing the
user to commit manually.

Requires a working directory produced by `harumi new`/`harumi import`/
`harumi clone` (or `harumi link`, if the checkout already exists).

Repo files
----------
There is no `harumi repo` any more: a project's repo is an ordinary git repo,
and `harumi clone` sets up a remote named `harumi` that git signs in to through
`harumi git-credential`, with no token in the URL. Read it with `ls`/`cat`/`git show`, change it by editing files and
`git commit && git push harumi <branch>`. `harumi check` (server-side
readiness) and `harumi skills add` (library presets) are the repo-adjacent
commands that do something git can't.

Project files
-------------
`harumi files` manages a project's non-git file storage — distinct from
the git repo (git-tracked, lands in a commit): uploads land in a shared
bucket under the project's own prefix and appear at `inputs/` inside every
run's sandbox. `files put` refuses an upload that would push the project
past the same per-project file-count/total-size cap the run-time sync
enforces, so a bad upload fails at upload time instead of bricking every
run afterward.

Datasources
-----------
`harumi datasources` manages project-scoped database connections.
Credentials are only ever prompted interactively (hidden input) — never
accepted as a flag — and are stored server-side in AWS SSM. `datasources
query` runs a SELECT/WITH-only, row-capped proxy query so users can validate
SQL before wiring it into solver code.
A datasource reachable only through the mTLS proxy needs `--use-proxy` plus
its whole set: `--proxy-host`, `--proxy-port` and the three
`--proxy-tls-*` PEM paths. Those take file paths rather than inline values so
a certificate never lands in shell history; the CLI reads them and the API
stores them alongside the password in SSM. `datasources update` can rotate
any one of them on its own.

Dashboards & widgets
---------------------
A project renders one dashboard per repo-committed spec — every
`dashboard/*.toml` plus the legacy root `dashboard.toml` — each bound by
dot-path keys to `output/output.json` (the file a run writes), and each an
entry in the platform's dashboard picker.
`harumi dashboard widgets` prints the current widget-type reference;
`harumi dashboard validate` checks every spec against that contract
and, given a run's output, flags dot-paths that won't resolve — the
platform silently drops a bad widget instead of erroring, so validating
before committing is the only way to catch a typo up front.

Sharing
-------
`harumi share` manages a project's public, unauthenticated dashboard links —
a project can have several, each independently revocable and optionally
password-protected. Every permission (assistant, run history, run control,
inputs/outputs) defaults to off on `add`, so creating a link never silently
grants more than a bare read-only, latest-run-only dashboard view.
`run-control` capabilities additionally require the viewer to be signed in.
`rotate`/`update --password` invalidate previously issued viewer sessions for
that link only.

Schedules
---------
`harumi schedules` manages project-scoped cron schedules for git-ref runs.
Cron is a raw 5-field expression interpreted in UTC; there is no
pause/enable flag — delete the schedule to stop it firing.

Secrets
-------
`harumi secrets` manages project-scoped environment variables, stored as
SSM SecureStrings and injected into kernels/apps. There is no update
endpoint — `secrets set` on an existing name overwrites it.

Creating projects
-----------------
`harumi new <NAME> --no-clone` calls `POST /projects`, which provisions the
project's Gitea repo server-side, with no local filesystem side effects — it
does not bind or clone anything. Plain `harumi new` is the same call followed
by a clone-and-bind.
"""

from __future__ import annotations

import base64
import contextlib
import difflib
import errno
import functools
import inspect
import json
import mimetypes
import os
import posixpath
import re
import shlex
import subprocess
import sys
import webbrowser
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, NoReturn, Optional
from urllib.parse import urlencode

import httpx
import pydantic
import typer
from rich.console import Console
from rich.markup import escape
from rich.table import Table
from rich.text import Text

from harumi import __version__, auth, iap, interactive, json_out, models, quickstart, update
from harumi import hooks as hooks_mod
from harumi import skills as skills_mod
from harumi.client import Client, upload_is_staged
from harumi.file_sync_cap import (
    MAX_PROJECT_SYNC_FILES,
    MAX_PROJECT_SYNC_TOTAL_BYTES,
    check_project_sync_cap,
)
from harumi.config import (
    DEFAULT_ENVIRONMENT,
    ENVIRONMENTS,
    Config,
    ProjectBinding,
    active_environment,
    active_platform_url,
    active_status_url,
    environment_scope,
    is_internal_email,
    load_credentials,
    load_git_token,
    load_git_username,
    resolve_environment,
    save_environment,
    save_git_token,
    status_hint_url,
)
from harumi.dashboard import (
    DashboardSchemaError,
    DASHBOARD_DIR,
    DEPRECATED_LABEL,
    deprecation_warnings,
    DashboardTomlError,
    ROOT_DASHBOARD_PATH,
    local_dashboard_paths,
    pick_dashboard_paths,
    validate_dashboard_toml,
    widget_schemas,
)
from harumi.execution import WatchLostError
from harumi.errors import (
    ApiError,
    ApiUnreachableError,
    CredentialsLockError,
    HarumiError,
    NotAuthenticatedError,
    SessionRefreshError,
    UnexpectedReplyError,
)
from harumi.git import (
    LARGE_FILE_BYTES,
    GitError,
    ImportPlan,
    NotAHarumiRepoError,
    clone_repo,
    current_branch,
    delete_remote_scratch,
    ensure_remote,
    has_unpushed_commits,
    import_excludes,
    is_dirty,
    plan_import,
    push_folder,
    push_scratch,
    repo_root,
)
from harumi.models import ApiKeyInfo, LoggedUser, ProjectFile, ProjectShareLink

# Words people reach for that this CLI spells differently. Renaming `files ls`, `org create`, `memories edit`
# and `secrets set` to one scheme would need a deprecation window each, so a wrong guess is answered instead:
# with the command that exists. A hint, never an alias: `org add` could mean a new organization or a new
# person, and guessing which would run the wrong one.
_VERB_FAMILIES = (
    {"add", "create", "new", "put", "insert", "upload", "install", "set"},  # make something
    {"update", "edit", "set", "change", "modify", "rename", "patch"},  # change it
    {"rm", "delete", "remove", "del", "destroy", "drop", "erase", "unset"},  # get rid of it
    {"get", "show", "view", "info", "describe", "read", "cat", "open"},  # look at one
    {"list", "ls", "all", "dir"},  # look at all of them
    {"cancel", "stop", "abort", "kill", "halt"},  # stop a run
    {"download", "pull", "fetch", "export", "save", "get"},  # take a copy
)
# (group, word) -> what to suggest instead; a value starting with "-" is a flag of the group itself.
_VERB_OVERRIDES = {
    ("org", "add"): ("create", "invite"),
    ("skills", "list"): ("library",),
    ("skills", "ls"): ("library",),
    ("harumi", "version"): ("--version",),
}


def _no_such_command_message(group, word: str, message: str) -> str:
    """The error for an unknown command, saying what to type instead and what exists."""
    visible = [name for name, command in group.commands.items() if not getattr(command, "hidden", False)]
    suggestions = list(_VERB_OVERRIDES.get((group.name, word), ()))
    if not suggestions:
        families = [f for f in _VERB_FAMILIES if word in f]
        suggestions = [name for name in visible if name != word and any(name in f for f in families)]
    base = message.split(" Did you mean")[0].rstrip(".") + "."
    if not suggestions:
        # A near-miss in spelling. Typer 0.16 has no such suggestion at all and later versions add one, so it is
        # made here, the same way, for every version `pyproject.toml` allows.
        suggestions = difflib.get_close_matches(word, visible, n=3, cutoff=0.75)  # the default 0.6 pads with weak guesses
    if suggestions:
        quoted = " or ".join(f"'{name}'" for name in suggestions)
        if suggestions[0].startswith("-"):
            return f"{base} Try 'harumi {suggestions[0]}'."
        base += f" Did you mean {quoted}?"
    if group.name == "harumi":
        return base + " Run 'harumi --help' to see the commands."
    return base + f" Commands: {', '.join(visible)}."


def _removed_message(ctx, args: list[str]):
    """"`harumi push` was removed in 1.0.0. Use: harumi import" for a name in `_RETIRED`, else None.

    The longest match wins (`repo ls` before `repo`, `projects create Demo` is looked up as `projects create`).
    """
    parents = []
    while ctx.parent is not None:  # the program name differs (pytest, python -m); the groups do not
        parents.insert(0, ctx.info_name)
        ctx = ctx.parent
    for count in range(len(args), 0, -1):
        key = " ".join(["harumi", *parents, *args[:count]])
        if key in _RETIRED:
            return f"`{key}` was removed in {_removal_version(key)}. Use: {_RETIRED[key]}"
    return None


class _Group(typer.core.TyperGroup):
    """Typer's group, plus: wrong-verb hints, and commands listed in the order of their help panels."""

    def resolve_command(self, ctx, args):  # type: ignore[no-untyped-def]
        try:
            return super().resolve_command(ctx, args)
        except Exception as exc:
            message = getattr(exc, "message", None)
            if not args or not isinstance(message, str) or not message.startswith("No such command"):
                raise
            # A name that used to exist is answered with where it went, before any guess at a spelling.
            exc.message = _removed_message(ctx, args) or _no_such_command_message(self, args[0], message)  # type: ignore[attr-defined]
            raise

    def list_commands(self, ctx):  # type: ignore[no-untyped-def]
        """The root lists its commands in the order of `_PANELS`; a sub-group keeps the order it was written in."""
        names = super().list_commands(ctx)
        if self.name != "harumi":
            return names
        position = {name: (p, i) for p, (_, members) in enumerate(_PANELS.items()) for i, name in enumerate(members)}
        return sorted(names, key=lambda n: position.get(n, (len(_PANELS), 0)))


def _typer(**kwargs: Any) -> typer.Typer:
    """A Typer app whose groups answer a wrong verb (see `_Group`).

    `-h` is set once, on the root app: click hands a context's `help_option_names` down to every group and
    command beneath it (checked on typer 0.16, 0.23 and 0.27), so no group repeats it.
    """
    return typer.Typer(cls=_Group, **kwargs)


app = _typer(
    name="harumi",
    help="Run local optimization code on Harumi's infrastructure via Harumi Git.",
    # Bare `harumi` is the quick start (see `_quickstart`), not a help dump.
    no_args_is_help=False,
    invoke_without_command=True,
    # typer 0.16 to 0.21 print every local variable of the failing frame in a crash traceback, and these
    # hold session and git tokens. Newer typer stops by default; this keeps the old ones from doing it.
    pretty_exceptions_show_locals=False,
    # -h is the first thing most people try; no command uses it for anything else (a test keeps it that way).
    context_settings={"help_option_names": ["-h", "--help"]},
)
console = Console()
err_console = Console(stderr=True)

# figlet "ansi_shadow" with a 2-column gap inserted between each letter for
# readability, generated once and pasted in rather than taking a pyfiglet
# runtime dependency for six letters that never change.
_BANNER = r"""
██╗  ██╗   █████╗   ██████╗   ██╗   ██╗  ███╗   ███╗  ██╗
██║  ██║  ██╔══██╗  ██╔══██╗  ██║   ██║  ████╗ ████║  ██║
███████║  ███████║  ██████╔╝  ██║   ██║  ██╔████╔██║  ██║
██╔══██║  ██╔══██║  ██╔══██╗  ██║   ██║  ██║╚██╔╝██║  ██║
██║  ██║  ██║  ██║  ██║  ██║  ╚██████╔╝  ██║ ╚═╝ ██║  ██║
╚═╝  ╚═╝  ╚═╝  ╚═╝  ╚═╝  ╚═╝   ╚═════╝   ╚═╝     ╚═╝  ╚═╝
""".strip("\n")


def _print_banner_if_bare_entrypoint() -> None:
    """Show the banner only for the two purely-decorative invocations: bare
    `harumi` and `harumi --help`.

    Deliberately excludes `--version`: `.agents/skills/harumi-cli-setup/
    SKILL.md` documents `harumi --version` as printing *exactly* `harumi
    <x.y.z>` and uses that exact shape both to verify a fresh install and to
    disambiguate the real CLI from an unrelated same-named `harumi` shadowing
    it on PATH. Prepending ASCII art would silently break that machine-parsed
    contract (and anything scripted against it) for no benefit — the banner
    is decoration for a human looking at help text, not something `--version`
    callers expect.

    Also deliberately narrow the other way: `harumi <command> --help` (e.g.
    `harumi login --help`) does NOT match, so the banner decorates the entry
    point once rather than prepending itself to every command's help text.
    Shown only when stdout is a terminal (`_stdout_is_terminal`): piped or logged
    output stays free of decoration.

    Checked against raw argv in `main()` (the actual process entry point)
    rather than as a Typer/Click callback, so it can't interfere with
    Click's own eager `--help` handling — and `tests/test_cli.py` invokes
    `app()` directly via `CliRunner`, never `main()`, so this never touches
    test output.
    """
    if sys.argv[1:] in ([], ["--help"]) and _stdout_is_terminal():
        console.print(f"[bold magenta]{_BANNER}[/bold magenta]")
        _print_skill_install_hint()


def _stdout_is_terminal() -> bool:
    """Whether output goes to a person's terminal. Art and nudges are for them;
    `harumi --help | less`, a log file or a coding agent reading stdout get the
    plain text only."""
    try:
        return sys.stdout.isatty()
    except (AttributeError, ValueError):
        return False


def _print_skill_install_hint() -> None:
    """Nudge toward `harumi agent-skills install` when a coding agent detected on
    this machine (Cursor/Claude Code/Codex) doesn't have the skill yet.

    `pip`/`pipx`/`uv` have no post-install hook to seed the skill
    automatically as part of the install itself, so the next bare `harumi`
    invocation is the closest automatic moment to catch a human who
    installed the CLI without an agent driving `harumi-cli-setup` for them.
    Only ever prints a recommendation — never writes skill files unprompted,
    matching `harumi agent-skills install`'s existing consent-based behavior.

    ponytail: catches bare `Exception`, not a specific type. This probes
    `~/.cursor`, `~/.claude`, `~/.codex` (via `agents_missing_skill()`) on
    every bare invocation now, instead of only inside the opt-in `skill
    install` command — a purely decorative nudge must never turn a
    filesystem hiccup (odd container, permission error, symlink loop) into a
    crash of the CLI's most common entry point. Ceiling: a real bug in the
    probing logic would be silently swallowed here too. Upgrade path: narrow
    to `OSError` once `agents_missing_skill()` is proven to raise nothing
    else in practice.
    """
    try:
        missing = skills_mod.agents_missing_skill()
    except Exception:
        return
    if not missing:
        return
    names = ", ".join(a.label for a in missing)
    console.print(
        f"\n[dim]Using {names}? Run [/dim][bold]harumi agent-skills install[/bold]"
        "[dim] to teach it this CLI.[/dim]"
    )


def _version_callback(value: bool) -> None:
    if value:
        console.print(f"harumi {__version__}")
        raise typer.Exit()


def _env_callback(value: Optional[str]) -> None:
    """Set the active environment for this invocation.

    Sets HARUMI_ENV so every Config.load() in this process resolves it — the
    single chokepoint every command funnels through.
    """
    if value is None:
        return
    try:
        resolve_environment(value)  # validate name
    except ValueError as exc:
        err_console.print(f"[bold red]Error:[/bold red] {exc}")
        raise typer.Exit(code=1)
    os.environ["HARUMI_ENV"] = value


@app.callback()
def _main(
    ctx: typer.Context,
    version: Optional[bool] = typer.Option(
        None,
        "--version",
        "-v",
        callback=_version_callback,
        is_eager=True,
        help="Show the harumi CLI version and exit.",
    ),
    env: Optional[str] = typer.Option(
        None,
        "--env",
        callback=_env_callback,
        is_eager=True,
        # Staff-only (staging is internal), so it stays out of everyone else's help.
        hidden=True,
        help="Backend environment to target for this one command (production or staging). "
        "`harumi login` is how staff pick their default.",
    ),
) -> None:
    if ctx.invoked_subcommand is None:
        _quickstart()


@app.command(
    "help",
    hidden=True,
    context_settings={"allow_extra_args": True, "ignore_unknown_options": True},
)
def help_command(ctx: typer.Context) -> None:
    """`harumi help` is `harumi --help`; `harumi help run` is `harumi run --help`."""
    _run_cli([*ctx.args, "--help"])


@app.command(
    "git-credential",
    hidden=True,
    context_settings={"allow_extra_args": True, "ignore_unknown_options": True},
)
def git_credential(action: str = typer.Argument(..., help="get, store or erase (git's credential-helper protocol).")) -> None:
    """Git's credential helper for Harumi's git server. Run by git, not by people (see harumi/git_credential.py)."""
    from harumi import git_credential as helper

    helper.respond(action, sys.stdin, sys.stdout)


def _run_cli(argv: list[str]) -> None:
    """Run another harumi command as if the user had typed it, then exit.

    Used by the quick start so a menu choice behaves exactly like the typed
    command: same prompts, same error handling, same exit code.
    """
    from typer.main import get_command

    get_command(app).main(args=argv, prog_name="harumi")


def _quickstart_state() -> quickstart.State:
    creds = load_credentials()
    binding = ProjectBinding.load()
    return quickstart.State(
        logged_in=bool(creds and creds.get("access_token")),
        environment=active_environment(),
        email=(creds or {}).get("email"),
        project_id=binding.project_id if binding else None,
    )


def _quickstart(*, show_status: bool = True) -> None:
    """Bare `harumi`: say where the user stands and offer the next step.

    A terminal gets an arrow-key menu; anything else (pipe, CI, a coding agent)
    gets the same content as plain text and the command exits 0 — it must never
    sit waiting for a key press nobody can send.
    """
    state = _quickstart_state()

    if not interactive.is_interactive():
        for line in quickstart.plain_text(state):
            console.print(line, soft_wrap=True)
        return

    # Right after login the screen already says who is logged in and where.
    console.print(f"\n{quickstart.status_line(state)}\n" if show_status else "")
    options = [
        interactive.Option(a.label, a.key, hint=a.command) for a in quickstart.actions_for(state)
    ]
    options += [
        interactive.Option("Show all commands", quickstart.HELP, hint="harumi --help"),
        interactive.Option("Quit", quickstart.QUIT),
    ]
    choice = interactive.select("What would you like to do?", options)

    if choice in (None, quickstart.QUIT):
        return
    if choice == quickstart.HELP:
        _run_cli(["--help"])
    elif choice == quickstart.LOGIN:
        _run_cli(["login"])
    elif choice == quickstart.SIGNUP:
        _run_cli(["login", "--signup"])
    elif choice == quickstart.NEW:
        _run_cli(["new", typer.prompt("Project name")])
    elif choice == quickstart.IMPORT:
        _run_cli(["import"])
    elif choice == quickstart.CLONE:
        _run_cli(["clone"])
    elif choice == quickstart.RUN:
        _run_cli(["run", "--watch"])
    elif choice == quickstart.CHECK:
        _run_cli(["check"])
    elif choice == quickstart.RUNS:
        _run_cli(["runs", "list"])


def _get_client(
    api_url: Optional[str] = None,
    git_url: Optional[str] = None,
    org: Optional[str] = None,
) -> Client:
    client = Client(api_url=api_url, git_url=git_url, org_id=org)
    if not auth.has_session():
        # Before the command prints "Creating project..." or similar and then
        # fails halfway: nothing here can work without a login.
        raise NotAuthenticatedError(environment=client.config.environment)
    return client


def _fail(message: str) -> None:
    err_console.print(f"[bold red]Error:[/bold red] {message}")
    raise typer.Exit(code=1)


# The release that takes the deprecated names out. The 0.11 changelog promised 0.12.0 and every 0.11 warning says so; it
# shipped as 1.0.0, which is later than promised, never earlier.
_REMOVAL_VERSION = "1.0.0"

# Names deprecated later than 0.11 go at a later release: a name cannot be deprecated and removed in the same
# release, since nobody would see the warning first. Only the exceptions are listed; everything else in `_RETIRED`
# goes at `_REMOVAL_VERSION`.
_REMOVED_IN: dict[str, str] = {
    "harumi blueprints": "1.1.0",  # renamed to `examples` in 1.0.0, deprecated there, removed here
    "harumi new --blueprint": "1.1.0",  # renamed to `--example` in 1.0.0, deprecated there, removed here
}


def _removal_version(key: str) -> str:
    """The release that removes `key`."""
    return _REMOVED_IN.get(key, _REMOVAL_VERSION)

# Every name that has gone, or is going away -> what to use instead. A removed command is deleted, and its entry stays
# here: `_Group.resolve_command` answers a script that still calls it with "was removed in X. Use: ...". A name that
# still works is registered with `_deprecated`, which adds its entry and prints the same text as a warning. Nothing is
# deprecated-but-working right now; the next deprecation starts the same way: register with `_deprecated`, name the
# release that removes it in `_REMOVED_IN`.
_RETIRED: dict[str, str] = {
    # Whole groups: a bare `harumi repo` gets one answer, not twelve.
    "harumi repo": "git in your clone (`harumi clone` sets up a `harumi` git remote that signs in for you)",
    "harumi skill": "harumi agent-skills install",
    "harumi config": "harumi org use <ORG_ID>",
    # An option, not a command: removed in 1.0.0, it now fails and says what to use (see `run`).
    "harumi run --output-dir": "harumi runs download [RUN_ID] -o DIR",
    # Top level.
    "harumi push": "harumi import",
    "harumi outputs": "harumi runs list / harumi runs download [RUN_ID] -o DIR",
    # `projects`, `profile`, `config`, `skill`.
    "harumi projects create": "harumi new <NAME> --no-clone",
    "harumi projects delete": "harumi projects rm",
    "harumi profile show": "harumi whoami",
    "harumi config set-org": "harumi org use <ORG_ID>",
    "harumi skill path": "harumi agent-skills install --dry-run",
    "harumi skill install": "harumi agent-skills install",
    # `repo`: git does these now.
    "harumi repo ls": "git ls-files (another branch: git fetch harumi && git ls-tree -r --name-only harumi/<ref>)",
    "harumi repo cat": "cat <path> (another branch: git fetch harumi && git show harumi/<ref>:<path>)",
    "harumi repo put": "copy the file into your clone, then git add <path> && git commit -m <msg> && git push harumi <branch>",
    "harumi repo rm": "git rm -r <path> && git commit -m <msg> && git push harumi <branch>",
    "harumi repo mv": "git mv <from> <to> && git commit -m <msg> && git push harumi <branch>",
    "harumi repo download": "git archive --format=zip -o repo.zip harumi/<ref> [<path>]",
    "harumi repo branches": "git fetch harumi && git branch -r",
    "harumi repo branch-create": "git fetch harumi && git switch -c <name> harumi/main && git push -u harumi <name>",
    "harumi repo branch-rm": "git push harumi --delete <name> (check `harumi schedules list` first: schedules can pin a branch)",
    "harumi repo promote": "git fetch harumi && git switch main && git merge --ff-only harumi/main && git merge --no-ff harumi/<name> && git push harumi main",
    "harumi repo dir": "ls <path>",
    "harumi repo commits": "git log --oneline [-- <path>]",
    "harumi repo readiness": "harumi check",
    # `share`.
    "harumi share set-password": "harumi share update <LINK_ID> --password",
    "harumi share rm-password": "harumi share update <LINK_ID> --no-password",
    "harumi share remove": "harumi share rm",
    # The `remove`/`delete` verbs that became `rm`.
    "harumi datasources remove": "harumi datasources rm",
    "harumi schedules remove": "harumi schedules rm",
    "harumi org delete": "harumi org rm",
    "harumi org remove": "harumi org rm-member",
    # Examples were called blueprints; deprecated in 1.0.0 and removed in 1.1.0 (see `_REMOVED_IN`).
    "harumi blueprints": "harumi examples",
    "harumi new --blueprint": "harumi new <NAME> --example <slug>",
}


def _warn_deprecated(old: str, use: str) -> None:
    """Tell the user a name still works but is going away. Goes to stderr so a
    script piping the command's stdout is unaffected."""
    # soft_wrap: the replacement is a command line someone will copy, so it must
    # not be broken across lines at the terminal width.
    err_console.print(
        f"[yellow]deprecated:[/yellow] `{escape(old)}` is removed in {_removal_version(old)}. Use: {escape(use)}",
        soft_wrap=True,
    )


def _deprecated(old: str, use: str):
    """Decorator: warn that command `old` is deprecated in favour of `use`,
    then run it unchanged. Keeps the wrapped signature so Typer still builds
    the same options. Also records the name in `_RETIRED`."""
    _RETIRED[old] = use

    def decorator(fn):
        @functools.wraps(fn)
        def wrapper(*args, **kwargs):
            _warn_deprecated(old, use)
            return fn(*args, **kwargs)

        return wrapper

    return decorator


# What is taken out of a name someone else chose (the pattern is raw: `re` reads the \x and \u escapes,
# so the source line has no invisible characters of its own):
#   C0 and C1 controls (terminal escapes)
#   U+00AD soft hyphen, U+061C Arabic letter mark, U+200B-U+200F zero-width and direction marks,
#   U+202A-U+202E bidirectional embeddings and overrides, U+2060-U+2064 word joiner and invisible
#   operators, U+2066-U+2069 isolates, U+FEFF byte-order mark.
# The line and paragraph separators U+2028/U+2029 are not in the class: `_printable` turns them into spaces
# first, like a tab or a newline, so the words around them stay apart.
# Without the invisible ones a name like "Client<RLO> dashboard" can read as a different name in a delete prompt.
_CONTROL_CHARS = re.compile(
    r"[\x00-\x08\x0b-\x1f\x7f-\x9f\u00ad\u061c\u200b-\u200f\u202a-\u202e\u2060-\u2064\u2066-\u2069\ufeff]"
)


def _printable(text: object) -> str:
    """`text` with terminal control characters taken out, for names someone else chose.

    A share link's label or a file's name is typed by whoever created it and shown to anyone who
    runs the command on a shared project. An escape sequence in it would be run by their terminal.
    Tabs and newlines are control characters too, but harmless in a name, so they are kept as spaces.
    """
    spaced = str(text).replace("\t", " ").replace("\n", " ").replace("\u2028", " ").replace("\u2029", " ")
    return _CONTROL_CHARS.sub("", spaced)


_FULL_ID = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")


def _stdin_is_terminal() -> bool:
    try:
        return bool(sys.stdin.isatty())
    except (AttributeError, ValueError):
        return False


_YES = typer.Option(False, "--yes", "-y", help="Skip the confirmation prompt.")

# Flags for pointing the CLI somewhere else. Everyone has them, almost nobody needs them: someone on the
# default service never types --api-url. They stay in the contract (cli-surface.json) and keep working, and
# are only listed apart in `--help` so that they are not most of what a command's help says.
_ADVANCED = "Advanced"
_API_URL = typer.Option(None, "--api-url", help="Use another harumi-api (self-hosted or local).", rich_help_panel=_ADVANCED)
_GIT_URL = typer.Option(None, "--git-url", help="Use another Harumi Git server.", rich_help_panel=_ADVANCED)
_ORG = typer.Option(None, "--org", help="Run this command in another organization, by id. `harumi org use` sets the default.", rich_help_panel=_ADVANCED)


def _completing(values: tuple[str, ...]):
    """TAB completion for an option with a fixed set of values.

    Static on purpose: a TAB press must be instant and work logged out, so nothing here asks the API.
    It returns every value; typer narrows them to what has been typed (checked on 0.16, 0.23 and 0.27).
    """

    def complete() -> list[str]:
        return list(values)

    return complete


def _confirm(question: str, *, yes: bool) -> None:
    """Ask before something that cannot be taken back; return only if the answer is yes.

    One rule for every destructive command. `--yes` goes ahead. At a terminal the user is asked, and
    declining exits 1: a script that says `harumi org rm X && deploy` must not carry on after a no.
    With no terminal and no `--yes` it refuses at once and names the flag, as the menus do, rather
    than printing a prompt into a log and waiting on stdin (where a piped "y" is not consent a
    person gave to this question, and an open, empty stdin would hang).
    """
    if yes:
        return
    if not interactive.is_interactive():
        _fail(f"{escape(question)}\nCannot ask here: no interactive terminal. Run it again with [bold]--yes[/bold] to go ahead.")
    if not typer.confirm(question):  # plain text: not Rich markup
        console.print("Aborted.")
        raise typer.Exit(code=1)


def _confirm_by_typing(question: str, expected: str, *, yes: bool, noun: str, to: str = "confirm") -> None:
    """Like `_confirm`, for what is permanent and takes other things with it: the user types the name.

    `question` says what will happen and is shown first. The name must match exactly: a "y" is too
    easy to type on the way to something else.
    """
    if yes:
        return
    if not interactive.is_interactive():
        _fail(f"{escape(question)}\nCannot ask here: no interactive terminal. Run it again with [bold]--yes[/bold] to go ahead.")
    console.print(escape(question))
    # default="" so that just pressing Enter is an answer (a no) and not a prompt that asks again.
    typed = typer.prompt(f"Type the {noun} ({expected!r}) to {to}", default="", show_default=False)
    if typed != expected:
        console.print("Aborted (the name did not match).")
        raise typer.Exit(code=1)


def _prompt_hidden(text: str, *, confirm: bool = False) -> str:
    """A secret value. Hidden at a terminal; one line from stdin when there is none.

    `getpass` falls back to echoing when stdin is not a terminal and prints a warning about it into
    the log, which for a CI job feeding a secret in is noise at best and alarming at worst. A
    secret is never a flag (it would land in shell history), so a pipe is how a script gives one.
    """
    if _stdin_is_terminal():
        return typer.prompt(text, hide_input=True, confirmation_prompt=confirm)
    line = sys.stdin.readline()
    if not line.strip():
        _fail("No value on standard input. Pipe it in: [bold]printf '%s' \"$VALUE\" | harumi ...[/bold]")
    return line.rstrip("\r\n")


def _print_records(table: Table, headers: list[str], rows: list[list[Text]], *, lead: int = 2) -> None:
    """Print `rows` as `table` if it can fit with every cell whole, else as two lines per row.

    A table has a narrowest width below which it cannot go: `projects list` needs 87 columns with the
    project id whole, which is more than a default terminal. Shrinking it then cuts the id, the one
    value you copy, or squeezes every other column to nothing. So below that width each row becomes
    two lines: the first `lead` cells together (the id and the name), then the rest as `header: value`
    pairs, dimmed. Nothing is cut or wrapped at any width, and a list stays scannable, which one line
    per field would not. `--json` is the form for a script.
    """
    from rich.measure import Measurement

    narrowest = Measurement.get(console, console.options.update(width=10_000), table).minimum
    if narrowest <= console.width:
        console.print(table)
        return
    for row in rows:
        first = Text("  ").join(cell for cell in row[:lead] if cell.plain)
        console.print(first, soft_wrap=True)
        rest = [Text.assemble((f"{h}: ", "dim"), cell) for h, cell in zip(headers[lead:], row[lead:]) if cell.plain]
        if rest:
            console.print(Text("   ") + Text("  ").join(rest), soft_wrap=True, style="dim")


_JSON = typer.Option(False, "--json", help="Print JSON on stdout instead of a table, for scripts.")


# The stream `--json` documents are written to. Normally sys.stdout; while a command's talk is
# redirected to stderr (below) it is the real stdout, remembered here.
_json_stream: list = []


def _data_on_stdout(fn):
    """With --json, a command's talk (progress, hints, failure summaries) goes to stderr.

    stdout then carries the one document and nothing else, so `harumi run --watch --json | jq` works
    and a CI log still shows what happened. Done by pointing sys.stdout at stderr for the call: the
    Rich console follows sys.stdout when it has no file of its own, so nothing private is touched and
    nothing needs restoring by hand. The document itself goes to the stream remembered in `_json_stream`.
    """

    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        if not kwargs.get("as_json"):
            return fn(*args, **kwargs)
        _json_stream.append(sys.stdout)
        try:
            with contextlib.redirect_stdout(sys.stderr):
                return fn(*args, **kwargs)
        finally:
            _json_stream.pop()

    return wrapper


def _run_record(run_id: Optional[str], status: str, *, watched: bool, run=None) -> dict:
    """What `run --json` prints. `succeeded` is None until the run has finished (not watched)."""
    return {
        "run_id": run_id,
        "status": status,
        "exit_code": run.exit_code if run is not None else None,
        "succeeded": run.succeeded if run is not None else None,
        "took_seconds": _run_duration(run) if run is not None else None,
        "error": run.error if run is not None else None,
        "watched": watched,
    }


def _emit_json(data: object) -> None:
    """The document, and nothing else, on stdout. typer.echo, not the Rich console: no wrapping or colour."""
    typer.echo(json_out.dumps(data), file=_json_stream[-1] if _json_stream else None)


def _cell(value: object) -> Text:
    """A table cell showing `value` exactly, as stored.

    A plain string in a Rich table is read as markup: `[/x]` raises, and `[nightly]` or the text of
    `[link](url)` is dropped, so the table would show something the database never held. A Text is
    not parsed. Control characters are still taken out (see `_printable`).
    """
    if value is None:
        return Text("NULL", style="dim")
    return Text(_printable(value))


def _ref_label(branch: Optional[str], tag: Optional[str]) -> str:
    """What a run or schedule follows, for a table: its branch, or `tag NAME`. A run from a tag has no branch."""
    return f"tag {tag}" if tag and not branch else (branch or "")


def _format_bytes(num_bytes: int) -> str:
    if num_bytes < 1024:
        return f"{num_bytes} B"
    if num_bytes < 1024 * 1024:
        return f"{num_bytes / 1024:.1f} KB"
    return f"{num_bytes / (1024 * 1024):.1f} MB"


def _slugify(name: str) -> str:
    """Turn a project name into a filesystem-safe directory name.

    Lowercases, replaces every run of non-alphanumeric characters with a
    single `-`, and strips leading/trailing `-`. Falls back to "project" if
    that leaves nothing (e.g. a name that's all punctuation/emoji).
    """
    import re

    slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")
    return slug or "project"


def _print_project_workspace(customer_id: Optional[str]) -> None:
    """Report which workspace a freshly-created project landed in.

    `projects list` filters by the configured org, so a project created in the
    other workspace would otherwise just look missing.
    """
    if customer_id:
        console.print(f"Workspace: organization [bold]{customer_id}[/bold].")
    else:
        console.print("Workspace: your [bold]personal[/bold] workspace.")


def _resolve_project(project: Optional[str], api_url: Optional[str] = None, org: Optional[str] = None) -> str:
    """Resolve a project id from --project, falling back to the .harumi binding, and at a terminal to a menu.

    The menu is what stops `harumi runs list` from being a dead end when it is run from the wrong folder: it lists your
    projects the way `clone` and `link` do. `api_url` and `org` are the command's own, since they decide whose projects
    there are. Without a terminal (a script, CI, an agent) nothing changes: same error, and no request is made."""
    if project:
        return project
    binding = ProjectBinding.load()
    if binding:
        return binding.project_id
    if interactive.is_interactive():
        picked = _pick_project(_get_client(api_url=api_url, org=org), action="use", flag="--project")
        if picked is None:
            raise typer.Exit(code=0)  # backed out of the menu: nothing was asked for, so nothing is done
        return picked
    _fail(
        "Provide --project or run from a directory bound to a project "
        "(see `harumi start`, `harumi new`, `harumi import`, `harumi clone`, or `harumi link`)."
    )
    raise AssertionError("unreachable")  # _fail always raises


def _billing_url() -> str:
    return f"{active_platform_url()}/settings?tab=billing"


# What to do next for each 402 reason harumi-api sends as `code`
# (`src/api/billing/admission.py` `_REASONS_402`). Its `detail` already says
# what happened; this only adds where to go.
_LIMIT_HINT = "Run [bold]harumi usage[/bold] to see your limits, or visit {billing} to upgrade or turn on overage."
_UPGRADE_HINT = "Upgrade at {billing}."
_ORG_ADMIN_HINT = "Ask your organization admin to raise your limit."
_PAYWALL_HINTS = {
    "no_subscription": "Subscribe at {billing}, or work in an organization that has a plan (`harumi org use`).",
    "org_not_subscribed": (
        "Ask your organization admin to contact sales at https://harumi.io/contact, "
        "or switch workspace with `harumi org use` / `--personal`."
    ),
    "weekly_limit_reached": _LIMIT_HINT,
    "monthly_limit_reached": _LIMIT_HINT,
    "insufficient_credits": _LIMIT_HINT,
    "member_weekly_limit_reached": _ORG_ADMIN_HINT,
    "member_monthly_limit_reached": _ORG_ADMIN_HINT,
    "free_kernel_time_exhausted": _UPGRADE_HINT,
    "free_concurrent_runs": "Wait for your current run to finish, or upgrade at {billing}.",
    # The 7-day trial and the other plan limits (harumi-api#462). Each hint says the next
    # step; the API's `detail` already says what was hit.
    "concurrent_runs_limit_reached": "Wait for a run to finish before starting another.",
    "live_kernel_limit_reached": "Stop another kernel first, or upgrade at {billing}.",
    "storage_quota_reached": "Delete some files with `harumi files rm`, or upgrade at {billing}.",
    "project_limit_reached": "Delete a project you no longer need, or upgrade at {billing}.",
    "app_limit_reached": "Stop another app first, or upgrade at {billing}.",
    "app_time_exhausted": "Upgrade at {billing} to keep your app running.",
    "schedule_limit_reached": "Delete a schedule with `harumi schedules rm`, or upgrade at {billing}.",
    "schedule_too_frequent": "Choose a longer interval, or upgrade at {billing}.",
    "insight_limit_reached": "It resets tomorrow, or upgrade at {billing}.",
    "byok_not_in_plan": "Use Harumi's own models, or upgrade at {billing} to bring your own key.",
    "kernel_size_not_in_plan": "Pick a smaller kernel, or upgrade at {billing}.",
    "kernel_requires_higher_plan": "Pick a smaller kernel, or upgrade at {billing}.",
    "gurobi_requires_higher_plan": "Contact sales at https://harumi.io/contact for an Enterprise plan.",
    # A share link's visitor neither pays nor can act on the owner's plan.
    "share_link_cap_reached": "",
    "share_link_owner_out_of_credits": "",
    "share_link_owner_not_subscribed": "",
}


def _paywall_hint(code: Optional[str]) -> str:
    """The next step for a 402 `code`; the limit hint for an unknown or missing one."""
    template = _PAYWALL_HINTS.get(code or "", _LIMIT_HINT)
    return template.format(billing=_billing_url())


# What a request that got no answer at all says, by kind. Plain words, and no errno: a person cannot act on one.
_UNREACHABLE = {
    "refused": "Couldn't connect to Harumi: the connection was refused.",
    "dns": "Couldn't find Harumi's address (the DNS lookup failed). Check your internet connection.",
    "timeout": "Harumi didn't answer in time.",
    "tls": (
        "Couldn't make a secure connection to Harumi: its certificate wasn't trusted. On a company network this "
        "is usually a proxy that re-signs traffic; point SSL_CERT_FILE at your company's CA certificate file and try again."
    ),
    "dropped": "The connection to Harumi was cut off.",
}
# Kinds where the problem is on your side of the connection, so the platform's status page would only mislead.
_YOUR_NETWORK = {"dns", "tls"}


def _wait_phrase(seconds: int) -> str:
    if seconds >= 3600:
        hours = round(seconds / 3600)
        return f"{hours} hour{'' if hours == 1 else 's'}"
    if seconds >= 120:
        return f"{round(seconds / 60)} minutes"
    return f"{seconds} second{'' if seconds == 1 else 's'}"


def _format_unreachable(exc: ApiUnreachableError) -> str:
    lines = [_UNREACHABLE.get(exc.kind) or f"Couldn't reach Harumi ({escape(_printable(exc.detail.removeprefix('Could not reach harumi-api: ')))})."]
    if exc.may_have_succeeded:
        lines.append(
            "This request changes something, so it may have gone through before the connection failed. "
            "Look at the current state before you try again."
        )
    hint_url = None if exc.kind in _YOUR_NETWORK else status_hint_url()
    if hint_url:
        lines.append(f"Check {hint_url} for platform status, or run [bold]harumi status[/bold].")
    return "\n".join(lines)


def _format_api_error(exc: ApiError) -> str:
    """The message for an `ApiError`, in words that say what to do.

    A request with no answer is described by what happened (see `_UNREACHABLE`). A web page where
    harumi-api should have answered is described, not pasted. A 402 means billing and gets a hint
    from its `code`; a 429 says how long to wait; a 5xx points at the status page. Anything else is
    the server's own text, cleaned of control characters, since it is shown through Rich markup.
    """
    if isinstance(exc, ApiUnreachableError):
        return _format_unreachable(exc)
    if exc.status_code == 0:
        # A failed presigned S3 transfer: not Harumi being down, and not an HTTP status either.
        return escape(_printable(exc.detail))
    text = escape(_printable(exc.detail))
    if exc.code == "non_api_reply":
        # Already says what it is, with the status; claiming harumi-api "returned" it would be wrong.
        hint_url = status_hint_url() if exc.status_code >= 500 else None
        return text if hint_url is None else f"{text}\nCheck {hint_url} for platform status, or run [bold]harumi status[/bold]."
    # A refresh that failed says so first: it is the login's problem, whatever the command was doing.
    lead = "Could not renew your login: " if isinstance(exc, SessionRefreshError) else ""
    if exc.status_code >= 500:
        hint_url = status_hint_url()
        base = f"{lead}harumi-api returned HTTP {exc.status_code}: {text}"
        return base if hint_url is None else f"{base}\nCheck {hint_url} for platform status, or run [bold]harumi status[/bold]."
    if exc.code == "mfa_required":
        # The API wants a fresh authenticator code for this action. The CLI signs in by email code and
        # has no way to ask for one, so retrying here cannot work: say where it can be done.
        return f"{text}\nThe CLI can't ask for your authenticator code. Do this in the web app, where you can enter it."
    if exc.status_code == 429 and exc.retry_after:
        return f"harumi-api returned HTTP 429: {text}\nTry again in {_wait_phrase(exc.retry_after)}."
    if exc.status_code != 402:
        return f"{lead}harumi-api returned HTTP {exc.status_code}: {text}"
    hint = _paywall_hint(exc.code)
    return f"{text}\n{hint}" if hint else text


# Every model in harumi.models describes a harumi-api reply (that file is the contract with the server).
# A ValidationError from one of them means the server's answer was not what this version expects; from
# anything else it is a bug or bad local input, and is left to say so.
_API_MODELS = {
    name for name, obj in vars(models).items() if isinstance(obj, type) and issubclass(obj, pydantic.BaseModel)
}


def _production_login_is_staff() -> bool:
    """Use saved email only as a UX hint; never infer staff from a customer login."""
    with environment_scope("production"):
        production = load_credentials() or {}
    email = production.get("email")
    if isinstance(email, str) and email.strip():
        return is_internal_email(email)
    # A staff user may have no production login yet, but an existing staging login.
    with environment_scope("staging"):
        staging = load_credentials() or {}
    email = staging.get("email")
    return isinstance(email, str) and is_internal_email(email)


def _auth_error_message(exc: NotAuthenticatedError) -> str:
    # Leave custom messages (e.g. for an explicitly supplied Client token) alone.
    standard = NotAuthenticatedError.default_message(expired=exc.expired, environment=exc.environment)
    if exc.environment == "production" and str(exc) == standard and _production_login_is_staff():
        return NotAuthenticatedError.default_message(expired=exc.expired, environment="production", show_production=True)
    return str(exc)


def _handle_errors(fn):
    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except NotAHarumiRepoError as exc:
            _fail(str(exc))
        except GitError as exc:
            _fail(str(exc))
        except NotAuthenticatedError as exc:
            _fail(_auth_error_message(exc))
        except interactive.NonInteractiveError as exc:
            # Lists project names and other server text; keep Rich from reading
            # a `[x]` in one as markup.
            _fail(escape(str(exc)))
        except ApiError as exc:
            _fail(_format_api_error(exc))
        except UnexpectedReplyError as exc:
            _fail(f"{escape(str(exc))}\nIf this keeps happening on a normal network, upgrade the CLI: [bold]{update.upgrade_command()}[/bold]")
        except HarumiError as exc:
            _fail(str(exc))
        except pydantic.ValidationError as exc:
            if exc.title not in _API_MODELS:
                raise  # not a reply from the server (a local model): blaming it, and saying to upgrade, would hide the cause
            # harumi-api answered, in a shape this version does not know (a newer or older server). Only the
            # field names are shown: the failing input can be a value the user typed or a credential.
            fields = ", ".join(sorted({".".join(str(p) for p in e["loc"]) for e in exc.errors() if e.get("loc")})) or "the reply"
            _fail(
                f"Harumi's reply wasn't in the form this version of the CLI expects (problem with: {escape(fields)}). "
                f"Upgrade the CLI: [bold]{update.upgrade_command()}[/bold]"
            )
        except DashboardSchemaError as exc:
            # The vendored widget contract is unusable. Only the dashboard
            # commands need it, so this surfaces as a normal command failure
            # rather than a traceback (or, if it were loaded at import, as every
            # command in the CLI refusing to start).
            _fail(
                f"{exc}\nIf the installed dashboard-schema.json was edited by hand, "
                "reinstall the CLI. Otherwise this is a packaging bug — please report it "
                "at https://github.com/harumi-io/harumi-cli/issues"
            )
        except OSError as exc:
            # Every path this CLI writes to or reads from is user-supplied (`-o`,
            # `--path`, an import/export directory), so an unwritable
            # destination is a mistake to report, not a bug to traceback:
            # `files get x -o /etc/foo` raises PermissionError, and `-o somedir`
            # (or a remote path whose basename comes out empty) raises
            # IsADirectoryError. Broadened from FileNotFoundError at this one
            # boundary rather than per call site, same reasoning as the
            # UnicodeDecodeError clause below — every OSError subclass carries
            # errno + filename in its str(), so the message still names the path.
            _fail(str(exc))
        except UnicodeDecodeError:
            # Every text file this CLI reads is either user-supplied (a PEM, a
            # dashboard spec, a run-output JSON) or pulled from the project repo,
            # so non-UTF-8 bytes here mean the wrong path was passed — an honest
            # mistake, not something worth a traceback. Caught at this boundary
            # rather than per call site because `_read_pem`, `dashboard validate`'s
            # --path/--against and its base64 repo-file decode all reach it.
            _fail(
                "That file isn't UTF-8 text — check the path points at the text "
                "file you meant, not a binary one."
            )

    return wrapper


# ---------------------------------------------------------------------------
# Auth commands
# ---------------------------------------------------------------------------

@app.command()
@_handle_errors
def login(
    email: Optional[str] = typer.Option(None, help="Account email. Prompted if omitted."),
    signup: bool = typer.Option(
        False, "--signup", help="Create an account in the browser, then log in."
    ),
    api_url: Optional[str] = _API_URL,
    git_url: Optional[str] = _GIT_URL,
) -> None:
    """Log in via one-time email code and store the session locally.

    New to Harumi? Add --signup to create your account first. Without it, an
    email address that has no account yet is turned away.

    """
    config = Config.load(api_url=api_url, git_url=git_url)
    email = email or typer.prompt("Email", default=_stored_email())

    config, picked = _choose_login_environment(email, config, api_url=api_url, git_url=git_url)
    env = ENVIRONMENTS[config.environment]
    if config.environment != DEFAULT_ENVIRONMENT or config.api_url != env.api_url:
        # Not the ordinary setup (staff on staging, or a developer's own API): say where.
        console.print(
            f"Environment: [bold]{config.environment}[/bold] "
            f"([dim]{config.api_url}[/dim])"
            + (" [yellow](internal — Google IAP)[/yellow]" if env.internal else "")
        )

    if _session_still_works(config, email):
        console.print(f"Already logged in as [bold]{email}[/bold]{_on(config.environment)}.")
    else:
        if signup:
            if (config.api_url.rstrip("/") != env.api_url.rstrip("/")
                    and config.platform_url.rstrip("/") == env.platform_url.rstrip("/")):
                _fail(
                    "Signup needs the matching web app for your custom API. "
                    "Set HARUMI_PLATFORM_URL and run harumi login --signup again."
                )
            signup_url = f"{config.platform_url.rstrip('/')}/auth/register?{urlencode({'email': email})}"
            if not interactive.is_interactive():
                _fail(f"Create your account in a browser: {escape(signup_url)}. Then run harumi login.")
            console.print(f"Create your account in a browser: {escape(signup_url)}")
            try:
                webbrowser.open(signup_url)
            except webbrowser.Error:
                pass  # The printed URL also works on headless machines.
            console.print("Submit the registration form with the same email, then enter its code here, not in the browser.")
            if not typer.confirm("Registration submitted?", default=True):
                _fail("Finish browser signup, then run harumi login.")
        else:
            try:
                auth.request_otp(config, email)
            except ApiError as exc:
                # This matches the server's English wording. If that wording changes the match
                # simply fails and the raw error is shown, which is a worse message, not a wrong one.
                if exc.status_code == 422 and "signups not allowed" in str(exc).lower():
                    _fail(
                        f"There is no Harumi account for {escape(email)} yet. New here? "
                        "Run [bold]harumi login --signup[/bold] to create one."
                    )
                raise
            console.print(f"A login code was sent to [bold]{escape(email)}[/bold].")
        user = _verify_code(config, email)
        console.print(
            f"[bold green]Logged in[/bold green] as {escape(user.email or email)}{_on(config.environment)}."
        )

    if picked:
        # Only after the login worked: a failed attempt (no IAP access, wrong code)
        # must not leave every later command pointed at an environment that
        # can't be reached.
        save_environment(config.environment)
        if env.internal:
            console.print(
                f"[dim]{config.environment} is now your default environment. "
                "Run harumi login and pick production to go back.[/dim]"
            )

    _resolve_and_store_org(config)
    _provision_git_token(config)

    # Logged in and settled: at a terminal, offer what to do first rather than
    # leaving the person at a bare prompt. Scripts and agents just finish.
    if interactive.is_interactive():
        _quickstart(show_status=False)


def _on(environment: str) -> str:
    """" on staging" for any environment but production; nothing for production.

    Nearly everyone only ever uses production, and for them the word is noise that
    suggests a choice they do not have. Anyone somewhere else is told where.
    """
    return "" if environment == DEFAULT_ENVIRONMENT else f" on [bold]{environment}[/bold]"


_CODE_ATTEMPTS = 3


def _verify_code(config: Config, email: str) -> LoggedUser:
    """Ask for the emailed code and check it.

    At a terminal a wrong code can be retyped (three tries); anywhere else there is
    nobody to retype it, so it fails once. Either way the person is told what
    happened in words, not as an HTTP status.
    """
    attempts = _CODE_ATTEMPTS if interactive.is_interactive() else 1
    for attempt in range(1, attempts + 1):
        # People paste "123 456" from an email; the spaces are not part of the code.
        code = "".join(typer.prompt("Enter the code").split())
        try:
            return auth.verify_otp(config, email, code)
        except ApiError as exc:
            if exc.status_code == 429:
                _fail("Too many attempts. Wait a minute, then run [bold]harumi login[/bold] again.")
            if exc.status_code not in (400, 401, 403, 422):
                raise  # an outage or something unexpected: the normal error path explains it
            if attempt < attempts:
                console.print("[yellow]That code was not accepted.[/yellow] Check it and try again.")
                continue
            _fail("That code was not accepted. Run [bold]harumi login[/bold] to get a new one.")


def _stored_email() -> Optional[str]:
    """An email to offer as the prompt's default: the active environment's session if
    there is one, else any other environment's.

    The second case matters for staff: each environment has its own session, so the
    first login to staging would otherwise have nothing to suggest even though they
    are signed in to production with the same address. It is only a suggestion; they
    can type another.
    """
    from harumi.config import credentials_path

    active = load_credentials()
    candidates = [active] if active else []
    for name in ENVIRONMENTS:
        if name == active_environment():
            continue
        try:
            data = json.loads(credentials_path(name).read_text())
        except (OSError, ValueError):
            continue
        if isinstance(data, dict):
            candidates.append(data)
    for creds in candidates:
        email = creds.get("email")
        if isinstance(email, str) and email:
            return email
    return None


def _choose_login_environment(
    email: str, config: Config, *, api_url: Optional[str], git_url: Optional[str]
) -> tuple[Config, bool]:
    """Let Harumi staff pick production or staging before the code is sent.

    Returns the config to log in with and whether the person picked it (which is
    what makes it their saved default). Nobody else is ever asked: clients have
    no staging account, an explicit `--env`/`HARUMI_ENV` already answers the
    question (and stays a one-off), and without a terminal there is nobody to ask.
    """
    if not is_internal_email(email) or os.environ.get("HARUMI_ENV") or not interactive.is_interactive():
        return config, False

    options = [
        interactive.Option(
            name,
            name,
            hint="internal, behind Google IAP" if env.internal else "public",
        )
        for name, env in ENVIRONMENTS.items()
    ]
    picked = interactive.select(
        "Which environment do you want to log in to?", options, default=config.environment
    )
    if picked is None:
        console.print("Login cancelled.")
        raise typer.Exit(code=1)

    if picked != config.environment:
        # Same switch `--env` makes, so every later lookup in this process agrees.
        os.environ["HARUMI_ENV"] = str(picked)
        config = Config.load(api_url=api_url, git_url=git_url)
    return config, True


def _session_still_works(config: Config, email: str) -> bool:
    """Whether this environment already holds a live session for `email`.

    Each environment keeps its own session, so with this a person who switches
    between production and staging is not sent a new code each time. Any doubt
    (different email, expired session, API unreachable) falls back to the normal
    code flow. A credentials lock error is not a failed session and must be reported.
    """
    creds = load_credentials()
    if not creds or not creds.get("access_token"):
        return False
    if str(creds.get("email") or "").lower() != email.strip().lower():
        return False
    try:
        _get_client(api_url=config.api_url, git_url=config.git_url).get_profile()
    except CredentialsLockError:
        raise
    except HarumiError:
        return False
    return True


PERSONAL_WORKSPACE = "personal"
RUNS_SHOWN = 25


def _workspace_options(orgs) -> list[interactive.Option]:
    """Each organization, then the personal workspace, which is always a choice."""
    options = []
    for org in orgs:
        role = org.role_name or org.role
        options.append(
            interactive.Option(org.business_name, org.id, hint=f"{role + '  ' if role else ''}{org.id[:8]}")
        )
    options.append(interactive.Option("Personal workspace", PERSONAL_WORKSPACE, hint="just you"))
    return options


def _apply_workspace(config: Config, choice: str) -> None:
    if choice == PERSONAL_WORKSPACE:
        config.clear_org_id()
    else:
        config.save_org_id(choice)


def _resolve_and_store_org(config: Config) -> None:
    """Settle which workspace this login works in, and say so.

    * No organizations: the personal workspace, automatically.
    * A saved organization you still belong to: keep it.
    * Otherwise, at a terminal, ask (organizations plus personal). Without one,
      keep what scripts always got: the single organization if there is exactly
      one, else the personal workspace with the choices listed.
    """
    if os.environ.get("HARUMI_ORG"):
        return  # set on purpose for this shell; not ours to change
    try:
        client = _get_client(api_url=config.api_url)
        orgs = client.list_organizations()
    except CredentialsLockError:
        raise
    except HarumiError:
        return

    if not orgs:
        config.clear_org_id()  # also drops a saved org you have since left
        console.print("Workspace: your [bold]personal[/bold] workspace.")
        return

    saved = next((o for o in orgs if o.id == config.org_id), None)
    if saved is not None:
        console.print(
            f"Workspace: organization [bold]{escape(saved.business_name)}[/bold]. "
            "[dim]Change it with harumi org use.[/dim]"
        )
        return

    if not interactive.is_interactive():
        _workspace_without_menu(config, orgs)
        return

    picked = interactive.select(
        "Which workspace do you want to use?", _workspace_options(orgs), default=orgs[0].id
    )
    if picked is None:
        console.print("[dim]Skipped. Choose one any time with harumi org use.[/dim]")
        return
    _apply_workspace(config, str(picked))
    console.print("[dim]Change it any time with harumi org use.[/dim]")


def _workspace_without_menu(config: Config, orgs) -> None:
    """The no-terminal path: nobody to ask, so be predictable and say what to do."""
    if len(orgs) == 1:
        config.save_org_id(orgs[0].id)
        console.print(f"Using organization: [bold]{escape(orgs[0].business_name)}[/bold]")
        return
    config.clear_org_id()
    console.print(
        "Workspace: your [bold]personal[/bold] workspace. You also belong to these "
        "organizations; pick one with [bold]harumi org use <ORG_ID>[/bold] or pass "
        "[bold]--org[/bold] on a command:"
    )
    table = Table("id", "business_name")
    for org in orgs:
        table.add_row(org.id, org.business_name)
    console.print(table)


def _provision_git_token(config: Config) -> None:
    """Request a per-user Gitea token from harumi-api and configure the
    `harumi` remote if we're already inside a bound project directory."""
    try:
        client = _get_client(api_url=config.api_url)
        creds = client.get_git_token()
        save_git_token(creds.token, creds.git_url, creds.username)
    except CredentialsLockError:
        raise
    except HarumiError as exc:
        console.print(f"[yellow]Could not provision a Gitea token: {exc}[/yellow]")
        return

    binding = ProjectBinding.load()
    if binding is not None and repo_root() is not None:
        ensure_remote(clone_url=binding.repo.clone_url)


@app.command()
def logout() -> None:
    """Log out: forget the login stored on this machine."""
    # Resolve the active env (honors --env / HARUMI_ENV / saved default).
    Config.load()
    was_logged_in = auth.has_session()
    auth.logout()
    where = _on(active_environment())
    if was_logged_in:
        console.print(f"Logged out{where}. [dim]Sign in again with harumi login.[/dim]")
    else:
        console.print(f"You were not logged in{where}; there was nothing to clear.")


@app.command()
def status() -> None:
    """Show the live status of the Harumi platform (from the public status page)."""
    url = active_status_url()  # honors --env / HARUMI_ENV / the saved default
    try:
        response = httpx.get(f"{url}/api/v1/endpoints/statuses", headers=iap.headers(url), timeout=10.0)
        response.raise_for_status()
        endpoints = response.json()
    except (httpx.HTTPError, ValueError) as exc:
        _fail(f"Could not read the status page at {url}: {escape(str(exc))}")
    # Anything but a non-empty list of objects (a proxy/captive-portal reply, an error
    # object) means nothing was actually read; "all up" would be a lie.
    if not isinstance(endpoints, list) or not endpoints or not all(isinstance(e, dict) for e in endpoints):
        _fail(f"Unexpected response from the status page at {url}.")

    table = Table("group", "service", "status")
    down = 0
    for endpoint in endpoints:
        results = endpoint.get("results") or []
        latest = results[-1] if results and isinstance(results[-1], dict) else None
        if latest is None:
            state = "[dim]unknown[/dim]"
        elif latest.get("success"):
            state = "[green]up[/green]"
        else:
            state = "[bold red]down[/bold red]"
            down += 1
        table.add_row(_cell(endpoint.get("group") or "-"), _cell(endpoint.get("name", "?")), state)  # from a public page we do not control
    console.print(table)
    if down:
        _fail(f"{down} service(s) down. Details: {url}")


@app.command()
@_handle_errors
def whoami(
    as_json: bool = _JSON,
    api_url: Optional[str] = _API_URL,
    org: Optional[str] = _ORG,
) -> None:
    """Show the logged-in user: email, name and organization."""
    client = _get_client(api_url=api_url, org=org)
    profile = client.get_profile()
    if as_json:
        org_id, org_name = _workspace_lookup(client)
        _emit_json({
            "id": profile.id, "email": profile.email, "first_name": profile.first_name, "last_name": profile.last_name,
            "bio": profile.bio, "organization": json_out.workspace(org_id, org_name),
            # Named only when it is not production, as everywhere else: clients are never shown it.
            "environment": None if client.config.environment == DEFAULT_ENVIRONMENT else client.config.environment,
        })
        return
    console.print(
        f"[bold]{profile.email or '?'}[/bold]  (id: {profile.id or '?'})  "
        + (f"[dim]env: {client.config.environment}[/dim]" if client.config.environment != DEFAULT_ENVIRONMENT else "")
    )
    name = " ".join(part for part in (profile.first_name, profile.last_name) if part)
    for label, value in (
        ("Name", name),
        ("Bio", profile.bio),
        ("Organization", _workspace_name(client)),
    ):
        if value:
            console.print(f"{label}: {escape(_printable(value))}")


def _workspace_lookup(client: Client) -> tuple[Optional[str], Optional[str]]:
    """(id, name) of the saved organization; the name is None if it can't be found.

    A lookup that fails (offline, or the account no longer belongs to it) must not break `whoami`:
    its job is to say who you are, and an id is still better than nothing.
    """
    org_id = client.config.org_id
    if not org_id:
        return None, None
    try:
        known = next((o for o in client.list_organizations() if o.id == org_id), None)
    except ApiError:
        return org_id, None
    return org_id, (known.business_name if known else None)


def _workspace_name(client: Client) -> Optional[str]:
    """The saved organization as a name, for display; its id, with a pointer, if it can't be found."""
    org_id, name = _workspace_lookup(client)
    if org_id is None or name:
        return name
    return f"{org_id} (you no longer belong to it; choose another with harumi org use)"


@app.command("whats-new")
def whats_new(
    all_: bool = typer.Option(False, "--all", "-a", help="Show every release's notes, newest first."),
) -> None:
    """Show what changed in the installed version (or every version with --all).

    Works offline: the notes ship inside the package.
    """
    from rich.markdown import Markdown

    from harumi import changelog

    releases = changelog.load()
    if not releases:
        _fail("No release notes are bundled with this install.")
    if not all_:
        releases = [next((r for r in releases if r.version == __version__), releases[0])]
    for release in releases:
        title = f"harumi {release.version}" + (f" ({release.date})" if release.date else "")
        console.print(f"[bold magenta]{title}[/bold magenta]")
        console.print(Markdown(release.notes))
    if not all_:
        console.print("[dim]Older releases: harumi whats-new --all[/dim]")


_TIER_LABELS = {
    "free": "Free",
    "personal": "Personal",
    "pro": "Pro",
    "enterprise": "Enterprise",
    "harumi_io": "harumi-io",
}


def _tier_label(tier: Optional[str]) -> str:
    """A plan's name for people. Known plans have their own spelling; a plan the CLI has
    not heard of yet (the 7-day trial arrived this way) is shown as words, not as a code."""
    if not tier:
        return "none"
    return _TIER_LABELS.get(tier) or tier.replace("_", " ").replace("-", " ").title()


def _fmt_reset(iso: Optional[str], *, with_time: bool) -> str:
    """`2026-10-20T15:00:00+00:00` as local "Tue Oct 20 15:00" (or just the date)."""
    if not iso:
        return "?"
    try:
        when = datetime.fromisoformat(iso.replace("Z", "+00:00")).astimezone()
    except ValueError:
        return iso.split("T", 1)[0]
    return when.strftime("%a %b %d %H:%M" if with_time else "%b %d")


def _ago(when: Optional[datetime]) -> str:
    """"3 days ago"-style age for a timestamp, or "" when there isn't one."""
    if when is None:
        return ""
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    seconds = (datetime.now(timezone.utc) - when).total_seconds()
    if seconds < 60:
        return "just now"  # also a clock a little ahead of the server's
    for limit, unit_seconds, unit in (
        (3600, 60, "minute"),
        (86400, 3600, "hour"),
        (86400 * 30, 86400, "day"),
        (86400 * 365, 86400 * 30, "month"),
    ):
        if seconds < limit:
            n = int(seconds // unit_seconds)
            return f"{n} {unit}{'' if n == 1 else 's'} ago"
    n = int(seconds // (86400 * 365))
    return f"{n} year{'' if n == 1 else 's'} ago"


def _duration(seconds: Optional[float]) -> str:
    """"45s", "1m 12s", "2h 03m": how long something took."""
    if seconds is None or seconds < 0:
        return ""
    seconds = int(seconds)
    if seconds < 60:
        return f"{seconds}s"
    minutes, secs = divmod(seconds, 60)
    if minutes < 60:
        return f"{minutes}m {secs:02d}s"
    hours, minutes = divmod(minutes, 60)
    return f"{hours}h {minutes:02d}m"


def _run_duration(run) -> Optional[float]:
    """Seconds between a run's start and end, when the server recorded both."""
    if run.started is None or run.ended is None:
        return None
    started, ended = run.started, run.ended
    if (started.tzinfo is None) != (ended.tzinfo is None):
        started, ended = started.replace(tzinfo=None), ended.replace(tzinfo=None)
    return (ended - started).total_seconds()


def _tail_lines(text: str, keep: int) -> tuple[str, int]:
    """The last `keep` non-empty-trailing lines of `text`, and how many were left out."""
    lines = text.rstrip().splitlines()
    return "\n".join(lines[-keep:]), max(0, len(lines) - keep)


def _status_markup(status: str) -> str:
    """A run status, coloured by what it means. Plain words, so it still reads without colour."""
    colour = {
        "completed": "green",
        "finished": "green",
        "failed": "bold red",
        "timeout": "bold red",
        "cancelled": "yellow",
        "queued": "cyan",
        "running": "cyan",
    }.get(status)
    return f"[{colour}]{escape(status)}[/{colour}]" if colour else escape(status)


def _run_started(run) -> str:
    return _ago(run.started or run.created_at)


def _newest_runs_first(runs):
    """Runs by the date the menu shows (started, else created), newest first; undated last.

    Not trusting the order the API sends them in: cutting to the latest few before sorting
    would quietly offer the wrong few if that order ever changed.
    """
    floor = datetime.min.replace(tzinfo=timezone.utc)

    def key(r):
        when = r.started or r.created_at or floor
        return when if when.tzinfo else when.replace(tzinfo=timezone.utc)

    return sorted(runs, key=key, reverse=True)


def _run_option(r) -> interactive.Option:
    """One run as a menu row: a short id and its status, with its branch and age beside it."""
    hint = "  ".join(p for p in (_ref_label(r.git_branch, r.git_tag), f"started {_run_started(r)}" if _run_started(r) else "") if p)
    return interactive.Option(f"{r.id[:8]}  {r.status}", r.id, hint=hint)


def _pick_run(client: Client, project_id: str, runs, *, action: str, flag: str) -> Optional[str]:
    """Choose one of `runs`; its id, or None if the user backed out."""
    options = [_run_option(r) for r in runs]
    return interactive.select(f"Which run do you want to {action}?", options, flag=flag)  # type: ignore[return-value]


def _shown_path(path: Path) -> str:
    """`path` as someone should type it: relative to where they are when that is
    shorter and stays below it, absolute otherwise."""
    try:
        rel = path.resolve().relative_to(Path.cwd().resolve())
    except ValueError:
        return str(path)
    return str(rel)


def _quote_for_shell(text: str, *, windows: Optional[bool] = None) -> str:
    """`text` as one argument that pastes into the user's shell.

    POSIX shells want single quotes; cmd.exe and PowerShell want double quotes, and
    single quotes would be taken literally by cmd.exe.
    """
    if os.name == "nt" if windows is None else windows:
        return subprocess.list2cmdline([text])
    return shlex.quote(text)


def _next_steps(folder: Path) -> None:
    """What to type after a project has been set up locally."""
    where = _shown_path(folder)
    # Quoted for the shell (a folder called "My Project" must paste), then escaped for
    # Rich (a "[" in a path is markup otherwise and silently vanishes).
    cd = f"cd {_quote_for_shell(where)}" if where != "." else ""
    steps = " then ".join(f"[bold]{escape(c)}[/bold]" for c in (cd, "harumi run --watch") if c)
    # soft_wrap: this is a command line someone will copy, so a long path must
    # not be broken across lines at the terminal width.
    console.print(f"\nNext: {steps}", soft_wrap=True)


def _recent_first(projects):
    """Most recently updated first, so the project you are working on leads.

    The server returns creation order. A project with no `updated_at` goes last
    rather than first, and ties keep the server's order.
    """
    floor = datetime.min.replace(tzinfo=timezone.utc)

    def key(p):
        when = p.updated_at or p.created_at or floor
        return when if when.tzinfo else when.replace(tzinfo=timezone.utc)

    return sorted(projects, key=key, reverse=True)


def _workspace_names(client: Client) -> dict[str, str]:
    """Organization id -> name, for labelling projects. Empty if it can't be fetched.

    Takes the caller's client rather than building one: `--api-url` and `--org` apply
    to the whole command, so the names must come from the API the projects came from.
    """
    try:
        return {o.id: o.business_name for o in client.list_organizations()}
    except CredentialsLockError:
        raise
    except HarumiError:
        return {}


def _workspace_label(project, names: dict[str, str]) -> str:
    if not project.customer_id:
        return "Personal"
    return names.get(project.customer_id) or project.customer_id[:8]


def _fmt_dollars(cents: int) -> str:
    return f"${cents / 100:,.2f}"


def _meter_line(label: str, pct: Optional[float], resets_at: Optional[str], *, with_time: bool) -> str:
    if pct is None:
        return f"{label}: [dim]no limit[/dim]"
    color = "red" if pct >= 100 else "yellow" if pct >= 80 else "green"
    return (
        f"{label}: [bold {color}]{pct:.0f}%[/bold {color}] used"
        f"  [dim](resets {_fmt_reset(resets_at, with_time=with_time)})[/dim]"
    )


def _workspace_entitlement(client, org_id: Optional[str]):
    """The entitlement of the workspace `harumi usage` is showing, or `None`
    when it can't be read (an older server, an outage) — the usage itself
    still prints."""
    try:
        ent = client.get_entitlement()
    except ApiError:
        return None, None
    if not org_id:
        return ent, ent.personal
    return ent, next((o for o in ent.organizations if o.customer_id == org_id), None)


@app.command()
@_handle_errors
def usage(
    api_url: Optional[str] = _API_URL,
    org: Optional[str] = typer.Option(
        None, "--org", help="Show an organization's pooled allowance instead of your personal one."
    ),
    as_json: bool = _JSON,
) -> None:
    """Show your (or --org's) plan, weekly and monthly usage, and overage.

    Usage is shown as a percentage of each limit; overage in dollars. These
    are the same limits `harumi run` and chat hit with a 402.
    """
    client = _get_client(api_url=api_url, org=org)
    org_id = client.config.org_id
    ent, workspace = _workspace_entitlement(client, org_id)
    if as_json:
        name = workspace.name if workspace else None
        where = json_out.workspace(org_id, name)
        if ent is not None and ent.paywall_enabled and workspace is not None and not workspace.active:
            # No plan: the human view stops here too, and there is no usage to report.
            reason = workspace.reason or ("org_not_subscribed" if org_id else "no_subscription")  # as the table says
            _emit_json({"workspace": where, "active": False, "reason": reason})
            return
        _emit_json({"workspace": where, "active": True, **json_out.usage(client.get_credit_usage())})
        return
    if org_id:
        org_name = (workspace.name if workspace else None) or org_id
        where = f"organization [bold]{escape(org_name)}[/bold]"
    else:
        where = "your [bold]personal[/bold] workspace"

    if ent is not None and ent.paywall_enabled and workspace is not None and not workspace.active:
        console.print(f"Workspace: {where} — [bold red]no active plan[/bold red]")
        reason = workspace.reason or ("org_not_subscribed" if org_id else "no_subscription")
        console.print(f"[yellow]{_paywall_hint(reason)}[/yellow]")
        return

    usage_data = client.get_credit_usage()
    tier = usage_data.tier or (workspace.tier if workspace else None) or usage_data.plan_code
    console.print(f"Workspace: {where}")
    if usage_data.unlimited or tier == "harumi_io":
        console.print(f"Plan: [bold]{_tier_label(tier)}[/bold] — Harumi team, unlimited.")
        return

    status = usage_data.subscription_status
    status_note = ""
    if status == "past_due" and usage_data.grace_ends_at:
        status_note = (
            f"  [yellow](payment failed — read-only after "
            f"{_fmt_reset(usage_data.grace_ends_at, with_time=False)})[/yellow]"
        )
    console.print(f"Plan: [bold]{_tier_label(tier)}[/bold]{status_note}")

    weekly_pct, monthly_pct = usage_data.weekly_used_pct, usage_data.monthly_used_pct
    server_has_pcts = bool({"weekly_used_pct", "monthly_used_pct"} & usage_data.model_fields_set)
    if not server_has_pcts and usage_data.included_credits:
        # An older server without the percentage fields: derive the month's.
        used = max(0, usage_data.included_credits - usage_data.balance_credits)
        monthly_pct = 100.0 * used / usage_data.included_credits
        console.print(_meter_line("Monthly", monthly_pct, usage_data.period_end, with_time=False))
    else:
        console.print(_meter_line("Weekly", weekly_pct, usage_data.weekly_resets_at, with_time=True))
        console.print(_meter_line("Monthly", monthly_pct, usage_data.monthly_resets_at, with_time=False))

    member = usage_data.member
    if member is not None and (member.weekly_used_pct is not None or member.monthly_used_pct is not None):
        parts = []
        if member.weekly_used_pct is not None:
            parts.append(f"{member.weekly_used_pct:.0f}% of your weekly limit")
        if member.monthly_used_pct is not None:
            parts.append(f"{member.monthly_used_pct:.0f}% of your monthly limit")
        console.print(f"Your share: {' · '.join(parts)} used (set by your organization).")

    if tier == "free" or (not usage_data.overage_allowed and not usage_data.overage_enabled):
        console.print("Overage: [dim]not available on this plan[/dim].")
    elif usage_data.overage_paused:
        console.print("Overage: [bold red]paused[/bold red] — an overage invoice is unpaid.")
    elif usage_data.overage_enabled:
        console.print(
            f"Overage: [bold green]on[/bold green] — {_fmt_dollars(usage_data.overage_spent_cents)} "
            f"of {_fmt_dollars(usage_data.overage_cap_cents)} used this period."
        )
    else:
        console.print("Overage: [dim]off[/dim] — work stops (402) once a limit is reached.")

    over = any(p is not None and p >= 100 for p in (weekly_pct, monthly_pct))
    if over and not usage_data.overage_enabled:
        # Not _paywall_hint: that one sends you to `harumi usage`, which is where you are.
        # And overage is only an option on plans that have it.
        way_on = "upgrade or turn on overage" if usage_data.overage_allowed else "upgrade"
        console.print(f"[yellow]You've reached a limit. Visit {_billing_url()} to {way_on}.[/yellow]")


# ---------------------------------------------------------------------------
# harumi env
# ---------------------------------------------------------------------------

@app.command(
    "env",
    hidden=True,
    context_settings={"allow_extra_args": True, "ignore_unknown_options": True},
)
def env_removed() -> None:
    """Removed: Harumi staff pick their environment when they log in."""
    _fail(
        "`harumi env` was removed. Harumi staff choose an environment when they run "
        "[bold]harumi login[/bold] (that choice is remembered).\n"
        "For scripts and CI, where there is no one to ask: set [bold]HARUMI_ENV=staging[/bold] "
        "(for example in the job's environment) to use it for every command, or pass "
        "[bold]--env staging[/bold] to a single one."
    )


# ---------------------------------------------------------------------------
# Profile sub-commands
# ---------------------------------------------------------------------------

profile_app = _typer(help="View and update your account profile.")
app.add_typer(profile_app, name="profile")


@profile_app.command("set")
@_handle_errors
def profile_set(
    first_name: Optional[str] = typer.Option(None, "--first-name", help="New first name."),
    last_name: Optional[str] = typer.Option(None, "--last-name", help='New last name. "" clears it.'),
    bio: Optional[str] = typer.Option(None, "--bio", help='New bio text. "" clears it.'),
    api_url: Optional[str] = _API_URL,
    org: Optional[str] = _ORG,
) -> None:
    """Update your account profile. Only provided fields are changed."""
    body: dict = {}
    if first_name is not None:
        if not first_name.strip():
            _fail("A first name can't be empty. Pass the name you want, e.g. [bold]--first-name Ana[/bold].")
        body["first_name"] = first_name.strip()
    # Optional on the server, so an empty value is a real request to clear it, not "not given".
    if last_name is not None:
        body["last_name"] = last_name.strip()
    if bio is not None:
        body["bio"] = bio

    if not body:
        _fail("No fields to update. Pass at least one flag (e.g. --first-name).")

    client = _get_client(api_url=api_url, org=org)
    p = client.update_profile(body)
    console.print(f"[bold green]Updated[/bold green] profile for [bold]{escape(str(p.email))}[/bold].")


@_handle_errors
def org_use(
    org_id: Optional[str] = typer.Argument(
        None, help="Organization name, or the start of its id. Pick from a list if omitted."
    ),
    personal: bool = typer.Option(
        False, "--personal", help="Work in your personal workspace instead of an organization."
    ),
) -> None:
    """Choose the workspace (an organization, or your personal one) for every request.

    Leave the id out to pick from your organizations. The choice is remembered
    and sent with every request.
    """
    if personal and org_id:
        _fail("--personal and an organization id are mutually exclusive. Pass only one.")
    config = Config.load()

    if personal:
        config.clear_org_id()
        console.print("Workspace set to your [bold]personal[/bold] workspace.")
        return

    if org_id is None:
        orgs = _get_client().list_organizations()
        if not orgs:
            _fail("You don't belong to any organization, so you're already in your personal workspace.")
        picked = interactive.select(
            "Which workspace do you want to use?",
            _workspace_options(orgs),
            flag="the ORG_ID argument (or --personal)",
            default=config.org_id,
        )
        if picked is None:
            return
        if picked == PERSONAL_WORKSPACE:
            config.clear_org_id()
            console.print("Workspace set to your [bold]personal[/bold] workspace.")
            return
        org_id = str(picked)
        label = next((o.business_name for o in orgs if o.id == org_id), org_id)
    else:
        # What was typed may be a name or the start of an id. Saving it as typed would send an
        # organization that does not exist with every later request, and nothing would say why.
        try:
            found = _find_org(_get_client().list_organizations(), org_id)
            org_id, label = found.id, found.business_name
        except ApiUnreachableError:
            # Offline (or the API is down). A full id is unambiguous, so it can still be saved, as it always
            # could; a name or a cut id cannot be resolved without the list.
            if not _FULL_ID.match(org_id):
                raise
            org_id = org_id.lower()  # ids are compared as written everywhere else; a UUID is the same in either case
            label = org_id
            err_console.print("[yellow]Note:[/yellow] could not reach harumi-api to check it, so it was saved as given.")

    config.save_org_id(org_id)
    console.print(f"Workspace set to organization [bold]{escape(_printable(label))}[/bold].")


# ---------------------------------------------------------------------------
# harumi agent-skills — seed the bundled agent skills onto this machine
# ---------------------------------------------------------------------------

agent_skills_app = _typer(
    help="Install the harumi-cli skills for your AI coding agent (Cursor, Claude Code...).\n\n"
    "For a project's own skills, see `harumi skills`.",
    no_args_is_help=True,
)
app.add_typer(agent_skills_app, name="agent-skills")


def _under_home(path: Path) -> str:
    """`~/.cursor/skills` for a path inside the home folder, else the path as it is. Shorter, and the same on
    every machine, which is what a person reads back or pastes into a bug report."""
    try:
        return "~/" + path.resolve().relative_to(Path.home().resolve()).as_posix()
    except ValueError:
        return str(path)


def _agent_skills_oserror(exc: OSError, target: Path) -> str:
    """What went wrong writing a skills folder, in words (the raw `[Errno 17] File exists: '...'` names neither
    the cause nor the way out)."""
    where = escape(_under_home(target))
    if isinstance(exc, FileExistsError) or (target.exists() and not target.is_dir()):
        return f"{where} is a file, not a folder, so the skills cannot go there. Move or delete it, then run this again."
    # The OS names the thing it failed to create (`.../skills/harumi-cli`); the one a person can fix is the folder
    # that holds it, so that is the one named.
    folder = escape(_under_home(target.parent))
    if isinstance(exc, PermissionError):
        return f"No permission to write to {folder}. Fix its permissions (or choose another agent with --agent), then run this again."
    return f"Could not write to {folder}: {escape(exc.strerror or str(exc))}."


@agent_skills_app.command("install")
def agent_skills_install(
    agent: Optional[list[str]] = typer.Option(
        None,
        "--agent",
        "-a",
        help=f"Target agent(s): {', '.join(skills_mod.AGENT_KEYS)}. Default: auto-detect.",
    ),
    project: bool = typer.Option(
        False, "--project", help=f"Write to ./{skills_mod.PROJECT_SKILLS_DIR} instead of a global agent directory."
    ),
    dry_run: bool = typer.Option(
        False, "--dry-run", help="Print each source -> destination without writing anything."
    ),
    force: bool = typer.Option(False, "--force", help="Overwrite a destination even if it doesn't look like a skill."),
) -> None:
    """Copy the harumi-cli and harumi-cli-setup skills onto this machine.

    With no flags, auto-detects installed agents (Cursor/Claude Code/Codex)
    by their config directory and writes to each one's global skills folder.
    """
    targets = skills_mod.install_targets(agent_keys=agent, project=project)
    if isinstance(targets, str):
        _fail(escape(targets))  # an unknown agent, with the known ones
        return
    detected = bool(agent) or project or bool(skills_mod.detect_agents())
    try:
        written = skills_mod.install(agent_keys=agent, project=project, dry_run=dry_run, force=force)
        sources = {d.name: d for d in skills_mod.bundled_skill_dirs()}
    except (FileNotFoundError, ValueError) as exc:
        _fail(escape(str(exc)))
        return
    except FileExistsError as exc:
        # install() raises this for a folder that is not a skill (it names --force) and the OS raises it for a
        # file in the way; only the second has an errno.
        if exc.errno is None:
            _fail(escape(str(exc)))
            return
        _fail(_agent_skills_oserror(exc, Path(exc.filename) if exc.filename else Path(".")))
        return
    except OSError as exc:
        _fail(_agent_skills_oserror(exc, Path(exc.filename) if exc.filename else Path(".")))
        return

    if not detected and not dry_run:
        console.print(
            "No Cursor, Claude Code or Codex folder found, so the skills went to the shared "
            "[bold]~/.agents/skills[/bold]. Pick an agent with [bold]--agent cursor[/bold] (or claude-code, codex)."
        )
    if dry_run:
        # Dry run keeps the source on the line: it is how you check what would be copied from where.
        for path in written:
            source = sources.get(path.name)
            console.print(f"[dim]Would write:[/dim] {escape(str(source))} -> {escape(_under_home(path))}", soft_wrap=True)
        return
    for label, folder in skills_mod.destinations(written, project=project):
        names = ", ".join(sorted(p.name for p in written if p.parent == folder))
        console.print(f"[bold green]Installed[/bold green] for {escape(label)}: {escape(names)} in {escape(_under_home(folder))}", soft_wrap=True)


# ---------------------------------------------------------------------------
# harumi agent-hooks — install/remove local IDE conversation-sync hooks
# ---------------------------------------------------------------------------

agent_hooks_app = _typer(
    help="Install conversation-sync hooks for local AI coding agents (Claude Code, Codex, OpenCode).",
    no_args_is_help=True,
)
app.add_typer(agent_hooks_app, name="agent-hooks")


@agent_hooks_app.command("install")
def agent_hooks_install(
    agent: Optional[list[str]] = typer.Option(
        None,
        "--agent",
        "-a",
        help=f"Target agent(s): {', '.join(hooks_mod.HOOK_AGENTS)}. Default: auto-detect.",
    ),
    dry_run: bool = typer.Option(
        False, "--dry-run", help="Print the config files that would be updated without writing."
    ),
) -> None:
    """Register session hooks so linked projects automatically sync local coding sessions."""
    try:
        results = hooks_mod.install_hooks(agent_keys=agent, dry_run=dry_run)
    except ValueError as exc:
        _fail(escape(str(exc)))
        return
    for name, path, changed in results:
        where = escape(_under_home(path))
        if dry_run:
            verb = "Would install" if changed else "Already installed"
            console.print(f"[dim]{verb}:[/dim] {escape(name)} -> {where}", soft_wrap=True)
        elif changed:
            console.print(f"[bold green]Installed[/bold green] hook for {escape(name)} in {where}", soft_wrap=True)
        else:
            console.print(f"[dim]Already installed[/dim] for {escape(name)} in {where}", soft_wrap=True)


@agent_hooks_app.command("uninstall")
def agent_hooks_uninstall(
    agent: Optional[list[str]] = typer.Option(
        None,
        "--agent",
        "-a",
        help=f"Target agent(s): {', '.join(hooks_mod.HOOK_AGENTS)}. Default: all.",
    ),
    dry_run: bool = typer.Option(
        False, "--dry-run", help="Print the config files that would be updated without writing."
    ),
) -> None:
    """Remove Harumi conversation-sync hooks from local AI coding agents."""
    try:
        results = hooks_mod.uninstall_hooks(agent_keys=agent, dry_run=dry_run)
    except ValueError as exc:
        _fail(escape(str(exc)))
        return
    for name, path, changed in results:
        where = escape(_under_home(path))
        if dry_run:
            verb = "Would remove" if changed else "Not installed"
            console.print(f"[dim]{verb}:[/dim] {escape(name)} ({where})", soft_wrap=True)
        elif changed:
            console.print(f"[bold green]Removed[/bold green] hook for {escape(name)} from {where}", soft_wrap=True)
        else:
            console.print(f"[dim]Not installed[/dim] for {escape(name)}", soft_wrap=True)


@agent_hooks_app.command("status")
def agent_hooks_status(
    as_json: bool = _JSON,
) -> None:
    """Show which local AI coding agents have Harumi conversation-sync hooks installed."""
    statuses = hooks_mod.hook_statuses()
    if as_json:
        _emit_json([{"agent": s.agent, "installed": s.installed, "detected": s.detected, "path": str(s.path)} for s in statuses])
        return
    for s in statuses:
        state = "[green]installed[/green]" if s.installed else ("[dim]not installed[/dim]" if s.detected else "[dim]not detected[/dim]")
        console.print(f"{escape(s.agent)}: {state} ({escape(_under_home(s.path))})", soft_wrap=True)


# ---------------------------------------------------------------------------
# harumi skills — the platform's skill library, and the project's own skills
# ---------------------------------------------------------------------------

skills_app = _typer(
    help="Preset skills from the Harumi skill library.\n\n"
    "A project's own skills are plain files at skills/<slug>/SKILL.md in its repo: edit them in your clone and push with git.",
    no_args_is_help=True,
)
app.add_typer(skills_app, name="skills")


@skills_app.command("library")
@_handle_errors
def skills_library(
    category: Optional[str] = typer.Option(None, "--category", help="Only presets in this category."),
    query: Optional[str] = typer.Option(
        None, "--query", "-q", help="Only presets whose name, description or tags contain this text."
    ),
    as_json: bool = _JSON,
    api_url: Optional[str] = _API_URL,
    org: Optional[str] = _ORG,
) -> None:
    """List the preset skills you can install into a project with `harumi skills add`."""
    client = _get_client(api_url=api_url, org=org)
    everything = client.list_skill_library()
    presets = everything
    if category:
        presets = [p for p in presets if p.category.lower() == category.lower()]
    if query:
        needle = query.lower()
        presets = [
            p for p in presets if any(needle in text.lower() for text in (p.name, p.description, *p.tags))
        ]
    if as_json:
        _emit_json([json_out.skill_preset(p) for p in sorted(presets, key=lambda p: p.slug)])
        return
    if not presets:
        console.print("No skills found.")
        categories = sorted({p.category for p in everything if p.category})
        if categories:
            console.print(f"Categories: {escape(', '.join(categories))}. Run [bold]harumi skills library[/bold] for the whole list.")
        else:
            console.print("Run [bold]harumi skills library[/bold] with no filter to see every preset.")
        return

    table = Table("slug", "name", "category", "version", "description")
    table.columns[0].no_wrap = True  # the slug is what you copy into `skills add`
    for p in sorted(presets, key=lambda p: p.slug):
        table.add_row(_cell(p.slug), _cell(p.name), _cell(p.category), _cell(p.version), _cell(p.description))
    console.print(table)


def _unknown_skill_message(client, slug: str) -> str:
    """The error for a slug the library does not have: where to look, and the nearest slug if there is one."""
    try:
        known = [p.slug for p in client.list_skill_library()]
    except ApiError:
        known = []  # the lookup that already failed is the news; a second failure adds nothing
    close = difflib.get_close_matches(slug, known, n=1, cutoff=0.6)
    hint = f" Did you mean {escape(close[0])}?" if close else ""
    return f"The library has no skill called {escape(repr(slug))}.{hint} See what is on offer with [bold]harumi skills library[/bold]."


@skills_app.command("add")
@_handle_errors
def skills_add(
    slug: str = typer.Argument(..., help="Preset slug (see `harumi skills library`)."),
    force: bool = typer.Option(
        False, "--force", help="Overwrite skills/<slug>/SKILL.md even if it already exists."
    ),
    api_url: Optional[str] = _API_URL,
    org: Optional[str] = _ORG,
) -> None:
    """Install a library preset into this project's clone as skills/<slug>/SKILL.md.

    Writes the file only; commit and push it so the project's assistant can load it.
    The file records `source: harumi/<slug>` and the preset `version` in its frontmatter.
    """
    binding = ProjectBinding.load()
    if binding is None:
        _fail(
            "No Harumi project found in this directory (or any parent). Run this inside a clone: "
            "`harumi clone <PROJECT_ID>`, or `harumi link --project <PROJECT_ID>`."
        )
        return
    project_dir = binding.config_path.parent.parent
    if not re.fullmatch(r"[a-z0-9][a-z0-9._-]*", slug) or ".." in slug:
        _fail(f"{slug!r} is not a valid skill slug (lowercase letters, digits, '.', '_' and '-').")

    dest = project_dir / skills_mod.SKILLS_DIR / slug / "SKILL.md"
    if dest.exists() and not force:
        existing = skills_mod.frontmatter_source(dest.read_text(encoding="utf-8", errors="replace"))
        if existing == skills_mod.library_source(slug):
            _fail(f"{slug!r} is already installed at {dest}. Pass --force to reinstall it.")
        _fail(
            f"{dest} already exists and is not the library's {slug!r} preset. "
            "Pass --force to overwrite it."
        )

    client = _get_client(api_url=api_url, org=org)
    try:
        preset = client.get_skill_library(slug)
    except ApiError as exc:
        if exc.status_code != 404:
            raise
        _fail(_unknown_skill_message(client, slug))
        return
    try:
        content = skills_mod.with_install_provenance(preset.content, preset.slug, preset.version)
    except ValueError as exc:
        _fail(str(exc))
        return
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(content, encoding="utf-8")
    rel = f"{skills_mod.SKILLS_DIR}/{slug}"
    console.print(
        f"[bold green]Installed[/bold green] [bold]{escape(preset.name)}[/bold] (v{preset.version}) at {escape(str(dest))}.",
        soft_wrap=True,
    )
    # Start from the project root, so the commands work from any folder inside the clone: a plain
    # `git add skills/<slug>` fails with "pathspec did not match" from a subfolder. The path is quoted for the
    # shell and escaped for rich (a folder called "my proj [v2]" is both).
    root = shlex.quote(str(project_dir))
    console.print(
        "Commit and push it so the project's assistant can use it:\n  "
        + escape(f"cd {root} && git add {rel} && git commit -m \"Install {slug} skill\" && git push harumi"),
        soft_wrap=True,
    )


# ---------------------------------------------------------------------------
# harumi packages — kernel libraries and solvers in harumi.toml
# ---------------------------------------------------------------------------

packages_app = _typer(
    help="Inspect and configure kernel libraries and packages (`[packages]` in harumi.toml).",
    no_args_is_help=True,
)
app.add_typer(packages_app, name="packages")

_PACKAGE_NAMES_HELP = "Names from `harumi packages catalog`, without extras or version constraints."
_PACKAGES_PROJECT = typer.Option(
    None,
    "--project",
    "-p",
    help="Project id. Uses the .harumi binding if omitted; at a terminal with neither, you pick from a list.",
)
_PKG_NAME_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9._-]*[A-Za-z0-9])?")


def _canonical_pkg_name(spec: str) -> str:
    m = _PKG_NAME_RE.match(spec.strip())
    raw = m.group(0) if m else spec.strip()
    return re.sub(r"[-_.]+", "-", raw).lower()


@packages_app.command("catalog")
@_handle_errors
def packages_catalog(
    category: Optional[str] = typer.Option(None, "--category", help="Filter by category (solvers, data, visualization, export, geo)."),
    query: Optional[str] = typer.Option(None, "--query", "-q", help="Filter by package name, label, or description."),
    as_json: bool = _JSON,
    api_url: Optional[str] = _API_URL,
    org: Optional[str] = _ORG,
) -> None:
    """List curated solvers and Python libraries available for project kernels."""
    client = _get_client(api_url=api_url, org=org)
    items = client.list_package_catalog()
    if category:
        items = [p for p in items if p.category.lower() == category.lower()]
    if query:
        needle = query.lower()
        items = [
            p for p in items
            if needle in p.name.lower() or needle in p.label.lower() or needle in p.description.lower()
        ]
    if as_json:
        _emit_json([json_out.package_catalog(p) for p in items])
        return
    if not items:
        console.print("No matching kernel packages found.")
        return
    table = Table("name", "label", "category", "default", "description")
    table.columns[0].no_wrap = True
    for p in items:
        default_label = "yes" if p.default_in_base else (f"kernel:{p.requires_kernel_family}" if p.requires_kernel_family else "optional")
        table.add_row(_cell(p.name), _cell(p.label), _cell(p.category), _cell(default_label), _cell(p.description))
    console.print(table)


@packages_app.command("list")
@_handle_errors
def packages_list(
    ref: Optional[str] = typer.Option(None, "--ref", help="Git ref (branch, tag, or commit). Defaults to the live branch."),
    project: Optional[str] = _PACKAGES_PROJECT,
    as_json: bool = _JSON,
    api_url: Optional[str] = _API_URL,
    org: Optional[str] = _ORG,
) -> None:
    """Show the project's configured kernel and active `[packages]`."""
    project_id = _resolve_project(project, api_url=api_url, org=org)
    client = _get_client(api_url=api_url, org=org)
    cfg = client.get_project_packages(project_id, ref=ref)
    if as_json:
        _emit_json(json_out.project_packages(cfg))
        return
    mode = "custom ([packages] in harumi.toml)" if cfg.customized else "default kernel image"
    console.print(f"Kernel: [bold]{escape(cfg.kernel_spec)}[/bold]  |  Mode: [bold]{escape(mode)}[/bold]  |  Ref: {escape(cfg.ref)}")
    if not cfg.packages:
        console.print("[dim]No packages selected (isolated bare Python environment).[/dim]")
        return
    for pkg in cfg.packages:
        console.print(f"  • {escape(pkg)}")


@packages_app.command("add")
@_handle_errors
def packages_add(
    package: list[str] = typer.Argument(..., help=_PACKAGE_NAMES_HELP),
    kernel: Optional[str] = typer.Option(None, "--kernel", "-k", help="Also set `[run].kernel` in harumi.toml."),
    branch: Optional[str] = typer.Option(None, "--branch", "-b", help="Branch to commit to (defaults to live branch)."),
    message: Optional[str] = typer.Option(None, "--message", "-m", help="Commit message."),
    project: Optional[str] = _PACKAGES_PROJECT,
    as_json: bool = _JSON,
    api_url: Optional[str] = _API_URL,
    org: Optional[str] = _ORG,
) -> None:
    """Add catalog packages to the current selection and commit `harumi.toml`."""
    project_id = _resolve_project(project, api_url=api_url, org=org)
    client = _get_client(api_url=api_url, org=org)
    current = client.get_project_packages(project_id, ref=branch)
    merged = list(current.packages)
    for raw in package:
        canon = _canonical_pkg_name(raw)
        merged = [p for p in merged if _canonical_pkg_name(p) != canon]
        merged.append(raw.strip())
    res = client.update_project_packages(
        project_id,
        packages=merged,
        kernel_spec=kernel,
        branch=branch,
        commit_message=message,
    )
    if as_json:
        _emit_json(json_out.project_packages_update(res))
        return
    console.print(
        f"[bold green]Updated[/bold green] kernel [bold]{escape(res.kernel_spec)}[/bold] "
        f"({len(res.packages)} packages) on [bold]{escape(res.branch)}[/bold]."
    )


@packages_app.command("rm")
@_handle_errors
def packages_rm(
    package: list[str] = typer.Argument(..., help="One or more package names to remove."),
    kernel: Optional[str] = typer.Option(None, "--kernel", "-k", help="Also set `[run].kernel` in harumi.toml."),
    branch: Optional[str] = typer.Option(None, "--branch", "-b", help="Branch to commit to (defaults to live branch)."),
    message: Optional[str] = typer.Option(None, "--message", "-m", help="Commit message."),
    project: Optional[str] = _PACKAGES_PROJECT,
    as_json: bool = _JSON,
    api_url: Optional[str] = _API_URL,
    org: Optional[str] = _ORG,
) -> None:
    """Remove packages from `[packages]` and commit `harumi.toml`."""
    project_id = _resolve_project(project, api_url=api_url, org=org)
    client = _get_client(api_url=api_url, org=org)
    current = client.get_project_packages(project_id, ref=branch)
    drop = {_canonical_pkg_name(p) for p in package}
    kept = [p for p in current.packages if _canonical_pkg_name(p) not in drop]
    if len(kept) == len(current.packages):
        _fail("None of the specified packages are currently active in this project.")
        return
    res = client.update_project_packages(
        project_id,
        packages=kept,
        kernel_spec=kernel,
        branch=branch,
        commit_message=message,
    )
    if as_json:
        _emit_json(json_out.project_packages_update(res))
        return
    console.print(
        f"[bold green]Updated[/bold green] kernel [bold]{escape(res.kernel_spec)}[/bold] "
        f"({len(res.packages)} packages) on [bold]{escape(res.branch)}[/bold]."
    )


@packages_app.command("set")
@_handle_errors
def packages_set(
    package: Optional[list[str]] = typer.Argument(None, help=_PACKAGE_NAMES_HELP),
    empty: bool = typer.Option(False, "--empty", help="Set an empty package list (isolated bare Python)."),
    kernel: Optional[str] = typer.Option(None, "--kernel", "-k", help="Also set `[run].kernel` in harumi.toml."),
    branch: Optional[str] = typer.Option(None, "--branch", "-b", help="Branch to commit to (defaults to live branch)."),
    message: Optional[str] = typer.Option(None, "--message", "-m", help="Commit message."),
    project: Optional[str] = _PACKAGES_PROJECT,
    as_json: bool = _JSON,
    api_url: Optional[str] = _API_URL,
    org: Optional[str] = _ORG,
) -> None:
    """Replace the package list with the given names (or `--empty`) and commit `harumi.toml`."""
    chosen = list(package or [])
    if empty and chosen:
        _fail("Pass package names OR --empty, not both.")
        return
    if not empty and not chosen:
        _fail("Pass at least one package name, or --empty for bare Python.")
        return
    project_id = _resolve_project(project, api_url=api_url, org=org)
    client = _get_client(api_url=api_url, org=org)
    res = client.update_project_packages(
        project_id,
        packages=chosen,
        kernel_spec=kernel,
        branch=branch,
        commit_message=message,
    )
    if as_json:
        _emit_json(json_out.project_packages_update(res))
        return
    console.print(
        f"[bold green]Set[/bold green] {len(res.packages)} package(s) on [bold]{escape(res.branch)}[/bold]."
    )


@packages_app.command("reset")
@_handle_errors
def packages_reset(
    kernel: Optional[str] = typer.Option(None, "--kernel", "-k", help="Also set `[run].kernel` in harumi.toml."),
    branch: Optional[str] = typer.Option(None, "--branch", "-b", help="Branch to commit to (defaults to live branch)."),
    message: Optional[str] = typer.Option(None, "--message", "-m", help="Commit message."),
    project: Optional[str] = _PACKAGES_PROJECT,
    as_json: bool = _JSON,
    api_url: Optional[str] = _API_URL,
    org: Optional[str] = _ORG,
) -> None:
    """Remove `[packages]` from `harumi.toml` so runs use the default kernel image."""
    project_id = _resolve_project(project, api_url=api_url, org=org)
    client = _get_client(api_url=api_url, org=org)
    res = client.update_project_packages(
        project_id,
        reset_packages=True,
        kernel_spec=kernel,
        branch=branch,
        commit_message=message,
    )
    if as_json:
        _emit_json(json_out.project_packages_update(res))
        return
    console.print(
        f"[bold green]Reset[/bold green] `[packages]` to the default kernel image on [bold]{escape(res.branch)}[/bold]."
    )


# ---------------------------------------------------------------------------
# Discovery commands
# ---------------------------------------------------------------------------

@app.command()
@_handle_errors
def specs(
    as_json: bool = _JSON,
    api_url: Optional[str] = _API_URL,
    org: Optional[str] = _ORG,
) -> None:
    """List the kernels a run can use: size, GPU, and which plans include them.

    Pass a kernel's name to `harumi run --kernel`, or set it as `kernel` in harumi.toml.
    """
    client = _get_client(api_url=api_url, org=org)
    specs_ = client.get_specs()
    if as_json:
        _emit_json([json_out.spec(k) for k in specs_])
        return
    if not specs_:
        console.print("No kernels are available to this workspace.")
        return
    # The name column never shrinks: it is what someone copies into --kernel, and a name
    # cut to fit is no use. The rest wrap or give way.
    # Short headers and the long label last, so the label is what wraps or gives way and
    # no header is cut ("subscription" became "subscript…" when it was a column of its own).
    table = Table("name", "cpu", "memory", "gpu", "plan", "label")
    table.columns[0].no_wrap = True
    table.columns[0].overflow = "fold"
    for spec in specs_:
        table.add_row(
            escape(spec.name),
            f"{spec.size.cpu:g}",
            escape(spec.size.memory),
            "yes" if spec.size.gpu else "no",
            "paid" if spec.subscription_required else "any",
            escape(spec.display_name),
        )
    console.print(table)
    console.print("[dim]Use one with [bold]harumi run --kernel <name>[/bold].[/dim]")


@app.command()
@_handle_errors
def examples(
    as_json: bool = _JSON,
    api_url: Optional[str] = _API_URL,
    org: Optional[str] = _ORG,
) -> None:
    """List example projects: finished Harumi projects you can start a copy of with `new --example`.

    Called blueprints until 1.0.0. The API still does (`GET /blueprints`), so that is what is asked for; only
    what a person types and reads is renamed here.
    """
    client = _get_client(api_url=api_url, org=org)
    items = client.list_blueprints()
    if as_json:
        _emit_json([json_out.blueprint(b) for b in items])
        return
    if not items:
        console.print("No examples found. [bold]harumi new <NAME>[/bold] still creates a project, from the default scaffold.")
        return

    table = Table("slug", "name", "description")
    table.columns[0].no_wrap = True  # the slug is what you copy into `new --example`
    for b in items:
        table.add_row(_cell(b.slug), _cell(b.name), _cell(b.description))
    console.print(table)
    console.print("[dim]Start a copy of one with [bold]harumi new <NAME> --example <slug>[/bold].[/dim]")


# ---------------------------------------------------------------------------
# Shared binding/remote helper
# ---------------------------------------------------------------------------

def _owner_of(project) -> tuple[Optional[str], bool]:
    """(the organization that owns `project`, whether the server said so).

    `customer_id` is `None` both for a personal project and for a response that left the field
    out; only the first may be written down as personal, or the folder would claim a workspace
    nobody told us about."""
    known = "customer_id" in getattr(project, "model_fields_set", ())
    return (project.customer_id if known else None), known


def _bind_and_configure_remote(
    project_id: str,
    repo,
    cwd: Optional[Path] = None,
    *,
    environment: str,
    customer_id: Optional[str],
    workspace_known: bool,
) -> bool:
    """Write .harumi/config.json for `project_id`/`repo` and configure the
    `harumi` git remote in the target directory (defaults to cwd), if possible.

    Shared by `link` (binding an existing checkout) and `new`/`push` (binding
    a just-created project after cloning/pushing its repo). `repo` is a
    `RepoInfo`-shaped object (owner/name/clone_url/default_branch).
    `environment` and `customer_id` (the owning organization, `None` for a
    personal project) are recorded so the folder can later say whose project
    it is; they are keyword-only so no caller can forget them.

    Returns whether the remote was actually configured — callers use this to
    decide whether it's safe to print a "you're ready to go" message.
    """
    from harumi.config import ProjectBinding, RepoBinding

    target = cwd or Path.cwd()
    binding = ProjectBinding.write(
        target,
        project_id=project_id,
        repo=RepoBinding(
            owner=repo.owner,
            name=repo.name,
            clone_url=repo.clone_url,
            default_branch=repo.default_branch,
        ),
        environment=environment,
        customer_id=customer_id,
        workspace_known=workspace_known,
    )
    console.print(
        f"Wrote [bold]{binding.config_path}[/bold] "
        f"(project={project_id}, repo={repo.owner}/{repo.name})."
    )
    console.print(f"View project: {active_platform_url()}/projects/{project_id}")

    # Configure the harumi git remote if we're inside a git repo.
    if repo_root(cwd=target) is None:
        console.print(
            "[yellow]Not inside a git repo — skipping remote setup.[/yellow]\n"
            f"Run [bold]git init[/bold] in {target}, then "
            f"[bold]harumi link --project {project_id}[/bold] again."
        )
        return False

    if not load_git_token():
        console.print(
            "[yellow]No Gitea token found — skipping remote setup.[/yellow]\n"
            "Run [bold]harumi login[/bold] to provision one."
        )
        return False

    ensure_remote(clone_url=repo.clone_url, cwd=target)
    console.print("[bold green]Remote `harumi` configured.[/bold green]")
    return True


def _pick_project(client: Client, *, action: str, flag: str = "the PROJECT_ID argument") -> Optional[str]:
    """Let the user choose one of their projects; return its id, or None if they quit.

    With no terminal this raises `NonInteractiveError`, which lists the projects
    and says to pass the id, so a script or agent learns what to type instead of
    hanging on a prompt.
    """
    projects, total = client.list_projects_with_total()
    if not projects:
        _fail("You have no projects yet. Run [bold]harumi new <NAME>[/bold] to create one.")
    projects = _recent_first(projects)
    names = _workspace_names(client) if len({p.customer_id for p in projects}) > 1 else {}
    options = [
        interactive.Option(
            p.name,
            p.id,
            hint="  ".join(
                part
                for part in (
                    _workspace_label(p, names) if names else "",
                    _ago(p.updated_at or p.created_at),
                    p.id,
                )
                if part
            ),
        )
        for p in projects
    ]
    if total > len(projects):
        console.print(f"[dim]Showing {len(projects)} of {total} projects.[/dim]")
    picked = interactive.select(
        f"Which project do you want to {action}?", options, flag=flag
    )
    return picked  # type: ignore[return-value]


# ---------------------------------------------------------------------------
# harumi link — bind an already-checked-out directory to a project
# ---------------------------------------------------------------------------

@app.command()
@_handle_errors
def link(
    project: Optional[str] = typer.Option(
        None, "--project", "-p", help="Harumi project id to bind this directory to. Pick from a list if omitted."
    ),
    api_url: Optional[str] = _API_URL,
    git_url: Optional[str] = _GIT_URL,
    org: Optional[str] = _ORG,
) -> None:
    """Bind the current directory to an existing Harumi project and configure the git remote.

    For the rare case where a project's code is already checked out by hand
    (or you're re-binding after moving the folder). Fetches the project's
    Gitea repo from harumi-api, writes .harumi/config.json, and configures
    the `harumi` git remote for HTTPS+token pushes — it does NOT fetch or
    clone the code itself.

    Starting fresh? Use `harumi new`, `harumi import`, or `harumi clone`
    instead — each of those binds automatically as part of getting you a
    working local checkout.
    """
    client = _get_client(api_url=api_url, git_url=git_url, org=org)

    if project is None:
        project = _pick_project(client, action="link this folder to", flag="--project")
        if project is None:  # backed out of the menu
            return

    console.print(f"Fetching repo for project [bold]{project}[/bold]...")
    repo = client.get_project_repo(project)
    try:
        owner, known = _owner_of(client.get_project(project))
    except ApiError:
        # The repo answered, so the project is there; only its owner is unknown. Bind anyway:
        # a binding without a workspace is filled in the first time it is used.
        owner, known = None, False

    _bind_and_configure_remote(
        project, repo, environment=client.config.environment, customer_id=owner, workspace_known=known
    )


# ---------------------------------------------------------------------------
# harumi import — turn an existing local folder into a new Harumi project
# ---------------------------------------------------------------------------

_DEFAULT_HARUMI_TOML = """\
# harumi.toml — how Harumi runs this project.
# Committed alongside your code: a run is whatever this file says, on the live branch (main).

[run]
# Command Harumi executes for each run.
command = "python main.py"

# Compute kernel: sets CPU/RAM and the solver image.
# One of: or_python_small | or_python_medium | or_python_large | or_python_xlarge
# (or a gurobi_python_* spec for licensed Gurobi solves).
kernel = "or_python_small"

[output]
# Directory Harumi collects run outputs from (defaults to "output").
# Write output/output.json here to populate dashboard/*.toml widgets and [[output.kpi]].
dir = "output"

# [[output.kpi]]
# Optional KPIs read from output/output.json for comparing runs and branches.
# key       = "objective"       # dotted path into output/output.json
# label     = "Total cost"      # optional; defaults to key
# direction = "min"             # min | max | none
# unit      = "USD"             # optional
# primary   = true              # at most one; decides the winner

# [[inputs]]
# Optional typed run parameters exposed in dashboard controls and the Run dialog.
# Scalar values are written to inputs/params.json and $HARUMI_INPUT_<NAME>.
# name    = "demand_multiplier" # number|integer|boolean|enum|string|date|json|file|table
# type    = "number"
# default = 1.0
# min     = 0.5
# max     = 2.0

# [app]
# App (Streamlit) entrypoint, served from the live branch.
# entrypoint = "app.py"

# [datasource]
# Read-only SQL materialized to CSVs (default data/<name>.csv) before each run.
# dir = "data"
#
# [[datasource.query]]
# name       = "shifts"                      # -> data/shifts.csv
# datasource = "AFM"                         # a connection configured on the project
# query      = "SELECT id, start_at FROM shifts"
"""


def _ensure_scaffold(folder: Path) -> None:
    """Write a minimal `harumi.toml` into `folder` if one isn't already there.

    `harumi import` force-pushes the folder as-is, overwriting whatever
    scaffold `POST /projects` seeded server-side — so, unlike `harumi new`,
    a pushed project has no run manifest unless the folder already had one.
    Without this, the very first `harumi run` afterward fails with a missing
    harumi.toml, which looks like a bug rather than a documented tradeoff of
    pushing your own files over the seed.
    """
    manifest = folder / "harumi.toml"
    if manifest.exists():
        return
    manifest.write_text(_DEFAULT_HARUMI_TOML)
    console.print(
        f"[dim]No harumi.toml in {folder} — wrote a minimal one "
        "(command: python main.py, kernel: or_python_small). Edit it if your "
        "entry point is different.[/dim]"
    )


def _merge_git_repo_flat(from_git: str, dest: Path) -> None:
    """Clone `from_git` and copy its tree (minus .git) FLAT into `dest`.

    Mirrors how the legacy sandbox cloned the connected GitHub repo into the run
    working directory (next to the code), so relative imports/opens keep working.
    On a filename collision the existing (exported) file wins — it is the
    authoritative runnable artifact — and we warn.
    """
    import shutil
    import tempfile

    from harumi.git import _run  # local git subprocess runner

    with tempfile.TemporaryDirectory() as tmp:
        clone_dir = Path(tmp) / "repo"
        console.print(f"Cloning [bold]{from_git}[/bold]...")
        _run(["clone", "--depth", "1", from_git, str(clone_dir)])
        shutil.rmtree(clone_dir / ".git", ignore_errors=True)

        collisions: list[str] = []
        for src in clone_dir.rglob("*"):
            rel = src.relative_to(clone_dir)
            target = dest / rel
            if src.is_dir():
                target.mkdir(parents=True, exist_ok=True)
                continue
            if target.exists():
                collisions.append(str(rel))
                continue  # exported file wins
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, target)

    if collisions:
        console.print(
            "[yellow]Kept the existing version of "
            f"{len(collisions)} file(s) that also exist in the repo "
            f"(e.g. {', '.join(collisions[:3])}); merge manually if needed.[/yellow]"
        )


@app.command("import")
@_handle_errors
def import_project(
    path: Path = typer.Argument(
        Path("."),
        help="Folder of existing code to turn into a new project. Defaults to the current directory.",
    ),
    project_name: Optional[str] = typer.Option(
        None, "--project-name", help="Name for the new project (defaults to the folder name)."
    ),
    from_git: Optional[str] = typer.Option(
        None,
        "--from-git",
        help="Also clone this git URL (e.g. an old GitHub repo) flat into the folder before pushing.",
    ),
    bind: bool = typer.Option(
        True, "--bind/--no-bind", help="Bind the folder to the new project afterward (default: yes)."
    ),
    personal: bool = typer.Option(
        False,
        "--personal",
        help="Create in your personal workspace, ignoring the configured org.",
    ),
    yes: bool = typer.Option(
        False, "--yes", "-y", help="Don't ask for a name or confirmation: use the folder name and go."
    ),
    include_tracked_secrets: bool = typer.Option(
        False,
        "--include-tracked-secrets",
        help="Upload secret-looking files that git already tracks, or has in its history. Without a "
        "terminal, or with --yes, the import stops instead.",
    ),
    api_url: Optional[str] = _API_URL,
    git_url: Optional[str] = _GIT_URL,
    org: Optional[str] = _ORG,
) -> None:
    """Turn an existing local folder of code into a new Harumi project.

    Use this when you already have code on your machine (from anywhere —
    an old GitHub repo, a colleague's zip, a script you've been iterating
    on locally) and want to move it into Harumi. Creates a project, then
    force-pushes the folder's contents as the repo's first commit — this
    intentionally overwrites the server-seeded scaffold, so if the folder
    has no `harumi.toml` one is written for you before pushing.

    First it shows what would be uploaded. Virtual environments, `node_modules`
    and files that look like secrets (`.env`, `*.pem`, `*.key`) are left out,
    and at a terminal you are asked for a name and to confirm.

    Starting with nothing at all? Use `harumi new <NAME>` instead — it
    clones the seeded scaffold rather than overwriting it.
    """
    _push_impl(
        path=path,
        project_name=project_name,
        from_git=from_git,
        bind=bind,
        personal=personal,
        assume_yes=yes,
        include_tracked_secrets=include_tracked_secrets,
        api_url=api_url,
        git_url=git_url,
        org=org,
    )


def _print_import_plan(folder: Path, plan: ImportPlan) -> None:
    """What an import is about to upload and what it leaves out, in a few lines."""
    history = (
        f", plus {plan.history_commits} commit{'' if plan.history_commits == 1 else 's'} of git history"
        if plan.history_commits
        else ""
    )
    console.print(
        f"Importing [bold]{escape(str(folder))}[/bold]: [bold]{plan.files}[/bold] "
        f"file{'' if plan.files == 1 else 's'}, {_format_bytes(plan.total_bytes)}{history}."
    )
    left_out = [f"{escape(d)}/ ({n} file{'' if n == 1 else 's'})" for d, n in plan.skipped_dirs]
    if plan.skipped_secrets:
        left_out.append("files that look like secrets: " + ", ".join(escape(f) for f in plan.skipped_secrets[:5]))
        if len(plan.skipped_secrets) > 5:
            left_out[-1] += f" and {len(plan.skipped_secrets) - 5} more"
    if left_out:
        console.print("[dim]Left out: " + "; ".join(left_out) + ".[/dim]")
    if plan.skipped_secrets:
        console.print("[dim]API keys belong in [bold]harumi secrets set NAME[/bold], not in the code.[/dim]")
    big = [(f, n) for f, n in plan.largest if n >= LARGE_FILE_BYTES]
    if big:
        console.print(
            "[yellow]Large files make the upload slow:[/yellow] "
            + ", ".join(f"{escape(f)} ({_format_bytes(n)})" for f, n in big)
            + ". Data files usually belong in [bold]harumi files put[/bold]."
        )
    if plan.included_secrets:
        console.print(
            "[bold yellow]Heads-up:[/bold yellow] "
            + ", ".join(escape(f) for f in plan.included_secrets[:5])
            + " looks like a secret, but git already tracks it, so it [bold]will be uploaded[/bold]"
            + (" with its history" if plan.history_commits else "")
            + ". Stop here if that is not what you want, and remove it from git first "
            "([bold]git rm --cached <file>[/bold])."
        )
    in_history_only = [f for f in plan.history_secrets if f not in plan.included_secrets]
    if in_history_only:
        console.print(
            "[bold yellow]Heads-up:[/bold yellow] your git history contains "
            + ", ".join(escape(f) for f in in_history_only[:5])
            + (f" and {len(in_history_only) - 5} more" if len(in_history_only) > 5 else "")
            + ". It is not in your files any more, but the history is [bold]uploaded as it is[/bold], "
            "so anyone with access to the project could read it. Rotate that secret, or start from a clean copy "
            "of the folder without the .git folder."
        )


def _ask_project_name(default: Optional[str]) -> str:
    """Ask for a name; a blank answer is asked again rather than sent to the server."""
    while True:
        name = (typer.prompt("Project name", default=default) if default else typer.prompt("Project name")).strip()
        if name:
            return name
        console.print("A project needs a name.")


def _push_impl(
    *,
    path: Path,
    project_name: Optional[str],
    from_git: Optional[str],
    bind: bool,
    personal: bool,
    api_url: Optional[str],
    git_url: Optional[str],
    org: Optional[str],
    assume_yes: bool = False,
    include_tracked_secrets: bool = False,
) -> None:
    """Body of `harumi import`, factored out so `harumi start` can call it
    directly without going through Typer's CLI-parsing machinery (whose
    `Option`/`Argument` defaults are sentinel objects, not the real
    defaults, when a decorated command function is called as plain Python).
    """
    folder = path.resolve()
    if not folder.is_dir():
        _fail(f"Not a directory: {folder}")

    linked = folder / ".harumi" / "config.json"
    if linked.exists():
        binding = ProjectBinding.load(folder)
        which = f" ({binding.project_id})" if binding else ""
        _fail(
            f"{folder} is already a Harumi project{which}, and `harumi import` always creates a "
            "[bold]new[/bold] one.\n"
            "To send your changes to this project, commit and run [bold]git push harumi <branch>[/bold]; "
            "to just run them, use [bold]harumi run[/bold].\n"
            "If you really want a second project from this folder, delete its .harumi folder first."
        )

    client = _get_client(api_url=api_url, git_url=git_url, org=org)
    # Before the merge and scaffold below change the user's folder.
    _require_entitled_workspace(client, None if personal else client.config.org_id)

    if from_git:
        _merge_git_repo_flat(from_git, folder)

    # The summary has to count what will really be pushed, which includes the
    # harumi.toml written below. So preview with the file counted in, and only
    # write it once the user has agreed.
    plan = plan_import(folder)
    needs_manifest = not (folder / "harumi.toml").exists()
    if needs_manifest:
        plan.files += 1
        plan.total_bytes += len(_DEFAULT_HARUMI_TOML.encode())
    _print_import_plan(folder, plan)
    can_ask = interactive.is_interactive() and not assume_yes
    at_risk = sorted({*plan.included_secrets, *plan.history_secrets})
    if at_risk and not can_ask and not include_tracked_secrets:
        # Nobody to say no: --yes is consent to "go ahead", not to publish a credential.
        _fail(
            "Not importing: git already has " + ", ".join(escape(f) for f in at_risk[:5])
            + (f" and {len(at_risk) - 5} more" if len(at_risk) > 5 else "")
            + ", which look like secrets, and they would be uploaded.\n"
            "Remove them from git ([bold]git rm --cached <file>[/bold]) and rotate them, or, "
            "if you really want them uploaded, run again with [bold]--include-tracked-secrets[/bold]."
        )
    name = project_name or folder.name
    if can_ask:
        if project_name is None:
            name = _ask_project_name(folder.name)
        if not typer.confirm(
            "Create the project and upload these files?", default=not at_risk
        ):
            console.print("Nothing was created.")
            return

    _ensure_scaffold(folder)

    console.print(f"Creating project [bold]{escape(name)}[/bold]...")
    project = client.create_project(name, personal=personal)
    console.print(
        f"[bold green]Created[/bold green] project [bold]{escape(project.name)}[/bold] (id={project.id})."
    )
    _print_project_workspace(project.customer_id)

    if project.repo is None:
        console.print(
            "[yellow]No Gitea repo was provisioned for this project "
            "(Harumi Git may not be configured on this backend); nothing pushed.[/yellow]"
        )
        return

    repo = project.repo
    git_token = load_git_token()
    if not git_token:
        console.print(
            "[yellow]No Gitea token found — can't push.[/yellow] "
            "Run [bold]harumi login[/bold], then push manually from the folder."
        )
        return

    username = load_git_username()
    if not username:
        _fail(
            "No Gitea username on file. Run [bold]harumi login[/bold] again to "
            "re-provision your Gitea credentials, then retry."
        )

    console.print("Pushing your code...")
    push_folder(
        folder,
        clone_url=repo.clone_url,
        branch=repo.default_branch,
        message="Push local project",
        exclude=import_excludes(),
    )
    console.print(f"[bold green]Pushed[/bold green] to Harumi ({repo.default_branch}).")

    if not bind:
        console.print(f"View project: {active_platform_url()}/projects/{project.id}")
        return

    owner, known = _owner_of(project)
    if _bind_and_configure_remote(
        project.id, repo, cwd=folder, environment=client.config.environment, customer_id=owner, workspace_known=known
    ):
        _next_steps(folder)


# ---------------------------------------------------------------------------
# harumi new — create a project from nothing and clone its scaffold locally
# ---------------------------------------------------------------------------

@app.command()
@_handle_errors
def new(
    name: Optional[str] = typer.Argument(None, help="Project name. Asked for at a terminal if omitted."),
    dir: Optional[Path] = typer.Option(
        None, "--dir", help="Local directory to clone the new project into. Defaults to ./<slugified-name>."
    ),
    customer_id: Optional[str] = typer.Option(
        None,
        "--customer-id",
        help="Organization id to create the project under. Defaults to the configured org.",
    ),
    personal: bool = typer.Option(
        False,
        "--personal",
        help="Create in your personal workspace, ignoring the configured org.",
    ),
    example: Optional[str] = typer.Option(
        None, "--example", help="Start from a copy of this example (a slug from `harumi examples`, optional)."
    ),
    blueprint: Optional[str] = typer.Option(
        None, "--blueprint", hidden=True, help="Removed in 1.1.0: use --example. (Examples were called blueprints.)"
    ),
    no_clone: bool = typer.Option(
        False,
        "--no-clone",
        help="Only create the project: don't clone or bind anything locally (for scripts).",
    ),
    api_url: Optional[str] = _API_URL,
    git_url: Optional[str] = _GIT_URL,
    org: Optional[str] = _ORG,
) -> None:
    """Create a brand-new Harumi project and clone its scaffold locally.

    Use this when you have nothing yet. Creates the project (which
    provisions a Harumi Git repo pre-seeded with a runnable `harumi.toml` +
    `main.py` + `dashboard.toml`, or a copy of an example if `--example` is
    given), then clones that repo into a local directory and binds it — so
    `harumi run` works immediately, no manual push required.

    Already have code you want to bring in instead? Use `harumi import`.
    Project already exists in Harumi (web app or a teammate made it)? Use
    `harumi clone <PROJECT_ID>`.
    """
    if blueprint:
        # Still parsed, so a script that passes it gets the answer instead of click's "No such option", and nothing
        # is created first.
        _fail(
            f"`harumi new --blueprint` was removed in {_removal_version('harumi new --blueprint')}. "
            f"Use: {escape(_RETIRED['harumi new --blueprint'])}"
        )
    if name is None:
        if not interactive.is_interactive():
            _fail("Give the project a name: [bold]harumi new \"My Project\"[/bold].")
        name = typer.prompt("Project name")
    _new_impl(
        name=name,
        dir=dir,
        customer_id=customer_id,
        personal=personal,
        blueprint=example,
        clone=not no_clone,
        api_url=api_url,
        git_url=git_url,
        org=org,
    )


def _require_entitled_workspace(client, customer_id: Optional[str]) -> None:
    """Stop before creating anything when the target workspace has no plan.

    `customer_id=None` is the personal workspace. Advisory only: skipped when
    the paywall is off or the lookup fails (an older server without
    `GET /billing/entitlement/me`, an outage) — `POST /projects` still answers
    402 then.
    """
    try:
        ent = client.get_entitlement()
    except ApiError:
        return
    if not ent.paywall_enabled:
        return
    if customer_id is None:
        if ent.personal.active:
            return
        message = "Your personal workspace doesn't have an active plan.\n" + _paywall_hint(
            ent.personal.reason or "no_subscription"
        )
        entitled_org = next((o for o in ent.organizations if o.active), None)
        if entitled_org is not None:
            message += (
                f"\nOr create it in {escape(entitled_org.name or entitled_org.customer_id)}: "
                f"[bold]harumi org use {escape(entitled_org.customer_id)}[/bold]"
            )
        _fail(message)
    org = next((o for o in ent.organizations if o.customer_id == customer_id), None)
    if org is not None and not org.active:
        _fail(
            f"Organization {escape(org.name or customer_id)} doesn't have an active plan yet.\n"
            + _paywall_hint(org.reason or "org_not_subscribed")
        )


def _checked_example(client, slug: Optional[str]) -> Optional[str]:
    """The example's slug to send, or a refusal that names the nearest real one.

    harumi-api already checks the slug before it writes anything, so a typo never leaves a project behind; what
    it sends back is `HTTP 400`. This asks first, so the message can say what exists. It is advisory: if the list
    cannot be read, the slug goes through and the server decides. The list's own spelling is sent, so
    `Vehicle-Routing` finds `vehicle-routing`.
    """
    if not slug:
        return slug
    try:
        known = [b.slug for b in client.list_blueprints()]
    except CredentialsLockError:
        raise
    except (ApiError, HarumiError):
        return slug
    by_lower = {k.lower(): k for k in known}
    if slug.lower() in by_lower:
        return by_lower[slug.lower()]
    close = difflib.get_close_matches(slug.lower(), list(by_lower), n=1, cutoff=0.6)
    hint = f" Did you mean {escape(by_lower[close[0]])}?" if close else ""
    _fail(f"There is no example called {escape(repr(slug))}.{hint} See them with [bold]harumi examples[/bold].")
    return slug


def _new_impl(
    *,
    name: str,
    dir: Optional[Path],
    customer_id: Optional[str],
    personal: bool,
    blueprint: Optional[str],
    api_url: Optional[str],
    git_url: Optional[str],
    org: Optional[str],
    clone: bool = True,
) -> None:
    """Body of `harumi new` — see `_push_impl` for why this is factored out."""
    if personal and customer_id:
        _fail("--personal and --customer-id are mutually exclusive. Pass only one.")
    if not clone and dir is not None:
        _fail("--dir only applies when cloning. Drop --no-clone, or drop --dir.")

    client = _get_client(api_url=api_url, git_url=git_url, org=org)
    blueprint = _checked_example(client, blueprint)
    _require_entitled_workspace(client, None if personal else (customer_id or client.config.org_id))

    console.print(f"Creating project [bold]{escape(name)}[/bold]...")
    project = client.create_project(
        name, customer_id=customer_id, blueprint=blueprint, personal=personal
    )
    console.print(f"[bold green]Created[/bold green] project [bold]{escape(project.name)}[/bold] (id={project.id}).")
    _print_project_workspace(project.customer_id)

    if not clone:
        console.print(f"Clone it locally: [bold]harumi clone {project.id}[/bold]")
        return

    if project.repo is None:
        console.print(
            "[yellow]No Gitea repo was provisioned for this project "
            "(Harumi Git may not be configured on this backend).[/yellow]"
        )
        return

    dest = (dir or Path.cwd() / _slugify(project.name)).resolve()
    if dest.exists() and (not dest.is_dir() or any(dest.iterdir())):
        _fail(f"{dest} already exists and isn't empty. Pass --dir to clone somewhere else.")

    owner, known = _owner_of(project)
    _clone_and_bind(
        project.id, project.repo, dest,
        environment=client.config.environment, customer_id=owner, workspace_known=known,
    )


# ---------------------------------------------------------------------------
# harumi clone — fetch an existing Harumi project's code locally
# ---------------------------------------------------------------------------

def _clone_and_bind(
    project_id: str, repo, dest: Path, *, environment: str, customer_id: Optional[str], workspace_known: bool
) -> None:
    """Clone `repo` into `dest`, then bind `dest` to `project_id`.

    Shared by `new` (a repo it just created) and `clone` (a repo that
    already existed). Requires a Gitea token/username on file — `harumi
    login` provisions both. A missing credential is a warning, not a
    failure: the project itself was already created/exists server-side by
    the time this runs, so this mirrors `_push_impl`'s convention for the
    same precondition rather than reporting what looks like a failed
    project creation.
    """
    git_token = load_git_token()
    if not git_token:
        console.print(
            "[yellow]No Gitea token found — can't clone.[/yellow] "
            "Run [bold]harumi login[/bold], then [bold]harumi clone "
            f"{project_id}[/bold] to try again."
        )
        return

    username = load_git_username()
    if not username:
        console.print(
            "[yellow]No Gitea username on file — can't clone.[/yellow] "
            "Run [bold]harumi login[/bold] again to re-provision your Gitea "
            f"credentials, then [bold]harumi clone {project_id}[/bold] to try again."
        )
        return

    console.print(f"Cloning into [bold]{dest}[/bold]...", soft_wrap=True)
    clone_repo(clone_url=repo.clone_url, dest=dest)

    if _bind_and_configure_remote(
        project_id, repo, cwd=dest, environment=environment, customer_id=customer_id, workspace_known=workspace_known
    ):
        _next_steps(dest)


@app.command()
@_handle_errors
def clone(
    project: Optional[str] = typer.Argument(
        None,
        help="Harumi project id to clone (see `harumi projects list`). Pick from a list if omitted.",
    ),
    dir: Optional[Path] = typer.Option(
        None, "--dir", help="Local directory to clone into. Defaults to ./<slugified-project-name>."
    ),
    api_url: Optional[str] = _API_URL,
    git_url: Optional[str] = _GIT_URL,
    org: Optional[str] = _ORG,
) -> None:
    """Fetch an existing Harumi project's code onto your machine.

    Use this for a project that already exists in Harumi — created via the
    web app, by a teammate, or in an earlier session — and binds the clone
    so `harumi run` works right away. Leave the id out to pick from your
    projects, or find one with [bold]harumi projects list[/bold].
    """
    _clone_impl(project=project, dir=dir, api_url=api_url, git_url=git_url, org=org)


def _clone_impl(
    *,
    project: Optional[str],
    dir: Optional[Path],
    api_url: Optional[str],
    git_url: Optional[str],
    org: Optional[str],
) -> None:
    """Body of `harumi clone` — see `_push_impl` for why this is factored out."""
    client = _get_client(api_url=api_url, git_url=git_url, org=org)

    if project is None:
        project = _pick_project(client, action="clone")
        if project is None:  # the user backed out of the menu
            return

    console.print(f"Fetching repo for project [bold]{project}[/bold]...")
    repo = client.get_project_repo(project)

    proj = client.get_project(project)
    dest = (dir or Path.cwd() / _slugify(proj.name)).resolve()
    if dest.exists() and (not dest.is_dir() or any(dest.iterdir())):
        _fail(f"{dest} already exists and isn't empty. Pass --dir to clone somewhere else.")

    owner, known = _owner_of(proj)
    _clone_and_bind(
        project, repo, dest, environment=client.config.environment, customer_id=owner, workspace_known=known
    )


# ---------------------------------------------------------------------------
# harumi start — the one entry point for "how do I begin"
# ---------------------------------------------------------------------------

def _ask_upload_workspace(client) -> Optional[tuple[bool, Optional[str]]]:
    """Ask which workspace to upload into (an organization or personal), if there is a choice.

    Returns ``(personal, org_id)`` or ``None`` if the user backed out. When the
    account belongs to no organizations (or the list cannot be fetched), personal
    is the only workspace so nothing is asked.
    """
    list_orgs = getattr(client, "list_organizations", None)
    if list_orgs is None:
        return False, None
    try:
        orgs = list_orgs()
    except (CredentialsLockError, NotAuthenticatedError, ApiUnreachableError):
        raise
    except HarumiError:
        return False, None
    if not orgs:
        return False, None

    current_org = client.config.org_id
    default_value = (
        current_org
        if current_org and any(o.id == current_org for o in orgs)
        else PERSONAL_WORKSPACE
    )
    if interactive.is_interactive():
        picked = interactive.select(
            "Which workspace do you want to upload to?",
            _workspace_options(orgs),
            default=default_value,
        )
        if picked is None:
            return None
    else:
        console.print("[bold]Which workspace do you want to upload to?[/bold]\n")
        for idx, org in enumerate(orgs, 1):
            role = org.role_name or org.role
            suffix = f" ({role})" if role else ""
            console.print(f"  {idx}. {escape(_printable(org.business_name))}{suffix}")
        personal_num = len(orgs) + 1
        console.print(f"  {personal_num}. Personal workspace")
        valid = {str(idx): org.id for idx, org in enumerate(orgs, 1)}
        valid[str(personal_num)] = PERSONAL_WORKSPACE
        default_num = next(
            (str(idx) for idx, org in enumerate(orgs, 1) if org.id == current_org),
            str(personal_num),
        )
        picked_num = ""
        while picked_num not in valid:
            picked_num = typer.prompt(f"Workspace (1-{personal_num})", default=default_num)
        picked = valid[picked_num]

    if picked == PERSONAL_WORKSPACE:
        return True, None
    return False, str(picked)


@app.command()
@_handle_errors
def start() -> None:
    """Not sure where to begin? Answer a question or two and it runs the right command.

    Equivalent to picking one of `harumi new`, `harumi import`, or
    `harumi clone` yourself — this just asks the question first.
    """
    if not auth.has_session():
        # Before the questions: answering three of them only to be told to log in is a waste.
        raise NotAuthenticatedError(environment=active_environment())
    if interactive.is_interactive():
        choice = interactive.select(
            "What do you have?",
            [
                interactive.Option("Nothing yet", "1", hint="start a brand-new project"),
                interactive.Option("A folder of code on this machine", "2", hint="bring it into Harumi"),
                interactive.Option("A project that already exists in Harumi", "3", hint="get its code here"),
            ],
        )
        if choice is None:
            return  # backed out of the menu
    else:
        console.print("[bold]What do you have?[/bold]\n")
        console.print("  1. Nothing yet — start a brand-new project")
        console.print("  2. A folder of code on this machine — bring it into Harumi")
        console.print("  3. A project that already exists in Harumi — get its code here")
        choice = ""
        while choice not in {"1", "2", "3"}:
            choice = typer.prompt("Choice (1/2/3)")

    if choice == "1":
        # Creating a project in the configured org (or Personal): check
        # that workspace before asking for a name. Cloning (3) stays open:
        # a read-only project can still be fetched.
        client = _get_client()
        _require_entitled_workspace(client, client.config.org_id)
        name = _ask_project_name(None)
        _new_impl(
            name=name,
            dir=None,
            customer_id=None,
            personal=False,
            blueprint=None,
            api_url=None,
            git_url=None,
            org=None,
        )
    elif choice == "2":
        path_str = typer.prompt("Path to the folder", default=".")
        client = _get_client()
        workspace = _ask_upload_workspace(client)
        if workspace is None:
            return
        personal, chosen_org = workspace
        _push_impl(
            path=Path(path_str),
            project_name=None,
            from_git=None,
            bind=True,
            personal=personal,
            api_url=None,
            git_url=None,
            org=chosen_org,
        )
    else:
        _clone_impl(project=None, dir=None, api_url=None, git_url=None, org=None)


# ---------------------------------------------------------------------------
# harumi projects
# ---------------------------------------------------------------------------

projects_app = _typer(help="List and manage Harumi projects (create one with `harumi new`).")
app.add_typer(projects_app, name="projects")


@projects_app.command("list")
@_handle_errors
def projects_list(
    as_json: bool = _JSON,
    api_url: Optional[str] = _API_URL,
    org: Optional[str] = _ORG,
    limit: Optional[int] = typer.Option(
        None, "--limit", "-n", min=1, help="Show only the most recently updated N projects."
    ),
) -> None:
    """List your projects, most recently updated first."""
    client = _get_client(api_url=api_url, org=org)
    projects, total = client.list_projects_with_total()
    if as_json:
        ordered = _recent_first(projects)
        _emit_json([json_out.project(p) for p in (ordered[:limit] if limit else ordered)])
        if len(projects) < total:
            err_console.print(f"[yellow]Showing {len(projects)} of {total} projects; the rest could not be fetched.[/yellow]")
        return
    if not projects:
        console.print("No projects found.")
        return

    projects = _recent_first(projects)
    shown = projects[:limit] if limit else projects
    names = _workspace_names(client) if len({p.customer_id for p in projects}) > 1 else {}

    columns = ["id", "name", "updated"] + (["workspace"] if names else []) + ["kernel_spec", "role"]
    table = Table(*columns)
    # The project id goes straight to `projects get`, `clone`, `link` and `--project`, so it is never cut or
    # wrapped; the name and the rest give way around it, and below the width where they cannot, each
    # project is printed as a block instead (see `_print_records`).
    table.columns[0].no_wrap = True
    table.columns[0].overflow = "fold"
    rows = []
    for p in shown:
        row = [_cell(p.id), _cell(p.name), _cell(_ago(p.updated_at or p.created_at))]
        if names:
            row.append(_cell(_workspace_label(p, names)))
        row += [_cell(p.kernel_spec or ""), _cell(p.role_name or "")]
        table.add_row(*row)
        rows.append(row)
    _print_records(table, columns, rows)
    if len(shown) < total:
        console.print(
            f"[dim]Showing {len(shown)} of {total} projects, most recently updated first."
            + ("" if limit else " The rest could not be fetched.")
            + (" Drop --limit to see more." if limit and len(shown) < len(projects) else "")
            + "[/dim]"
        )


@projects_app.command("get")
@_handle_errors
def projects_get(
    project_id: Optional[str] = typer.Argument(None, help="Project id. Pick from a list if omitted."),
    as_json: bool = _JSON,
    api_url: Optional[str] = _API_URL,
    org: Optional[str] = _ORG,
) -> None:
    """Show a project: its name, where it lives, and how to open it."""
    client = _get_client(api_url=api_url, org=org)
    if project_id is None:
        if as_json:  # a menu would be written into the document
            _fail("Pass the project id: [bold]harumi projects get <id> --json[/bold]. Find it with [bold]harumi projects list[/bold].")
        project_id = _pick_project(client, action="show")
        if project_id is None:
            return
    p = client.get_project(project_id)
    if as_json:
        _emit_json(json_out.project(p))
        return
    names = _workspace_names(client) if p.customer_id else {}
    facts = Table.grid(padding=(0, 2))
    facts.add_column(style="dim")
    facts.add_column()
    for label, value in (
        ("Name", escape(p.name)),
        ("Id", escape(p.id)),
        ("Workspace", escape(_workspace_label(p, names))),
        ("Your role", escape(p.role_name or "")),
        ("Kernel", escape(p.kernel_spec or "")),
        ("Created", _ago(p.created_at)),
        ("Updated", _ago(p.updated_at)),
        ("Open", f"{active_platform_url()}/projects/{p.id}"),
    ):
        if value:
            facts.add_row(label, value)
    console.print(facts)


@projects_app.command("rename")
@_handle_errors
def projects_rename(
    project_id: Optional[str] = typer.Argument(None, help="Project id. Pick from a list if omitted."),
    name: Optional[str] = typer.Argument(None, help="New project name. Asked for if omitted."),
    api_url: Optional[str] = _API_URL,
    org: Optional[str] = _ORG,
) -> None:
    """Rename a project."""
    client = _get_client(api_url=api_url, org=org)
    if project_id is None:
        project_id = _pick_project(client, action="rename")
        if project_id is None:
            return
    if name is None:
        if not interactive.is_interactive():
            _fail("Give the new name: [bold]harumi projects rename <PROJECT_ID> \"New name\"[/bold].")
        current = client.get_project(project_id).name
        name = typer.prompt("New name", default=current)
    p = client.update_project(project_id, {"name": name})
    console.print(f"[bold green]Renamed[/bold green] project to [bold]{escape(p.name)}[/bold].")


# How long a project stays in the Trash before the daily sweep deletes it. harumi-api's
# `project_trash_retention_days` (7 by default; the API does not send it to clients) and the
# web app's Trash page both use 7.
_TRASH_DAYS = 7


@projects_app.command("rm")
@_handle_errors
def projects_rm(
    project_id: Optional[str] = typer.Argument(None, help="Project id. Pick from a list if omitted."),
    yes: bool = _YES,
    api_url: Optional[str] = _API_URL,
    org: Optional[str] = _ORG,
) -> None:
    """Move a project to the Trash. You can restore it for 7 days.

    The project stops at once: its schedules are cancelled, a deployed app is shut down and its share links are removed (restoring does not bring them back).

    It stays in the Trash for 7 days. Bring it back with `harumi projects restore`; after that it is deleted for good.
    """
    if project_id is None and yes:
        # --yes skips the typed-name check, so nothing would stand between a slip in a
        # list and a deleted project. With --yes the id has to be written down.
        _fail("Say which project to move to the Trash: [bold]harumi projects rm <project id> --yes[/bold]. "
              "Find the id with [bold]harumi projects list[/bold].")
    client = _get_client(api_url=api_url, org=org)
    if project_id is None:
        # Picking is not consent: the typed-name confirmation below still applies.
        project_id = _pick_project(client, action="move to the Trash")
        if project_id is None:
            return

    if not yes:
        p = client.get_project(project_id)
        _confirm_by_typing(
            f"{p.name} goes to the Trash. It stops running now (schedules cancelled, app shut down) and its share "
            f"links are removed. You can restore it within {_TRASH_DAYS} days.",
            p.name, yes=False, noun="project name", to="move it to the Trash",
        )

    deleted = client.delete_project(project_id)
    console.print(
        f"[bold]Moved[/bold] project [bold]{escape(deleted.name)}[/bold] to the Trash. "
        "It has stopped running and its share links are removed."
    )
    console.print(
        f"Bring it back within {_TRASH_DAYS} days with [bold]harumi projects restore {escape(deleted.id)}[/bold]; "
        "after that it is deleted for good.",
        soft_wrap=True,
    )


def _trash_left(project) -> tuple[str, bool]:
    """How long a trashed project has before the server deletes it, in words, and whether it is already past that."""
    if project.deleted_at is None:
        return "", False
    deleted = project.deleted_at if project.deleted_at.tzinfo else project.deleted_at.replace(tzinfo=timezone.utc)
    left = (deleted + timedelta(days=_TRASH_DAYS) - datetime.now(timezone.utc)).total_seconds()
    if left <= 0:
        return "about to be deleted for good", True
    days = int(left // 86400)
    if days >= 1:
        return f"{days} day{'' if days == 1 else 's'} left", False
    hours = int(left // 3600)
    return (f"{hours} hour{'' if hours == 1 else 's'} left" if hours >= 1 else "less than an hour left"), False


def _trash_nearest_first(projects):
    """The project closest to being deleted for good first: it is the one you most need to see."""
    far = datetime.max.replace(tzinfo=timezone.utc)

    def key(p):
        d = p.deleted_at
        return (d if d is None or d.tzinfo else d.replace(tzinfo=timezone.utc)) or far

    return sorted(projects, key=key)


@projects_app.command("trash")
@_handle_errors
def projects_trash(
    as_json: bool = _JSON,
    api_url: Optional[str] = _API_URL,
    org: Optional[str] = _ORG,
) -> None:
    """List the projects in the Trash, and how long each has left.

    `harumi projects rm` moves a project here. It stays for 7 days and then the server deletes it for good; bring one
    back before then with `harumi projects restore`. The one closest to the end is listed first.

    The time left, and `deleted_for_good_at` in `--json`, assume the default 7-day window: the server sends when a
    project was moved here but not when it will be deleted, so this is an estimate. A server set to another window
    deletes sooner or later than shown.
    """
    client = _get_client(api_url=api_url, org=org)
    projects = _trash_nearest_first(client.list_trashed_projects())
    if as_json:
        _emit_json([json_out.trashed_project(p, days=_TRASH_DAYS) for p in projects])
        return
    if not projects:
        console.print("The Trash is empty.")
        return
    table = Table("id", "name", "moved to the Trash", "time left")
    table.columns[0].no_wrap = True
    for p in projects:
        left, past = _trash_left(p)
        table.add_row(
            _cell(p.id), _cell(p.name), _cell(_ago(p.deleted_at)), f"[red]{left}[/red]" if past else _cell(left)
        )
    console.print(table)
    console.print(
        f"[dim]Time left assumes the default {_TRASH_DAYS}-day window; the server does not say. "
        "Bring one back with [bold]harumi projects restore <id or name>[/bold].[/dim]",
        soft_wrap=True,
    )


def _match_trashed(projects, typed: str):
    """The one trashed project that `typed` names: its id, the start of its id, or its name."""
    lowered = typed.lower()
    exact = [p for p in projects if p.id == typed]
    named = [p for p in projects if p.name.lower() == lowered]
    starts = [p for p in projects if typed and p.id.startswith(typed)]
    for found in (exact, named, starts):
        if len(found) == 1:
            return found[0]
        if len(found) > 1:
            names = "\n".join(f"  {escape(p.id)}  {escape(_printable(p.name))}" for p in found[:6])
            _fail(
                f"'{escape(typed)}' matches more than one project in the Trash:\n{names}\n"
                "Give more of the id (see [bold]harumi projects trash[/bold])."
            )
    _fail(f"No project '{escape(typed)}' in the Trash. See what is there with [bold]harumi projects trash[/bold].")


@projects_app.command("restore")
@_handle_errors
def projects_restore(
    project: Optional[str] = typer.Argument(None, help="Id (or the start of it) or name of the project. Pick from the Trash if omitted."),
    api_url: Optional[str] = _API_URL,
    org: Optional[str] = _ORG,
) -> None:
    """Bring a project back from the Trash.

    Its schedules are registered again. What `projects rm` removed is not brought back: its share links, and a deployed
    app stays shut down. It never asks first: restoring undoes a delete, so there is nothing to protect.
    """
    client = _get_client(api_url=api_url, org=org)
    trashed = _trash_nearest_first(client.list_trashed_projects())
    if project is None:
        if not trashed:
            _fail("The Trash is empty: there is nothing to restore.")
        options = []
        for p in trashed:
            left, _ = _trash_left(p)
            options.append(interactive.Option(p.name, p.id, hint="  ".join(part for part in (left, p.id) if part)))
        # With no terminal this raises NonInteractiveError, which lists the choices and says to pass one.
        picked = interactive.select("Which project do you want to restore?", options, flag="the PROJECT argument")
        if picked is None:
            return
        target = _match_trashed(trashed, picked)
    else:
        target = _match_trashed(trashed, project)

    restored = client.restore_project(target.id)
    console.print(f"[bold green]Restored[/bold green] project [bold]{escape(restored.name)}[/bold] ({escape(restored.id)}).")
    console.print(
        "Its schedules are registered again. Its share links were removed when it was deleted and are not brought back: "
        "make new ones with [bold]harumi share add[/bold].",
        soft_wrap=True,
    )


# ---------------------------------------------------------------------------
# harumi run
# ---------------------------------------------------------------------------

@app.command()
@_handle_errors
@_data_on_stdout
def run(
    branch: Optional[str] = typer.Option(None, "--branch", "-b", help="Run a specific branch."),
    commit: Optional[str] = typer.Option(None, "--commit", help="Run a specific commit SHA."),
    tag: Optional[str] = typer.Option(None, "--tag", "-t", help="Run the commit a tag points at (see `harumi tags list`)."),
    command: Optional[str] = typer.Option(None, "--command", "-c", help="Override the harumi.toml command."),
    kernel: Optional[str] = typer.Option(None, "--kernel", "-k", help="Kernel to run on (see `harumi specs`), overriding harumi.toml."),
    watch: bool = typer.Option(False, "--watch", "-w", help="Block until the run finishes."),
    as_json: bool = typer.Option(
        False, "--json", help="Print the result as JSON on stdout (progress goes to stderr). Exits 1 if a watched run fails."
    ),
    quiet: bool = typer.Option(
        False, "--quiet", "-q", help="Do not list the uploaded files the run will find at inputs/ before it starts."
    ),
    output_dir: Optional[Path] = typer.Option(
        None,
        "--output-dir",
        "-o",
        hidden=True,
        help="Removed in 1.0.0: use `harumi runs download`.",
    ),
    api_url: Optional[str] = _API_URL,
    git_url: Optional[str] = _GIT_URL,
    org: Optional[str] = _ORG,
) -> None:
    """Run the project via its Harumi Git repo.

    By default, automatically pushes the working tree to a scratch branch so
    you can iterate without committing manually.  Pass --branch, --commit or
    --tag to run a specific ref instead. A tag (for example prod) is looked up
    when the run starts and the run records the commit it found, so moving the
    tag afterwards does not change that run.

    Requires a working directory produced by `harumi new`/`harumi import`/
    `harumi clone` (or `harumi link`, if the checkout already exists).
    """
    if output_dir:
        # Still parsed, so a script that passes it gets the answer instead of click's "No such option", and nothing
        # runs first: a run it would then not download is worse than an error.
        _fail(f"`harumi run --output-dir` was removed in {_removal_version('harumi run --output-dir')}. Use: {escape(_RETIRED['harumi run --output-dir'])}")
    if tag and (branch or commit):
        _fail("--tag cannot be combined with --branch or --commit: run a tag, a branch or a commit.")
    binding = ProjectBinding.load()
    if binding is None:
        _fail(
            "No Harumi project found in this directory (or any parent). "
            "Run `harumi new` to start one, `harumi clone <PROJECT_ID>` to fetch "
            "an existing one, or `harumi link --project <PROJECT_ID>` if this "
            "directory already has the project's code."
        )

    client = _get_client(api_url=api_url, git_url=git_url, org=org)
    project_id = binding.project_id  # type: ignore[union-attr]
    repo = binding.repo  # type: ignore[union-attr]

    scratch_branch: Optional[str] = None
    run_tag: Optional[str] = None

    if tag:
        # A tag names a commit on the server: nothing local to push, and the server resolves it.
        run_branch = None
        run_commit = None
        run_tag = tag
        console.print(_running_line(project_id, None, None, tag=tag))
    elif branch or commit:
        # Explicit ref — run it directly, no scratch needed.
        run_branch = branch
        run_commit = commit
        console.print(_running_line(project_id, run_branch, run_commit))
    else:
        # No explicit ref — inspect the working tree.
        dirty = is_dirty()
        unpushed = has_unpushed_commits()

        if not dirty and not unpushed:
            # Clean and pushed: run the current branch directly.
            run_branch = current_branch() or repo.default_branch
            run_commit = None
            console.print(_running_line(project_id, run_branch, None))
        else:
            # Dirty or unpushed: push a scratch branch.
            git_token = load_git_token()
            if not git_token:
                _fail(
                    "No Gitea token found. Run [bold]harumi login[/bold] to provision one."
                )

            username = load_git_username()
            if not username:
                _fail(
                    "No Gitea username on file. Run [bold]harumi login[/bold] again to "
                    "re-provision your Gitea credentials."
                )

            what = " and ".join(
                part
                for part, present in (("uncommitted changes", dirty), ("unpushed commits", unpushed))
                if present
            )
            console.print(
                f"Running project [bold]{project_id}[/bold] with your {what} "
                "[dim](sent on a temporary branch; your branches are not touched)[/dim]"
            )

            scratch_branch, _ = push_scratch(username=username)
            run_branch = scratch_branch
            run_commit = None

    if not quiet:
        _print_run_inputs(client, project_id)

    try:
        try:
            response = client.execute_project(
                project_id,
                branch=run_branch,
                commit=run_commit,
                command=command,
                kernel_spec=kernel,
                tag=run_tag,
            )
        except ApiError as exc:
            # A failed token refresh is the login's problem, not the project's, whatever
            # status it came back with.
            if exc.status_code in _RUN_REJECTED and not isinstance(exc, SessionRefreshError):
                _fail(
                    f"{_format_api_error(exc)}\n"
                    "Run [bold]harumi check[/bold] to see what is blocking this project."
                )
            if getattr(exc, "may_have_succeeded", False):
                # The request to start it was sent and the answer never came: a run may be queued.
                # Starting another would run the project twice (and spend the allowance twice).
                _fail(f"{_format_api_error(exc)}\nTo see whether a run was queued: [bold]harumi runs list[/bold]")
            raise
        run_id = response.project_run_id
        console.print(f"Queued run [bold]{run_id}[/bold]" if run_id else "Queued.")

        if not watch:
            if as_json:
                _emit_json(_run_record(run_id, response.status or "queued", watched=False))
            if run_id:
                console.print(
                    f"[dim]Check on it with [bold]harumi runs get {run_id}[/bold], "
                    "or add --watch to wait for it here.[/dim]"
                )
            return

        if not run_id:
            console.print("[yellow]No run id returned; cannot watch this run.[/yellow]")
            if as_json:
                _emit_json(_run_record(None, response.status or "queued", watched=False))
            return

        try:
            result = _watch_run(client, project_id, run_id)
        except _WatchLost:
            if as_json:
                # Not "failed": nothing is known about the run, and a pipeline must not treat it as a verdict.
                _emit_json({**_run_record(run_id, "unknown", watched=True), "note": "lost contact while watching; the run may still be going"})
            raise typer.Exit(code=1)
        if as_json:
            _emit_json(_run_record(run_id, result.status, watched=True, run=result))
        if result.succeeded:
            took = _duration(_run_duration(result))
            console.print(
                f"[bold green]Run {result.status}[/bold green]" + (f" in {took}." if took else ".")
            )
            console.print(
                f"[dim]Download its output with [bold]harumi runs download {result.id}[/bold].[/dim]"
            )
        else:
            _print_failed_run(result)
            raise typer.Exit(code=1)

    finally:
        if scratch_branch:
            delete_remote_scratch(scratch_branch)


# A server that refuses to start the run for a reason about the project (a bad
# manifest, a missing repo, a conflict) rather than about you: `harumi check` says why.
_RUN_REJECTED = {400, 404, 409, 422}
_STDERR_SHOWN = 20  # lines of a failed run's stderr shown before pointing at `runs get`


_INPUTS_SHOWN = 10  # uploaded files listed before a run; the rest are one line and `files ls`


def _upload_time(when: Optional[datetime]) -> datetime:
    """A sortable instant for an upload time: no offset means UTC, and none at all sorts oldest."""
    if when is None:
        return datetime.min.replace(tzinfo=timezone.utc)
    return when if when.tzinfo is not None else when.replace(tzinfo=timezone.utc)


def _print_run_inputs(client: Client, project_id: str) -> None:
    """Say which uploaded files the run is about to find at `inputs/`, newest first.

    They stay in storage and appear in every later run until someone runs `files rm`, so a forgotten upload can quietly
    change what the code does. This is the same data `files ls` shows. It is a courtesy, so none of it may stop a run:
    the request, the sort and the drawing are all inside the guard, and if any of them fails the run goes ahead without
    the list, since a hiccup in storage or an odd timestamp must never stop someone starting a job."""
    try:
        listing = client.list_project_files(project_id)
        files = sorted(listing.files, key=lambda x: _upload_time(x.last_modified), reverse=True)
        if not files:
            console.print("[dim]Inputs: no uploaded files, so the run reads only your code at inputs/.[/dim]")
            return
        at_least = "at least " if listing.is_truncated else ""
        lines = [f"Inputs at [bold]inputs/[/bold] ({at_least}{len(files)}):"]
        for f in files[:_INPUTS_SHOWN]:
            age = _ago(f.last_modified)
            lines.append(
                f"  {escape(_printable(f.name))}  [dim]{_format_bytes(f.size)}" + (f"  uploaded {age}" if age else "") + "[/dim]"
            )
        if len(files) > _INPUTS_SHOWN:
            lines.append(f"  [dim]and {len(files) - _INPUTS_SHOWN} more: [bold]harumi files ls[/bold][/dim]")
    except Exception:  # noqa: BLE001 - see the docstring
        return
    # Printed only once the whole list is built: a failure half-way must not leave half a list on screen.
    for line in lines:
        console.print(line, soft_wrap=True)


def _running_line(project_id: str, branch: Optional[str], commit: Optional[str], *, tag: Optional[str] = None) -> str:
    where = " ".join(
        part
        for part in (
            f"tag [bold]{escape(tag)}[/bold]" if tag else "",
            f"branch [bold]{branch}[/bold]" if branch else "",
            f"commit [bold]{commit[:8]}[/bold]" if commit else "",
        )
        if part
    )
    return f"Running project [bold]{project_id}[/bold]" + (f" on {where}" if where else "")


def _live_display_ok() -> bool:
    """Whether to animate (spinner, a line that rewrites itself).

    Needs a real TTY, not just rich's opinion: rich treats any FORCE_COLOR as
    "this is a terminal", and CI systems set it to get colour. An animation there
    would fill the build log with control codes.
    """
    try:
        return bool(console.is_terminal and console.file.isatty())
    except (AttributeError, ValueError):
        return False


def _watch_run(client: Client, project_id: str, run_id: str):
    """Wait for a run to finish, showing progress, and return it.

    At a terminal: one live line (spinner, status, time elapsed). Otherwise: one
    line each time the status changes, so a log or a pipe is not flooded.
    Ctrl-C stops the *watching*, never the run, and says how to cancel it.
    """
    import time

    from rich.live import Live
    from rich.spinner import Spinner

    from harumi.execution import DEFAULT_MAX_POLL_FAILURES, wait_for_run

    started = time.monotonic()
    state = {"status": "queued", "trouble": False}
    live = _live_display_ok()

    def on_poll(run) -> None:
        if run.status != state["status"] and not live:
            console.print(f"[dim]{_duration(time.monotonic() - started):>7}[/dim]  {run.status}")
        state["status"] = run.status
        state["trouble"] = False

    def on_poll_failure(exc) -> None:
        # Once per outage, not once per poll: the run goes on without us, and a line every few
        # seconds would bury the progress it replaces.
        if not state["trouble"] and not live:
            console.print("[yellow]Connection trouble.[/yellow] [dim]The run keeps going; trying again...[/dim]")
        state["trouble"] = True

    spinner = Spinner("dots")

    def frame():
        spinner.update(
            text=f" Run {state['status']} · {_duration(time.monotonic() - started)}  [dim](ctrl-c stops watching, not the run)[/dim]"
        )
        return spinner

    try:
        if live:
            with Live(get_renderable=frame, console=console, refresh_per_second=8, transient=True):
                return wait_for_run(
                    client.api, project_id, run_id, on_poll=on_poll,
                    max_poll_failures=DEFAULT_MAX_POLL_FAILURES, on_poll_failure=on_poll_failure,
                )
        console.print(f"Waiting for run {run_id} to finish...")
        return wait_for_run(
            client.api, project_id, run_id, on_poll=on_poll,
            max_poll_failures=DEFAULT_MAX_POLL_FAILURES, on_poll_failure=on_poll_failure,
        )
    except WatchLostError as exc:
        # The run is not known to have failed, only that we stopped hearing about it.
        console.print(
            f"\n[bold red]Lost touch with harumi-api[/bold red] while waiting. [bold]The run is probably still going.[/bold]\n"
            f"  Check on it:  [bold]harumi runs get {run_id}[/bold]\n"
            f"  Cancel it:    [bold]harumi runs cancel {run_id}[/bold]"
        )
        raise _WatchLost(run_id) from exc
    except KeyboardInterrupt:
        console.print(
            f"\nStopped watching. [bold]The run is still going.[/bold]\n"
            f"  Follow it:  [bold]harumi runs get {run_id}[/bold]\n"
            f"  Cancel it:  [bold]harumi runs cancel {run_id}[/bold]"
        )
        raise typer.Exit(code=130)


class _WatchLost(Exception):
    """Carries the run id out of `_watch_run` so `run` can report the outcome as unknown."""

    def __init__(self, run_id: str) -> None:
        super().__init__(run_id)
        self.run_id = run_id


def _print_failed_run(run) -> None:
    """The cause of a run that did not succeed, without a wall of output."""
    took = _duration(_run_duration(run))
    headline = f"Run {run.status}" + (f" after {took}" if took else "")
    if run.exit_code is not None:
        headline += f" (exit code {run.exit_code})"
    console.print(f"[bold red]{escape(headline)}.[/bold red]")
    if run.error:
        console.print(f"[bold]Error:[/bold] {escape(run.error)}")
    if run.stderr and run.stderr.strip():
        tail, hidden = _tail_lines(run.stderr, _STDERR_SHOWN)
        console.print("[dim]Last lines of stderr:[/dim]")
        console.print(escape(tail), soft_wrap=True, highlight=False)
        if hidden:
            console.print(f"[dim]({hidden} earlier lines not shown.)[/dim]")
    elif not run.error:
        console.print("[dim]No error output was captured.[/dim]")
    console.print(f"[dim]Everything it printed: [bold]harumi runs get {run.id}[/bold][/dim]")


# ---------------------------------------------------------------------------
# harumi runs
# ---------------------------------------------------------------------------

runs_app = _typer(help="List, inspect, cancel, and download project runs.")
app.add_typer(runs_app, name="runs")


@runs_app.command("list")
@_handle_errors
def runs_list(
    project: Optional[str] = typer.Option(None, "--project", "-p", help="Project id. Uses the .harumi binding if omitted; at a terminal with neither, you pick from a list."),
    as_json: bool = _JSON,
    api_url: Optional[str] = _API_URL,
    org: Optional[str] = _ORG,
    limit: Optional[int] = typer.Option(
        None, "--limit", "-n", min=1, help=f"How many of the latest runs to show (default {RUNS_SHOWN}). Use --all for every run. With --json it is every run unless you pass this."
    ),
    all_: bool = typer.Option(False, "--all", help="Show every run, however many there are."),
) -> None:
    """List runs for a project, newest first (the latest 25 unless you ask for more)."""
    if all_ and limit is not None:
        # Even `--limit 25 --all`: two ways of saying how many must not quietly disagree.
        _fail("--limit and --all are mutually exclusive. Pass only one.")
    project_id = _resolve_project(project, api_url, org)
    client = _get_client(api_url=api_url, org=org)

    runs = client.list_runs(project_id)
    if as_json:
        # The table shows the latest 25 to stay readable; a script asked for data, so it gets every run unless --limit says otherwise.
        _emit_json([json_out.run(r) for r in (runs[:limit] if limit else runs)])
        return
    if not runs:
        console.print("No runs found.")
        return

    shown = runs if all_ else runs[: limit or RUNS_SHOWN]
    # The first 8 characters of the id, which every `runs` command and `compare` accept: the whole id is
    # 36 and is what made this column shrink to "7f3a91c2-0000-…" at any width, unusable to copy.
    table = Table("id", "status", "source", "branch", "started", "took")
    table.columns[0].no_wrap = True
    for r in shown:
        table.add_row(
            _cell(r.id[:8]),
            _status_markup(r.status),  # our own markup, from a fixed set of statuses
            _cell(r.source or ""),
            _cell(_ref_label(r.git_branch, r.git_tag)),
            _run_started(r),
            _duration(_run_duration(r)),
        )
    console.print(table)
    if len(shown) < len(runs):
        console.print(
            f"[dim]Showing the latest {len(shown)} of {len(runs)} runs. "
            "Use --limit N for more, or --all for every run.[/dim]"
        )


@runs_app.command("get")
@_handle_errors
def runs_get(
    run_id: Optional[str] = typer.Argument(None, help="Run id, or the start of it (what `runs list` shows). Defaults to the project's latest run."),
    project: Optional[str] = typer.Option(None, "--project", "-p", help="Project id. Uses the .harumi binding if omitted; at a terminal with neither, you pick from a list."),
    as_json: bool = _JSON,
    api_url: Optional[str] = _API_URL,
    org: Optional[str] = _ORG,
) -> None:
    """Show one run: how it went, then everything it printed (the latest run when no id is given)."""
    project_id = _resolve_project(project, api_url, org)
    client = _get_client(api_url=api_url, org=org)

    with _pointing_to("harumi runs list"):
        r = client.get_run(project_id, _run_id(client, project_id, run_id)) if run_id else client.get_latest_run(project_id)
    if r is None:
        _fail("This project has no runs yet. Start one with [bold]harumi run --watch[/bold].")
        return
    if as_json:
        _emit_json(json_out.run(r, detail=True))
        return

    status = _status_markup(r.status) + (f" (exit code {r.exit_code})" if r.exit_code is not None else "")
    took = _duration(_run_duration(r))
    started = _run_started(r)
    facts = Table.grid(padding=(0, 2))
    facts.add_column(style="dim")
    facts.add_column()
    for label, value in (
        ("Run", escape(r.id)),
        ("Status", status),
        ("Took", took + (f"  [dim](started {started})[/dim]" if started else "") if took else (f"started {started}" if started else "")),
        (
            "Code",
            " @ ".join(p for p in (escape(_ref_label(r.git_branch, r.git_tag)), escape((r.git_commit or "")[:8])) if p),
        ),
        ("Command", escape(r.command or "")),
        ("Kernel", escape(r.kernel_spec or "")),
        ("Started by", escape(" ".join(p for p in (r.source or "", r.triggered_by or "") if p))),
    ):
        if value:
            facts.add_row(label, value)
    console.print(facts)

    for title, text in (("stdout", r.stdout), ("stderr", r.stderr)):
        if text and text.strip():
            console.print(f"\n[bold]{title}:[/bold]")
            console.print(escape(text.rstrip()), soft_wrap=True, highlight=False)
    if r.error:
        console.print(f"\n[bold red]error:[/bold red] {escape(r.error)}")

    console.print()
    if not r.finished:
        console.print(f"[dim]Still going. Cancel it with [bold]harumi runs cancel {r.id}[/bold].[/dim]")
    elif r.output_url:
        console.print(f"[dim]It left output: [bold]harumi runs download {r.id}[/bold][/dim]")


@runs_app.command("download")
@_handle_errors
def runs_download(
    run_id: Optional[str] = typer.Argument(None, help="Run id, or the start of it (what `runs list` shows). Defaults to the project's latest run."),
    output_dir: Path = typer.Option(
        Path("."), "--output-dir", "-o", help="Directory to download into. Default: current directory."
    ),
    project: Optional[str] = typer.Option(None, "--project", "-p", help="Project id. Uses the .harumi binding if omitted; at a terminal with neither, you pick from a list."),
    api_url: Optional[str] = _API_URL,
    org: Optional[str] = _ORG,
) -> None:
    """Download a run's committed output as a zip (the latest run when no id is given)."""
    from harumi.execution import download_run_output

    project_id = _resolve_project(project, api_url, org)
    client = _get_client(api_url=api_url, org=org)

    with _pointing_to("harumi runs list"):
        run = client.get_run(project_id, _run_id(client, project_id, run_id)) if run_id else client.get_latest_run(project_id)
    if run is None:
        _fail("Project has no runs yet.")
        return
    if not run.finished:
        _fail(
            f"Run {run.id} is still {run.status}; its output is ready once it finishes. "
            f"Watch it with [bold]harumi runs get {run.id}[/bold]."
        )
    if not run.output_url:
        _fail(
            f"Run {run.id} ended {run.status} without leaving any output. "
            f"See what it printed with [bold]harumi runs get {run.id}[/bold]."
        )
    zip_path = download_run_output(client.api, project_id, run, output_dir)
    try:
        size = f" ({_format_bytes(zip_path.stat().st_size)})"
    except OSError:
        size = ""
    console.print(f"Downloaded [bold]{escape(str(zip_path))}[/bold]{size}", soft_wrap=True)


@runs_app.command("cancel")
@_handle_errors
def runs_cancel(
    run_id: Optional[str] = typer.Argument(None, help="Run id, or the start of it (what `runs list` shows). Pick from the runs still going if omitted."),
    project: Optional[str] = typer.Option(None, "--project", "-p", help="Project id. Uses the .harumi binding if omitted; at a terminal with neither, you pick from a list."),
    api_url: Optional[str] = _API_URL,
    org: Optional[str] = _ORG,
) -> None:
    """Cancel a run that is still going (pick one from a list when no id is given)."""
    project_id = _resolve_project(project, api_url, org)
    client = _get_client(api_url=api_url, org=org)

    if run_id is None:
        going = [r for r in client.list_runs(project_id) if not r.finished]
        if not going:
            console.print("Nothing to cancel: no run is going right now.")
            return
        run_id = _pick_run(client, project_id, going, action="cancel", flag="the RUN_ID argument")
        if run_id is None:
            return  # backed out of the menu; choosing a run was the confirmation

    with _pointing_to("harumi runs list"):
        r = client.cancel_run(project_id, _run_id(client, project_id, run_id))
    if r.finished and r.status != "cancelled":
        console.print(f"Run {escape(r.id)} had already {_status_markup(r.status)}; there was nothing to cancel.")
        return
    console.print(f"Run [bold]{escape(r.id)}[/bold] is now {_status_markup(r.status)}.")


# ---------------------------------------------------------------------------
# harumi tags
# ---------------------------------------------------------------------------

tags_app = _typer(help="Label versions (branches or commits) with movable tags such as prod.")
app.add_typer(tags_app, name="tags")


@tags_app.command("list")
@_handle_errors
def tags_list(
    project: Optional[str] = typer.Option(None, "--project", "-p", help="Project id. Uses the .harumi binding if omitted; at a terminal with neither, you pick from a list."),
    as_json: bool = _JSON,
    api_url: Optional[str] = _API_URL,
    org: Optional[str] = _ORG,
) -> None:
    """List a project's tags and the commit each one points at."""
    project_id = _resolve_project(project, api_url, org)
    client = _get_client(api_url=api_url, org=org)

    tags = client.list_repo_tags(project_id)
    if as_json:
        _emit_json([json_out.tag(t) for t in tags])
        return
    if not tags:
        console.print("No tags yet. Add one with [bold]harumi tags set prod[/bold].")
        return
    table = Table("tag", "commit", "message")
    for t in tags:
        table.add_row(_cell(t.name), _cell((t.commit_sha or "")[:8]), _cell(t.message or ""))
    console.print(table)
    console.print("[dim]Run one with [bold]harumi run --tag NAME[/bold].[/dim]")


@tags_app.command("set")
@_handle_errors
def tags_set(
    name: str = typer.Argument(..., help="Tag name, for example prod."),
    to: Optional[str] = typer.Option(
        None, "--to", help="Branch or commit SHA to point the tag at. Default: the branch you are on (it must be pushed)."
    ),
    message: Optional[str] = typer.Option(None, "--message", "-m", help="A note stored with the tag."),
    project: Optional[str] = typer.Option(None, "--project", "-p", help="Project id. Uses the .harumi binding if omitted; at a terminal with neither, you pick from a list."),
    api_url: Optional[str] = _API_URL,
    org: Optional[str] = _ORG,
) -> None:
    """Create a tag, or move it if it already exists.

    Moving a tag changes what the runs and schedules that follow it run
    from now on. Runs already started keep the commit they resolved. A tag
    cannot have the name of a branch.
    """
    project_id = _resolve_project(project, api_url, org)

    if to is None:
        # The tag lives on the server, so it can only label what the server has.
        to = current_branch()
        if to is None:
            _fail("You are not on a branch (detached HEAD). Say what to tag: [bold]harumi tags set NAME --to BRANCH_OR_COMMIT[/bold].")
        if has_unpushed_commits():
            _fail(
                f"Branch '{escape(str(to))}' has commits the server does not have, so a tag would label older code. "
                f"Push first with [bold]git push harumi {escape(str(to))}[/bold], or say what to tag with [bold]--to[/bold]."
            )
        if is_dirty():
            console.print("[yellow]Note:[/yellow] uncommitted changes are not part of the tag; it labels the pushed commit.")

    client = _get_client(api_url=api_url, org=org)
    with _pointing_to("harumi tags list"):
        tag = client.set_repo_tag(project_id, name, to, message=message)
    console.print(
        f"[bold green]Tagged[/bold green] [bold]{escape(tag.name)}[/bold] at "
        f"[bold]{escape((tag.commit_sha or '')[:8])}[/bold] ({escape(to)})."
    )
    console.print(f"[dim]Run it with [bold]harumi run --tag {escape(tag.name)}[/bold].[/dim]")


@tags_app.command("rm")
@_handle_errors
def tags_rm(
    name: str = typer.Argument(..., help="Tag to delete."),
    yes: bool = _YES,
    project: Optional[str] = typer.Option(None, "--project", "-p", help="Project id. Uses the .harumi binding if omitted; at a terminal with neither, you pick from a list."),
    api_url: Optional[str] = _API_URL,
    org: Optional[str] = _ORG,
) -> None:
    """Delete a tag. The commits it labelled are untouched; a schedule that follows it must be changed first."""
    project_id = _resolve_project(project, api_url, org)
    _confirm(
        f"Delete tag '{_printable(name)}'? Anything that runs it by name stops working until you set it again.",
        yes=yes,
    )
    client = _get_client(api_url=api_url, org=org)
    with _pointing_to("harumi tags list"):
        client.delete_repo_tag(project_id, name)
    console.print(f"[bold red]Deleted[/bold red] tag [bold]{escape(name)}[/bold].")


# ---------------------------------------------------------------------------
# harumi issues
# ---------------------------------------------------------------------------

issues_app = _typer(help="The project's issues: its list of work, shared with the web app and the assistant.")
app.add_typer(issues_app, name="issues")

# What the user types for each status (the API's `in_progress` is spelled with a hyphen on the command line).
_ISSUE_STATUSES = {"todo": "todo", "in-progress": "in_progress", "in_progress": "in_progress", "done": "done"}
_ISSUE_STATUS_LABEL = {"todo": "to do", "in_progress": "in progress", "done": "done"}
_ISSUE_STATES = ("open", "todo", "in-progress", "done", "all")
_ISSUE_PROJECT = typer.Option(None, "--project", "-p", help="Project id. Uses the .harumi binding if omitted; at a terminal with neither, you pick from a list.")


def _issue_number(typed: str) -> int:
    """`12` or `#12` as the number it names."""
    text = typed.strip().lstrip("#")
    if not text.isdigit() or int(text) < 1:
        _fail(f"'{escape(_printable(typed))}' is not an issue number. Find it with [bold]harumi issues list[/bold].")
    return int(text)


def _issue_status(typed: str) -> str:
    status = _ISSUE_STATUSES.get(typed.strip().lower())
    if status is None:
        _fail(f"'{escape(_printable(typed))}' is not a status. Use one of: todo, in-progress, done.")
    return status  # type: ignore[return-value]


def _issue_text(
    text: Optional[str], file: Optional[str], edit: bool, *, noun: str, initial: str = ""
) -> Optional[str]:
    """The text for a body or comment from --body, --body-file (`-` is stdin) or --edit; None if none was given."""
    given = [flag for flag, on in (("--body", text is not None), ("--body-file", file is not None), ("--edit", edit)) if on]
    if len(given) > 1:
        _fail(f"Give the {noun} one way only, not {' and '.join(given)}.")
    if file is not None:
        if file == "-":
            return sys.stdin.read()
        try:
            return Path(file).read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            _fail(f"Cannot read {escape(file)}: {escape(str(exc))}")
    if edit:
        if not interactive.is_interactive():
            _fail(f"--edit needs a terminal. Pass the {noun} with [bold]--body[/bold] or [bold]--body-file[/bold] instead.")
        edited = typer.edit(initial)
        if edited is None:
            _fail(f"No {noun} saved, nothing changed.")
        return edited.rstrip("\n")
    return text


def _issue_header(issue) -> str:
    return f"#{issue.number} {_printable(issue.title)}"


def _people(users) -> str:
    return ", ".join(_printable(u.name) for u in users)


_ISSUE_BODY = typer.Option(None, "--body", "-b", help="The text, as an argument.")
_ISSUE_BODY_FILE = typer.Option(None, "--body-file", "-F", help="Read the text from a file. Use - for standard input.")
_ISSUE_EDIT = typer.Option(False, "--edit", "-e", help="Write the text in your editor.")


@issues_app.command("list")
@_handle_errors
def issues_list(
    state: str = typer.Option("open", "--state", "-s", help="open (to do and in progress), todo, in-progress, done or all."),
    label: Optional[list[str]] = typer.Option(None, "--label", "-l", help="Only issues with this label. Repeat to need several."),
    assignee: Optional[str] = typer.Option(None, "--assignee", "-a", help="Only issues assigned to this user id."),
    search: Optional[str] = typer.Option(None, "--search", "-q", help="Words in the title or text."),
    limit: int = typer.Option(30, "--limit", min=1, max=100, help="How many to show."),
    page: int = typer.Option(1, "--page", min=1, help="Which page, of --limit issues each."),
    project: Optional[str] = _ISSUE_PROJECT,
    as_json: bool = _JSON,
    api_url: Optional[str] = _API_URL,
    org: Optional[str] = _ORG,
) -> None:
    """List a project's issues, newest first."""
    state = state.strip().lower().replace("_", "-")
    if state not in _ISSUE_STATES:
        _fail(f"'{escape(_printable(state))}' is not a state. Use one of: {', '.join(_ISSUE_STATES)}.")
    project_id = _resolve_project(project, api_url, org)
    client = _get_client(api_url=api_url, org=org)

    query = dict(labels=label or None, assignee=assignee, q=search)
    if state == "todo":
        # The API cannot ask for "open without the in-progress label", so read the open list and
        # keep the to-do rows. Paging has to happen after that filter, or a page would come back
        # short (or empty) while the next one still held to-do issues.
        todo: list = []
        fetched, api_page = 0, 1
        while True:
            chunk = client.list_issues(project_id, status="open", page=api_page, per_page=100, **query)
            todo += [i for i in chunk.items if i.status == "todo"]
            fetched += len(chunk.items)
            if not chunk.items or fetched >= chunk.total:
                break
            api_page += 1
        issues = todo[(page - 1) * limit : page * limit]
        found = models.IssueList(items=issues, total=len(todo), page=page, per_page=limit)
    else:
        found = client.list_issues(
            project_id, status={"in-progress": "in_progress"}.get(state, state), page=page, per_page=limit, **query
        )
        issues = found.items
    if as_json:
        _emit_json({"total": found.total, "page": found.page, "per_page": found.per_page, "items": [json_out.issue(i) for i in issues]})
        return
    if not issues:
        console.print('Nothing here. File one with [bold]harumi issues create --title "..."[/bold].' if state == "open" and not (label or assignee or search) else "No issues match.")
        return

    table = Table("#", "status", "title", "labels", "assignees", "comments")
    table.columns[0].no_wrap = True
    table.columns[1].no_wrap = True
    for i in issues:
        title = _printable(i.title) + (" (assistant)" if i.by_assistant else "")
        table.add_row(
            _cell(i.number),
            _cell(_ISSUE_STATUS_LABEL.get(i.status, i.status)),
            _cell(title),
            _cell(", ".join(_printable(lb.name) for lb in i.labels)),
            _cell(_people(i.assignees)),
            _cell(i.comment_count),
        )
    console.print(table)
    if found.total > found.page * found.per_page:
        console.print(f"[dim]Showing {len(issues)} of {found.total}. See the next with [bold]--page {found.page + 1}[/bold].[/dim]")


@issues_app.command("view")
@_handle_errors
def issues_view(
    number: str = typer.Argument(..., help="Issue number, for example 12 or #12."),
    project: Optional[str] = _ISSUE_PROJECT,
    as_json: bool = _JSON,
    api_url: Optional[str] = _API_URL,
    org: Optional[str] = _ORG,
) -> None:
    """Show an issue and its comments."""
    n = _issue_number(number)
    project_id = _resolve_project(project, api_url, org)
    client = _get_client(api_url=api_url, org=org)

    with _pointing_to("harumi issues list"):
        issue = client.get_issue(project_id, n)
        comments = client.list_issue_comments(project_id, n)
    if as_json:
        _emit_json(json_out.issue(issue, detail=True, comments=comments))
        return

    console.print(f"[bold]{escape(_issue_header(issue))}[/bold]")
    facts = [_ISSUE_STATUS_LABEL.get(issue.status, issue.status)]
    if issue.labels:
        facts.append("labels: " + ", ".join(_printable(lb.name) for lb in issue.labels))
    if issue.assignees:
        facts.append("assigned to " + _people(issue.assignees))
    if issue.author:
        facts.append("opened by " + _printable(issue.author.name) + (" via the assistant" if issue.by_assistant else ""))
    console.print("[dim]" + escape(" · ".join(facts)) + "[/dim]")
    console.print()
    console.print(escape(_printable_block(issue.body)) if issue.body.strip() else "[dim]No description.[/dim]")
    for c in comments:
        who = _printable(c.author.name) if c.author else "someone"
        when = c.created_at.strftime("%Y-%m-%d %H:%M") if c.created_at else ""
        console.print()
        console.print(f"[bold]{escape(who)}[/bold] [dim]{escape(when)}{' via the assistant' if c.by_assistant else ''}[/dim]")
        console.print(escape(_printable_block(c.body)))


def _printable_block(text: str) -> str:
    """Multi-line text with control characters removed but its line breaks kept."""
    return "\n".join(_printable(line) for line in text.splitlines())


@issues_app.command("create")
@_handle_errors
def issues_create(
    title: str = typer.Option(..., "--title", "-t", help="One line that stands on its own."),
    body: Optional[str] = _ISSUE_BODY,
    body_file: Optional[str] = _ISSUE_BODY_FILE,
    edit: bool = _ISSUE_EDIT,
    label: Optional[list[str]] = typer.Option(None, "--label", "-l", help="A label the project has. Repeat for several."),
    assignee: Optional[list[str]] = typer.Option(None, "--assignee", "-a", help="A user id. Repeat for several."),
    status: str = typer.Option("todo", "--status", "-s", help="Start as todo, in-progress or done."),
    project: Optional[str] = _ISSUE_PROJECT,
    as_json: bool = _JSON,
    api_url: Optional[str] = _API_URL,
    org: Optional[str] = _ORG,
) -> None:
    """File an issue."""
    if not title.strip():
        _fail("The title can't be empty. Pass [bold]--title[/bold] with a line that stands on its own.")
    text = _issue_text(body, body_file, edit, noun="description")
    payload: dict = {"title": title, "body": text or "", "status": _issue_status(status)}
    if labels := [x for x in label or [] if x]:
        payload["labels"] = labels
    if assignees := [x for x in assignee or [] if x]:
        payload["assignees"] = assignees
    project_id = _resolve_project(project, api_url, org)
    client = _get_client(api_url=api_url, org=org)

    issue = client.create_issue(project_id, payload)
    if as_json:
        _emit_json(json_out.issue(issue, detail=True))
        return
    console.print(f"[bold green]Filed[/bold green] [bold]{escape(_issue_header(issue))}[/bold].")


@issues_app.command("edit")
@_handle_errors
def issues_edit(
    number: str = typer.Argument(..., help="Issue number, for example 12 or #12."),
    title: Optional[str] = typer.Option(None, "--title", "-t", help="The new title."),
    body: Optional[str] = _ISSUE_BODY,
    body_file: Optional[str] = _ISSUE_BODY_FILE,
    edit: bool = _ISSUE_EDIT,
    label: Optional[list[str]] = typer.Option(None, "--label", "-l", help="Replace the labels with these. Repeat for several; --label '' removes them all."),
    assignee: Optional[list[str]] = typer.Option(None, "--assignee", "-a", help="Replace the assignees with these user ids. --assignee '' removes them all."),
    project: Optional[str] = _ISSUE_PROJECT,
    as_json: bool = _JSON,
    api_url: Optional[str] = _API_URL,
    org: Optional[str] = _ORG,
) -> None:
    """Change an issue's title, description, labels or assignees. Only what you pass changes."""
    n = _issue_number(number)
    project_id = _resolve_project(project, api_url, org)
    client = _get_client(api_url=api_url, org=org)

    initial = ""
    if edit:
        with _pointing_to("harumi issues list"):
            initial = client.get_issue(project_id, n).body
    text = _issue_text(body, body_file, edit, noun="description", initial=initial)
    payload: dict = {}
    if title is not None:
        payload["title"] = title
    if text is not None:
        payload["body"] = text
    if label is not None:
        payload["labels"] = [x for x in label if x]
    if assignee is not None:
        payload["assignees"] = [x for x in assignee if x]
    if not payload:
        _fail("Nothing to change. Pass [bold]--title[/bold], [bold]--body[/bold], [bold]--label[/bold] or [bold]--assignee[/bold].")

    with _pointing_to("harumi issues list"):
        issue = client.update_issue(project_id, n, payload)
    if as_json:
        _emit_json(json_out.issue(issue, detail=True))
        return
    console.print(f"[bold green]Updated[/bold green] [bold]{escape(_issue_header(issue))}[/bold].")


def _set_issue_status(number: str, status: str, project, as_json, api_url, org, verb: str) -> None:
    n = _issue_number(number)
    project_id = _resolve_project(project, api_url, org)
    client = _get_client(api_url=api_url, org=org)
    with _pointing_to("harumi issues list"):
        issue = client.update_issue(project_id, n, {"status": status})
    if as_json:
        _emit_json(json_out.issue(issue))
        return
    console.print(f"[bold green]{verb}[/bold green] [bold]{escape(_issue_header(issue))}[/bold] ({_ISSUE_STATUS_LABEL.get(issue.status, issue.status)}).")


@issues_app.command("move")
@_handle_errors
def issues_move(
    number: str = typer.Argument(..., help="Issue number, for example 12 or #12."),
    status: str = typer.Option(..., "--status", "-s", help="todo, in-progress or done."),
    project: Optional[str] = _ISSUE_PROJECT,
    as_json: bool = _JSON,
    api_url: Optional[str] = _API_URL,
    org: Optional[str] = _ORG,
) -> None:
    """Move an issue to another column of the board."""
    _set_issue_status(number, _issue_status(status), project, as_json, api_url, org, "Moved")


@issues_app.command("close")
@_handle_errors
def issues_close(
    number: str = typer.Argument(..., help="Issue number, for example 12 or #12."),
    project: Optional[str] = _ISSUE_PROJECT,
    as_json: bool = _JSON,
    api_url: Optional[str] = _API_URL,
    org: Optional[str] = _ORG,
) -> None:
    """Close an issue: it moves to done."""
    _set_issue_status(number, "done", project, as_json, api_url, org, "Closed")


@issues_app.command("reopen")
@_handle_errors
def issues_reopen(
    number: str = typer.Argument(..., help="Issue number, for example 12 or #12."),
    project: Optional[str] = _ISSUE_PROJECT,
    as_json: bool = _JSON,
    api_url: Optional[str] = _API_URL,
    org: Optional[str] = _ORG,
) -> None:
    """Reopen a closed issue: it goes back to to do."""
    n = _issue_number(number)
    project_id = _resolve_project(project, api_url, org)
    client = _get_client(api_url=api_url, org=org)
    with _pointing_to("harumi issues list"):
        issue = client.get_issue(project_id, n)
        if issue.status == "done":
            issue = client.update_issue(project_id, n, {"status": "todo"})
            reopened = True
        else:
            reopened = False
    if as_json:
        _emit_json(json_out.issue(issue))
        return
    status = escape(_ISSUE_STATUS_LABEL.get(issue.status, issue.status))
    if reopened:
        console.print(f"[bold green]Reopened[/bold green] [bold]{escape(_issue_header(issue))}[/bold] ({status}).")
    else:
        console.print(f"[bold]{escape(_issue_header(issue))}[/bold] is not closed ({status}); nothing changed.")


@issues_app.command("comment")
@_handle_errors
def issues_comment(
    number: str = typer.Argument(..., help="Issue number, for example 12 or #12."),
    body: Optional[str] = _ISSUE_BODY,
    body_file: Optional[str] = _ISSUE_BODY_FILE,
    edit: bool = _ISSUE_EDIT,
    project: Optional[str] = _ISSUE_PROJECT,
    as_json: bool = _JSON,
    api_url: Optional[str] = _API_URL,
    org: Optional[str] = _ORG,
) -> None:
    """Add a comment to an issue."""
    n = _issue_number(number)
    text = _issue_text(body, body_file, edit, noun="comment")
    if text is None or not text.strip():
        _fail("Say what to comment: [bold]--body \"...\"[/bold], [bold]--body-file FILE[/bold] or [bold]--edit[/bold].")
    project_id = _resolve_project(project, api_url, org)
    client = _get_client(api_url=api_url, org=org)

    with _pointing_to("harumi issues list"):
        comment = client.create_issue_comment(project_id, n, text)
    if as_json:
        _emit_json({"id": comment.id, "issue": n, "body": comment.body, "created_at": comment.created_at.isoformat() if comment.created_at else None})
        return
    console.print(f"[bold green]Commented[/bold green] on [bold]#{n}[/bold].")


# ---------------------------------------------------------------------------
# harumi compare
# ---------------------------------------------------------------------------

_MIN_COMPARE_RUNS, _MAX_COMPARE_RUNS = 2, 4
_COMPARE_PICKER_RUNS = 25  # as many as `runs list` shows by default
_NO_VALUE = "—"


def _num(value: object) -> Optional[float]:
    """``value`` as a float, or None for anything that is not a plain number."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)


def _kpi_cell(value: object, unit: Optional[str], delta: object) -> str:
    """One KPI value for a column, with its change against the baseline when it has one.

    Plain text: the caller escapes it for rich, since a value can be any JSON the
    run's `output.json` held.
    """
    if value is None:
        return _NO_VALUE
    number = _num(value)
    text = f"{number:.4g}" if number is not None else str(value)
    if unit:
        text = f"{text} {unit}"
    change = _num(delta)
    return f"{text} ({change:+.4g})" if change is not None else text


_FIND_RUN_IDS = "Find run ids with [bold]harumi runs list[/bold], or give none at a terminal to pick them from a list."


def _pick_runs_to_compare(client: Client, project_id: str) -> Optional[list[str]]:
    """Ask for a baseline, then the runs to compare it with. None if the user backed out.

    Only runs that succeeded are offered: one still going has no output yet, and a failed
    one never will, so choosing it could only produce an empty column.
    """
    ready = _newest_runs_first([r for r in client.list_runs(project_id) if r.succeeded])[:_COMPARE_PICKER_RUNS]
    if len(ready) < _MIN_COMPARE_RUNS:
        _fail(
            "Comparing needs at least two runs that succeeded, and this project has "
            f"{'one' if ready else 'none'}. Run it again with [bold]harumi run --watch[/bold]."
        )
    flag = f"the RUN_ID arguments ({_MIN_COMPARE_RUNS} to {_MAX_COMPARE_RUNS}; the first is the baseline)"
    # With no terminal either menu raises NonInteractiveError, which `_handle_errors` prints
    # with the list of runs and `flag`, the same as `runs cancel`.
    baseline = _pick_run(client, project_id, ready, action="use as the baseline", flag=flag)
    if baseline is None:
        return None
    others = interactive.select_many(
        "Which runs do you want to compare it with?",
        [_run_option(r) for r in ready if r.id != baseline],
        at_least=_MIN_COMPARE_RUNS - 1,
        at_most=_MAX_COMPARE_RUNS - 1,
        flag=flag,
    )
    return None if not others else [baseline, *others]  # type: ignore[list-item]


def _check_compare_ids(run_ids: list[str]) -> list[str]:
    """The ids to compare, or a message about what is wrong with them."""
    ids = list(dict.fromkeys(run_ids))
    if len(ids) != len(run_ids):
        _fail(f"A run can only be compared once: one of those ids is in the list more than once. {_FIND_RUN_IDS}")
    if len(ids) < _MIN_COMPARE_RUNS:
        _fail(f"Comparing needs {_MIN_COMPARE_RUNS} to {_MAX_COMPARE_RUNS} runs, and the first is the baseline. {_FIND_RUN_IDS}")
    if len(ids) > _MAX_COMPARE_RUNS:
        _fail(f"Comparing takes at most {_MAX_COMPARE_RUNS} runs, and you gave {len(ids)}. {_FIND_RUN_IDS}")
    if any("," in run_id for run_id in ids):
        # The API takes the ids as one comma-separated parameter, so a comma would
        # silently become extra ids.
        _fail("Run ids can't contain a comma; separate them with spaces.")
    return ids


@app.command()
@_handle_errors
def compare(
    run_ids: Optional[list[str]] = typer.Argument(
        None, metavar="[RUN_ID]...", help="2-4 run ids; the first is the baseline. Pick from a list if omitted."
    ),
    project: Optional[str] = typer.Option(None, "--project", "-p", help="Project id. Uses the .harumi binding if omitted; at a terminal with neither, you pick from a list."),
    as_json: bool = typer.Option(False, "--json", help="Print the comparison as JSON, for scripts."),
    api_url: Optional[str] = _API_URL,
    org: Optional[str] = _ORG,
) -> None:
    """Compare 2-4 runs: KPIs, the winner, and whether they used the same inputs.

    The first run is the baseline; each change is measured against it. KPIs are
    the project's `\\[\\[output.kpi]]` declarations in harumi.toml. With no run ids, at
    a terminal, you pick the baseline and then the runs to compare it with.
    """
    if run_ids:
        # Say what is wrong with the arguments before needing a project or a login: someone
        # outside a project who mistypes should hear about the typo, not about the project.
        ids = _check_compare_ids(run_ids)
        project_id = _resolve_project(project, api_url, org)
        client = _get_client(api_url=api_url, org=org)
        if any(not _FULL_ID.match(i) for i in ids):
            # A start of an id (what `runs list` shows) names a run; the API wants whole ids. Two spellings
            # of one run are then the same run, which `_check_compare_ids` is run on again to refuse.
            runs = client.list_runs(project_id)
            ids = _check_compare_ids([i if _FULL_ID.match(i) else _match_by_id(runs, i, "run", "harumi runs list").id for i in ids])
    else:
        project_id = _resolve_project(project, api_url, org)
        client = _get_client(api_url=api_url, org=org)
        picked = _pick_runs_to_compare(client, project_id)
        if picked is None:
            return  # backed out of a menu
        ids = picked  # valid by construction: the menus take 2 to 4 distinct runs

    try:
        result = client.compare_runs(project_id, ids)
    except ApiError as exc:
        if exc.status_code == 404:
            # The API's own words say what is missing; this says where to find the real ids.
            _fail(f"{escape(str(exc))}\nIf a run id is wrong, list this project's runs with [bold]harumi runs list[/bold].")
        raise

    if as_json:
        # typer.echo, not the rich console: no wrapping or colour in piped output.
        typer.echo(json_out.dumps(json_out.comparison(result)))
        return

    # Everything below prints values the user or the run controls (branch names, KPI
    # labels and values, file paths), so each goes through escape(): `[x]` is markup to
    # rich, and a stray `[/x]` would raise after the request already succeeded.
    columns = result.get("columns") or []
    winner = result.get("winner_run_id")
    headers = []
    for i, col in enumerate(columns):
        tags = (["baseline"] if i == 0 else []) + (["winner"] if col.get("run_id") == winner else [])
        name = f"{col.get('branch') or '?'}@{(col.get('commit') or '')[:7]} ({col.get('status') or '?'})"
        headers.append(escape(name) + (f" \\[{', '.join(tags)}]" if tags else ""))

    table = Table("KPI", *headers)
    any_primary = False
    for kpi in result.get("kpis") or []:
        values = kpi.get("values") or []
        deltas = kpi.get("deltas") or []
        cells = [
            escape(
                _kpi_cell(
                    values[i] if i < len(values) else None,
                    kpi.get("unit"),
                    deltas[i] if i < len(deltas) else None,
                )
            )
            for i in range(len(columns))
        ]
        any_primary = any_primary or bool(kpi.get("primary"))
        label = str(kpi.get("label") or kpi.get("key") or "?") + (" *" if kpi.get("primary") else "")
        table.add_row(escape(label), *cells)
    table.add_row(
        "Runtime",
        *[
            f"{seconds:.0f} s" if (seconds := _num(col.get("runtime_s"))) is not None else _NO_VALUE
            for col in columns
        ],
    )
    console.print(table)

    if winner:
        branch = next(
            (c.get("branch") or (f"tag {c['tag']}" if c.get("tag") else None) for c in columns if c.get("run_id") == winner),
            None,
        ) or winner
        note = " (best value of the primary KPI, marked *)" if any_primary else ""
        console.print(f"Winner: [bold]{escape(str(branch))}[/bold]{note}")
        console.print(f"[dim]Get its files: [bold]harumi runs download {escape(str(winner))}[/bold][/dim]", soft_wrap=True)
    elif not result.get("kpis"):
        # An empty table whose "reason" is about a primary KPI misleads: there are no KPIs at all.
        console.print(
            "[yellow]This project declares no KPIs, so there is only runtime to compare.[/yellow] "
            "Declare them as [bold]\\[\\[output.kpi]][/bold] tables in harumi.toml."
        )
    elif result.get("no_winner_reason"):
        console.print(f"No winner: {escape(str(result['no_winner_reason']))}")

    fairness = result.get("fairness") or {}
    verdict = fairness.get("verdict")
    if verdict == "same":
        console.print("Inputs: every run used the same inputs.")
    elif verdict == "differs":
        console.print("[yellow]Inputs: the runs did not use the same inputs. Differing files:[/yellow]")
        for path in fairness.get("files") or []:
            console.print(f"  {escape(str(path))}")
    elif verdict == "unknown":
        console.print("Inputs: can't tell, at least one run has no record of its inputs.")

    for warning in result.get("warnings") or []:
        console.print(f"[yellow]Warning:[/yellow] {escape(str(warning))}")


# ---------------------------------------------------------------------------
# harumi outputs (deprecated alias of `runs list` / `runs download`)
# ---------------------------------------------------------------------------


@app.command("check")
@_handle_errors
def check(
    ref: Optional[str] = typer.Option(None, "--ref", help="Branch, tag or commit to check (defaults to the default branch)."),
    project: Optional[str] = typer.Option(None, "--project", "-p", help="Project id. Uses the .harumi binding if omitted; at a terminal with neither, you pick from a list."),
    api_url: Optional[str] = _API_URL,
    org: Optional[str] = _ORG,
) -> None:
    """Report everything blocking this project from running, before you run it.

    Server-side checks on the repo: it exists, `harumi.toml` is present and valid,
    and the kernel is one the project may use. Exits 1 when something blocks the
    project, so a script can stop before `harumi run`.
    """
    _check(ref=ref, project=project, api_url=api_url, org=org, exit_when_blocked=True)


def _check(*, ref: Optional[str], project: Optional[str], api_url: Optional[str], org: Optional[str], exit_when_blocked: bool) -> None:
    """The body of `harumi check`. The deprecated `harumi repo readiness` shares it but
    keeps its old exit code (always 0), so a script that ignores the status is unaffected."""
    project_id = _resolve_project(project, api_url, org)
    client = _get_client(api_url=api_url, org=org)

    readiness = client.get_project_readiness(project_id, ref=ref)
    failing = [c for c in readiness.checks if not c.ok]

    table = Table("check", "result", "detail")
    for c in readiness.checks:
        mark = "[green]ok[/green]" if c.ok else "[bold red]problem[/bold red]"
        table.add_row(_CHECK_LABELS.get(c.id, c.id), mark, escape(c.detail or ""))
    console.print(table)

    if readiness.ready and not failing:
        console.print(
            f"[bold green]Ready to run[/bold green] on {escape(readiness.ref)}. "
            "[dim]Next: [bold]harumi run --watch[/bold][/dim]"
        )
        return
    count = len(failing)
    if count:
        console.print(
            f"[bold red]Not ready[/bold red] on {escape(readiness.ref)}: "
            f"{count} problem{'' if count == 1 else 's'}. "
            "[dim]Fix them, then run [bold]harumi check[/bold] again.[/dim]"
        )
    else:
        # Every listed check passed, yet the server says no. Say so rather than "0 problems".
        console.print(
            f"[bold red]Not ready[/bold red] on {escape(readiness.ref)}: the server did not say why. "
            "[dim]Run [bold]harumi check[/bold] again, or ask your workspace admin.[/dim]"
        )
    if exit_when_blocked:
        raise typer.Exit(code=1)


# What each server-side readiness check is called when shown to a person.
_CHECK_LABELS = {
    "repo": "Repository exists",
    "manifest": "harumi.toml is present",
    "manifest_valid": "harumi.toml is valid",
    "kernel": "Kernel is allowed",
}


# ---------------------------------------------------------------------------
# harumi files
# ---------------------------------------------------------------------------

files_app = _typer(help="Manage the project's non-git file storage (uploads land at inputs/ inside every run).")
app.add_typer(files_app, name="files")


@files_app.command("ls")
@_handle_errors
def files_ls(
    project: Optional[str] = typer.Option(None, "--project", "-p", help="Project id. Uses the .harumi binding if omitted; at a terminal with neither, you pick from a list."),
    as_json: bool = _JSON,
    api_url: Optional[str] = _API_URL,
    org: Optional[str] = _ORG,
) -> None:
    """List every file uploaded to this project."""
    project_id = _resolve_project(project, api_url, org)
    client = _get_client(api_url=api_url, org=org)

    file_list = client.list_project_files(project_id)
    if as_json:
        # An object, not an array: a listing can be cut, and a script has to be able to tell.
        _emit_json({"files": [json_out.file(f) for f in sorted(file_list.files, key=lambda f: f.name)], "is_truncated": file_list.is_truncated})
        return
    if not file_list.files:
        console.print("No files uploaded yet. Add one with [bold]harumi files put <local file>[/bold].")
        return

    table = Table("name", "size", "modified")
    # A path someone will copy into `files get` or `files rm` is never cut to fit.
    table.columns[0].no_wrap = True
    table.columns[0].overflow = "fold"
    for f in sorted(file_list.files, key=lambda f: f.name):
        table.add_row(escape(_printable(f.name)), _format_bytes(f.size), _ago(f.last_modified) or "")
    console.print(table)

    count, total = len(file_list.files), sum(f.size for f in file_list.files)
    at_least = "at least " if file_list.is_truncated else ""
    console.print(
        f"{at_least}{count} file{'' if count == 1 else 's'}, {_format_bytes(total)} "
        f"[dim](of {MAX_PROJECT_SYNC_FILES} files and {_format_bytes(MAX_PROJECT_SYNC_TOTAL_BYTES)} every run can use)[/dim]"
    )
    if file_list.is_truncated:
        console.print("[yellow]This project has more files than shown, so the figures above are a minimum.[/yellow]")
    elif count >= MAX_PROJECT_SYNC_FILES * 0.9 or total >= MAX_PROJECT_SYNC_TOTAL_BYTES * 0.9:
        console.print("[yellow]This project is close to the limit. Remove files you no longer need with harumi files rm.[/yellow]")


@files_app.command("put")
@_handle_errors
def files_put(
    local_path: Path = typer.Argument(..., help="Local file to upload."),
    remote_path: Optional[str] = typer.Argument(None, help="Destination path within the project's files (default: the local file's name)."),
    project: Optional[str] = typer.Option(None, "--project", "-p", help="Project id. Uses the .harumi binding if omitted; at a terminal with neither, you pick from a list."),
    api_url: Optional[str] = _API_URL,
    org: Optional[str] = _ORG,
) -> None:
    """Upload a local file, refusing an upload that would exceed the run-time sync cap."""
    project_id = _resolve_project(project, api_url, org)

    if not local_path.is_file():
        _fail(f"{local_path} is not a file.")

    dest_path = remote_path or local_path.name
    client = _get_client(api_url=api_url, org=org)

    existing = client.list_project_files(project_id)
    file_size = local_path.stat().st_size
    if existing.is_truncated:
        # A false "OK" here is worse than no local check at all — the
        # server-side cap still applies on upload, so skip a check that
        # would silently under-count against a listing we know is partial.
        console.print(
            "[yellow]Warning: couldn't verify this project's total file count/size "
            "(the listing was truncated); the upload may still be rejected by the "
            "server-side cap.[/yellow]"
        )
    else:
        # Uploading to a path that already exists overwrites that object, so the file
        # it displaces must not be counted — otherwise replacing a file in a project
        # sitting at the cap is refused even though the totals wouldn't move.
        violation = check_project_sync_cap(
            [f.size for f in existing.files if f.name != dest_path], [file_size]
        )
        if violation:
            if violation.reason == "file-count":
                _fail(
                    f"That upload would bring this project to {violation.would_be} files, "
                    f"over the {violation.limit}-file limit every run enforces. Remove some files first."
                )
            else:
                _fail(
                    f"That upload would bring this project to {_format_bytes(violation.would_be)}, "
                    f"over the {_format_bytes(violation.limit)} limit every run enforces. Remove some files first."
                )

    content_type = mimetypes.guess_type(str(local_path))[0] or "application/octet-stream"
    upload_url = client.create_file_upload_url(
        project_id, dest_path, content_type, size_bytes=file_size
    )
    client.upload_file_to_presigned_url(upload_url, local_path, content_type)
    if upload_is_staged(project_id, upload_url.key, requested=dest_path):
        # The bytes are in a holding area; the file only exists once the server has checked it.
        console.print("Checking the file...")
        try:
            client.complete_file_upload(project_id, dest_path, upload_url.key)
        except ApiError as exc:
            _fail(_upload_refusal(exc, dest_path))
    else:
        # The key looked final, so there was nothing to complete. That is true of an older
        # server. It is also what a newer one that changed its staging key would look like, and
        # then the file never appears, which is the bug `complete_file_upload` exists to prevent.
        # Look, rather than assume.
        _confirm_upload_landed(client, project_id, dest_path)
    console.print(
        f"[bold green]Uploaded[/bold green] {escape(_printable(local_path))} -> {escape(_printable(dest_path))} ({_format_bytes(file_size)}).",
        soft_wrap=True,
    )


class _FileNotThere(Exception):
    """`files rm --missing-ok` named a file that is not in the project: nothing to delete."""


def _find_project_file(
    client: Client, project_id: str, name: str, *, missing_ok: bool = False, script_hint: str = ""
) -> Optional[ProjectFile]:
    """The listed file called `name`, or a clear failure saying it is missing or is a folder.

    harumi-api tells a missing file from an existing one only for downloads (a 404); a delete
    answers "deleted: 1" for any path. So the listing is consulted first. A truncated listing
    cannot prove a name is absent, so then the caller goes ahead and lets the server decide.
    Returns None in that case.
    """
    listing = client.list_project_files(project_id)
    for f in listing.files:
        if f.name == name:
            return f
    inside = sorted(f.name for f in listing.files if f.name.startswith(name.rstrip("/") + "/"))
    if inside:
        shown = ", ".join(escape(_printable(n)) for n in inside[:3]) + (f" and {len(inside) - 3} more" if len(inside) > 3 else "")
        _fail(f"{escape(_printable(name))} is a folder, not a file. It holds {shown}.")
    if listing.is_truncated:
        return None
    if missing_ok:
        raise _FileNotThere()
    _fail(
        f"No file called {escape(_printable(name))} in this project. See what is there with [bold]harumi files ls[/bold]."
        + (f" {script_hint}" if script_hint else "")
    )


def _confirm_upload_landed(client: Client, project_id: str, dest_path: str) -> None:
    """Fail unless the uploaded file is listed. A truncated listing proves nothing, so it passes."""
    stored = posixpath.normpath(dest_path.strip("/"))  # how harumi-api stores the path it is given
    try:
        listing = client.list_project_files(project_id)
    except (ApiError, ValueError):
        # Cannot tell: an error status, or a body that is not what a listing looks like (pydantic's
        # ValidationError is a ValueError). The upload itself already succeeded; a safeguard that cannot
        # run must not turn it into a failure.
        return
    if listing.is_truncated or any(f.name == stored for f in listing.files):
        return
    _fail(
        f"{escape(_printable(dest_path))} was sent but does not appear in the project, so it may not have been added. "
        "Check with [bold]harumi files ls[/bold], and try again if it is missing."
    )


def _upload_refusal(exc: ApiError, dest_path: str) -> str:
    """Why an upload was not added, in words. The API gives the same text for an unsafe file and
    for a scanner that is down, so the status picks the sentence, not the API's detail."""
    shown = escape(_printable(dest_path))
    if isinstance(exc, ApiUnreachableError):
        # No answer at all (the connection dropped, or the scan outlasted the wait). The server may
        # still finish and promote the file, so "not added" would be a claim we cannot make.
        return (
            f"Did not hear back about {shown}: it may or may not have been added. "
            "Check with [bold]harumi files ls[/bold] before uploading it again."
        )
    if exc.status_code == 422:
        return f"{shown} could not be verified as safe, so it was not added."
    if exc.status_code == 413:
        return f"{shown} is too large to be checked, so it was not added."
    if exc.status_code == 503:
        return f"Harumi could not check this file right now, so {shown} was not added. Try again in a few minutes."
    if exc.status_code == 404:
        return f"The upload of {shown} did not arrive, so it was not added. Try again."
    return escape(str(exc))


@files_app.command("get")
@_handle_errors
def files_get(
    remote_path: str = typer.Argument(..., help="File path within the project's files."),
    output: Optional[Path] = typer.Option(None, "--output", "-o", help="Local path to write to (default: the remote file's name)."),
    project: Optional[str] = typer.Option(None, "--project", "-p", help="Project id. Uses the .harumi binding if omitted; at a terminal with neither, you pick from a list."),
    api_url: Optional[str] = _API_URL,
    org: Optional[str] = _ORG,
) -> None:
    """Download a file to a local path."""
    project_id = _resolve_project(project, api_url, org)
    client = _get_client(api_url=api_url, org=org)

    # A trailing slash (`files get data/`) leaves an empty basename, and
    # `Path("")` is `Path(".")` — writing the download into the cwd itself.
    # Refuse instead, since there's no name to default to.
    default_name = remote_path.rstrip("/").rsplit("/", 1)[-1]
    if output is None and not default_name:
        _fail(f"'{escape(_printable(remote_path))}' has no file name to save as. Pass --output, or name a file.")

    dest_path = output or Path(default_name)
    try:
        download_url = client.create_file_download_url(project_id, remote_path)
    except ApiError as exc:
        if exc.status_code == 404:
            # Only now spend a request on finding out why: a typo, or a folder name.
            _find_project_file(client, project_id, remote_path)
        raise
    client.download_file_from_presigned_url(download_url, dest_path)
    console.print(f"Downloaded {escape(_printable(remote_path))} -> {escape(_printable(dest_path))}", soft_wrap=True)


@files_app.command("rm")
@_handle_errors
def files_rm(
    remote_path: str = typer.Argument(..., help="File path within the project's files."),
    yes: bool = _YES,
    missing_ok: bool = typer.Option(
        False,
        "--missing-ok",
        help="Exit 0 when the file is not there, for scripts that may run twice. A folder name is still an error.",
    ),
    project: Optional[str] = typer.Option(None, "--project", "-p", help="Project id. Uses the .harumi binding if omitted; at a terminal with neither, you pick from a list."),
    api_url: Optional[str] = _API_URL,
    org: Optional[str] = _ORG,
) -> None:
    """Delete an uploaded file. This cannot be undone."""
    project_id = _resolve_project(project, api_url, org)
    client = _get_client(api_url=api_url, org=org)

    try:
        found = _find_project_file(
            client,
            project_id,
            remote_path,
            missing_ok=missing_ok,
            script_hint="In a script that may run twice, add [bold]--missing-ok[/bold].",  # `rm` only
        )
    except _FileNotThere:
        console.print(f"{escape(_printable(remote_path))} was not there, so there was nothing to delete.")
        return
    what = f"'{_printable(remote_path)}'" + (f" ({_format_bytes(found.size)})" if found else "")  # shown cleaned; sent as given
    _confirm(f"Delete {what} from this project's files? This cannot be undone.", yes=yes)

    client.delete_project_file(project_id, remote_path)
    size = f" ({_format_bytes(found.size)})" if found else ""
    console.print(f"[bold red]Deleted[/bold red] {escape(_printable(remote_path))}{size}.")


# ---------------------------------------------------------------------------
# harumi dashboard
# ---------------------------------------------------------------------------

dashboard_app = _typer(help="Reference and validate the project's dashboard spec widgets.")
app.add_typer(dashboard_app, name="dashboard")


@dashboard_app.command("widgets")
@_handle_errors
def dashboard_widgets(
    type_: Optional[str] = typer.Option(None, "--type", help="Only show this widget type."),
) -> None:
    """Print every dashboard widget type and its required/optional keys."""
    schemas = widget_schemas()
    types = [type_] if type_ else list(schemas)
    for t in types:
        schema = schemas.get(t)
        if schema is None:
            _fail(f'Unknown widget type "{t}". Known types: {", ".join(schemas)}')

        table = Table("key", "required", "kind", "values", title=f"[bold]{t}[/bold]")
        for field in schema:
            table.add_row(
                field.toml_key,
                "yes" if field.required else "",
                field.kind,
                ", ".join(field.values) if field.values else "",
            )
        console.print(table)


def _dashboard_repo_root(spec: Path) -> Optional[Path]:
    """The repo root a local dashboard spec sits in: the parent of its `dashboard/` folder,
    or the folder holding a root `dashboard.toml`. None for any other path, where a
    repo-relative `source` cannot be resolved."""
    spec = spec.resolve()
    if spec.parent.name == DASHBOARD_DIR:
        return spec.parent.parent
    if spec.name == ROOT_DASHBOARD_PATH:
        return spec.parent
    return None


@dashboard_app.command("validate")
@_handle_errors
def dashboard_validate(
    path: Optional[Path] = typer.Argument(None, help="A single dashboard spec to validate (default: every ./dashboard/*.toml, else ./dashboard.toml)."),
    ref: Optional[str] = typer.Option(None, "--ref", help="Validate the repo's specs on this branch, tag or commit instead of local files."),
    against: Optional[Path] = typer.Option(None, "--against", help="Check widget dot-paths against this local output.json."),
    run_id: Optional[str] = typer.Option(None, "--run", help="Check widget dot-paths against this run's output.json."),
    latest: bool = typer.Option(False, "--latest", help="Check widget dot-paths against the most recent run's output.json."),
    project: Optional[str] = typer.Option(None, "--project", "-p", help="Project id. Uses the .harumi binding if omitted; at a terminal with neither, you pick from a list."),
    api_url: Optional[str] = _API_URL,
    org: Optional[str] = _ORG,
) -> None:
    """Validate the project's dashboard specs against the widget contract.

    A project can have several dashboards — every `dashboard/*.toml` plus the
    legacy root `dashboard.toml` — and each becomes an entry in the platform's
    dashboard picker, so all of them are validated unless PATH names one.

    Reports every widget the platform would drop (unknown type, missing
    required key) plus — when --against/--run/--latest is given — dot-paths
    that won't resolve against that output.json (the platform can't check
    this ahead of time; it just renders the widget empty).
    """
    if sum(bool(x) for x in (against, run_id, latest)) > 1:
        _fail("Pass at most one of --against, --run, --latest.")

    project_id = None
    client = None
    if run_id or latest or ref:
        project_id = _resolve_project(project, api_url, org)
        client = _get_client(api_url=api_url, org=org)

    # Whether a repo-sourced custom widget's file exists: in the repo at --ref, else on disk.
    repo_paths: Optional[set[str]] = None
    # name -> raw TOML, in picker order. `root` is the repo root a local spec belongs to
    # (None when it can't be told, and for --ref specs, which use `repo_paths` instead).
    specs: list[tuple[str, str, Optional[Path]]] = []
    if path is not None:
        specs.append((str(path), path.read_text(), _dashboard_repo_root(path)))
    elif ref:
        assert client is not None and project_id is not None
        repo_listing = [f.path for f in client.list_repo_files(project_id, ref=ref)]
        repo_paths = set(repo_listing)
        found = pick_dashboard_paths(repo_listing)
        if not found:
            _fail(f"No dashboard specs (dashboard/*.toml or dashboard.toml) on {ref!r}.")
        for repo_path in found:
            file_content = client.get_repo_file(project_id, repo_path, ref=ref)
            specs.append(
                (
                    repo_path,
                    base64.b64decode(file_content.content).decode("utf-8")
                    if file_content.content
                    else "",
                    None,
                )
            )
    else:
        found = local_dashboard_paths(Path("."))
        if not found:
            _fail(
                "No dashboard specs found. Add dashboard/<name>.toml (or dashboard.toml), "
                "pass a path, or use --ref to check the repo's copies."
            )
        specs.extend((local_path, Path(local_path).read_text(), Path(".")) for local_path in found)

    output: Optional[dict] = None
    if against:
        if not against.is_file():
            _fail(f"{against} not found.")
        try:
            output = json.loads(against.read_text())
        except json.JSONDecodeError as exc:
            _fail(f"{against} is not valid JSON: {exc}")
    elif run_id or latest:
        assert client is not None and project_id is not None
        run = client.get_run(project_id, run_id) if run_id else client.get_latest_run(project_id)
        if run is None:
            _fail("Project has no runs yet.")
        try:
            output = client.get_run_output(project_id, run.id)
        except CredentialsLockError:
            raise
        except HarumiError:
            _fail(f"Run {run.id!r} has no output.json to check against.")

    failed = False
    for name, raw, root in specs:
        if len(specs) > 1:
            console.print(f"[bold]{escape(name)}[/bold]")
        # Whether a repo-sourced custom widget's file exists: in the repo listing at --ref,
        # else under this spec's repo root. No root, no check: better silent than a false
        # "missing" for a file we looked for in the wrong place.
        file_exists: Optional[Callable[[str], bool]] = None
        if repo_paths is not None:
            file_exists = repo_paths.__contains__
        elif root is not None:
            file_exists = lambda p, _root=root: (_root / p).is_file()  # noqa: E731
        try:
            widgets, issues = validate_dashboard_toml(raw, output, repo_file_exists=file_exists)
            issues = [*issues, *deprecation_warnings(raw)]
        except DashboardTomlError as exc:
            console.print(f"[bold red]invalid[/bold red] {name} is not valid TOML: {exc}")
            failed = True
            continue

        if widgets:
            table = Table("id", "type", "title")
            for w in widgets:
                table.add_row(_cell(w["id"]), _cell(w["type"]), _cell(w["title"]))  # titles are the author's own text
            console.print(table)
        else:
            console.print("No widgets would render.")

        if not issues:
            console.print(
                "[bold green]OK[/bold green] — every widget, dataset, metric, and clock entry is valid"
                + (" and every dot-path resolves." if output is not None else ".")
            )
            continue

        for issue in issues:
            style = "red" if issue.dropped else "yellow"
            prefix = "dropped" if issue.dropped else issue.label
            console.print(f"[bold {style}]{prefix}[/bold {style}] {issue.message}")
        # A deprecation is a heads-up, not a defect: the widget still renders.
        if any(issue.label != DEPRECATED_LABEL or issue.dropped for issue in issues):
            failed = True

    if failed:
        raise typer.Exit(code=1)


# ---------------------------------------------------------------------------
# harumi share
# ---------------------------------------------------------------------------

share_app = _typer(
    help="Manage a project's public, unauthenticated dashboard links (a project can have several)."
)
app.add_typer(share_app, name="share")


def _share_link_url(link: ProjectShareLink) -> str:
    return f"{active_platform_url()}/share/{link.token}"


def _share_reach(link: ProjectShareLink) -> str:
    """What a visitor can do with this link, in words: always the latest run's dashboard, plus
    whatever has been switched on."""
    extras = [
        label
        for label, on in (
            ("the deployed app", link.app_enabled),
            ("the assistant", link.chat_enabled),
            ("past runs", link.run_history_enabled),
            ("comparing runs", link.comparisons_enabled),
            ("run the project", link.run_control_enabled),
        )
        if on
    ]
    return "view the latest dashboard" + (f", and use {', '.join(extras)}" if extras else " only")


def _share_short_reach(link: ProjectShareLink) -> str:
    names = [
        name
        for name, on in (
            ("app", link.app_enabled),
            ("assistant", link.chat_enabled),
            ("history", link.run_history_enabled),
            ("compare", link.comparisons_enabled),
            ("control", link.run_control_enabled),
        )
        if on
    ]
    return ", ".join(names) if names else "view only"


def _share_exposure(link: ProjectShareLink) -> str:
    """A warning when a link that anyone can open does more than show the dashboard."""
    if link.enabled and not link.password_set and (
        link.app_enabled
        or link.chat_enabled
        or link.run_history_enabled
        or link.comparisons_enabled
        or link.run_control_enabled
    ):
        return "no password and more than view access: anyone with the link can use it"
    return ""


def _print_share_link(link: ProjectShareLink) -> None:
    label = escape(_printable(link.label)) if link.label else "untitled"
    console.print(f"Share link [bold]{escape(link.id)}[/bold] ({label})")
    if link.enabled:
        console.print(f"URL: {_share_link_url(link)}", soft_wrap=True)
        console.print(f"Anyone with this link can {_share_reach(link)}.")
        console.print(
            "It has a [bold]password[/bold]: visitors must enter it first."
            if link.password_set
            else "It has [bold]no password[/bold]: it opens for anyone who has the URL."
        )
        warning = _share_exposure(link)
        if warning:
            console.print(f"[yellow]Careful: {warning}.[/yellow]")
    else:
        console.print(
            "[bold]Disabled[/bold]: the URL does not work. Turn it back on with "
            f"[bold]harumi share update {escape(link.id)} --enable[/bold]."
        )
        console.print("It has a password." if link.password_set else "It has no password.")


def _pick_share_link(client: Client, project_id: str, action: str) -> Optional[str]:
    """Choose one of the project's share links; its id, or None if the user backed out."""
    links = client.list_share_links(project_id)
    if not links:
        _fail("This project has no share links. Create one with [bold]harumi share add[/bold].")
    options = [
        interactive.Option(
            _printable(link.label) if link.label else "untitled",
            link.id,
            hint=f"{'on' if link.enabled else 'off'}, {_share_short_reach(link)}, "
            f"{'password' if link.password_set else 'no password'}  {link.id}",
        )
        for link in links
    ]
    return interactive.select(  # type: ignore[return-value]
        f"Which share link do you want to {action}?", options, flag="the LINK_ID argument"
    )


def _resolve_share_link(client: Client, project_id: str, link_id: str) -> str:
    """The full id for what the user typed: an exact id, or the start of exactly one.

    A table on a narrow terminal cuts ids, and what gets copied is often only the start. A full
    id is used as given, with no lookup: a wrong one gets the server's 404 (see `_share_not_found`).
    """
    if _FULL_ID.match(link_id):
        return link_id
    return _match_share_link(client.list_share_links(project_id), link_id).id


def _match_by_id(rows: list, typed: str, noun: str, list_cmd: str):
    """The one row in `rows` that `typed` names, exactly or as the start of its id."""
    exact = next((row for row in rows if row.id == typed), None)
    if exact:
        return exact
    starts = [row for row in rows if typed and row.id.startswith(typed)]
    if len(starts) == 1:
        return starts[0]
    if len(starts) > 1:
        _fail(f"'{escape(typed)}' matches more than one {noun}. Give more of the id (see [bold]{list_cmd}[/bold]).")
    _fail(f"No {noun} '{escape(typed)}' on this project. See them with [bold]{list_cmd}[/bold].")


def _match_share_link(links: list[ProjectShareLink], link_id: str) -> ProjectShareLink:
    """The one link in `links` that `link_id` names, exactly or as the start of its id."""
    return _match_by_id(links, link_id, "share link", "harumi share list")


@contextlib.contextmanager
def _pointing_to(list_cmd: str):
    """Add where to look to the API's bare 404 for something named or numbered wrongly."""
    try:
        yield
    except ApiError as exc:
        if exc.status_code == 404:
            _fail(f"{escape(str(exc))}\nSee what exists with [bold]{list_cmd}[/bold].")
        raise


def _pick_row(rows: list, action: str, noun: str, add_cmd: str, label, hint, flag: str) -> Optional[str]:
    """Choose one of `rows` at a terminal; its id, or None if the user backed out."""
    if not rows:
        _fail(f"This project has no {noun}s. Add one with [bold]{add_cmd}[/bold].")
    options = [interactive.Option(_printable(label(r)), r.id, hint=f"{hint(r)}  {r.id}") for r in rows]
    return interactive.select(f"Which {noun} do you want to {action}?", options, flag=flag)  # type: ignore[return-value]


def _share_not_found(exc: ApiError) -> None:
    """Turn the API's bare 404 for a full-looking but unknown link id into a pointer."""
    if exc.status_code == 404:
        _fail(f"{escape(str(exc))}\nSee this project's links with [bold]harumi share list[/bold].")


@share_app.command("list")
@_handle_errors
def share_list(
    project: Optional[str] = typer.Option(None, "--project", "-p", help="Project id. Uses the .harumi binding if omitted; at a terminal with neither, you pick from a list."),
    as_json: bool = _JSON,
    api_url: Optional[str] = _API_URL,
    org: Optional[str] = _ORG,
) -> None:
    """List a project's public dashboard links. Use `share get` for a link's full URL and permissions."""
    project_id = _resolve_project(project, api_url, org)
    client = _get_client(api_url=api_url, org=org)

    links = client.list_share_links(project_id)
    if as_json:
        _emit_json([json_out.share(link) for link in links])  # no token: it is the secret in the public URL
        return
    if not links:
        console.print("No share links yet. Create one with [bold]harumi share add[/bold].")
        return

    # Only the start of the id is shown (8 characters, the first group of the UUID), because every
    # `share` command accepts the start of an id and the full 36 left no room for anything else.
    table = Table("id", "label", "state", "visitors can", "password")
    table.columns[0].no_wrap = True
    exposed = False
    for link in links:
        warn = bool(_share_exposure(link))
        exposed = exposed or warn
        table.add_row(
            escape(link.id[:8]),
            escape(_printable(link.label)) if link.label else "[dim]untitled[/dim]",
            "on" if link.enabled else "[dim]off[/dim]",
            _share_short_reach(link) + (" [yellow]![/yellow]" if warn else ""),
            "yes" if link.password_set else "no",
        )
    console.print(table)
    if exposed:
        console.print(
            "[yellow]![/yellow] no password and more than view access: anyone with the link can use it. "
            "Set one with [bold]harumi share update <id> --password[/bold]."
        )
    console.print("[dim]Open one with harumi share get <id>.[/dim]")


@share_app.command("get")
@_handle_errors
def share_get(
    link_id: Optional[str] = typer.Argument(None, help="Share link id (or the start of it). Pick from a list if omitted."),
    project: Optional[str] = typer.Option(None, "--project", "-p", help="Project id. Uses the .harumi binding if omitted; at a terminal with neither, you pick from a list."),
    as_json: bool = _JSON,
    api_url: Optional[str] = _API_URL,
    org: Optional[str] = _ORG,
) -> None:
    """Show one share link: its URL, who can do what with it, and whether it has a password."""
    project_id = _resolve_project(project, api_url, org)
    client = _get_client(api_url=api_url, org=org)

    if link_id is None:
        if as_json:
            _fail("Pass the link id: [bold]harumi share get <id> --json[/bold]. Find it with [bold]harumi share list[/bold].")
        link_id = _pick_share_link(client, project_id, "look at")
        if link_id is None:
            return
    # `get` needs the link itself, so it lists once and matches here (a full id too: a typo in
    # one hex digit must read as "no such link", not crash).
    link = _match_share_link(client.list_share_links(project_id), link_id)
    if as_json:
        # The one place a script gets the token: it asked for this link by id, as `share get` shows its URL.
        _emit_json({**json_out.share(link), "token": link.token, "url": _share_link_url(link)})
        return
    _print_share_link(link)


_RUN_CONTROL_HELP = (
    "Let signed-in visitors start runs and manage their own schedules. "
    "The committed harumi.toml determines the kernel."
)
_IO_CONTROL_OPTION = typer.Option(
    None,
    "--io-control/--no-io-control",
    hidden=True,
    help="Removed. Accepted and ignored so existing scripts keep working.",
)


def _warn_io_control_removed(value: Optional[bool]) -> None:
    """`--io-control` was dropped when the server removed the permission. A script or
    CI job that still passes it should get a warning, not a usage error (exit 2)."""
    if value is not None:
        err_console.print(
            "[yellow]Warning:[/yellow] --io-control/--no-io-control no longer does anything "
            "and is ignored; share links can't grant input/output control."
        )


@share_app.command("add")
@_handle_errors
def share_add(
    label: Optional[str] = typer.Option(None, "--label", help="Optional name to tell links apart, e.g. 'Client dashboard'."),
    app: bool = typer.Option(False, "--app/--no-app", help="Let visitors open the project's deployed Streamlit app."),
    chat: bool = typer.Option(False, "--chat/--no-chat", help="Let signed-in visitors ask the read-only assistant about this project."),
    run_history: bool = typer.Option(False, "--run-history/--no-run-history", help="Let visitors browse past runs, not just the latest one."),
    comparisons: bool = typer.Option(False, "--comparisons/--no-comparisons", help="Let visitors compare runs side by side. Needs --run-history."),
    run_control: bool = typer.Option(False, "--run-control/--no-run-control", help=_RUN_CONTROL_HELP),
    project: Optional[str] = typer.Option(None, "--project", "-p", help="Project id. Uses the .harumi binding if omitted; at a terminal with neither, you pick from a list."),
    api_url: Optional[str] = _API_URL,
    org: Optional[str] = _ORG,
    io_control: Optional[bool] = _IO_CONTROL_OPTION,
) -> None:
    """Create a new public dashboard link. Every permission defaults to off."""
    _warn_io_control_removed(io_control)
    if comparisons and not run_history:
        _fail("--comparisons needs --run-history: without past runs there is nothing to compare.")
    project_id = _resolve_project(project, api_url, org)
    client = _get_client(api_url=api_url, org=org)

    body: dict = {
        "app_enabled": app,
        "chat_enabled": chat,
        "run_history_enabled": run_history,
        "comparisons_enabled": comparisons,
        "run_control_enabled": run_control,
    }
    if label:
        body["label"] = label

    link = client.create_share_link(project_id, body)
    console.print("[bold green]Created[/bold green] share link.")
    _print_share_link(link)


@share_app.command("update")
@_handle_errors
def share_update(
    link_id: Optional[str] = typer.Argument(None, help="Share link id (or the start of it). Pick from a list if omitted."),
    label: Optional[str] = typer.Option(None, "--label", help="Rename the link."),
    enabled: Optional[bool] = typer.Option(None, "--enable/--disable", help="Turn the link on or off. The old URL stops working immediately when disabled."),
    app: Optional[bool] = typer.Option(None, "--app/--no-app", help="Let visitors open the project's deployed Streamlit app."),
    chat: Optional[bool] = typer.Option(None, "--chat/--no-chat", help="Let signed-in visitors ask the read-only assistant about this project."),
    run_history: Optional[bool] = typer.Option(None, "--run-history/--no-run-history", help="Let visitors browse past runs, not just the latest one."),
    comparisons: Optional[bool] = typer.Option(None, "--comparisons/--no-comparisons", help="Let visitors compare runs side by side. Needs --run-history."),
    run_control: Optional[bool] = typer.Option(None, "--run-control/--no-run-control", help=_RUN_CONTROL_HELP),
    yes: bool = typer.Option(False, "--yes", "-y", help="Skip the confirmation when removing a password."),
    password: Optional[bool] = typer.Option(None, "--password/--no-password", help="--password sets or changes the link's password (prompted, hidden, min 8 characters); --no-password removes it. Previously unlocked viewers must re-enter it."),
    project: Optional[str] = typer.Option(None, "--project", "-p", help="Project id. Uses the .harumi binding if omitted; at a terminal with neither, you pick from a list."),
    api_url: Optional[str] = _API_URL,
    org: Optional[str] = _ORG,
    io_control: Optional[bool] = _IO_CONTROL_OPTION,
) -> None:
    """Partially update a share link. Only provided fields are changed."""
    _warn_io_control_removed(io_control)
    if comparisons and run_history is False:
        _fail("--comparisons can't go with --no-run-history: without past runs there is nothing to compare.")
    project_id = _resolve_project(project, api_url, org)
    client = _get_client(api_url=api_url, org=org)

    body: dict = {}
    if label is not None:
        body["label"] = label
    if enabled is not None:
        body["enabled"] = enabled
    if app is not None:
        body["app_enabled"] = app
    if chat is not None:
        body["chat_enabled"] = chat
    if run_history is not None:
        body["run_history_enabled"] = run_history
    if comparisons is not None:
        body["comparisons_enabled"] = comparisons
    elif run_history is False:
        # Comparing needs past runs, so taking them away takes comparisons with it (the web dialog does the same).
        body["comparisons_enabled"] = False
    if run_control is not None:
        body["run_control_enabled"] = run_control

    if not body and password is None:
        _fail("No fields to update. Pass at least one flag (e.g. --label, --chat, --password).")

    if link_id is None:
        link_id = _pick_share_link(client, project_id, "change")
        if link_id is None:
            return
    link_id = _resolve_share_link(client, project_id, link_id)

    if comparisons and run_history is None:
        # Turning comparisons on is only meaningful when the link already allows past runs.
        current = next((link for link in client.list_share_links(project_id) if link.id == link_id), None)
        if current is not None and not current.run_history_enabled:
            _fail("--comparisons needs run history on this link: add --run-history, or nothing can be compared.")

    if password is False:
        # Removing it opens the dashboard to anyone who has the URL, and signs out nobody: the one change
        # here that makes a link more exposed rather than less.
        _confirm("Remove this link's password? Anyone with the link will be able to open it.", yes=yes)

    # Ask for the password before changing anything, and apply it last: setting or
    # removing it signs out every viewer who had unlocked the link, so it must not
    # happen if the other fields were rejected.
    new_password = None
    if password is True:
        new_password = _prompt_hidden("Enter share link password (hidden, min 8 characters)", confirm=True)

    if body:
        try:
            link = client.update_share_link(project_id, link_id, body)
        except ApiError as exc:
            _share_not_found(exc)
            raise
        console.print("[bold green]Updated[/bold green] share link.")
        _print_share_link(link)

    try:
        if password is True:
            client.set_share_link_password(project_id, link_id, new_password)
            console.print("[bold green]Set[/bold green] the share link password. Previously unlocked viewers must re-enter it.")
        elif password is False:
            client.remove_share_link_password(project_id, link_id)
            console.print("[bold red]Removed[/bold red] the share link password.")
    except HarumiError:
        if body:
            err_console.print(
                "[yellow]The other fields were already updated; only the password change failed.[/yellow]"
            )
        raise


@share_app.command("rm")
@_handle_errors
def share_rm(
    link_id: Optional[str] = typer.Argument(None, help="Share link id (or the start of it). Pick from a list if omitted."),
    yes: bool = _YES,
    project: Optional[str] = typer.Option(None, "--project", "-p", help="Project id. Uses the .harumi binding if omitted; at a terminal with neither, you pick from a list."),
    api_url: Optional[str] = _API_URL,
    org: Optional[str] = _ORG,
) -> None:
    """Permanently delete a share link. The old URL stops working immediately."""
    if link_id is None and yes:
        # --yes removes the question, so nothing would stand between a slip in a list and a deleted link.
        _fail("Say which link to delete: [bold]harumi share rm <link id> --yes[/bold]. Find the id with [bold]harumi share list[/bold].")
    project_id = _resolve_project(project, api_url, org)
    client = _get_client(api_url=api_url, org=org)

    if link_id is None:
        link_id = _pick_share_link(client, project_id, "delete")
        if link_id is None:
            return

    known: Optional[ProjectShareLink] = None
    if not yes:
        # One listing serves both the short-id match and the label in the question below.
        known = _match_share_link(client.list_share_links(project_id), link_id)
        link_id = known.id
    elif not _FULL_ID.match(link_id):
        link_id = _resolve_share_link(client, project_id, link_id)

    if not yes:
        # Name the link, not just its id: a prefix that matched the wrong one is then easy to spot.
        who = f"'{_printable(known.label) if known and known.label else 'untitled'}' ({link_id})"
        _confirm(f"Delete share link {who}? This cannot be undone.", yes=False)

    try:
        client.delete_share_link(project_id, link_id)
    except ApiError as exc:
        _share_not_found(exc)
        raise
    console.print(f"[bold red]Deleted[/bold red] share link [bold]{escape(link_id)}[/bold]. Its URL no longer works.")


@share_app.command("rotate")
@_handle_errors
def share_rotate(
    link_id: Optional[str] = typer.Argument(None, help="Share link id (or the start of it). Pick from a list if omitted."),
    yes: bool = _YES,
    project: Optional[str] = typer.Option(None, "--project", "-p", help="Project id. Uses the .harumi binding if omitted; at a terminal with neither, you pick from a list."),
    api_url: Optional[str] = _API_URL,
    org: Optional[str] = _ORG,
) -> None:
    """Invalidate a share link's current token and mint a new one. Its flags are unchanged."""
    if link_id is None and yes:
        _fail("Say which link to rotate: [bold]harumi share rotate <link id> --yes[/bold]. Find the id with [bold]harumi share list[/bold].")
    project_id = _resolve_project(project, api_url, org)
    client = _get_client(api_url=api_url, org=org)

    if link_id is None:
        link_id = _pick_share_link(client, project_id, "rotate")
        if link_id is None:
            return
    link_id = _resolve_share_link(client, project_id, link_id)

    _confirm("Rotate this share link? The current URL will stop working immediately.", yes=yes)

    try:
        link = client.rotate_share_link(project_id, link_id)
    except ApiError as exc:
        _share_not_found(exc)
        raise
    console.print("[bold green]Rotated[/bold green] share link. Anyone using the old URL now needs the new one.")
    _print_share_link(link)


# ---------------------------------------------------------------------------
# harumi keys
# ---------------------------------------------------------------------------

keys_app = _typer(
    help="List and revoke your API keys (pk_...); create and rotate them in the web app."
)
app.add_typer(keys_app, name="keys")

_KEYS_WEB_HINT = "Create or rotate a key in the web app, under Settings > API keys: it asks for your authenticator code, which the CLI can't."


def _key_state(key: ApiKeyInfo) -> str:
    if key.revoked_at is not None:
        return "revoked"
    expires = key.expires_at
    if expires is not None:
        if expires.tzinfo is None:
            expires = expires.replace(tzinfo=timezone.utc)
        if expires <= datetime.now(timezone.utc):
            return "expired"
    return "active"


def _match_api_key(keys: list[ApiKeyInfo], typed: str) -> ApiKeyInfo:
    """The one key `typed` names: its id, the start of its id, or its exact name."""
    exact = [k for k in keys if k.id == typed or k.name == typed]
    if len(exact) == 1:
        return exact[0]
    starts = exact or [k for k in keys if typed and k.id.startswith(typed)]
    if len(starts) == 1:
        return starts[0]
    if starts:
        _fail(f"'{escape(typed)}' matches more than one key. Give more of the id (see [bold]harumi keys list[/bold]).")
    _fail(f"No key '{escape(typed)}'. See your keys with [bold]harumi keys list[/bold].")


@keys_app.command("list")
@_handle_errors
def keys_list(
    as_json: bool = _JSON,
    api_url: Optional[str] = _API_URL,
    org: Optional[str] = _ORG,
) -> None:
    """List your API keys: what each can do, how many projects it reaches, and when it was last used."""
    client = _get_client(api_url=api_url, org=org)
    keys = client.list_api_keys()
    if as_json:
        _emit_json([{**json_out.api_key(k), "state": _key_state(k)} for k in keys])
        return
    if not keys:
        console.print(f"No API keys yet. {_KEYS_WEB_HINT}")
        return
    table = Table("id", "name", "scopes", "projects", "state", "last used", "expires")
    table.columns[0].no_wrap = True
    for key in keys:
        state = _key_state(key)
        table.add_row(
            escape(key.id[:8]),
            escape(_printable(key.name)),
            escape(_printable(", ".join(key.scopes))),
            str(len(key.project_ids)),
            state if state == "active" else f"[dim]{state}[/dim]",
            _ago(key.last_used_at) or "[dim]never[/dim]",
            key.expires_at.strftime("%Y-%m-%d") if key.expires_at else "",
        )
    console.print(table)
    console.print("[dim]Revoke one with harumi keys rm <id>.[/dim]")


@keys_app.command("rm")
@_handle_errors
def keys_rm(
    key: str = typer.Argument(..., help="Key id (or the start of it), or its exact name."),
    yes: bool = _YES,
    api_url: Optional[str] = _API_URL,
    org: Optional[str] = _ORG,
) -> None:
    """Revoke an API key. Anything using it stops working immediately, and this can't be undone."""
    client = _get_client(api_url=api_url, org=org)
    target = _match_api_key(client.list_api_keys(), key)
    if target.revoked_at is not None:
        console.print(f"Key [bold]{escape(_printable(target.name))}[/bold] is already revoked.")
        return
    # Name the key, not just the id: a prefix that matched the wrong one is then easy to spot.
    _confirm(f"Revoke key '{_printable(target.name)}' ({target.id})? Anything using it stops working immediately.", yes=yes)
    with _pointing_to("harumi keys list"):
        client.revoke_api_key(target.id)
    console.print(f"[bold red]Revoked[/bold red] key [bold]{escape(_printable(target.name))}[/bold]. {_KEYS_WEB_HINT}")


# ---------------------------------------------------------------------------
# harumi datasources

# ---------------------------------------------------------------------------

datasources_app = _typer(help="Manage project datasources (database connections).")
app.add_typer(datasources_app, name="datasources")


_DATASOURCE_TYPES = ("postgresql", "mysql", "sqlserver", "oracle")
_TYPE_HELP = "One of: postgresql, mysql, sqlserver, oracle."


def _check_datasource_type(kind: Optional[str]) -> Optional[str]:
    """The type to send: lower-cased (the server matches exactly), or a refusal before the password prompt."""
    if kind is None:
        return None
    if kind.lower() in _DATASOURCE_TYPES:
        return kind.lower()
    close = difflib.get_close_matches(kind.lower(), _DATASOURCE_TYPES, n=1, cutoff=0.5)
    hint = f" Did you mean {close[0]}?" if close else ""
    _fail(f"Unsupported database type {escape(repr(kind))}.{hint} Use one of: {', '.join(_DATASOURCE_TYPES)}.")
    return kind


def _prompt_credentials(current: str = "credentials") -> str:
    return _prompt_hidden(f"Enter {current} (hidden)")


def _read_pem(path: Path, flag: str) -> str:
    """Read a certificate/key file as text, failing clearly if it can't be used."""
    try:
        text = path.read_text()
    except OSError as exc:
        _fail(f"Could not read {flag} from {str(path)!r}: {exc}")
        raise AssertionError("unreachable")  # _fail always raises
    if not text.strip():
        _fail(f"{str(path)!r} is empty — {flag} needs the PEM contents.")
    return text


def _proxy_tls_material(
    ca_cert: Optional[Path],
    client_cert: Optional[Path],
    client_key: Optional[Path],
) -> dict:
    """Turn the --proxy-tls-* file paths into the PEM strings the API stores in SSM.

    The flags take paths because these are multi-line PEM blobs; passing one
    inline would mean the certificate ends up in the user's shell history.
    """
    paths = {
        "proxy_tls_ca_cert": (ca_cert, "--proxy-tls-ca-cert"),
        "proxy_tls_client_cert": (client_cert, "--proxy-tls-client-cert"),
        "proxy_tls_client_key": (client_key, "--proxy-tls-client-key"),
    }
    return {
        field: _read_pem(path, flag)
        for field, (path, flag) in paths.items()
        if path is not None
    }


def _require_complete_proxy_config(
    proxy_host: Optional[str],
    proxy_port: Optional[int],
    material: dict,
) -> None:
    """Reject a half-specified --use-proxy before doing any work.

    The API requires the whole set (host, port and all three PEMs) whenever
    use_proxy is on, so checking here turns a wasted round trip — and a
    credentials prompt the user would have to answer again — into one message
    naming every flag that's still missing.
    """
    missing = [
        flag
        for flag, value in (
            ("--proxy-host", proxy_host),
            ("--proxy-port", proxy_port),
            ("--proxy-tls-ca-cert", material.get("proxy_tls_ca_cert")),
            ("--proxy-tls-client-cert", material.get("proxy_tls_client_cert")),
            ("--proxy-tls-client-key", material.get("proxy_tls_client_key")),
        )
        if not value
    ]
    if missing:
        _fail("--use-proxy also needs: " + ", ".join(missing) + ".")


def _reject_orphan_proxy_flags(
    use_proxy: bool,
    proxy_host: Optional[str],
    proxy_port: Optional[int],
    proxy_server_name: Optional[str],
    material: dict,
) -> None:
    """Catch the inverse mistake: proxy flags given without --use-proxy.

    Without this, `_proxy_tls_material` would already have read the PEM
    files for nothing and the datasource would be silently created as a
    plain, non-proxied connection with no warning that the proxy flags were
    ignored — easy to get wrong when scripting `datasources add`/`test`.
    """
    if use_proxy:
        return
    if proxy_host or proxy_port or proxy_server_name or material:
        _fail(
            "--proxy-host/--proxy-port/--proxy-server-name/--proxy-tls-* require --use-proxy."
        )


@datasources_app.command("list")
@_handle_errors
def datasources_list(
    project: Optional[str] = typer.Option(None, "--project", "-p", help="Project id. Uses the .harumi binding if omitted; at a terminal with neither, you pick from a list."),
    as_json: bool = _JSON,
    api_url: Optional[str] = _API_URL,
    org: Optional[str] = _ORG,
) -> None:
    """List datasources for a project."""
    project_id = _resolve_project(project, api_url, org)
    client = _get_client(api_url=api_url, org=org)

    result = client.list_datasources(project_id)
    if as_json:
        _emit_json([json_out.datasource(d) for d in result.datasources])
        return
    if not result.datasources:
        console.print("No datasources found.")
        return

    table = Table("name", "type", "host", "database", "use_proxy")
    for ds in result.datasources:
        table.add_row(_cell(ds.name), _cell(ds.type), _cell(ds.host or ""), _cell(ds.database or ""), "yes" if ds.use_proxy else "no")
    console.print(table)


@datasources_app.command("get")
@_handle_errors
def datasources_get(
    name: str = typer.Argument(..., help="Datasource name."),
    project: Optional[str] = typer.Option(None, "--project", "-p", help="Project id. Uses the .harumi binding if omitted; at a terminal with neither, you pick from a list."),
    as_json: bool = _JSON,
    api_url: Optional[str] = _API_URL,
    org: Optional[str] = _ORG,
) -> None:
    """Show details for one datasource (credentials are never returned)."""
    project_id = _resolve_project(project, api_url, org)
    client = _get_client(api_url=api_url, org=org)

    with _pointing_to("harumi datasources list"):
        ds = client.get_datasource(project_id, name)
    if as_json:
        _emit_json(json_out.datasource(ds))
        return
    table = Table("field", "value")
    for field in ("id", "name", "type", "host", "port", "database", "username", "use_proxy", "proxy_host"):
        table.add_row(field, _cell(getattr(ds, field, "") or ""))
    console.print(table)


@datasources_app.command("add")
@_handle_errors
def datasources_add(
    name: str = typer.Argument(..., help="Datasource name (unique per project)."),
    type: str = typer.Option(..., "--type", help=_TYPE_HELP, autocompletion=_completing(_DATASOURCE_TYPES)),
    host: Optional[str] = typer.Option(None, "--host", help="Database host."),
    port: Optional[int] = typer.Option(None, "--port", help="Database port."),
    database: Optional[str] = typer.Option(None, "--database", help="Database name."),
    username: Optional[str] = typer.Option(None, "--username", help="Database username."),
    use_proxy: bool = typer.Option(False, "--use-proxy", help="Route traffic via the mTLS proxy."),
    proxy_host: Optional[str] = typer.Option(None, "--proxy-host", help="Proxy target host. Used when --use-proxy is set."),
    proxy_port: Optional[int] = typer.Option(None, "--proxy-port", help="Proxy target port. Used when --use-proxy is set."),
    proxy_server_name: Optional[str] = typer.Option(None, "--proxy-server-name", help="Proxy TLS server name. Used when --use-proxy is set."),
    proxy_tls_ca_cert: Optional[Path] = typer.Option(None, "--proxy-tls-ca-cert", help="Path to the proxy CA certificate PEM. Required with --use-proxy."),
    proxy_tls_client_cert: Optional[Path] = typer.Option(None, "--proxy-tls-client-cert", help="Path to the client certificate PEM. Required with --use-proxy."),
    proxy_tls_client_key: Optional[Path] = typer.Option(None, "--proxy-tls-client-key", help="Path to the client private key PEM. Required with --use-proxy."),
    project: Optional[str] = typer.Option(None, "--project", "-p", help="Project id. Uses the .harumi binding if omitted; at a terminal with neither, you pick from a list."),
    api_url: Optional[str] = _API_URL,
    org: Optional[str] = _ORG,
) -> None:
    """Create a new datasource. Credentials are prompted interactively (never a flag)."""
    type = _check_datasource_type(type)  # type: ignore[assignment]
    project_id = _resolve_project(project, api_url, org)
    client = _get_client(api_url=api_url, org=org)

    # Read and check the proxy material before prompting, so a missing flag
    # doesn't cost the user a credentials prompt they have to repeat.
    tls_material = _proxy_tls_material(proxy_tls_ca_cert, proxy_tls_client_cert, proxy_tls_client_key)
    if use_proxy:
        _require_complete_proxy_config(proxy_host, proxy_port, tls_material)
    else:
        _reject_orphan_proxy_flags(use_proxy, proxy_host, proxy_port, proxy_server_name, tls_material)

    credentials = _prompt_credentials()

    body: dict = {
        "name": name,
        "type": type,
        "host": host,
        "port": port,
        "database": database,
        "username": username,
        "credentials": credentials,
        "use_proxy": use_proxy,
    }
    if use_proxy:
        body["proxy_host"] = proxy_host
        body["proxy_port"] = proxy_port
        if proxy_server_name:
            body["proxy_server_name"] = proxy_server_name
        body.update(tls_material)

    ds = client.create_datasource(project_id, body)
    console.print(f"[bold green]Created[/bold green] datasource [bold]{ds.name}[/bold] ({ds.type}).")


@datasources_app.command("update")
@_handle_errors
def datasources_update(
    name: str = typer.Argument(..., help="Datasource name."),
    new_name: Optional[str] = typer.Option(None, "--name", help="Rename the datasource."),
    type: Optional[str] = typer.Option(None, "--type", help=_TYPE_HELP, autocompletion=_completing(_DATASOURCE_TYPES)),
    host: Optional[str] = typer.Option(None, "--host", help="Database host."),
    port: Optional[int] = typer.Option(None, "--port", help="Database port."),
    database: Optional[str] = typer.Option(None, "--database", help="Database name."),
    username: Optional[str] = typer.Option(None, "--username", help="Database username."),
    set_credentials: bool = typer.Option(False, "--set-credentials", help="Prompt to replace the stored credentials."),
    use_proxy: Optional[bool] = typer.Option(None, "--use-proxy/--no-use-proxy", help="Route traffic via the mTLS proxy."),
    proxy_host: Optional[str] = typer.Option(None, "--proxy-host", help="Proxy target host. Used when --use-proxy is set."),
    proxy_port: Optional[int] = typer.Option(None, "--proxy-port", help="Proxy target port. Used when --use-proxy is set."),
    proxy_server_name: Optional[str] = typer.Option(None, "--proxy-server-name", help="Proxy TLS server name. Used when --use-proxy is set."),
    proxy_tls_ca_cert: Optional[Path] = typer.Option(None, "--proxy-tls-ca-cert", help="Path to a new proxy CA certificate PEM."),
    proxy_tls_client_cert: Optional[Path] = typer.Option(None, "--proxy-tls-client-cert", help="Path to a new client certificate PEM."),
    proxy_tls_client_key: Optional[Path] = typer.Option(None, "--proxy-tls-client-key", help="Path to a new client private key PEM."),
    project: Optional[str] = typer.Option(None, "--project", "-p", help="Project id. Uses the .harumi binding if omitted; at a terminal with neither, you pick from a list."),
    api_url: Optional[str] = _API_URL,
    org: Optional[str] = _ORG,
) -> None:
    """Partially update a datasource. Only provided fields are changed."""
    type = _check_datasource_type(type)
    project_id = _resolve_project(project, api_url, org)
    client = _get_client(api_url=api_url, org=org)

    body: dict = {}
    if new_name:
        body["name"] = new_name
    if type:
        body["type"] = type
    if host:
        body["host"] = host
    if port is not None:
        body["port"] = port
    if database:
        body["database"] = database
    if username:
        body["username"] = username
    if use_proxy is not None:
        body["use_proxy"] = use_proxy
    if proxy_host:
        body["proxy_host"] = proxy_host
    if proxy_port is not None:
        body["proxy_port"] = proxy_port
    if proxy_server_name:
        body["proxy_server_name"] = proxy_server_name
    # Certificates are rotatable one at a time: the API keeps whichever parts of
    # the stored bundle this request doesn't mention, so only the flags actually
    # passed are sent. Completeness is the API's call, since it alone knows what
    # the datasource already has.
    body.update(_proxy_tls_material(proxy_tls_ca_cert, proxy_tls_client_cert, proxy_tls_client_key))
    if set_credentials:
        body["credentials"] = _prompt_credentials()

    if not body:
        _fail("No fields to update. Pass at least one flag (e.g. --host, --set-credentials).")

    with _pointing_to("harumi datasources list"):
        ds = client.update_datasource(project_id, name, body)
    console.print(f"[bold green]Updated[/bold green] datasource [bold]{ds.name}[/bold].")


@datasources_app.command("rm")
@_handle_errors
def datasources_rm(
    name: str = typer.Argument(..., help="Datasource name."),
    yes: bool = _YES,
    project: Optional[str] = typer.Option(None, "--project", "-p", help="Project id. Uses the .harumi binding if omitted; at a terminal with neither, you pick from a list."),
    api_url: Optional[str] = _API_URL,
    org: Optional[str] = _ORG,
) -> None:
    """Delete a datasource (removes the DB row and its stored credentials)."""
    project_id = _resolve_project(project, api_url, org)

    _confirm(f"Delete datasource '{_printable(name)}'? Its stored credentials are deleted with it. This cannot be undone.", yes=yes)

    client = _get_client(api_url=api_url, org=org)
    with _pointing_to("harumi datasources list"):
        ds = client.delete_datasource(project_id, name)
    console.print(f"[bold red]Deleted[/bold red] datasource [bold]{ds.name}[/bold].")


@datasources_app.command("test")
@_handle_errors
def datasources_test(
    type: str = typer.Option(..., "--type", help=_TYPE_HELP, autocompletion=_completing(_DATASOURCE_TYPES)),
    host: str = typer.Option(..., "--host", help="Database host."),
    port: int = typer.Option(..., "--port", help="Database port."),
    database: str = typer.Option(..., "--database", help="Database name."),
    username: str = typer.Option(..., "--username", help="Database username."),
    use_proxy: bool = typer.Option(False, "--use-proxy", help="Route traffic via the mTLS proxy."),
    proxy_host: Optional[str] = typer.Option(None, "--proxy-host", help="Proxy target host. Used when --use-proxy is set."),
    proxy_port: Optional[int] = typer.Option(None, "--proxy-port", help="Proxy target port. Used when --use-proxy is set."),
    proxy_server_name: Optional[str] = typer.Option(None, "--proxy-server-name", help="Proxy TLS server name. Used when --use-proxy is set."),
    proxy_tls_ca_cert: Optional[Path] = typer.Option(None, "--proxy-tls-ca-cert", help="Path to the proxy CA certificate PEM. Required with --use-proxy."),
    proxy_tls_client_cert: Optional[Path] = typer.Option(None, "--proxy-tls-client-cert", help="Path to the client certificate PEM. Required with --use-proxy."),
    proxy_tls_client_key: Optional[Path] = typer.Option(None, "--proxy-tls-client-key", help="Path to the client private key PEM. Required with --use-proxy."),
    api_url: Optional[str] = _API_URL,
    org: Optional[str] = _ORG,
) -> None:
    """Test a connection without persisting it. Credentials are prompted interactively."""
    type = _check_datasource_type(type)  # type: ignore[assignment]
    client = _get_client(api_url=api_url, org=org)

    tls_material = _proxy_tls_material(proxy_tls_ca_cert, proxy_tls_client_cert, proxy_tls_client_key)
    if use_proxy:
        _require_complete_proxy_config(proxy_host, proxy_port, tls_material)
    else:
        _reject_orphan_proxy_flags(use_proxy, proxy_host, proxy_port, proxy_server_name, tls_material)

    credentials = _prompt_credentials()

    body: dict = {
        "type": type,
        "host": host,
        "port": port,
        "database": database,
        "username": username,
        "credentials": credentials,
        "use_proxy": use_proxy,
    }
    if use_proxy:
        body["proxy_host"] = proxy_host
        body["proxy_port"] = proxy_port
        if proxy_server_name:
            body["proxy_server_name"] = proxy_server_name
        body.update(tls_material)

    result = client.test_datasource_connection(body)
    if result.success:
        console.print(f"[bold green]Success[/bold green]: {result.message}")
    else:
        _fail(result.message)


@datasources_app.command("query")
@_handle_errors
def datasources_query(
    name: str = typer.Argument(..., help="Datasource name."),
    sql: str = typer.Option(..., "--sql", help="SELECT/WITH-only SQL to run."),
    limit: int = typer.Option(10000, "--limit", help="Max rows to return (server-capped at 100000)."),
    csv: Optional[Path] = typer.Option(None, "--csv", help="Write results to this CSV path instead of printing a table."),
    project: Optional[str] = typer.Option(None, "--project", "-p", help="Project id. Uses the .harumi binding if omitted; at a terminal with neither, you pick from a list."),
    api_url: Optional[str] = _API_URL,
    org: Optional[str] = _ORG,
) -> None:
    """Run a read-only query against a datasource (SELECT/WITH-only, row-capped server-side)."""
    project_id = _resolve_project(project, api_url, org)
    client = _get_client(api_url=api_url, org=org)

    with _pointing_to("harumi datasources list"):
        result = client.execute_datasource_query(project_id, name, sql, limit=limit)

    if csv:
        import csv as csv_module

        with open(csv, "w", newline="") as f:
            writer = csv_module.writer(f)
            writer.writerow(result.columns)
            writer.writerows(result.data)
        console.print(f"Wrote {result.row_count} rows to {csv}")
    else:
        table = Table()
        for column in result.columns:
            table.add_column(Text(_printable(column)))  # Table(*headers) would read a string as markup
        for row in result.data:
            table.add_row(*(_cell(v) for v in row))
        console.print(table)
        console.print(f"[dim]{result.row_count} row(s) returned.[/dim]")

    if result.was_limited:
        console.print(
            f"[yellow]Result was truncated at the server-side row cap "
            f"({result.max_rows}). Add --limit or narrow your query.[/yellow]"
        )


# ---------------------------------------------------------------------------
# harumi schedules
# ---------------------------------------------------------------------------

schedules_app = _typer(help="Manage project cron schedules for git-ref runs.")
app.add_typer(schedules_app, name="schedules")


def _run_id(client: Client, project_id: str, typed: str) -> str:
    """The full id for what the user typed: a whole id as given (no lookup), or the start of exactly one run."""
    if _FULL_ID.match(typed):
        return typed
    return _match_by_id(client.list_runs(project_id), typed, "run", "harumi runs list").id


def _one_ref(*, git_tag: Optional[str], git_branch: Optional[str], git_commit: Optional[str]) -> None:
    """A schedule follows a tag or a branch/commit, never both."""
    if git_tag and (git_branch or git_commit):
        _fail("--git-tag cannot be combined with --git-branch or --git-commit: a schedule follows a tag or a branch, not both.")


def _schedule_id(client: Client, project_id: str, typed: str) -> str:
    """The full id for what the user typed: a full id as given, or the start of exactly one."""
    if _FULL_ID.match(typed):
        return typed
    return _match_by_id(client.list_schedules(project_id), typed, "schedule", "harumi schedules list").id


def _pick_schedule(client: Client, project_id: str, action: str) -> Optional[str]:
    return _pick_row(
        client.list_schedules(project_id), action, "schedule", "harumi schedules add",
        label=lambda sc: f"{sc.cron}  {_ref_label(sc.git_branch, sc.git_tag)}",
        hint=lambda sc: sc.command or "the project's command",
        flag="the SCHEDULE_ID argument",
    )


@schedules_app.command("list")
@_handle_errors
def schedules_list(
    project: Optional[str] = typer.Option(None, "--project", "-p", help="Project id. Uses the .harumi binding if omitted; at a terminal with neither, you pick from a list."),
    as_json: bool = _JSON,
    api_url: Optional[str] = _API_URL,
    org: Optional[str] = _ORG,
) -> None:
    """List cron schedules for a project."""
    project_id = _resolve_project(project, api_url, org)
    client = _get_client(api_url=api_url, org=org)

    schedules = client.list_schedules(project_id)
    if as_json:
        _emit_json([json_out.schedule(sc) for sc in schedules])
        return
    if not schedules:
        console.print('No schedules yet. Add one with [bold]harumi schedules add --cron "0 9 * * *"[/bold].')
        return

    # Only the first 8 characters of the id: get, update and rm accept the start of an id, and the
    # whole id left no room for the rest. The kernel is in `schedules get`.
    table = Table("id", "cron (UTC)", "branch", "last run", "command")
    table.columns[0].no_wrap = True
    table.columns[1].no_wrap = True
    for sc in schedules:
        table.add_row(
            _cell(sc.id[:8]),
            _cell(sc.cron),
            _cell(_ref_label(sc.git_branch, sc.git_tag)),
            _cell(sc.last_executed_at.strftime("%Y-%m-%d %H:%M") if sc.last_executed_at else "never"),
            _cell(sc.command or "the project's command"),
        )
    console.print(table)


@schedules_app.command("get")
@_handle_errors
def schedules_get(
    schedule_id: Optional[str] = typer.Argument(None, help="Schedule id, or the start of it. Pick from a list if omitted."),
    project: Optional[str] = typer.Option(None, "--project", "-p", help="Project id. Uses the .harumi binding if omitted; at a terminal with neither, you pick from a list."),
    as_json: bool = _JSON,
    api_url: Optional[str] = _API_URL,
    org: Optional[str] = _ORG,
) -> None:
    """Show details for one schedule."""
    project_id = _resolve_project(project, api_url, org)
    client = _get_client(api_url=api_url, org=org)

    if schedule_id is None:
        if as_json:
            _fail("Pass the schedule id: [bold]harumi schedules get <id> --json[/bold]. Find it with [bold]harumi schedules list[/bold].")
        schedule_id = _pick_schedule(client, project_id, "show")
        if schedule_id is None:
            return
    with _pointing_to("harumi schedules list"):
        s = client.get_schedule(project_id, _schedule_id(client, project_id, schedule_id))
    if as_json:
        _emit_json(json_out.schedule(s))
        return
    table = Table("field", "value")
    for field in (
        "id",
        "cron",
        "start_at",
        "git_branch",
        "git_tag",
        "git_commit",
        "command",
        "kernel_spec",
        "output_format",
        "email_to",
        "status",
        "last_executed_at",
    ):
        value = getattr(s, field, "")
        if field in ("git_branch", "git_tag") and not value:
            continue  # a schedule follows a branch or a tag: show only the one it has
        table.add_row(field, _cell(value or ""))
    console.print(table)


@schedules_app.command("add")
@_handle_errors
def schedules_add(
    cron: str = typer.Option(..., "--cron", help='Raw 5-field cron expression, interpreted in UTC (e.g. "0 9 * * *").'),
    start_at: Optional[str] = typer.Option(None, "--start-at", help="ISO-8601 datetime. Defaults to now (UTC)."),
    git_branch: Optional[str] = typer.Option(None, "--git-branch", help="Branch to run on each fire (default: main)."),
    git_tag: Optional[str] = typer.Option(None, "--git-tag", help="Run whatever this tag points at on each fire, instead of a branch."),
    git_commit: Optional[str] = typer.Option(None, "--git-commit", help="Pin to a specific commit instead of the branch tip."),
    command: Optional[str] = typer.Option(None, "--command", help="Override the harumi.toml command."),
    kernel: Optional[str] = typer.Option(None, "--kernel", help="Kernel to run on (see `harumi specs`), overriding the project's."),
    output_format: Optional[str] = typer.Option(None, "--output-format", help="Output format for scheduled runs."),
    email_to: Optional[str] = typer.Option(None, "--email-to", help="only-me | everyone | comma-separated emails."),
    project: Optional[str] = typer.Option(None, "--project", "-p", help="Project id. Uses the .harumi binding if omitted; at a terminal with neither, you pick from a list."),
    api_url: Optional[str] = _API_URL,
    org: Optional[str] = _ORG,
) -> None:
    """Create a new cron schedule for a project.

    Cron is validated server-side (croniter) — an invalid expression returns
    a clear 400 error. The cron is interpreted in UTC, and a schedule cannot
    fire more often than every 5 minutes.

    A schedule follows a branch (default main) or a tag, not both: with
    --git-tag it runs whatever the tag points at each time it fires.
    """
    _one_ref(git_tag=git_tag, git_branch=git_branch, git_commit=git_commit)
    project_id = _resolve_project(project, api_url, org)
    client = _get_client(api_url=api_url, org=org)

    from datetime import datetime, timezone

    body: dict = {
        "cron": cron,
        "start_at": start_at or datetime.now(timezone.utc).isoformat(),
    }
    if git_tag:
        body["git_tag"] = git_tag
    else:
        body["git_branch"] = git_branch or "main"
    if git_commit:
        body["git_commit"] = git_commit
    if command:
        body["command"] = command
    if kernel:
        body["kernel_spec"] = kernel
    if output_format:
        body["output_format"] = output_format
    if email_to:
        body["email_to"] = email_to

    schedule = client.create_schedule(project_id, body)
    console.print(
        f"[bold green]Created[/bold green] schedule [bold]{schedule.id}[/bold] "
        f"(cron=[bold]{schedule.cron}[/bold], UTC)."
    )


@schedules_app.command("update")
@_handle_errors
def schedules_update(
    schedule_id: Optional[str] = typer.Argument(None, help="Schedule id, or the start of it. Pick from a list if omitted."),
    cron: Optional[str] = typer.Option(None, "--cron", help='Raw 5-field cron expression, interpreted in UTC (e.g. "0 9 * * *").'),
    start_at: Optional[str] = typer.Option(None, "--start-at", help="ISO-8601 datetime."),
    git_branch: Optional[str] = typer.Option(None, "--git-branch", help="Branch to run on each fire (replaces a tag)."),
    git_tag: Optional[str] = typer.Option(None, "--git-tag", help="Run whatever this tag points at on each fire (replaces the branch)."),
    git_commit: Optional[str] = typer.Option(None, "--git-commit", help="Pin to a specific commit instead of the branch tip."),
    command: Optional[str] = typer.Option(None, "--command", help="Override the harumi.toml command."),
    kernel: Optional[str] = typer.Option(None, "--kernel", help="Kernel to run on (see `harumi specs`), overriding the project's."),
    output_format: Optional[str] = typer.Option(None, "--output-format", help="Output format for scheduled runs."),
    email_to: Optional[str] = typer.Option(None, "--email-to", help="only-me | everyone | comma-separated emails."),
    project: Optional[str] = typer.Option(None, "--project", "-p", help="Project id. Uses the .harumi binding if omitted; at a terminal with neither, you pick from a list."),
    api_url: Optional[str] = _API_URL,
    org: Optional[str] = _ORG,
) -> None:
    """Partially update a cron schedule. Only provided fields are changed."""
    _one_ref(git_tag=git_tag, git_branch=git_branch, git_commit=git_commit)
    project_id = _resolve_project(project, api_url, org)
    client = _get_client(api_url=api_url, org=org)

    body: dict = {}
    if cron:
        body["cron"] = cron
    if start_at:
        body["start_at"] = start_at
    if git_branch:
        body["git_branch"] = git_branch
    if git_tag:
        body["git_tag"] = git_tag
    if git_commit:
        body["git_commit"] = git_commit
    if command:
        body["command"] = command
    if kernel:
        body["kernel_spec"] = kernel
    if output_format:
        body["output_format"] = output_format
    if email_to:
        body["email_to"] = email_to

    if not body:
        _fail("No fields to update. Pass at least one flag (e.g. --cron, --start-at).")

    if schedule_id is None:
        schedule_id = _pick_schedule(client, project_id, "update")
        if schedule_id is None:
            return
    with _pointing_to("harumi schedules list"):
        schedule = client.update_schedule(project_id, _schedule_id(client, project_id, schedule_id), body)
    console.print(f"[bold green]Updated[/bold green] schedule [bold]{schedule.id}[/bold].")


@schedules_app.command("rm")
@_handle_errors
def schedules_rm(
    schedule_id: Optional[str] = typer.Argument(None, help="Schedule id, or the start of it. Pick from a list if omitted."),
    yes: bool = _YES,
    project: Optional[str] = typer.Option(None, "--project", "-p", help="Project id. Uses the .harumi binding if omitted; at a terminal with neither, you pick from a list."),
    api_url: Optional[str] = _API_URL,
    org: Optional[str] = _ORG,
) -> None:
    """Delete a cron schedule. This is the only way to stop it firing — there is no pause/enable flag."""
    if schedule_id is None and yes:
        # --yes removes the question, so nothing would stand between a slip in a list and a deleted schedule.
        _fail("Say which schedule to delete: [bold]harumi schedules rm <schedule id> --yes[/bold]. Find the id with [bold]harumi schedules list[/bold].")
    project_id = _resolve_project(project, api_url, org)
    client = _get_client(api_url=api_url, org=org)

    if schedule_id is None:
        schedule_id = _pick_schedule(client, project_id, "delete")
        if schedule_id is None:
            return
    schedule_id = _schedule_id(client, project_id, schedule_id)

    what = f"'{schedule_id}'"
    if not yes:
        try:
            sc = client.get_schedule(project_id, schedule_id)
            what = f"'{_printable(sc.cron)}' on {_printable(_ref_label(sc.git_branch, sc.git_tag))}" + (f" running {_printable(sc.command)}" if sc.command else "") + f" ({schedule_id[:8]})"
        except ApiError:
            pass  # the delete below says what is wrong; the question can do without the description
    _confirm(f"Delete schedule {what}? It stops firing for good. This cannot be undone.", yes=yes)

    with _pointing_to("harumi schedules list"):
        schedule = client.delete_schedule(project_id, schedule_id)
    console.print(f"[bold red]Deleted[/bold red] schedule [bold]{schedule.id}[/bold].")


# ---------------------------------------------------------------------------
# harumi secrets
# ---------------------------------------------------------------------------

secrets_app = _typer(help="Manage project secrets (environment variables).")
app.add_typer(secrets_app, name="secrets")


# What SSM can store under /harumi/projects/<id>/secrets/<name> without nesting: no "/" and no spaces.
# The API checks nothing itself, so anything else fails inside AWS as a 500, after the value was typed.
_SECRET_NAME_STORABLE = re.compile(r"^[A-Za-z0-9_.\-]+$")
# What a shell can read as $NAME, and what the web app's form requires. A secret saved earlier under
# something else (`my-key`) may exist, so this only warns: refusing would stop it being rotated.
_SECRET_NAME_ENV = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


@secrets_app.command("list")
@_handle_errors
def secrets_list(
    project: Optional[str] = typer.Option(None, "--project", "-p", help="Project id. Uses the .harumi binding if omitted; at a terminal with neither, you pick from a list."),
    as_json: bool = _JSON,
    api_url: Optional[str] = _API_URL,
    org: Optional[str] = _ORG,
) -> None:
    """List secret names for a project. Values are never printed by `list`."""
    project_id = _resolve_project(project, api_url, org)
    client = _get_client(api_url=api_url, org=org)

    secrets = client.list_secrets(project_id)
    if as_json:
        _emit_json([json_out.secret(sec) for sec in secrets])
        return
    if not secrets:
        console.print("No secrets yet. Add one with [bold]harumi secrets set API_KEY[/bold].")
        return

    table = Table("name")
    for secret in secrets:
        table.add_row(_cell(secret.name))
    console.print(table)


@secrets_app.command("set")
@_handle_errors
def secrets_set(
    name: str = typer.Argument(..., help="Secret (env var) name."),
    project: Optional[str] = typer.Option(None, "--project", "-p", help="Project id. Uses the .harumi binding if omitted; at a terminal with neither, you pick from a list."),
    api_url: Optional[str] = _API_URL,
    org: Optional[str] = _ORG,
) -> None:
    """Create or overwrite a secret. The value is prompted interactively (never a flag)."""
    if name in (".", "..") or not _SECRET_NAME_STORABLE.match(name):  # "." and ".." are path segments, not names
        _fail(
            f"'{escape(_printable(name))}' can't be a secret name: use letters, digits, underscores, dashes and "
            "dots, with no spaces or slashes (for example [bold]API_KEY[/bold])."
        )
    if not _SECRET_NAME_ENV.match(name):
        err_console.print(
            f"[yellow]Note:[/yellow] '{escape(name)}' is not a valid environment variable name (letters, digits "
            "and underscores, not starting with a digit), so a shell cannot read it as a variable. "
            "Saving it anyway."
        )
    project_id = _resolve_project(project, api_url, org)
    client = _get_client(api_url=api_url, org=org)

    try:
        existed = any(sec.name == name for sec in client.list_secrets(project_id))
    except ApiError:
        existed = False  # only affects the wording below; the secret is set either way
    value = _prompt_hidden(f"Enter value for {name!r} (hidden)")
    client.create_secret(project_id, name, value)
    verb = "Replaced" if existed else "Set"
    console.print(f"[bold green]{verb}[/bold green] secret [bold]{escape(name)}[/bold]." + (" The old value is gone." if existed else ""))


@secrets_app.command("rm")
@_handle_errors
def secrets_rm(
    name: str = typer.Argument(..., help="Secret name."),
    yes: bool = _YES,
    project: Optional[str] = typer.Option(None, "--project", "-p", help="Project id. Uses the .harumi binding if omitted; at a terminal with neither, you pick from a list."),
    api_url: Optional[str] = _API_URL,
    org: Optional[str] = _ORG,
) -> None:
    """Delete a secret."""
    project_id = _resolve_project(project, api_url, org)

    _confirm(f"Delete secret '{_printable(name)}'? Runs that read it will no longer find it. This cannot be undone.", yes=yes)

    client = _get_client(api_url=api_url, org=org)
    with _pointing_to("harumi secrets list"):
        client.delete_secret(project_id, name)
    console.print(f"[bold red]Deleted[/bold red] secret [bold]{name}[/bold].")


# ---------------------------------------------------------------------------
# harumi memories
# ---------------------------------------------------------------------------

memories_app = _typer(help="Manage project memories (notes the project's chat remembers).")
app.add_typer(memories_app, name="memories")

_MEMORY_MODES = ("always", "on_demand")
_MEMORY_PREVIEW_CHARS = 80
# Mirrors MemoryContent in harumi-api/src/api/memories/schemas.py: stripped, 1-4000 chars.
_MEMORY_MAX_CHARS = 4000


def _check_memory_mode(mode: Optional[str]) -> Optional[str]:
    if mode is not None and mode not in _MEMORY_MODES:
        _fail(f"Invalid --mode {mode!r}. Use one of: {', '.join(_MEMORY_MODES)}.")
    return mode


def _check_memory_content(content: str) -> str:
    """Reject text the API would 422 on, before spending a request on it."""
    if not content.strip():
        _fail("Memory content can't be empty.")
    if len(content.strip()) > _MEMORY_MAX_CHARS:
        _fail(f"Memory content is too long ({len(content.strip())} characters; the limit is {_MEMORY_MAX_CHARS}).")
    return content


def _memory_preview(content: str) -> str:
    flat = " ".join(content.split())
    if len(flat) <= _MEMORY_PREVIEW_CHARS:
        return flat
    return flat[: _MEMORY_PREVIEW_CHARS - 1] + "…"


def _memory_id(client: Client, project_id: str, typed: str) -> str:
    """The full id of the memory `typed` names (an id, or the start of one)."""
    if _FULL_ID.match(typed):
        return typed
    return _match_by_id(client.list_memories(project_id), typed, "memory", "harumi memories list").id


@contextlib.contextmanager
def _memory_errors(client: Client, project_id: str, memory_id: str):
    """Turn the API's 404 into the real reason.

    The listing includes the workspace's memories, which can be read here but not changed, and the
    API answers 404 for them as it does for an id that does not exist. Only on a 404 do we look
    which of the two it is, so a change that works costs no extra request.
    """
    try:
        yield
    except ApiError as exc:
        if exc.status_code != 404:
            raise
        known = next((m for m in client.list_memories(project_id) if m.id == memory_id), None)
        if known is not None and known.scope != "project":
            where = "personal workspace" if known.scope == "user" else "organization"
            _fail(
                f"That memory belongs to your {where}, not to this project, so it can't be changed here. "
                "Change it in the workspace's own settings in the web app."
            )
        _fail(f"{escape(str(exc))}\nSee what exists with [bold]harumi memories list[/bold].")


def _pick_memory(client: Client, project_id: str, action: str) -> Optional[str]:
    rows = [m for m in client.list_memories(project_id) if m.scope == "project"]
    return _pick_row(
        rows, action, "memory", 'harumi memories add "..."',
        label=lambda m: _memory_preview(m.content),
        hint=lambda m: m.retrieval_mode,
        flag="the MEMORY_ID argument",
    )


_MODE_HELP = "'always' loads the memory into every chat; 'on_demand' (default) only when retrieved."


@memories_app.command("list")
@_handle_errors
def memories_list(
    query: Optional[str] = typer.Option(None, "--query", "-q", help="Full-text search over memory content."),
    mode: Optional[str] = typer.Option(None, "--mode", help="Only 'always' or only 'on_demand' memories.", autocompletion=_completing(_MEMORY_MODES)),
    project: Optional[str] = typer.Option(None, "--project", "-p", help="Project id. Uses the .harumi binding if omitted; at a terminal with neither, you pick from a list."),
    as_json: bool = _JSON,
    api_url: Optional[str] = _API_URL,
    org: Optional[str] = _ORG,
) -> None:
    """List a project's memories, plus those inherited from its workspace.

    Inherited rows (scope 'organization' or 'user') are read-only here: edit
    or remove them from the workspace's own settings.
    """
    _check_memory_mode(mode)
    project_id = _resolve_project(project, api_url, org)
    client = _get_client(api_url=api_url, org=org)

    memories = client.list_memories(project_id, query=query, retrieval_mode=mode)
    if as_json:
        _emit_json([json_out.memory(m) for m in memories])
        return
    if not memories:
        console.print('No memories yet. Add one with [bold]harumi memories add "..."[/bold].')
        return

    table = Table("id", "scope", "mode", "content", "updated")
    table.columns[0].no_wrap = True
    for m in memories:
        table.add_row(
            _cell(m.id[:8]),  # the start of the id: edit and rm accept it
            _cell(m.scope),
            _cell(m.retrieval_mode),
            _cell(_memory_preview(m.content)),
            _cell(m.updated_at.strftime("%Y-%m-%d") if m.updated_at else ""),
        )
    console.print(table)


@memories_app.command("add")
@_handle_errors
def memories_add(
    content: Optional[str] = typer.Argument(None, help="The memory text (1-4000 characters), or - to read it from standard input. Prompted for at a terminal if omitted."),
    mode: str = typer.Option("on_demand", "--mode", help=_MODE_HELP, autocompletion=_completing(_MEMORY_MODES)),
    project: Optional[str] = typer.Option(None, "--project", "-p", help="Project id. Uses the .harumi binding if omitted; at a terminal with neither, you pick from a list."),
    api_url: Optional[str] = _API_URL,
    org: Optional[str] = _ORG,
) -> None:
    """Add a memory to the project, visible to every member with access to it."""
    _check_memory_mode(mode)
    project_id = _resolve_project(project, api_url, org)

    if content == "-":
        content = sys.stdin.read().strip()  # explicit, so a command run with no input never waits on a pipe
    elif content is None:
        if not interactive.is_interactive():
            _fail(
                'Pass the memory text: [bold]harumi memories add "Always report cost in USD."[/bold] '
                "(or [bold]-[/bold] to read it from standard input)."
            )
        content = typer.prompt("Memory")
    _check_memory_content(content)

    client = _get_client(api_url=api_url, org=org)
    memory = client.create_memory(project_id, content, retrieval_mode=mode)
    console.print(f"[bold green]Added[/bold green] memory [bold]{memory.id}[/bold].")


@memories_app.command("edit")
@_handle_errors
def memories_edit(
    memory_id: Optional[str] = typer.Argument(None, help="Memory id, or the start of it. Pick from a list if omitted."),
    content: Optional[str] = typer.Option(None, "--content", help="New memory text."),
    mode: Optional[str] = typer.Option(None, "--mode", help="New retrieval mode: 'always' or 'on_demand'.", autocompletion=_completing(_MEMORY_MODES)),
    project: Optional[str] = typer.Option(None, "--project", "-p", help="Project id. Uses the .harumi binding if omitted; at a terminal with neither, you pick from a list."),
    api_url: Optional[str] = _API_URL,
    org: Optional[str] = _ORG,
) -> None:
    """Edit a project memory's text and/or retrieval mode. Only provided fields change."""
    _check_memory_mode(mode)
    project_id = _resolve_project(project, api_url, org)

    if content is None and mode is None:
        _fail("No fields to update. Pass --content and/or --mode.")
    if content is not None:
        _check_memory_content(content)

    client = _get_client(api_url=api_url, org=org)
    if memory_id is None:
        memory_id = _pick_memory(client, project_id, "edit")
        if memory_id is None:
            return
    memory_id = _memory_id(client, project_id, memory_id)
    with _memory_errors(client, project_id, memory_id):
        memory = client.update_memory(project_id, memory_id, content=content, retrieval_mode=mode)
    console.print(f"[bold green]Updated[/bold green] memory [bold]{memory.id}[/bold].")


@memories_app.command("rm")
@_handle_errors
def memories_rm(
    memory_id: Optional[str] = typer.Argument(None, help="Memory id, or the start of it. Pick from a list if omitted."),
    yes: bool = _YES,
    project: Optional[str] = typer.Option(None, "--project", "-p", help="Project id. Uses the .harumi binding if omitted; at a terminal with neither, you pick from a list."),
    api_url: Optional[str] = _API_URL,
    org: Optional[str] = _ORG,
) -> None:
    """Delete a project memory."""
    if memory_id is None and yes:
        # --yes removes the question, so nothing would stand between a slip in a list and a deleted memory.
        _fail("Say which memory to delete: [bold]harumi memories rm <memory id> --yes[/bold]. Find the id with [bold]harumi memories list[/bold].")
    project_id = _resolve_project(project, api_url, org)
    client = _get_client(api_url=api_url, org=org)

    if memory_id is None:
        memory_id = _pick_memory(client, project_id, "delete")
        if memory_id is None:
            return
    memory_id = _memory_id(client, project_id, memory_id)

    what = f"'{memory_id}'"
    if not yes:
        try:
            found = next((m for m in client.list_memories(project_id) if m.id == memory_id), None)
            if found:
                what = f"\"{_memory_preview(_printable(found.content))}\" ({memory_id[:8]})"
        except ApiError:
            pass
    _confirm(f"Delete memory {what}? This cannot be undone.", yes=yes)

    with _memory_errors(client, project_id, memory_id):
        memory = client.delete_memory(project_id, memory_id)
    console.print(f"[bold red]Deleted[/bold red] memory [bold]{memory.id}[/bold].")


@memories_app.command("sync")
@_handle_errors
def memories_sync(
    agent: str = typer.Option(..., "--agent", "-a", help=f"Source agent: {', '.join(hooks_mod.SOURCE_AGENTS)}."),
    transcript: Optional[Path] = typer.Option(None, "--transcript", help="Path to the session transcript file."),
    session_id: Optional[str] = typer.Option(None, "--session-id", help="External session identifier."),
    cwd: Optional[Path] = typer.Option(None, "--cwd", help="Working directory used to resolve .harumi/config.json."),
    use_stdin: bool = typer.Option(False, "--stdin", help="Read the agent hook JSON payload from standard input."),
    background: bool = typer.Option(False, "--background", help="Detach and return immediately (for IDE hooks)."),
    project: Optional[str] = typer.Option(None, "--project", "-p", help="Project id. Uses the .harumi binding if omitted."),
    as_json: bool = _JSON,
    api_url: Optional[str] = _API_URL,
    org: Optional[str] = _ORG,
) -> None:
    """Sync a local IDE agent session into project memories when auto_memories is enabled."""
    if agent not in hooks_mod.SOURCE_AGENTS:
        _fail(f"Invalid --agent {agent!r}. Use one of: {', '.join(hooks_mod.SOURCE_AGENTS)}.")
        return

    raw_stdin: Optional[str] = None
    payload: Optional[dict[str, Any]] = None
    if use_stdin:
        raw_stdin = sys.stdin.read()
        if raw_stdin.strip():
            try:
                parsed = json.loads(raw_stdin)
            except json.JSONDecodeError:
                _fail("Invalid JSON on stdin.")
                return
            if isinstance(parsed, dict):
                payload = parsed

    if background:
        hooks_mod.spawn_background_sync(
            source_agent=agent,
            raw_stdin=raw_stdin,
            session_id=session_id,
            transcript_path=transcript,
            cwd=cwd,
            project_id=project,
            api_url=api_url,
            org=org,
        )
        if as_json:
            _emit_json({"status": "queued"})
        return

    resolved_cwd = cwd or (Path(str(payload["cwd"])).expanduser() if payload and payload.get("cwd") else Path.cwd())
    resolved_project = hooks_mod.resolve_project_for_dir(resolved_cwd, project)
    if not resolved_project:
        if as_json:
            _emit_json({"status": "unlinked"})
        return

    if not auth.has_session():
        if as_json:
            _emit_json({"status": "unauthenticated", "project_id": resolved_project})
        return

    client = _get_client(api_url=api_url, org=org)
    result = hooks_mod.sync_conversation(
        source_agent=agent,
        session_id=session_id,
        transcript_path=transcript,
        payload=payload,
        cwd=resolved_cwd,
        project_id=resolved_project,
        client=client,
    )
    if as_json:
        _emit_json(result)
        return
    console.print(f"Sync {escape(result['status'])} for project {escape(resolved_project[:8])}.")


# ---------------------------------------------------------------------------
# harumi org
# ---------------------------------------------------------------------------

org_app = _typer(help="Manage organizations and their members.")
app.add_typer(org_app, name="org")


org_app.command("use")(org_use)


_ORG_ROLES = ("admin", "member", "viewer")  # "owner" is the creator's alone; see `_resolve_org_roles`


def _resolve_org_roles(client: Client, org_id: str, requested: list[str]) -> tuple[Optional[str], Optional[list[str]], str]:
    """Turn requested `--role` values into `(legacy_role, role_ids, display_label)`.

    A single built-in preset (`admin`, `member`, `viewer`) stays on the legacy `role`
    field with no extra request. Multiple roles or custom role names/ids are resolved
    against `GET /users/organizations/{org_id}/roles` into `role_ids`.
    """
    cleaned = [r.strip() for r in requested if r.strip()]
    if not cleaned:
        _fail("Pass at least one role with [bold]--role[/bold]. See them with [bold]harumi org roles[/bold].")
    for raw in cleaned:
        if raw.lower() == "owner":
            _fail(
                "The owner role can't be given: an organization has one owner, the person who created it. "
                "Transfer ownership from the organization's settings in the web app."
            )
    if len(cleaned) == 1 and cleaned[0].lower() in _ORG_ROLES:
        wanted = cleaned[0].lower()
        return wanted, None, wanted

    available = [r for r in client.list_organization_roles(org_id) if not r.is_everyone]
    matched = []
    seen_ids: set[str] = set()
    for raw in cleaned:
        low = raw.lower()
        if low in ("@everyone", "everyone"):
            _fail("The @everyone role applies to every member automatically and can't be assigned manually.")
        by_name = [r for r in available if r.name.lower() == low]
        candidates = by_name or [r for r in available if r.id.lower().startswith(low)]
        if len(candidates) == 1:
            role_obj = candidates[0]
        elif len(candidates) > 1:
            names = ", ".join(f"{_printable(r.name)} ({r.id[:8]})" for r in candidates)
            _fail(f"'{escape(raw)}' matches more than one role: {escape(names)}. Use more of the id.")
        else:
            known = ", ".join(_printable(r.name) for r in available)
            close = difflib.get_close_matches(low, [r.name.lower() for r in available], n=1, cutoff=0.5)
            hint = f" Did you mean {escape(next(r.name for r in available if r.name.lower() == close[0]))}?" if close else ""
            _fail(f"Unknown role {escape(repr(raw))}.{hint} Available roles: {escape(known) or 'none'}.")
        if role_obj.id not in seen_ids:
            seen_ids.add(role_obj.id)
            matched.append(role_obj)
    return None, [r.id for r in matched], _printable(", ".join(r.name for r in matched))


def _member_role_label(m) -> str:
    if getattr(m, "is_owner", False) or m.role == "owner":
        return "owner"
    if getattr(m, "roles", None):
        return _printable(", ".join(r.name for r in m.roles))
    return _printable(m.role)


_DESTRUCTIVE_MIN_PREFIX = 8  # a first UUID group: enough that a slip or a stray "9" names nothing


def _find_org(orgs: list, typed: str, *, min_prefix: int = 1):
    """The one organization `typed` names: its exact name (any case), or the start of its id.

    `min_prefix` is how much of an id counts as naming it. A permanent delete asks for a whole first
    group of the UUID, so `harumi org rm 9 --yes` cannot match the one organization starting with 9.
    """
    low = typed.strip().lower()
    by_name = [o for o in orgs if o.business_name.lower() == low]
    if len(by_name) == 1:
        return by_name[0]
    candidates = by_name or [o for o in orgs if len(low) >= min_prefix and o.id.lower().startswith(low)]
    if len(candidates) == 1:
        return candidates[0]
    if len(candidates) > 1:
        names = ", ".join(f"{_printable(o.business_name)} ({o.id[:8]})" for o in candidates)
        _fail(f"'{escape(typed)}' matches more than one organization: {escape(names)}. Use more of the id.")
    if min_prefix > 1 and 0 < len(low) < min_prefix and any(o.id.lower().startswith(low) for o in orgs):
        _fail(f"'{escape(typed)}' is too short to name an organization for this. Use its name or at least {min_prefix} characters of its id.")
    _fail(f"You don't belong to an organization '{escape(typed)}'. See yours with [bold]harumi org list[/bold].")


def _org_choice(client: Client, typed: Optional[str], action: str, *, destructive: bool = False) -> tuple[str, str]:
    """(id, name) of the organization to act on.

    Given, it is looked up by name or id start. Not given, it is the workspace you are in; failing
    that a terminal gets a picker and anything else the list of choices. A destructive action never
    falls back to the current workspace, because that would delete whatever you happen to be in.
    """
    orgs = client.list_organizations()
    if typed is not None:
        found = _find_org(orgs, typed, min_prefix=_DESTRUCTIVE_MIN_PREFIX if destructive else 1)
        return found.id, found.business_name
    if not orgs:
        _fail("You don't belong to any organization. Create one with [bold]harumi org create \"Name\"[/bold].")
    current = None if destructive else Config.load().org_id
    known = next((o for o in orgs if o.id == current), None)
    if known:
        return known.id, known.business_name
    picked = interactive.select(
        f"Which organization do you want to {action}?",
        [interactive.Option(_printable(o.business_name), o.id, hint=f"{o.role_name or o.role or ''}  {o.id[:8]}") for o in orgs],
        flag="the ORGANIZATION argument",
    )
    if picked is None:
        raise typer.Exit(code=0)
    chosen = next(o for o in orgs if o.id == picked)
    return chosen.id, chosen.business_name


def _member_label(m) -> str:
    name = " ".join(part for part in (m.first_name, m.last_name) if part)
    return _printable(m.email or name or m.user_id)


def _find_member(members: list, typed: str, *, min_prefix: int = 1):
    """The one member `typed` names: an email (any case), or the start of a user id (`min_prefix` long)."""
    low = typed.strip().lower()
    by_email = [m for m in members if (m.email or "").lower() == low]
    candidates = by_email or [m for m in members if len(low) >= min_prefix and str(m.user_id).lower().startswith(low)]
    if len(candidates) == 1:
        return candidates[0]
    if len(candidates) > 1:
        _fail(f"'{escape(typed)}' matches more than one member. Give more of the id (see [bold]harumi org members[/bold]).")
    if min_prefix > 1 and 0 < len(low) < min_prefix and any(str(m.user_id).lower().startswith(low) for m in members):
        _fail(f"'{escape(typed)}' is too short to name a member for this. Use their email or at least {min_prefix} characters of their id.")
    _fail(f"No member '{escape(typed)}' in this organization. See them with [bold]harumi org members[/bold].")


def _member_choice(client: Client, org_id: str, typed: Optional[str], action: str, *, destructive: bool = False):
    members = client.list_organization_members(org_id)
    if typed is not None:
        return _find_member(members, typed, min_prefix=_DESTRUCTIVE_MIN_PREFIX if destructive else 1)
    changeable = [m for m in members if not getattr(m, "is_owner", False) and m.role != "owner"]  # the owner can be neither demoted nor removed
    if not changeable:
        _fail("There is nobody else in this organization.")
    picked = interactive.select(
        f"Which member do you want to {action}?",
        [interactive.Option(_member_label(m), str(m.user_id), hint=f"{_member_role_label(m)}{', invited' if m.pending else ''}  {str(m.user_id)[:8]}") for m in changeable],
        flag="the MEMBER argument",
    )
    if picked is None:
        raise typer.Exit(code=0)
    return next(m for m in changeable if str(m.user_id) == picked)


_ORG_ARG = typer.Argument(None, help="Organization name, or the start of its id. Defaults to the workspace you are in; a terminal picks if neither.")


@org_app.command("list")
@_handle_errors
def org_list(
    as_json: bool = _JSON,
    api_url: Optional[str] = _API_URL,
) -> None:
    """List organizations you belong to."""
    client = _get_client(api_url=api_url)
    orgs = client.list_organizations()
    if as_json:
        _emit_json([json_out.organization(o) for o in orgs])
        return
    if not orgs:
        console.print("You don't belong to any organization. Create one with [bold]harumi org create \"Name\"[/bold].")
        return

    table = Table("id", "name", "role")
    table.columns[0].no_wrap = True
    rows = []
    for o in orgs:
        row = [_cell(o.id), _cell(o.business_name), _cell(o.role_name or o.role or "")]
        table.add_row(*row)
        rows.append(row)
    _print_records(table, ["id", "name", "role"], rows)
    current = Config.load().org_id
    known = next((o for o in orgs if o.id == current), None)
    where = escape(_printable(known.business_name)) if known else "your personal workspace"
    console.print(f"[dim]Working in: {where}. Change it with[/dim] [bold]harumi org use[/bold]")


@org_app.command("create")
@_handle_errors
def org_create(
    business_name: str = typer.Argument(..., help="Organization name."),
    api_url: Optional[str] = _API_URL,
) -> None:
    """Create a new organization."""
    client = _get_client(api_url=api_url)
    org = client.create_organization(business_name)
    console.print(f"[bold green]Created[/bold green] organization [bold]{escape(_printable(org.business_name))}[/bold].")
    console.print(f"Work in it with [bold]harumi org use {org.id}[/bold], and add people with [bold]harumi org invite[/bold].")


@org_app.command("rename")
@_handle_errors
def org_rename(
    organization: str = typer.Argument(..., help="Organization name, or the start of its id."),
    business_name: str = typer.Argument(..., help="New organization name."),
    api_url: Optional[str] = _API_URL,
) -> None:
    """Rename an organization."""
    client = _get_client(api_url=api_url)
    org_id, _ = _org_choice(client, organization, "rename")
    org = client.update_organization(org_id, business_name)
    console.print(f"[bold green]Renamed[/bold green] organization to [bold]{escape(_printable(org.business_name))}[/bold].")


@org_app.command("rm")
@_handle_errors
def org_rm(
    organization: Optional[str] = _ORG_ARG,
    yes: bool = _YES,
    api_url: Optional[str] = _API_URL,
) -> None:
    """Delete an organization, its projects and its subscription. This cannot be undone."""
    if organization is None and yes:
        # --yes removes the question, so nothing would stand between a slip in a list and a deleted organization.
        _fail("Say which organization to delete: [bold]harumi org rm <name> --yes[/bold]. See yours with [bold]harumi org list[/bold].")
    client = _get_client(api_url=api_url)
    org_id, name = _org_choice(client, organization, "delete", destructive=True)

    _confirm_by_typing(
        f"Delete organization '{_printable(name)}'? Every project in it is deleted, its subscription is cancelled "
        "and its members lose access. This cannot be undone.",
        _printable(name), yes=yes, noun="organization name",
    )

    client.delete_organization(org_id)
    console.print(f"[bold red]Deleted[/bold red] organization [bold]{escape(_printable(name))}[/bold].")
    try:
        config = Config.load()
        if config.org_id == org_id:
            # The saved workspace is gone: requests would carry an id that no longer exists.
            config.clear_org_id()
            console.print("You were working in it, so you are now in your [bold]personal workspace[/bold].")
    except OSError as exc:
        # The organization is already deleted; a config file we cannot write must not read as a failed delete.
        err_console.print(f"[yellow]Note:[/yellow] could not update your saved workspace ({escape(str(exc))}). Run [bold]harumi org use --personal[/bold].")


@org_app.command("members")
@_handle_errors
def org_members(
    organization: Optional[str] = _ORG_ARG,
    as_json: bool = _JSON,
    api_url: Optional[str] = _API_URL,
) -> None:
    """List an organization's members."""
    client = _get_client(api_url=api_url)
    if as_json and organization is None and not Config.load().org_id:
        _fail("Pass the organization: [bold]harumi org members <name> --json[/bold]. See yours with [bold]harumi org list[/bold].")
    org_id, name = _org_choice(client, organization, "list the members of")
    members = client.list_organization_members(org_id)
    if as_json:
        _emit_json([json_out.member(m) for m in members])
        return
    if not members:
        console.print("No members found.")
        return

    table = Table("member", "email", "role", "id")
    table.columns[3].no_wrap = True
    for m in members:
        full = " ".join(part for part in (m.first_name, m.last_name) if part)
        table.add_row(
            _cell(full or ""),
            _cell(m.email or ""),
            _cell(_member_role_label(m) + (" (invited)" if m.pending else "")),
            _cell(str(m.user_id)[:8]),
        )
    console.print(table)
    console.print(f"[dim]{escape(_printable(name))}. Change a role or remove someone by email or id.[/dim]")


@org_app.command("roles")
@_handle_errors
def org_roles(
    organization: Optional[str] = _ORG_ARG,
    as_json: bool = _JSON,
    api_url: Optional[str] = _API_URL,
) -> None:
    """List an organization's roles."""
    client = _get_client(api_url=api_url)
    if as_json and organization is None and not Config.load().org_id:
        _fail("Pass the organization: [bold]harumi org roles <name> --json[/bold]. See yours with [bold]harumi org list[/bold].")
    org_id, name = _org_choice(client, organization, "list the roles of")
    roles = client.list_organization_roles(org_id)
    if as_json:
        _emit_json([json_out.organization_role(r) for r in roles])
        return
    if not roles:
        console.print("No roles found.")
        return

    table = Table("role", "type", "members", "permissions", "id")
    table.columns[4].no_wrap = True
    for r in roles:
        if r.is_everyone:
            kind = "everyone"
        elif r.is_administrator:
            kind = "admin"
        elif r.system_preset:
            kind = "preset"
        else:
            kind = "custom"
        perms = "all" if r.is_administrator else str(len(r.permissions))
        table.add_row(
            _cell(r.name + (" (default)" if r.is_default else "")),
            _cell(kind),
            _cell(r.member_count),
            _cell(perms),
            _cell(r.id[:8]),
        )
    console.print(table)
    console.print(f"[dim]{escape(_printable(name))}. Assign roles with [bold]harumi org invite[/bold] or [bold]harumi org role[/bold].[/dim]")


@org_app.command("invite")
@_handle_errors
def org_invite(
    organization: str = typer.Argument(..., help="Organization name, or the start of its id."),
    email: str = typer.Option(..., "--email", help="Email of the person to invite."),
    role: list[str] = typer.Option(["member"], "--role", help="Role name or id (repeat for multiple; defaults to member).", autocompletion=_completing(_ORG_ROLES)),
    api_url: Optional[str] = _API_URL,
) -> None:
    """Invite a member to an organization."""
    for raw in role:
        if raw.strip().lower() == "owner":
            _fail(
                "The owner role can't be given: an organization has one owner, the person who created it. "
                "Transfer ownership from the organization's settings in the web app."
            )
    client = _get_client(api_url=api_url)
    org_id, _ = _org_choice(client, organization, "invite someone to")
    legacy_role, role_ids, label = _resolve_org_roles(client, org_id, role)
    client.invite_organization_member(org_id, email, legacy_role, role_ids=role_ids)
    console.print(
        f"[bold green]Invited[/bold green] {escape(email)} as [bold]{escape(label)}[/bold]. "
        "[dim]They get an email to join, and can create an account first if they need one.[/dim]"
    )


@org_app.command("role")
@_handle_errors
def org_role(
    organization: str = typer.Argument(..., help="Organization name, or the start of its id."),
    member: Optional[str] = typer.Argument(None, help="Member's email, or the start of their id. Pick from a list if omitted."),
    role: list[str] = typer.Option(..., "--role", help="Role name or id (repeat for multiple).", autocompletion=_completing(_ORG_ROLES)),
    api_url: Optional[str] = _API_URL,
) -> None:
    """Change a member's role(s)."""
    for raw in role:
        if raw.strip().lower() == "owner":
            _fail(
                "The owner role can't be given: an organization has one owner, the person who created it. "
                "Transfer ownership from the organization's settings in the web app."
            )
    client = _get_client(api_url=api_url)
    org_id, _ = _org_choice(client, organization, "change a member of")
    legacy_role, role_ids, _ = _resolve_org_roles(client, org_id, role)
    target = _member_choice(client, org_id, member, "change")
    with _pointing_to("harumi org members"):
        updated = client.update_organization_member_role(org_id, str(target.user_id), legacy_role, role_ids=role_ids)
    console.print(f"[bold green]Updated[/bold green] {escape(_member_label(target))} to [bold]{escape(_member_role_label(updated))}[/bold].")


@org_app.command("rm-member")
@_handle_errors
def org_rm_member(
    organization: str = typer.Argument(..., help="Organization name, or the start of its id."),
    member: Optional[str] = typer.Argument(None, help="Member's email, or the start of their id. Pick from a list if omitted."),
    yes: bool = _YES,
    api_url: Optional[str] = _API_URL,
) -> None:
    """Remove a member from an organization."""
    if member is None and yes:
        _fail("Say who to remove: [bold]harumi org rm-member <organization> <email> --yes[/bold]. See them with [bold]harumi org members[/bold].")
    client = _get_client(api_url=api_url)
    org_id, org_name = _org_choice(client, organization, "remove someone from")
    target = _member_choice(client, org_id, member, "remove", destructive=True)

    _confirm(f"Remove {_member_label(target)} from '{_printable(org_name)}'? They lose access to its projects.", yes=yes)

    try:
        with _pointing_to("harumi org members"):
            client.remove_organization_member(org_id, str(target.user_id))
    except ApiError as exc:
        # The server's own words for removing yourself are "use leave organization", which had no command to point at.
        if exc.status_code in (400, 403, 409) and "leave" in str(exc.detail).lower():
            _fail(
                f"{escape(str(exc))}\nTo leave an organization yourself, run "
                f"[bold]harumi org leave {escape(shlex.quote(org_name))}[/bold]."
            )
        raise
    console.print(f"[bold red]Removed[/bold red] {escape(_member_label(target))}.")


@org_app.command("leave")
@_handle_errors
def org_leave(
    organization: Optional[str] = typer.Argument(
        None, help="Organization name, or the start of its id. A terminal picks from yours if omitted."
    ),
    yes: bool = _YES,
    api_url: Optional[str] = _API_URL,
) -> None:
    """Leave an organization you belong to. Its owner cannot: transfer ownership in the web app, or `org rm` it."""
    if organization is None and yes:
        # Like `org rm`: --yes removes the question, so nothing would stand between a slip and leaving the wrong team.
        _fail("Say which organization to leave: [bold]harumi org leave <name> --yes[/bold]. See yours with [bold]harumi org list[/bold].")
    client = _get_client(api_url=api_url)
    # Never the workspace you happen to be in: that would leave whatever is selected.
    org_id, name = _org_choice(client, organization, "leave", destructive=True)
    mine = next((o for o in client.list_organizations() if o.id == org_id), None)
    if mine is not None and (mine.role_name or mine.role) == "owner":
        _fail(
            f"You own '{escape(_printable(name))}', and an owner cannot leave: it would be left with no owner. "
            "Transfer ownership to another member in the web app, or delete the organization with "
            f"[bold]harumi org rm {escape(shlex.quote(name))}[/bold]."
        )

    _confirm(
        f"Leave organization '{_printable(name)}'? You lose access to its projects until someone invites you again.",
        yes=yes,
    )

    client.leave_organization(org_id)
    console.print(f"[bold green]Left[/bold green] organization [bold]{escape(_printable(name))}[/bold].")
    try:
        config = Config.load()
        if config.org_id == org_id:
            config.clear_org_id()
            console.print("You were working in it, so you are now in your [bold]personal workspace[/bold].")
    except OSError as exc:
        err_console.print(f"[yellow]Note:[/yellow] could not update your saved workspace ({escape(str(exc))}). Run [bold]harumi org use --personal[/bold].")


invitations_app = _typer(help="Organizations that invited you: list them, accept one, or decline it.")
org_app.add_typer(invitations_app, name="invitations")


def _find_invitation(invitations: list, typed: str, *, min_prefix: int = 1):
    """The one invitation `typed` names: the organization's name (any case), or the start of its id.

    `min_prefix` is how much of an id counts as naming it. Declining cannot be taken back, so it asks for a whole first
    group of the UUID (as `org rm` and `org leave` do), and `decline 9 --yes` cannot match the one invitation that
    happens to start with 9. A name is typed in full, so it is never held to this.
    """
    low = typed.strip().lower()
    by_name = [i for i in invitations if i.business_name.lower() == low]
    candidates = by_name or [i for i in invitations if len(low) >= min_prefix and i.customer_id.lower().startswith(low)]
    if len(candidates) == 1:
        return candidates[0]
    if len(candidates) > 1:
        _fail(f"'{escape(typed)}' matches more than one invitation. Give more of the id (see [bold]harumi org invitations[/bold]).")
    if min_prefix > 1 and 0 < len(low) < min_prefix and any(i.customer_id.lower().startswith(low) for i in invitations):
        _fail(
            f"'{escape(typed)}' is too short to name an invitation for this. Use the organization's name or at least "
            f"{min_prefix} characters of its id."
        )
    _fail(f"No invitation from '{escape(typed)}'. See yours with [bold]harumi org invitations[/bold].")


def _invitation_choice(client: Client, typed: Optional[str], action: str, *, destructive: bool = False):
    invitations = client.list_invitations()
    if typed is not None:
        return _find_invitation(invitations, typed, min_prefix=_DESTRUCTIVE_MIN_PREFIX if destructive else 1)
    if not invitations:
        _fail("You have no invitations.")
    picked = interactive.select(
        f"Which invitation do you want to {action}?",
        [interactive.Option(_printable(i.business_name), i.customer_id, hint=f"as {i.role}  {i.customer_id[:8]}") for i in invitations],
        flag="the ORGANIZATION argument",
    )
    if picked is None:
        raise typer.Exit(code=0)
    return next(i for i in invitations if i.customer_id == picked)


@invitations_app.callback(invoke_without_command=True)
def org_invitations(
    ctx: typer.Context,
    as_json: bool = _JSON,
    api_url: Optional[str] = _API_URL,
) -> None:
    """List the invitations you have received (no subcommand), or `accept` / `decline` one."""
    if ctx.invoked_subcommand is not None:
        return
    invitations = _handle_errors(lambda: _get_client(api_url=api_url).list_invitations())()
    if as_json:
        _emit_json([json_out.invitation(i) for i in invitations])
        return
    if not invitations:
        console.print("You have no invitations.")
        return
    table = Table("id", "organization", "as")
    table.columns[0].no_wrap = True
    rows = []
    for i in invitations:
        row = [_cell(i.customer_id[:8]), _cell(i.business_name), _cell(i.role)]
        table.add_row(*row)
        rows.append(row)
    _print_records(table, ["id", "organization", "as"], rows)
    console.print("[dim]Answer one with[/dim] [bold]harumi org invitations accept <name>[/bold] [dim]or[/dim] [bold]decline[/bold]")


@invitations_app.command("accept")
@_handle_errors
def org_invitations_accept(
    organization: Optional[str] = typer.Argument(None, help="Organization name, or the start of its id. A terminal picks if omitted."),
    api_url: Optional[str] = _API_URL,
) -> None:
    """Accept an invitation and join the organization."""
    client = _get_client(api_url=api_url)
    chosen = _invitation_choice(client, organization, "accept")
    with _pointing_to("harumi org invitations"):
        client.accept_invitation(chosen.customer_id)
    console.print(
        f"[bold green]Joined[/bold green] [bold]{escape(_printable(chosen.business_name))}[/bold] as {escape(chosen.role)}. "
        f"[dim]Work in it with[/dim] [bold]harumi org use {escape(shlex.quote(chosen.business_name))}[/bold]"
    )


@invitations_app.command("decline")
@_handle_errors
def org_invitations_decline(
    organization: Optional[str] = typer.Argument(None, help="Organization name, or the start of its id. A terminal picks if omitted."),
    yes: bool = _YES,
    api_url: Optional[str] = _API_URL,
) -> None:
    """Decline an invitation. The organization has to invite you again if you change your mind."""
    if organization is None and yes:
        _fail("Say which invitation to decline: [bold]harumi org invitations decline <name> --yes[/bold]. See them with [bold]harumi org invitations[/bold].")
    client = _get_client(api_url=api_url)
    chosen = _invitation_choice(client, organization, "decline", destructive=True)
    _confirm(
        f"Decline the invitation from '{_printable(chosen.business_name)}'? They have to invite you again if you change your mind.",
        yes=yes,
    )
    with _pointing_to("harumi org invitations"):
        client.decline_invitation(chosen.customer_id)
    console.print(f"[bold red]Declined[/bold red] the invitation from [bold]{escape(_printable(chosen.business_name))}[/bold].")


# Which help panel each command is listed under. One table so the grouping can be read, and argued with, in
# one place; a test fails if a visible command is missing from it, or the table names one that does not
# exist. Both the panels and the commands within them are listed in the order shown (see `_Group.list_commands`).
_PANELS: dict[str, list[str]] = {
    # `examples` and `specs` are lists you look things up in before `new` and `run`, so they sit with them.
    "Get started": ["login", "start", "new", "import", "clone", "link", "examples"],
    "Run and results": ["run", "runs", "compare", "check", "specs", "usage"],
    "Project": ["projects", "issues", "files", "dashboard", "share", "datasources", "tags", "schedules", "secrets", "memories", "skills", "packages"],
    "Account and team": ["whoami", "logout", "profile", "keys", "org", "agent-skills", "agent-hooks"],
    "Help and updates": ["status", "whats-new"],
}


def _assign_panels() -> None:
    """Put every command in `_PANELS` under its panel in `--help`.

    Most commands are registered without a name (Typer derives it from the function), so it is derived the
    same way here to match.
    """
    for panel, names in _PANELS.items():
        for info in app.registered_commands:
            if (info.name or info.callback.__name__.replace("_", "-")) in names:
                info.rich_help_panel = panel
        for group in app.registered_groups:
            if group.name in names:
                group.rich_help_panel = panel


_assign_panels()


# What to type, for the commands people reach for first. A table here rather than in each docstring so that
# the examples can be read, and checked, together: tests have Click parse every line against the command it
# sits under, so a renamed flag fails the build instead of misleading a user. Uppercase words (PROJECT_ID,
# SLUG) are for you to fill in. Nothing here may hold a "[", which rich would read as styling, or a secret:
# those are always prompted for.
_EXAMPLES: dict[str, list[tuple[str, str]]] = {
    "login": [("harumi login", ""), ("harumi login --signup", "first time here"), ("harumi login --email ana@example.com", "")],
    "new": [
        ('harumi new "Route planner"', ""),
        ('harumi new "Route planner" --dir ~/code/routes', "clone it somewhere else"),
        ('harumi new "Demo" --example getting-started', "a copy of an example"),
    ],
    "examples": [("harumi examples", "finished projects you can copy"), ("harumi examples --json", "for scripts")],
    "import": [("harumi import ./my-solver", "shows what would be uploaded first"), ('harumi import . --project-name "Route planner"', "")],
    "clone": [("harumi clone", "pick from your projects"), ("harumi clone PROJECT_ID --dir ~/code/routes", "")],
    "link": [("harumi link --project PROJECT_ID", "inside a checkout you already have")],
    "run": [
        ("harumi run", "run your working tree, no commit needed"),
        ("harumi run --watch", "stay and follow it until it ends"),
        ("harumi run --branch main --watch", "run a branch as it is on the server"),
        ("harumi run --tag prod --watch", "run whatever the prod tag points at"),
    ],
    "tags list": [("harumi tags list", ""), ("harumi tags list --json", "for scripts")],
    "tags set": [
        ("harumi tags set prod", "label the branch you are on, once it is pushed"),
        ("harumi tags set prod --to release-2", "label another branch"),
        ("harumi tags set prod --to 3f2a9c1e", "label a commit"),
    ],
    "tags rm": [("harumi tags rm prod", "")],
    "issues list": [
        ("harumi issues list", "what is open"),
        ("harumi issues list --state in-progress --label bug", ""),
        ("harumi issues list --state all --json", "for scripts"),
    ],
    "issues view": [("harumi issues view 12", "with its comments")],
    "issues create": [
        ('harumi issues create --title "Costs ignore overtime" --label bug', ""),
        ('harumi issues create --title "Night shift" -F notes.md', "text from a file"),
        ('harumi issues create --title "Check it" --edit', "use your editor"),
    ],
    "issues edit": [('harumi issues edit 12 --title "Costs ignore overtime pay"', ""), ("harumi issues edit 12 --label bug --label urgent", "replaces labels")],
    "issues move": [("harumi issues move 12 --status in-progress", "")],
    "issues close": [("harumi issues close 12", "")],
    "issues reopen": [("harumi issues reopen 12", "")],
    "issues comment": [('harumi issues comment 12 --body "Fixed in the last push."', ""), ("harumi issues comment 12 --body-file notes.md", "")],
    "runs list": [("harumi runs list", ""), ("harumi runs list --all --limit 50", ""), ("harumi runs list --json", "for scripts")],
    "runs get": [("harumi runs get", "the latest run"), ("harumi runs get 3f2a9c1e", "the first 8 characters are enough")],
    "runs cancel": [("harumi runs cancel 3f2a9c1e", "")],
    "runs download": [("harumi runs download", "the latest run, into this folder"), ("harumi runs download 3f2a9c1e -o results", "")],
    "compare": [("harumi compare", "pick the runs at a terminal"), ("harumi compare 3f2a9c1e 8b1d44a0", "the first is the baseline")],
    "check": [("harumi check", "is anything blocking a run?"), ("harumi check --ref main", "")],
    "files put": [("harumi files put data.csv", "it is inputs/data.csv in every run"), ("harumi files put data.csv sets/2026/data.csv", "")],
    "files get": [("harumi files get sets/2026/data.csv", ""), ("harumi files get sets/2026/data.csv -o data.csv", "")],
    "files ls": [("harumi files ls", "")],
    "files rm": [("harumi files rm sets/2026/data.csv", "")],
    "datasources add": [("harumi datasources add wh --type mysql --host db.io", "asks for the password")],
    "datasources query": [
        ('harumi datasources query wh --sql "SELECT * FROM orders" --limit 20', ""),
        ('harumi datasources query wh --sql "SELECT 1" --csv out.csv', "to a file"),
    ],
    "schedules add": [
        ('harumi schedules add --cron "0 9 * * *"', "every day at 09:00 UTC"),
        ('harumi schedules add --cron "*/30 * * * *"', "every 30 minutes"),
        ('harumi schedules add --cron "0 9 * * *" --git-tag prod', ""),
    ],
    "secrets set": [("harumi secrets set GUROBI_LICENSE", "asks for the value; never a flag")],
    "memories add": [('harumi memories add "Costs are in euros"', ""), ('harumi memories add "Costs are in euros" --mode always', "in every chat")],
    "org invite": [("harumi org invite Acme --email ana@example.com", ""), ("harumi org invite Acme --email ana@example.com --role admin", "")],
    "org role": [("harumi org role Acme ana@example.com --role admin", "")],
    "org use": [("harumi org use Acme", "work in Acme from now on"), ("harumi org use --personal", "back to your own workspace")],
    "usage": [("harumi usage", "plan, weekly and monthly use"), ("harumi usage --json", "for scripts")],
    "dashboard validate": [("harumi dashboard validate", ""), ("harumi dashboard validate --latest", "also check paths against the last run")],
    "skills add": [("harumi skills add SLUG", "SLUG is from `skills library`")],
    "packages catalog": [("harumi packages catalog", "list curated solvers and libraries"), ("harumi packages catalog --category solvers", "")],
    "packages list": [("harumi packages list", "show current kernel and active packages")],
    "packages add": [("harumi packages add ortools polars", "keep other selected packages")],
    "packages rm": [("harumi packages rm geopandas", "remove a package from harumi.toml")],
    "packages set": [("harumi packages set ortools pandas", "replace the package list"), ("harumi packages set --empty", "bare Python environment")],
    "packages reset": [("harumi packages reset", "use default pre-installed kernel image")],
    "agent-skills install": [("harumi agent-skills install", "every agent it finds"), ("harumi agent-skills install --agent cursor", ""), ("harumi agent-skills install --dry-run", "show, do not write")],
    "profile set": [("harumi profile set --first-name Ana --last-name Silva", ""), ('harumi profile set --bio ""', "an empty value clears it")],
    "projects rm": [("harumi projects rm PROJECT_ID", "moves it to the Trash"), ("harumi projects rm PROJECT_ID --yes", "do not ask")],
}


def _iter_examples():
    """(command path, example, comment) for every example, in the order written."""
    for path, lines in _EXAMPLES.items():
        for example, comment in lines:
            yield path, example, comment


def _examples_block(lines: list[tuple[str, str]]) -> str:
    """The help text for a command's examples. A `\\b` line stops click from re-flowing it into a paragraph."""
    rows = [f"  {example}  # {comment}" if comment else f"  {example}" for example, comment in lines]
    return "\n\n\b\nExamples:\n" + "\n".join(rows)


_LIST_ITEM = re.compile(r"\s*([-*\u2022]|\d+[.)])\s")


def _unwrap(help_text: str) -> str:
    """Join the line breaks a docstring was wrapped with, so that the terminal does the wrapping.

    Typer joins the single newlines of the first paragraph only; every later paragraph keeps the width of the
    source file, and on a terminal narrower than that its lines end unevenly, sometimes stranding a word
    ("...With no run ids, / at / a terminal"). A block marked with a `\\b` line, a list and an indented block
    are left as written: their line breaks mean something.
    """
    paragraphs = help_text.split("\n\n")
    for i, paragraph in enumerate(paragraphs):
        lines = paragraph.split("\n")
        is_block = paragraph.lstrip().startswith("\b") or any(_LIST_ITEM.match(ln) or ln.startswith((" ", "\t")) for ln in lines)
        if len(lines) > 1 and not is_block:
            paragraphs[i] = " ".join(ln.strip() for ln in lines if ln.strip())
    return "\n\n".join(paragraphs)


def _retired_help(key: str, text: str) -> str:
    """The help of a name that is going away starts by saying so, and what to use.

    The replacement goes through `escape`: help is rich markup, and `[RUN_ID]` would be read as styling and vanish.
    """
    return f"Deprecated: removed in {_removal_version(key)}. Use: {escape(_RETIRED[key])}\n\n{text}"


def _polish_help() -> None:
    """Finish every command's help text: unwrap its paragraphs, then add its examples."""

    def registered(typer_app: typer.Typer, prefix: str):
        for info in typer_app.registered_commands:
            yield (prefix + (info.name or info.callback.__name__.replace("_", "-"))).strip(), info
        for group in typer_app.registered_groups:
            if group.name:
                yield from registered(group.typer_instance, f"{prefix}{group.name} ")

    for path, info in registered(app, ""):
        text = info.help if isinstance(info.help, str) else inspect.getdoc(info.callback) or ""
        text = _unwrap(text.rstrip())
        if f"harumi {path}" in _RETIRED:
            text = _retired_help(f"harumi {path}", text)
        if path in _EXAMPLES:
            text += _examples_block(_EXAMPLES[path])
        info.help = text


_polish_help()


# errno values that say the problem is a local file or disk (full, read-only, no permission, missing), as
# opposed to an OSError that merely shares the base class: a reset connection, an SSL failure.
_LOCAL_FILE_ERRNOS = {errno.ENOSPC, errno.EROFS, errno.EACCES, errno.EPERM, errno.ENOENT, errno.EDQUOT}


def _report_crash(exc: BaseException) -> NoReturn:
    """What a person sees when the CLI itself breaks, in place of a traceback.

    Everything a person can cause is handled where it happens (`_handle_errors`), so what reaches here is a
    bug. A traceback is no use to them, and the exception's text is a risk: it can carry a URL with a token
    in it. So: that it is a bug, the kind, and where to report it. HARUMI_DEBUG=1 gives the traceback.
    """
    err_console.print(
        f"[bold red]Error:[/bold red] Something unexpected went wrong in harumi ({type(exc).__name__}). "
        "This is a bug in the CLI, not something you did.\n"
        f"Please report it at https://github.com/harumi-io/harumi-cli/issues with the command you ran and "
        f"harumi {__version__}. Run it again with [bold]HARUMI_DEBUG=1[/bold] for the full details "
        "(look them over before sharing: they can contain file paths)."
    )
    raise SystemExit(1) from None


def _scrub_old_remote() -> None:
    """A clone made before 1.0 has the git token in its `harumi` remote URL. Take it out the first time any harumi
    command runs inside it, so nobody has to know the problem existed. Never raises and never prints: it must not
    change what a command shows, or fail one that has nothing to do with git."""
    try:
        if sys.argv[1:2] in (["--version"], ["--help"], ["-h"], ["-v"]):
            return
        from harumi import git as hgit

        root = hgit.repo_root()
        if root is not None and (root / ".harumi" / "config.json").exists():
            hgit.scrub_remote(cwd=root)
    except Exception:  # noqa: BLE001
        pass


def main() -> None:
    from harumi.update import UpdateCheck

    if sys.argv[1:2] == ["git-credential"]:
        # git's credential helper, started by git for every push and pull: nothing may be printed that is not its
        # answer, and it should not wait for the update check or the banner.
        app()
        return
    _print_banner_if_bare_entrypoint()
    _scrub_old_remote()
    check = UpdateCheck(sys.argv[1:])
    check.start()
    try:
        app()
    except Exception as exc:
        if os.environ.get("HARUMI_DEBUG"):
            raise  # whatever it is, a bug report wants the traceback
        if isinstance(exc, BrokenPipeError):
            # `harumi ... | head`: the reader left. Not an error; point stdout at nothing so Python's
            # exit-time flush does not complain about the closed pipe.
            try:
                os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
            except (OSError, ValueError, AttributeError):  # stdout replaced by something with no file descriptor
                pass
            raise SystemExit(1) from None
        if isinstance(exc, OSError) and exc.errno in _LOCAL_FILE_ERRNOS:
            # A full or read-only disk, a permission problem on ~/.harumi: the machine, not a bug. Only the
            # OS's own words and the path are shown, never anything the CLI was holding.
            where = f" ({escape(str(exc.filename))})" if exc.filename else ""
            err_console.print(f"[bold red]Error:[/bold red] {escape(exc.strerror or type(exc).__name__)}{where}")
            raise SystemExit(1) from None
        _report_crash(exc)
    finally:
        # Runs after the command (including after `typer.Exit`/SystemExit), so a
        # notice never lands in the middle of a command's own output.
        check.finish()


if __name__ == "__main__":
    main()
