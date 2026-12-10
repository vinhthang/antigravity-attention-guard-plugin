#!/usr/bin/env python3
"""Policy-driven PreToolUse kubectl mutation guard (REQ-047)."""

import json
import os
import re
import shlex
from collections.abc import Iterator
from typing import Optional

DEFAULT_CONFIG_PATH = os.path.expanduser("~/.gemini/config/kubectl-guard.json")

_WRAPPER_BINS = frozenset({"rtk", "sudo", "env", "command", "nohup"})

_VALUE_FLAGS = frozenset(
    {
        "-n",
        "--namespace",
        "--context",
        "--kubeconfig",
        "-s",
        "--server",
        "-o",
        "--output",
        "-l",
        "--selector",
        "--field-selector",
        "--request-timeout",
        "-v",
        "--v",
        "--cluster",
        "--user",
        "--token",
        "--as",
        "--as-group",
        "--cache-dir",
        "-f",
        "--filename",
        "-c",
        "--container",
        "-p",
        "--patch",
    }
)

_READONLY_VERBS = frozenset(
    {
        "get",
        "describe",
        "logs",
        "top",
        "cluster-info",
        "explain",
        "api-resources",
        "api-versions",
        "version",
        "diff",
        "wait",
        "events",
        "port-forward",
    }
)

_READONLY_COMPOUND = {
    "rollout": frozenset({"status", "history"}),
    "config": frozenset({"view", "get-contexts", "current-context", "get-clusters", "get-users"}),
    "auth": frozenset({"can-i", "whoami"}),
}

_EXEC_MUTATION_BINS = frozenset(
    {
        "rm",
        "mv",
        "cp",
        "dd",
        "tee",
        "truncate",
        "chmod",
        "chown",
        "kill",
        "pkill",
        "killall",
        "systemctl",
        "service",
        "supervisorctl",
        "mkfs",
        "shutdown",
        "reboot",
    }
)

_EXEC_SQL_MUTATION_RE = re.compile(r"\b(?:INSERT|UPDATE|DELETE|DROP|ALTER|TRUNCATE|CREATE|REPLACE)\b", re.IGNORECASE)
_INPLACE_EDIT_RE = re.compile(r"\b(?:sed|perl)\s+[^;&|]*-i\b")
_SQL_OR_SHELL_BINS = frozenset(
    {"psql", "mysql", "mariadb", "sqlite3", "mongosh", "redis-cli", "sh", "bash", "zsh"}
)
_PULSARCTL_MUTATING_SUBCMDS = frozenset({
    "clear-backlog", "delete", "create", "update", "unload", "reset-cursor",
    "upload", "truncate", "expire-messages", "skip",
})
_ENV_ASSIGN_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=(.*)$")
_ARRAY_ASSIGN_PREFIX_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*\+?=$")
_ARRAY_ASSIGN_RE = re.compile(
    r"^(?:(?:declare|local|typeset|readonly)\s+(?:-[a-zA-Z]+\s+)*)?([A-Za-z_][A-Za-z0-9_]*)(\+?=)\((.*)\)$",
    re.DOTALL,
)
_ARRAY_REF_RE = re.compile(r"^\$\{([A-Za-z_][A-Za-z0-9_]*)\[[@*]\]\}$")
_VAR_SUB_RE = re.compile(r"\$(?:\{([A-Za-z_][A-Za-z0-9_]*)\}|([A-Za-z_][A-Za-z0-9_]*))")
_DECL_BINS = frozenset({"export", "local", "declare", "typeset", "readonly"})


def _expand_scalar_text(text: str, scalars: dict[str, str]) -> str:
    """Expand $VAR and ${VAR} references present in scalars."""
    def _repl(match: re.Match) -> str:
        name = match.group(1) or match.group(2)
        if name in scalars:
            return scalars[name]
        return match.group(0)

    return _VAR_SUB_RE.sub(_repl, text)


def _expand_shell_tokens(
    tokens: list[str],
    arrays: dict[str, list[str]],
    scalars: dict[str, str],
) -> list[str]:
    """Expand tracked shell arrays (${ARR[@]}/${ARR[*]}) and scalar variables ($VAR/${VAR})."""
    expanded: list[str] = []
    for tok in tokens:
        m_arr = _ARRAY_REF_RE.match(tok)
        if m_arr:
            name = m_arr.group(1)
            if name in arrays:
                expanded.extend(arrays[name])
            else:
                expanded.append(tok)
            continue
        expanded.append(_expand_scalar_text(tok, scalars))
    return expanded


def _split_shell_segments(cmd_str: str) -> list[str]:
    """Split a shell command on unquoted ';', '&', '|', and newline outside array literals."""
    segments: list[str] = []
    buf: list[str] = []
    quote: Optional[str] = None
    escaped = False
    last_redirect = -2
    paren_depth = 0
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
        elif quote is None and paren_depth == 0 and ch == "(" and _ARRAY_ASSIGN_PREFIX_RE.search("".join(buf)):
            paren_depth = 1
            buf.append(ch)
        elif quote is None and paren_depth > 0:
            if ch == "(":
                paren_depth += 1
            elif ch == ")":
                paren_depth -= 1
            buf.append(ch)
        elif quote is None and ch == "&" and (
            i == last_redirect + 1
            or cmd_str[i + 1 : i + 2] == ">"
        ):
            buf.append(ch)
        elif quote is None and ch in (";", "&", "|", "\n"):
            seg = "".join(buf).strip()
            if seg:
                segments.append(seg)
            buf = []
            if ch in ("&", "|") and i + 1 < n and cmd_str[i + 1] == ch:
                i += 1
        else:
            if quote is None and ch == ">":
                last_redirect = i
            buf.append(ch)
        i += 1
    tail = "".join(buf).strip()
    if tail:
        segments.append(tail)
    return segments


def _output_redirects(shell_str: str) -> Iterator[tuple[int, int, str, bool]]:
    """Yield unquoted output redirects as (start, end, raw target, fd duplication)."""
    quote = None
    i = 0
    while i < len(shell_str):
        char = shell_str[i]
        if char == "\\" and quote != "'":
            i += 2
            continue
        if char in ("'", '"'):
            if quote is None:
                quote = char
            elif quote == char:
                quote = None
        combined = shell_str.startswith("&>", i)
        if quote is not None or (char != ">" and not combined):
            i += 1
            continue

        start = i
        if combined:
            i += 1
        else:
            while start > 0 and shell_str[start - 1] in "0123456789":
                start -= 1
            if start > 0 and shell_str[start - 1] not in " \t;|&":
                start = i
        i += 1
        if shell_str[i : i + 1] == ">":
            i += 1
        fd_duplication = shell_str[i : i + 1] == "&"
        if fd_duplication:
            i += 1
        while i < len(shell_str) and shell_str[i] in " \t":
            i += 1
        target_start = i
        while i < len(shell_str):
            char = shell_str[i]
            if char == "\\" and quote != "'":
                i = min(i + 2, len(shell_str))
                continue
            if char in ("'", '"'):
                if quote is None:
                    quote = char
                elif quote == char:
                    quote = None
            elif quote is None and (char.isspace() or char in ";|&<>"):
                break
            i += 1
        yield start, i, shell_str[target_start:i], fd_duplication


def _has_unquoted_mutating_redirect(shell_str: str) -> bool:
    for _, _, raw_target, fd_duplication in _output_redirects(shell_str):
        if fd_duplication and re.fullmatch(r"[0-9]+|-", raw_target):
            continue
        try:
            target = "".join(shlex.split(raw_target))
        except ValueError:
            target = raw_target
        if target and target != "/dev/null":
            return True
    return False


def _strip_host_redirects(seg: str) -> str:
    parts = []
    last_end = 0
    for start, end, _, _ in _output_redirects(seg):
        parts.append(seg[last_end:start])
        last_end = end
    parts.append(seg[last_end:])
    return " ".join(parts)


def _load_policy() -> tuple[Optional[dict], Optional[str]]:
    cfg_path = os.environ.get("AGY_KUBECTL_GUARD_CONFIG") or DEFAULT_CONFIG_PATH
    if not os.path.exists(cfg_path):
        return None, None
    try:
        with open(cfg_path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
    except Exception as exc:
        return None, f"Attention Guard: Invalid kubectl-guard policy '{cfg_path}': {exc}"
    if not isinstance(data, dict):
        return None, f"Attention Guard: Invalid kubectl-guard policy '{cfg_path}': expected JSON object."
    mode = data.get("mode", "read_only_except_allowlist")
    if mode == "disabled":
        return None, None
    if mode != "read_only_except_allowlist":
        return None, f"Attention Guard: Unsupported kubectl-guard mode '{mode}'."
    return {
        "mutable_contexts": set(str(x) for x in data.get("mutable_contexts", [])),
        "mutable_servers": set(str(x).rstrip("/") for x in data.get("mutable_servers", [])),
    }, None


def _is_exec_mutating(exec_tokens: list[str], *, from_shell_string: bool = False) -> bool:
    """Check remote argv directly and interpret redirections only in shell strings."""
    if from_shell_string:
        for sub in _split_shell_segments(" ".join(exec_tokens)):
            if _has_unquoted_mutating_redirect(sub) or _INPLACE_EDIT_RE.search(sub):
                return True
            sub = _strip_host_redirects(sub)
            try:
                tokens = shlex.split(sub)
            except ValueError:
                tokens = sub.split()
            if _is_exec_mutating(tokens):
                return True
        return False

    index = 0
    while index < len(exec_tokens) and _ENV_ASSIGN_RE.match(exec_tokens[index]):
        index += 1
    if index < len(exec_tokens) and os.path.basename(exec_tokens[index]) == "env":
        index += 1
        while index < len(exec_tokens) and (
            exec_tokens[index].startswith("-") or _ENV_ASSIGN_RE.match(exec_tokens[index])
        ):
            index += 1
    sub_toks = exec_tokens[index:]
    if not sub_toks:
        return False

    cmd_bin = os.path.basename(sub_toks[0])
    if cmd_bin in _EXEC_MUTATION_BINS:
        return True
    if cmd_bin in ("sed", "perl") and any(arg.startswith("-i") for arg in sub_toks[1:]):
        return True
    if cmd_bin == "pulsarctl":
        positionals = [arg.lower() for arg in sub_toks[1:5] if not arg.startswith("-")]
        return any(arg in _PULSARCTL_MUTATING_SUBCMDS for arg in positionals[:2])
    if cmd_bin in ("sh", "bash", "zsh") and "-c" in sub_toks:
        script_index = sub_toks.index("-c") + 1
        if script_index < len(sub_toks):
            return _is_exec_mutating([sub_toks[script_index]], from_shell_string=True)
    return cmd_bin in _SQL_OR_SHELL_BINS and bool(_EXEC_SQL_MUTATION_RE.search(" ".join(sub_toks[1:])))


def _read_kubeconfig_context(kubeconfig_override: Optional[str], inline_kubeconfig: Optional[str]) -> Optional[str]:
    raw = kubeconfig_override or inline_kubeconfig or os.environ.get("KUBECONFIG") or "~/.kube/config"
    for candidate in raw.split(os.pathsep):
        path = os.path.expanduser(candidate.strip())
        if not path or not os.path.isfile(path):
            continue
        try:
            with open(path, "r", encoding="utf-8", errors="replace") as fh:
                for line in fh:
                    stripped = line.strip()
                    if stripped.startswith("current-context:"):
                        val = stripped.split(":", 1)[1].strip().strip("'\"")
                        if val:
                            return val
        except OSError:
            continue
    return None


def _is_target_allowed(
    ctx: Optional[str],
    server: Optional[str],
    kubeconfig_override: Optional[str],
    inline_kubeconfig: Optional[str],
    policy: dict,
) -> tuple[bool, str]:
    contexts = policy["mutable_contexts"]
    servers = policy["mutable_servers"]
    if ctx is not None:
        return ctx in contexts, f"context '{ctx}'"
    if server is not None:
        norm = re.sub(r"^https?://", "", server).rstrip("/")
        host_only = norm.split(":", 1)[0]
        return (norm in servers or host_only in servers), f"server '{norm}'"
    resolved = _read_kubeconfig_context(kubeconfig_override, inline_kubeconfig)
    if resolved is None:
        return False, "unresolved kubeconfig current-context"
    return resolved in contexts, f"current-context '{resolved}'"


def check_kubectl_mutation(cmd_str: str) -> Optional[str]:
    """Return denial message if cmd_str runs a mutating kubectl op outside lab allowlist."""
    if not cmd_str or not isinstance(cmd_str, str):
        return None
    if "kubectl" not in cmd_str:
        return None

    policy, policy_err = _load_policy()
    if policy_err is not None:
        return policy_err
    if policy is None:
        return None

    arrays: dict[str, list[str]] = {}
    scalars: dict[str, str] = {}

    clean_cmd = re.sub(r"\\\r?\n", " ", cmd_str)
    for seg in _split_shell_segments(clean_cmd):
        seg = _strip_host_redirects(seg)
        seg_stripped = seg.strip()
        m_arr = _ARRAY_ASSIGN_RE.match(seg_stripped)
        if m_arr:
            arr_name, arr_op, arr_body = m_arr.groups()
            try:
                elems = shlex.split(arr_body)
            except Exception:
                elems = arr_body.split()
            elems = [_expand_scalar_text(el, scalars) for el in elems]
            if arr_op == "+=":
                arrays.setdefault(arr_name, []).extend(elems)
            else:
                arrays[arr_name] = elems
            continue

        try:
            tokens = shlex.split(seg)
        except Exception:
            tokens = seg.split()

        if tokens and tokens[0] in _DECL_BINS:
            for tok in tokens[1:]:
                if tok.startswith("-"):
                    continue
                m_env = _ENV_ASSIGN_RE.match(tok)
                if m_env:
                    var_name = tok.split("=", 1)[0]
                    scalars[var_name] = _expand_scalar_text(m_env.group(1), scalars)
            continue

        inline_kubeconfig = scalars.get("KUBECONFIG")
        pending_scalars: dict[str, str] = {}
        while tokens:
            m_env = _ENV_ASSIGN_RE.match(tokens[0])
            if m_env:
                var_name = tokens[0].split("=", 1)[0]
                var_val = _expand_scalar_text(m_env.group(1), scalars)
                pending_scalars[var_name] = var_val
                if var_name == "KUBECONFIG":
                    inline_kubeconfig = var_val
                tokens.pop(0)
            elif os.path.basename(tokens[0]) in _WRAPPER_BINS:
                tokens.pop(0)
            else:
                break

        if not tokens:
            scalars.update(pending_scalars)
            continue

        tokens = _expand_shell_tokens(tokens, arrays, scalars)
        if not tokens or os.path.basename(tokens[0]) != "kubectl":
            continue

        pre_dash = tokens[1 : tokens.index("--")] if "--" in tokens[1:] else tokens[1:]
        post_dash = tokens[tokens.index("--") + 1 :] if "--" in tokens[1:] else []

        ctx = None
        server = None
        kubeconfig_override = None
        has_help = False
        positionals: list[str] = []

        i = 0
        while i < len(pre_dash):
            tok = pre_dash[i]
            if tok in ("-h", "--help"):
                has_help = True
                i += 1
                continue
            if tok.startswith("--context="):
                ctx = tok.split("=", 1)[1]
                i += 1
                continue
            if tok.startswith("--kubeconfig="):
                kubeconfig_override = tok.split("=", 1)[1]
                i += 1
                continue
            if tok.startswith("--server="):
                server = tok.split("=", 1)[1]
                i += 1
                continue
            if tok in _VALUE_FLAGS:
                val = pre_dash[i + 1] if i + 1 < len(pre_dash) else ""
                if tok == "--context":
                    ctx = val
                elif tok == "--kubeconfig":
                    kubeconfig_override = val
                elif tok in ("-s", "--server"):
                    server = val
                i += 2
                continue
            if tok.startswith("-"):
                i += 1
                continue
            positionals.append(tok)
            i += 1

        if has_help or not positionals:
            continue

        verb = positionals[0]
        subverb = positionals[1] if len(positionals) > 1 else ""

        if verb in _READONLY_VERBS:
            continue
        if verb in _READONLY_COMPOUND and subverb in _READONLY_COMPOUND[verb]:
            continue
        if verb == "exec":
            remote = post_dash if post_dash else positionals[2:]
            if not _is_exec_mutating(remote):
                continue

        allowed, target_desc = _is_target_allowed(ctx, server, kubeconfig_override, inline_kubeconfig, policy)
        if not allowed:
            op_label = f"{verb} {subverb}".strip() if verb in _READONLY_COMPOUND else verb
            return (
                f"Attention Guard: Mutating kubectl '{op_label}' against {target_desc} is forbidden "
                f"(allowed only on configured mutable_contexts/mutable_servers)."
            )

    return None
