import builtins
import io
import json
import subprocess
import sys
import time
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = REPO_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import grill_plan_stop_guard as stop_guard


def _run_in_process(payload: dict) -> dict:
    stdout = io.StringIO()
    rc = stop_guard.main(stdin=io.StringIO(json.dumps(payload)), stdout=stdout)
    assert rc == 0
    return json.loads(stdout.getvalue())


def _write_transcript(path: Path, steps: list[dict]) -> Path:
    path.write_text("\n".join(json.dumps(step) for step in steps) + "\n", encoding="utf-8")
    return path


def _base_payload(transcript_path: Path, last_user_input: str, **overrides) -> dict:
    payload = {
        "conversationId": "conv-1",
        "transcriptPath": str(transcript_path),
        "lastUserInput": last_user_input,
        "terminationReason": "NO_TOOL_CALL",
        "fullyIdle": True,
        "continuationActive": False,
        "executionNum": 0,
    }
    payload.update(overrides)
    return payload


def test_tp1_explicit_grill_me_plan_audit_without_ask_question(tmp_path):
    user_text = "<USER_REQUEST>\n/grill-me /plan let have a full review\n</USER_REQUEST>\n<GRILL_ME>...</GRILL_ME><PLAN>...</PLAN>"
    tp = _write_transcript(
        tmp_path / "transcript.jsonl",
        [
            {"type": "USER_INPUT", "step_index": 0, "content": user_text},
            {"type": "PLANNER_RESPONSE", "step_index": 1, "tool_calls": [{"name": "read_file", "args": {}}]},
            {"type": "GENERIC", "step_index": 2, "content": "file contents"},
            {
                "type": "PLANNER_RESPONSE",
                "step_index": 3,
                "content": (
                    "### Codebase Audit\n\n1. Broad walk.\n\n"
                    "Let's walk through the design decisions one at a time, starting with **what we put on the wire**."
                ),
            },
        ],
    )
    res = _run_in_process(_base_payload(tp, "/grill-me /plan let have a full review"))
    assert res["decision"] == "continue"
    assert "ask_question" in res["reason"]
    assert set(res.keys()) == {"decision", "reason"}

    # Non-dangling prose on /grill-me with 0 ask_question (only read_file) still rescues via ask_count == 0
    tp_neutral = _write_transcript(
        tmp_path / "transcript_neutral.jsonl",
        [
            {"type": "USER_INPUT", "step_index": 0, "content": user_text},
            {"type": "PLANNER_RESPONSE", "step_index": 1, "tool_calls": [{"name": "read_file", "args": {}}]},
            {"type": "GENERIC", "step_index": 2, "content": "ok"},
            {"type": "PLANNER_RESPONSE", "step_index": 3, "content": "Audited the module layout and metrics."},
        ],
    )
    res_neutral = _run_in_process(_base_payload(tp_neutral, "/grill-me /plan let have a full review"))
    assert res_neutral["decision"] == "continue"
    assert "has not called ask_question yet" in res_neutral["reason"]

    # Once ask_question HAS run in the turn, neutral non-dangling prose is allowed to stop
    tp_after_ask = _write_transcript(
        tmp_path / "transcript_after_ask.jsonl",
        [
            {"type": "USER_INPUT", "step_index": 0, "content": user_text},
            {"type": "PLANNER_RESPONSE", "step_index": 1, "tool_calls": [{"name": "ask_question", "args": {}}]},
            {"type": "GENERIC", "step_index": 2, "content": "A1: done"},
            {"type": "PLANNER_RESPONSE", "step_index": 3, "content": "Recorded your preference."},
        ],
    )
    assert _run_in_process(_base_payload(tp_after_ask, "/grill-me /plan let have a full review")) == {"decision": ""}


def test_tp2_resumed_grill_me_session_apology_without_tool_call(tmp_path):
    first_user = "<USER_REQUEST>\n/grill-me /plan review walk\n</USER_REQUEST>\n<GRILL_ME>...</GRILL_ME>"
    followup_user = "<USER_REQUEST>\nwhy there is no grill-me and the plan?\n</USER_REQUEST>"
    tp = _write_transcript(
        tmp_path / "transcript.jsonl",
        [
            {"type": "USER_INPUT", "step_index": 0, "content": first_user},
            {"type": "PLANNER_RESPONSE", "step_index": 1, "content": "Let's walk through the design decisions one at a time."},
            {"type": "USER_INPUT", "step_index": 2, "content": followup_user},
            {
                "type": "PLANNER_RESPONSE",
                "step_index": 3,
                "content": (
                    "My mistake — I emitted the codebase audit text without attaching the first `ask_question` tool call. "
                    "Let's run the `/grill-me` interview now (one decision at a time) and compile the approved decisions "
                    "into the implementation plan right after."
                ),
            },
        ],
    )
    res = _run_in_process(_base_payload(tp, "why there is no grill-me and the plan?"))
    assert res["decision"] == "continue"
    assert "ask_question" in res["reason"]


def test_tp3_mid_interview_dangling_colon_rescued(tmp_path):
    user_text = "<USER_REQUEST>\n/grill-me continue\n</USER_REQUEST>\n<GRILL_ME>...</GRILL_ME>"
    tp = _write_transcript(
        tmp_path / "transcript.jsonl",
        [
            {"type": "USER_INPUT", "step_index": 0, "content": user_text},
            {"type": "PLANNER_RESPONSE", "step_index": 1, "tool_calls": [{"name": "ask_question", "args": {}}]},
            {"type": "GENERIC", "step_index": 2, "content": "A1: config flag"},
            {
                "type": "PLANNER_RESPONSE",
                "step_index": 3,
                "content": (
                    "An atomic pointer costs ~0.3 ns.\n\n"
                    "With that trade-off in mind, let's lock in how you want the debug flag controlled before choosing the Redis data layout:"
                ),
            },
        ],
    )
    res = _run_in_process(_base_payload(tp, "/grill-me continue"))
    assert res["decision"] == "continue"
    assert "ask_question" in res["reason"]


def test_tp4_explicit_plan_dangling_colon_rescued(tmp_path):
    user_text = "<USER_REQUEST>\n/plan refactor scheduler\n</USER_REQUEST>\n<PLAN>...</PLAN>"
    tp = _write_transcript(
        tmp_path / "transcript.jsonl",
        [
            {"type": "USER_INPUT", "step_index": 0, "content": user_text},
            {
                "type": "PLANNER_RESPONSE",
                "step_index": 1,
                "content": "Before drafting the plan, let's clarify the persistence model:",
            },
        ],
    )
    res = _run_in_process(_base_payload(tp, "/plan refactor scheduler"))
    assert res["decision"] == "continue"


def test_tn5_non_grill_non_plan_does_not_open_transcript(tmp_path, monkeypatch):
    tp = tmp_path / "transcript.jsonl"
    _write_transcript(
        tp,
        [
            {"type": "USER_INPUT", "step_index": 0, "content": "audit why grill-me and plan do not work?"},
            {"type": "PLANNER_RESPONSE", "step_index": 1, "content": "Let's walk through the design decisions:"},
        ],
    )

    # Bare "grill-me" without prior /grill-me in session returns {"decision": ""}
    assert _run_in_process(_base_payload(tp, "audit why grill-me and plan do not work?")) == {"decision": ""}

    def forbidden_open(*args, **kwargs):
        pytest.fail("Stop guard opened transcriptPath on non-/grill-me, non-/plan turn")

    monkeypatch.setattr(builtins, "open", forbidden_open)
    for text in [
        "Fix failing unit test",
        "review this merge request",
    ]:
        res = _run_in_process(_base_payload(tp, text))
        assert res == {"decision": ""}


def test_tn6_completed_plan_asking_for_proceed_or_goal_complete_stops(tmp_path):
    user_text = "<USER_REQUEST>\n/grill-me /plan refactor\n</USER_REQUEST>\n<GRILL_ME>...</GRILL_ME><PLAN>...</PLAN>"
    for ending in [
        "## Implementation Plan\n\nReply **Proceed** to approve this plan and start execution.",
        "## Implementation Plan\n\nDone.\n\n<!-- GOAL_COMPLETE -->",
    ]:
        tp = _write_transcript(
            tmp_path / "transcript.jsonl",
            [
                {"type": "USER_INPUT", "step_index": 0, "content": user_text},
                {"type": "PLANNER_RESPONSE", "step_index": 1, "tool_calls": [{"name": "ask_question", "args": {}}]},
                {"type": "GENERIC", "step_index": 2, "content": "A1: option 1"},
                {"type": "PLANNER_RESPONSE", "step_index": 3, "content": ending},
            ],
        )
        assert _run_in_process(_base_payload(tp, "/grill-me /plan refactor")) == {"decision": ""}


def test_tn7_plain_question_mark_ending_allows_stop(tmp_path):
    user_text = "<USER_REQUEST>\n/plan check status\n</USER_REQUEST>\n<PLAN>...</PLAN>"
    tp = _write_transcript(
        tmp_path / "transcript.jsonl",
        [
            {"type": "USER_INPUT", "step_index": 0, "content": user_text},
            {"type": "PLANNER_RESPONSE", "step_index": 1, "content": "I audited both files.\n\nWant me to implement those two fixes?"},
        ],
    )
    assert _run_in_process(_base_payload(tp, "/plan check status")) == {"decision": ""}


def test_tn8_execution_mode_plan_mode_off_allows_stop(tmp_path):
    user_text = "<USER_REQUEST>\n/grill-me /plan refactor\n</USER_REQUEST>\n<GRILL_ME>...</GRILL_ME><PLAN>...</PLAN>"
    tp = _write_transcript(
        tmp_path / "transcript.jsonl",
        [
            {"type": "USER_INPUT", "step_index": 0, "content": user_text},
            {"type": "SYSTEM_MESSAGE", "step_index": 1, "content": "Plan mode is off: this turn runs on the execution model."},
            {"type": "PLANNER_RESPONSE", "step_index": 2, "content": "Applied changes:"},
        ],
    )
    assert _run_in_process(_base_payload(tp, "/grill-me /plan refactor")) == {"decision": ""}


def test_tn9_non_idle_or_non_no_tool_call_or_active_tool_calls_allows_stop(tmp_path):
    user_text = "<USER_REQUEST>\n/grill-me test\n</USER_REQUEST>\n<GRILL_ME>...</GRILL_ME>"
    tp = _write_transcript(
        tmp_path / "transcript.jsonl",
        [
            {"type": "USER_INPUT", "step_index": 0, "content": user_text},
            {"type": "PLANNER_RESPONSE", "step_index": 1, "content": "Let's walk through the design decisions one at a time."},
        ],
    )
    assert _run_in_process(_base_payload(tp, "/grill-me test", fullyIdle=False)) == {"decision": ""}
    for reason in ("USER_CANCELED", "ERROR", "MAX_INVOCATIONS"):
        assert _run_in_process(_base_payload(tp, "/grill-me test", terminationReason=reason)) == {"decision": ""}

    tp_with_tool = _write_transcript(
        tmp_path / "transcript_tool.jsonl",
        [
            {"type": "USER_INPUT", "step_index": 0, "content": user_text},
            {
                "type": "PLANNER_RESPONSE",
                "step_index": 1,
                "content": "Let's walk through the design decisions:",
                "tool_calls": [{"name": "ask_question", "args": {}}],
            },
        ],
    )
    assert _run_in_process(_base_payload(tp_with_tool, "/grill-me test")) == {"decision": ""}


def test_tn10_anti_loop_fence(tmp_path):
    user_text = "<USER_REQUEST>\n/grill-me test\n</USER_REQUEST>\n<GRILL_ME>...</GRILL_ME>"
    # Case A: executionNum >= 3 always stops
    tp = _write_transcript(
        tmp_path / "tp_max.jsonl",
        [
            {"type": "USER_INPUT", "step_index": 0, "content": user_text},
            {"type": "PLANNER_RESPONSE", "step_index": 1, "content": "Let's walk through the design decisions:"},
            {"type": "GENERIC", "step_index": 2, "content": "A1: ok"},
            {"type": "PLANNER_RESPONSE", "step_index": 3, "content": "Next:"},
        ],
    )
    assert _run_in_process(_base_payload(tp, "/grill-me test", continuationActive=True, executionNum=3)) == {"decision": ""}

    # Case B: continuationActive=True with zero GENERIC steps between consecutive PLANNER_RESPONSEs stops
    tp_ignored = _write_transcript(
        tmp_path / "tp_ignored.jsonl",
        [
            {"type": "USER_INPUT", "step_index": 0, "content": user_text},
            {"type": "PLANNER_RESPONSE", "step_index": 1, "content": "Let's walk through the design decisions:"},
            {"type": "SYSTEM_MESSAGE", "step_index": 2, "content": "Call ask_question now."},
            {"type": "PLANNER_RESPONSE", "step_index": 3, "content": "Still emitting prose without tool calls:"},
        ],
    )
    assert _run_in_process(_base_payload(tp_ignored, "/grill-me test", continuationActive=True, executionNum=1)) == {"decision": ""}

    # Case C: continuationActive=True (executionNum=1) with a GENERIC tool result in between DOES rescue
    tp_rescued = _write_transcript(
        tmp_path / "tp_rescued.jsonl",
        [
            {"type": "USER_INPUT", "step_index": 0, "content": user_text},
            {"type": "PLANNER_RESPONSE", "step_index": 1, "content": "Audit"},
            {"type": "PLANNER_RESPONSE", "step_index": 2, "tool_calls": [{"name": "ask_question", "args": {}}]},
            {"type": "GENERIC", "step_index": 3, "content": "A1: yes"},
            {
                "type": "PLANNER_RESPONSE",
                "step_index": 4,
                "content": "With that locked, let's choose the Redis schema:",
            },
        ],
    )
    res = _run_in_process(_base_payload(tp_rescued, "/grill-me test", continuationActive=True, executionNum=1))
    assert res["decision"] == "continue"


def test_tn11_env_flags_malformed_and_subprocess_cli(tmp_path, monkeypatch):
    user_text = "<USER_REQUEST>\n/grill-me test\n</USER_REQUEST>\n<GRILL_ME>...</GRILL_ME>"
    tp = _write_transcript(
        tmp_path / "transcript.jsonl",
        [
            {"type": "USER_INPUT", "step_index": 0, "content": user_text},
            {"type": "PLANNER_RESPONSE", "step_index": 1, "content": "Let's walk through the design decisions one at a time."},
        ],
    )

    monkeypatch.setenv("AGY_ATTENTION_GUARD_KILL_SWITCH", "1")
    assert _run_in_process(_base_payload(tp, "/grill-me test")) == {"decision": ""}
    monkeypatch.delenv("AGY_ATTENTION_GUARD_KILL_SWITCH")

    monkeypatch.setenv("AGY_ATTENTION_GUARD_OBSERVATION_MODE", "1")
    assert _run_in_process(_base_payload(tp, "/grill-me test")) == {"decision": ""}
    monkeypatch.delenv("AGY_ATTENTION_GUARD_OBSERVATION_MODE")

    for bad_stdin in ["", "{not json", "[]"]:
        stdout = io.StringIO()
        assert stop_guard.main(stdin=io.StringIO(bad_stdin), stdout=stdout) == 0
        assert json.loads(stdout.getvalue()) == {"decision": ""}

    assert _run_in_process(_base_payload(tmp_path / "missing.jsonl", "/grill-me test")) == {"decision": ""}

    proc = subprocess.run(
        [sys.executable, str(SCRIPTS_DIR / "grill_plan_stop_guard.py")],
        input=json.dumps(_base_payload(tp, "/grill-me test")),
        capture_output=True,
        text=True,
        check=True,
    )
    assert json.loads(proc.stdout)["decision"] == "continue"


def test_tn12_large_transcript_bounded_tail_latency(tmp_path):
    tp = tmp_path / "large_transcript.jsonl"
    padding = ('{"type":"GENERIC","content":"' + ("x" * 3150) + '"}\n') * 1100
    tail_steps = "\n".join([
        json.dumps({"type": "USER_INPUT", "step_index": 1101, "content": "/grill-me audit"}),
        json.dumps({"type": "PLANNER_RESPONSE", "step_index": 1102, "content": "Let's walk through the design decisions one at a time."}),
    ]) + "\n"
    tp.write_text(padding + tail_steps, encoding="utf-8")
    assert tp.stat().st_size >= 3_200_000

    payload = _base_payload(tp, "/grill-me audit")
    timings = []
    for _ in range(5):
        stdout = io.StringIO()
        start = time.process_time()
        stop_guard.main(stdin=io.StringIO(json.dumps(payload)), stdout=stdout)
        timings.append(time.process_time() - start)
        assert json.loads(stdout.getvalue())["decision"] == "continue"

    assert sorted(timings)[2] < 0.020, timings
