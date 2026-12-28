# Olympus4SWE `v0.4.0` Release Visual Archive

Self-contained offline visual documentation for the **`v0.4.0`** release (**"Rail to Fence, Unified CLI+MCP Control Plane & Visible Trust"**), covering the 14 verified first-parent merges on `main` from `v0.3.0` (`2a9144a`) through `9ce26a7` (Wave 1A–4B-1).

Every HTML file in this directory inlines all CSS, SVG diagrams, and lightweight interactive scripts with **zero external CDN dependencies**, supports **Light / Dark dual themes**, and opens directly from disk in any modern browser without a server or network connection.

## Release Snapshot (`v0.3.0` → `v0.4.0`)

| Dimension | `v0.3.0` (`2a9144a`) | `v0.4.0` (`9ce26a7`) | Verified Evidence |
| :--- | :---: | :---: | :--- |
| First-parent merges on `main` | Baseline | `+14` | `git rev-list --count --first-parent v0.3.0..9ce26a7` |
| Default execution paradigm | Static YAML workflow rails | **`Rail → Fence`** (Skills + `benchmark_guard`) | `#601`, `#610`; T3 `7.405 ms → 5.122 ms` (`-30.83%` / `~1.45×`) |
| Zeus persistent CLI + MCP (6 turns) | Stateless per-turn replay | **`92.6%–93.5%`** cache hit (`-81.9%` uncached, `0` drops) | `#600`, `#616`; Turn 4–6 `2,581–2,875` vs `37k+` cached prefix |
| Dual-driver parity (`pi` & `antigravity ACP`) | `pi` end-to-end only | **Both end-to-end verified** (`6/6` `DriverCapabilities`) | `#597`, `#616`; `thinking_level=high` preserved (no silent downgrade) |
| Spoiler-free real exam matrix (T1–T4) | T1–T3 pass; T4 absent | **`5/5 PASS`**, `0` schema/stop-loss deadlocks | T1 `snippet-vault` `11/11`, T2 `69/69`, T3 `-30.83%`, T4a `9/9`, T4b 2-round stop-loss |
| Visible Trust & In-Flight QA (`1440×900`) | Modal click for checklist; `6` P2/P3 defects | **Forensic `0`**; L0 0-click checklist; In-Flight focus + `dg-inspector` | `#598`, `#605`, `#616`; `0 Unclassified`, `0` empty static tables |
| `pkill -9` cold reconciliation | Stale `running` zombies | `running` **`2 → 0`**, bogus `clarify` **`0 → 0`** | `#595`, `#610`; deterministic `reconcile_zombie_runs` |
| Legacy verification stack subtraction | Parallel `verify_product.py` + `acceptance.py` | **Net `-9,269` LOC** (`+635 / -9,904`, 52 files) | `#619`; retired duplicate stacks, kept `specs/` + `receipts/` + `artifacts/` |
| Backend Python / Unit Test / Frontend TS files | `113` / `101` / `170` | **`112` / `111` / `172`** | `src/olympus/**/*.py`, `tests/unit/test_*.py`, `web/src/**/*.{ts,tsx}` |

## Included Pages

| Page | Focus | What It Covers |
| :--- | :--- | :--- |
| [architecture-v04.html](architecture-v04.html) | `v0.4.0` `Rail → Fence` Full-Stack Architecture | Interactive layer-filterable panorama covering Zeus & Hermes unified native persistent CLI + MCP, `pi` + `antigravity (ACP)` dual-driver parity (`6/6` `DriverCapabilities` + optional quota fallback + `No Silent Thinking-Level Downgrade`), deterministic physical fences (`Test-Diff` audit gate, `benchmark_guard` keep/revert primitive, `os_bwrap` cold-start Argus + 2-round stop-loss, startup cold reconcile), L0 zero-click checklist + L2 event-grown 4-god graph & In-Flight `1440×900` observability, plus the `-9,269` LOC subtraction map and 7 CI-enforced invariants. |
| [v03-to-v04-evolution.html](v03-to-v04-evolution.html) | `v0.3.0 → v0.4.0` Live Acceptance & Evolution Dashboard | Four-layer Go/No-Go scorecard, quantitative Before/After visual comparison bars (Zeus cache hit `92.6%–93.5%` / `-81.9%` uncached, T3 `7.405 ms → 5.122 ms`, `pkill -9` zombie `2 → 0`, `-9,269` LOC subtraction), spoiler-free T1–T4 exam cards (`snippet-vault` 0→1 cross-stack, `blacknote-v2` bugfix/hillclimb/T4a/T4b), filterable Before vs. After matrix, Wave 1A–4B-1 delivery timeline (`#595`–`#619`), and the `v0.1.0 → v0.5.0` roadmap ladder (`v0.4.1` dual-state topology, `v0.5.0` multi-project concurrency). |

## Roadmap Context

- **`v0.1.0`** — Deterministic SDLC control plane and single-project workflow execution substrate ([archive](../v0.1.0/README.md)).
- **`v0.2.0`** — Full multi-layer architecture established: External-Driver-Only execution, Zeus + Hermes federated orchestration, Nyx local context + Dream consolidation, Trust-1 independent verification skeleton, and two-layer workbench ([archive](../v0.2.0/README.md)).
- **`v0.3.0`** — End-to-end live verification and Hermes native persistent CLI + MCP control plane ([archive](../v0.3.0/README.md)).
- **`v0.4.0` (this archive)** — **`Rail → Fence`**, unified Zeus/Hermes native CLI + MCP, `pi` + `antigravity (ACP)` dual-driver parity, L0 zero-click checklist + 2-round stop-loss + `Test-Diff` gate, L2 event-grown topology & In-Flight observability, startup cold reconciliation, and `-9,269` net LOC legacy verification subtraction.
- **`v0.4.1` (next milestone)** — Dual-state dynamic progress topology combining solid-line MCP runtime facts with dashed-line `update_plan` live intent trajectories.
- **`v0.5.0` (future milestone)** — True single-dialog multi-project concurrent development across coordinated workspaces and Hermes orchestrators.

## Viewing Locally

Open either `.html` file directly from a cloned checkout:

```bash
# macOS
open docs/releases/v0.4.0/architecture-v04.html
open docs/releases/v0.4.0/v03-to-v04-evolution.html

# Linux
xdg-open docs/releases/v0.4.0/architecture-v04.html
xdg-open docs/releases/v0.4.0/v03-to-v04-evolution.html
```
