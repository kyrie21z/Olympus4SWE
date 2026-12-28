# pstack: Frozen-Harness Metric Hill-Climbing (`Rail -> Fence`)

## Cognitive Steps
- Formulate ONE grounded, falsifiable optimization hypothesis per iteration and state it clearly as `HYPOTHESIS: <concise hypothesis>`.
- Inspect profiling or benchmark output before proposing each change; review prior kept and reverted receipts so every iteration explores a genuinely distinct lever (algorithmic complexity, data structures, allocation/I/O elimination) rather than retrying failed patches.
- Preserve functional correctness alongside metric improvement; never hardcode benchmark inputs or cache outputs across runs.

## Deterministic Physical Primitives
- **`benchmark_guard_freeze` / `benchmark_guard_evaluate`**: Call `benchmark_guard_freeze(frozen_paths, command, metric_regex, direction, equivalence_cmd?, worker_id?)` to lock `frozen_paths` (SHA-256 anti-tamper + initial git checkpoint) and measure the baseline inside `os_bwrap` before any code edit. After each edit, call `benchmark_guard_evaluate(guard_id?, equivalence_cmd?, hypothesis?)` to evaluate equivalence and metric deterministically: strictly better advances the checkpoint (`keep`), while worse, tied, error, or timeout auto-reverts (`revert`), and any edit to `frozen_paths` triggers `tamper_rejected` with byte-exact restore.
- **`spawn_worker`**: Execute each scoped optimization hypothesis inside an isolated worktree strictly within `write_scope`; never touch `frozen_paths` (`frozen_harness_paths`).
- **`run_independent_verification`**: After the optimization loop converges, run cold-start end-to-end verification on the kept checkpoint before delivery.
