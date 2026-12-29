---
trigger: always_on
description: "Stateless safety, Plan-Execute, scoped error suppression, watchdog."
---

# Attention Guard Governance

<rule name="agent-delegation">
<constraints>
- **Plan-Execute**: Call `ask_question` (no lead-in), require `"Proceed"` on `/plan`, `/grill-me`, `docs/specs/`, ambiguity, or high risk; routine Plan Mode turns use `exit_plan_mode`.
- **Safety (`no-error-suppression`)**: Forbid destructive ops (`reset --hard`, `clean -f`, `checkout .`, `restore .`, unleased `push --force`, `rm -rf`), skips (`pytest.skip`, `it.skip`, `t.Skip`, `@Disabled`, `#[ignore]`, `assert True`), `pass`/`catch {}`/Go `_`, or `|| true` on tests/builds/linters/mutations (read-only probes OK).
- **Zero Silent False-Cleans**: Never report `rc=0`/`CLEAN` on swallowed errors, zero targets, or fallbacks; disclose limits.
- **Watchdog**: Batch `schedule(DurationSeconds=240, TimerCondition=...)` with `invoke_subagent`/`send_message`; at 3m check `manage_task` & notify parent.
</constraints>

<instructions>
- **Diagnostics**: `python3 $(ls ~/.gemini/config/plugins/*/scripts/diagnostics.py 2>/dev/null|head -n1) --metrics --json` if `primary_denials>0`.
</instructions>
</rule>
