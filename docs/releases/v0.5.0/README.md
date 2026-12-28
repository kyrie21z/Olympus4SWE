# Olympus4SWE `v0.5.0` Release Visual Archive

Self-contained, offline, zero-CDN HTML visual documentation for the **`v0.5.0`** release (**"True Multi-Project Concurrency, Live Deliberation Theater & Dual-Layer Dynamic Topology"**), covering the complete evolution from `v0.4.0` through `v0.4.1` (`#628`), `v0.4.2` (`#629`), `v0.5.0` Wave 1 (`#631`), and `v0.5.0` Wave 2 (`#633`).

Both pages run directly via `file://` in any modern browser with zero external scripts, fonts, or stylesheets, and support one-click Light / Dark / System theme switching plus interactive filters.

## Release Snapshot (`v0.4.0 → v0.5.0`)

| Dimension | `v0.4.0` Baseline | `v0.5.0` Current | Evidence / PR |
| :--- | :--- | :--- | :--- |
| Multi-project concurrency in one Zeus dialog | Serialized per-turn blocking dispatch | **Non-blocking per-project async lanes** (`484.36s` wall-clock dual-project overlap) | `#631`, `#633`; live dual-project F3+F5 acceptance (`5/5 PASS`) |
| Parallel Hephaestus & `os_bwrap` Argus | Single-project wave execution | **4 Hephaestus (`103.5s` overlap) + 2 `os_bwrap` Argus (`~129s` overlap)**; default `12`-run supervisor pool | `#631`; `RunSupervisor` default pool `12`, zero cross-project bleed |
| SQLite write contention | Shared lock bottleneck under concurrency | **Per-`db_path` sharded write locks + exponential backoff** (`0` `database is locked`) | `#631`; 8-thread stress test + live dual-project run (`0` lock errors) |
| Multi-project ruling & stage UX | Flat ruling queue; L2 detail page only | **Project-grouped Dock pills (`All` / per-project) + Left Live Stage switcher** (draft-preserving) | `#633`; ruling Project A leaves Project B `updated_at` untouched |
| Multi-agent Align observability | Collapsible text summary | **Orca-style FIFO deliberation theater + Round 2 directed cross-critique SVG arcs** (non-blocking) | `#629` (`v0.4.2`); BlackNote F2 live acceptance (`4/4 PASS`) |
| Execution progress topology | Solid-line facts only | **Dual-layer topology**: solid MCP facts + dashed `update_plan` + `plan_step_id` in-place materialization + terminal verify fences | `#628` (`v0.4.1`); 4 live `update_plan` updates + auto stage switch |
| Multi-project `pkill -9` cold reconciliation | Single-store zombie sweep | **Unified multi-DB cold reconciliation + `failed_dbs` alerting** (`running` → `0`, `clarify = 0`) | `#631`; dual-project `SIGKILL` crash test, `failed_dbs = []` |
| Codebase & test modules (`py` / `unit` / `web ts`) | `112` / `111` / `172` | **`113` / `117` / `176`** (+ `111` frontend unit tests) | `src/olympus/**/*.py`, `tests/unit/test_*.py`, `web/src/**/*.{ts,tsx}` |

## Included Pages

| Page | Focus | What It Covers |
| :--- | :--- | :--- |
| [architecture-v05.html](architecture-v05.html) | `v0.5.0` Multi-Project Concurrency & Live Stage Architecture | Interactive layer-filterable panorama covering the dual-zone Zeus Workbench (Left Live Stage with auto-switching Deliberation Theater & Dual-Layer Topology + Multi-Project Ruling Dock), single-dialog non-blocking `ProjectHermesBridgeRunner` per-project lanes, `RunSupervisor` 12-worker pool, per-`db_path` SQLite sharded write locks & unified multi-DB cold reconciliation, `Rail → Fence` physical guardrails (`Test-Diff`, `benchmark_guard`, `os_bwrap` Argus, 2-round stop-loss), and the 7 CI-enforced architecture invariants. |
| [v04-to-v05-evolution.html](v04-to-v05-evolution.html) | `v0.4.0 → v0.5.0` Evolution & Live Acceptance Dashboard | Full `v0.4.0 → v0.4.1 → v0.4.2 → v0.5.0` milestone progression, live acceptance scorecards (`v0.4.1+v0.4.2` BlackNote F2 `4/4 PASS` + `v0.5.0` dual-project F3/F5 `5/5 PASS`), quantitative concurrency overlap & crash-reconcile visual timeline (`484.36s` project overlap, `103.5s` 4-worker overlap, `~129s` dual Argus overlap, `0` SQLite locks, `0` forensic errors), filterable Before vs. After engineering matrix, and `v0.1.0 → v0.5.0` version ladder. |

## Roadmap Context

- **`v0.1.0`** — Deterministic SDLC control plane and single-project workflow execution substrate ([archive](../v0.1.0/README.md)).
- **`v0.2.0`** — Full multi-layer architecture established: External-Driver-Only execution, Zeus + Hermes federated orchestration, Nyx local context + Dream consolidation, and two-layer workbench ([archive](../v0.2.0/README.md)).
- **`v0.3.0`** — End-to-end live verification and Hermes native persistent CLI + MCP control plane ([archive](../v0.3.0/README.md)).
- **`v0.4.0`** — `Rail → Fence`, unified Zeus/Hermes native CLI + MCP, `pi` + `antigravity (ACP)` dual-driver parity, L0 zero-click checklist + 2-round stop-loss + `Test-Diff` gate, L2 event-grown topology, and `-9,269` net LOC subtraction ([archive](../v0.4.0/README.md)).
- **`v0.4.1` (`#628`)** — Dual-layer dynamic progress topology (`update_plan`, `plan_step_id` in-place materialization, solid MCP facts + dashed plan & deterministic verify fences).
- **`v0.4.2` (`#629`)** — Orca-style non-interrupting deliberation theater + dual-zone Left Live Stage auto-switching between Align Theater and Execute Topology.
- **`v0.5.0` (this archive, `#631` + `#633`)** — True single-dialog multi-project concurrent development: non-blocking per-project Hermes lanes, per-`db_path` SQLite sharded write locks, 12-run supervisor pool, unified multi-project cold reconciliation, fine-grained `zeus_service` locks, and project-grouped Dock & Live Stage switcher UX.

## Viewing Locally

Open either `.html` file directly from a cloned checkout:

```bash
# macOS
open docs/releases/v0.5.0/architecture-v05.html
open docs/releases/v0.5.0/v04-to-v05-evolution.html

# Linux
xdg-open docs/releases/v0.5.0/architecture-v05.html
xdg-open docs/releases/v0.5.0/v04-to-v05-evolution.html
```
