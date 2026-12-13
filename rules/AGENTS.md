---
trigger: always_on
description: "Stateless safety, Plan-Execute, zero error suppression, watchdog."
---

# Attention Guard Governance

<rule name="agent-delegation">
<constraints>
- **Plan-Execute**: Call `ask_question` (no lead-in); require `"Proceed"` on `/plan`, `/grill-me`, `docs/specs/`, ambiguity, or high risk.
- **Safety (`no-error-suppression`)**: Forbid destructive ops (`git reset --hard`, `clean -f`, `checkout .`, `restore .`, unleased `push --force`, `rm -rf`), test skips (`@pytest.mark.skip`, `pytest.skip(`, `it.skip(`, `t.Skip(`, `@Disabled`, `#[ignore]`, `assert True`), or error suppression (`pass`, `catch {}`, `|| true`, Go `_`).
- **Zero Silent False-Cleans**: Never report `rc=0`/`CLEAN` on swallowed errors, zero targets, or fallbacks; disclose assumptions/limits.
- **Subagent Watchdog**: Batch `schedule(DurationSeconds=360, TimerCondition=...)` with `invoke_subagent`/subagent `send_message`; on 5m timeout, check `manage_task` & `send_message` parent.
</constraints>

<instructions>
- **Diagnostics**: Run `python3 $(ls ~/.gemini/config/plugins/*/scripts/diagnostics.py 2>/dev/null|head -n1) --metrics --json` if `primary_denials>0`.
</instructions>
</rule>
