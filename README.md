# harumi

Run your local optimization code on Harumi's infrastructure — straight from your terminal or IDE — via the project's self-hosted Gitea repo, instead of pasting it into the platform's notebook editor.

Optimization/solver code (Gurobi, OR-Tools, etc.) is often too heavy to run on a laptop. `harumi` binds a local directory to a Harumi project, runs your code (from a git ref) on Harumi's infrastructure, and lets you inspect/download the results — reusing the exact same backend endpoints the web app and AI agent already use. It can also manage the project's repo, datasources, schedules, secrets, and organizations end to end.

## Install

```bash
pip install harumi
```

This installs the `harumi` CLI and the `harumi` Python package (`import harumi`).

### Staging builds (opt-in)

Once the staging publisher is configured, CI publishes a public PyPI development
release after successful CI on `dev`. It is separate from the stable release:
ordinary `pip install harumi` and `pipx upgrade harumi` do not opt in.

If pipx already manages `harumi`, first run `pipx uninstall harumi` to replace
its environment (this also removes any packages injected into that environment,
but not your Harumi credentials). Then, with a recent pipx that supports `--backend`:

```bash
pipx install --backend pip 'harumi>=0.0.0.dev0'          # first install
pipx install --force --backend pip 'harumi>=0.0.0.dev0'  # update staging
harumi --version                                         # e.g. 1.1.1.dev123001
```

The explicit prerelease requirement applies to Harumi, not its dependencies. The
pip backend is required: uv can prefer a stable release for this requirement.
Staging builds do not show update notices; repeat the update command above.
To return to stable, run `pipx uninstall harumi` followed by `pipx install harumi`.
A staging **build** does not select a backend:
use `harumi --env staging login` (a staging account and `gcloud` access to Google IAP required), or select
staging during login. Production remains the default.

Maintainers: configure a PyPI trusted publisher for repository `harumi-io/harumi-cli`,
workflow `ci.yml`, environment `pypi-staging`. Create the GitHub environment and set
**Deployment branches and tags** to allow only the `dev` branch, not all branches
or tags. This restriction is the security boundary preventing PR and feature-branch
workflows from publishing stable packages. Restrict who can push to `dev` too: a
person who can change that branch can change the publishing workflow. Do not enable
publishing without these protections. Then set the repository Actions variable
`HARUMI_STAGING_PUBLISH` to `true` and run CI on `dev`. Publishing is skipped until
enabled; stable `release.yml` continues to
use its own `pypi` environment. CI builds and smoke-tests the actual stamped wheel.
The version uses the next patch after the greater of the source version and latest
stable PyPI release, plus the CI run number and attempt; CI logs identify the source
commit. After a stable hotfix, a new `dev` CI run is needed to publish a newer
prerelease. The version does not imply `dev` includes that hotfix; merge it back.
PyPI versions cannot be reused; after a partial upload,
rerun **all** jobs, not only the failed publishing job, to generate a new version.

Installing from source instead (for contributing, or an unreleased fix):

```bash
pip install -e .
```

## Quick start

```bash
# 1. Log in (Supabase OTP — check your email for the code)
harumi login

# 2. Pick your onboarding journey — nothing yet, an existing folder, or an
#    existing Harumi project — and run its command (or let `harumi start`
#    ask and dispatch for you)
harumi new "My Project"          # nothing yet: creates + clones a fresh project
# harumi import                  # or: turn the current folder into a new project
# harumi clone <PROJECT_ID>      # or: fetch a project that already exists

# 3. See available kernel sizes (CPU/RAM, Gurobi vs plain Python)
harumi specs

# 4. Run the bound directory's code on the infra
harumi run --watch
harumi runs download -o ./out

# 5. Inspect runs later
harumi runs list
harumi runs get <RUN_ID>

# Compare 2-4 runs (the first is the baseline): KPIs, winner, same inputs?
harumi compare                      # pick the runs from a list
harumi compare <RUN_ID> <RUN_ID>

# Input files (land in inputs/ for every run; 500 files / 500 MB per project)
harumi files put data.csv
harumi files ls

# 6. Check the project's dashboard.toml renders the widgets you expect
harumi dashboard validate --latest
```

## Everything else the CLI can do

- `harumi new` / `harumi import` / `harumi clone` / `harumi link` / `harumi start` — the onboarding verbs; see Quick start above.
- Editing the project's repo is plain git in your clone (`harumi clone` sets up a `harumi` remote with no token in its URL: git gets the password from `harumi git-credential` when it needs it, so `git remote -v` and `.git/config` are safe to share): `git push harumi <branch>`. `harumi check` reports what blocks the project from running; `harumi skills library|add` installs preset skills; `harumi agent-skills install` teaches Cursor/Claude Code/Codex this CLI.
- `harumi dashboard` — look up the `dashboard.toml` widget reference (`widgets`) and validate a project's dashboard, including its `output.json` dot-paths, before pushing (`validate`).
- `harumi share` — manage the project's public, unauthenticated dashboard links (several per project): add, enable/disable, rotate, and password-protect them.
- `harumi whats-new` — release notes for the installed version (`--all` for the history). harumi also tells you, at most once a day and only in an interactive terminal, when a newer version is on PyPI.
- `harumi examples` — list example projects to pass as `harumi new --example`.
- `harumi datasources` — CRUD project database connections, test them, and run read-only SQL queries against them.
- `harumi tags` — label a version with a movable tag such as `prod`, then `harumi run --tag prod` or `harumi schedules add --git-tag prod`.
- `harumi schedules` — CRUD cron schedules that trigger git-ref runs.
- `harumi secrets` — CRUD project-scoped environment variables.
- `harumi issues` — the project's issues, shared with the web app and the assistant: `list`, `view N`, `create`, `edit N`, `move N --status todo|in-progress|done`, `close N`, `reopen N`, `comment N`.
- `harumi memories` — list/add/edit/remove the project's memories. (Project skills are files in the repo under `skills/<slug>/SKILL.md`; run `harumi skills` for how to edit them.)
- `harumi org` — manage organizations and their members, by name or email.
- `harumi profile` — view/update your account profile.

In scripts and CI, deletes need `--yes` (with no terminal they refuse and say so, rather than waiting for input), and read commands take `--json` (one JSON document on stdout, nothing else); `harumi run --watch --json` gives the result as data and exits 1 if the run fails. See [Scripts and CI](.agents/skills/harumi-cli/references/commands.md#scripts-and-ci---json).

Ask any command for help with `-h` or `--help` (`harumi projects rm -h`); the common ones end with an `Examples:` block you can copy; `harumi -v` is `--version`. Press TAB to complete commands, flags, and the values that come from a fixed list (`--type`, `--role`, `--mode`): run `harumi --install-completion` once, in your shell, to turn it on. Completion never contacts Harumi, so it works logged out and is instant; names and ids are not completed. A command that does not exist says what you probably meant (`harumi secrets create` → `set`) and lists the ones that do. Run `harumi --help` or any subcommand with `--help` for the full flag reference, or see the [command reference](.agents/skills/harumi-cli/references/commands.md) for endpoint-level detail.

## Execution model

Every run is git-ref based: code lives in the project's Harumi Git (Gitea) repo. If your working tree is dirty or has unpushed commits when you run `harumi run`, the CLI transparently pushes a throwaway scratch branch so you can iterate without committing manually — your real branches are never touched. Pass `--branch`/`--commit`/`--tag` to run a specific ref instead.

## Configuration & environments

*Most people can skip this section: `harumi` uses production, and you are never asked to choose. It is for Harumi staff and for developers pointing the CLI at their own API.*

The CLI targets one of two environments (each with its own Supabase, so each has its own login):

| Env | API | Gitea | Access |
|---|---|---|---|
| `production` (default) | `https://api-gcp.harumi.io/api` | `https://git-gcp.harumi.io` | public |
| `staging` | `https://api-gcp.dev.harumi.io/api` | `https://git-gcp.dev.harumi.io` | internal, behind Google IAP |

Clients only ever use `production`, and are never asked about it. Harumi staff (a `@harumi.io` address) are asked which environment to use when they run `harumi login`, and that choice becomes their default. Run `harumi login` again and pick the other one to switch: if you are already logged in there with the same email, no new code is sent.

```bash
harumi login               # staff: pick production or staging; remembered
harumi --env staging run   # run one command against another environment (not saved)
```

Staging sits behind Google IAP. The CLI gets an IAP token for each staging host from `gcloud` (signed by your own IAP service account, as `scripts/iap-token.sh` in harumi-infra-gcp does) and sends it as `Proxy-Authorization`. You need `gcloud auth login` and an IAP service account. A plain `git push harumi` outside the CLI does not carry the token.

Selection precedence: `--env` > `HARUMI_ENV` > the choice made at `harumi login` > `production`. Within an environment you can still override endpoints for local development:

| Env var | Purpose |
|---|---|
| `HARUMI_API_URL` | Override `harumi-api` base URL (e.g. `http://localhost:8000/api`) |
| `HARUMI_GIT_URL` | Override the Harumi Git (Gitea) base URL |
| `HARUMI_ORG` | Organization ID sent as `X-Organization`, and the workspace new projects are created in (`--personal` on `new`/`import` opts out) |
| `HARUMI_PLATFORM_URL` | Override the web-app URL used in printed project links |
| `HARUMI_NO_INTERACTIVE` | Set to `1` to never show an arrow-key menu (menus are also off under `CI`, with `TERM=dumb`, and whenever stdin or stdout isn't a terminal) |
| `HARUMI_NO_UPDATE_CHECK` | Set to `1` to turn off the "a newer version is available" notice (it is also off under `CI` and whenever stderr isn't a terminal) |
| `NO_COLOR` | Honoured as the [standard](https://no-color.org) says: colour is dropped, **bold stays**. Colour is off when output is piped or redirected, and on again only if you set `FORCE_COLOR`. An empty `NO_COLOR` is ignored. `TERM=dumb` turns it all off |
| `HARUMI_DEBUG` | Set to `1` to get the full traceback for anything that escapes a command, including a closed pipe or a disk error (otherwise a bug prints a short message naming the kind of error and where to report it). Local variables are never printed, as they hold tokens |
| `HARUMI_STATUS_URL` | Override the status page used by `harumi status` and the unreachable-API hint (the hint is skipped when the API URL is overridden, unless this is set) |

Credentials (JWT + refresh token + Gitea token) are stored per-environment under `~/.harumi/environments/<env>/credentials.json` (mode `0600`) after `harumi login`. The file is written atomically, and a session refresh keeps everything else in it (the git token included). Several `harumi` commands running at once take turns on a lock (`credentials.json.lock` beside it), so they share one refresh instead of logging each other out. An older flat `~/.harumi/credentials.json` is migrated into `production` automatically on first run.

## Library usage

```python
from harumi import Client
from harumi.config import ProjectBinding

binding = ProjectBinding.load()  # reads .harumi/config.json in cwd (or a parent)
client = Client()  # loads stored credentials

response = client.execute_project(binding.project_id, branch="main")
```

For a pipeline, pass a token instead of logging in:

```python
import os
client = Client(token=os.environ["HARUMI_TOKEN"])
```

The token is sent as given. The stored login is not used, and neither are the stored settings: a host or organization saved by `harumi login` or `harumi org use` does not apply, so the token only goes where you point the `Client` (`api_url=`, `org_id=`, or the `HARUMI_API_URL` and `HARUMI_ORG` variables). Nothing is saved to disk, and the token is hidden from `repr` and from errors. A refused token raises `NotAuthenticatedError` at once, because there is no session to renew. **Harumi does not issue long-lived tokens yet** ([#124](https://github.com/harumi-io/harumi-cli/issues/124), which needs harumi-api work first): a session's access token expires in about an hour, so today this suits a short job, not a standing pipeline.

**The library is not a stability promise.** It is the CLI's own client, published so scripts can reuse it. Methods, models and their fields can change in any release, and the release notes mention them only when the CLI's behaviour changes. For something a script can rely on, use the CLI's `--json` output: its fields are named and changes to them are listed in the notes.

See the [command reference](.agents/skills/harumi-cli/references/commands.md#python-library-client-alternative) for more examples (polling, repo edits, datasources, schedules, secrets, orgs).

## Development

```bash
pip install -e ".[dev]"
pytest
```

All tests are offline (SSE parser + mocked HTTP transport) — no live backend required.

### Releasing

Write the notes for the next release under an undated heading at the top of `src/harumi/changelog.md` while you work
(`## 1.2.0`, no date). Then:

1. Open **Promote dev to main** (`dev` into `main`).
2. The *Release bump* workflow sets `__version__`, dates that heading and regenerates `cli-surface.json`, commits it to
   `dev`, starts CI on that commit, and comments the result on the PR. Wait for `test` to pass on the new head.
3. Merge with **Create a merge commit** (never squash). `release.yml` tags `vX.Y.Z` and publishes to PyPI.

`python scripts/release_bump.py --check` says what the bot would do, and changes nothing. If it comments that there is
nothing to bump, no undated heading is waiting, and merging will publish nothing.

A **hotfix** merged straight to `main` is not a promotion, so nothing bumps it: change `__version__` and add a dated
changelog entry by hand in that PR, as 0.11.1 was, then merge `main` back into `dev`.

### Checking the CLI against a real backend

The offline suite proves the CLI *builds* the right request; it cannot prove a
deployed backend accepts it. `scripts/live_check.py` closes that gap by driving
the real binary through a dependency-ordered lifecycle against a disposable
"canary" project it creates and then deletes.

```bash
python scripts/live_check.py --plan          # print the plan + coverage ledger, run nothing
python scripts/live_check.py                 # staging (default)
python scripts/live_check.py --include-run    # also queue a real solver run (costs compute)
python scripts/live_check.py --env production --allow-prod
```

Every run ends with a ledger: which of the CLI's commands it covered, and which
it did not *with the reason*. Commands that cannot be driven against a live
backend at all — `login` needs a code from a real mailbox, `org invite` emails a
real person, the `datasources` group needs a reachable customer database — are
classified in `TIERS` with a stated reason, so an untested command is a recorded
decision rather than an oversight. Adding a CLI command without classifying it
fails `tests/test_live_check.py`.

Authentication is non-interactive: the harness copies your existing session for
the target environment into a throwaway `HARUMI_HOME`, or mints one from
`HARUMI_LIVE_REFRESH_TOKEN` / `HARUMI_LIVE_ACCESS_TOKEN` (prefer the refresh
token in CI — a stale access token self-heals). It works in a copy on purpose:
any request may refresh and rewrite `credentials.json`, and a harness run should
not rotate your own session.

There is also a thin pytest entry point, deselected by default:

```bash
pytest -m live
```

Staging needs `gcloud` access to Google IAP. Production needs the second `--allow-prod` opt-in
because the run creates real rows in a real workspace.
