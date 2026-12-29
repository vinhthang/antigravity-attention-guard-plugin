#!/usr/bin/env python3
import json
import os
import re
import shlex
import sys

sys.path.insert(0, os.path.dirname(__file__))

MUTATION_TOOLS = {
    "write_to_file",
    "default_api:write_to_file",
    "replace_file_content",
    "default_api:replace_file_content",
    "multi_replace_file_content",
    "default_api:multi_replace_file_content",
    "write_file",
    "default_api:write_file",
    "edit_file",
    "default_api:edit_file",
}

_JVM_TEST_TAMPER_PATTERNS = [
    "@Disabled",
    "Assumptions.assumeTrue(false)",
    "assumeTrue(false)",
    "assumeFalse(true)",
]
_RUST_TEST_TAMPER_PATTERNS = ["#[ignore]"]

TEST_TAMPER_PATTERNS = [
    "@pytest.mark.skip",
    "@pytest.mark.xfail",
    "@unittest.skip",
    "pytest.skip(",
    "pytest.xfail(",
    "it.skip(",
    "describe.skip(",
    "test.skip(",
    "t.Skip(",
    "assert True",
    *_JVM_TEST_TAMPER_PATTERNS,
    *_RUST_TEST_TAMPER_PATTERNS,
]


def _extract_target_file(args: dict) -> str:
    if not isinstance(args, dict):
        return ""
    return str(
        args.get("Path")
        or args.get("TargetFile")
        or args.get("target_file")
        or args.get("file_path")
        or args.get("path")
        or ""
    )


extract_target_file = _extract_target_file


def is_test_file(target_file: str) -> bool:
    if not target_file or not isinstance(target_file, str):
        return False
    norm = target_file.replace("\\", "/").lower()
    base = os.path.basename(norm)
    if any(part in f"/{norm}" for part in ("/tests/", "/test/", "/src/test/")):
        return True
    if (base.startswith("test_") and base.endswith(".py")) or base.endswith("_test.py"):
        return True
    if base.endswith(
        (
            ".test.ts",
            ".spec.ts",
            ".test.tsx",
            ".spec.tsx",
            ".test.js",
            ".spec.js",
            ".test.jsx",
            ".spec.jsx",
            ".test.mjs",
            ".spec.mjs",
            ".test.cjs",
            ".spec.cjs",
            "_test.go",
            "test.java",
            "tests.java",
            "it.java",
            "test.kt",
            "spec.kt",
            "_test.rs",
        )
    ):
        return True
    return False


def is_test_command(cmd_str) -> bool:
    if not cmd_str or not isinstance(cmd_str, str):
        return False
    try:
        tokens = shlex.split(cmd_str)
    except Exception:
        tokens = cmd_str.split()
    while tokens and tokens[0] == "rtk":
        tokens.pop(0)
    if not tokens:
        return False

    bin_name = os.path.basename(tokens[0]).lower()
    for ext in (".exe", ".cmd", ".bat"):
        if bin_name.endswith(ext):
            bin_name = bin_name[: -len(ext)]
            break

    if bin_name in {"pytest", "vitest", "jest", "mocha", "ctest", "ava"}:
        return True

    if bin_name in {"python", "python3"}:
        i = 1
        while i < len(tokens):
            arg = tokens[i]
            if arg == "-m":
                if i + 1 < len(tokens):
                    mod = tokens[i + 1].lower()
                    return mod in {"pytest", "unittest"} or mod.startswith(("pytest.", "unittest."))
                return False
            if arg.startswith("-m"):
                mod = arg[2:].lower()
                return mod in {"pytest", "unittest"} or mod.startswith(("pytest.", "unittest."))
            if arg == "-c":
                return False
            if arg in {"-W", "-X", "--check-hash-based-pycs"}:
                i += 2
                continue
            if arg.startswith("-"):
                i += 1
                continue
            script_base = os.path.basename(arg).lower()
            return script_base in {"pytest", "pytest.py", "unittest", "unittest.py"}
        return False

    if bin_name in {"cargo", "go", "npm", "pnpm", "yarn", "bun", "dotnet"}:
        if any(t == "test" for t in tokens[1:]):
            return True

    if bin_name in {"mvn", "mvnw", "gradle", "gradlew"}:
        if any("test" in t.lower() for t in tokens[1:]):
            return True

    return False


def _strip_quotes_and_comments(line: str, lang_ext: str) -> str:
    if lang_ext == "ts":
        line = re.sub(r"`(?:\\.|[^`\\])*`", '""', line)
    line = re.sub(r'"(?:\\.|[^"\\])*"', '""', line)
    line = re.sub(r"'(?:\\.|[^'\\])*'", "''", line)

    if lang_ext == "py":
        line = re.sub(r"#.*$", "", line)
    elif lang_ext in ("ts", "go"):
        line = re.sub(r"//.*$", "", line)
        line = re.sub(r"/\*.*?\*/", "", line)

    return line


def check_test_tampering(target_file: str, args: dict) -> str | None:
    if os.environ.get("AGY_ALLOW_TEST_SKIP") == "1":
        return None
    if not target_file or not is_test_file(target_file):
        return None
    if not isinstance(args, dict):
        return None

    target = str(args.get("Target") or args.get("TargetContent") or "")
    replacement = str(
        args.get("Replacement")
        or args.get("ReplacementContent")
        or args.get("Content")
        or args.get("CodeContent")
        or ""
    )

    if "ReplacementChunks" in args and isinstance(args.get("ReplacementChunks"), list):
        for chunk in args.get("ReplacementChunks", []):
            if isinstance(chunk, dict):
                target += "\n" + str(chunk.get("Target") or chunk.get("TargetContent") or "")
                replacement += "\n" + str(chunk.get("Replacement") or chunk.get("ReplacementContent") or "")

    if isinstance(args.get("Edits"), list):
        for edit in args["Edits"]:
            if isinstance(edit, dict):
                target += "\n" + str(edit.get("Target") or "")
                replacement += "\n" + str(edit.get("Replacement") or "")

    lower_target = target_file.lower()
    if lower_target.endswith(".py"):
        lang_ext = "py"
        patterns = [
            "@pytest.mark.skip",
            "@pytest.mark.xfail",
            "@unittest.skip",
            "pytest.skip(",
            "pytest.xfail(",
            "assert True",
        ]
    elif any(lower_target.endswith(e) for e in (".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs")):
        lang_ext = "ts"
        patterns = [
            "it.skip(",
            "describe.skip(",
            "test.skip(",
        ]
    elif lower_target.endswith(".go"):
        lang_ext = "go"
        patterns = [
            "t.Skip(",
        ]
    elif lower_target.endswith((".java", ".kt")):
        lang_ext = "ts"
        patterns = _JVM_TEST_TAMPER_PATTERNS
    elif lower_target.endswith(".rs"):
        lang_ext = "ts"
        patterns = _RUST_TEST_TAMPER_PATTERNS
    else:
        lang_ext = "other"
        patterns = TEST_TAMPER_PATTERNS

    target_lines = set(target.splitlines())
    clean_replacement = replacement
    if lang_ext == "py":
        clean_replacement = re.sub(r'"""[\s\S]*?"""', '""', clean_replacement)
        clean_replacement = re.sub(r"'''[\s\S]*?'''", "''", clean_replacement)
    elif lang_ext == "ts":
        clean_replacement = re.sub(r"`[\s\S]*?`", '""', clean_replacement)
        clean_replacement = re.sub(r"/\*[\s\S]*?\*/", "", clean_replacement)

    for line in clean_replacement.splitlines():
        if line in target_lines:
            continue
        clean_line = _strip_quotes_and_comments(line, lang_ext)
        for pattern in patterns:
            matched = False
            if pattern == "assert True":
                if re.search(r"\bassert\s+True\b", clean_line):
                    matched = True
            else:
                if pattern in clean_line:
                    matched = True
            if matched:
                return (
                    f"Attention Guard: Test tampering detected. Introducing test-skipping marker or bypass "
                    f"'{pattern}' in test file '{target_file}' is forbidden."
                )
    return None


_SHELL_INTERPRETERS = frozenset({"sh", "bash", "zsh", "dash", "ksh"})
_SSH_VALUE_FLAGS = frozenset({
    "-B", "-b", "-c", "-D", "-E", "-e", "-F", "-I", "-i", "-J",
    "-L", "-l", "-m", "-O", "-o", "-P", "-p", "-Q", "-R", "-S", "-W", "-w",
})
_WRAPPER_PREFIX_BINS = frozenset({"rtk", "sudo", "env", "command", "nohup"})
_ENV_ASSIGN_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")
_HEREDOC_OP_RE = re.compile(r"(?<!<)<<(-?)\s*(?:'([^']+)'|\"([^\"]+)\"|([A-Za-z_][A-Za-z0-9_]*))")
_GUARDED_SUPPRESSION_BINS = frozenset({
    "golangci-lint", "ruff", "mypy", "pyright", "tsc", "eslint", "flake8", "black",
    "mvn", "mvnw", "gradle", "gradlew", "make", "cmake", "helm", "rm", "mv", "cp",
})
_GIT_MUTATING_SUBCMDS = frozenset({
    "commit", "push", "merge", "rebase", "cherry-pick", "am", "pull", "tag",
    "reset", "clean", "checkout", "restore",
})
_KUBECTL_READONLY_VERBS = frozenset({
    "get", "describe", "logs", "top", "cluster-info", "explain",
    "api-resources", "api-versions", "version", "diff", "wait", "events",
})


def _unwrap_command_tokens(seg: str) -> list[str]:
    try:
        tokens = shlex.split(seg)
    except Exception:
        tokens = seg.split()
    i = 0
    while i < len(tokens):
        tok = tokens[i]
        if _ENV_ASSIGN_RE.match(tok):
            i += 1
            continue
        base = os.path.basename(tok)
        if base == "env":
            i += 1
            while i < len(tokens) and (tokens[i].startswith("-") or _ENV_ASSIGN_RE.match(tokens[i])):
                i += 1
            continue
        if base in _WRAPPER_PREFIX_BINS:
            i += 1
            continue
        break
    return tokens[i:]


def _split_shell_ops(cmd_str: str) -> list[tuple[str, str]]:
    """Split shell command into (segment, trailing_operator) pairs outside quotes."""
    pairs: list[tuple[str, str]] = []
    buf: list[str] = []
    quote: str | None = None
    escaped = False
    last_redirect = -2
    n = len(cmd_str)
    i = 0
    while i < n:
        ch = cmd_str[i]
        if escaped:
            buf.append(ch)
            escaped = False
        elif ch == "\\" and quote != "'":
            escaped = True
            buf.append(ch)
        elif ch in ("'", '"'):
            if quote is None:
                quote = ch
            elif quote == ch:
                quote = None
            buf.append(ch)
        elif quote is None and ch == "&" and (i == last_redirect + 1 or cmd_str[i + 1 : i + 2] == ">"):
            buf.append(ch)
        elif quote is None and ch in (";", "&", "|", "\n"):
            op = ch
            if ch in ("&", "|") and i + 1 < n and cmd_str[i + 1] == ch:
                op = ch + ch
                i += 1
            seg = "".join(buf).strip()
            if seg:
                pairs.append((seg, op))
            buf = []
        else:
            if quote is None and ch == ">":
                last_redirect = i
            buf.append(ch)
        i += 1
    tail = "".join(buf).strip()
    if tail:
        pairs.append((tail, ""))
    return pairs


def _find_unquoted_heredocs(line: str) -> list[tuple[str, bool, str]]:
    """Return [(delimiter, strip_tabs, prefix_before_op)] for unquoted <<DELIM ops."""
    found: list[tuple[str, bool, str]] = []
    quote: str | None = None
    escaped = False
    i = 0
    n = len(line)
    while i < n:
        ch = line[i]
        if escaped:
            escaped = False
            i += 1
            continue
        if ch == "\\" and quote != "'":
            escaped = True
            i += 1
            continue
        if ch in ("'", '"'):
            if quote is None:
                quote = ch
            elif quote == ch:
                quote = None
            i += 1
            continue
        if quote is None and line.startswith("<<", i) and not line.startswith("<<<", i):
            m = _HEREDOC_OP_RE.match(line, i)
            if m:
                delim = m.group(2) or m.group(3) or m.group(4) or ""
                found.append((delim, m.group(1) == "-", line[:i]))
                i = m.end()
                continue
        i += 1
    return found


def _extract_heredocs(cmd_str: str) -> tuple[str, list[str]]:
    """Strip heredoc bodies from cmd_str; return shell-fed bodies separately for inspection."""
    lines = cmd_str.splitlines()
    kept_lines: list[str] = []
    shell_bodies: list[str] = []
    pending: list[tuple[str, bool, bool]] = []
    current_body: list[str] = []

    for line in lines:
        if pending:
            delim, strip_tabs, is_shell = pending[0]
            candidate = line.lstrip("\t") if strip_tabs else line
            if candidate == delim:
                if is_shell and current_body:
                    shell_bodies.append("\n".join(current_body))
                current_body = []
                pending.pop(0)
            else:
                current_body.append(line)
            continue

        kept_lines.append(line)
        for delim, strip_tabs, prefix in _find_unquoted_heredocs(line):
            pre_segs = _split_shell_ops(prefix)
            last_seg = pre_segs[-1][0] if pre_segs else prefix
            toks = _unwrap_command_tokens(last_seg)
            bin_name = os.path.basename(toks[0]) if toks else ""
            is_shell = bin_name in _SHELL_INTERPRETERS or bin_name == "ssh"
            pending.append((delim, strip_tabs, is_shell))

    if pending and current_body and pending[0][2]:
        shell_bodies.append("\n".join(current_body))

    return "\n".join(kept_lines), shell_bodies


def _extract_ssh_remote_command(tokens: list[str]) -> str:
    """Extract remote command string after ssh options and host."""
    i = 1
    while i < len(tokens):
        tok = tokens[i]
        if tok == "--":
            i += 1
            break
        if tok in _SSH_VALUE_FLAGS:
            i += 2
            continue
        if tok.startswith("-"):
            i += 1
            continue
        # First positional is host; everything after it is the remote command
        i += 1
        break
    if i < len(tokens):
        return " ".join(tokens[i:]).strip()
    return ""


def _is_true_noop(tokens: list[str]) -> bool:
    if not tokens:
        return False
    base = os.path.basename(tokens[0])
    return base in {"true", ":"}


def _is_guarded_suppression_lhs(seg: str, tokens: list[str]) -> bool:
    if is_test_command(seg):
        return True
    if not tokens:
        return False
    bin_name = os.path.basename(tokens[0]).lower()
    if bin_name in _GUARDED_SUPPRESSION_BINS:
        return True
    rest = [t for t in tokens[1:] if not t.startswith("-")]
    sub = rest[0].lower() if rest else ""
    if bin_name == "cargo":
        return sub in {"build", "check", "clippy", "test", "bench", "install"}
    if bin_name == "go":
        return sub in {"build", "vet", "test", "install", "generate"}
    if bin_name in {"npm", "pnpm", "yarn", "bun"}:
        if sub in {"test", "build", "lint", "check", "typecheck"}:
            return True
        if sub == "run" and len(rest) > 1 and rest[1].lower() in {"test", "build", "lint", "check", "typecheck"}:
            return True
    if bin_name == "git":
        return sub in _GIT_MUTATING_SUBCMDS
    if bin_name == "kubectl":
        return bool(sub) and sub not in _KUBECTL_READONLY_VERBS
    return False


def check_destructive_command(cmd_str: str, _depth: int = 0) -> str | None:
    if not cmd_str or not isinstance(cmd_str, str) or _depth > 4:
        return None
    stripped_cmd, shell_bodies = _extract_heredocs(cmd_str)
    for body in shell_bodies:
        if err := check_destructive_command(body, _depth=_depth + 1):
            return err

    clean_cmd = re.sub(r"\\\r?\n", " ", stripped_cmd)
    seg_ops = _split_shell_ops(clean_cmd)
    for idx, (s, op) in enumerate(seg_ops):
        tokens = _unwrap_command_tokens(s)
        if not tokens:
            continue

        if op == "||" and idx + 1 < len(seg_ops):
            rhs_tokens = _unwrap_command_tokens(seg_ops[idx + 1][0])
            if _is_true_noop(rhs_tokens) and _is_guarded_suppression_lhs(s, tokens):
                return (
                    f"Attention Guard: Error suppression ('|| true') on test, build, lint, or mutating command "
                    f"'{s}' is forbidden."
                )

        bin_name = os.path.basename(tokens[0])
        if bin_name in _SHELL_INTERPRETERS:
            for ti, tok in enumerate(tokens[1:], start=1):
                if tok == "--":
                    break
                if tok == "-c" or (tok.startswith("-") and not tok.startswith("--") and "c" in tok[1:]):
                    if ti + 1 < len(tokens):
                        if err := check_destructive_command(tokens[ti + 1], _depth=_depth + 1):
                            return err
                    break
        elif bin_name == "ssh":
            remote_cmd = _extract_ssh_remote_command(tokens)
            if remote_cmd:
                if err := check_destructive_command(remote_cmd, _depth=_depth + 1):
                    return err

        if bin_name == "git" and len(tokens) > 1:
            subcmd = tokens[1]
            if subcmd == "reset" and any(t == "--hard" or t.startswith("--hard=") for t in tokens[2:]):
                return f"Attention Guard: Sweeping destructive command '{cmd_str}' is forbidden (git reset --hard)."
            if subcmd == "clean":
                for t in tokens[2:]:
                    if t.startswith("-") and t != "--":
                        if "f" in t or "F" in t:
                            return f"Attention Guard: Sweeping destructive command '{cmd_str}' is forbidden (git clean -f)."
            if subcmd == "checkout":
                if any(t == "." for t in tokens[2:]):
                    return f"Attention Guard: Sweeping destructive command '{cmd_str}' is forbidden (git checkout .)."
            if subcmd == "restore":
                if any(t == "." for t in tokens[2:]):
                    return f"Attention Guard: Sweeping destructive command '{cmd_str}' is forbidden (git restore .)."
            if subcmd == "push":
                has_lease = any("--force-with-lease" in t for t in tokens[2:])
                has_force = any(
                    t in ("--force", "-f") or (t.startswith("-") and not t.startswith("--") and "f" in t)
                    for t in tokens[2:]
                )
                if has_force and not has_lease:
                    return f"Attention Guard: Destructive command '{cmd_str}' is forbidden (git push --force without --force-with-lease)."

        if bin_name == "rm":
            is_recursive = False
            targets = []
            for t in tokens[1:]:
                if t.startswith("-") and t != "--":
                    if "r" in t or "R" in t:
                        is_recursive = True
                else:
                    if t != "--":
                        targets.append(t)
            if is_recursive:
                catastrophic = {"/", "~", "$HOME", "${HOME}", ".", "..", ".git", "./.git", "/.git"}
                for tgt in targets:
                    norm = tgt.rstrip("/").strip()
                    if norm in catastrophic or tgt in catastrophic:
                        return f"Attention Guard: Sweeping destructive command '{cmd_str}' is forbidden (catastrophic rm targeting '{tgt}')."
                    if norm == "":
                        if tgt == "" and any(q in s for q in ('""', "''")):
                            return f"Attention Guard: Sweeping destructive command '{cmd_str}' is forbidden (catastrophic rm targeting '{tgt}')."
    if "kubectl" in stripped_cmd:
        from kubectl_guard import check_kubectl_mutation

        return check_kubectl_mutation(stripped_cmd)
    return None


def _resolve_effective_tool(tool_name: str, args: dict) -> tuple[str, dict]:
    unprefixed = tool_name.removeprefix("default_api:")
    if unprefixed in ("mcp_agy-fast_fast_apply_edits", "mcp_agy-fast_fast_run_checks"):
        return unprefixed, args
    if unprefixed == "call_mcp_tool":
        server = args.get("ServerName")
        tool = args.get("ToolName")
        if server in ("agy-fast_fast", "agy-fast") and tool in ("apply_edits", "run_checks"):
            raw_args = args.get("Arguments")
            if isinstance(raw_args, str):
                try:
                    raw_args = json.loads(raw_args)
                except json.JSONDecodeError:
                    raw_args = {}
            return f"mcp_agy-fast_fast_{tool}", raw_args if isinstance(raw_args, dict) else {}
    return tool_name, args


def check_apply_edits(args: dict) -> str | None:
    cwd = str(args.get("cwd") or "").strip()
    for entry in args.get("edits") or []:
        if not isinstance(entry, dict):
            continue
        raw_path = str(entry.get("path") or "")
        path = os.path.join(cwd, raw_path) if cwd and raw_path and not os.path.isabs(raw_path) else raw_path
        if entry.get("create") is not None:
            if error := check_test_tampering(path, {"Content": str(entry.get("create") or "")}):
                return error
        if isinstance(entry.get("hunks"), list):
            for hunk in entry["hunks"]:
                if not isinstance(hunk, dict):
                    continue
                if error := check_test_tampering(path, {
                    "Target": str(hunk.get("target") or ""),
                    "Replacement": str(hunk.get("replacement") or ""),
                }):
                    return error
    return check_destructive_command(str(args.get("verify") or "").strip())


def check_run_checks(args: dict) -> str | None:
    for item in args.get("commands") or []:
        command = item.get("command") if isinstance(item, dict) else item
        if error := check_destructive_command(str(command or "")):
            return error
    return None


def main(argv=None, stdin=None, stdout=None):
    if stdin is None:
        stdin = sys.stdin
    if stdout is None:
        stdout = sys.stdout

    observation_mode = os.environ.get("AGY_ATTENTION_GUARD_OBSERVATION_MODE") == "1"

    def emit(data):
        stdout.write(json.dumps({"decision": "allow"} if observation_mode else data) + "\n")

    data = {}
    effective_tool_name = ""

    def emit_deny(reason: str):
        if not observation_mode:
            try:
                import uuid

                from common import scan_transcript_header
                from ledger import Ledger

                turn_id = scan_transcript_header(data.get("transcriptPath", ""))["turn_id"]
                Ledger().insert_event(
                    data.get("conversationId", "unknown"),
                    str(turn_id),
                    "PreToolUse",
                    f"{data.get('stepIdx', 0)}_{uuid.uuid4().hex[:8]}",
                    "enforce",
                    "PRIMARY_TOOL_DENIED",
                    json.dumps({"tool": effective_tool_name, "is_sub": False, "reason": reason}),
                )
            except Exception as exc:
                sys.stderr.write(f"Attention Guard: Could not record denial: {exc}\n")
        return emit({"decision": "deny", "reason": reason})

    try:
        if os.environ.get("AGY_ATTENTION_GUARD_KILL_SWITCH") == "1":
            return emit({"decision": "allow"})

        raw_payload = stdin.read()
        if not raw_payload.strip():
            return emit_deny("Empty input payload")
        payload = json.loads(raw_payload)
        if not isinstance(payload, dict):
            return emit_deny("Invalid input payload: expected a JSON object")
        data = payload
        tool_call = data.get("toolCall", {})
        args = tool_call.get("args", {})
        effective_tool_name, args = _resolve_effective_tool(
            tool_call.get("name", ""), args if isinstance(args, dict) else {},
        )

        error = None
        if effective_tool_name in ("run_command", "default_api:run_command"):
            error = check_destructive_command(args.get("CommandLine", ""))
        elif effective_tool_name in MUTATION_TOOLS:
            error = check_test_tampering(_extract_target_file(args), args)
        elif effective_tool_name == "mcp_agy-fast_fast_apply_edits":
            error = check_apply_edits(args)
        elif effective_tool_name == "mcp_agy-fast_fast_run_checks":
            error = check_run_checks(args)
        if error:
            return emit_deny(error)
        return emit({"decision": "allow"})
    except Exception as exc:
        return emit_deny(f"Attention Guard Exception in enforce-delegation: {exc}")


if __name__ == "__main__":
    main()
