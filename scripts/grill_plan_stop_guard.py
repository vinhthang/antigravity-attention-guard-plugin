#!/usr/bin/env python3
"""Stop hook guard to recover premature /grill-me and /plan NO_TOOL_CALL stops."""

from __future__ import annotations

import json
import os
import re
import sys

TAIL_MAX_BYTES = 262144
MAX_CONTINUATIONS = 3

SLASH_GRILL_RE = re.compile(r"(?:^|[\s\"'`(])/grill-me\b|<GRILL_ME>", re.IGNORECASE)
SLASH_PLAN_RE = re.compile(r"(?:^|[\s\"'`(])/plan\b|<PLAN>", re.IGNORECASE)
APPROVAL_RE = re.compile(
    r"(?:reply|respond|type|say|click|confirm)\b[^\n]{0,100}\bproceed\b"
    r"|\bproceed\b[^\n]{0,100}(?:to\s+(?:approve|begin|start|execute|kick\s+off|publish)"
    r"|when(?:ever)?\s+(?:you(?:'re|\s+are)\s+)?ready)",
    re.IGNORECASE,
)
LEAD_IN_RE = re.compile(
    r"walk(?:ing)?\s+through\s+(?:the\s+)?(?:design\s+)?(?:decisions|questions|branches|options|choices)"
    r"|\bone\s+(?:at\s+a\s+time|by\s+one|(?:decision|question)\s+at\s+a\s+time)\b"
    r"|\blet'?s\s+(?:lock\s+in|start\s+with|begin\s+with|clarify|align\s+on|run\s+the\s+`?/?grill-me`?\s+interview)\b"
    r"|\b(?:first|next)\s*(?:decision|question)?\s*:\s*\*\*",
    re.IGNORECASE,
)

_GRILL_NO_ASK_REASON = (
    "Active /grill-me interview has not called ask_question yet. "
    "Call ask_question now with zero lead-in prose (put brief context inside questions[0].question)."
)
_DANGLING_LEAD_IN_REASON = (
    "Turn ended on a lead-in prompt without calling ask_question. "
    "Call ask_question now with zero lead-in prose (put brief context inside questions[0].question)."
)


def _read_tail_steps(transcript_path: str, max_bytes: int = TAIL_MAX_BYTES) -> list[dict]:
    if not transcript_path or not os.path.isfile(transcript_path):
        return []
    try:
        with open(transcript_path, "rb") as fh:
            fh.seek(0, os.SEEK_END)
            file_size = fh.tell()
            offset = max(0, file_size - max_bytes)
            fh.seek(offset)
            raw_bytes = fh.read()
    except OSError:
        return []

    text = raw_bytes.decode("utf-8", errors="replace")
    if offset > 0:
        newline_idx = text.find("\n")
        if newline_idx == -1:
            return []
        text = text[newline_idx + 1 :]

    steps: list[dict] = []
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        try:
            obj = json.loads(stripped)
        except json.JSONDecodeError:
            continue
        if isinstance(obj, dict):
            steps.append(obj)
    return steps


def _extract_turn_context(steps: list[dict], last_user_input: str) -> tuple[list[dict], bool, str]:
    user_indices = [i for i, step in enumerate(steps) if step.get("type") == "USER_INPUT"]
    if user_indices:
        last_u_idx = user_indices[-1]
        turn_steps = steps[last_u_idx:]
        had_prior_slash_grill = any(
            bool(SLASH_GRILL_RE.search(str(steps[i].get("content") or "")))
            for i in user_indices[:-1]
        )
        turn_user_text = str(turn_steps[0].get("content") or "")
    else:
        turn_steps = steps
        had_prior_slash_grill = False
        turn_user_text = last_user_input
    return turn_steps, had_prior_slash_grill, turn_user_text


def _is_plan_mode_active(turn_steps: list[dict], upto_idx: int) -> bool:
    plan_mode = True
    for step in turn_steps[:upto_idx]:
        if step.get("type") == "SYSTEM_MESSAGE":
            msg = str(step.get("content") or "")
            if "Plan mode is off:" in msg:
                plan_mode = False
            elif "Plan mode is on:" in msg:
                plan_mode = True
    return plan_mode


def evaluate_stop_payload(payload: dict) -> dict:
    """Evaluate a Stop hook payload and return a StopHookResult dict."""
    if not isinstance(payload, dict):
        return {"decision": ""}
    if os.environ.get("AGY_ATTENTION_GUARD_KILL_SWITCH") == "1":
        return {"decision": ""}
    if os.environ.get("AGY_ATTENTION_GUARD_OBSERVATION_MODE") == "1":
        return {"decision": ""}
    if payload.get("terminationReason") != "NO_TOOL_CALL":
        return {"decision": ""}
    if payload.get("fullyIdle") is False:
        return {"decision": ""}

    try:
        exec_num = int(payload.get("executionNum", 0) or 0)
    except (TypeError, ValueError):
        exec_num = 0
    if exec_num >= MAX_CONTINUATIONS:
        return {"decision": ""}

    last_user = str(payload.get("lastUserInput") or "")
    if last_user and not (
        SLASH_GRILL_RE.search(last_user)
        or SLASH_PLAN_RE.search(last_user)
        or "grill-me" in last_user.lower()
    ):
        return {"decision": ""}

    steps = _read_tail_steps(str(payload.get("transcriptPath") or ""))
    if not steps:
        return {"decision": ""}

    turn_steps, had_prior_slash_grill, turn_user_text = _extract_turn_context(steps, last_user)
    explicit_grill = bool(SLASH_GRILL_RE.search(turn_user_text) or SLASH_GRILL_RE.search(last_user))
    explicit_plan = bool(SLASH_PLAN_RE.search(turn_user_text) or SLASH_PLAN_RE.search(last_user))
    resumed_grill = had_prior_slash_grill and (
        "grill-me" in turn_user_text.lower() or "grill-me" in last_user.lower()
    )
    if not (explicit_grill or explicit_plan or resumed_grill):
        return {"decision": ""}

    planner_indices = [i for i, step in enumerate(turn_steps) if step.get("type") == "PLANNER_RESPONSE"]
    if not planner_indices:
        return {"decision": ""}

    last_idx = planner_indices[-1]
    last_planner = turn_steps[last_idx]
    if last_planner.get("tool_calls"):
        return {"decision": ""}

    if bool(payload.get("continuationActive")) or exec_num > 0:
        if len(planner_indices) < 2:
            return {"decision": ""}
        prev_idx = planner_indices[-2]
        if not any(step.get("type") == "GENERIC" for step in turn_steps[prev_idx + 1 : last_idx]):
            return {"decision": ""}

    if not _is_plan_mode_active(turn_steps, last_idx):
        return {"decision": ""}

    content = str(last_planner.get("content") or "").strip()
    if not content:
        return {"decision": ""}
    if "<!-- goal_complete -->" in content.lower() or APPROVAL_RE.search(content[-600:]):
        return {"decision": ""}

    last_para = content.rsplit("\n\n", 1)[-1].strip()
    if last_para.endswith("?"):
        return {"decision": ""}

    ask_count = sum(
        1
        for idx in planner_indices
        if any(
            isinstance(tc, dict) and tc.get("name") == "ask_question"
            for tc in (turn_steps[idx].get("tool_calls") or [])
        )
    )
    dangling = last_para.endswith(":") or bool(LEAD_IN_RE.search(last_para))

    if explicit_grill and ask_count == 0:
        return {"decision": "continue", "reason": _GRILL_NO_ASK_REASON}
    if (explicit_grill or explicit_plan or resumed_grill) and dangling:
        return {"decision": "continue", "reason": _DANGLING_LEAD_IN_REASON}
    return {"decision": ""}


def main(argv=None, stdin=None, stdout=None) -> int:
    """CLI entrypoint reading Stop hook JSON on stdin and writing JSON to stdout."""
    _ = argv
    if stdin is None:
        stdin = sys.stdin
    if stdout is None:
        stdout = sys.stdout
    try:
        raw = stdin.read()
        payload = json.loads(raw) if raw.strip() else {}
    except Exception:
        payload = {}
    try:
        result = evaluate_stop_payload(payload if isinstance(payload, dict) else {})
    except Exception:
        result = {"decision": ""}
    stdout.write(json.dumps(result) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
