"""Pydantic models mirroring harumi-api response shapes.

These intentionally mirror (a subset of) the backend schemas so the CLI/SDK
can parse responses without depending on harumi-api's package. Each section
below cites the harumi-api schema file it mirrors.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Optional

from pydantic import BaseModel, ConfigDict, Field


class LoggedUser(BaseModel):
    """Response from /users/otp/verify and /users/refresh."""

    model_config = ConfigDict(extra="allow")

    id: Optional[str] = None
    email: Optional[str] = None
    first_name: Optional[str] = None
    access_token: Optional[str] = None
    refresh_token: Optional[str] = None
    expires_at: Optional[int] = None


class UserProfile(BaseModel):
    """Response from GET/POST /users/profile <-> users/schemas.py:UserProfile."""

    model_config = ConfigDict(extra="allow")

    id: Optional[str] = None
    email: Optional[str] = None
    first_name: Optional[str] = None
    last_name: Optional[str] = None
    bio: Optional[str] = None
    avatar: Optional[str] = None


class KernelSpecSize(BaseModel):
    name: str
    cpu: float
    memory: str
    gpu: bool = False


class KernelSpec(BaseModel):
    """One entry from GET /sandbox/specs."""

    name: str
    display_name: str
    language: str
    description: str
    size: KernelSpecSize
    subscription_required: bool = False
    icon: Optional[str] = None


class KernelPackageInfo(BaseModel):
    """One entry from GET /sandbox/packages."""

    name: str
    label: str
    category: str
    description: str
    default_in_base: bool = True
    requires_kernel_family: Optional[str] = None


class ProjectPackages(BaseModel):
    """Response from GET /projects/{id}/packages."""

    project_id: str
    ref: str
    kernel_spec: str
    customized: bool = False
    packages: list[str] = Field(default_factory=list)
    source: str = "harumi.toml"
    editable: bool = True


class ProjectPackagesUpdate(BaseModel):
    """Response from PUT /projects/{id}/packages."""

    project_id: str
    branch: str
    kernel_spec: str
    customized: bool = False
    packages: list[str] = Field(default_factory=list)
    commit_sha: Optional[str] = None
    changed: int = 0


class Project(BaseModel):
    """A Harumi project <-> projects/schemas.py:Project."""

    model_config = ConfigDict(extra="allow")

    id: str
    name: str
    customer_id: Optional[str] = None
    kernel_spec: Optional[str] = None
    notebook_ids: list[str] = Field(default_factory=list)
    blueprint_slug: Optional[str] = None
    role_name: Optional[str] = None
    auto_memories: bool = False
    created_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None
    # Set when the project is in the Trash (harumi-api's projects/schemas.py:Project.deleted_at): the moment it was
    # removed. The server deletes it for good a fixed time later.
    deleted_at: Optional[datetime] = None


class InteractiveResult(BaseModel):
    """Aggregated result of a raw SSE execution run (see sse.py).

    Retained so sse.py and its tests continue to work. Not used by the
    git-ref execution path in the CLI.
    """

    status: str = "success"
    stdout: str = ""
    stderr: str = ""
    results: list[dict[str, Any]] = Field(default_factory=list)
    error: Optional[dict[str, Any]] = None
    execution_time_ms: Optional[int] = None
    fs_changes: list[dict[str, Any]] = Field(default_factory=list)

    @property
    def ok(self) -> bool:
        return self.status == "success"


# ---------------------------------------------------------------------------
# Git repo (Gitea) <-> harumi-api/src/api/git/schemas.py — all live endpoints.
# ---------------------------------------------------------------------------

class RepoInfo(BaseModel):
    """Response from GET /projects/{id}/repo."""

    model_config = ConfigDict(extra="allow")

    project_id: Optional[str] = None
    owner: str
    name: str
    clone_url: str
    default_branch: str = "main"


class BranchInfo(BaseModel):
    """One entry from GET /projects/{id}/repo/branches. `is_live` marks the
    default branch — the version apps/schedules always run."""

    model_config = ConfigDict(extra="allow")

    name: str
    commit_sha: Optional[str] = None
    is_live: bool = False


class TagInfo(BaseModel):
    """One entry from GET /projects/{id}/repo/tags: a movable label (like `prod`)
    on one commit. A run or schedule that names a tag runs the commit it points at."""

    model_config = ConfigDict(extra="allow")

    name: str
    commit_sha: Optional[str] = None
    message: Optional[str] = None
    created_at: Optional[datetime] = None


class IssueUser(BaseModel):
    """A person on an issue <-> issues/schemas.py:IssueUser. `id` is None for a Gitea account that is not ours."""

    model_config = ConfigDict(extra="allow")

    id: Optional[str] = None
    name: str = ""


class IssueLabel(BaseModel):
    """A label an issue carries <-> issues/schemas.py:IssueLabel. The status label is never listed."""

    model_config = ConfigDict(extra="allow")

    name: str
    color: str = ""


class Issue(BaseModel):
    """One issue <-> issues/schemas.py:Issue. `status` is todo | in_progress | done."""

    model_config = ConfigDict(extra="allow")

    number: int
    title: str
    body: str = ""
    status: str = "todo"
    labels: list[IssueLabel] = Field(default_factory=list)
    assignees: list[IssueUser] = Field(default_factory=list)
    author: Optional[IssueUser] = None
    comment_count: int = 0
    by_assistant: bool = False
    created_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None
    closed_at: Optional[datetime] = None


class IssueList(BaseModel):
    """GET /projects/{id}/issues <-> issues/schemas.py:IssueList."""

    model_config = ConfigDict(extra="allow")

    items: list[Issue] = Field(default_factory=list)
    total: int = 0
    page: int = 1
    per_page: int = 30


class IssueComment(BaseModel):
    """One comment <-> issues/schemas.py:IssueComment."""

    model_config = ConfigDict(extra="allow")

    id: int
    body: str = ""
    author: Optional[IssueUser] = None
    by_assistant: bool = False
    created_at: Optional[datetime] = None


class PromoteResult(BaseModel):
    """Response from POST /projects/{id}/repo/promote."""

    model_config = ConfigDict(extra="allow")

    merged: bool
    conflict: bool = False
    pr_number: Optional[int] = None
    message: Optional[str] = None
    deleted: Optional[bool] = None


class RepoFileEntry(BaseModel):
    """One entry from GET /projects/{id}/repo/files (flat, recursive)."""

    model_config = ConfigDict(extra="allow")

    name: str
    path: str
    type: str
    sha: Optional[str] = None
    size: Optional[int] = None


class RepoCommitInfo(BaseModel):
    """A single Gitea commit, trimmed to what the repo browser renders."""

    model_config = ConfigDict(extra="allow")

    sha: str
    message: str = ""
    author_name: Optional[str] = None
    author_login: Optional[str] = None
    committed_at: Optional[datetime] = None


class RepoCommitList(BaseModel):
    """Response from GET /projects/{id}/repo/commits — a page of commit
    history on `ref`, the whole branch when `path` is omitted or one file/
    folder's history when it isn't. `total` is None when Gitea doesn't report
    a count, in which case a full page means "there may be more"."""

    model_config = ConfigDict(extra="allow")

    ref: str
    path: Optional[str] = None
    page: int = 1
    per_page: int = 30
    total: Optional[int] = None
    commits: list[RepoCommitInfo] = Field(default_factory=list)


class ReadinessCheckResult(BaseModel):
    """One row of the project readiness checklist (`id` is a stable key like
    `repo`/`manifest`/`manifest_valid`/`kernel`; `fixable` is true when the CLI
    itself can resolve it, e.g. a missing repo via `harumi link`)."""

    model_config = ConfigDict(extra="allow")

    id: str
    ok: bool
    detail: Optional[str] = None
    fixable: bool = False


class ProjectReadiness(BaseModel):
    """Response from GET /projects/{id}/readiness — everything blocking this
    project from running, answered up front instead of surfacing as a 4xx
    from `run`/`schedules add`."""

    model_config = ConfigDict(extra="allow")

    project_id: str
    ref: str
    ready: bool
    checks: list[ReadinessCheckResult] = Field(default_factory=list)


class RepoDirEntry(BaseModel):
    """One row from GET /projects/{id}/repo/dir: a file or folder, with its
    most recent commit."""

    model_config = ConfigDict(extra="allow")

    name: str
    path: str
    type: str
    sha: Optional[str] = None
    size: Optional[int] = None
    last_commit: Optional[RepoCommitInfo] = None


class RepoDirListing(BaseModel):
    """Response from GET /projects/{id}/repo/dir — one folder level (GitHub-
    style repo browser); use `list_repo_files` instead for a flat listing."""

    model_config = ConfigDict(extra="allow")

    path: str
    ref: str
    latest_commit: Optional[RepoCommitInfo] = None
    total_commits: Optional[int] = None
    entries: list[RepoDirEntry] = Field(default_factory=list)


class RepoFileContent(BaseModel):
    """Response from GET /projects/{id}/repo/file-content. `content` is base64."""

    model_config = ConfigDict(extra="allow")

    path: str
    sha: Optional[str] = None
    encoding: str = "base64"
    content: str = ""


class RepoChangesResult(BaseModel):
    """Response from POST /projects/{id}/repo/changes (the one write endpoint)."""

    model_config = ConfigDict(extra="allow")

    commit_sha: Optional[str] = None
    changed: int = 0


class ProjectWithRepo(BaseModel):
    """A just-created project plus its (best-effort, auto-provisioned) Gitea repo.

    `POST /projects` provisions the repo server-side but returns a bare
    `Project` (no `repo` field); the CLI fetches it separately via
    `GET /projects/{id}/repo`. `repo` is `None` only when Harumi Git isn't
    configured on the backend (e.g. local dev without Gitea).
    """

    model_config = ConfigDict(extra="allow")

    id: str
    name: str
    customer_id: Optional[str] = None
    kernel_spec: Optional[str] = None
    notebook_ids: list[str] = Field(default_factory=list)
    repo: Optional[RepoInfo] = None


class GitCredentials(BaseModel):
    """Response from POST /git/credentials (provisions the CLI's Gitea identity)."""

    model_config = ConfigDict(extra="allow")

    username: str
    token: str
    git_url: str


# ---------------------------------------------------------------------------
# Runs <-> harumi-api/src/api/git/schemas.py:ProjectRun/ProjectExecuteResponse
# ---------------------------------------------------------------------------

_TERMINAL_RUN_STATUSES = {"completed", "finished", "failed", "timeout", "cancelled"}
_SUCCESS_RUN_STATUSES = {"completed", "finished"}


class ProjectExecuteResponse(BaseModel):
    """Response from POST /projects/{id}/execute (202)."""

    model_config = ConfigDict(extra="allow")

    execution_log_id: str
    status: str
    workflow_run_id: Optional[str] = None
    project_run_id: Optional[str] = None


class ProjectRun(BaseModel):
    """One entry from GET /projects/{id}/runs, or the single-run detail (which
    additionally populates stdout/stderr/error)."""

    model_config = ConfigDict(extra="allow")

    id: str
    project_id: str
    execution_log_id: Optional[str] = None
    run_type: Optional[str] = None
    source: Optional[str] = None
    git_branch: Optional[str] = None
    # Set when the run was started from a tag; git_commit is then what it resolved to.
    git_tag: Optional[str] = None
    git_commit: Optional[str] = None
    command: Optional[str] = None
    kernel_spec: Optional[str] = None
    status: str
    exit_code: Optional[int] = None
    output_url: Optional[str] = None
    triggered_by: Optional[str] = None
    stdout: Optional[str] = None
    stderr: Optional[str] = None
    error: Optional[str] = None
    started: Optional[datetime] = None
    ended: Optional[datetime] = None
    created_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None

    @property
    def finished(self) -> bool:
        return self.status in _TERMINAL_RUN_STATUSES

    @property
    def succeeded(self) -> bool:
        return self.status in _SUCCESS_RUN_STATUSES


# ---------------------------------------------------------------------------
# Datasource models <-> harumi-api/src/api/datasources/schemas.py — live.
# ---------------------------------------------------------------------------

class Datasource(BaseModel):
    """Response shape for datasource endpoints (never includes credentials)."""

    model_config = ConfigDict(extra="allow")

    id: str
    project_id: str
    name: str
    type: str
    host: Optional[str] = None
    port: Optional[int] = None
    database: Optional[str] = None
    username: Optional[str] = None
    use_proxy: bool = False
    proxy_host: Optional[str] = None
    proxy_port: Optional[int] = None
    proxy_server_name: Optional[str] = None
    ssm_parameter_name: Optional[str] = None
    created_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None


class DatasourceList(BaseModel):
    """Response from GET /datasources/{project_id}."""

    model_config = ConfigDict(extra="allow")

    datasources: list[Datasource] = Field(default_factory=list)
    total_count: int = 0


class ConnectionTestResponse(BaseModel):
    """Response from POST /datasources/test-connection."""

    model_config = ConfigDict(extra="allow")

    success: bool
    message: str


class QueryResult(BaseModel):
    """Response from POST /datasources/{project_id}/{name}/execute."""

    model_config = ConfigDict(extra="allow", populate_by_name=True)

    columns: list[str] = Field(default_factory=list)
    data: list[list[Any]] = Field(default_factory=list)
    row_count: int = Field(0, alias="rowCount")
    was_limited: bool = Field(False, alias="wasLimited")
    max_rows: Optional[int] = Field(None, alias="maxRows")
    dataframe_name: Optional[str] = None


# ---------------------------------------------------------------------------
# Schedule <-> harumi-api/src/api/git/schemas.py:ProjectSchedule — live,
# project-scoped git-ref cron schedules.
# ---------------------------------------------------------------------------

class Schedule(BaseModel):
    model_config = ConfigDict(extra="allow")

    id: str
    project_id: str
    cron: str
    start_at: Optional[datetime] = None
    # A schedule follows a branch or a tag, never both: git_branch is None for a tag.
    git_branch: Optional[str] = "main"
    git_tag: Optional[str] = None
    git_commit: Optional[str] = None
    command: Optional[str] = None
    kernel_spec: str = "or_python_small"
    output_format: Optional[str] = None
    email_to: Optional[str] = None
    status: Optional[str] = None
    created_by: Optional[str] = None
    updated_by: Optional[str] = None
    last_executed_at: Optional[datetime] = None
    created_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None


# ---------------------------------------------------------------------------
# Memories <-> harumi-api/src/api/memories/schemas.py:Memory — live.
# A project's list also carries the memories inherited from its organization
# or personal workspace (`scope` != "project"); those can't be edited from the
# project routes.
# ---------------------------------------------------------------------------

class Memory(BaseModel):
    model_config = ConfigDict(extra="allow")

    id: str
    scope: str = "project"
    project_id: Optional[str] = None
    customer_id: Optional[str] = None
    user_id: Optional[str] = None
    organization_name: Optional[str] = None
    content: str
    source: str = "chat"
    retrieval_mode: str = "on_demand"
    created_by: Optional[str] = None
    created_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None


class MemoryList(BaseModel):
    model_config = ConfigDict(extra="allow")

    memories: list[Memory] = []


class ConversationIngestResult(BaseModel):
    model_config = ConfigDict(extra="allow")

    status: str
    created: int = 0
    updated: int = 0
    deleted: int = 0


# ---------------------------------------------------------------------------
# Skill library <-> harumi-api/src/api/skill_library/schemas.py — live.
# Presets the platform ships; installing one copies its SKILL.md into the
# project's repo as skills/<slug>/SKILL.md.
# ---------------------------------------------------------------------------

class SkillLibrarySummary(BaseModel):
    model_config = ConfigDict(extra="allow")

    slug: str
    name: str
    description: str = ""
    category: str = ""
    tags: list[str] = []
    version: int = 1


class SkillLibraryDetail(SkillLibrarySummary):
    """A preset plus its raw SKILL.md, exactly as shipped."""

    content: str


class SkillLibraryList(BaseModel):
    model_config = ConfigDict(extra="allow")

    skills: list[SkillLibrarySummary] = []


# ---------------------------------------------------------------------------
# Secrets <-> harumi-api/src/api/projects/schemas.py:Secret — live.
# Stored in AWS SSM under /harumi/projects/{id}/secrets/{name}; `secret_id`
# used by the delete endpoint is just the secret's name.
# ---------------------------------------------------------------------------

class Secret(BaseModel):
    model_config = ConfigDict(extra="allow")

    name: str
    value: str


# ---------------------------------------------------------------------------
# Organizations / members <-> harumi-api/src/api/users/schemas.py — live.
# ---------------------------------------------------------------------------

class OrganizationRoleSummary(BaseModel):
    """One assigned role summary on an organization, member, or invitation."""

    model_config = ConfigDict(extra="allow")

    id: str
    name: str
    color: Optional[str] = None
    position: int = 0
    is_everyone: bool = False
    is_administrator: bool = False
    system_preset: Optional[str] = None


class OrganizationRole(OrganizationRoleSummary):
    """One entry from GET /users/organizations/{id}/roles."""

    description: Optional[str] = None
    is_default: bool = False
    permissions: list[str] = Field(default_factory=list)
    member_count: int = 0
    can_edit: bool = False
    can_delete: bool = False


class Organization(BaseModel):
    """Response entry from GET /users/organizations, or from create/update."""

    model_config = ConfigDict(extra="allow")

    id: str
    business_name: str
    role: Optional[str] = None
    role_name: Optional[str] = None
    is_owner: bool = False
    roles: list[OrganizationRoleSummary] = Field(default_factory=list)


class OrganizationInvitation(BaseModel):
    """One entry from GET /users/invitations: an organization that invited you, and as what."""

    model_config = ConfigDict(extra="allow")

    customer_id: str
    business_name: str
    role: str
    roles: list[OrganizationRoleSummary] = Field(default_factory=list)


class OrganizationMember(BaseModel):
    """One entry from GET /users/organizations/{id}/users."""

    model_config = ConfigDict(extra="allow")

    user_id: str
    role: str
    is_owner: bool = False
    roles: list[OrganizationRoleSummary] = Field(default_factory=list)
    email: Optional[str] = None
    first_name: Optional[str] = None
    last_name: Optional[str] = None
    pending: bool = False


# ---------------------------------------------------------------------------
# Blueprints <-> harumi-api/src/api/blueprints/schemas.py — live, read-only.
# Replaces the old, now-deleted Templates (GET /templates + templates table).
# ---------------------------------------------------------------------------

class BlueprintSummary(BaseModel):
    """One entry from GET /blueprints. Pass its `slug` as `--blueprint` to
    `harumi new --blueprint`. No `id` — a blueprint is a manifest directory in
    harumi-api's repo, not a database row."""

    model_config = ConfigDict(extra="allow")

    slug: str
    name: str
    description: str


class BlueprintList(BaseModel):
    """Response from GET /blueprints."""

    model_config = ConfigDict(extra="allow")

    blueprints: list[BlueprintSummary] = Field(default_factory=list)
    total_count: int = 0


# ---------------------------------------------------------------------------
# Project share links <-> harumi-api/src/api/projects/schemas.py — live.
# ---------------------------------------------------------------------------

class ProjectShareLink(BaseModel):
    """One of a project's public dashboard share links (`GET/POST
    /projects/{id}/share-links`, `PATCH/DELETE .../share-links/{link_id}`,
    `.../rotate`, `.../password`). `password_set` never carries the password
    or its hash — just whether a viewer will be asked for one. The four
    permission flags all default to false: creating a link never silently
    grants more than a bare read-only, latest-run-only dashboard view."""

    model_config = ConfigDict(extra="allow")

    id: str
    project_id: str
    token: str
    label: Optional[str] = None
    enabled: bool = True
    app_enabled: bool = False
    chat_enabled: bool = False
    run_history_enabled: bool = False
    run_control_enabled: bool = False
    comparisons_enabled: bool = False
    password_set: bool = False
    created_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None


class ProjectShareLinkList(BaseModel):
    model_config = ConfigDict(extra="allow")

    links: list[ProjectShareLink] = Field(default_factory=list)


class ApiKeyInfo(BaseModel):
    """One of the user's `pk_` API keys (`GET /keys`, `DELETE /keys/{id}`). `api_key` is masked: the
    full secret is only ever returned when a key is created or rotated, and the CLI does neither."""

    model_config = ConfigDict(extra="allow")

    id: str
    name: str
    api_key: str = ""
    scopes: list[str] = Field(default_factory=list)
    project_ids: list[str] = Field(default_factory=list)
    created_at: Optional[datetime] = None
    expires_at: Optional[datetime] = None
    last_used_at: Optional[datetime] = None
    revoked_at: Optional[datetime] = None


class ProjectFile(BaseModel):
    """One entry from `GET /projects/{id}/files` — mirrors harumi-api's
    `ProjectFile` schema (`src/api/projects/schemas.py`)."""

    model_config = ConfigDict(extra="allow")

    name: str
    key: str
    last_modified: Optional[datetime] = None
    etag: Optional[str] = None
    size: int = 0


class ProjectFileList(BaseModel):
    model_config = ConfigDict(extra="allow")

    files: list[ProjectFile] = Field(default_factory=list)
    is_truncated: bool = False


class FileUploadUrl(BaseModel):
    """A presigned S3 `PUT` from `POST /projects/{id}/files/upload-url` —
    upload the file's bytes directly to `url`, with no Authorization header;
    the signature in the URL's query string is the only auth it accepts."""

    model_config = ConfigDict(extra="allow")

    url: str
    key: str
    expires_in: int


class FileDownloadUrl(BaseModel):
    """A presigned S3 `GET` from `GET /projects/{id}/files/download-url`."""

    model_config = ConfigDict(extra="allow")

    url: str
    expires_in: int


class DeleteFilesResult(BaseModel):
    model_config = ConfigDict(extra="allow")

    deleted: int = 0


class CreditLedgerEntry(BaseModel):
    """One row from `GET /billing/usage`'s `entries` list — a grant, debit, or
    adjustment. Mirrors harumi-api's `LedgerEntryOut` (`src/api/billing/models.py`)."""

    model_config = ConfigDict(extra="allow")

    id: str
    kind: str
    delta_credits: int
    source_kind: str
    source_id: Optional[str] = None
    created_at: str


class MemberUsage(BaseModel):
    """The caller's own share of an org account, when the org caps them."""

    model_config = ConfigDict(extra="allow")

    weekly_used_pct: Optional[float] = None
    monthly_used_pct: Optional[float] = None


class CreditUsage(BaseModel):
    """Response from `GET /billing/usage` — the caller's (or, with
    `--org`/`X-Organization`, an org's) current allowance. Mirrors
    harumi-api's `UsageSummary` (`src/api/billing/models.py`).

    Users are shown the `*_used_pct` meters and dollar overage; the raw credit
    fields are kept for `--json`-style scripting and older servers. A `None`
    percentage means that window has no limit (`unlimited`, or no weekly cap).
    """

    model_config = ConfigDict(extra="allow")

    billing_account_id: str
    plan_code: str
    tier: Optional[str] = None
    unlimited: bool = False
    balance_credits: int
    included_credits: int
    period_start: str
    period_end: str
    weekly_used_pct: Optional[float] = None
    monthly_used_pct: Optional[float] = None
    weekly_resets_at: Optional[str] = None
    monthly_resets_at: Optional[str] = None
    overage_allowed: bool = False
    overage_enabled: bool
    overage_paused: bool = False
    overage_cap_cents: int = 0
    overage_spent_cents: int = 0
    overage_cap_credits: int = 0
    subscription_status: Optional[str] = None
    grace_ends_at: Optional[str] = None
    member: Optional[MemberUsage] = None
    entries: list[CreditLedgerEntry] = Field(default_factory=list)


class WorkspaceEntitlement(BaseModel):
    """One workspace in `GET /billing/entitlement/me` — personal (no
    `customer_id`) or an organization — and whether it can be worked in."""

    model_config = ConfigDict(extra="allow")

    customer_id: Optional[str] = None
    name: Optional[str] = None
    active: bool
    tier: str
    reason: Optional[str] = None


class MyEntitlement(BaseModel):
    """Response from `GET /billing/entitlement/me`. Mirrors harumi-api's
    `MyEntitlement`."""

    model_config = ConfigDict(extra="allow")

    paywall_enabled: bool = False
    is_harumi: bool = False
    personal: WorkspaceEntitlement
    organizations: list[WorkspaceEntitlement] = Field(default_factory=list)
    any_active: bool = True
