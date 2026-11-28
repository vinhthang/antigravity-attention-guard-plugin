#!/usr/bin/env python3
"""Read-only Weekly Skills & Rules Health Audit CLI (REQ-048)."""

from __future__ import annotations

import argparse
import json
import os
import re
import sqlite3
import sys
import time
from collections import Counter
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from surface_validator import (
    VALID_RULE_TRIGGERS,
    extract_frontmatter,
    is_always_on_rule,
    validate_plugin_surface,
)

_FRONTMATTER_RE = re.compile(r"^---\s*\n(.*?)\n---\s*\n?", re.DOTALL)
_MD_LINK_RE = re.compile(r"\[[^\]]+\]\(([^)#?\s]+)\)")
_FENCED_CODE_RE = re.compile(r"```.*?```", re.DOTALL)
_INLINE_CODE_RE = re.compile(r"`[^`\n]+`")
_GLOBAL_SKILL_REF_RE = re.compile(r"~/.gemini/config/skills/([A-Za-z0-9._/-]+)")
_CLI_ERROR_RE = re.compile(
    r"((?:unrecognized arguments|unknown flag|no such option|command not found|can't open file):?\s*[^\n\"\\`]+)",
    re.IGNORECASE,
)


def _strip_frontmatter(text: str) -> tuple[bool, str]:
    match = _FRONTMATTER_RE.match(text)
    if not match:
        return False, text
    return True, text[match.end() :]


def _audit_rules(config_root: Path, always_on_budget: int) -> tuple[dict[str, Any], list[str]]:
    errors: list[str] = []
    rule_files: list[Path] = []

    global_rules_dir = config_root / "rules"
    if global_rules_dir.is_dir():
        rule_files.extend(sorted(global_rules_dir.glob("*.md")))

    plugins_dir = config_root / "plugins"
    if plugins_dir.is_dir():
        for pdir in sorted(plugins_dir.iterdir()):
            if (pdir / "rules").is_dir():
                rule_files.extend(sorted((pdir / "rules").glob("*.md")))

    always_on_count = 0
    always_on_injected_chars = 0
    model_decision_count = 0
    other_lazy_count = 0

    for rf in rule_files:
        text = rf.read_text(encoding="utf-8", errors="replace")
        has_fm, body = _strip_frontmatter(text)
        fm = extract_frontmatter(text) if has_fm else {}
        base = rf.name
        is_special = base in ("AGENTS.md", "GEMINI.md")

        if is_special:
            trig = "always_on"
        elif not has_fm:
            errors.append(f"Rule {rf}: missing YAML frontmatter")
            trig = "always_on"
        else:
            trig = str(fm.get("trigger") or "always_on").strip()
            if trig not in VALID_RULE_TRIGGERS:
                errors.append(f"Rule {rf}: Invalid rule trigger '{trig}'")
            if trig == "model_decision" and not str(fm.get("description") or "").strip():
                errors.append(f"Rule {rf}: trigger 'model_decision' requires non-empty 'description:'")
            if trig == "glob" and not fm.get("globs"):
                errors.append(f"Rule {rf}: trigger 'glob' requires 'globs:'")

        if trig == "always_on" or is_always_on_rule(base, text):
            always_on_count += 1
            always_on_injected_chars += len(body.strip())
        elif trig == "model_decision":
            model_decision_count += 1
        else:
            other_lazy_count += 1

    if always_on_injected_chars > always_on_budget:
        errors.append(
            f"Always-on rule budget exceeded: {always_on_injected_chars} injected chars > {always_on_budget}"
        )

    return (
        {
            "total": len(rule_files),
            "always_on_count": always_on_count,
            "always_on_injected_chars": always_on_injected_chars,
            "always_on_budget": always_on_budget,
            "model_decision_count": model_decision_count,
            "other_lazy_count": other_lazy_count,
        },
        errors,
    )


def _check_skill_links(skill_file: Path, config_root: Path) -> list[str]:
    errs: list[str] = []
    text = skill_file.read_text(encoding="utf-8", errors="replace")
    fm = extract_frontmatter(text)
    if not str(fm.get("name") or "").strip():
        errs.append(f"Skill {skill_file}: missing frontmatter 'name'")
    if not str(fm.get("description") or "").strip():
        errs.append(f"Skill {skill_file}: missing frontmatter 'description'")

    skill_dir = skill_file.parent
    prose = _INLINE_CODE_RE.sub("", _FENCED_CODE_RE.sub("", text))
    for link in _MD_LINK_RE.findall(prose):
        if link.startswith(("http://", "https://", "mailto:", "#", "<", "customization://", "sidecar://")):
            continue
        if "<" in link or ">" in link or "..." in link:
            continue
        cand = (skill_dir / link).resolve()
        if not cand.exists():
            errs.append(f"Skill {skill_file}: broken relative link '{link}'")

    skills_root = config_root / "skills"
    for rel in _GLOBAL_SKILL_REF_RE.findall(text):
        cleaned = rel.rstrip(".,;:)`'\"")
        if "<" in cleaned or ">" in cleaned:
            continue
        cand = (skills_root / cleaned).resolve()
        if not cand.exists():
            errs.append(f"Skill {skill_file}: missing skill reference path '~/.gemini/config/skills/{cleaned}'")
    return errs


def _audit_skills_and_plugins(config_root: Path) -> tuple[dict[str, Any], list[str], dict[str, Path]]:
    errors: list[str] = []
    known_skills: dict[str, Path] = {}

    global_skills = config_root / "skills"
    if global_skills.is_dir():
        for sf in sorted(global_skills.glob("*/SKILL.md")):
            known_skills[sf.parent.name] = sf
            errors.extend(_check_skill_links(sf, config_root))

    plugin_count = 0
    plugins_dir = config_root / "plugins"
    if plugins_dir.is_dir():
        for pdir in sorted(plugins_dir.iterdir()):
            if not pdir.is_dir():
                continue
            skill_roots: list[Path] = [pdir / "skills"]
            manifest_file = pdir / "plugin.json"
            if manifest_file.is_file():
                try:
                    manifest = json.loads(manifest_file.read_text(encoding="utf-8", errors="replace"))
                except (OSError, json.JSONDecodeError) as exc:
                    errors.append(f"Plugin {pdir.name}: unreadable plugin.json: {exc}")
                    manifest = {}
                raw_roots = manifest.get("skills") if isinstance(manifest, dict) else None
                if isinstance(raw_roots, list) and raw_roots:
                    skill_roots = [(pdir / str(r)).resolve() for r in raw_roots]
            for sroot in skill_roots:
                if sroot.is_dir():
                    for sf in sorted(sroot.glob("*/SKILL.md")):
                        known_skills[sf.parent.name] = sf
                        errors.extend(_check_skill_links(sf, config_root))
            if manifest_file.is_file():
                plugin_count += 1
                ok, p_errs, _ = validate_plugin_surface(pdir)
                if not ok:
                    errors.extend(f"Plugin {pdir.name}: {e}" for e in p_errs)

    return {"total_skills": len(known_skills), "plugins_audited": plugin_count}, errors, known_skills


_AUDIT_NOISE_MARKERS = (
    "repeated_cli_errors",
    "_CLI_ERROR_RE",
    '"transcripts_scanned":',
    '"always_on_injected_chars":',
    "Weekly Audit valid=",
)
_SELF_INSPECT_UI_TOOLS = frozenset({"update_focus", "update_steps"})
_SELF_INSPECT_ARG_MARKERS = (
    "weekly_skill_rule_audit.py",
    ".system_generated/logs/transcript",
    ".system_generated/steps/",
)


def _is_self_inspection_turn(entry: dict[str, Any]) -> bool:
    """Return True when every non-UI tool call in a PLANNER_RESPONSE audits scripts or transcript logs."""
    calls = [
        tc
        for tc in (entry.get("tool_calls") or [])
        if isinstance(tc, dict) and tc.get("name") not in _SELF_INSPECT_UI_TOOLS
    ]
    if not calls:
        return False
    for tc in calls:
        args_blob = json.dumps(tc.get("args") or {})
        if not any(marker in args_blob for marker in _SELF_INSPECT_ARG_MARKERS):
            return False
    return True


def _scan_transcripts(
    brain_root: Path,
    known_skills: dict[str, Path],
    days: int,
    min_repeat: int,
) -> tuple[dict[str, int], list[dict[str, Any]], int]:
    usage: Counter[str] = Counter()
    cli_errors: Counter[str] = Counter()
    cutoff = time.time() - days * 86400
    scanned_files = 0

    if not brain_root.is_dir():
        return {}, [], 0

    skill_names = sorted(known_skills.keys())
    for tpath in sorted(brain_root.glob("*/.system_generated/logs/transcript.jsonl")):
        try:
            if tpath.stat().st_mtime < cutoff:
                continue
        except OSError:
            continue
        scanned_files += 1
        try:
            full_text = tpath.read_text(encoding="utf-8", errors="replace")
            is_audit_transcript = (
                "weekly_skill_rule_audit.py" in full_text
                and "Weekly Skills & Rules Health Audit" in full_text
            )
            skip_turn_outputs = False
            for raw in full_text.splitlines():
                try:
                    entry = json.loads(raw)
                except json.JSONDecodeError:
                    entry = None
                if isinstance(entry, dict) and entry.get("created_at"):
                    try:
                        ts = datetime.fromisoformat(str(entry["created_at"]).replace("Z", "+00:00")).timestamp()
                        if ts < cutoff:
                            continue
                    except ValueError:
                        ts = cutoff
                if "/SKILL.md" in raw and isinstance(entry, dict):
                    for tc in entry.get("tool_calls", []) or []:
                        args = tc.get("args") or {}
                        pval = str(
                            args.get("Path") or args.get("path") or args.get("file_path") or ""
                        )
                        for sname in skill_names:
                            if f"/{sname}/SKILL.md" in pval:
                                usage[sname] += 1
                if isinstance(entry, dict):
                    etype = entry.get("type")
                    if etype == "USER_INPUT":
                        skip_turn_outputs = False
                        continue
                    if etype == "PLANNER_RESPONSE":
                        skip_turn_outputs = _is_self_inspection_turn(entry)
                        continue
                    if entry.get("status") == "RUNNING":
                        continue

                content_str = (
                    str(entry.get("content") or "")
                    if isinstance(entry, dict) and "content" in entry
                    else None
                )
                if content_str is not None and (
                    content_str.startswith("Showing lines ") or "\nShowing lines " in content_str
                ):
                    continue
                scan_target = content_str if content_str is not None else raw

                if is_audit_transcript or skip_turn_outputs:
                    continue
                if any(marker in raw or marker in scan_target for marker in _AUDIT_NOISE_MARKERS):
                    continue

                seen_in_entry: set[str] = set()
                for err_m in _CLI_ERROR_RE.finditer(scan_target):
                    norm = " ".join(err_m.group(1).strip().split())
                    if norm and norm not in seen_in_entry:
                        seen_in_entry.add(norm)
                        cli_errors[norm] += 1
        except OSError:
            continue

    repeated = [
        {"pattern": pat, "count": cnt}
        for pat, cnt in sorted(cli_errors.items(), key=lambda kv: (-kv[1], kv[0]))
        if cnt >= min_repeat
    ]
    return dict(usage), repeated, scanned_files


def _query_denials(db_path: Path, days: int) -> dict[str, Any]:
    if not db_path.is_file():
        return {"total": 0, "by_tool": {}}
    cutoff = time.time() - days * 86400
    by_tool: Counter[str] = Counter()
    total = 0
    try:
        with sqlite3.connect(db_path) as conn:
            rows = conn.execute(
                "SELECT payload FROM events WHERE type = 'PRIMARY_TOOL_DENIED' AND created_at >= ?",
                (cutoff,),
            ).fetchall()
            for (payload_raw,) in rows:
                total += 1
                tool = "unknown"
                try:
                    payload = json.loads(payload_raw or "{}")
                    if isinstance(payload, dict) and payload.get("tool"):
                        tool = str(payload["tool"])
                except json.JSONDecodeError:
                    tool = "unknown"
                by_tool[tool] += 1
    except sqlite3.Error:
        return {"total": 0, "by_tool": {}}
    return {"total": total, "by_tool": dict(by_tool)}


def run_weekly_audit(
    config_root: Optional[Path] = None,
    brain_root: Optional[Path] = None,
    db_path: Optional[Path] = None,
    days: int = 7,
    always_on_budget: int = 8000,
    min_repeat: int = 2,
) -> dict[str, Any]:
    cfg = (config_root or Path("~/.gemini/config").expanduser()).resolve()
    brain = (brain_root or Path("~/.gemini/antigravity/brain").expanduser()).resolve()
    app_data = Path(os.environ.get("AGY_APP_DATA_DIR") or "~/.gemini/antigravity").expanduser()
    db = (db_path or (app_data / "attention_guard.db")).resolve()

    rules_info, rule_errors = _audit_rules(cfg, always_on_budget=always_on_budget)
    skills_info, skill_errors, known_skills = _audit_skills_and_plugins(cfg)
    usage, repeated_cli_errors, transcripts_scanned = _scan_transcripts(brain, known_skills, days, min_repeat)
    unused_skills = sorted(name for name in known_skills if usage.get(name, 0) == 0)
    denials = _query_denials(db, days)

    all_errors = rule_errors + skill_errors
    return {
        "valid": len(all_errors) == 0,
        "errors": all_errors,
        "rules": rules_info,
        "skills": {
            **skills_info,
            "skill_usage": usage,
            "unused_skills": unused_skills,
        },
        "transcripts_scanned": transcripts_scanned,
        "repeated_cli_errors": repeated_cli_errors,
        "denials_7d": denials,
    }


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Read-only Weekly Skills & Rules Health Audit CLI (REQ-048)")
    parser.add_argument("--config-root", type=Path, default=None)
    parser.add_argument("--brain-root", type=Path, default=None)
    parser.add_argument("--db-path", type=Path, default=None)
    parser.add_argument("--days", type=int, default=7)
    parser.add_argument("--always-on-budget", type=int, default=8000)
    parser.add_argument("--min-repeat", type=int, default=2)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)

    report = run_weekly_audit(
        config_root=args.config_root,
        brain_root=args.brain_root,
        db_path=args.db_path,
        days=args.days,
        always_on_budget=args.always_on_budget,
        min_repeat=args.min_repeat,
    )
    if args.json:
        print(json.dumps(report, indent=2))
    else:
        print(
            f"Weekly Audit valid={report['valid']} always_on={report['rules']['always_on_injected_chars']}"
            f"/{report['rules']['always_on_budget']} skills={report['skills']['total_skills']} "
            f"unused={len(report['skills']['unused_skills'])} repeated_cli={len(report['repeated_cli_errors'])} "
            f"errors={len(report['errors'])}"
        )
    return 0 if report["valid"] else 1


if __name__ == "__main__":
    sys.exit(main())
