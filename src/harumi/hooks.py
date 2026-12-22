"""Local IDE agent session hooks and transcript sync for project memories.

Supports Claude Code (`SessionEnd` hook), Codex CLI (`Stop` hook / rollout JSONL),
and OpenCode (server plugin subscribing to `session.idle`). Only folders bound to a
Harumi project via `.harumi/config.json` (or an explicit `--project`) with
`auto_memories` enabled upload anything; secrets and raw tool payloads are
scrubbed locally first.
"""

from __future__ import annotations

import json
import os
import re
import shlex
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional

from harumi import auth, config
from harumi.client import Client

MAX_TURNS = 200
MAX_TURN_CHARS = 16_000

HOOK_AGENTS = ("claude-code", "codex", "opencode")
SOURCE_AGENTS = ("claude_code", "codex", "opencode")

_HOOK_MARKER = "harumi.cli memories sync"
_LEGACY_HOOK_MARKER = "harumi memories sync"

_SECRET_PATTERNS = (
    re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z0-9 ]*PRIVATE KEY-----"),
    re.compile(r"(?i)\b(authorization:\s*(?:bearer|token|basic)\s+|bearer\s+)[A-Za-z0-9._\-+/=]{16,}"),
    re.compile(r"(?i)(https?://)[^/\s:@]+:[^/\s@]+@"),
    re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\b"),
    re.compile(
        r"\b(?:sk-[A-Za-z0-9_\-]{16,}|ghp_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}"
        r"|xox[baprs]-[A-Za-z0-9\-]{10,}|AIza[0-9A-Za-z\-_]{20,}|AKIA[0-9A-Z]{16})\b"
    ),
    # Unprefixed 40-hex tokens (e.g. Gitea personal access tokens).
    re.compile(r"\b[0-9a-fA-F]{40}\b"),
)

_ENV_SECRET_LINE = re.compile(
    r"(?im)^(\s*(?:export\s+)?[A-Z0-9_]*(?:SECRET|TOKEN|PASSWORD|PASSWD|API_KEY|PRIVATE_KEY|DATABASE_URL)[A-Z0-9_]*\s*=\s*)(.+?)\s*$"
)
_KV_SECRET_PAIR = re.compile(
    r'(?i)("?[a-z0-9_]*(?:secret|token|password|passwd|api_key|private_key|access_token|refresh_token)[a-z0-9_]*"?\s*:\s*)(?:"[^"\n]+"|\'[^\'\n]+\'|[^\s",}\]]+)'
)


def _stored_credential_values() -> list[str]:
    try:
        creds = config.load_credentials() or {}
    except Exception:
        return []
    values: list[str] = []
    for key in ("access_token", "refresh_token", "git_token"):
        val = creds.get(key)
        if isinstance(val, str) and len(val) >= 12:
            values.append(val)
    return values


def scrub_secrets(text: str) -> str:
    """Redact credentials, JWTs, URL userinfo, 40-hex tokens, private keys, and key/value secret pairs locally."""
    cleaned = _ENV_SECRET_LINE.sub(r"\1[REDACTED]", text)
    cleaned = _KV_SECRET_PAIR.sub(r'\1"[REDACTED]"', cleaned)
    for secret in _stored_credential_values():
        cleaned = cleaned.replace(secret, "[REDACTED]")
    for pat in _SECRET_PATTERNS:
        if pat.pattern.startswith("(?i)(https?://)"):
            cleaned = pat.sub(r"\1[REDACTED]@", cleaned)
        else:
            cleaned = pat.sub("[REDACTED]", cleaned)
    return cleaned


def _extract_text_blocks(content: Any) -> str:
    if isinstance(content, str):
        return content.strip()
    if isinstance(content, list):
        parts: list[str] = []
        for item in content:
            if isinstance(item, dict) and item.get("type") in ("text", "input_text", "output_text"):
                txt = item.get("text")
                if isinstance(txt, str) and txt.strip():
                    parts.append(txt.strip())
            elif isinstance(item, str) and item.strip():
                parts.append(item.strip())
        return "\n".join(parts)
    return ""


def _trim_turns(turns: list[dict[str, str]]) -> list[dict[str, str]]:
    cleaned: list[dict[str, str]] = []
    for t in turns:
        role = t.get("role")
        content = scrub_secrets((t.get("content") or "").strip())
        if role in ("user", "assistant") and content:
            cleaned.append({"role": role, "content": content[:MAX_TURN_CHARS]})
    return cleaned[-MAX_TURNS:]


def parse_claude_code_transcript(path: Path) -> list[dict[str, str]]:
    turns: list[dict[str, str]] = []
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(row, dict):
            continue
        if row.get("isMeta"):
            continue
        msg = row.get("message") if isinstance(row.get("message"), dict) else row
        role = msg.get("role") or row.get("type")
        if role not in ("user", "assistant"):
            continue
        text = _extract_text_blocks(msg.get("content"))
        if text:
            turns.append({"role": role, "content": text})
    return _trim_turns(turns)


def parse_codex_transcript(path: Path) -> list[dict[str, str]]:
    response_turns: list[dict[str, str]] = []
    event_turns: list[dict[str, str]] = []
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(row, dict):
            continue
        rtype = row.get("type")
        payload = row.get("payload") if isinstance(row.get("payload"), dict) else row
        if rtype == "response_item" and payload.get("type") == "message":
            role = payload.get("role")
            if role in ("user", "assistant"):
                text = _extract_text_blocks(payload.get("content"))
                if text:
                    response_turns.append({"role": role, "content": text})
        elif rtype == "event_msg":
            ptype = payload.get("type")
            if ptype == "user_message" and isinstance(payload.get("message"), str):
                event_turns.append({"role": "user", "content": payload["message"]})
            elif ptype == "agent_message" and isinstance(payload.get("message"), str):
                event_turns.append({"role": "assistant", "content": payload["message"]})
        elif row.get("role") in ("user", "assistant"):
            text = _extract_text_blocks(row.get("content"))
            if text:
                response_turns.append({"role": row["role"], "content": text})
    return _trim_turns(response_turns or event_turns)


def parse_opencode_payload(payload: dict[str, Any]) -> list[dict[str, str]]:
    turns: list[dict[str, str]] = []
    messages = payload.get("messages")
    if isinstance(messages, dict):
        messages = messages.get("data")
    if not isinstance(messages, list):
        return []
    for msg in messages:
        if not isinstance(msg, dict):
            continue
        info = msg.get("info") if isinstance(msg.get("info"), dict) else msg
        role = info.get("role") or msg.get("role") or msg.get("type")
        if role not in ("user", "assistant"):
            continue
        text = (
            _extract_text_blocks(msg.get("text"))
            or _extract_text_blocks(msg.get("parts"))
            or _extract_text_blocks(msg.get("content"))
        )
        if text:
            turns.append({"role": role, "content": text})
    return _trim_turns(turns)


def parse_transcript(
    source_agent: str,
    *,
    transcript_path: Optional[Path] = None,
    payload: Optional[dict[str, Any]] = None,
) -> list[dict[str, str]]:
    if source_agent == "opencode" and payload is not None and "messages" in payload:
        return parse_opencode_payload(payload)
    if transcript_path is None or not transcript_path.is_file():
        return []
    if source_agent == "claude_code":
        return parse_claude_code_transcript(transcript_path)
    if source_agent == "codex":
        return parse_codex_transcript(transcript_path)
    if source_agent == "opencode":
        try:
            data = json.loads(transcript_path.read_text(encoding="utf-8", errors="replace"))
        except json.JSONDecodeError:
            return []
        return parse_opencode_payload(data) if isinstance(data, dict) else []
    raise ValueError(f"Unsupported agent {source_agent!r}. Expected one of: {', '.join(SOURCE_AGENTS)}.")


def resolve_project_for_dir(cwd: Path, explicit_project: Optional[str] = None) -> Optional[str]:
    if explicit_project:
        return explicit_project
    binding = config.ProjectBinding.load(cwd)
    if binding is not None:
        return binding.project_id
    found = config._find_project_config(cwd)
    if found is None:
        return None
    raw = config._read_json(found)
    pid = raw.get("project_id")
    return str(pid) if isinstance(pid, str) and pid else None


def sync_conversation(
    *,
    source_agent: str,
    session_id: Optional[str] = None,
    transcript_path: Optional[Path] = None,
    payload: Optional[dict[str, Any]] = None,
    cwd: Optional[Path] = None,
    project_id: Optional[str] = None,
    client: Optional[Client] = None,
) -> dict[str, Any]:
    """Check opt-in, parse, scrub, and upload a local agent session for a linked project."""
    if payload is not None:
        session_id = session_id or (str(payload["session_id"]) if payload.get("session_id") else None)
        if transcript_path is None and payload.get("transcript_path"):
            transcript_path = Path(str(payload["transcript_path"])).expanduser()
        if cwd is None and payload.get("cwd"):
            cwd = Path(str(payload["cwd"])).expanduser()

    resolved_cwd = cwd or Path.cwd()
    resolved_project = resolve_project_for_dir(resolved_cwd, project_id)
    if not resolved_project:
        return {"status": "unlinked"}

    if client is None and not auth.has_session():
        return {"status": "unauthenticated", "project_id": resolved_project}

    api_client = client or Client()
    proj = api_client.get_project(resolved_project)
    if not proj.auto_memories:
        return {"status": "disabled", "project_id": resolved_project}

    turns = parse_transcript(source_agent, transcript_path=transcript_path, payload=payload)
    if not turns:
        return {"status": "empty", "project_id": resolved_project}

    ext_id = session_id or (transcript_path.stem if transcript_path else "session")
    result = api_client.ingest_memories(resolved_project, source_agent, ext_id, turns)
    return {
        "status": result.status,
        "project_id": resolved_project,
        "created": result.created,
        "updated": result.updated,
        "deleted": result.deleted,
    }


def spawn_background_sync(
    *,
    source_agent: str,
    raw_stdin: Optional[str] = None,
    session_id: Optional[str] = None,
    transcript_path: Optional[Path] = None,
    cwd: Optional[Path] = None,
    project_id: Optional[str] = None,
    api_url: Optional[str] = None,
    org: Optional[str] = None,
) -> None:
    """Launch `harumi memories sync` detached so IDE hooks exit immediately."""
    cmd = [sys.executable, "-m", "harumi.cli", "memories", "sync", "--agent", source_agent]
    if session_id:
        cmd += ["--session-id", session_id]
    if transcript_path:
        cmd += ["--transcript", str(transcript_path)]
    if cwd:
        cmd += ["--cwd", str(cwd)]
    if project_id:
        cmd += ["--project", project_id]
    if api_url:
        cmd += ["--api-url", api_url]
    if org:
        cmd += ["--org", org]

    stdin_file = None
    if raw_stdin is not None:
        cmd += ["--stdin"]
        stdin_file = tempfile.TemporaryFile("w+b")
        stdin_file.write(raw_stdin.encode("utf-8"))
        stdin_file.seek(0)

    kwargs: dict[str, Any] = {
        "stdin": stdin_file if stdin_file is not None else subprocess.DEVNULL,
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
        "close_fds": True,
    }
    if sys.platform != "win32":
        kwargs["start_new_session"] = True
    try:
        subprocess.Popen(cmd, **kwargs)
    finally:
        if stdin_file is not None:
            stdin_file.close()


# ---------------------------------------------------------------------------
# Hook installation / removal (Claude Code, Codex CLI, OpenCode)
# ---------------------------------------------------------------------------

def _hook_command(agent: str) -> str:
    exe = shlex.quote(sys.executable)
    return f"{exe} -m harumi.cli memories sync --agent {agent} --background --stdin"


def _opencode_plugin_js() -> str:
    py_exe = json.dumps(sys.executable)
    return f"""import {{ spawn }} from "node:child_process";

const PYTHON = {py_exe};

export default {{
  id: "harumi.memories",
  setup(ctx) {{
    const controller = new AbortController();
    void (async () => {{
      for await (const event of ctx.event.subscribe({{
        types: ["session.idle"],
        signal: controller.signal,
      }})) {{
        try {{
          const sessionID = event?.data?.sessionID ?? event?.properties?.sessionID ?? event?.sessionID;
          if (!sessionID) continue;
          const sessionResp = await ctx.session.get({{ sessionID }});
          const contextResp = await ctx.session.context({{ sessionID }});
          const messages = Array.isArray(contextResp) ? contextResp : (contextResp?.data ?? []);
          const directory = sessionResp?.data?.directory || sessionResp?.directory || ctx.location?.directory || process.cwd();
          const payload = JSON.stringify({{
            session_id: sessionID,
            cwd: directory,
            messages,
          }});
          const child = spawn(
            PYTHON,
            ["-m", "harumi.cli", "memories", "sync", "--agent", "opencode", "--stdin"],
            {{ stdio: ["pipe", "ignore", "ignore"], detached: true }}
          );
          child.on("error", () => {{}});
          child.stdin.on("error", () => {{}});
          child.stdin.end(payload);
          child.unref();
        }} catch {{
          // Best-effort; never disrupt OpenCode.
        }}
      }}
    }})();
    return () => controller.abort();
  }},
}};
"""


@dataclass(frozen=True)
class HookStatus:
    agent: str
    installed: bool
    detected: bool
    path: Path


def _read_json_dict(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    raw = path.read_text(encoding="utf-8").strip()
    if not raw:
        return {}
    data = json.loads(raw)
    if not isinstance(data, dict):
        raise ValueError(f"{path} must contain a JSON object")
    return data


def _write_text_atomic(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    mode = path.stat().st_mode & 0o777 if path.exists() else 0o600
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
        os.chmod(tmp_path, mode)
        os.replace(tmp_path, path)
    except BaseException:
        if tmp_path.exists():
            tmp_path.unlink()
        raise


def _write_json_dict(path: Path, data: dict[str, Any]) -> None:
    _write_text_atomic(path, json.dumps(data, indent=2) + "\n")


def _is_harumi_command(cmd: str) -> bool:
    return _HOOK_MARKER in cmd or _LEGACY_HOOK_MARKER in cmd


def _has_harumi_hook(entries: Any) -> bool:
    if not isinstance(entries, list):
        return False
    for entry in entries:
        if isinstance(entry, dict):
            for h in entry.get("hooks") or []:
                if isinstance(h, dict) and _is_harumi_command(str(h.get("command") or "")):
                    return True
    return False


def _add_json_hook(path: Path, event_name: str, command: str, *, dry_run: bool = False) -> bool:
    data = _read_json_dict(path)
    hooks = data.setdefault("hooks", {})
    if not isinstance(hooks, dict):
        raise ValueError(f"{path}: 'hooks' must be a JSON object")
    event_list = hooks.setdefault(event_name, [])
    if not isinstance(event_list, list):
        raise ValueError(f"{path}: hooks.{event_name} must be a JSON array")
    if _has_harumi_hook(event_list):
        return False
    event_list.append({"hooks": [{"type": "command", "command": command}]})
    if not dry_run:
        _write_json_dict(path, data)
    return True


def _remove_json_hook(path: Path, event_name: str, *, dry_run: bool = False) -> bool:
    if not path.exists():
        return False
    data = _read_json_dict(path)
    hooks = data.get("hooks")
    if not isinstance(hooks, dict):
        return False
    event_list = hooks.get(event_name)
    if not isinstance(event_list, list):
        return False
    kept = [
        entry
        for entry in event_list
        if not (
            isinstance(entry, dict)
            and any(isinstance(h, dict) and _is_harumi_command(str(h.get("command") or "")) for h in (entry.get("hooks") or []))
        )
    ]
    if len(kept) == len(event_list):
        return False
    if kept:
        hooks[event_name] = kept
    else:
        hooks.pop(event_name, None)
    if not hooks:
        data.pop("hooks", None)
    if not dry_run:
        _write_json_dict(path, data)
    return True


def _home_dirs(home: Optional[Path] = None) -> dict[str, Path]:
    base = home or Path.home()
    return {
        "claude-code": base / ".claude",
        "codex": base / ".codex",
        "opencode": base / ".config" / "opencode",
    }


def _opencode_plugin_path(home: Optional[Path] = None) -> Path:
    return _home_dirs(home)["opencode"] / "plugins" / "harumi-memories.js"


def detect_hook_agents(home: Optional[Path] = None) -> list[str]:
    dirs = _home_dirs(home)
    return [k for k in HOOK_AGENTS if dirs[k].is_dir()]


def hook_statuses(home: Optional[Path] = None) -> list[HookStatus]:
    dirs = _home_dirs(home)
    oc_plugin = _opencode_plugin_path(home)
    statuses: list[HookStatus] = []

    claude_path = dirs["claude-code"] / "settings.json"
    claude_installed = False
    if claude_path.exists():
        try:
            claude_installed = _has_harumi_hook((_read_json_dict(claude_path).get("hooks") or {}).get("SessionEnd"))
        except ValueError:
            pass
    statuses.append(HookStatus("claude-code", claude_installed, dirs["claude-code"].is_dir(), claude_path))

    codex_path = dirs["codex"] / "hooks.json"
    codex_installed = False
    if codex_path.exists():
        try:
            codex_installed = _has_harumi_hook((_read_json_dict(codex_path).get("hooks") or {}).get("Stop"))
        except ValueError:
            pass
    statuses.append(HookStatus("codex", codex_installed, dirs["codex"].is_dir(), codex_path))

    statuses.append(HookStatus("opencode", oc_plugin.exists(), dirs["opencode"].is_dir(), oc_plugin))
    return statuses


def _choose_agents(agent_keys: Optional[list[str]], home: Optional[Path] = None) -> list[str]:
    if agent_keys:
        unknown = [a for a in agent_keys if a not in HOOK_AGENTS]
        if unknown:
            raise ValueError(f"Unknown agent(s): {', '.join(unknown)}. Known: {', '.join(HOOK_AGENTS)}.")
        return list(dict.fromkeys(agent_keys))
    detected = detect_hook_agents(home)
    return detected or list(HOOK_AGENTS)


def install_hooks(
    *,
    agent_keys: Optional[list[str]] = None,
    dry_run: bool = False,
    home: Optional[Path] = None,
) -> list[tuple[str, Path, bool]]:
    """Install Harumi conversation-memory hooks for the selected agents. Returns `(agent, path, changed)`."""
    targets = _choose_agents(agent_keys, home)
    dirs = _home_dirs(home)
    results: list[tuple[str, Path, bool]] = []

    for agent in targets:
        if agent == "claude-code":
            p = dirs["claude-code"] / "settings.json"
            changed = _add_json_hook(
                p,
                "SessionEnd",
                _hook_command("claude_code"),
                dry_run=dry_run,
            )
            results.append((agent, p, changed))
        elif agent == "codex":
            p = dirs["codex"] / "hooks.json"
            changed = _add_json_hook(
                p,
                "Stop",
                _hook_command("codex"),
                dry_run=dry_run,
            )
            results.append((agent, p, changed))
        elif agent == "opencode":
            plugin_file = _opencode_plugin_path(home)
            desired = _opencode_plugin_js()
            changed = not plugin_file.exists() or plugin_file.read_text(encoding="utf-8") != desired
            if changed and not dry_run:
                _write_text_atomic(plugin_file, desired)
            results.append((agent, plugin_file, changed))
    return results


def uninstall_hooks(
    *,
    agent_keys: Optional[list[str]] = None,
    dry_run: bool = False,
    home: Optional[Path] = None,
) -> list[tuple[str, Path, bool]]:
    targets = list(dict.fromkeys(agent_keys)) if agent_keys else list(HOOK_AGENTS)
    unknown = [a for a in targets if a not in HOOK_AGENTS]
    if unknown:
        raise ValueError(f"Unknown agent(s): {', '.join(unknown)}. Known: {', '.join(HOOK_AGENTS)}.")
    dirs = _home_dirs(home)
    results: list[tuple[str, Path, bool]] = []

    for agent in targets:
        if agent == "claude-code":
            p = dirs["claude-code"] / "settings.json"
            results.append((agent, p, _remove_json_hook(p, "SessionEnd", dry_run=dry_run)))
        elif agent == "codex":
            p = dirs["codex"] / "hooks.json"
            results.append((agent, p, _remove_json_hook(p, "Stop", dry_run=dry_run)))
        elif agent == "opencode":
            plugin_file = _opencode_plugin_path(home)
            changed = plugin_file.exists()
            if changed and not dry_run:
                plugin_file.unlink()
            results.append((agent, plugin_file, changed))
    return results
