# Olympus4SWE

English | [简体中文](README.zh-CN.md)

**A first-principles, Agent-Native full-lifecycle software engineering system.**

Olympus4SWE pairs a **deterministic SDLC control plane** (Python 3.13 + SQLite WAL + FastAPI) with **external-driver-only execution** (`pi`, `opencode`, `codebuddy`, `codex`, or registered external `AgentDriver` harnesses—zero custom built-in coding agent), a local-first **Nyx** asset vault (`$OLYMPUS_HOME`), and a minimal dual-layer **Zeus-first L1 + Ariadne L2** web workbench.

> **Product Architecture v2 (Target Milestone: `v0.2.0`):** As stronger models absorb rigid coding workflows, Olympus4SWE focuses on three durable pillars that models cannot replace—**(1) Attention-protecting orchestration (Zeus + Hermes)**, **(2) Physically separated independent verification**, and **(3) Compounding local project assets (Nyx)**—while repositioning its 9 built-in deterministic workflows as optional cost-saving plugins for smaller models. See [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) and the standalone interactive diagram [docs/architecture-v2.html](docs/architecture-v2.html).
>
> **Core invariant:** LLMs propose specifications, plans, code, tests, and review findings. Deterministic code owns state transitions, SHA-256 hash-bound approvals, disjoint `write_scope` DAG validation, post-flight `Diff Gate` checks, monotonic budget ledgers, and bounded rework convergence.

---

## Why Olympus4SWE

Olympus4SWE is designed from first principles around four irreducible failure modes in agentic software engineering—without adopting opaque, black-box orchestration frameworks:

1. **Ambiguous intent → building the wrong system**: Stage 1 (`Align`) inspects the repository read-only, surfaces blocking ambiguities (with optional cold-start parallel critiques), preserves human clarification notes via async resynthesis, and freezes a human-approved EARS `GoalSpec` with explicit `out_of_scope` boundaries before code is written.
2. **Long-horizon context rot & concurrent write collisions**: Stage 2a (`Design`) locks white-box module boundaries and interface seams (`DesignSpec`), while the planner emits a validated Task DAG (with parallel vertical slicing in `tdd_first` and `vertical_slices` topologies) enforcing strictly disjoint `write_scope` assignments across concurrent tasks in isolated `git worktree` sandboxes, verified by a post-flight `Diff Gate`.
3. **Self-review confirmation bias**: The orchestrator runs a 0-token escape-hatch pre-gate and clean-directory product E2E checks (`verify_product`), while cold-start `Momus` (code review) and `Argus` (independent verification, defaulting to `pi` when installed on an eligible remote provider) inspect diffs and check outputs against frozen contracts with **zero shared conversation history** with `Hephaestus`. Defects are graded `Important` vs. `Nit` under bounded rework limits (`max_cycles=3` per task; default `max_repair_rounds=2` for multi-task post-DAG unified review and repair).
4. **Black-box runs that are hard to monitor or steer**: Every state transition, milestone, diff, delivery check, and human ruling is recorded in an append-only SQLite event store projected live over SSE, while operators can issue mid-turn `steer` guidance or pause safely without discarding work.

---

## Four-Layer Architecture & Pantheon Roles

> Full v2 blueprint & phased roadmap toward `v0.2.0`: **[docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)** · Interactive panoramic diagram: **[docs/architecture-v2.html](docs/architecture-v2.html)**

```mermaid
flowchart TB
    L0["L0 · Minimal Dual-Layer Web Workbench\nL1 Zeus-first Primary Screen (90%) | L2 Ariadne Deep-Dive (10%)"]
    L1["L1 · Zeus (Global Chief of Staff)\nSingle User Entry · Symmetric Escalation Rulings · Zero Repo Reads"]
    L2["L2 · Hermes (Per-Project Orchestrator)\nPrimary: Free Orchestration (Markdown Skills + Worktree External Drivers)\nPlugin: 9 Deterministic Workflows (Cost-Saving Exoskeleton for Small Models)"]
    L3["L3 · Independent Verification System (Physical Permission Isolation)\nAcceptance Spec · Out-of-Repo Holdout Suite · Cold-Start Verifier · Receipt (2-Round Hard Stop)"]
    L4["L4 · Nyx Local Context & Asset Vault ($OLYMPUS_HOME)\nProfile · Project Launch Cards & Lessons · Hidden Holdouts · Nyx Dream"]

    L0 --> L1 --> L2 --> L3
    L3 -. "2-round stop / escalation" .-> L1
    L3 <--> L4
```

| Role / Layer | Responsibility |
| :--- | :--- |
| **Zeus** *(L1 · Global CoS & Authority)* | Unique top-level cross-project entry point (`olympus zeus`) managing user conversation, project onboarding/handoff, symmetric escalation rulings, and cross-project memory—strictly **zero repo reads**. |
| **Hermes** *(L2 · Project Orchestrator)* | Single-project technical orchestrator (`olympus hermes`) evolving from a workspace router into the sole per-project orchestrator: freezes acceptance checks, dispatches external `AgentDriver` workers in isolated `git worktree` sandboxes via Markdown skills (or invokes optional deterministic workflows for smaller models), and never edits repo source code directly. |
| **Independent Verification** *(L3 · Prometheus / Momus / Argus)* | Physically separates coding, test-mutation, and verification permissions: `Prometheus` aligns/freezes `GoalSpec`, post-flight `Diff Gate` blocks out-of-scope edits, cold-start `Momus`/`Argus` & real-run verifiers audit diffs and live runs with zero shared history, delivering structured receipts under a 2-round hard rework stop. |
| **Athena & Hephaestus** *(Workflow / Build Roles)* | Inside deterministic workflows or Hermes worker dispatches, `Athena` produces white-box `DesignSpec` + `TaskPlan` DAGs and `Hephaestus` executes bounded `TaskNode` slices via external `AgentDriver` harnesses (`pi`, `opencode`, `codebuddy`, `codex`). |
| **Nyx** *(L4 · Local Asset Vault)* | Pure local Markdown truth + disposable hybrid recall (`$OLYMPUS_HOME`, `olympus memory`) storing personal preferences, project notes/launch cards/lessons, out-of-repo holdout suites, and offline **Nyx Dream** consolidation. |

The **Dual-Layer Web Workbench** projects the same SQLite event stream into two surfaces:
- **L1 · Zeus-First Primary Screen (90% of usage)**: Minimal chat-style workspace with project sidebar, continuous Zeus conversation, collapsible Nyx notes drawer, and only three high-value floating cards (**Clarification Selector**, **Escalation Ruling Card**, and **Verification Receipt**).
- **L2 · Ariadne Deep-Dive Cockpit (10% on-demand inspection)**: Preserves all heavy observability views—dual live topologies (Workflow Graph + Task DAG via React Flow + ELK), hash-bound contract diff reviews, Product E2E screenshots, task matrix, event waterfall, and full logs.

---

## Quick Start

### Prerequisites

- **Python 3.13+**, [`uv`](https://docs.astral.sh/uv/), and **Git**
- **Node.js 22+ & `pnpm`** *(optional — only needed when developing `web/`; runtime `olympus serve` serves pre-built static assets with zero Node requirement)*
- **External Coding Agent CLI** *(required for live coding turns — e.g. `pi`, `opencode`, `codebuddy`, or `codex`; Olympus4SWE enforces an external-driver-only invariant with zero custom built-in coding agent)*

### 1. Install

```bash
git clone https://github.com/kyrie21z/Olympus4SWE.git
cd Olympus4SWE
uv sync --locked
```

### 2. Configure an LLM Provider

Olympus4SWE isolates vendor SDKs behind a data-driven `ProviderRegistry` and sticky-failover `CredentialPool`. Set standard environment variables for the built-in `openai` or `anthropic` providers:

```bash
# OpenAI or any OpenAI-compatible gateway
export OPENAI_API_KEY="sk-..."
# Optional overrides:
# export OPENAI_BASE_URL="https://your-gateway.example/v1"
# export OLYMPUS_MODEL="gpt-4o-mini"

# Or Anthropic
export ANTHROPIC_API_KEY="sk-ant-..."
# export ANTHROPIC_BASE_URL="https://api.anthropic.com"
```

For custom OpenAI-compatible / Anthropic gateways, multi-key pools (`api_keys_env`), custom headers, or default model overrides, add a JSON registry file at `~/.olympus/providers.json`, `<repo>/.olympus/providers.json`, or the path in `OLYMPUS_PROVIDERS_FILE`:

```json
{
  "providers": {
    "my-gateway": {
      "dialect": "openai-chat",
      "default_model": "my-model",
      "base_url": "https://gateway.example/v1",
      "api_key_env": "MY_GATEWAY_API_KEY",
      "default": true
    }
  }
}
```

### 3. Launch the Web Workbench

```bash
uv run olympus serve
```

Open **`http://127.0.0.1:8765`** to use **Oracle Board** and **Ariadne** (pass `--host`, `--port`, `--workspace /path/to/repo`, or `--db` to customize).

---

## Workflows, CLI & Headless Sessions

### Built-in Declarative Workflows *(Optional Deterministic Plugins)*

Workflows live as data-only YAML definitions in `src/olympus/graph/workflows/` and can be inspected with `uv run olympus workflows`. Under **Architecture v2**, these 9 structured workflows (plus `direct_agent`) serve as optional deterministic tools inside Hermes's toolbox—especially valuable as cost-saving guardrails for smaller models or repeatable high-frequency tasks—rather than forcing strong models through rigid scripts. Representative entries:

| Workflow | Topology | Gates | Purpose |
| :--- | :--- | :--- | :--- |
| `full_sdlc_tdd` | `tdd_first` | Human-controlled | Full SDLC (`intake → align → critic → design → plan → execute`) using TDD-first vertical tracer-bullet slicing. |
| `product_blueprint` | `modular_product` | Human-controlled | Produces frozen `GoalSpec`, white-box `DesignSpec`, and Wave 0/1/2 `TaskPlan`, stopping after plan approval (`stop_after: plan`). |
| `repo_fast_patch` | `minimal_patch` | Auto-satisfied | Compact single-wave patch loop designed for small repository fixes, CI, and scripted runs. |

### Headless Pause-and-Resume Session CLI

For scripts, CI, or external agent benchmarks, `olympus session` emits a single machine-readable `SessionEnvelope` JSON (`status`: `needs_input | completed | failed`, `pause_kind`: `clarify | approval | blocked | plan_handoff`):

```bash
# Start a workflow run against a target repository
uv run olympus session start "Add a /healthz JSON endpoint with tests" \
  --workspace /path/to/repo \
  --workflow full_sdlc_tdd

# Continue a paused run with a natural-language clarification, approval, or revision
uv run olympus session reply <run_id> "Approve the spec; keep auth out of scope."
```

Useful flags: `--step-mode plan_only|execute`, `--gate-policy default|interactive_minimal`, `--state-dir /path/outside/repo`, `--provider`, `--model`, `--base-url`.

### Direct Stage-by-Stage CLI

You can also drive or audit each stage directly:

```bash
# Stage 1: Align & freeze GoalSpec
uv run olympus align "Add rate limiting to the search API" --critique
uv run olympus clarify <run_id> --answer AMB-1="Per-IP sliding window"
uv run olympus approve-spec <run_id>

# Stage 2a & 2b: Design & Plan
uv run olympus design <run_id>
uv run olympus approve-design <run_id>
uv run olympus plan <run_id>
uv run olympus approve-plan <run_id>

# Stage 2c: Execute in isolated worktrees & sync verified files
uv run olympus run <run_id> --apply

# Inspect & recover
uv run olympus list
uv run olympus status <run_id>
uv run olympus events <run_id>
uv run olympus retry <run_id> <task_id> --revision <n> --hint "Fix edge case"
uv run olympus accept-risk <run_id> <task_id> --revision <n> --reason "Accepted with follow-up ticket"
```

---

## Meta-Harness: External Execution Drivers

Per [ADR-0002](docs/adr/0002-meta-harness-driver-and-watchdog.md) and Architecture Invariant #7, Olympus4SWE strictly separates its deterministic SDLC control plane from coding agent loops behind the `AgentDriver` protocol—**never implementing or falling back to a custom built-in coding agent**. Runtime safety relies on deterministic post-flight `Diff Gate` checks, 0-token escape-hatch pre-gates, and cold-start `Argus` / `verify_product` verification.

- **External-driver-only `auto` resolution**: `stage_driver`, `worker_driver`, and `reviewer_driver` default to `auto`, resolving to an available external harness (`pi`, `opencode`, `codebuddy`, `codex`, or a third-party driver registered via `register_external_driver`). When no external driver is available, `auto` fails closed with `ExternalDriverUnavailableError`.
- **Role-scoped heterogeneous overrides**: Mix external drivers and models across roles via CLI flags (`--stage-driver`, `--worker-driver`, `--reviewer-driver`) or environment variables (`OLYMPUS_STAGE_DRIVER`, `OLYMPUS_WORKER_DRIVER`, `OLYMPUS_REVIEWER_DRIVER`), using `auto`, `pi`, `opencode`, `codebuddy`, `codex`, or `driver@model`:

```bash
uv run olympus run <run_id> \
  --worker-driver pi@gpt-4o \
  --reviewer-driver pi@claude-3-7-sonnet-latest
```

To enable the optional `Pi` driver:

```bash
npm install -g --ignore-scripts @earendil-works/pi-coding-agent
# Or set OLYMPUS_PI_BIN=/path/to/pi
```

---

## Architecture & Repository Layout

```text
Olympus4SWE/
├── src/olympus/
│   ├── core/          # Strict Pydantic contracts, SHA-256 fingerprints, DAG/scope validation, SQLite store, RunControl
│   ├── providers/     # Pluggable LLM registry, sticky failover pool, thin official OpenAI/Anthropic SDK dialects
│   ├── tools/         # Safe ACI file/shell primitives with absolute-path enforcement and bounded output
│   ├── harness/       # External AgentDriver harnesses (pi/opencode/codebuddy/codex), DiffGate, escape hatches, worktree sandbox, TurnReceipt
│   ├── stages/        # Stage 1 Align, Stage 2a Design, Stage 2 Orchestrate, post-DAG Argus & verify_product
│   ├── graph/         # Declarative YAML workflow engine & optional deterministic workflow plugins
│   ├── memory/        # Nyx local Markdown vault, 3-way hybrid retrieval, harvester & Nyx Dream consolidation
│   ├── session/       # Zeus global control plane, Hermes project orchestrator, headless runner & escalation router
│   ├── skills/        # Progressive-disclosure skill packages
│   ├── web/           # FastAPI server, strict OpenAPI schema (openapi.json), SSE streams, RunSupervisor, static SPA
│   └── cli/           # Typer CLI (olympus / zeus / hermes / memory / session)
├── web/               # React 19 + TypeScript + Tailwind v4 SPA (L1 Zeus-first + L2 Ariadne) consuming generated OpenAPI types
├── tools/             # Optional standalone operational utilities (api-key-ledger rotation proxy)
├── tests/
│   ├── unit/          # Unit, contract, architecture invariant, design-system, and Playwright browser E2E tests
│   └── evals/         # Isolated evaluation harness, datasets, scorers, and external benchmark adapters
├── benchmarks/
│   └── blacknote/     # Longitudinal full-lifecycle benchmark (BlackNote Dev) tracking cross-version scorecards
└── docs/
    ├── ARCHITECTURE.md        # Product Architecture v2 & v0.2.0 roadmap
    ├── architecture-v2.html   # Standalone interactive panoramic architecture diagram (light/dark)
    ├── adr/                   # Architecture Decision Records (ADR-0001 .. ADR-0004)
    └── releases/              # Per-release standalone HTML architecture and benchmark visualizations (see v0.1.0)
```

### Mechanically Enforced Architecture Invariants

CI enforces module boundaries via [tests/unit/test_architecture_invariants.py](tests/unit/test_architecture_invariants.py) and [.github/workflows/ci.yml](.github/workflows/ci.yml):

- **Pure foundation (`core/`)**: Zero imports from sibling `olympus.*` packages, vendor LLM SDKs, web/CLI frameworks, or `tests`.
- **Vendor SDK confinement**: Only `src/olympus/providers/` may import `openai` or `anthropic`.
- **Presentation isolation**: Core and runtime layers never import `olympus.web`, `olympus.cli`, `fastapi`, `uvicorn`, or `typer`.
- **Evaluator independence**: Strictly one-way dependency (`tests/evals/ → src/olympus/`); production code never imports `tests`.
- **Typed frontend contract**: Untyped `.js`/`.jsx` files are banned under `web/src/`; `web/src/api/schema.d.ts` and `src/olympus/web/static/` are checked for zero drift against `openapi.json` and frontend sources.
- **External-driver-only execution**: Production code never implements or falls back to a built-in coding agent (`NativeDriver` / `AgentLoop`); `auto` fails closed when no external driver is installed.

---

## Development, Testing & Benchmarks

### Backend Quality Gates

```bash
uv run ruff check .
uv run mypy src
uv run pytest -q
```

### Frontend Development (`web/`)

```bash
pnpm --dir web install --frozen-lockfile
pnpm --dir web generate:api   # Sync TypeScript types from src/olympus/web/openapi.json
pnpm --dir web typecheck
pnpm --dir web build          # Builds committed static assets into src/olympus/web/static/
```

For hot reload during frontend work, run `uv run olympus serve` and `pnpm --dir web dev` in separate terminals (see [web/README.md](web/README.md)).

### Evaluation Suite & Longitudinal Benchmark

`tests/evals/` stays strictly decoupled from production code and supports offline mock checks, live Stage 1 sweeps, and public benchmark adapters (`ClarifyCodeBench`, `Ambig-SWE`, `SWE-Interact`, Harbor interactive bridges — see [tests/evals/datasets/ATTRIBUTION.md](tests/evals/datasets/ATTRIBUTION.md)):

```bash
# Validate fixtures and print call-bound estimates without invoking models
uv run python -m tests.evals.run_eval --dry-run

# Offline scripted Stage 1 four-class ablation (baseline vs. critique)
uv run python -m tests.evals.run_eval --mock --variants baseline,critique

# Live evaluation against a configured provider
uv run python -m tests.evals.run_eval --live --provider openai --model gpt-4o-mini
```

Cross-version full-lifecycle metrics and runnable archived overlays are tracked in [benchmarks/blacknote/HISTORY.md](benchmarks/blacknote/HISTORY.md).

---

## Documentation & Contributing

- **Release History**: [CHANGELOG.md](CHANGELOG.md)
- **Release Visuals & Demos**: [docs/releases/v0.1.0/](docs/releases/v0.1.0/README.md) *(each release archives standalone HTML architecture and benchmark comparison pages)*
- **Product Architecture v2 & `v0.2.0` Roadmap**: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)
- **Interactive Panoramic Architecture Diagram**: [docs/architecture-v2.html](docs/architecture-v2.html) *(standalone HTML, zero CDN, auto light/dark)*
- **Architecture Decision Records**:
  - [ADR-0002: Meta-Harness AgentDriver Seam and Post-Flight Diff Gate](docs/adr/0002-meta-harness-driver-and-watchdog.md) *(historical; LLM Watchdog removed in `v0.1.0`)*
  - [ADR-0003: Pragmatic Build-vs-Buy Foundation](docs/adr/0003-pragmatic-foundation-fastapi-react-sdks.md)
- **Canonical Domain Glossary**: [GLOSSARY.md](GLOSSARY.md)
- **Technical & Agent Guide**: [AGENTS.md](AGENTS.md)
- **Team Workflow & Contributing**: [CONTRIBUTING.md](CONTRIBUTING.md)
- **Frontend Console Notes**: [web/README.md](web/README.md)

## License

MIT License — see [LICENSE](LICENSE).
