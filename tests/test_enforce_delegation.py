#!/usr/bin/env python3
import sys
import os
import io
import json
import pytest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '../scripts')))

import importlib.util
spec = importlib.util.spec_from_file_location(
    "enforce_delegation",
    os.path.join(os.path.dirname(__file__), "../scripts/enforce-delegation.py")
)
enforce_mod = importlib.util.module_from_spec(spec)
sys.modules["enforce_delegation"] = enforce_mod
spec.loader.exec_module(enforce_mod)


is_test_command = enforce_mod.is_test_command

@pytest.fixture(autouse=True)
def setup_test_cache(tmp_path, monkeypatch):
    monkeypatch.setenv("AGY_APP_DATA_DIR", str(tmp_path))


def run_hook(payload):
    stdin = io.StringIO(json.dumps(payload))
    stdout = io.StringIO()
    enforce_mod.main(argv=["enforce-delegation.py"], stdin=stdin, stdout=stdout)
    return json.loads(stdout.getvalue().strip())

class TestIsTestCommand:
    def test_search_and_read_commands_not_test_commands(self):
        assert is_test_command("grep pytest .") is False
        assert is_test_command("rg pytest") is False
        assert is_test_command("grep -rn pytest .") is False
        assert is_test_command("which pytest") is False
        assert is_test_command("cat tests/test_pytest.py") is False

    def test_direct_and_python_test_runners(self):
        assert is_test_command("python3") is False
        assert is_test_command("python3 -m") is False
        assert is_test_command("python3 -mpytest tests/") is True
        assert is_test_command("pytest") is True
        assert is_test_command("pytest tests/") is True
        assert is_test_command("rtk pytest tests/") is True
        assert is_test_command("python3 -m pytest tests/") is True
        assert is_test_command("python -m unittest discover") is True
        assert is_test_command("cargo test") is True
        assert is_test_command("npm test") is True

    def test_test_tampering_comments_and_template_literals(self):
        # Python comment containing skip marker is allowed; Python code is checked for # comments
        assert enforce_mod.check_test_tampering(
            "tests/test_x.py",
            {"Replacement": "# pytest.skip('comment')\nassert x == 1\n"},
        ) is None
        # TS multiline template literal & single-line backtick containing it.skip() are stripped/allowed
        assert enforce_mod.check_test_tampering(
            "tests/x.spec.ts",
            {"Replacement": "const s = `multiline\nit.skip('inside template')`;\n"},
        ) is None
        assert enforce_mod.check_test_tampering(
            "tests/x.spec.ts",
            {"Replacement": "// it.skip('comment')\nconst x = 1;\n"},
        ) is None



class TestGenerateImageAllowed:
    def test_generate_image_allowed_for_primary(self):
        result = run_hook({
            "modelName": "claude-opus-4.6",
            "toolCall": {"name": "generate_image", "args": {"ImageName": "test_image", "Prompt": "A logo"}}
        })
        assert result["decision"] == "allow"

class TestMarkdownHelper:
    def test_is_markdown_file_matching(self):
        from common import is_markdown_file
        assert is_markdown_file("README.md") is True
        assert is_markdown_file("DOCS.MARKDOWN") is True
        assert is_markdown_file("/path/to/file.md") is True
        assert is_markdown_file("main.py") is False
        assert is_markdown_file("index.ts") is False
        assert is_markdown_file("") is False
        assert is_markdown_file(None) is False



def test_is_test_command_script_boundary():
    # AC-003-1: script args containing "pytest" or "unittest" must NOT trigger is_test_command
    cmd_false = 'rtk python3 /path/to/payload_validator.py --role executor --payload \'{"command_executed": "rtk pytest -v"}\''
    assert is_test_command(cmd_false) is False

    assert is_test_command("rtk python3 -m pytest tests/") is True
    assert is_test_command("rtk python3 -u -m unittest discover") is True
    assert is_test_command("rtk python3 -m pytest.runner") is True
    assert is_test_command("rtk python3 -c 'print(1)'") is False
    assert is_test_command("rtk pytest -v") is True



class TestPolyglotTestTampering:
    @pytest.mark.parametrize("path, marker", [
        ("src/test/Fixture.java", "@" + "Disabled"),
        ("FooTests.java", "Assumptions.assumeTrue(false)"),
        ("FooIT.java", "assumeFalse(true)"),
        ("FooTest.kt", "assumeTrue(false)"),
        ("FooSpec.kt", "@" + "Disabled"),
        ("src/feature_test.rs", "#[" + "ignore]"),
    ])
    def test_introduced_markers(self, path, marker):
        check = enforce_mod.check_test_tampering
        assert check(path, {"Replacement": marker}) is not None
        assert check(path, {"Replacement": f'// {marker}\n"{marker}"'}) is None
        assert check(path, {"Target": marker, "Replacement": marker}) is None

    def test_edit_file_edits_are_checked(self):
        marker = "@" + "Disabled"
        for replacement, decision in [("assertEquals(1, result);", "allow"), (marker, "deny")]:
            assert run_hook({"toolCall": {"name": "edit_file", "args": {
                "Path": "FooTest.java",
                "Edits": [{"Target": "old", "Replacement": "new"},
                          {"Target": "assertEquals(0, result);", "Replacement": replacement}],
            }}})["decision"] == decision


class TestAgyFastMcpGuards:
    @pytest.mark.parametrize("entry", [
        {"path": "Fixture.java", "create": "@" + "Disabled"},
        {"path": "Fixture.java", "hunks": [{"target": "old", "replacement": "assumeFalse(true)"}]},
    ])
    def test_apply_edits_checks_relative_test_paths(self, entry):
        result = run_hook({"toolCall": {"name": "mcp_agy-fast_fast_apply_edits", "args": {
            "cwd": "/repo/src/test", "edits": [None, entry],
        }}})
        assert result["decision"] == "deny"
        assert "/repo/src/test/Fixture.java" in result["reason"]

    def test_apply_edits_checks_verify_and_allows_safe_edits(self):
        args = {"edits": [{"path": "tests/test_x.py", "create": "assert result == 5"}], "verify": "pytest"}
        name = "default_api:mcp_agy-fast_fast_apply_edits"
        assert run_hook({"toolCall": {"name": name, "args": args}})["decision"] == "allow"
        args["verify"] = "git clean -fd"
        assert run_hook({"toolCall": {"name": name, "args": args}})["decision"] == "deny"

    @pytest.mark.parametrize("item", ["git reset --hard", {"command": "git reset --hard"}])
    def test_run_checks_checks_every_command(self, item):
        name = "mcp_agy-fast_fast_run_checks"
        assert run_hook({"toolCall": {"name": name, "args": {"commands": ["pytest", item]}}})["decision"] == "deny"
        assert run_hook({"toolCall": {"name": name, "args": {"commands": ["pytest"]}}})["decision"] == "allow"

    @pytest.mark.parametrize("name, server, tool, arguments, decision", [
        ("call_mcp_tool", "agy-fast_fast", "apply_edits", {"verify": "git restore ."}, "deny"),
        ("default_api:call_mcp_tool", "agy-fast", "run_checks", '{"commands":["git reset --hard"]}', "deny"),
        ("call_mcp_tool", "agy-fast", "run_checks", "{invalid", "allow"),
        ("call_mcp_tool", "other-server", "run_checks", {"commands": ["git restore ."]}, "allow"),
    ])
    def test_call_mcp_tool_unwrap(self, name, server, tool, arguments, decision):
        assert run_hook({"toolCall": {"name": name, "args": {
            "ServerName": server, "ToolName": tool, "Arguments": arguments,
        }}})["decision"] == decision


class TestQuoteHeredocAndSuppressionGuard:
    @pytest.mark.parametrize("cmd", [
        "python3 - <<'EOF'\nimport re\nDES = re.compile(r\"git reset --hard|git clean -f|rm -rf /\")\nEOF",
        "python3 -c 's = \"git reset --hard; git checkout .\"'",
        "rg 'git clean -f|git restore .' scripts/",
    ])
    def test_non_shell_heredoc_and_quoted_payloads_allowed(self, cmd):
        res = run_hook({"toolCall": {"name": "run_command", "args": {"CommandLine": cmd}}})
        assert res["decision"] == "allow", res

    @pytest.mark.parametrize("cmd", [
        'bash -c "echo hi && git reset --hard"',
        "sh <<'EOF'\ngit clean -fd\nEOF",
        "ssh -o BatchMode=yes oracle10 'cd /app && git restore .'",
    ])
    def test_shell_wrappers_and_shell_heredocs_denied(self, cmd):
        res = run_hook({"toolCall": {"name": "run_command", "args": {"CommandLine": cmd}}})
        assert res["decision"] == "deny", res

    @pytest.mark.parametrize("cmd", [
        "pytest tests/ || true",
        "rtk go test ./... || true",
        "go build ./... || true",
        "golangci-lint run || true",
        "cargo clippy || :",
        "git merge --no-commit --no-ff origin/master || true",
        'git commit -m "x" || true',
    ])
    def test_error_suppression_on_tests_builds_linters_mutations_denied(self, cmd):
        res = run_hook({"toolCall": {"name": "run_command", "args": {"CommandLine": cmd}}})
        assert res["decision"] == "deny", res
        assert "|| true" in res.get("reason", "")

    @pytest.mark.parametrize("cmd", [
        'rg "foo" src/ || true',
        "grep -q bar file.txt || true",
        "git diff --quiet || true",
        "lsof -i :8080 || true",
        "ssh -o BatchMode=yes oracle10 'docker ps || true'",
    ])
    def test_readonly_probes_with_or_true_allowed(self, cmd):
        res = run_hook({"toolCall": {"name": "run_command", "args": {"CommandLine": cmd}}})
        assert res["decision"] == "allow", res

