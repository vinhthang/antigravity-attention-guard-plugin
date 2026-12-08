import sys
import os
import json
import re

def is_markdown_file(file_path):
    if not file_path or not isinstance(file_path, str):
        return False
    path_lower = file_path.lower()
    return path_lower.endswith(".md") or path_lower.endswith(".markdown")

def scan_transcript_header(transcript_path: str, max_lines: int = 10) -> dict:
    turn_id = 0
    lines_scanned = 0
    if transcript_path and os.path.exists(transcript_path):
        try:
            with open(transcript_path, encoding="utf-8", errors="replace") as transcript:
                while lines_scanned < max_lines:
                    raw = transcript.readline(65536)
                    if not raw:
                        break
                    lines_scanned += 1
                    if len(raw) == 65536 and not raw.endswith("\n"):
                        if lines_scanned < max_lines:
                            for chunk in iter(lambda: transcript.readline(65536), ""):
                                if chunk.endswith("\n"):
                                    break
                        continue
                    try:
                        step = json.loads(raw)
                    except json.JSONDecodeError:
                        continue
                    if (
                        isinstance(step, dict)
                        and step.get("type") == "USER_INPUT"
                        and str(step.get("source", "USER")).startswith("USER")
                    ):
                        turn_id = step.get("step_index", turn_id)
        except OSError as exc:
            sys.stderr.write(f"Warning in scan_transcript_header: {exc}\n")
    return {"turn_id": turn_id, "lines_scanned": lines_scanned}


def validate_no_raw_log_dump(text: str) -> tuple[bool, str | None]:
    if not isinstance(text, str) or not text:
        return True, None
    if re.search(r"\x1b\[", text):
        return (
            False,
            "Attention Guard: Raw ANSI escape sequence detected in send_message; summarize cleanly without terminal logs.",
        )
    tb_frames = re.findall(r'File "[^"]+", line \d+', text)
    if len(tb_frames) >= 4:
        return (
            False,
            f"Attention Guard: Raw traceback ({len(tb_frames)} traceback frames detected) in send_message; summarize root cause concisely.",
        )
    if "=== test session starts ===" in text and len(text) > 2000:
        return (
            False,
            "Attention Guard: Raw pytest output ('=== test session starts ===' > 2,000 chars) detected in send_message; report concise test counts instead.",
        )
    return True, None
