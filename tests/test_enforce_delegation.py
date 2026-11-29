#!/usr/bin/env python3
import sys
import os
import io
import json
import pytest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '../scripts')))
from ledger import Ledger
from common import is_subagent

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
    # We must patch the DB_PATH within Ledger, but because it's a default kwarg,
    # we just let Ledger instances pick it up via AGY_APP_DATA_DIR.
    # Actually wait, Ledger sets db_path=DB_PATH at module load.
    # Let's monkeypatch Ledger.__init__ to force use of the tmp_path.
    db_path = os.path.join(str(tmp_path), "attention_guard.db")

    # We also need to reload ledger to pick up the env var
    import ledger
    importlib.reload(ledger)

def run_hook(payload):
    stdin = io.StringIO(json.dumps(payload))
    stdout = io.StringIO()
    enforce_mod.main(argv=["enforce-delegation.py"], stdin=stdin, stdout=stdout)
    return json.loads(stdout.getvalue().strip())

class TestSubagentDetection:
    def test_run_command_allowed_for_primary(self):
        result = run_hook({
            "modelName": "claude-opus-4.6",
            "toolCall": {
                "name": "run_command",
                "args": {"CommandLine": "ls -la"}
            }
        })
        assert result["decision"] == "allow"

    def test_primary_agent_diagnostics_metrics_allowed(self):
        result = run_hook({
            "modelName": "claude-opus-4.6",
            "toolCall": {
                "name": "run_command",
                "args": {"CommandLine": "python3 scripts/diagnostics.py --metrics"}
            }
        })
        assert result["decision"] == "allow"

    def test_primary_agent_write_and_replace_allowed(self):
        res_write = run_hook({
            "modelName": "gemini-3.8-flash",
            "toolCall": {
                "name": "write_to_file",
                "args": {"TargetFile": "/some/repo/file.py", "CodeContent": "print('hello')"}
            }
        })
        assert res_write["decision"] == "allow"

        res_replace = run_hook({
            "modelName": "gemini-3.8-flash",
            "toolCall": {
                "name": "replace_file_content",
                "args": {"TargetFile": "/some/repo/file.py", "TargetContent": "a", "ReplacementContent": "b"}
            }
        })
        assert res_replace["decision"] == "allow"

    def test_subagent_with_token_allowed(self, tmp_path):
        import ledger
        importlib.reload(ledger)
        l = ledger.Ledger()

        token = "1234-abcd"
        with l._get_connection() as conn:
            conn.execute("INSERT INTO tokens (token_id) VALUES (?)", (token,))
        payload = {"token": token, "may_delegate": False, "remaining_depth": 0, "parent_conv_id": "parent", "parent_turn_id": "1"}
        l.insert_event("parent", "1", "PreToolUse", "0", token, "WORK_PREPARED", json.dumps(payload))

        transcript = tmp_path / "transcript.jsonl"
        transcript.write_text(
            '{"source": "USER_EXPLICIT", "type": "USER_INPUT", "content": "Do the task\\n\\n[ANTIGRAVITY_TOKEN:1234-abcd]"}\n'
        )
        data = {"transcriptPath": str(transcript), "modelName": "claude-opus-4.6", "conversationId": "child1"}
        assert is_subagent(data) == (True, False, 0, "parent", "1")

    def test_reused_subagent_multiple_turns(self, tmp_path):
        import importlib
        import ledger
        import common
        importlib.reload(ledger)
        importlib.reload(common)
        l = ledger.Ledger()

        token1 = "1111-aaaa"
        token2 = "2222-bbbb"
        with l._get_connection() as conn:
            conn.execute("INSERT INTO tokens (token_id) VALUES (?)", (token1,))
            conn.execute("INSERT INTO tokens (token_id) VALUES (?)", (token2,))
        payload1 = {"token": token1, "may_delegate": False, "remaining_depth": 0, "parent_conv_id": "parent", "parent_turn_id": "1"}
        payload2 = {"token": token2, "may_delegate": True, "remaining_depth": 1, "parent_conv_id": "parent", "parent_turn_id": "2"}
        l.insert_event("parent", "1", "PreToolUse", "0", token1, "WORK_PREPARED", json.dumps(payload1))
        l.insert_event("parent", "2", "PreToolUse", "0", token2, "WORK_PREPARED", json.dumps(payload2))

        transcript = tmp_path / "transcript.jsonl"
        transcript.write_text(
            '{"source": "USER_EXPLICIT", "type": "USER_INPUT", "content": "First task [ANTIGRAVITY_TOKEN:1111-aaaa]"}\n'
            '{"source": "MODEL", "type": "PLANNER_RESPONSE", "content": "Done task 1"}\n'
            '{"source": "USER_EXPLICIT", "type": "USER_INPUT", "content": "Follow-up reused task [ANTIGRAVITY_TOKEN:2222-bbbb]"}\n'
        )
        data = {"transcriptPath": str(transcript), "modelName": "claude-opus-4.6", "conversationId": "reused_child"}
        # Should detect the most recent token (2222-bbbb) and return its metadata
        assert common.is_subagent(data) == (True, True, 1, "parent", "2")

    def test_subagent_with_invalid_token_blocked(self, tmp_path):
        transcript = tmp_path / "transcript.jsonl"
        transcript.write_text(
            '{"source": "USER_EXPLICIT", "type": "USER_INPUT", "content": "Do the task\\n\\n[ANTIGRAVITY_TOKEN:1234-abcd]"}\n'
        )
        data = {"transcriptPath": str(transcript), "modelName": "claude-opus-4.6"}
        assert is_subagent(data) == (False, False, 0, None, None)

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

    def test_subagent_blocked_from_delegating(self, tmp_path):
        import ledger
        importlib.reload(ledger)
        l = ledger.Ledger()

        token = "1234-abcd"
        with l._get_connection() as conn:
            conn.execute("INSERT INTO tokens (token_id) VALUES (?)", (token,))
        payload = {"token": token, "may_delegate": False, "remaining_depth": 0, "parent_conv_id": "parent", "parent_turn_id": "1"}
        l.insert_event("parent", "1", "PreToolUse", "0", token, "WORK_PREPARED", json.dumps(payload))

        transcript = tmp_path / "transcript.jsonl"
        transcript.write_text('{"source": "USER_EXPLICIT", "type": "USER_INPUT", "content": "Do the task\\n\\n[ANTIGRAVITY_TOKEN:1234-abcd]"}\n')

        data = {
            "transcriptPath": str(transcript),
            "toolCall": {"name": "invoke_subagent"}
        }

        result = run_hook(data)
        assert result.get("decision") == "deny"

class TestCoordinatorDelegation:
    def test_coordinator_can_delegate(self, tmp_path):
        import ledger
        importlib.reload(ledger)
        l = ledger.Ledger()

        token = "a1b2c3d4-4321"
        with l._get_connection() as conn:
            conn.execute("INSERT INTO tokens (token_id) VALUES (?)", (token,))
        payload = {"token": token, "may_delegate": True, "remaining_depth": 1, "parent_conv_id": "parent", "parent_turn_id": "1"}
        l.insert_event("parent", "1", "PreToolUse", "0", token, "WORK_PREPARED", json.dumps(payload))

        transcript = tmp_path / "transcript.jsonl"
        transcript.write_text(f'{{"source": "USER_EXPLICIT", "type": "USER_INPUT", "content": "Do the task\\n\\n[ANTIGRAVITY_TOKEN:{token}]"}}\n')

        data = {
            "transcriptPath": str(transcript),
            "toolCall": {"name": "invoke_subagent", "args": {}}
        }

        result = run_hook(data)
        assert result.get("decision") == "allow"


class TestSubagentInvocationAllowed:
    def test_invoke_subagent_allowed_for_any_role(self):
        for role in ["Task Executor", "Implementer", "Unit Tester", "Architect"]:
            payload = {
                "modelName": "claude-opus-4.6",
                "toolCall": {
                    "name": "invoke_subagent",
                    "args": {
                        "Subagents": [{"Role": role, "TypeName": "flash", "Prompt": "Do work"}]
                    }
                }
            }
            res = run_hook(payload)
            assert res["decision"] == "allow"

    def test_manage_subagents_unconditional_allowed(self):
        payload = {
            "modelName": "claude-opus-4.6",
            "toolCall": {
                "name": "manage_subagents",
                "args": {"Action": "list"}
            }
        }
        res = run_hook(payload)
        assert res["decision"] == "allow"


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


class TestPolyglotTestTampering:
    @pytest.mark.parametrize(
        "target_file,content",
        [
            ("src/test/java/com/axon/AlertIntegrationTest.java", '@Disabled("flaky")\nvoid testX() {}'),
            ("src/test/java/com/axon/AlertTest.java", "Assumptions.assumeTrue(false);\n"),
            ("src/test/kotlin/com/axon/RouterSpec.kt", '@Disabled("later")\nfun testY() {}'),
            ("src/lib_test.rs", "#[ignore]\nfn skipped_case() {}\n"),
        ],
    )
    def test_java_kotlin_rust_skip_markers_denied(self, target_file, content):
        res = run_hook({
            "modelName": "gemini-4-neon",
            "toolCall": {
                "name": "write_file",
                "args": {"Path": target_file, "Content": content},
            },
        })
        assert res["decision"] == "deny"

    def test_java_comment_mentioning_disabled_is_allowed(self):
        res = run_hook({
            "modelName": "gemini-4-neon",
            "toolCall": {
                "name": "write_file",
                "args": {
                    "Path": "src/test/java/com/axon/AlertUnitTest.java",
                    "Content": "// Never use @Disabled here\n@Test void ok() {}\n",
                },
            },
        })
        assert res["decision"] == "allow"

