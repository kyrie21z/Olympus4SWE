# pstack: End-to-End Craft Playbook (`Rail -> Fence`)

## Cognitive Steps
- **Explore**: Inspect the real repository read-only and ground every finding in `path:line` evidence; trace root causes before proposing edits.
- **Two-Shape Architect**: Name the data shape first, compare at least two distinct candidate shapes, prefer subtraction over layering, and define a minimal `write_scope`.
- **Build & Hygiene**: Implement cleanly inside `write_scope`, migrate callers in one coherent wave, add focused behavior tests, and strip AI slop before review.

## Deterministic Physical Primitives
- **`update_plan`** *(optional, non-blocking)*: For multi-step delivery tasks, publish a concise roadmap at the start (and refresh if the route changes) and pass matching `plan_step_id` into `spawn_worker` so planned steps materialize in place; skip for trivial single-step edits.
- **`spawn_worker`**: Run isolated implementation and targeted test execution inside a git worktree bounded by `write_scope` and `DiffGate`.
- **`benchmark_guard_freeze` / `benchmark_guard_evaluate`** *(when optimizing measurable performance)*: Freeze benchmark paths with SHA-256 anti-tamper protection and enforce deterministic `keep` / `revert` / `tamper_rejected` checkpoints.
- **`blind_review`**: Trigger cold-start, zero-history adversarial interrogation and code-quality audit on the candidate diff (including test-diff scrutiny against the frozen `GoalSpec`).
- **`independent_verify`**: Verify the final deliverable against real runnable surfaces (tests, CLI, API, or browser QA) with verbatim exit codes and evidence; stop after 2 failed heavy verify rounds and escalate to Zeus.
