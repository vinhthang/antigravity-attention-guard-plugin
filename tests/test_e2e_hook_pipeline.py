import io
import json
import sqlite3
import sys
import time
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS_DIR))

from ledger import Ledger
import system_audit as system_audit_mod


def test_ecosystem_audit_cli_and_ledger_repair(tmp_path, monkeypatch):
    """Verify system_audit.py audits hooks, agents, plugin surface, and ledger repair."""
    config_dir = tmp_path / "config"
    config_dir.mkdir(parents=True, exist_ok=True)
    plugins_dir = tmp_path / "plugins"
    plugins_dir.mkdir(parents=True, exist_ok=True)

    # 1. Author valid hooks.json in config_dir
    script_dummy = config_dir / "dummy_gate.py"
    script_dummy.write_text("#!/usr/bin/env python3\n", encoding="utf-8")
    script_dummy.chmod(0o755)

    hooks_json = config_dir / "hooks.json"
    hooks_json.write_text(
        json.dumps({
            "test-gate": {
                "PreToolUse": [
                    {
                        "matcher": ".*",
                        "hooks": [{"type": "command", "command": f"/usr/bin/env python3 {script_dummy}"}],
                    }
                ]
            }
        }),
        encoding="utf-8",
    )

    # Test audit_hooks_config
    h_ok, h_errs, h_info = system_audit_mod.audit_hooks_config(hooks_json)
    assert h_ok is True
    assert len(h_errs) == 0
    assert str(script_dummy) in h_info["scripts_verified"]

    # 2. Author a dummy plugin with valid agents and surface
    dummy_plugin = plugins_dir / "test-plugin"
    dummy_plugin.mkdir(parents=True, exist_ok=True)
    (dummy_plugin / "plugin.json").write_text(json.dumps({"name": "test-plugin"}), encoding="utf-8")

    agents_dir = dummy_plugin / "agents"
    agents_dir.mkdir(parents=True, exist_ok=True)
    (agents_dir / "valid-agent.md").write_text(
        "---\n"
        "name: valid-agent\n"
        "description: Valid agent definition\n"
        "tools: [read_file, view_file, write_file, write_to_file]\n"
        "---\n\n# Valid Agent\n",
        encoding="utf-8",
    )
    a_ok, a_errs = system_audit_mod.audit_agents_dir(dummy_plugin)
    assert a_ok is True
    assert len(a_errs) == 0

    # Test agents audit with missing write_file
    (agents_dir / "legacy-agent.md").write_text(
        "---\n"
        "name: legacy-agent\n"
        "description: Legacy agent without write_file\n"
        "tools: [write_to_file]\n"
        "---\n\n# Legacy Agent\n",
        encoding="utf-8",
    )
    a_ok2, a_errs2 = system_audit_mod.audit_agents_dir(dummy_plugin)
    assert a_ok2 is False
    assert any("declares legacy 'write_to_file' but lacks Antigravity 2.0 'write_file'" in e for e in a_errs2)
    (agents_dir / "legacy-agent.md").unlink()  # remove to restore valid state

    # 3. Test SQLite Ledger audit and repair (tokens + events)
    db_file = tmp_path / "audit_test.db"
    ledger = Ledger(db_path=str(db_file))
    now = time.time()

    with sqlite3.connect(db_file) as conn:
        conn.execute("CREATE TABLE IF NOT EXISTS tokens (token_id TEXT PRIMARY KEY, claimed INTEGER, "
                     "claimed_by TEXT, may_delegate INTEGER, remaining_depth INTEGER, parent_conv_id TEXT, created_at REAL)")

    with ledger._get_connection() as conn:
        conn.execute(
            "INSERT INTO tokens (token_id, claimed, claimed_by, may_delegate, remaining_depth, parent_conv_id, created_at) "
            "VALUES ('tok-fresh', 1, 'sub-1', 0, 0, 'parent', ?)",
            (now,),
        )
        conn.execute(
            "INSERT INTO tokens (token_id, claimed, claimed_by, may_delegate, remaining_depth, parent_conv_id, created_at) "
            "VALUES ('tok-stale', 0, NULL, 0, 0, 'parent', ?)",
            (now - 9 * 86400,),
        )
        conn.execute("INSERT INTO events (event_id, type, payload, created_at) VALUES ('ev-1', 'TEST', '{}', ?)", (now,))
        conn.execute("INSERT INTO events (event_id, type, payload, created_at) VALUES ('ev-old', 'TEST', '{}', ?)", (now - 9 * 86400,))

    # Audit without repair
    l_ok, l_errs, l_stats = system_audit_mod.audit_sqlite_ledger(db_file, repair=False)
    assert l_ok is True
    assert l_stats["tokens"]["total"] == 2
    assert l_stats["tokens"]["claimed"] == 1
    assert l_stats["events"]["total"] == 2

    # Audit with repair=True
    l_ok_rep, l_errs_rep, l_stats_rep = system_audit_mod.audit_sqlite_ledger(db_file, repair=True)
    assert l_ok_rep is True
    rep_info = l_stats_rep.get("repair", {})
    assert rep_info.get("tokens_deleted") == 1
    assert rep_info.get("events_deleted") == 1

    # 4. Test audit_ecosystem function and main CLI
    eco_report = system_audit_mod.audit_ecosystem(
        plugins_root=plugins_dir,
        config_root=config_dir,
        db_path=db_file,
        repair_db=False,
    )
    assert eco_report["valid"] is True
    assert "test-plugin" in eco_report["plugins"]
    assert eco_report["ledger"]["valid"] is True

    # Test CLI main with --json
    cli_out = io.StringIO()
    monkeypatch.setattr(sys, "stdout", cli_out)
    exit_code = system_audit_mod.main([
        "--plugins-root", str(plugins_dir),
        "--config-root", str(config_dir),
        "--db-path", str(db_file),
        "--json",
    ])
    assert exit_code == 0
    cli_json = json.loads(cli_out.getvalue())
    assert cli_json["valid"] is True


def test_audit_accepts_unused_and_events_only_ledgers(tmp_path):
    db_file = tmp_path / "attention_guard.db"
    assert system_audit_mod.audit_sqlite_ledger(db_file, repair=True) == (
        True, [], {"db_path": str(db_file), "exists": False, "events": {"total": 0, "counts_by_type": {}}},
    )
    assert not db_file.exists()

    ledger = Ledger(str(db_file))
    ok, errors, stats = system_audit_mod.audit_sqlite_ledger(db_file, repair=True)
    assert ok, errors
    assert stats["events"] == {"total": 0, "counts_by_type": {}, "total_after_repair": 0}
    assert "tokens" not in stats
    with ledger._get_connection() as conn:
        conn.execute("DROP TABLE events")
    ok, errors, _ = system_audit_mod.audit_sqlite_ledger(db_file)
    assert not ok
    assert any("events" in error for error in errors)
