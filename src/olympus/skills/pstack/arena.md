# pstack: Multi-Worktree Arena, Rubric Judge & Graft (`Rail -> Fence`)

## Cognitive Steps
- Define 3 to 6 concrete, weighted rubric criteria anchored to correctness, boundary simplicity, verification rigor, and maintainability before scoring any candidate.
- Explore genuinely distinct candidate designs rather than cosmetic variants; never peek at sibling worktrees during implementation.
- Graft at most 1 to 2 specific, high-leverage improvements from non-winning candidates onto the winner without regressing verification or expanding `write_scope`.

## Deterministic Physical Primitives
- **`spawn_worker`**: Launch each competing candidate inside its own isolated git worktree with strict `write_scope` enforcement and zero ephemeral artifacts left behind.
- **`blind_review`**: Judge every candidate cold-start with zero builder history against the rubric using run-verified evidence and diff quality; never select a `DiffGate`-rejected candidate as winner.
- **`independent_verify`**: Run real-surface verification on the winning candidate (and again after any graft) before closing delivery.
