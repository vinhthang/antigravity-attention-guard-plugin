# Attention Guard v3.0.1

Attention Guard is a stateless safety plugin for Google Antigravity. A `PreToolUse` hook runs [enforce-delegation.py](scripts/enforce-delegation.py) for native file and command tools, [agy-fast](#agy-fast-mcp) calls, and the `call_mcp_tool` wrapper, and a `Stop` hook runs [grill_plan_stop_guard.py](scripts/grill_plan_stop_guard.py) to enforce `/grill-me` and `/plan` completion invariants.

## Safety checks

- Native edits and MCP edits are checked for newly introduced test bypasses in Python, JavaScript, TypeScript, Go, Java, Kotlin, and Rust tests.
- Native commands, MCP verification commands, and MCP check batches use the same destructive-command guard.
- [kubectl_guard.py](scripts/kubectl_guard.py) enforces a read-only Kubernetes policy with an explicit allowlist for mutating operations. Set `AGY_KUBECTL_GUARD_CONFIG` to select a policy file. The default path is `~/.gemini/config/kubectl-guard.json`. A missing policy leaves Kubernetes checks disabled.

### agy-fast MCP

The hook checks `apply_edits` file creations, hunks, and the optional `verify` command. It checks every command in a `run_checks` batch. Both tools can be called directly or through `call_mcp_tool` with server name `agy-fast` or `agy-fast_fast`.

## Diagnostics and audits

Allowed tool calls leave SQLite and conversation transcripts untouched. On a denial the hook reads the transcript header for turn attribution and records a local event. The first denial creates `attention_guard.db` under `AGY_APP_DATA_DIR` or `~/.gemini/antigravity`.

| Script | Purpose |
| --- | --- |
| [grill_plan_stop_guard.py](scripts/grill_plan_stop_guard.py) | `Stop` hook enforcing unresolved `/grill-me` and `/plan` completion checks. |
| [diagnostics.py](scripts/diagnostics.py) | Show denial totals by tool or a denial count for one conversation. |
| [weekly_skill_rule_audit.py](scripts/weekly_skill_rule_audit.py) | Check rule budgets and skill links, summarize CLI errors and denials, and report script-backed skills that were read without recorded execution. Use `--extra-skills-dir` to include another skill directory. |
| [system_audit.py](scripts/system_audit.py) | Audit installed hooks, agents, plugin surfaces, and the local denial database. Use `--repair-db` to prune and compact an existing database. |

```bash
python3 scripts/diagnostics.py --metrics --json
python3 scripts/diagnostics.py CONVERSATION_ID --json
python3 scripts/weekly_skill_rule_audit.py --json
python3 scripts/system_audit.py --json
```

## Verify and deploy

```bash
PYTHONDONTWRITEBYTECODE=1 ./.venv/bin/pytest -q
PYTHONDONTWRITEBYTECODE=1 python3 scripts/surface_validator.py
PYTHONDONTWRITEBYTECODE=1 python3 scripts/deploy_plugin.py --verify-only
python3 scripts/deploy_plugin.py --deploy
```

Deployment synchronizes the bundle to `~/.gemini/config/plugins/attention-guard`.

## License

MIT
