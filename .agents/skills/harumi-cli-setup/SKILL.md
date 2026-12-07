---
name: harumi-cli-setup
description: >-
  Install, upgrade, authenticate, and verify the `harumi` CLI (the `harumi` PyPI
  package). Use when `harumi` is not installed or not on PATH ("command not found
  - harumi"), when the user asks to install/upgrade/reinstall/uninstall the Harumi
  CLI, install from source for development, log in for the first time (`harumi
  login`, OTP email code, `--signup`), provision Gitea credentials, choose or
  switch the backend environment (production vs staging), set the organization, or
  diagnose a broken install ("Not logged in", "No Gitea token found", IAP/network
  errors on api-gcp.dev.harumi.io, wrong Python/pip, pipx vs venv). Once the CLI is
  installed and authenticated, use the `harumi-cli` skill instead to actually use
  it.
---

# Harumi CLI — Setup

Gets the `harumi` CLI installed, authenticated, and pointed at the right backend environment. For using the CLI once it works, switch to the `harumi-cli` skill.

The CLI is the `harumi` package on PyPI (`pip install harumi`). It installs one console script, `harumi`, plus the importable `harumi` Python package. Requires **Python ≥ 3.9** and **git** on PATH (git is used for `harumi run`'s scratch-branch push and `harumi import`/`new`/`clone`).

## Order of operations

Run these in order and stop at the first failure — each step depends on the previous one.

1. [Install](#1-install) — confirm what's on PATH, then let the user pick an install method
2. [Pick the environment](#2-pick-the-environment) — production (default) or staging
3. [Log in](#3-log-in) — interactive OTP; **must be run by the user**
4. [Set the organization](#4-set-the-organization) — only if the user belongs to more than one
5. [Verify](#5-verify) — confirm the install end to end

## 1. Install

First check whether it's already there:

```bash
harumi --version
```

Expect exactly `harumi <x.y.z>` — then skip to step 2.

**Don't treat any zero-exit output as success.** `harumi` is a short, generic name, and other tools install a binary or shell shim by the same name. If the output names a different product, or `harumi --help` doesn't list subcommands like `projects` / `datasources` / `run`, you're looking at a **different program** and the real CLI is not installed. Confirm which one you have:

```bash
which -a harumi                                    # every harumi on PATH, in order
python3 -c "import harumi, sys; print(harumi.__version__)"   # the real package, if importable
python3 -m pip show harumi                         # installed? which location?
```

The Python import is the reliable signal: the real CLI ships the importable `harumi` package alongside the console script, so `ModuleNotFoundError: No module named 'harumi'` means it isn't installed no matter what `harumi --version` printed. See [name collisions](#name-collisions) if a foreign `harumi` is shadowing it.

### Survey the machine, then let the user choose

Installing Python software touches state the user cares about — which interpreter owns the package, whether a shared venv gains dependencies, what lands on PATH. There's no single right answer across machines, so find out what's available and **ask the user which method they want** rather than picking for them:

```bash
command -v pipx uv pip3                     # which installers exist
ls -d ~/.venv .venv venv 2>/dev/null        # a project venv nearby?
echo "$VIRTUAL_ENV"                         # already inside one?
for p in python3 python3.11 python3.12 python3.13; do
  command -v $p >/dev/null && echo "$p $($p --version 2>&1)"
done
```

Present the options that actually apply, with the tradeoff for each, and note anything you found that makes one a bad fit — an interpreter near end of life, a missing installer, or a `harumi` already on PATH that a new install would overwrite (see [name collisions](#name-collisions)). The user's Python setup is theirs; surprising them by mutating a shared environment or shadowing an existing command is the failure mode to avoid.

| Method | Command | Best when |
|---|---|---|
| **pipx** | `pipx install harumi` | Default recommendation. Isolated venv, `harumi` on PATH, no dependency conflicts with the user's projects. |
| **uv** | `uv tool install harumi` | Same isolation as pipx, much faster. Good if `uv` is already present. |
| **pip into a venv** | `python3 -m pip install harumi` | Inside a project venv or conda env, when solver code will `import harumi` too. |
| **pip --user** | `python3 -m pip install --user harumi` | No pipx/uv and no venv. Installs into the user site-packages; needs its script dir on PATH. |
| **From source** | `pip install -e .` (add `".[dev]"` for pytest) | Contributing to `harumi-cli`, or picking up an unreleased fix. Run from a clone. |

Pin the interpreter when the default `python3` is old or end-of-life — the CLI needs ≥ 3.9, but a newer runtime ages better:

```bash
pipx install --python python3.12 harumi
uv tool install --python 3.12 harumi
```

**Upgrade / reinstall / uninstall** — use whichever matches how it was installed:

```bash
pipx upgrade harumi      # or: uv tool upgrade harumi
pipx reinstall harumi    #     python3 -m pip install --upgrade harumi
pipx uninstall harumi    # or: uv tool uninstall harumi / python3 -m pip uninstall harumi
```

Prefer `python3 -m pip ...` over bare `pip` whenever there's doubt about which `pip` is first on PATH — the module form guarantees the package lands in the interpreter you named.

If the install succeeds but `harumi --version` still says command not found, the script directory isn't on PATH. See [Install troubleshooting](#install-troubleshooting).

**Once installed, seed this skill pair onto the user's machine too** — every install method above (pipx, uv, pip) ships `harumi agent-skills install`, which copies both `harumi-cli-setup` and `harumi-cli` into whichever coding agents it detects (`~/.cursor/skills/`, `~/.claude/skills/`, `~/.codex/skills/`, or `--project` for the repo the user is in):

```bash
harumi agent-skills install            # detected agents, global scope
harumi agent-skills install --project  # this repo only
harumi agent-skills install --dry-run  # print each source -> destination without writing
```

## 2. Pick the environment

The CLI ships two built-in environments. Each is backed by its **own Supabase**, so each has its own separate login.

| Env | API | Harumi Git | Access |
|---|---|---|---|
| `production` (default) | `https://api-gcp.harumi.io/api` | `https://git-gcp.harumi.io` | public |
| `staging` | `https://api-gcp.dev.harumi.io/api` | `https://git-gcp.dev.harumi.io` | internal, behind **Google IAP** |

```bash
harumi login               # staff (@harumi.io) are asked production or staging; remembered
harumi --env staging login # or override for a single command; never asked, not saved
```

Selection precedence: `--env` > `HARUMI_ENV` > the choice made at `harumi login` > `production`.

Most users need nothing here — `production` is already the default. Only choose `staging` if the user is an internal dev with a staging account, `gcloud auth login` and a personal IAP service account (`harumi-iap-<you>`). It is only offered to `@harumi.io` emails as a convenience; the real gate is Google IAP access plus a staging Supabase account. There is no `harumi env` command.

## 3. Log in

```bash
harumi login              # existing account
harumi login --signup     # brand-new email — creates the account first
```

**Never try to automate this.** `harumi login` emails a one-time code and prompts for it interactively (and prompts for the email if `--email` is omitted). Ask the user to run it in their terminal and tell you when it's done. Suggest they type `! harumi login` in the Claude Code prompt so the output lands in the conversation.

Use `--signup` the **first** time a given email logs in. It opens browser registration: submit the form with the same email, then enter the emailed code in the terminal rather than the browser. Without a terminal it prints the registration URL and exits; the user can register there and then run `harumi login`. Plain `harumi login` on an unknown email reports that the account does not exist and suggests `--signup`.

Logging in also, best-effort:

- provisions a per-user **Gitea token** (`POST /git/credentials`) needed by `harumi run` and `harumi new`/`push`/`clone`/`link` for git-over-HTTPS, and
- resolves the organization (see step 4), and
- configures the `harumi` git remote if the cwd is already a bound project directory.

Log in once **per environment** — switching environments does not log you out of the other.

```bash
harumi logout             # clears the session for the active environment only
```

## 4. Set the organization

At a terminal, `harumi login` settles the workspace itself: with no organizations it uses the personal workspace automatically; otherwise it shows a menu of the user's organizations plus "Personal workspace" (an organization saved earlier that the user still belongs to is kept without asking). With no terminal (an agent or script) it never prompts: exactly one org is used, several mean the personal workspace and a table of org ids is printed, and you pick one yourself:

```bash
harumi org list                    # see the orgs and your role in each
harumi org use <ORG_ID>            # persist it for the active environment
harumi org use --personal          # work in the personal workspace instead
harumi org use                     # at a terminal: pick from a menu
harumi --help                      # (org can also be overridden per-command with --org)
```

The resolved org is sent as the `X-Organization` header on every request, and is used as the owning workspace for projects created by `new` / `import`. It is stored **per environment**. To create a project in your personal workspace despite a configured org, pass `--personal`.

## 5. Verify

```bash
harumi --version    # prints `harumi <x.y.z>` — not another tool (see step 1)
harumi whoami       # session is valid — prints email, user id and org (plus `env: staging` when not on production; no `env:` means production)
harumi specs        # confirms real API reachability + lists kernel sizes
harumi projects list
```

`harumi whoami` and `harumi specs` are the checks that actually prove the install: they require both the real binary and a valid session, so they can't be faked by a same-named tool.

`harumi whoami` failing with `You're not logged in.` means step 3 didn't complete; `Your Harumi session has expired.` means the session ended. Staging errors and production errors for a known staff login name the environment and give the matching `harumi --env production login` or `harumi --env staging login` command. Other production errors suggest `harumi login`. Ask the user to run the command printed; a one-off `--env` does not change the saved default. A message starting `Could not renew your login` is not a logout: something (a firewall or proxy, or an outage) is blocking the token refresh, and logging in again will not fix it. `harumi specs` failing with a network/timeout error on a `*-gcp.dev.harumi.io` host means IAP access is missing: check `gcloud auth login` and the IAP service account (a refusal says "Google IAP refused the request").

Setup is done once `whoami` and `specs` both succeed. Hand off to the `harumi-cli` skill for the actual work — the next step there is usually one of the three onboarding verbs (`harumi new`, `harumi import`, or `harumi clone <PROJECT_ID>`), or `harumi start` if it's unclear which applies.

## Where things are stored

| Path | Contents |
|---|---|
| `~/.harumi/config.json` | Global; stores only the selected `environment`. |
| `~/.harumi/environments/<env>/credentials.json` | Per-env `access_token`, `refresh_token`, `git_token`, `git_url`, `git_username`, `user_id`, `email`. Written mode `0600`. |
| `~/.harumi/environments/<env>/config.json` | Per-env `org_id`, plus any local `api_url` / `git_url` overrides. |
| `.harumi/config.json` (in the project dir) | `project_id` + repo metadata. Written by `harumi new` / `push` / `clone` / `link`; searched **upward** from cwd. |

The file holds live tokens and is kept at mode `0600`. If you symlink it into a dotfiles repo, a refresh writes through the link (the link stays a link), so keep that repo private and never commit the file.

Override the home directory with `HARUMI_HOME`. Upgrading from a pre-environments install migrates the old flat `~/.harumi/credentials.json` into `production` automatically on first run.

**Environment variables** (all optional, each overrides the corresponding config value):

| Var | Purpose |
|---|---|
| `HARUMI_ENV` | Environment to target (`production` \| `staging`). |
| `HARUMI_API_URL` | Override the harumi-api base URL (e.g. `http://localhost:8000/api` for local dev). |
| `HARUMI_GIT_URL` | Override the Harumi Git (Gitea) base URL. |
| `HARUMI_ORG` | Organization id sent as `X-Organization`. |
| `HARUMI_HOME` | Directory for config/credentials (default `~/.harumi`). |
| `HARUMI_PLATFORM_URL` | Override the web-app URL used in printed project links. |
| `HARUMI_STATUS_URL` | Override the status page used by `harumi status` and the "check the status page" hint on an unreachable-API error. The hint is otherwise skipped when the API URL is overridden (`--api-url`, `HARUMI_API_URL`), since the stock status page says nothing about that stack. |

`--api-url` / `--git-url` override endpoints **without** changing which environment you are on — useful for pointing at a locally running harumi-api.

## Name collisions

`harumi` is a generic enough name that another tool may already own it on PATH — either a real binary, or a one-line shell script that execs something else entirely. This is worth ruling out early because every downstream symptom is confusing: the command exists, exits 0, prints a version, and yet no Harumi subcommand works.

Diagnose by comparing what's on PATH against what Python has:

```bash
which -a harumi          # every match, highest priority first
file "$(which harumi)"   # is it a shim? cat it if it's a short script
python3 -m pip show -f harumi | head    # the real package's console-script location
```

If a foreign `harumi` wins on PATH, pick one:

- **Call the real one by full path** — `python3 -m pip show harumi` reports its location; use that path directly, or `python3 -m harumi.cli ...` which bypasses PATH entirely.
- **Reorder PATH** so the real install's `bin` directory precedes the other tool's.
- **Rename or remove the other tool's shim**, if the user owns it and agrees. Ask first — it belongs to something they installed on purpose.

Tell the user which of these you're doing rather than silently working around it; a shadowed binary they don't know about will bite them again outside this session.

## Install troubleshooting

| Symptom | Cause | Fix |
|---|---|---|
| `harumi --version` prints a *different* tool's name/version | Another `harumi` on PATH shadows the real one | See [name collisions](#name-collisions) |
| `harumi --version` works but every subcommand is unrecognized | Same as above — wrong `harumi` | See [name collisions](#name-collisions) |
| `ModuleNotFoundError: No module named 'harumi'` | The real package isn't installed (whatever `harumi --version` said) | Install it — step 1 |
| `command not found: harumi` after a successful `pip install` | Script dir not on PATH | `pipx ensurepath` (then restart the shell), or invoke via `python -m harumi.cli`, or add the reported `Scripts`/`bin` dir to PATH |
| `ERROR: Package 'harumi' requires a different Python` | Python < 3.9 | Install on 3.9+; pin it: `pipx install --python python3.12 harumi` |
| Installed but an old version runs | Multiple installs (pip + pipx + uv, or several venvs) | `which -a harumi` to see them all; uninstall the stale one with the same tool that installed it |
| `error: externally-managed-environment` | System Python (PEP 668, common on Debian/Ubuntu/Homebrew) | Use `pipx`/`uv tool install`, a venv, or `--user` — not `sudo` |
| Permission denied writing to site-packages | Installing into system Python | Use pipx/uv or a venv — do **not** `sudo pip install` |
| Installed fine, but `import harumi` fails in the user's script | Installed with pipx/uv, which isolate the CLI from other interpreters | That's expected. For library use, `pip install harumi` into the venv running the code — the two installs can coexist |
| `pipx: command not found` | pipx not installed | `brew install pipx` (macOS), `python3 -m pip install --user pipx`, or choose another method from step 1 |
| `git not found` on `harumi run` / `harumi import`/`new`/`clone` | git missing from PATH | Install git |
| `You're not logged in.` / `Your Harumi session has expired.` (or the message naming `on production` / `on staging`) | No session, or it ended, for that environment | Ask the user to run the environment-specific login command printed in the error; the other environment can have a valid session |
| `Could not renew your login: harumi-api returned HTTP 403 ...` | The token refresh was blocked or the API failed; the session itself may be fine | Check the network or proxy and retry; do not loop on `harumi login` |
| `Could not lock your Harumi login` | Renewal or a credential write needs the lock, but another command is using it or the directory/filesystem cannot be locked | Wait and retry; if it persists, check that the credentials directory is writable and supports file locking. This does not mean the session expired; an unexpired token can still be used for requests |
| `harumi-api returned HTTP 422: ... Signups not allowed for otp` | First login for this email | `harumi login --signup` |
| `Could not provision a Gitea token: ...` (yellow, non-fatal) | Harumi Git unreachable or not configured on that backend | Non-git commands still work; re-run `harumi login` once reachable |
| `No Gitea token found. Run harumi login` | `git_token` missing from credentials | `harumi login` again |
| `No Gitea username on file` | Token saved by an older CLI version that predates the field | `harumi login` again to re-provision |
| `Google IAP refused the request` or `needs gcloud` on `api-gcp.dev.harumi.io` / `git-gcp.dev.harumi.io` | Staging is behind Google IAP and `gcloud` has no valid token for it | `gcloud auth login`, make sure you have a personal IAP service account, or switch back by running `harumi login` and picking production |
| `Unknown environment 'x'. Known environments: production, staging.` | Typo in `--env` / `HARUMI_ENV` | Use one of the two names |
| `Workspace: your personal workspace. You also belong to these organizations` | Several orgs and no terminal to ask in | `harumi org use <ORG_ID>` (see step 4) |

## Notes for this skill

The CLI is installed from PyPI; this skill only documents and drives it. If a command's real behavior ever contradicts these docs, trust `harumi --help` / `harumi <group> <cmd> --help` and say so.
