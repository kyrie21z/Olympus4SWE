# Olympus4SWE `v0.3.0` Release Visuals & Archive

**Milestone:** End-to-End Trust & Native CLI Control Plane (`v0.2.0` `16cac1f` → `v0.3.0` `3de7685`)

Each Olympus4SWE release archives a self-contained set of architecture and evolution visualization pages under `docs/releases/<version>/`. Every HTML file in this directory inlines its CSS, SVG diagrams, and lightweight interaction scripts with zero external CDN dependencies, so you can open it directly from disk in any browser without a local server or network connection.

## Release Snapshot (`v0.2.0` → `v0.3.0`)

| Dimension | `v0.2.0` (`16cac1f`) | `v0.3.0` (`3de7685`) | Evidence |
| :--- | :---: | :---: | :--- |
| First-parent merges on `main` | Baseline | `+30` | `git rev-list --count --first-parent v0.2.0..3de7685` |
| Hermes control-plane Turn 2 input tokens | `14,974` (stateless replay) | `2,324` (`-84.5%`) | Native persistent CLI + MCP (`#558`, live `pi 1.12.0`) |
| Independent Verifier (`blacknote-v2` J3) | `0/11` (`0` screenshots) | `11/11 PASS` (`27` screenshots, `6` logs) | `os_bwrap` bash + `artifacts_dir` + workspace guard (`#561`, `#565`) |
| Delivered product persistence E2E (J4) | Not passing | `7/7 PASS` (incl. service restart) | Pure-vision zero-API QA (`forensic_errors = 0`) |
| 5-workflow acceptance matrix (J5.1–J5.5) | Blocked by 5 P0/P1 issues | `5/5 PASS` (`37 → 67` unit tests) | `pstack_bugfix`, `craft`, `arena`, `hillclimb` (`1.72x`/`1.63x`), `investigate`+`repo_fast_patch` |
| Spoiler-free NL search optimization | — | `2.19x` ZH / `1.73x` EN | Real natural-language performance optimization without hints |
| Backend Python / Unit Test / Frontend TS files | `110` / `95` / `168` | `113` / `101` / `170` | `src/olympus/**/*.py`, `tests/unit/test_*.py`, `web/src/**/*.{ts,tsx}` |

## Included Pages

| Page | Focus | What It Covers |
| :--- | :--- | :--- |
| [architecture-v03.html](architecture-v03.html) | `v0.3.0` End-to-End Architecture & `Rail → Fence` Horizon | Interactive layer-filterable panorama covering L0/L1/L2 Progressive Trust Workbench, Zeus + Hermes Native CLI/MCP control plane (`#558`), Hephaestus external CLI worker pool in isolated worktrees/`os_bwrap`, Argus independent verifier with `artifacts_dir` + workspace guards (`#561`, `#565`), Nyx local context substrate, and the `v0.4.0` `Rail → Fence` convergence architecture. |
| [v02-to-v03-evolution.html](v02-to-v03-evolution.html) | `v0.2.0 → v0.3.0` Evolution & Live Vision QA Evidence | Quantitative Before/After bar charts (Hermes tokens `-84.5%`, Argus `0/11 → 11/11`, `hillclimb` `1.72x`/`1.63x`, NL search `2.19x`/`1.73x`), filterable Before vs. After comparison table, Step 5 five-workflow acceptance matrix, 5-track PR timeline (`#523`–`#588`), and the `v0.1.0 → v0.4.0` roadmap ladder. |

## Roadmap Context

- **`v0.1.0`** — Deterministic SDLC control plane and single-project workflow execution substrate ([archive](../v0.1.0/README.md)).
- **`v0.2.0`** — Full multi-layer architecture established: External-Driver-Only execution, 12 built-in workflows, Zeus + Hermes federated orchestration, Nyx local context + Dream consolidation, Trust-1 independent verification foundation, and L1/L2 workbench ([archive](../v0.2.0/README.md)).
- **`v0.3.0` (this archive)** — End-to-end live-verified release: Hermes native external CLI persistent sessions + MCP (`#558`), Trust-2 post-ruling delivery flow & L0/L1 evidence drawer (`#528`–`#588`), Stage 1 Intent Guardrail (`#523`, `#538`), Argus `os_bwrap` runtime verification (`11/11`), `blacknote-v2` persistence E2E (`7/7`), 5-workflow matrix (`5/5`), and `送审/` course submission archive.
- **`v0.4.0` (next milestone)** — **`Rail → Fence`**: Markdown Skills (soft cognitive guidance) + deterministic physical primitives (isolated worktree/`bwrap`, frozen benchmark keep/revert, cold-start blind review, independent runtime verification) + dynamic event-driven topology, internalizing vision-driven UI verification.

## Viewing Locally

Open either `.html` file directly from a cloned checkout:

```bash
# macOS
open docs/releases/v0.3.0/architecture-v03.html
open docs/releases/v0.3.0/v02-to-v03-evolution.html

# Linux
xdg-open docs/releases/v0.3.0/architecture-v03.html
xdg-open docs/releases/v0.3.0/v02-to-v03-evolution.html
```
