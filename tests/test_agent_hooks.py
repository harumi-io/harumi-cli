"""Offline tests for IDE conversation-sync hooks, transcript parsers, and secret scrubbing."""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import MagicMock

import httpx
import pytest
from typer.testing import CliRunner

from harumi import cli, config, hooks
from harumi.models import ConversationIngestResult


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    def refuse(self, request):
        raise AssertionError(f"test reached network: {request.method} {request.url}")

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", refuse)


def test_scrub_secrets_redacts_env_lines_keys_and_bearer_tokens():
    text = (
        "OPENAI_API_KEY=sk-1234567890abcdef1234\n"
        "Authorization: Bearer abcdef1234567890abcd\n"
        "-----BEGIN RSA PRIVATE KEY-----\nMIIE...\n-----END RSA PRIVATE KEY-----\n"
        "Kept normal constraint: depot cutoff is 18:00."
    )
    cleaned = hooks.scrub_secrets(text)
    assert "sk-1234567890abcdef1234" not in cleaned
    assert "abcdef1234567890abcd" not in cleaned
    assert "MIIE..." not in cleaned
    assert "depot cutoff is 18:00." in cleaned


def test_parse_claude_code_transcript_skips_tool_blobs_and_scrubs(tmp_path: Path):
    jsonl = tmp_path / "session.jsonl"
    lines = [
        {"type": "user", "message": {"role": "user", "content": [{"type": "text", "text": "Use BRL and sk-secret12345678901234"}]}},
        {
            "type": "assistant",
            "message": {
                "role": "assistant",
                "content": [
                    {"type": "tool_use", "id": "t1", "name": "Read", "input": {"file_path": "/etc/passwd"}},
                    {"type": "text", "text": "Updated currency to BRL."},
                ],
            },
        },
        {"type": "user", "message": {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "t1", "content": "raw dump"}]}},
    ]
    jsonl.write_text("\n".join(json.dumps(x) for x in lines), encoding="utf-8")

    turns = hooks.parse_claude_code_transcript(jsonl)
    assert turns == [
        {"role": "user", "content": "Use BRL and [REDACTED]"},
        {"role": "assistant", "content": "Updated currency to BRL."},
    ]


def test_parse_codex_transcript_reads_rollout_messages(tmp_path: Path):
    jsonl = tmp_path / "rollout.jsonl"
    lines = [
        {"type": "session_meta", "payload": {"cli_version": "0.137.0"}},
        {"type": "response_item", "payload": {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "Max shift is 8h"}]}},
        {"type": "response_item", "payload": {"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": "Added 8h shift cap."}]}},
    ]
    jsonl.write_text("\n".join(json.dumps(x) for x in lines), encoding="utf-8")

    turns = hooks.parse_codex_transcript(jsonl)
    assert turns == [
        {"role": "user", "content": "Max shift is 8h"},
        {"role": "assistant", "content": "Added 8h shift cap."},
    ]


def test_parse_opencode_payload_extracts_text_parts():
    turns = hooks.parse_opencode_payload(
        {
            "session_id": "ses_1",
            "messages": [
                {"info": {"role": "user"}, "parts": [{"type": "text", "text": "Split depots by region"}]},
                {"info": {"role": "assistant"}, "parts": [{"type": "tool", "name": "bash"}, {"type": "text", "text": "Done."}]},
            ],
        }
    )
    assert turns == [
        {"role": "user", "content": "Split depots by region"},
        {"role": "assistant", "content": "Done."},
    ]


def test_sync_skips_unlinked_directory_without_network(tmp_path: Path):
    res = hooks.sync_conversation(
        source_agent="claude_code",
        cwd=tmp_path,
    )
    assert res["status"] == "unlinked"


def test_sync_uploads_for_linked_project(tmp_path: Path):
    (tmp_path / ".harumi").mkdir()
    (tmp_path / ".harumi" / "config.json").write_text(
        json.dumps({"project_id": "proj-123"}), encoding="utf-8"
    )
    transcript = tmp_path / "chat.jsonl"
    transcript.write_text(
        json.dumps({"type": "user", "message": {"role": "user", "content": "Always use RKO heuristic for >500 nodes"}}),
        encoding="utf-8",
    )

    client = MagicMock()
    client.ingest_memories.return_value = ConversationIngestResult(status="ingested", created=1)

    res = hooks.sync_conversation(
        source_agent="claude_code",
        payload={"session_id": "sess-99", "transcript_path": str(transcript), "cwd": str(tmp_path)},
        client=client,
    )
    assert res["status"] == "ingested"
    assert res["created"] == 1
    client.ingest_memories.assert_called_once_with(
        "proj-123",
        "claude_code",
        "sess-99",
        [{"role": "user", "content": "Always use RKO heuristic for >500 nodes"}],
    )


def test_install_and_uninstall_hooks_preserve_existing_config(tmp_path: Path):
    (tmp_path / ".claude").mkdir()
    (tmp_path / ".claude" / "settings.json").write_text(
        json.dumps({"theme": "dark", "hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": []}]}}),
        encoding="utf-8",
    )
    (tmp_path / ".codex").mkdir()
    (tmp_path / ".config" / "opencode").mkdir(parents=True)
    (tmp_path / ".config" / "opencode" / "opencode.json").write_text(
        json.dumps({"model": "anthropic/claude-sonnet-4-5", "plugins": ["./local-plugin"]}),
        encoding="utf-8",
    )

    installed = hooks.install_hooks(home=tmp_path)
    assert len(installed) == 3
    assert all(changed for _, _, changed in installed)

    # Idempotent second install
    second = hooks.install_hooks(home=tmp_path)
    assert all(not changed for _, _, changed in second)

    claude_cfg = json.loads((tmp_path / ".claude" / "settings.json").read_text())
    assert claude_cfg["theme"] == "dark"
    assert "PreToolUse" in claude_cfg["hooks"]
    assert len(claude_cfg["hooks"]["SessionEnd"]) == 1

    oc_cfg = json.loads((tmp_path / ".config" / "opencode" / "opencode.json").read_text())
    assert oc_cfg["model"] == "anthropic/claude-sonnet-4-5"
    assert "./local-plugin" in oc_cfg["plugins"]
    assert any("harumi-memories" in p for p in oc_cfg["plugins"])

    statuses = {s.agent: s for s in hooks.hook_statuses(home=tmp_path)}
    assert statuses["claude-code"].installed
    assert statuses["codex"].installed
    assert statuses["opencode"].installed

    removed = hooks.uninstall_hooks(home=tmp_path)
    assert all(changed for _, _, changed in removed)
    statuses_after = {s.agent: s for s in hooks.hook_statuses(home=tmp_path)}
    assert not statuses_after["claude-code"].installed
    assert not statuses_after["codex"].installed
    assert not statuses_after["opencode"].installed


def test_memories_sync_cli_unlinked_exits_cleanly(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(config, "HARUMI_HOME", tmp_path / "home")
    monkeypatch.setattr(config, "CONFIG_PATH", tmp_path / "home" / "config.json")
    monkeypatch.setattr(config, "CREDENTIALS_PATH", tmp_path / "home" / "credentials.json")

    runner = CliRunner()
    result = runner.invoke(
        cli.app,
        ["memories", "sync", "--agent", "claude_code", "--cwd", str(tmp_path), "--json"],
    )
    assert result.exit_code == 0
    assert json.loads(result.stdout)["status"] == "unlinked"
