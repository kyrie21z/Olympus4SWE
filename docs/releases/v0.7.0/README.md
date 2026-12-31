# Olympus4SWE `v0.7.0` Release Visual Archive

Self-contained, offline, zero-CDN HTML visual documentation for the **`v0.7.0`** minor release (**"L2 Dynamic Wave DAG, Production Argus VisionQA Forensics Gate, Zeus Screenshot Auto-Report & Nyx 5-Tier Context Hierarchy"**), consolidating all engineering milestones from `v0.6.2` (`4d25364d`) through `#726`, `#728`, `#730`, `#732`, and `#733`.

Both HTML pages open directly via `file://` in any modern browser with zero external scripts, fonts, or stylesheets, include the canonical `OlympusMark` SVG + dark/light inline favicon, and support one-click Light / Dark / System theme switching plus interactive filters.

## Release Snapshot (`v0.6.2 → v0.7.0`)

| Dimension | `v0.6.2` Baseline | `v0.7.0` Current | Evidence / PR |
| :--- | :--- | :--- | :--- |
| L2 Execution Graph Layout | Fixed `Zeus`/`Hermes` side columns consuming horizontal space | **38px clickable top context breadcrumb + 100% canvas-width dynamic wave DAG** (`buildWaveExecutionPlan`, Argus verification & retry loop lanes) | `#726` (`c8147c26`); `DynamicExecutionGraph.tsx`, `waveExecutionGraph.ts`, `waveExecutionGraph.test.ts` |
| Argus Black-Box Visual QA | Eval-only VisionQA prototype outside production harness | **Production `src/olympus/harness/vision_qa/` runtime (~1.5k LOC, zero new deps) + `olympus vision-qa` CLI**; `os_bwrap` `--no-sandbox`/`Popen` fallback, PID/PGID-verified reaping, atomic `sidecar_forensics.json`, mandatory `pageerror`/`console_error`/`5xx` gate, `4xx` false-positive guard, fast-fail `unverified` | `#728` (`e1c78580`); `test_vision_qa_production.py`, `test_web_vision_qa_browser.py` |
| Async Completion Reporting | Users manually checked L2 execution detail after async dispatch | **Queued read-only Zeus auto-report (`disable_tools=True, read_only=True`)** on async delegation & Council/escalation terminal states; zero fake user bubbles, deterministic LLM-error fallback, 1–4 verified `/api/projects/{slug}/verification-artifacts/...` screenshots with lightbox (plain text for backend-only tasks) | `#730` (`c3407ada`); `zeus_completion_report.py`, `zeus_service.py`, `MarkdownContent.tsx`, `test_zeus_completion_report.py` |
| Nyx Scoped Context Isolation | Align received unfiltered project lessons; L2 Worker had no scoped coding-pitfall injection | **Nyx 5-Tier Scoped Context Hierarchy**: L1.5 Council deterministic `LessonLayerClass` filter (`100% WHAT / 0% HOW`); L2 Hephaestus read-only scoped injection (`<=2` project coding lessons, `<=800` chars, zero global `profile.md`/cross-project/archived bleed); L2.5 Argus 100% cold-start zero-Nyx | `#732` (`f51dcc3d`); `classify_lesson_layer`, `filter_council_rendered_brief`, `build_worker_nyx_context`, `test_nyx_scoped_context_hierarchy.py` |
| Pre-Defense & README Sync | Mixed Chinese/English headings and legacy L2 cockpit animation | **Unified canonical English entity names across README 4 highlights** + upgraded dynamic wave DAG cockpit WebP (`feature-l2-cockpit.webp`) | `#733` (`c0a1868e`); `README.md` |
| Codebase & Automated Gates | `113` py / `119` unit / `176` web ts (`113` web tests, `16` invariants in `v0.6.0`) | **`143` py / `126` unit / `200` web ts** (**`163`** frontend unit tests, **`17/17`** architecture invariants) | `src/olympus/**/*.py`, `tests/unit/test_*.py`, `web/src/**/*.{ts,tsx}` |

## Live End-to-End Acceptance Evidence (`blacknote-v2` F8 + F11)

Verified on live `:8765` against the latest `main` build, delivering **F8 (B&W Knowledge Card Export)** and **F11 (`Ctrl+K` Global Command Palette)** end-to-end:

| Verification Item | Measured Result |
| :--- | :--- |
| Backend & frontend unit test suite | **`200/200` passing** (up from `144/144` in `v0.6.0` and `173/173` in `v0.6.2`) |
| Third-party dependencies added | **`0`** (zero new packages) |
| Existing user data integrity | **6/6 original notes intact, zero data loss** |
| Argus Production VisionQA sweep | **84 real PNG screenshots** across Light / Dark / `390px` viewports, **`0` `sidecar_forensics.json` errors** (`0` `pageerror`, `0` `console_error`, `0` `5xx`) |
| Zeus async completion auto-report | **Emitted 14s after terminal state** with **4 verified real screenshots** embedded inline and lightbox-ready |

### Archived Live Acceptance Screenshots (`docs/assets/v0.7.0/`)

| Artifact | Preview Description |
| :--- | :--- |
| [`zeus-auto-report-light.png`](../../assets/v0.7.0/zeus-auto-report-light.png) | L0 Zeus thread automatically emitting post-delivery summary with 4 verified Argus screenshots |
| [`zeus-l2-wave-dag.png`](../../assets/v0.7.0/zeus-l2-wave-dag.png) | L2 Dynamic Wave DAG with 38px top context breadcrumb and full-width wave/Argus loop canvas |
| [`blacknote-f11-cmdk-light.png`](../../assets/v0.7.0/blacknote-f11-cmdk-light.png) | Delivered `blacknote-v2` F11 `Ctrl+K` global command palette in Light theme |
| [`blacknote-f11-cmdk-dark.png`](../../assets/v0.7.0/blacknote-f11-cmdk-dark.png) | Delivered `blacknote-v2` F11 `Ctrl+K` global command palette in Dark theme |

## Included Offline HTML Pages

| Page | Focus | What It Covers |
| :--- | :--- | :--- |
| [architecture-v07.html](architecture-v07.html) | `v0.7.0` End-to-End Architecture Panorama | Interactive layer-filterable panorama covering the L0 Minimalist Workbench & Zeus read-only screenshot auto-report (`#730`), L1.5 Olympus Council with `LessonLayerClass` `100% WHAT / 0% HOW` filter (`#732`), L2 38px top breadcrumb + Dynamic Wave DAG (`#726`) + Hephaestus scoped `<=2` coding lessons / `<=800`-char injection (`#732`), L2.5 Argus cold-start zero-Nyx `os_bwrap` + production `VisionQA` deterministic forensics gate (`#728`), Nyx 5-tier permission matrix, and 7 CI-enforced architecture invariants (`17/17`). |
| [v06-to-v07-evolution.html](v06-to-v07-evolution.html) | `v0.6.x → v0.7.0` Evolution & BlackNote F8+F11 Empirical Scorecard | Four-pillar `v0.6.x → v0.7.0` architectural diff matrix with interactive filters, BlackNote v2 progression (`v0.6.0` `144/144` → `v0.6.2` `173/173` → `v0.7.0` `200/200`, 84 VisionQA PNGs with 0 forensics errors, 14s Zeus auto-report with 4 screenshots), embedded local screenshot gallery (`../../assets/v0.7.0/*.png`), codebase growth metrics, and the complete `v0.1.0 → v0.7.0` version ladder. |

## Roadmap Context

- **`v0.1.0`** — Deterministic SDLC control plane and single-project workflow substrate ([archive](../v0.1.0/README.md)).
- **`v0.2.0`** — External-Driver-Only execution, Zeus + Hermes federated orchestration, Nyx local context + Dream consolidation, and two-layer workbench ([archive](../v0.2.0/README.md)).
- **`v0.3.0`** — End-to-end live verification and Hermes native persistent CLI + MCP control plane ([archive](../v0.3.0/README.md)).
- **`v0.4.0`** — `Rail → Fence`, unified Zeus/Hermes native CLI + MCP, dual-driver parity, stop-loss + `Test-Diff` gate, L2 event-grown topology, and `-9,269` net LOC subtraction ([archive](../v0.4.0/README.md)).
- **`v0.5.0`** — Single-dialog multi-project concurrency, per-`db_path` sharded SQLite locks, unified multi-DB cold reconciliation, and multi-agent deliberation theater ([archive](../v0.5.0/README.md)).
- **`v0.6.0` / `v0.6.2`** — Closed-loop Nyx deterministic post-delivery capture, Olympus Council B1 medallions, L0 symmetric floating restraint, and core monolith modularization ([v0.6.0 archive](../v0.6.0/README.md)).
- **`v0.7.0` (this archive, `#726`–`#733`)** — L2 Dynamic Wave DAG, Production Argus VisionQA & deterministic forensics gate, Zeus read-only async completion auto-report with screenshots, Nyx 5-tier scoped context hierarchy, and BlackNote v2 F8+F11 (`200/200`, 84 PNGs, 14s auto-report) live proof.

## Viewing Locally

Open either `.html` file directly from a cloned checkout:

```bash
# macOS
open docs/releases/v0.7.0/architecture-v07.html
open docs/releases/v0.7.0/v06-to-v07-evolution.html

# Linux
xdg-open docs/releases/v0.7.0/architecture-v07.html
xdg-open docs/releases/v0.7.0/v06-to-v07-evolution.html
```
