# Olympus4SWE `v0.2.0` Release Visuals & Archive

**Milestone:** Establishing the Full Multi-Layer Architecture (`v0.1.0` `8d99eed` → `v0.2.0` `5aba8ae`)

Each Olympus4SWE release archives a self-contained set of architecture and evolution visualization pages under `docs/releases/<version>/`. Every HTML file in this directory inlines its CSS, SVG diagrams, and lightweight interaction scripts with zero external CDN dependencies, so you can open it directly from disk in any browser without a local server or network connection.

## Release Snapshot (`v0.1.0` → `v0.2.0`)

| Dimension | `v0.1.0` (`8d99eed`) | `v0.2.0` (`5aba8ae`) | Evidence |
| :--- | :---: | :---: | :--- |
| First-parent merges on `main` | Baseline | `+167` | `git rev-list --count --first-parent v0.1.0..5aba8ae` |
| Backend Python modules (`src/olympus/**/*.py`) | `61` | `110` | Added `memory/` (Nyx), Zeus/Hermes orchestration, Trust-1 verification |
| Built-in workflows (`src/olympus/graph/workflows/*.yaml`) | `3` | `12` | Added `pstack_*`, `deliberative_blueprint`, `spec_deliberate`, `investigate`, `direct_agent` |
| Coding Agent drivers (`src/olympus/harness/`) | `NativeDriver` + `pi` | `7` external-only | Removed `NativeDriver` (`#252`); added `opencode`, `codex`, `codebuddy`, `zcode`, `claude_code`, `antigravity` |
| Unit & contract test files (`tests/unit/test_*.py`) | `33` | `94` | `+185%` test modules + parallel sharded CI (`#497`, `#528`) |
| Frontend TypeScript modules (`web/src/**/*.{ts,tsx}`) | `47` | `168` | Rebuilt on T3 Code UI primitives + Tailwind v4 (`#380`) + Trust-2 flow (`#528`) |

## Included Pages

| Page | Focus | What It Covers |
| :--- | :--- | :--- |
| [architecture-v02.html](architecture-v02.html) | `v0.2.0` Multi-Layer Architecture Panorama | Interactive layer-filterable system diagram covering L1 Zeus + L2 Ariadne Web Workbench, Zeus + Hermes two-tier orchestration, 12 native workflows & 4-agent alignment, Trust-1 independent verification four-entity loop, Nyx local context substrate, and 7 external `AgentDriver` harnesses. |
| [v01-to-v02-evolution.html](v01-to-v02-evolution.html) | `v0.1.0 → v0.2.0` Architectural Evolution | Quantitative git-backed delta charts, six-dimension before/after comparison table, 6-phase chronological milestone timeline grounded in merged PR numbers, and the `v0.0 → v0.1.0 → v0.2.0 → v0.3.0` roadmap position. |

## Roadmap Context

- **`v0.1.0`** — Deterministic SDLC control plane and single-project workflow execution substrate ([archive](../v0.1.0/README.md)).
- **`v0.2.0` (this archive)** — Full multi-layer architecture established: External-Driver-Only execution, 12 built-in workflows, Zeus + Hermes federated orchestration, Nyx local context + Dream consolidation, Trust-1 independent verification four-entity foundation, and the Zeus-First L1 + Ariadne L2 workbench.
- **`v0.3.0` (next target)** — End-to-end live-verified release candidate adding Trust-2 continuous post-ruling handoff stream and full real-machine acceptance.

## Viewing Locally

Open either `.html` file directly from a cloned checkout:

```bash
# macOS
open docs/releases/v0.2.0/architecture-v02.html
open docs/releases/v0.2.0/v01-to-v02-evolution.html

# Linux
xdg-open docs/releases/v0.2.0/architecture-v02.html
xdg-open docs/releases/v0.2.0/v01-to-v02-evolution.html
```
