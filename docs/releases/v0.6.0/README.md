# Olympus4SWE `v0.6.0` Release Visual Archive

Self-contained, offline, zero-CDN HTML visual documentation for the **`v0.6.0`** release (**"Nyx Cross-Round Context Loop, Olympus Council B1 Theater & L0 Symmetric Floating Restraint"**), covering the evolution from `v0.5.0` through `#637`, `#639`, `#641`, `#643`, `#647`, `#649`, and `#652`.

Both pages run directly via `file://` in any modern browser with zero external scripts, fonts, or stylesheets, include the canonical `OlympusMark` SVG + dark/light inline favicon, and support one-click Light / Dark / System theme switching plus interactive filters.

## Release Snapshot (`v0.5.0 → v0.6.0`)

| Dimension | `v0.5.0` Baseline | `v0.6.0` Current | Evidence / PR |
| :--- | :--- | :--- | :--- |
| Post-delivery Nyx capture | Manual or offline Dream only | **Deterministic post-delivery capture**: `capture_verified_delivery`, `capture_argus_red_to_green_lessons`, `distill_pending_overrides`, atomic vault writes & replay ledgers | `#641`; `test_v051_nyx_post_delivery_capture.py` |
| Cross-round Align context injection | No Nyx injection into Four-Agent Align | **Bounded `<= 2,000`-char `build_align_nyx_context()`** (`AlignNyxContextBundle`: fresh project + `<= 600` profile + Top-3 lessons; zero `handoff.md`/`skills/` bleed) | `#649` (`#648`); live BlackNote R1→R2 (`418 → 1,208` chars, `2` lessons injected) |
| Zeus recall & project freshness | Unscoped recall; `1,200`-char raw truncation | **Bound `project_slug` scoped recall + archived exclusion + `2,000`-char section-aware `read_project_context_fresh` + newest-5 caps** | `#649`; `test_nyx_align_scope_freshness.py` |
| Multi-agent deliberation theater | Generic 4-role badges | **Olympus Council B1 256×256 copperplate medallions** (`Captain`/`Researcher`/`Logician`/`Critic`), dashed round-table, FIFO queue badge & broadcast pulse critique arcs | `#647` (`#646`); `DeliberationTheater.tsx`, `resolveCritiqueTargets` |
| Workbench spatial chrome | Expanded left stage + dense topbar | **L0 topbar minimalism (`zeus-more-menu-trigger`) + default-collapsed symmetric left/right floating capsules** with `90s` liveness strip | `#643`, `#652`; `ZeusShell.tsx`, `ZeusLiveStagePanel.tsx`, `ProjectContextRail.tsx` |
| Cross-round live acceptance (BlackNote v2) | Single-round feature verification | **Two-round continuous campaign**: R1 Argus `FAIL 13/16 → 16/16 PASS` (`26m 36s`) → R2 **first-pass `13/13 PASS`, 0 layout rework** (`17m 13s`) | Isolated `pi` + `gemini-helium (high)` + `os_bwrap` Argus; `144/144` tests, `772.0 RPS` |
| Codebase & test modules (`py` / `unit` / `web ts`) | `113` / `117` / `176` (`111` web tests) | **`113` / `119` / `176`** (**`113`** frontend unit tests) | `src/olympus/**/*.py`, `tests/unit/test_*.py`, `web/src/**/*.{ts,tsx}` |

## Included Pages

| Page | Focus | What It Covers |
| :--- | :--- | :--- |
| [architecture-v06.html](architecture-v06.html) | `v0.6.0` Self-Improving Control Plane & Restrained Workbench Architecture | Interactive layer-filterable panorama covering the L0 Minimalist Workbench (symmetric left Live Stage capsule & right Project/Nyx drawer), Olympus Council B1 medallion round-table theater, deterministic Nyx post-delivery capture (`capture_verified_delivery`, `capture_argus_red_to_green_lessons`, `distill_pending_overrides`), bounded `2,000`-char `build_align_nyx_context()` injection into Four-Agent Align, scoped Zeus recall & freshness guards, multi-project concurrency, and the 7 CI-enforced architecture invariants. |
| [v05-to-v06-evolution.html](v05-to-v06-evolution.html) | `v0.5.0 → v0.6.0` Evolution & BlackNote Two-Round Empirical Dashboard | Complete `v0.5.0 → v0.6.0` progression (`#637`–`#652`), Round 1 vs. Round 2 BlackNote v2 Nyx cross-round quantitative comparison (`418 → 1,208` chars, `0 → 2` `argus_red_to_green` lessons, `13/16 → 16/16` rework to `13/13` first-pass zero layout rework, `26m 36s → 17m 13s`), 500-note real-PNG benchmark latencies (5 APIs P95 `3.46–4.88 ms`, `772.0 RPS`, `0` errors), filterable Before vs. After engineering matrix, and `v0.1.0 → v0.6.0` version ladder. |

## Roadmap Context

- **`v0.1.0`** — Deterministic SDLC control plane and single-project workflow execution substrate ([archive](../v0.1.0/README.md)).
- **`v0.2.0`** — Full multi-layer architecture: External-Driver-Only execution, Zeus + Hermes federated orchestration, Nyx local context + Dream consolidation, and two-layer workbench ([archive](../v0.2.0/README.md)).
- **`v0.3.0`** — End-to-end live verification and Hermes native persistent CLI + MCP control plane ([archive](../v0.3.0/README.md)).
- **`v0.4.0`** — `Rail → Fence`, unified Zeus/Hermes native CLI + MCP, `pi` + `antigravity (ACP)` dual-driver parity, L0 zero-click checklist + 2-round stop-loss + `Test-Diff` gate, L2 event-grown topology, and `-9,269` net LOC subtraction ([archive](../v0.4.0/README.md)).
- **`v0.5.0`** — True single-dialog multi-project concurrency, per-`db_path` sharded SQLite locks, unified multi-DB cold reconciliation, multi-agent deliberation theater, and dual-layer dynamic topology ([archive](../v0.5.0/README.md)).
- **`v0.6.0` (this archive, `#637`–`#652`)** — Closed-loop Nyx deterministic post-delivery capture and cross-round Align context injection, scoped Zeus recall & freshness, Olympus Council B1 copperplate medallion theater, L0 topbar minimalism & symmetric floating restraint, and two-round live BlackNote v2 empirical proof.

## Viewing Locally

Open either `.html` file directly from a cloned checkout:

```bash
# macOS
open docs/releases/v0.6.0/architecture-v06.html
open docs/releases/v0.6.0/v05-to-v06-evolution.html

# Linux
xdg-open docs/releases/v0.6.0/architecture-v06.html
xdg-open docs/releases/v0.6.0/v05-to-v06-evolution.html
```
