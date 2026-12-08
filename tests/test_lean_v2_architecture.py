import builtins
import io
import json
import resource
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

import pytest

from test_enforce_delegation import enforce_mod, run_hook

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = REPO_ROOT / "scripts"

from common import scan_transcript_header
from deploy_plugin import deploy
from ledger import Ledger


def test_single_pretooluse_hook():
    hooks = json.loads((REPO_ROOT / "hooks.json").read_text())
    groups = [entry for group in hooks.values() for entry in group["PreToolUse"]]
    assert groups == [{
        "matcher": (
            "write_file|edit_file|write_to_file|replace_file_content|multi_replace_file_content|run_command|"
            "mcp_agy-fast_fast_apply_edits|mcp_agy-fast_fast_run_checks|call_mcp_tool"
        ),
        "hooks": [{"type": "command", "command": "/usr/bin/env python3 ./scripts/enforce-delegation.py", "timeout": 20}],
    }]


def test_allowed_calls_do_not_open_transcript_or_ledger(tmp_path, monkeypatch):
    transcript = tmp_path / "transcript.jsonl"
    transcript.write_text('{"type":"USER_INPUT","step_index":12}\n')
    monkeypatch.setenv("AGY_APP_DATA_DIR", str(tmp_path))
    original_open = builtins.open
    opened = []

    def track_open(path, *args, **kwargs):
        if path == str(transcript):
            opened.append(path)
        return original_open(path, *args, **kwargs)

    def unexpected_connection(*args, **kwargs):
        pytest.fail("An allowed hook call opened SQLite")

    monkeypatch.setattr(builtins, "open", track_open)
    monkeypatch.setattr(sqlite3, "connect", unexpected_connection)
    for name, args in [
        ("run_command", {"CommandLine": "git status"}),
        ("edit_file", {"Path": "tests/test_example.py", "Edits": [{"Replacement": "assert result == 1"}]}),
        ("mcp_agy-fast_fast_run_checks", {"commands": ["git diff"]}),
    ]:
        assert run_hook({
            "transcriptPath": str(transcript),
            "toolCall": {"name": name, "args": args},
        }) == {"decision": "allow"}
    assert opened == []
    assert not (tmp_path / "attention_guard.db").exists()


def test_allow_latency_on_3_2_mb_transcript(tmp_path, monkeypatch):
    monkeypatch.setenv("AGY_APP_DATA_DIR", str(tmp_path))
    transcript = tmp_path / "transcript.jsonl"
    transcript.write_text('{"type":"USER_INPUT","step_index":1}\n' + ('{"content":"' + "x" * 3185 + '"}\n') * 1000)
    raw = json.dumps({
        "transcriptPath": str(transcript),
        "toolCall": {"name": "run_command", "args": {"CommandLine": "git status"}},
    })

    assert transcript.stat().st_size >= 3_200_000
    in_process = []
    subprocess_times = []
    # CPU time isolates hook work from scheduler stalls and includes child startup and imports.
    for _ in range(5):
        stdout = io.StringIO()
        start = time.process_time()
        enforce_mod.main(stdin=io.StringIO(raw), stdout=stdout)
        in_process.append(time.process_time() - start)
        assert json.loads(stdout.getvalue()) == {"decision": "allow"}

        before = resource.getrusage(resource.RUSAGE_CHILDREN)
        result = subprocess.run([sys.executable, str(SCRIPTS_DIR / "enforce-delegation.py")],
                                input=raw, capture_output=True, text=True, check=True)
        after = resource.getrusage(resource.RUSAGE_CHILDREN)
        subprocess_times.append((after.ru_utime - before.ru_utime) + (after.ru_stime - before.ru_stime))
        assert json.loads(result.stdout) == {"decision": "allow"}

    assert sorted(in_process)[2] < 0.005, in_process
    assert sorted(subprocess_times)[2] < 0.100, subprocess_times


def test_denials_are_attributed_to_effective_tool_and_turn(tmp_path, monkeypatch):
    monkeypatch.setenv("AGY_APP_DATA_DIR", str(tmp_path))
    transcript = tmp_path / "transcript.jsonl"
    transcript.write_text('{"type":"USER_INPUT","step_index":12}\n')
    result = run_hook({
        "conversationId": "conversation",
        "transcriptPath": str(transcript),
        "stepIdx": 23,
        "toolCall": {"name": "call_mcp_tool", "args": {
            "ServerName": "agy-fast", "ToolName": "run_checks",
            "Arguments": json.dumps({"commands": [{"command": "git reset --hard"}]}),
        }},
    })
    assert result["decision"] == "deny"
    with sqlite3.connect(tmp_path / "attention_guard.db") as conn:
        [(event_id, event_type, payload)] = conn.execute("SELECT event_id, type, payload FROM events")
    assert event_id.startswith("conversation_12_PreToolUse_23_")
    assert event_type == "PRIMARY_TOOL_DENIED"
    assert json.loads(payload) == {
        "tool": "mcp_agy-fast_fast_run_checks", "is_sub": False, "reason": result["reason"],
    }


def test_scan_transcript_header_is_bounded_and_returns_only_turn_metadata(tmp_path):
    transcript = tmp_path / "transcript.jsonl"
    transcript.write_text(
        '{"type":"USER_INPUT","step_index":7}\n'
        '{"type":"PLANNER_RESPONSE","step_index":99,"content":"' + ("x" * 70000) + '"}\n'
        '{"type":"USER_INPUT","step_index":12}\n',
        encoding="utf-8",
    )
    assert scan_transcript_header(transcript, max_lines=2) == {"turn_id": 7, "lines_scanned": 2}
    assert scan_transcript_header(transcript) == {"turn_id": 12, "lines_scanned": 3}


def test_diagnostics_empty_and_legacy_denials(tmp_path, monkeypatch):
    monkeypatch.setenv("AGY_APP_DATA_DIR", str(tmp_path))

    def diagnostics(*args):
        result = subprocess.run([sys.executable, str(SCRIPTS_DIR / "diagnostics.py"), *args, "--json"],
                                capture_output=True, text=True, check=True)
        return json.loads(result.stdout)

    assert diagnostics("conv") == {}
    assert diagnostics("--metrics") == {
        "PRIMARY_TOOL_DENIED": 0, "primary_denials": 0, "subagent_denials": 0, "denials_by_tool": {},
    }
    path = tmp_path / "attention_guard.db"
    with sqlite3.connect(path) as conn:
        conn.executescript("""
            CREATE TABLE tokens (token_id TEXT PRIMARY KEY, claimed INTEGER, created_at REAL);
            CREATE TABLE events (event_id TEXT PRIMARY KEY, type TEXT, payload TEXT, created_at REAL);
            PRAGMA user_version = 2;
        """)
        conn.execute("INSERT INTO tokens VALUES (?, ?, ?)", ("legacy", 1, time.time()))
    db = Ledger(str(path))
    db.insert_event("conv", "12", "PreToolUse", "23", "enforce", "PRIMARY_TOOL_DENIED",
                    json.dumps({"tool": "write_file", "is_sub": True}))
    with db._get_connection() as conn:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 3
        assert conn.execute("SELECT token_id FROM tokens").fetchone()[0] == "legacy"
    assert diagnostics("--metrics") == {
        "PRIMARY_TOOL_DENIED": 1, "primary_denials": 0, "subagent_denials": 1,
        "denials_by_tool": {"write_file": 1},
    }
    assert diagnostics("conv")["denied_actions"] == 1


def test_deploy_prunes_retired_directories_and_stale_files(tmp_path):
    for name in (
        "scripts/inject-rules.py", "scripts/context_boundary.py", "schemas/stale.json",
        "skills/old/SKILL.md", "templates/EXECUTOR.md", "rules/old.md",
    ):
        stale = tmp_path / name
        stale.parent.mkdir(parents=True, exist_ok=True)
        stale.write_text("stale")
    assert deploy(str(REPO_ROOT), str(tmp_path))
    for name in ("scripts/inject-rules.py", "scripts/context_boundary.py", "schemas",
                 "skills", "templates", "rules/old.md"):
        assert not (tmp_path / name).exists(), name
    assert (tmp_path / "scripts/enforce-delegation.py").is_file()


def test_observation_mode_allowed_denial_candidate_is_stateless(tmp_path, monkeypatch):
    monkeypatch.setenv("AGY_APP_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("AGY_ATTENTION_GUARD_OBSERVATION_MODE", "1")

    def unexpected_open(*args, **kwargs):
        pytest.fail("Observation mode opened the transcript or ledger")

    monkeypatch.setattr(builtins, "open", unexpected_open)
    monkeypatch.setattr(sqlite3, "connect", unexpected_open)
    assert run_hook({
        "transcriptPath": str(tmp_path / "transcript.jsonl"),
        "toolCall": {"name": "run_command", "args": {"CommandLine": "git reset --hard"}},
    }) == {"decision": "allow"}
    assert not (tmp_path / "attention_guard.db").exists()
