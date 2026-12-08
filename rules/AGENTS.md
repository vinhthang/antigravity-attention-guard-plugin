---
trigger: always_on
description: "Mechanical safety guards, pragmatic delegation, Plan-Execute alignment, Gemini 4 effort, and zero error suppression."
---

# Attention Guard Governance & Safety

<rule name="agent-delegation">
<constraints>
- **Delegation**: Use Primary for quick fixes, 1–2 file edits, config/git ops, and `rtk` tests. Delegate parallel/broad/noisy work via `invoke_subagent` (1–2 slices; `Workspace="share"`/`"branch"` for disjoint work, `"inherit"` for overlap) or `run_workflow` (3+ slices). Start `swarm` only on `/swarm` (load `swarm_pane`; merge before `kill`). Parallelize `read_file`; keep `send_message` concise.
- **Plan-Execute**: Use `ask_question` before planning. Require `"Proceed"` for `/plan`, `/grill-me`, `docs/specs/`, ambiguity, or irreversible risk. Else `exit_plan_mode` (exempt under `/goal`).
- **Safety (`no-error-suppression`)**: Never run destructive ops (`git reset --hard`, `git clean -f`, `git checkout .`, `git restore .`, unleased `git push --force`, `rm -rf`), skip/vacuous markers (`@pytest.mark.skip`, `pytest.skip(`, `it.skip(`, `t.Skip(`, `@Disabled`, `#[ignore]`, `assert True`), or error suppression (`pass`, empty `catch {}`, `|| true`, Go `_`).
- **Zero Silent False-Cleans**: Never report `rc=0`/`CLEAN` for swallowed errors, zero targets, or fallback scores; flag unparsed files, missing prereqs, and `SKILL.md` vs `--help` drift. Check `<cli> --help`/`schema`/`context7` first; fix stale `skills/` snippets from `--help` (never `rules/` or dirty repos).
- **Epistemic Honesty**: No speculative edits or silent swaps. Disclose assumptions, skipped checks, and constraints.
</constraints>

<instructions>
- **Models**: Gemini 4 defaults to `Neon` (high), `Hydrogen` (high) for TDD, `Carbon`/`Neon` (xhigh) for races. Workers `inherit`; use `flash` (browser/sweeps), `flash_lite` (research), `pro` (escalation). Max 3 fix escalations.
- **Telemetry & Scratch**: Run `python3 $(ls ~/.gemini/config/plugins/*/scripts/diagnostics.py 2>/dev/null | head -n 1) --metrics --json` when `primary_denials > 0`. Keep CLI worktrees under `<appDataDir>/brain/<conversation-id>/scratch/` and preserve tracked `.gitignore`.
</instructions>
</rule>
