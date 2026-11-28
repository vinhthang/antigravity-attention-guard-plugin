# Verification: Weekly Skills & Rules Health Audit CLI

Governing specification: [spec.md](./spec.md)

## Planned checks

### AC-048-1 (REQ-048)

- Method: Run `pytest tests/test_weekly_skill_rule_audit.py` on a valid config root, plugins, SQLite denials ledger, and transcripts, verifying `valid: true`, exact `always_on_injected_chars`, `skill_usage` / `unused_skills`, `repeated_cli_errors: []`, and exit code `0`.
- Expected outcome: Audit reports clean health (`valid: true`, exit `0`) and accurate telemetry counts.

### AC-048-2 (REQ-048)

- Method: Run `pytest tests/test_weekly_skill_rule_audit.py` and `mutation_runner.py` (`>= 80%`) covering broken skill reference links, invalid rule `trigger`, `always_on` budget overflow, `--days` cutoff filtering, `--min-repeat` threshold filtering, and exit code `1`.
- Expected outcome: Structural/budget errors produce `valid: false` and exit `1`; `mutation_runner.py` achieves `>= 80%`.

## Execution evidence

### Run 1 — 2026-11-26

- Environment: macOS, Python `3.11`, Antigravity `2.4`.
- Result: PASS (`AC-048-1`..`AC-048-2` passed).
- Full test suite (`PYTHONPATH=scripts rtk test pytest tests/`): **`172 passed, 1 warning in 3.04s`** (`0` failed).
- Mutation audit (`mutation_runner.py --target-file scripts/weekly_skill_rule_audit.py --test-cmd "pytest -q tests/test_weekly_skill_rule_audit.py"`): **`80.0%` (`8/10` killed)**.
- Plugin surface & deploy (`surface_validator.py --json` & `deploy_plugin.py`): **`valid: true` (`always_on_chars: 3986 / 8000`)**, synced live to `~/.gemini/config/plugins/attention-guard`.
- Live dry-run audit (`weekly_skill_rule_audit.py --days 7 --json`): Scanned `234` recent transcripts (`31` skills, `30` active, `1` unused `use-yaak`, `6,989 / 8,000` `always_on` chars, `14` repeated CLI error signatures).

### Run 2 — 2026-11-28

- Environment: macOS, Python `3.11`, Antigravity `2.4`.
- Result: PASS (`AC-048-1`..`AC-048-2` passed after Case 1 bugfix for `rtk/hooks.json` `"enabled": bool`, self-inspection turn exclusion, and per-entry deduplication).
- Full test suite (`rtk pytest tests/ -q`): **`180 passed in 3.03s`** (`0` failed; includes restored `6dda0be` baseline tests + `c6cac59` regression tests + new validator/audit tests).
- Mutation audits (`mutation_runner.py` under `PYTHONDONTWRITEBYTECODE=1 pytest -p no:cacheprovider`):
  - `scripts/surface_validator.py`: **`94.7%` (`18/19` killed)**
  - `scripts/weekly_skill_rule_audit.py`: **`81.2%` (`13/16` killed)**
- Code review & bundle verify (`prepare_code_review.py --repo .`, `git diff --check HEAD`, `deploy_plugin.py --verify-only`): **`0` P0/P1 findings**, bundle valid.
- Live dry-run audit (`weekly_skill_rule_audit.py --days 7 --json` & `system_audit.py --json`): **`valid: true` (`errors: []`, exit `0`)**, `5,474 / 8,000` `always_on` chars across `15` rules (`3` `always_on`, `12` `model_decision`), `36` skills across `9` plugins (`35` active, `1` unused `en-vi-book-translation-review`), `186` transcripts scanned, `1` recurring CLI signature (`unknown flag: --disable-all`, `count: 2`), `denials_7d.total: 3`.

## Real-world observations

No real-world confirmation has been recorded.
