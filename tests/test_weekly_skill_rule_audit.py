import json
import os
import sqlite3
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = REPO_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import weekly_skill_rule_audit as audit
from weekly_skill_rule_audit import _check_skill_links, run_weekly_audit


def _make_healthy_tree(tmp_path: Path):
    cfg = tmp_path / "config"
    rules = cfg / "rules"
    skills = cfg / "skills"
    plugins = cfg / "plugins"
    brain = tmp_path / "brain"
    rules.mkdir(parents=True)
    skills.mkdir(parents=True)
    plugins.mkdir(parents=True)
    brain.mkdir(parents=True)

    (rules / "core.md").write_text("---\ntrigger: always_on\n---\n# Core rule\nAlways concise.\n", encoding="utf-8")
    (rules / "lazy.md").write_text("---\ntrigger: model_decision\ndescription: When reviewing foo.\n---\n# Lazy\n", encoding="utf-8")

    s1 = skills / "alpha-tool"
    (s1 / "references").mkdir(parents=True)
    (s1 / "references" / "guide.md").write_text("# Guide\n", encoding="utf-8")
    (s1 / "SKILL.md").write_text(
        "---\nname: alpha-tool\ndescription: Run alpha tool.\n---\nSee [guide](references/guide.md).\n",
        encoding="utf-8",
    )

    s2 = skills / "beta-idle"
    s2.mkdir(parents=True)
    (s2 / "SKILL.md").write_text(
        "---\nname: beta-idle\ndescription: Unused idle skill.\n---\nRun beta.\n",
        encoding="utf-8",
    )

    p1 = plugins / "sample-plugin"
    (p1 / "rules").mkdir(parents=True)
    (p1 / "skills" / "p-skill").mkdir(parents=True)
    (p1 / "plugin.json").write_text('{"name":"sample-plugin","description":"Sample plugin"}', encoding="utf-8")
    (p1 / "rules" / "sample.md").write_text(
        "---\ntrigger: model_decision\ndescription: Consult skill `p-skill`.\n---\nConsult skill `p-skill`.\n",
        encoding="utf-8",
    )
    (p1 / "skills" / "p-skill" / "SKILL.md").write_text(
        "---\nname: p-skill\ndescription: Plugin skill.\n---\nBody.\n",
        encoding="utf-8",
    )

    # Recent transcript using alpha-tool cleanly
    t_dir = brain / "conv-recent" / ".system_generated" / "logs"
    t_dir.mkdir(parents=True)
    (t_dir / "transcript.jsonl").write_text(
        json.dumps({"tool_calls": [{"name": "read_file", "args": {"Path": str(s1 / "SKILL.md")}}]}) + "\n",
        encoding="utf-8",
    )

    # SQLite DB with 1 recent denial and 1 old denial
    db = tmp_path / "attention_guard.db"
    now = time.time()
    with sqlite3.connect(db) as conn:
        conn.execute("CREATE TABLE events (event_id TEXT PRIMARY KEY, type TEXT, payload TEXT, created_at REAL)")
        conn.execute(
            "INSERT INTO events VALUES (?, ?, ?, ?)",
            ("ev-1", "PRIMARY_TOOL_DENIED", json.dumps({"tool": "run_command", "reason": "kubectl qa2"}), now - 60),
        )
        conn.execute(
            "INSERT INTO events VALUES (?, ?, ?, ?)",
            ("ev-old", "PRIMARY_TOOL_DENIED", json.dumps({"tool": "write_file", "reason": "old"}), now - 20 * 86400),
        )
        conn.commit()

    return cfg, brain, db


def test_healthy_audit_reports_clean_budget_usage_and_denials(tmp_path):
    cfg, brain, db = _make_healthy_tree(tmp_path)
    report = audit.run_weekly_audit(config_root=cfg, brain_root=brain, db_path=db, days=7, always_on_budget=8000, min_repeat=2)

    assert report["valid"] is True
    assert report["errors"] == []
    assert report["rules"]["always_on_count"] == 1
    assert report["rules"]["always_on_injected_chars"] == len("# Core rule\nAlways concise.")
    assert report["rules"]["model_decision_count"] == 2
    assert report["skills"]["skill_usage"]["alpha-tool"] == 1
    assert "beta-idle" in report["skills"]["unused_skills"]
    assert "alpha-tool" not in report["skills"]["unused_skills"]
    assert report["denials_7d"]["total"] == 1
    assert report["denials_7d"]["by_tool"] == {"run_command": 1}
    assert report["repeated_cli_errors"] == []


def test_broken_links_bad_trigger_budget_and_repeated_cli_errors(tmp_path):
    cfg, brain, db = _make_healthy_tree(tmp_path)
    # 1. Invalid rule trigger
    (cfg / "rules" / "bad.md").write_text("---\ntrigger: alwaysOn\ndescription: Bad trigger.\n---\n# Bad\n", encoding="utf-8")
    # 2. Broken skill reference
    (cfg / "skills" / "alpha-tool" / "SKILL.md").write_text(
        "---\nname: alpha-tool\ndescription: Broken ref.\n---\nSee [missing](references/missing.md) and ~/.gemini/config/skills/alpha-tool/scripts/nope.py.\n",
        encoding="utf-8",
    )
    # 3. Transcript friction: 2 identical recent errors + 1 unique recent + 2 old expired errors
    t_recent = brain / "conv-2" / ".system_generated" / "logs" / "transcript.jsonl"
    t_recent.parent.mkdir(parents=True)
    t_recent.write_text(
        json.dumps({"content": "usage: cli\nerror: unrecognized arguments: --stale-flag\n"}) + "\n"
        + json.dumps({"content": "error: unrecognized arguments: --stale-flag\n"}) + "\n"
        + json.dumps({"content": "error: no such option: --one-off\n"}) + "\n",
        encoding="utf-8",
    )
    t_old = brain / "conv-old" / ".system_generated" / "logs" / "transcript.jsonl"
    t_old.parent.mkdir(parents=True)
    t_old.write_text(
        json.dumps({"content": "error: unknown flag: --expired\nerror: unknown flag: --expired\n"}) + "\n",
        encoding="utf-8",
    )
    old_ts = time.time() - 10 * 86400
    os.utime(t_old, (old_ts, old_ts))

    # Small budget forces overflow failure too
    report = audit.run_weekly_audit(config_root=cfg, brain_root=brain, db_path=db, days=7, always_on_budget=5, min_repeat=2)
    assert report["valid"] is False
    joined_errs = "\n".join(report["errors"])
    assert "Invalid rule trigger" in joined_errs
    assert "missing" in joined_errs
    assert "budget exceeded" in joined_errs
    assert len(report["repeated_cli_errors"]) == 1
    assert report["repeated_cli_errors"][0]["pattern"] == "unrecognized arguments: --stale-flag"
    assert report["repeated_cli_errors"][0]["count"] == 2


def test_cli_json_exit_codes_and_missing_optional_paths(tmp_path):
    cfg, brain, db = _make_healthy_tree(tmp_path)
    missing_brain = tmp_path / "no-brain"
    missing_db = tmp_path / "no-db.sqlite"

    proc_ok = subprocess.run(
        [
            sys.executable,
            str(SCRIPTS_DIR / "weekly_skill_rule_audit.py"),
            "--config-root", str(cfg),
            "--brain-root", str(missing_brain),
            "--db-path", str(missing_db),
            "--json",
        ],
        capture_output=True,
        text=True,
    )
    assert proc_ok.returncode == 0
    data_ok = json.loads(proc_ok.stdout)
    assert data_ok["valid"] is True
    assert data_ok["denials_7d"]["total"] == 0

    (cfg / "rules" / "bad.md").write_text("---\ntrigger: model_decision\n---\nNo desc\n", encoding="utf-8")
    proc_bad = subprocess.run(
        [
            sys.executable,
            str(SCRIPTS_DIR / "weekly_skill_rule_audit.py"),
            "--config-root", str(cfg),
            "--brain-root", str(missing_brain),
            "--db-path", str(missing_db),
            "--json",
        ],
        capture_output=True,
        text=True,
    )
    assert proc_bad.returncode == 1
    assert json.loads(proc_bad.stdout)["valid"] is False


def _write_minimal_config(cfg: Path) -> None:
    rules_dir = cfg / "rules"
    rules_dir.mkdir(parents=True)
    (rules_dir / "rtk.md").write_text("---\ntrigger: always_on\n---\n# RTK\n", encoding="utf-8")


def _create_denials_db(db_path: Path, now_ts: float) -> None:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(db_path) as conn:
        conn.execute(
            "CREATE TABLE events (event_id TEXT, type TEXT, payload TEXT, created_at REAL)"
        )
        conn.execute(
            "INSERT INTO events VALUES (?, ?, ?, ?)",
            (
                "ev-1",
                "PRIMARY_TOOL_DENIED",
                json.dumps({"tool": "run_command", "is_sub": False, "reason": "blocked"}),
                now_ts - 3600,
            ),
        )
        conn.commit()


def test_default_db_path_uses_agy_app_data_dir(tmp_path, monkeypatch):
    cfg = tmp_path / "config"
    brain = tmp_path / "brain"
    app_data = tmp_path / "antigravity"
    _write_minimal_config(cfg)
    brain.mkdir()
    _create_denials_db(app_data / "attention_guard.db", time.time())

    monkeypatch.setenv("AGY_APP_DATA_DIR", str(app_data))
    report = run_weekly_audit(config_root=cfg, brain_root=brain, db_path=None, days=7)

    assert report["denials_7d"]["total"] == 1
    assert report["denials_7d"]["by_tool"] == {"run_command": 1}


def test_check_skill_links_ignores_code_spans_and_ellipsis_but_catches_real_broken(tmp_path):
    cfg = tmp_path / "config"
    skill_dir = cfg / "skills" / "demo"
    skill_dir.mkdir(parents=True)
    (skill_dir / "existing.md").write_text("# OK\n", encoding="utf-8")
    skill_md = skill_dir / "SKILL.md"
    skill_md.write_text(
        "---\n"
        "name: demo\n"
        "description: Demo skill\n"
        "---\n"
        "Valid link: [ok](existing.md)\n"
        "Inline code anchor: `![Figure](...)` and `![Figure](images/...)`\n"
        "```markdown\n"
        "![Fenced](does/not/exist.png)\n"
        "```\n"
        "Real broken link: [broken](missing.md)\n",
        encoding="utf-8",
    )

    errs = _check_skill_links(skill_md, cfg)
    assert any("missing.md" in e for e in errs)
    assert not any("'...'" in e or "images/..." in e or "does/not/exist.png" in e for e in errs)


def test_scan_transcripts_excludes_self_echo_and_stale_entries(tmp_path, monkeypatch):
    cfg = tmp_path / "config"
    brain = tmp_path / "brain"
    app_data = tmp_path / "antigravity"
    _write_minimal_config(cfg)
    monkeypatch.setenv("AGY_APP_DATA_DIR", str(app_data))

    tfile = brain / "conv-1" / ".system_generated" / "logs" / "transcript.jsonl"
    tfile.parent.mkdir(parents=True)

    now = time.time()
    recent_iso = datetime.fromtimestamp(now - 3600, tz=timezone.utc).isoformat()
    stale_iso = datetime.fromtimestamp(now - 30 * 86400, tz=timezone.utc).isoformat()

    entries = [
        # Stale error inside a recently touched long-lived transcript (must be excluded)
        {"created_at": stale_iso, "content": "Error: unknown flag: --stale-flag\n"},
        {"created_at": stale_iso, "content": "Error: unknown flag: --stale-flag\n"},
        # Audit JSON self-echo (must be excluded)
        {
            "created_at": recent_iso,
            "content": json.dumps({"repeated_cli_errors": [{"pattern": "unknown flag: --echo-flag", "count": 3}]}),
        },
        {
            "created_at": recent_iso,
            "content": json.dumps({"repeated_cli_errors": [{"pattern": "unknown flag: --echo-flag", "count": 4}]}),
        },
        # Regex source code echo (must be excluded)
        {"created_at": recent_iso, "content": '_CLI_ERROR_RE = re.compile(r"(unknown flag: --src)")'},
        {"created_at": recent_iso, "content": '_CLI_ERROR_RE = re.compile(r"(unknown flag: --src)")'},
        # Real recent repeated CLI error (must be included)
        {"created_at": recent_iso, "content": "Error: unknown flag: --real-flag\n"},
        {"created_at": recent_iso, "content": "Error: unknown flag: --real-flag\n"},
    ]
    tfile.write_text("\n".join(json.dumps(e) for e in entries) + "\n", encoding="utf-8")

    report = run_weekly_audit(config_root=cfg, brain_root=brain, days=7, min_repeat=2)
    patterns = {item["pattern"]: item["count"] for item in report["repeated_cli_errors"]}

    assert patterns == {"unknown flag: --real-flag": 2}


def test_audit_honors_plugin_manifest_skills_paths(tmp_path, monkeypatch):
    cfg = tmp_path / "config"
    brain = tmp_path / "brain"
    app_data = tmp_path / "antigravity"
    _write_minimal_config(cfg)
    brain.mkdir()
    monkeypatch.setenv("AGY_APP_DATA_DIR", str(app_data))

    pdir = cfg / "plugins" / "custom-plugin"
    (pdir / "antigravity" / "skills" / "nested-skill").mkdir(parents=True)
    (pdir / "plugin.json").write_text(
        json.dumps({"name": "custom-plugin", "skills": ["./antigravity/skills"]}),
        encoding="utf-8",
    )
    (pdir / "antigravity" / "skills" / "nested-skill" / "SKILL.md").write_text(
        "---\nname: nested-skill\ndescription: Custom manifest path\n---\nBroken: [missing](nope.md)\n",
        encoding="utf-8",
    )

    report = run_weekly_audit(config_root=cfg, brain_root=brain, days=7)
    assert report["skills"]["total_skills"] == 1
    assert "nested-skill" in report["skills"]["unused_skills"]
    assert any("nope.md" in err for err in report["errors"])


def test_scan_transcripts_excludes_prior_audit_conversations_and_planner_prose(tmp_path, monkeypatch):
    cfg = tmp_path / "config"
    brain = tmp_path / "brain"
    app_data = tmp_path / "antigravity"
    _write_minimal_config(cfg)
    monkeypatch.setenv("AGY_APP_DATA_DIR", str(app_data))

    now = time.time()
    recent_iso = datetime.fromtimestamp(now - 1800, tz=timezone.utc).isoformat()

    # 1. Prior weekly audit conversation echoing old errors in shell summaries
    audit_log = brain / "audit-conv" / ".system_generated" / "logs" / "transcript.jsonl"
    audit_log.parent.mkdir(parents=True)
    audit_entries = [
        {"created_at": recent_iso, "type": "USER_INPUT", "content": "Run Weekly Skills & Rules Health Audit via weekly_skill_rule_audit.py"},
        {"created_at": recent_iso, "type": "GENERIC", "content": "PATTERN: unknown flag: --echoed-only\nPATTERN: unknown flag: --echoed-only\n"},
    ]
    audit_log.write_text("\n".join(json.dumps(e) for e in audit_entries) + "\n", encoding="utf-8")

    # 2. Normal conversation with PLANNER_RESPONSE prose vs real GENERIC tool output
    normal_log = brain / "work-conv" / ".system_generated" / "logs" / "transcript.jsonl"
    normal_log.parent.mkdir(parents=True)
    normal_entries = [
        {"created_at": recent_iso, "type": "PLANNER_RESPONSE", "content": "Fixed crash `unrecognized arguments: --prose-only` in doc."},
        {"created_at": recent_iso, "type": "PLANNER_RESPONSE", "content": "Verified `unrecognized arguments: --prose-only` is resolved."},
        {"created_at": recent_iso, "type": "GENERIC", "content": "Error: unknown flag: --real-v2\n"},
        {"created_at": recent_iso, "type": "GENERIC", "content": "Error: unknown flag: --real-v2\n"},
    ]
    normal_log.write_text("\n".join(json.dumps(e) for e in normal_entries) + "\n", encoding="utf-8")

    report = run_weekly_audit(config_root=cfg, brain_root=brain, days=7, min_repeat=2)
    patterns = {item["pattern"]: item["count"] for item in report["repeated_cli_errors"]}
    assert patterns == {"unknown flag: --real-v2": 2}


def test_scan_transcripts_excludes_json_audit_read_file_user_input_and_dedupes_per_step(tmp_path, monkeypatch):
    cfg, brain, db = _make_healthy_tree(tmp_path)
    monkeypatch.setenv("AGY_APP_DATA_DIR", str(tmp_path / "empty-app-data"))

    now = time.time()
    recent_iso = datetime.fromtimestamp(now - 900, tz=timezone.utc).isoformat()
    tfile = brain / "conv-noise" / ".system_generated" / "logs" / "transcript.jsonl"
    tfile.parent.mkdir(parents=True)

    entries = [
        # 1. USER_INPUT <CONTEXT_SUMMARY> echoing historical patterns (must be excluded)
        {
            "created_at": recent_iso,
            "type": "USER_INPUT",
            "content": "<CONTEXT_SUMMARY>\nunknown flag: --summary-echo\nunknown flag: --summary-echo\n</CONTEXT_SUMMARY>",
        },
        # 2. PLANNER_RESPONSE running weekly_skill_rule_audit.py --json alongside update_focus -> GENERIC must be skipped
        {
            "created_at": recent_iso,
            "type": "PLANNER_RESPONSE",
            "tool_calls": [
                {"name": "update_focus", "args": {"focus": "Auditing rules"}},
                {"name": "run_command", "args": {"CommandLine": "python3 scripts/weekly_skill_rule_audit.py --days 7 --json"}},
            ],
        },
        {
            "created_at": recent_iso,
            "type": "GENERIC",
            "status": "DONE",
            "content": "Error: unknown flag: --json-audit-echo\nError: unknown flag: --json-audit-echo\n",
        },
        # 3. PLANNER_RESPONSE running transcript inspection -> GENERIC must be skipped
        {
            "created_at": recent_iso,
            "type": "PLANNER_RESPONSE",
            "tool_calls": [
                {"name": "run_command", "args": {"CommandLine": "python3 -c \"open('.system_generated/logs/transcript_full.jsonl')\""}},
            ],
        },
        {
            "created_at": recent_iso,
            "type": "GENERIC",
            "status": "DONE",
            "content": "unrecognized arguments: --transcript-inspect\nunrecognized arguments: --transcript-inspect\n",
        },
        # 4. Reset skip flag on USER_INPUT, then test read_file GENERIC output (Showing lines ...) -> skipped
        {"created_at": recent_iso, "type": "USER_INPUT", "content": "Next request"},
        {
            "created_at": recent_iso,
            "type": "GENERIC",
            "status": "DONE",
            "content": (
                "Created At: 2026-11-28T10:00:00+07:00\n"
                "Showing lines 1-20 of 20\n"
                "1: unrecognized arguments: --from-read-file\n"
                "2: unrecognized arguments: --from-read-file\n"
            ),
        },
        # 5. RUNNING intermediate status -> skipped
        {
            "created_at": recent_iso,
            "type": "GENERIC",
            "status": "RUNNING",
            "content": "Error: unknown flag: --running\nError: unknown flag: --running\n",
        },
        # 6. Single Cobra GENERIC step echoing same error twice -> deduped to count=1 (< min_repeat=2, excluded)
        {
            "created_at": recent_iso,
            "type": "GENERIC",
            "status": "DONE",
            "content": (
                "Error: unknown flag: --one-off-cobra\r\n"
                "The command is terminated due to an error: unknown flag: --one-off-cobra\r\n"
            ),
        },
        # 7. Real failing command across two separate GENERIC entries, each printing error twice -> exact count=2
        {
            "created_at": recent_iso,
            "type": "PLANNER_RESPONSE",
            "tool_calls": [{"name": "run_command", "args": {"CommandLine": "golangci-lint run --twice-real"}}],
        },
        {
            "created_at": recent_iso,
            "type": "GENERIC",
            "status": "DONE",
            "content": (
                "Error: unknown flag: --twice-real\r\n"
                "The command is terminated due to an error: unknown flag: --twice-real\r\n"
            ),
        },
        {
            "created_at": recent_iso,
            "type": "GENERIC",
            "status": "DONE",
            "content": (
                "Error: unknown flag: --twice-real\r\n"
                "The command is terminated due to an error: unknown flag: --twice-real\r\n"
            ),
        },
    ]
    tfile.write_text("\n".join(json.dumps(e) for e in entries) + "\n", encoding="utf-8")

    report = run_weekly_audit(config_root=cfg, brain_root=brain, db_path=db, days=7, min_repeat=2)
    patterns = {item["pattern"]: item["count"] for item in report["repeated_cli_errors"]}
    assert patterns == {"unknown flag: --twice-real": 2}


def _write_skill(root, name, body="Instructions."):
    directory = root / name
    directory.mkdir(parents=True)
    path = directory / "SKILL.md"
    path.write_text(f"---\nname: {name}\ndescription: Test skill\n---\n\n{body}\n", encoding="utf-8")
    return path


def test_extra_skills_limit_precedence_and_warnings(tmp_path):
    cfg, extra = tmp_path / "config", tmp_path / "extra"
    _write_minimal_config(cfg)
    _write_skill(cfg / "skills", "shadowed")
    _write_skill(extra, "shadowed", "[bad](missing.md)")
    _write_skill(extra, "at-limit", "é" * 12000)
    _write_skill(extra, "oversized", "é" * 12001)
    report = run_weekly_audit(config_root=cfg, brain_root=tmp_path / "brain", extra_skills_dirs=[extra])
    assert report["valid"] is True
    assert report["skills"]["total_skills"] == 3
    assert len(report["warnings"]) == 1
    assert "oversized" in report["warnings"][0] and "24000" in report["warnings"][0]

    _write_skill(cfg / "skills", "too-long", "é" * 12001)
    report = run_weekly_audit(config_root=cfg, brain_root=tmp_path / "brain")
    assert report["valid"] is False
    assert report["warnings"] == []
    assert any("too-long" in error and "24000" in error for error in report["errors"])


def test_extra_skills_cli_and_default_budget(tmp_path):
    cfg, extra = tmp_path / "config", tmp_path / "extra"
    _write_minimal_config(cfg)
    (cfg / "rules" / "rtk.md").write_text("---\ntrigger: always_on\n---\n" + "x" * 15999)
    _write_skill(extra, "oversized", "x" * 24001)
    result = subprocess.run(
        [sys.executable, str(SCRIPTS_DIR / "weekly_skill_rule_audit.py"), "--config-root", str(cfg),
         "--brain-root", str(tmp_path / "brain"), "--db-path", str(tmp_path / "missing.db"),
         "--extra-skills-dir", str(extra)],
        capture_output=True, text=True, check=True,
    )
    assert "warnings=1" in result.stdout


def test_script_backed_skill_execution_tracking(tmp_path):
    cfg, brain = tmp_path / "config", tmp_path / "brain"
    _write_minimal_config(cfg)
    read_calls = []
    for name in ("used", "read-only", "unread", "metadata-only"):
        skill = _write_skill(cfg / "skills", name)
        scripts = skill.parent / "scripts"
        scripts.mkdir()
        (scripts / "__pycache__").mkdir()
        (scripts / "cache.pyc").touch()
        (scripts / "__init__.py").touch()
        if name != "metadata-only":
            (scripts / "tool.py").touch()
        if name != "unread":
            read_calls.append({"name": "read_file", "args": {"Path": str(skill)}})

    transcript = brain / "conv" / ".system_generated" / "logs" / "transcript.jsonl"
    transcript.parent.mkdir(parents=True)
    commands = [
        {"name": "default_api:run_command", "args": {"CommandLine": "python3 /skills/used/scripts/tool.py"}},
        {"name": "mcp_agy-fast_fast_run_checks", "args": {"commands": [
            {"command": "python3 used/scripts/tool.py"}, "pytest read-only/scripts/test_tool.py",
            "python3 weekly_skill_rule_audit.py --json read-only/scripts/tool.py",
        ]}},
        {"name": "default_api:call_mcp_tool", "args": {
            "ServerName": "agy-fast", "ToolName": "run_checks",
            "Arguments": json.dumps({"commands": ["python3 used/scripts/tool.py",
                "python3 mutation_runner.py --target-file read-only/scripts/tool.py"]}),
        }},
    ]
    steps = [
        {"type": "PLANNER_RESPONSE", "tool_calls": read_calls + commands},
        {"type": "PLANNER_RESPONSE", "tool_calls": [
            {"name": "run_command", "args": {"CommandLine":
                "python3 weekly_skill_rule_audit.py --json read-only/scripts/tool.py"}},
        ]},
        {"type": "USER_INPUT", "tool_calls": [
            {"name": "run_command", "args": {"CommandLine": "python3 read-only/scripts/tool.py"}},
        ]},
    ]
    transcript.write_text("".join(json.dumps(step) + "\n" for step in steps))
    report = run_weekly_audit(config_root=cfg, brain_root=brain, db_path=tmp_path / "missing.db")
    assert report["skills"]["script_backed_skills"] == ["read-only", "unread", "used"]
    assert report["skills"]["script_skill_executions"] == {"used": 3}
    assert report["skills"]["read_without_execution_skills"] == ["read-only"]


def test_disabled_plugins_excluded_and_marketplace_plugin_size_warns(tmp_path):
    cfg, brain = tmp_path / "config", tmp_path / "brain"
    _write_minimal_config(cfg)
    brain.mkdir()

    # Disabled plugin with heavy always_on rule and skill -> must be excluded from rules & skills
    disabled = cfg / "plugins" / "disabled-plugin"
    (disabled / "rules").mkdir(parents=True)
    (disabled / "rules" / "AGENTS.md").write_text("# Disabled\n" + "z" * 5000, encoding="utf-8")
    _write_skill(disabled / "skills", "disabled-skill", "x" * 25000)
    (disabled / "plugin.json").write_text(json.dumps({"name": "disabled-plugin", "description": "Off"}), encoding="utf-8")

    # Marketplace-installed plugin with oversized SKILL.md -> warning only, audit remains valid
    market = cfg / "plugins" / "market-docs"
    _write_skill(market / "skills", "market-docs", "m" * 25000)
    (market / "plugin.json").write_text(json.dumps({"name": "market-docs", "description": "Official"}), encoding="utf-8")

    # Local plugin (not marketplace) with normal skill -> valid
    local = cfg / "plugins" / "local-plugin"
    _write_skill(local / "skills", "local-skill", "Short body.")
    (local / "plugin.json").write_text(json.dumps({"name": "local-plugin", "description": "Local"}), encoding="utf-8")

    (cfg / "config.json").write_text(
        json.dumps(
            {
                "plugins": {
                    "disabled-plugin": {"enabled": False},
                    "market-docs": {
                        "installedFrom": {
                            "id": "antigravity-plugins-official/plugin/market-docs",
                            "marketplace": "antigravity-plugins-official",
                            "version": "0.0.1",
                        }
                    },
                    "local-plugin": {"enabled": True},
                }
            }
        ),
        encoding="utf-8",
    )

    report = run_weekly_audit(config_root=cfg, brain_root=brain, db_path=tmp_path / "missing.db")
    assert report["valid"] is True
    assert report["errors"] == []
    assert report["rules"]["always_on_count"] == 1
    assert report["rules"]["always_on_injected_chars"] == len("# RTK")
    assert report["skills"]["plugins_audited"] == 2
    assert report["skills"]["total_skills"] == 2
    assert "disabled-skill" not in report["skills"]["unused_skills"]
    assert len(report["warnings"]) == 1
    assert "market-docs" in report["warnings"][0] and "24000" in report["warnings"][0]

    # Local (non-marketplace) oversized plugin skill must still be a hard error
    (local / "skills" / "local-skill" / "SKILL.md").write_text(
        "---\nname: local-skill\ndescription: Local oversized\n---\n\n" + "l" * 25000 + "\n",
        encoding="utf-8",
    )
    report_local_err = run_weekly_audit(config_root=cfg, brain_root=brain, db_path=tmp_path / "missing.db")
    assert report_local_err["valid"] is False
    assert any("local-skill" in err and "24000" in err for err in report_local_err["errors"])


def test_extra_skills_dirs_override_global_skill_precedence(tmp_path):
    cfg, brain = tmp_path / "config", tmp_path / "brain"
    _write_minimal_config(cfg)
    brain.mkdir()
    _write_skill(cfg / "skills", "dup-skill", "Short global body.")

    ws_skills = tmp_path / "workspace" / ".agents" / "skills"
    _write_skill(ws_skills, "dup-skill", "w" * 25000)

    report = run_weekly_audit(
        config_root=cfg,
        brain_root=brain,
        db_path=tmp_path / "missing.db",
        extra_skills_dirs=[ws_skills],
    )
    assert report["valid"] is False
    assert any("dup-skill" in err and "24000" in err for err in report["errors"])


def test_per_model_skill_usage_and_cli_error_attribution(tmp_path):
    cfg, brain = tmp_path / "config", tmp_path / "brain"
    _write_minimal_config(cfg)
    alpha = _write_skill(cfg / "skills", "alpha-tool", "Alpha body.")

    t_dir = brain / "conv-models" / ".system_generated" / "logs"
    t_dir.mkdir(parents=True)
    steps = [
        {"type": "USER_INPUT", "content": "Run alpha"},
        {
            "type": "PLANNER_RESPONSE",
            "step_index": 1,
            "model": "gemini-4-carbon-high",
            "tool_calls": [{"name": "read_file", "args": {"Path": str(alpha)}}],
        },
        {
            "type": "PLANNER_RESPONSE",
            "step_index": 1,
            "model": "gemini-4-carbon-high",
            "tool_calls": [{"name": "read_file", "args": {"Path": str(alpha)}}],
        },
        {
            "type": "PLANNER_RESPONSE",
            "step_index": 2,
            "model": "gemini-4-carbon-high",
            "tool_calls": [{"name": "run_command", "args": {"CommandLine": "python3 mutation_guard.py"}}],
        },
        {"type": "GENERIC", "content": "python3: can't open file 'mutation_guard.py': [Errno 2] No such file or directory"},
        {
            "type": "PLANNER_RESPONSE",
            "step_index": 3,
            "model": "gemini-4-carbon-high",
            "tool_calls": [{"name": "run_command", "args": {"CommandLine": "python3 mutation_guard.py"}}],
        },
        {"type": "GENERIC", "content": "python3: can't open file 'mutation_guard.py': [Errno 2] No such file or directory"},
    ]
    (t_dir / "transcript.jsonl").write_text(
        "".join(json.dumps(s) + "\n" for s in steps),
        encoding="utf-8",
    )
    (t_dir / "transcript_full.jsonl").write_text(
        "".join(json.dumps(s) + "\n" for s in steps),
        encoding="utf-8",
    )

    report = run_weekly_audit(config_root=cfg, brain_root=brain, db_path=tmp_path / "missing.db")
    carbon = report["by_model"]["gemini-4-carbon-high"]
    assert carbon["steps"] == 3
    assert carbon["skill_usage"]["alpha-tool"] == 1
    assert any("mutation_guard.py" in pat and cnt == 2 for pat, cnt in carbon["cli_errors"].items())


def test_oversized_skill_reference_file_exceeding_read_file_ceiling_flagged(tmp_path):
    cfg = tmp_path / "config"
    skill_dir = cfg / "skills" / "alpha-tool"
    refs = skill_dir / "references"
    refs.mkdir(parents=True)
    skill_md = skill_dir / "SKILL.md"
    skill_md.write_text(
        "---\nname: alpha-tool\ndescription: Alpha.\n---\nSee [huge](references/huge.md).\n",
        encoding="utf-8",
    )
    (refs / "huge.md").write_text("h" * 47000, encoding="utf-8")

    errs = _check_skill_links(skill_md, cfg)
    assert any("huge.md" in e and "46080" in e for e in errs)

    warnings: list[str] = []
    errs_warn = _check_skill_links(skill_md, cfg, warnings_out=warnings)
    assert errs_warn == []
    assert any("huge.md" in w and "46080" in w for w in warnings)


def test_rule_with_missing_global_or_pack_skill_path_flagged(tmp_path):
    cfg, brain = tmp_path / "config", tmp_path / "brain"
    _write_minimal_config(cfg)
    brain.mkdir()

    (cfg / "rules" / "bad-ref.md").write_text(
        "---\ntrigger: model_decision\ndescription: Broken rule ref.\n---\n"
        "Run `~/.gemini/config/skills/relocated-skill/scripts/tool.py` or "
        "`~/.gemini/config/packs/skills/missing-pack/tool/scripts/run.py`.\n",
        encoding="utf-8",
    )

    report = run_weekly_audit(config_root=cfg, brain_root=brain, db_path=tmp_path / "missing.db")
    assert report["valid"] is False
    joined = "\n".join(report["errors"])
    assert "relocated-skill/scripts/tool.py" in joined
    assert "missing-pack/tool/scripts/run.py" in joined


def test_bin_backed_skill_execution_counted_like_archify(tmp_path):
    cfg, brain = tmp_path / "config", tmp_path / "brain"
    _write_minimal_config(cfg)

    archify_skill = _write_skill(cfg / "skills", "archify-like", "Run bin/archify.mjs.")
    (archify_skill.parent / "scripts").mkdir()
    (archify_skill.parent / "scripts" / "helper.py").write_text("# helper\n", encoding="utf-8")
    (archify_skill.parent / "bin").mkdir()
    (archify_skill.parent / "bin" / "archify.mjs").write_text("// cli\n", encoding="utf-8")

    pure_bin_skill = _write_skill(cfg / "skills", "pure-bin", "Run bin/cli.mjs.")
    (pure_bin_skill.parent / "bin").mkdir()
    (pure_bin_skill.parent / "bin" / "cli.mjs").write_text("// cli\n", encoding="utf-8")

    t_dir = brain / "conv-bin" / ".system_generated" / "logs"
    t_dir.mkdir(parents=True)
    steps = [
        {"type": "USER_INPUT", "content": "Draw diagram"},
        {
            "type": "PLANNER_RESPONSE",
            "step_index": 1,
            "model": "gemini-4-carbon-high",
            "tool_calls": [
                {"name": "read_file", "args": {"Path": str(archify_skill)}},
                {"name": "read_file", "args": {"Path": str(pure_bin_skill)}},
                {
                    "name": "run_command",
                    "args": {
                        "CommandLine": "node ~/.gemini/config/skills/archify-like/bin/archify.mjs finalize architecture candidate.json out.html --json"
                    },
                },
            ],
        },
    ]
    payload_text = "".join(json.dumps(s) + "\n" for s in steps)
    (t_dir / "transcript.jsonl").write_text(payload_text, encoding="utf-8")
    (t_dir / "transcript_full.jsonl").write_text(payload_text, encoding="utf-8")

    report = run_weekly_audit(config_root=cfg, brain_root=brain, db_path=tmp_path / "missing.db")
    assert "archify-like" in report["skills"]["script_backed_skills"]
    assert "pure-bin" in report["skills"]["script_backed_skills"]
    assert report["skills"]["script_skill_executions"] == {"archify-like": 1}
    assert report["skills"]["read_without_execution_skills"] == ["pure-bin"]
    assert report["by_model"]["gemini-4-carbon-high"]["script_skill_executions"] == {"archify-like": 1}


def test_marketplace_plugin_untriggered_skills_warn_while_local_and_structural_errors_fail(tmp_path):
    cfg, brain = tmp_path / "config", tmp_path / "brain"
    _write_minimal_config(cfg)
    brain.mkdir()

    # Marketplace plugin with a rule that only references one of its two skills
    market = cfg / "plugins" / "market-cf"
    (market / "rules").mkdir(parents=True)
    (market / "rules" / "workers.md").write_text(
        "---\ntrigger: model_decision\ndescription: Workers guidance.\n---\nUse `triggered-skill`.\n",
        encoding="utf-8",
    )
    _write_skill(market / "skills", "triggered-skill", "Triggered body.")
    _write_skill(market / "skills", "untriggered-skill", "Untriggered body.")
    (market / "plugin.json").write_text(json.dumps({"name": "market-cf", "description": "Partner plugin"}), encoding="utf-8")

    (cfg / "config.json").write_text(
        json.dumps(
            {
                "plugins": {
                    "market-cf": {
                        "installedFrom": {
                            "id": "antigravity-plugins-partners/plugin/market-cf",
                            "marketplace": "antigravity-plugins-partners",
                            "version": "1.0.0",
                        }
                    }
                }
            }
        ),
        encoding="utf-8",
    )

    report = run_weekly_audit(config_root=cfg, brain_root=brain, db_path=tmp_path / "missing.db")
    assert report["valid"] is True
    assert report["errors"] == []
    assert any("Plugin market-cf: Skill 'untriggered-skill' is not triggered in any rules/*.md" == w for w in report["warnings"])

    # Genuine structural breakage inside a marketplace plugin must still fail as a hard error
    (market / "scripts").mkdir(parents=True)
    broken_py = market / "scripts" / "broken.py"
    broken_py.write_text("def broken(:\n", encoding="utf-8")
    report_broken = run_weekly_audit(config_root=cfg, brain_root=brain, db_path=tmp_path / "missing.db")
    assert report_broken["valid"] is False
    assert any("Python syntax error" in err for err in report_broken["errors"])
    broken_py.unlink()

    # Local (non-marketplace) plugin with an untriggered skill must still fail as a hard error
    local = cfg / "plugins" / "local-own"
    (local / "rules").mkdir(parents=True)
    (local / "rules" / "local.md").write_text(
        "---\ntrigger: model_decision\ndescription: Local rule.\n---\nNo skills named here.\n",
        encoding="utf-8",
    )
    _write_skill(local / "skills", "local-untriggered", "Body.")
    (local / "plugin.json").write_text(json.dumps({"name": "local-own", "description": "Local plugin"}), encoding="utf-8")
    report_local = run_weekly_audit(config_root=cfg, brain_root=brain, db_path=tmp_path / "missing.db")
    assert report_local["valid"] is False
    assert any("Plugin local-own: Skill 'local-untriggered' is not triggered in any rules/*.md" == err for err in report_local["errors"])
