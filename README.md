# Attention Guard v3.0.2

Attention Guard is a stateless safety plugin for Google Antigravity. A `PreToolUse` hook runs [enforce-delegation.py](scripts/enforce-delegation.py) for native file and command tools, [agy-fast](#agy-fast-mcp) calls, and the `call_mcp_tool` wrapper, and a `Stop` hook runs [grill_plan_stop_guard.py](scripts/grill_plan_stop_guard.py) to enforce `/grill-me` and `/plan` completion invariants.

## Safety checks

- Native edits and MCP edits are checked for newly introduced test bypasses in Python, JavaScript, TypeScript, Go, Java, Kotlin, and Rust tests.
- Native commands, MCP verification commands, and MCP check batches share the quote- and heredoc-aware destructive-command guard in [enforce-delegation.py](scripts/enforce-delegation.py): it ignores passive heredoc bodies and non-shell `-c` inline code, recursively unwraps nested `sh`/`bash`/`zsh -c` and `ssh` remote commands, and forbids `|| true` / `|| :` error suppression on test, build, lint, and mutating commands while allowing read-only discovery probes.
- [surface_validator.py](scripts/surface_validator.py) validates plugin manifests, hook schemas, Python syntax, `always_on` character budgets (`<= 1,200` chars for `rules/AGENTS.md`), and Antigravity 2.43+ rule frontmatter (`always_on` and `model_decision`; unsupported `glob` and `manual` triggers are rejected).
- [kubectl_guard.py](scripts/kubectl_guard.py) enforces a read-only Kubernetes policy with an explicit allowlist for mutating operations. Set `AGY_KUBECTL_GUARD_CONFIG` to select a policy file. The default path is `~/.gemini/config/kubectl-guard.json`. A missing policy leaves Kubernetes checks disabled.

### agy-fast MCP

The hook checks `apply_edits` file creations, hunks, and the optional `verify` command. It checks every command in a `run_checks` batch. Both tools can be called directly or through `call_mcp_tool` with server name `agy-fast` or `agy-fast_fast`.

## Diagnostics and audits

Allowed tool calls leave SQLite and conversation transcripts untouched. On a denial the hook reads the transcript header for turn attribution and records a local event. The first denial creates `attention_guard.db` under `AGY_APP_DATA_DIR` or `~/.gemini/antigravity`.

| Script | Purpose |
| --- | --- |
| [grill_plan_stop_guard.py](scripts/grill_plan_stop_guard.py) | `Stop` hook enforcing unresolved `/grill-me` and `/plan` completion checks. |
| [diagnostics.py](scripts/diagnostics.py) | Show denial totals by tool or a denial count for one conversation. |
| [surface_validator.py](scripts/surface_validator.py) | Validate plugin bundle structure, `always_on` rule budgets, and Antigravity 2.43+ rule frontmatter triggers (`always_on` / `model_decision`). |
| [weekly_skill_rule_audit.py](scripts/weekly_skill_rule_audit.py) | Check rule budgets and skill links, track `scripts/` and `bin/` script-backed skills read without recorded execution, classify untriggered marketplace-plugin skills as warnings, and summarize CLI errors and denials. Use `--extra-skills-dir` to include another skill directory. |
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
