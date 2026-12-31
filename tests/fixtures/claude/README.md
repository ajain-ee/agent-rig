Results of `claude -p --output-format json` observed on 2026-12-30 (claude 2.1.358, Haiku, S6 spikes B, C and
pre-check 1.2). `success.json` is the real output with the bulky `usage` detail trimmed; `max_turns.json` and
`refusal.json` hold the fields that were observed and printed (`subtype`, `is_error`, `terminal_reason`,
`stop_reason`, `num_turns`, cost), not the full output.

`max_budget.json` is modelled on the host spike of 2026-12-30 (`claude` 2.1.308, `claude-haiku-4-5`, `--max-budget-usd 0.004` on a resumed call): subtype `error_max_budget_usd`, no `result` text, the cumulative `total_cost_usd`. The field set is hand-written from that run's printed fields, not a verbatim capture; replace it with a real capture from the VM when one exists.
