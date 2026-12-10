import json
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent


def test_req_034_consolidated_agents_md_budget_and_cleanliness():
    """REQ-046: rules/AGENTS.md is consolidated, <= 1200 chars, no /Users/thanghoang paths, no stale flash refs."""
    agents_file = REPO_ROOT / "rules" / "AGENTS.md"
    assert agents_file.is_file()
    content = agents_file.read_text(encoding="utf-8")

    assert len(content) <= 1200, f"rules/AGENTS.md must be <= 1200 chars, got {len(content)}"
    assert "flash" not in content.lower(), "rules/AGENTS.md must not reference retired flash models"
    assert "/Users/thanghoang" not in content, "rules/AGENTS.md must not contain hardcoded user home paths"
    assert "diagnostics.py" in content
    assert "--metrics --json" in content
    assert "Zero Silent False-Cleans" in content
    assert "consult skill `attention-metrics`" not in content
    assert "git-worktree-sandbox" not in content
    assert "rtk python3" not in content
    assert "agent-delegation" in content
    assert "no-error-suppression" in content


def test_retired_bundle_surfaces_absent_and_paths_portable():
    for retired in ("skills", "templates", "scripts/inject-rules.py", "scripts/context_boundary.py"):
        assert not (REPO_ROOT / retired).exists(), retired

    # Zero /Users/thanghoang across all rules, templates, skills, scripts, hooks.json
    for check_dir in ["rules", "templates", "skills", "scripts"]:
        dp = REPO_ROOT / check_dir
        if dp.is_dir():
            for f in dp.rglob("*"):
                if f.is_file() and f.suffix in (".md", ".py", ".json", ".sh"):
                    txt = f.read_text(encoding="utf-8", errors="replace")
                    assert "/Users/thanghoang" not in txt, f"Hardcoded user path found in {f.relative_to(REPO_ROOT)}"

    hooks_txt = (REPO_ROOT / "hooks.json").read_text(encoding="utf-8")
    assert "/Users/thanghoang" not in hooks_txt


def test_req_036_marketplace_manifest_and_assets():
    """REQ-036: plugin.json completeness, assets/logo.svg, LICENSE, and .gitignore hygiene."""
    pjson_path = REPO_ROOT / "plugin.json"
    assert pjson_path.is_file()
    meta = json.loads(pjson_path.read_text(encoding="utf-8"))

    assert meta["name"] == "attention-guard"
    assert meta["displayName"] == "Attention Guard"
    assert meta["version"] == "3.0.1"
    assert "description" in meta and len(meta["description"]) > 20
    assert meta["logo"] == "assets/logo.svg"
    assert isinstance(meta.get("author"), dict) and meta["author"]["name"] == "Sam Hoang"
    assert "homepage" in meta and "repository" in meta
    assert isinstance(meta.get("suggestedPrompts"), list) and len(meta["suggestedPrompts"]) == 3

    logo_path = REPO_ROOT / "assets" / "logo.svg"
    assert logo_path.is_file()
    logo_txt = logo_path.read_text(encoding="utf-8")
    assert "<svg" in logo_txt and "</svg>" in logo_txt

    license_path = REPO_ROOT / "LICENSE"
    assert license_path.is_file()
    assert "MIT License" in license_path.read_text(encoding="utf-8")

    # Clean repo root: no stray scratch files
    for stray in ["task.md", "REVERIFICATION_REPORT.md", "review.json", ".coverage"]:
        assert not (REPO_ROOT / stray).exists(), f"Stray file {stray} must not exist in repository root"
