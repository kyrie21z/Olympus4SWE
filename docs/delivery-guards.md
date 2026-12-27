# Delivery coverage and technology checks

This change builds on [#244](https://github.com/kyrie21z/Olympus4SWE/issues/244),
[#406](https://github.com/kyrie21z/Olympus4SWE/issues/406),
[#448](https://github.com/kyrie21z/Olympus4SWE/issues/448) and
[#503](https://github.com/kyrie21z/Olympus4SWE/issues/503).

The proposed changes cover DAG validation, plan approval, workflow resumption,
session gates, orchestration, product verification and their tests. They leave
stored artifact hashes, approval records, public schemas, browser suites,
workspace write scopes and external providers unchanged.

## Before dispatch

An executable full SDLC plan must bind exactly one delivery command to each
GoalSpec criterion by requirement ID and one-based index. A partial set is
invalid even when duplicate or unknown keys make the totals match. A task's
own checks do not count. This applies to execution mode in `full_sdlc_tdd`
and `full_sdlc_tdd_review`. Simulation and planning-only runs can omit checks.
On promotion, a blueprint with gaps returns to planning for a new approval.
The dispatch guard also checks previous approvals when a run resumes.
Other workflows such as `repo_fast_patch` may submit a subset. Approval and
dispatch both reject duplicate or unknown criterion keys in that subset.

For example, a plan with 23 bindings for 24 criteria must identify the missing
R07#3 before leasing any work. Add a reproducible check and reapprove the plan.
If the criterion needs human judgment, clarify how to verify it before proceeding.
Coverage alone does not prove the command actually tests the intended behavior.

## After composition

Compare explicit technology choices with the clean delivery before starting its
server. Record static evidence in the existing product verification report on
every attempt. A definite mismatch uses the existing bounded repair path.
Inconclusive evidence pauses for inspection. A skipped check provides no proof
of consistency. Historical runs remain unchanged.

For Web and REST API deliveries with a bound DesignSpec, the check reads
the architecture summary and explicit implementation objectives. It recognizes
Express, Vue, React, Vite and a specified Node.js major. It compares the root
`package.json`, the npm lockfile when present, `engines.node`, and static
imports from the server, build script and HTML entry points. A separate
`install:frameworks` command cannot supply missing default dependencies.
Express must be a runtime dependency in the manifest and must not be marked
dev-only in the active npm lockfile. A broken lockfile link needs review.

Relative imports may traverse parent directories within the delivery.
The check follows explicit JS, TS, JSX, TSX and Vue entry modules and resolves
extensionless imports only when a single file or directory index matches.
It never follows symbolic links or reads imports outside the delivery.
For example, “使用 Express 和 Vue 3（无需 Redis）” still requires Express and Vue 3.

The `technology_stack` entry describes static evidence only. For example,
a matching Vue dependency with no identifiable client import is
`unverified`. Dynamic loaders, split workspaces and complex version ranges
may need manual review. A passing result cannot establish which code paths
ran in a browser. Independent browser journeys remain a separate check.
