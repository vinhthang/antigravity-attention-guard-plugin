import os
import sys
import json
import subprocess
from pathlib import Path
import pytest

# Ensure scripts directory is on sys.path
REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = REPO_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from surface_validator import (
    PluginSurfaceSpec,
    DEFAULT_SURFACE,
    read_plugin_tree,
    always_on_text,
    all_rules_text,
    skill_names,
    autotrigger,
    check_hooks,
    validate_plugin_surface,
    diff_summary,
)
from deploy_plugin import verify_source_bundle, CANONICAL_SOURCE

AGENT_TRANSLATOR_DIR = Path("/Users/thanghoang/.gemini/config/plugins/agent-translator")


def test_valid_plugin_surface_attention_guard():
    ok, errs, census = validate_plugin_surface(REPO_ROOT)
    assert ok is True, f"Surface errors in attention-guard: {errs}"
    assert len(errs) == 0
    assert census["valid"] is True
    assert census["skills"] == []
    assert census["always_on_chars"] <= census["always_on_max"]


def test_valid_plugin_surface_agent_translator():
    assert AGENT_TRANSLATOR_DIR.is_dir()
    ok, errs, census = validate_plugin_surface(AGENT_TRANSLATOR_DIR)
    assert ok is True, f"Surface errors in agent-translator: {errs}"
    assert len(errs) == 0
    assert census["valid"] is True
    assert census["skill_count"] >= 5
    assert "translate" in census["skills"]
    assert "translate-book" in census["skills"]
    assert "translate-zh-book" in census["skills"]
    assert "en-vi-book-translation-review" in census["skills"]
    assert "summarize-book" in census["skills"]
    assert "generate-audio-book" in census["skills"]
    assert census["always_on_chars"] <= census["always_on_max"]


def test_always_on_max_cap_violation(tmp_path):
    rules_dir = tmp_path / "rules"
    rules_dir.mkdir()
    # 250 characters of rule text
    (rules_dir / "AGENTS.md").write_text("x" * 250, encoding="utf-8")

    ok, errs, census = validate_plugin_surface(tmp_path, always_on_max=100)
    assert ok is False
    assert any("Always-on rules exceed budget" in e for e in errs)
    assert census["valid"] is False
    assert census["always_on_chars"] == 250
    assert census["always_on_max"] == 100


def test_empty_always_on_file_rejection(tmp_path):
    rules_dir = tmp_path / "rules"
    rules_dir.mkdir()
    (rules_dir / "AGENTS.md").write_text("   \n\t  \n", encoding="utf-8")

    ok, errs, _ = validate_plugin_surface(tmp_path)
    assert ok is False
    assert any("is empty" in e for e in errs)


def test_skill_missing_description(tmp_path):
    rules_dir = tmp_path / "rules"
    rules_dir.mkdir()
    (rules_dir / "AGENTS.md").write_text(
        "Always follow instructions. Consult skill `test-skill`.\n",
        encoding="utf-8",
    )
    skill_dir = tmp_path / "skills" / "test-skill"
    skill_dir.mkdir(parents=True)
    (skill_dir / "SKILL.md").write_text(
        "---\nname: test-skill\n---\n# Test Skill Documentation\n",
        encoding="utf-8",
    )

    ok, errs, _ = validate_plugin_surface(tmp_path)
    assert ok is False
    assert any("missing non-empty 'description:'" in e for e in errs)


def test_skill_mismatched_name(tmp_path):
    rules_dir = tmp_path / "rules"
    rules_dir.mkdir()
    (rules_dir / "AGENTS.md").write_text(
        "Consult skill `alpha-skill`.\n",
        encoding="utf-8",
    )
    skill_dir = tmp_path / "skills" / "alpha-skill"
    skill_dir.mkdir(parents=True)
    (skill_dir / "SKILL.md").write_text(
        "---\nname: beta-skill\ndescription: Does alpha work.\n---\n",
        encoding="utf-8",
    )

    ok, errs, _ = validate_plugin_surface(tmp_path)
    assert ok is False
    assert any("mismatched name 'beta-skill'" in e for e in errs)


def test_untriggered_skill_and_autotrigger(tmp_path):
    rules_dir = tmp_path / "rules"
    rules_dir.mkdir()
    agents_file = rules_dir / "AGENTS.md"
    agents_file.write_text(
        '<rule name="test">\n<instructions>\n- Base instruction.\n</instructions>\n</rule>\n',
        encoding="utf-8",
    )
    skill_dir = tmp_path / "skills" / "auto-skill"
    skill_dir.mkdir(parents=True)
    (skill_dir / "SKILL.md").write_text(
        "---\nname: auto-skill\ndescription: Auto triggers an action.\n---\n",
        encoding="utf-8",
    )

    # Step 1: without repair_triggers, validation fails because auto-skill is untriggered
    ok, errs, _ = validate_plugin_surface(tmp_path, repair_triggers=False)
    assert ok is False
    assert any("Skill 'auto-skill' is not triggered in any rules/*.md" in e for e in errs)

    # Step 2: with repair_triggers=True, autotrigger injects the trigger line and passes
    ok2, errs2, _ = validate_plugin_surface(tmp_path, repair_triggers=True)
    assert ok2 is True, f"Expected success after repair, got: {errs2}"
    assert len(errs2) == 0

    repaired_content = agents_file.read_text(encoding="utf-8")
    assert "consult skill `auto-skill`" in repaired_content
    # Verified it was placed before </instructions>
    assert repaired_content.index("consult skill `auto-skill`") < repaired_content.index("</instructions>")


def test_missing_referenced_script(tmp_path):
    rules_dir = tmp_path / "rules"
    rules_dir.mkdir()
    (rules_dir / "AGENTS.md").write_text(
        "Execute via `python3 scripts/nonexistent.py`\n",
        encoding="utf-8",
    )

    ok, errs, _ = validate_plugin_surface(tmp_path)
    assert ok is False
    assert any("scripts/nonexistent.py" in e and "not found in plugin tree" in e for e in errs)


def test_invalid_python_syntax(tmp_path):
    scripts_dir = tmp_path / "scripts"
    scripts_dir.mkdir()
    (scripts_dir / "bad_syntax.py").write_text(
        "def broken_syntax(:\n    pass\n",
        encoding="utf-8",
    )

    ok, errs, _ = validate_plugin_surface(tmp_path)
    assert ok is False
    assert any("Python syntax error in 'scripts/bad_syntax.py'" in e for e in errs)


def test_check_hooks_validation(tmp_path):
    # 1. Invalid hook event
    bad_event_json = json.dumps({"hooks": {"UnknownEvent": [{"type": "command", "command": "echo 1"}]}})
    errs = []
    check_hooks(DEFAULT_SURFACE, bad_event_json, {}, errs)
    assert any("Invalid hook event 'UnknownEvent'" in e for e in errs)

    # 2. Invalid hook type
    bad_type_json = json.dumps({"hooks": {"PreToolUse": [{"type": "shell", "command": "echo 1"}]}})
    errs = []
    check_hooks(DEFAULT_SURFACE, bad_type_json, {}, errs)
    assert any("must have type 'command'" in e for e in errs)

    # 3. Missing hook script
    missing_script_json = json.dumps({
        "hooks": {
            "PreToolUse": [
                {
                    "type": "command",
                    "command": "/usr/bin/env python3 ./scripts/ghost.py",
                }
            ]
        }
    })
    errs = []
    check_hooks(DEFAULT_SURFACE, missing_script_json, {}, errs)
    assert any("references missing script 'scripts/ghost.py'" in e for e in errs)

    # 4. Valid grouped hooks
    valid_grouped_json = json.dumps({
        "my-plugin": {
            "PreInvocation": [
                {
                    "type": "command",
                    "command": "/usr/bin/env python3 ./scripts/active.py",
                }
            ]
        }
    })
    errs = []
    tree = {"scripts/active.py": "print('ok')\n"}
    check_hooks(DEFAULT_SURFACE, valid_grouped_json, tree, errs)
    assert len(errs) == 0


def test_diff_summary():
    before = {
        "rules/AGENTS.md": "abc",
        "scripts/old.py": "print(1)",
        "scripts/stay.py": "same",
    }
    after = {
        "rules/AGENTS.md": "abcdefgh",  # +5 chars
        "scripts/new.py": "print(2)",
        "scripts/stay.py": "same",
    }
    diff = diff_summary(DEFAULT_SURFACE, before, after)
    assert diff["added"] == ["scripts/new.py"]
    assert diff["removed"] == ["scripts/old.py"]
    assert diff["modified"] == ["rules/AGENTS.md"]
    assert diff["always_on_char_delta"] == 5


def test_deploy_plugin_verify_only():
    valid, missing = verify_source_bundle(CANONICAL_SOURCE)
    assert valid is True, f"verify_source_bundle failed: {missing}"
    assert len(missing) == 0

    cmd = [sys.executable, str(SCRIPTS_DIR / "deploy_plugin.py"), "--verify-only"]
    res = subprocess.run(cmd, capture_output=True, text=True)
    assert res.returncode == 0
    assert "Source bundle is complete and valid." in res.stdout


def test_always_on_text_fallback_to_all_rules():
    surface = PluginSurfaceSpec(always_on=("rules/AGENTS.md",))
    tree_with_custom_rule = {
        "rules/spec-standard.md": "# Spec Standard Rule\nDetails here.\n",
        "scripts/helper.py": "print('ok')\n",
    }
    # When rules/AGENTS.md is absent, falls back to all_rules_text
    aon = always_on_text(surface, tree_with_custom_rule)
    assert aon == "# Spec Standard Rule\nDetails here.\n"

    # When rules/AGENTS.md is present, uses surface.always_on
    tree_with_agents = {
        "rules/AGENTS.md": "# Agents Rule\n",
        "rules/spec-standard.md": "# Spec Standard Rule\n",
    }
    aon2 = always_on_text(surface, tree_with_agents)
    assert aon2 == "# Agents Rule\n"


def test_validate_surface_with_custom_rule_file(tmp_path):
    rules_dir = tmp_path / "rules"
    rules_dir.mkdir()
    rule_content = "# Spec Standard Rule\n" * 5
    (rules_dir / "spec-standard.md").write_text(rule_content, encoding="utf-8")
    ok, errs, census = validate_plugin_surface(tmp_path)
    assert ok is True, f"Errors: {errs}"
    assert census["always_on_chars"] == len(rule_content)


def test_validate_plugin_surface_home_relative_script_path(tmp_path):
    rules_dir = tmp_path / "rules"
    rules_dir.mkdir()
    (rules_dir / "AGENTS.md").write_text("Consult skill `my-skill`.\n", encoding="utf-8")
    skill_dir = tmp_path / "skills" / "my-skill"
    skill_dir.mkdir(parents=True)
    (skill_dir / "SKILL.md").write_text(
        "---\nname: my-skill\ndescription: A test skill\n---\n"
        "Run `python3 ~/.gemini/config/plugins/attention-guard/scripts/ledger.py`\n",
        encoding="utf-8",
    )
    ok, errs, census = validate_plugin_surface(tmp_path)
    assert ok is True, f"Surface errors: {errs}"
    assert not any("ledger.py" in e for e in errs)


def test_req_032_autotrigger_custom_rule_file_fallback(tmp_path):
    """REQ-032: Fall back to first sorted rules/*.md file when rules/AGENTS.md is absent."""
    rules_dir = tmp_path / "rules"
    rules_dir.mkdir()
    rule_file = rules_dir / "google-cloud-discovery.md"
    rule_file.write_text(
        "<rule name=\"gcp-discovery\">\n"
        "<description>Discovery</description>\n"
        "<instructions>\n"
        "### Instructions\n"
        "</instructions>\n"
        "</rule>\n",
        encoding="utf-8"
    )

    skill_dir = tmp_path / "skills" / "gcloud"
    skill_dir.mkdir(parents=True)
    (skill_dir / "SKILL.md").write_text(
        "---\nname: gcloud\ndescription: Provides safety-critical gcloud CLI operations\n---\n"
        "# GCloud Skill\n",
        encoding="utf-8"
    )

    ok, errs, census = validate_plugin_surface(tmp_path, repair_triggers=True)
    assert ok is True, f"Surface validation errors: {errs}"
    assert len(errs) == 0

    # Verify rules/google-cloud-discovery.md was modified with gcloud trigger
    content = rule_file.read_text(encoding="utf-8")
    assert "consult skill `gcloud`" in content
    assert not (rules_dir / "AGENTS.md").exists()


def test_autotrigger_always_on_max_and_boundary_cap():
    """Harden autotrigger against cap mutations (lines 161 and 192)."""
    trigger_len = len(DEFAULT_SURFACE.trigger_line.format(name="s1", desc="desc1"))
    base = "rule\n"
    target_cap = len(base) + trigger_len

    # Exact boundary match (len == target_cap) must be accepted
    tree_exact = {
        "rules/AGENTS.md": base,
        "skills/s1/SKILL.md": "---\nname: s1\ndescription: desc1\n---\n",
    }
    repaired_exact = autotrigger(DEFAULT_SURFACE, tree_exact, always_on_max=target_cap)
    assert repaired_exact == ["s1"]

    # When cap is smaller than target_cap, passing always_on_max must reject repair
    tree_overflow = {
        "rules/AGENTS.md": base,
        "skills/s1/SKILL.md": "---\nname: s1\ndescription: desc1\n---\n",
    }
    repaired_overflow = autotrigger(DEFAULT_SURFACE, tree_overflow, always_on_max=target_cap - 1)
    assert repaired_overflow == []


def test_always_on_max_exact_equality(tmp_path):
    """Harden line 332 against > to >= mutation when aon_len == cap."""
    rules_dir = tmp_path / "rules"
    rules_dir.mkdir()
    (rules_dir / "AGENTS.md").write_text("x" * 100, encoding="utf-8")

    ok, errs, census = validate_plugin_surface(tmp_path, always_on_max=100)
    # Exactly 100 chars with cap 100 must not exceed budget
    assert not any("Always-on rules exceed budget" in e for e in errs)


def test_extract_frontmatter_yaml_block_scalars():
    """Regression test for P1: extract_frontmatter must parse multiline YAML block scalars (>-)."""
    from surface_validator import extract_frontmatter
    content = (
        "---\n"
        "name: test-skill\n"
        "metadata:\n"
        "  version: \"1.0\"\n"
        "description: >-\n"
        "  This is a multiline\n"
        "  description for testing\n"
        "  block scalars.\n"
        "---\n"
        "# Skill Content\n"
    )
    fm = extract_frontmatter(content)
    assert fm["name"] == "test-skill"
    assert fm["description"] == "This is a multiline description for testing block scalars."


def test_model_decision_rule_zero_always_on_chars(tmp_path):
    rules_dir = tmp_path / "rules"
    rules_dir.mkdir()
    (rules_dir / "domain.md").write_text(
        "---\n"
        "trigger: model_decision\n"
        "description: Domain routing rule.\n"
        "---\n"
        "Consult skill `s1`.\n",
        encoding="utf-8",
    )
    skill_dir = tmp_path / "skills" / "s1"
    skill_dir.mkdir(parents=True)
    (skill_dir / "SKILL.md").write_text(
        "---\nname: s1\ndescription: Test skill\n---\n",
        encoding="utf-8",
    )

    ok, errs, census = validate_plugin_surface(tmp_path)
    assert ok is True, f"Expected valid, got: {errs}"
    assert errs == []
    assert census["always_on_chars"] == 0


def test_model_decision_rule_missing_description_fails(tmp_path):
    rules_dir = tmp_path / "rules"
    rules_dir.mkdir()
    (rules_dir / "domain.md").write_text(
        "---\ntrigger: model_decision\n---\n# Rule\n",
        encoding="utf-8",
    )

    ok, errs, _ = validate_plugin_surface(tmp_path)
    assert ok is False
    assert any("description" in e for e in errs)


def test_unsupported_glob_and_manual_triggers_rejected_in_agy_2_43(tmp_path):
    from surface_validator import is_always_on_rule

    rules_dir = tmp_path / "rules"
    rules_dir.mkdir()
    rule_file = rules_dir / "py.md"

    for trig_block, bad_trig in (
        ('---\ntrigger: glob\nglobs: "*.py"\n---\n# Rule\n', "glob"),
        ("---\ntrigger: manual\ndescription: Manual rule.\n---\n# Rule\n", "manual"),
    ):
        rule_file.write_text(trig_block, encoding="utf-8")
        ok, errs, census = validate_plugin_surface(tmp_path)
        assert ok is False, f"Expected {bad_trig!r} to be rejected in Antigravity 2.43.1"
        assert any("Invalid rule trigger" in e and bad_trig in e for e in errs), errs
        assert census["always_on_chars"] == 0
        assert is_always_on_rule("rules/py.md", trig_block) is False


def test_invalid_rule_trigger_value_fails(tmp_path):
    rules_dir = tmp_path / "rules"
    rules_dir.mkdir()
    (rules_dir / "bad.md").write_text(
        "---\ntrigger: alwaysOn\ndescription: Bad camelCase.\n---\n# Rule\n",
        encoding="utf-8",
    )

    ok, errs, _ = validate_plugin_surface(tmp_path)
    assert ok is False
    assert any("Invalid rule trigger" in e for e in errs)


def test_ruleless_vendor_plugin_skips_rules_trigger_check(tmp_path):
    """Third-party plugins with skills/ but no rules/ directory must not fail trigger validation."""
    skill_dir = tmp_path / "skills" / "vendor-setup"
    skill_dir.mkdir(parents=True)
    (skill_dir / "SKILL.md").write_text(
        "---\nname: vendor-setup\ndescription: Vendor setup skill.\n---\n# Setup\n",
        encoding="utf-8",
    )

    ok, errs, census = validate_plugin_surface(tmp_path)
    assert ok is True, f"Expected rule-less vendor plugin to pass, got: {errs}"
    assert errs == []
    assert census["skills"] == ["vendor-setup"]


def test_check_hooks_group_enabled_bool_and_optional_type(tmp_path):
    """Hook groups allow boolean 'enabled' and optional handler 'type' (defaulting to 'command')."""
    # 1. validate_plugin_surface passes on rtk-style hooks.json with "enabled": true
    (tmp_path / "hooks.json").write_text(
        json.dumps(
            {
                "rtk-rewrite": {
                    "enabled": True,
                    "PreToolUse": [
                        {
                            "matcher": "run_command",
                            "hooks": [{"type": "command", "command": "rtk hook antigravity", "timeout": 10}],
                        }
                    ],
                }
            }
        ),
        encoding="utf-8",
    )
    ok, errs, _ = validate_plugin_surface(tmp_path)
    assert ok is True, f"Expected enabled=True hooks.json to pass, got: {errs}"
    assert errs == []

    # 2. check_hooks passes on enabled=False and omitted handler type, rejects None or non-command type
    valid_omitted_type = json.dumps(
        {
            "safety-gate": {
                "enabled": False,
                "PreToolUse": [{"matcher": "run_command", "hooks": [{"command": "echo ok"}]}],
            }
        }
    )
    errs_ok = []
    check_hooks(DEFAULT_SURFACE, valid_omitted_type, {}, errs_ok)
    assert errs_ok == []

    for bad_type in (None, "shell"):
        bad_type_json = json.dumps(
            {"hooks": {"PreToolUse": [{"type": bad_type, "command": "echo ok"}]}}
        )
        errs_bad_type = []
        check_hooks(DEFAULT_SURFACE, bad_type_json, {}, errs_bad_type)
        assert any("must have type 'command'" in e for e in errs_bad_type), (
            f"Expected type error for {bad_type!r}, got {errs_bad_type}"
        )

    # 3. check_hooks rejects non-boolean enabled values ("true" and int 1)
    for bad_enabled in ("true", 1):
        bad_enabled_json = json.dumps(
            {
                "rtk-rewrite": {
                    "enabled": bad_enabled,
                    "PreToolUse": [{"type": "command", "command": "echo ok"}],
                }
            }
        )
        errs_bad_enabled = []
        check_hooks(DEFAULT_SURFACE, bad_enabled_json, {}, errs_bad_enabled)
        assert any("field 'enabled' must be a boolean" in e for e in errs_bad_enabled), (
            f"Expected boolean error for {bad_enabled!r}, got {errs_bad_enabled}"
        )



