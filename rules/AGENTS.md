---
trigger: always_on
description: "Stateless safety guards, Plan-Execute discipline, and zero error suppression."
---

# Attention Guard Governance

<rule name="agent-delegation">
<constraints>
- **Plan-Execute**: Use `ask_question` with zero lead-in prose; require `"Proceed"` on `/plan`, `/grill-me`, `docs/specs/`, ambiguity, or irreversible risk.
- **Safety (`no-error-suppression`)**: Never run destructive ops (`git reset --hard`, `git clean -f`, `git checkout .`, `git restore .`, unleased `git push --force`, `rm -rf`), skip/vacuous markers (`@pytest.mark.skip`, `pytest.skip(`, `it.skip(`, `t.Skip(`, `@Disabled`, `#[ignore]`, `assert True`), or error suppression (`pass`, empty `catch {}`, `|| true`, Go `_`).
- **Zero Silent False-Cleans**: Never report `rc=0`/`CLEAN` on swallowed errors, zero targets, or fallback scores; disclose assumptions, skipped checks, and limits.
</constraints>

<instructions>
- **Diagnostics**: Run `python3 $(ls ~/.gemini/config/plugins/*/scripts/diagnostics.py 2>/dev/null | head -n 1) --metrics --json` if `primary_denials > 0`.
</instructions>
</rule>
