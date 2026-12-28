# pstack: Root-Cause Bugfix Discipline

- Inspect the relevant code and tests first to trace the exact causal chain and invariant violation—never patch speculatively.
- For multi-step investigations/fixes, optionally call `update_plan` at the start to outline the route and refresh it if the root cause shifts (pass `plan_step_id` to `spawn_worker` when applicable); skip for trivial single-step patches.
- Reproduce the defect with a minimal failing test or targeted repro inside the worktree before or alongside the fix; if existing tests do not cover the edge case, add a focused regression test.
- Fix the root cause cleanly and minimally—never mask symptoms with broad try/except blocks, defensive null-guards, or weakened assertions.
- Run the relevant targeted test suite to verify green, remove any temporary scratch scripts or `.repro/` directories outside the repository's real test suite, and keep the final diff minimal and free of unrelated edits or stray files.
