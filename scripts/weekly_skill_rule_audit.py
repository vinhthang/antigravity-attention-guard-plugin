#!/usr/bin/env python3
"""Read-only Weekly Skills & Rules Health Audit CLI (REQ-048)."""

from __future__ import annotations

import argparse
import json
import os
import re
import shlex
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

from kubectl_guard import _split_shell_segments
from surface_validator import (
    VALID_RULE_TRIGGERS,
    extract_frontmatter,
    is_always_on_rule,
    validate_plugin_surface,
)

SKILL_BODY_MAX_BYTES = 24000
READ_FILE_MAX_BYTES = 46080
READ_FILE_MAX_LINES = 800
DEFAULT_ALWAYS_ON_BUDGET = 16000

_FRONTMATTER_RE = re.compile(r"^---\s*\n(.*?)\n---\s*\n?", re.DOTALL)
_MD_LINK_RE = re.compile(r"\[[^\]]+\]\(([^)#?\s]+)\)")
_FENCED_CODE_RE = re.compile(r"```.*?```", re.DOTALL)
_INLINE_CODE_RE = re.compile(r"`[^`\n]+`")
_GLOBAL_SKILL_REF_RE = re.compile(r"~/.gemini/config/skills/([A-Za-z0-9._/-]+)")
_PACK_SKILL_REF_RE = re.compile(r"~/.gemini/config/packs/skills/([A-Za-z0-9._/-]+)")
_CLI_ERROR_RE = re.compile(
    r"((?:unrecognized arguments|unknown flag|no such option|command not found|can't open file):?\s*[^\n\"\\`]+)",
    re.IGNORECASE,
)


def _strip_frontmatter(text: str) -> tuple[bool, str]:
    match = _FRONTMATTER_RE.match(text)
    if not match:
        return False, text
    return True, text[match.end() :]


def _load_plugin_states(config_root: Path) -> tuple[dict[str, dict[str, Any]], list[str]]:
    cfg_file = config_root / "config.json"
    if not cfg_file.is_file():
        return {}, []
    try:
        data = json.loads(cfg_file.read_text(encoding="utf-8", errors="replace"))
    except (OSError, json.JSONDecodeError) as exc:
        return {}, [f"Config {cfg_file}: unreadable config.json: {exc}"]
    plugins = data.get("plugins") if isinstance(data, dict) else None
    if not isinstance(plugins, dict):
        return {}, []
    return {k: v for k, v in plugins.items() if isinstance(v, dict)}, []


def _audit_rules(
    config_root: Path,
    always_on_budget: int,
    plugin_states: Optional[dict[str, dict[str, Any]]] = None,
) -> tuple[dict[str, Any], list[str]]:
    errors: list[str] = []
    rule_files: list[Path] = []
    if plugin_states is None:
        plugin_states, cfg_errs = _load_plugin_states(config_root)
        errors.extend(cfg_errs)

    global_rules_dir = config_root / "rules"
    if global_rules_dir.is_dir():
        rule_files.extend(sorted(global_rules_dir.glob("*.md")))

    plugins_dir = config_root / "plugins"
    if plugins_dir.is_dir():
        for pdir in sorted(plugins_dir.iterdir()):
            if plugin_states.get(pdir.name, {}).get("enabled") is False:
                continue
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

        errors.extend(_check_config_skill_refs(text, f"Rule {rf}", config_root))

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


def _check_config_skill_refs(text: str, label: str, config_root: Path) -> list[str]:
    errs: list[str] = []
    for regex, root_dir, prefix in (
        (_GLOBAL_SKILL_REF_RE, config_root / "skills", "~/.gemini/config/skills/"),
        (_PACK_SKILL_REF_RE, config_root / "packs" / "skills", "~/.gemini/config/packs/skills/"),
    ):
        for rel in regex.findall(text):
            cleaned = rel.rstrip(".,;:)`'\"")
            if "<" in cleaned or ">" in cleaned:
                continue
            cand = (root_dir / cleaned).resolve()
            if not cand.exists():
                errs.append(f"{label}: missing skill reference path '{prefix}{cleaned}'")
    return errs


def _check_skill_links(skill_file: Path, config_root: Path, *, warnings_out=None) -> list[str]:
    errs: list[str] = []
    text = skill_file.read_text(encoding="utf-8", errors="replace")
    fm = extract_frontmatter(text)
    if not str(fm.get("name") or "").strip():
        errs.append(f"Skill {skill_file}: missing frontmatter 'name'")
    if not str(fm.get("description") or "").strip():
        errs.append(f"Skill {skill_file}: missing frontmatter 'description'")

    _, body = _strip_frontmatter(text)
    body_bytes = len(body.strip().encode("utf-8"))
    if body_bytes > SKILL_BODY_MAX_BYTES:
        messages = warnings_out if warnings_out is not None else errs
        messages.append(f"Skill {skill_file}: body exceeds {SKILL_BODY_MAX_BYTES} bytes ({body_bytes})")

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

    errs.extend(_check_config_skill_refs(text, f"Skill {skill_file}", config_root))

    refs_dir = skill_dir / "references"
    if refs_dir.is_dir():
        ref_msgs = warnings_out if warnings_out is not None else errs
        for ref_file in sorted(refs_dir.rglob("*.md")):
            try:
                raw_bytes = ref_file.read_bytes()
            except OSError:
                continue
            byte_len = len(raw_bytes)
            line_cnt = len(raw_bytes.decode("utf-8", errors="replace").splitlines())
            if byte_len > READ_FILE_MAX_BYTES or line_cnt > READ_FILE_MAX_LINES:
                ref_msgs.append(
                    f"Skill {skill_file}: reference '{ref_file.name}' exceeds read_file single-call limit "
                    f"({byte_len} B, {line_cnt} lines > {READ_FILE_MAX_BYTES} B / {READ_FILE_MAX_LINES} lines)"
                )
    return errs


def _audit_skills_and_plugins(
    config_root: Path,
    extra_skills_dirs: Optional[list[Path]] = None,
    plugin_states: Optional[dict[str, dict[str, Any]]] = None,
) -> tuple[dict[str, Any], list[str], dict[str, Path], list[str]]:
    errors: list[str] = []
    known_skills: dict[str, Path] = {}
    warnings: list[str] = []
    if plugin_states is None:
        plugin_states, cfg_errs = _load_plugin_states(config_root)
        errors.extend(cfg_errs)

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
            pstate = plugin_states.get(pdir.name, {})
            if pstate.get("enabled") is False:
                continue
            is_marketplace = bool(pstate.get("installedFrom"))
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
                        errors.extend(
                            _check_skill_links(
                                sf, config_root, warnings_out=warnings if is_marketplace else None
                            )
                        )
            if manifest_file.is_file():
                plugin_count += 1
                ok, p_errs, _ = validate_plugin_surface(pdir)
                if not ok:
                    for e in p_errs:
                        if is_marketplace and e.endswith("is not triggered in any rules/*.md"):
                            warnings.append(f"Plugin {pdir.name}: {e}")
                        else:
                            errors.append(f"Plugin {pdir.name}: {e}")

    for root in extra_skills_dirs or []:
        resolved_root = root.expanduser().resolve()
        home_agents = (Path.home() / ".agents" / "skills").resolve()
        is_workspace_override = resolved_root != home_agents and "/.agents/skills" in resolved_root.as_posix()
        for sf in sorted(root.expanduser().glob("*/SKILL.md")):
            if is_workspace_override:
                known_skills[sf.parent.name] = sf
                errors.extend(_check_skill_links(sf, config_root))
            elif sf.parent.name not in known_skills:
                known_skills[sf.parent.name] = sf
                errors.extend(_check_skill_links(sf, config_root, warnings_out=warnings))

    return {"total_skills": len(known_skills), "plugins_audited": plugin_count}, errors, known_skills, warnings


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


def _script_backed_skills(known_skills: dict[str, Path]) -> dict[str, list[str]]:
    result = {}
    for name, skill_file in known_skills.items():
        executables: list[str] = []
        for subdir in ("scripts", "bin"):
            sdir = skill_file.parent / subdir
            if sdir.is_dir():
                executables.extend(
                    f"{subdir}/{path.name}"
                    for path in sorted(sdir.iterdir())
                    if path.is_file() and path.name not in {"__init__.py", "__pycache__"} and path.suffix != ".pyc"
                )
        if executables:
            result[name] = executables
    return result


def _tool_commands(tool_call: dict[str, Any]) -> list[str]:
    name = str(tool_call.get("name") or "").removeprefix("default_api:")
    args = tool_call.get("args")
    if not isinstance(args, dict):
        return []
    if name == "run_command":
        return [str(args.get("CommandLine") or "")]
    if name == "call_mcp_tool":
        if args.get("ServerName") not in ("agy-fast_fast", "agy-fast") or args.get("ToolName") != "run_checks":
            return []
        args = args.get("Arguments")
        if isinstance(args, str):
            try:
                args = json.loads(args)
            except json.JSONDecodeError:
                return []
    elif name != "mcp_agy-fast_fast_run_checks":
        return []

    commands = args.get("commands") if isinstance(args, dict) else None
    if not isinstance(commands, list):
        return []
    return [str((item.get("command") if isinstance(item, dict) else item) or "") for item in commands]


def _is_skill_test_command(segment: str) -> bool:
    try:
        tokens = shlex.split(segment)
    except ValueError:
        tokens = segment.split()
    basenames = [os.path.basename(token) for token in tokens]
    if "mutation_runner.py" in basenames and any(
        token == "--target-file" or token.startswith("--target-file=") for token in tokens
    ):
        return True
    return "pytest" in basenames and any(name.startswith("test_") for name in basenames)


def _scan_transcripts(
    brain_root: Path,
    known_skills: dict[str, Path],
    days: int,
    min_repeat: int,
    script_backed_skills: dict[str, list[str]],
) -> tuple[dict[str, int], list[dict[str, Any]], int, dict[str, int], dict[str, dict[str, Any]]]:
    usage: Counter[str] = Counter()
    script_execs: Counter[str] = Counter()
    cli_errors: Counter[str] = Counter()
    by_model_raw: dict[str, dict[str, Any]] = {}
    cutoff = time.time() - days * 86400
    scanned_files = 0

    if not brain_root.is_dir():
        return {}, [], 0, {}, {}

    def _model_bucket(model_name: str) -> dict[str, Any]:
        bucket = by_model_raw.get(model_name)
        if bucket is None:
            bucket = {
                "steps": 0,
                "skill_usage": Counter(),
                "script_skill_executions": Counter(),
                "cli_errors": Counter(),
            }
            by_model_raw[model_name] = bucket
        return bucket

    skill_names = sorted(known_skills.keys())
    script_refs = {
        name: re.compile(r"(?<![\w.-])" + re.escape(name) + r"/(?:scripts|bin)/")
        for name in script_backed_skills
    }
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
                        if not isinstance(tc, dict) or not isinstance(tc.get("args"), dict):
                            continue
                        args = tc["args"]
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
                        if script_refs and not is_audit_transcript and not skip_turn_outputs:
                            for tc in entry.get("tool_calls") or []:
                                if not isinstance(tc, dict):
                                    continue
                                for command in _tool_commands(tc):
                                    segments = [
                                        segment for segment in _split_shell_segments(command)
                                        if not any(marker in segment for marker in _SELF_INSPECT_ARG_MARKERS)
                                        and not _is_skill_test_command(segment)
                                    ]
                                    script_execs.update(
                                        name for name, ref in script_refs.items()
                                        if any(ref.search(segment) for segment in segments)
                                    )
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

            # Per-model deduplicated step attribution (prefer transcript_full.jsonl when present)
            tfull = tpath.with_name("transcript_full.jsonl")
            model_source = tfull if tfull.is_file() else tpath
            try:
                model_text = model_source.read_text(encoding="utf-8", errors="replace")
            except OSError:
                model_text = ""
            if model_text:
                is_audit_m = (
                    "weekly_skill_rule_audit.py" in model_text
                    and "Weekly Skills & Rules Health Audit" in model_text
                )
                raw_records: list[dict[str, Any]] = []
                latest_planner_idx: dict[int, int] = {}
                for raw_m in model_text.splitlines():
                    try:
                        ent = json.loads(raw_m)
                    except json.JSONDecodeError:
                        continue
                    if not isinstance(ent, dict):
                        continue
                    if ent.get("created_at"):
                        try:
                            ts_m = datetime.fromisoformat(str(ent["created_at"])).timestamp()
                        except ValueError:
                            ts_m = cutoff
                        if ts_m < cutoff:
                            continue
                    idx_pos = len(raw_records)
                    raw_records.append(ent)
                    if ent.get("type") == "PLANNER_RESPONSE" and isinstance(ent.get("step_index"), int):
                        latest_planner_idx[ent["step_index"]] = idx_pos

                current_model = "unknown"
                skip_m_outputs = False
                for pos, ent in enumerate(raw_records):
                    etype_m = ent.get("type")
                    if etype_m == "USER_INPUT":
                        current_model = "unknown"
                        skip_m_outputs = False
                        continue
                    if etype_m == "PLANNER_RESPONSE":
                        s_idx = ent.get("step_index")
                        if isinstance(s_idx, int) and latest_planner_idx.get(s_idx) != pos:
                            continue
                        current_model = str(ent.get("model") or "unknown")
                        bucket = _model_bucket(current_model)
                        bucket["steps"] += 1
                        skip_m_outputs = _is_self_inspection_turn(ent)
                        for tc in ent.get("tool_calls") or []:
                            if not isinstance(tc, dict):
                                continue
                            args = tc.get("args")
                            if isinstance(args, dict):
                                pval = str(args.get("Path") or args.get("path") or args.get("file_path") or "")
                                if "/SKILL.md" in pval:
                                    for sname in skill_names:
                                        if f"/{sname}/SKILL.md" in pval:
                                            bucket["skill_usage"][sname] += 1
                            if script_refs and not is_audit_m and not skip_m_outputs:
                                for command in _tool_commands(tc):
                                    segments = [
                                        segment for segment in _split_shell_segments(command)
                                        if not any(marker in segment for marker in _SELF_INSPECT_ARG_MARKERS)
                                        and not _is_skill_test_command(segment)
                                    ]
                                    bucket["script_skill_executions"].update(
                                        name for name, ref in script_refs.items()
                                        if any(ref.search(segment) for segment in segments)
                                    )
                        continue
                    if ent.get("status") == "RUNNING" or is_audit_m or skip_m_outputs:
                        continue
                    cstr = str(ent.get("content") or "") if "content" in ent else ""
                    if cstr.startswith("Showing lines ") or "\nShowing lines " in cstr:
                        continue
                    if any(marker in cstr for marker in _AUDIT_NOISE_MARKERS):
                        continue
                    seen_m: set[str] = set()
                    for err_m in _CLI_ERROR_RE.finditer(cstr):
                        norm = " ".join(err_m.group(1).strip().split())
                        if norm and norm not in seen_m:
                            seen_m.add(norm)
                            _model_bucket(current_model)["cli_errors"][norm] += 1
        except OSError:
            continue

    repeated = [
        {"pattern": pat, "count": cnt}
        for pat, cnt in sorted(cli_errors.items(), key=lambda kv: (-kv[1], kv[0]))
        if cnt >= min_repeat
    ]
    by_model = {
        m: {
            "steps": data["steps"],
            "skill_usage": dict(data["skill_usage"]),
            "script_skill_executions": dict(data["script_skill_executions"]),
            "cli_errors": dict(data["cli_errors"]),
        }
        for m, data in sorted(by_model_raw.items())
    }
    return dict(usage), repeated, scanned_files, dict(script_execs), by_model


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
    always_on_budget: int = DEFAULT_ALWAYS_ON_BUDGET,
    min_repeat: int = 2,
    extra_skills_dirs: Optional[list[Path]] = None,
) -> dict[str, Any]:
    cfg = (config_root or Path("~/.gemini/config").expanduser()).resolve()
    brain = (brain_root or Path("~/.gemini/antigravity/brain").expanduser()).resolve()
    app_data = Path(os.environ.get("AGY_APP_DATA_DIR") or "~/.gemini/antigravity").expanduser()
    db = (db_path or (app_data / "attention_guard.db")).resolve()

    plugin_states, cfg_errors = _load_plugin_states(cfg)
    rules_info, rule_errors = _audit_rules(cfg, always_on_budget=always_on_budget, plugin_states=plugin_states)
    if extra_skills_dirs is None:
        extra_skills_dirs = [Path("~/.agents/skills").expanduser().resolve()] if config_root is None else []
    skills_info, skill_errors, known_skills, skill_warnings = _audit_skills_and_plugins(
        cfg, extra_skills_dirs, plugin_states=plugin_states
    )
    script_backed_skills = _script_backed_skills(known_skills)
    usage, repeated_cli_errors, transcripts_scanned, script_execs, by_model = _scan_transcripts(
        brain, known_skills, days, min_repeat, script_backed_skills,
    )
    unused_skills = sorted(name for name in known_skills if usage.get(name, 0) == 0)
    denials = _query_denials(db, days)

    all_errors = cfg_errors + rule_errors + skill_errors
    return {
        "valid": len(all_errors) == 0,
        "errors": all_errors,
        "warnings": skill_warnings,
        "rules": rules_info,
        "skills": {
            **skills_info,
            "skill_usage": usage,
            "unused_skills": unused_skills,
            "script_backed_skills": sorted(script_backed_skills),
            "script_skill_executions": script_execs,
            "read_without_execution_skills": sorted(
                name for name in script_backed_skills if usage.get(name, 0) > 0 and script_execs.get(name, 0) == 0
            ),
        },
        "by_model": by_model,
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
    parser.add_argument("--always-on-budget", type=int, default=DEFAULT_ALWAYS_ON_BUDGET)
    parser.add_argument("--extra-skills-dir", type=Path, action="append")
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
        extra_skills_dirs=args.extra_skills_dir,
    )
    if args.json:
        print(json.dumps(report, indent=2))
    else:
        print(
            f"Weekly Audit valid={report['valid']} always_on={report['rules']['always_on_injected_chars']}"
            f"/{report['rules']['always_on_budget']} skills={report['skills']['total_skills']} "
            f"unused={len(report['skills']['unused_skills'])} repeated_cli={len(report['repeated_cli_errors'])} "
            f"errors={len(report['errors'])} warnings={len(report.get('warnings', []))}"
        )
    return 0 if report["valid"] else 1


if __name__ == "__main__":
    sys.exit(main())
