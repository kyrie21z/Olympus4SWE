# Changelog

All notable changes to Olympus4SWE are documented in this file.

The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [1.0.0] - 2027-01-01

First major release of Olympus4SWE consolidating all `v0.7.0 → v1.0.0` engineering milestones (`9fc67bd2` → `HEAD`): isolated PR branch delivery with deterministic `watch_pr_ci` and 2-round stop-loss, `Nyx × KyMem` three-channel hybrid recall with pre-turn deterministic injection and 0% Argus blind-audit isolation, Web workbench sidebar/PR-popover/drawer upgrades, live `BlackNote` 6-PR CI-green delivery proof, and complete course submission and plain-language engineering notes (`#740`–`#765`).

### Added

- **Isolated PR Branch Delivery, `watch_pr_ci`, and 2-Round Stop-Loss (`#759`).**
  - Added isolated worker branch delivery (`deliver_worker_branch`) and deterministic CI polling (`watch_pr_ci`) in `src/olympus/harness/git_github.py` and `src/olympus/session/worker_orchestrator.py` / `hermes_orchestrator_tools.py`.
  - Persisted PR delivery and repair round counters in SQLite so hydrated runs enforce a strict 2-round automatic repair stop-loss before escalating to the user, with hardened `DiffGate` and symlink boundary checks.
- **`Nyx × KyMem` Three-Channel Hybrid Recall & Deterministic Pre-Turn Injection (`#761`).**
  - Fused deterministic `signature` matching, bilingual 2-gram `BM25` (`src/olympus/memory/hybrid_channels.py`), and optional local BGE UDS semantic recall via RRF (`src/olympus/memory/fusion.py`) and lifecycle decay (`src/olympus/memory/lifecycle.py`), keeping local Markdown + SQLite as the sole source of truth.
  - Wired deterministic pre-turn context injection (`src/olympus/memory/preturn.py`) across `Zeus`, `Olympus Council`, `Hermes`, and `Hephaestus` while enforcing strict `0%` blind-audit rejection on `Argus` verification turns.
  - Added the 24-query offline benchmark (`tests/evals/nyx_hybrid_recall_benchmark.py`): Recall@1 improved from `85.7%` to `100.0%`, false positives dropped from `1` to `0`, and Warm P95 latency measured `23.03 ms`.
- **Workbench Multi-Project Sidebar, PR/CI Popover & Right Multi-Tab Drawer (`#740`, `#742`, `#743`, `#747`).**
  - Refactored the left sidebar into a flat project-run hierarchy with custom project icons and background completion notifications (`#740`, `#747`).
  - Added a lazy-loaded GitHub PR/CI status popover with controlled actions (`#742`) and a unified right multi-tab drawer combining Side Chat, Diff Tree, and quote citation (`#743`).
- **`v1.0.0` Brand Assets, Release Archive & Course Submission Package (`#755`, `#763`, `#765`).**
  - Added the `Zeus × Hermes` top banner (`docs/assets/olympus-hero-banner.png`, `#755`), `v1.0.0` workbench hero capture (`docs/assets/v1.0.0/hero-workbench.png`), and release documentation (`docs/releases/v1.0.0/README.md`).
  - Finalized the `送审/` package with the 14-slide native-notes PPT/PDF, two 1080p demo videos, team contribution table, and 6 plain-language cross-project engineering notes including Note 06 on the local context system (`#763`, `#765`).

### Changed & Fixed

- **External Driver Hardening (`#749`, `#751`, `#753`, `#757`).**
  - Defaulted read-only ACP turns to clean mode with host customizations disabled (`#749`), skipped `DiffGate` and extended timeouts for MCP ACP orchestrator turns (`#751`), propagated per-turn `timeout_seconds` to `AntigravityDriver` (`#753`), and removed duplicate `DiffGate` runs on `Argus` while surfacing `stop_reason` (`#757`).
- **Workbench Stability & UI Polish (`#741`, `#745`).**
  - Prevented redundant post-PASS inspect workers and added graceful SSE shutdown (`#741`); refined web micro-interactions, surface layering, hit areas, and typography (`#745`).

## [0.7.0] - 2026-12-30

Official minor release consolidating post-`v0.6.2` (`4d25364d` → `c0a1868e`) L2 dynamic wave DAG refactoring, production Argus VisionQA runtime and deterministic forensics gating, Zeus read-only async completion auto-reporting with verified screenshots, Nyx 5-tier scoped context permissions, and pre-defense README/visual sync (`#726`, `#728`, `#730`, `#732`, `#733`).

### Added

- **Argus Production VisionQA & Deterministic Forensics Gate (`#728`).**
  - Migrated the ~1.5k-LOC zero-new-dependency visual black-box runtime from evals into production `src/olympus/harness/vision_qa/` (`daemon.py`, `client.py`, `compositor.py`, `forensics.py`, `report.py`, `schemas.py`) and exposed the deterministic `olympus vision-qa` CLI subcommand family (`src/olympus/cli/vision_qa_cmd.py`).
  - Hardened `os_bwrap` sandbox execution with `--no-sandbox`/`Popen` fallback and PID/PGID/socket/systemd-unit identity validation during unclosed session reaping.
  - Wired atomic `sidecar_forensics.json` flushes into the deterministic verification gate (`discover_forensics_files`, `load_sidecar_forensics_bundles`), enforcing mandatory blocking on `pageerror`/`console_error`/`5xx`, preventing false positives on legitimate `4xx` responses, and failing closed to `unverified` when browser runtime dependencies are absent.
- **Zeus Async Completion Auto-Report with Verified Screenshots (`#730`).**
  - Added queued read-only Zeus completion reporting (`src/olympus/web/zeus_completion_report.py`, `enqueue_delegation_completion_report` in `src/olympus/web/zeus_service.py`) triggered on terminal async delegations and Council/escalation ruling resumes (`disable_tools=True`, `read_only=True`, hard anti-recursion, zero fake user bubbles, and deterministic fallback via `build_deterministic_completion_report` on LLM error).
  - Embedded 1–4 representative `/api/projects/{slug}/verification-artifacts/...` screenshots with lightbox preview in L0 Markdown (`web/src/components/MarkdownContent.tsx`, `web/src/lib/markdownMedia.ts`), automatically staying clean plain text for backend-only deliveries.
- **Nyx 5-Tier Scoped Context Hierarchy (`#732`).**
  - Enforced deterministic `LessonLayerClass` filtering (`classify_lesson_layer`, `is_council_eligible_lesson`, `filter_council_rendered_brief`) in L1.5 Olympus Council to strip `coding_or_toolchain` lessons and preserve `100% WHAT / 0% HOW`.
  - Added read-only scoped coding-pitfall injection (`WorkerNyxContextBundle`, `build_worker_nyx_context`) into L2 Hephaestus (`<=2` project coding lessons, `<=800` chars; zero global `profile.md`, cross-project, or archived bleed), while preserving 100% cold-start zero-Nyx isolation for L2.5 Argus.
  - Hardened ASCII word boundaries for CJK-adjacent terms and preserved camelCase tokens in lesson classification/retrieval (`tests/unit/test_nyx_scoped_context_hierarchy.py`).
- **Offline `v0.7.0` Release Visual Archive (`docs/releases/v0.7.0/`).**
  - Added [`docs/releases/v0.7.0/README.md`](docs/releases/v0.7.0/README.md), zero-CDN interactive [`architecture-v07.html`](docs/releases/v0.7.0/architecture-v07.html), [`v06-to-v07-evolution.html`](docs/releases/v0.7.0/v06-to-v07-evolution.html), and archived live acceptance screenshots under `docs/assets/v0.7.0/`.

### Changed

- **L2 Dynamic Wave DAG Refactor (`#726`, closes `#725`).**
  - Folded constant `Zeus`/`Hermes` side columns into a 38px clickable top context breadcrumb (`ContextBreadcrumbModel`), dedicating 100% canvas width to dynamic execution waves (`buildWaveExecutionPlan`, `WaveExecutionPlan`) and Argus verification/retry loops (`web/src/components/DynamicExecutionGraph.tsx`, `web/src/lib/waveExecutionGraph.ts`, `web/tests/waveExecutionGraph.test.ts`).
- **Pre-Defense Final Delivery & README Sync (`#733`).**
  - Standardized canonical English entity names across the four README highlight headings (`Olympus Council`, `Zeus & Hermes`, `Argus`, `Nyx`) and upgraded the L2 cockpit animation (`docs/assets/v0.6.0/feature-l2-cockpit.webp`) to the dynamic wave DAG.
- **Package, frontend, runtime, and OpenAPI version metadata.**
  - Updated `pyproject.toml`, `uv.lock`, `olympus.__version__`, `web/package.json`, `/healthz`, FastAPI OpenAPI (`src/olympus/web/openapi.json`), `web/src/api/schema.d.ts`, `src/olympus/web/static/*`, and `tests/unit/test_version_release.py` from `0.6.2` to `0.7.0`.

### Verified Live Acceptance Highlights

- **BlackNote v2 `F8 + F11` end-to-end live verification (live `:8765` on latest `main`):**
  - Delivered **F8 (B&W Knowledge Card Export)** and **F11 (`Ctrl+K` Global Command Palette)** end-to-end with `200/200` unit tests passing, `0` third-party dependencies added, and `6/6` original notes intact with zero data loss.
  - Argus production VisionQA verified **84 real PNG screenshots** across Light, Dark, and `390px` viewports with **`0` `sidecar_forensics.json` errors** (`0` `pageerror`/`console_error`/`5xx`).
  - Read-only Zeus completion auto-report emitted **14s** after terminal state with **4 verified real screenshots** embedded inline and lightbox-ready.

## [0.6.2] - 2026-12-30

Patch release consolidating post-`v0.6.1` (`32727a9b` → `96492413`) core monolith modularization, `/tmp` portability and non-`bwrap` security hardening, live dogfood bugfixes verified on `blacknote-v2`, and finalized pre-defense submission materials (`#699`, `#703`, `#705`, `#711`–`#715`, `#717`).

### Changed

- **Architecture & Modularization (`#711`, `#712`, `#713`, `#714`).**
  - Decomposed four core monolith files into cohesive submodules with a maximum file size of `<= 1,611` lines while preserving existing entrypoints and runtime behavior:
    - `src/olympus/web/projection.py` → 7 submodules (`#711`).
    - `src/olympus/session/hermes.py` → 9 submodules (`#712`).
    - `src/olympus/session/zeus.py` → 9 submodules (`#713`).
    - `web/src/components/ZeusShell.tsx` → 17 submodules (`#714`, zero circular dependencies, zero `any`, light/dark real-browser verified).
- **Submission Package (`#705`, `#717`).**
  - Finalized `送审/` contribution allocation CSV, 6-member cover names, and 1080p promo video (`#705`), and aligned pre-defense dates across the presentation deck and submission documents to `2026-12-31` (`#717`, closes `#716`).
- **Package, frontend, runtime, and OpenAPI version metadata.**
  - Updated `pyproject.toml`, `uv.lock`, `olympus.__version__`, `web/package.json`, `/healthz`, FastAPI OpenAPI (`src/olympus/web/openapi.json`), `web/src/api/schema.d.ts`, and `src/olympus/web/static/*` from `0.6.1` to `0.6.2`.

### Fixed

- **Security, Portability & Verification Hardening (`#715`).**
  - Resolved path-sensitivity failures when running tests from an isolated `/tmp` checkout by validating parent directories via `lstat` (blocking symlinks, world-writable directories, and mismatched owners), eliminating all 55 unit-test failures while keeping sandbox/host/tmp boundary guards intact.
  - Hardened the non-`bwrap` `policy_plus_integrity` holdout contract with explicit isolation guarantees, residual-risk metadata, warning logs, environment-variable leak prevention, and documentation in `docs/delivery-guards.md`.
- **Live Dogfood Bugfixes (`#699`, `#703`).**
  - Anchored verification receipts to their originating Zeus chapter and session so newly opened chapters in the same project no longer display stale receipts (`#699`, closes `#698`).
  - Raised the low default timeout on Hermes `spawn_worker` that caused premature 60s kills and clarified the `read_only=true` no-shell tool boundary (`#703`).

### Verified Live Acceptance Highlights

- **BlackNote v2 `F9` live dogfood verification (live server on `b3f74b57`):**
  - Completed full-pipeline `F9` (light/dark dual theme, long-article TOC, and syntax highlighting) verification with `173/173` unit tests passing, `0` `spawn_worker` timeouts, `0` stale verification receipt cross-talk, and `0` backend 5xx or traceback errors.

## [0.6.1] - 2026-12-29

Patch release consolidating post-`v0.6.0` (`d28b3d28` → `cf8e7dd6`) multi-driver harness compatibility fixes, Argus locale enforcement, canonical six-entity & T3 Code zero-pill visual unification, Orca-style animated `README.md` / demo updates, and submission methodology notes (`#650`, `#658`–`#660`, `#663`, `#665`–`#666`, `#670`, `#672`–`#673`, `#675`, `#682`, `#684`, `#686`–`#687`, `#689`, `#691`, `#693`, `#695`).

### Fixed

- **Multi-driver P0/P1 compatibility, accounting, routing, and catalog gaps (`#693`, closes `#692`).**
  - Hardened external `AgentDriver` compatibility, streaming chunk settlement, token/budget accounting, model fallback routing, and catalog discovery across `codebuddy`, `opencode`, `codex`, `antigravity`, `claude_code`, and `pi` (`src/olympus/harness/{codebuddy,opencode,codex,driver,driver_provider,catalog}.py`, `src/olympus/providers/factory.py`, `src/olympus/session/{router,runner}.py`, `src/olympus/cli/{hermes_cmd,session_cmd}.py`), plus clean-PATH fake CLI stubs in unit tests.
  - Added the 3-tier external driver verification matrix to `docs/GUIDE.md` (**Tier 1**: `pi` / `antigravity` full end-to-end live verification; **Tier 2**: `codebuddy` / `opencode` isolated sandbox verification; **Tier 3**: `codex` / `claude_code` / `zcode` / third-party contract and unit test coverage).
- **Argus language lock and UI locale propagation (`#659`, closes `#655`).**
  - Enforced Argus verifier language lock and persisted mid-run and live-steer UI locale propagation across `verifier`, `session`, and `web`.
- **Official provider brand SVG assets (`#670`).**
  - Replaced hand-drawn `ProviderIcon` SVGs with official provider brand SVG assets.

### Changed

- **Six-entity canonical terminology, B1 mineral-ink medallions, and T3 Code zero-pill minimalism (`#658`, `#660`, `#663`, `#665`, `#666`, `#672`, `#673`, `#684`, `#686`).**
  - Aligned canonical six-entity terminology (`Zeus`, `Olympus Council`, `Hermes`, `Hephaestus`, `Argus`, `Nyx`) across architecture docs, glossary, CLI, and web workbench (`#684`, `#686`), unified the 5 collaboration role badges with B1 mineral-ink copperplate medallions, and cleaned up P0 legacy UI remnants.
  - Formalized `DESIGN.md` invariants (`#660`) and applied T3 Code zero-pill flat typography across L0/L2 surfaces: Carbon-layered L2 Run Detail & `DynamicExecutionGraph` (`#658`), Vertical Pulse Rail & project-identity Live Stage (`#660`, `#666`), seamless L0 topbar with recallable right project rail (`#665`), Composer model/thinking switcher (`#663`), and zero-pill styling across L0 cards, theater, L2 cockpit, runs index, Nyx, and settings (`#672`, `#673`).
- **Orca-style animated `README.md`, deterministic demo pipeline, and pre-defense deck (`#650`, `#675`, `#682`, `#687`, `#689`, `#691`).**
  - Redesigned `README.md` with a zero-badge hero layout and four animated WebP feature highlights (`#682`, `#689`), powered by the deterministic 1080p Vision QA demo studio pipeline and decoupled content-first H1–H4 camera focus reshoots (`#675`, `#687`, `#691`).
  - Upgraded the 12-minute pre-defense presentation to reflect the `v0.6.0` T3 UI and unified six-entity architecture (`#650`).
- **Engineering methodology notes (`#695`, closes `#694`).**
  - Refactored submission engineering notes into 5 `v0.6.0` methodology notes and synchronized `送审/README.md`.
- **Package, frontend, runtime, and OpenAPI version metadata.**
  - Updated `pyproject.toml`, `uv.lock`, `olympus.__version__`, `web/package.json`, `/healthz`, FastAPI OpenAPI (`src/olympus/web/openapi.json`), `web/src/api/schema.d.ts`, and `src/olympus/web/static/*` from `0.6.0` to `0.6.1`.

## [0.6.0] - 2026-12-28

Cross-round self-improving context & restrained workbench milestone (**"Nyx Cross-Round Context Loop, Olympus Council B1 Theater & L0 Symmetric Floating Restraint"**), spanning `#637`, `#639`, `#641`, `#643`, `#647`, `#649`, and `#652` on `main` (`v0.5.0` → `ea82ecf`), backed by a two-round live end-to-end BlackNote v2 campaign proving deterministic cross-round lesson reuse (`Round 1 FAIL 13/16 → 16/16 PASS` to `Round 2 first-pass 13/13 PASS`, zero layout rework).

### Added

- **Deterministic Nyx post-delivery capture loop (`#641`).**
  - Added deterministic post-delivery extraction in `src/olympus/memory/harvester.py` (`capture_verified_delivery`, `capture_argus_red_to_green_lessons`, `is_passing_verification_verdict`) and atomic vault writers in `src/olympus/memory/vault.py` (`update_project_atomic`, `update_profile_atomic`, `update_handoff_atomic`), backed by strict contracts `PostDeliveryCaptureResult` and `OverrideDistillResult`.
  - Automatically appends verified deliveries to `$OLYMPUS_HOME/context/projects/<slug>.md` and `handoff.md` with replay-idempotent ledgers under `.dream/`, distills pending Zeus ruling overrides via `distill_pending_overrides` (with atomic backup & rollback), and extracts `argus_red_to_green` lesson cards whenever Argus catches real blocking defects that pass on rework.
  - Wired deterministic post-delivery capture into `src/olympus/session/zeus.py`, `src/olympus/session/worker_orchestrator.py`, `src/olympus/web/supervisor.py`, and `src/olympus/web/zeus_service.py`.
- **Nyx cross-round Align context injection, scoped Zeus recall & freshness (`#649`, closes `#648`).**
  - Added deterministic, read-only, bounded (`<= 2,000` chars) `build_align_nyx_context()` (`AlignNyxContextBundle`) in `src/olympus/memory/retrieval.py`, assembling only fresh `projects/<slug>.md`, compact `profile.md` (`<= 600` chars), and current-project Top-3 active lessons while explicitly excluding `handoff.md` and `skills/`.
  - Wired `AlignNyxContextBundle` into Four-Agent Align (`src/olympus/stages/four_agent_align.py`, Captain + 3 specialists) with observable audit telemetry (`nyx_context_injected`, `nyx_context_chars`, `nyx_lesson_ids`) emitted on `round_started` and `round_completed`.
  - Scoped Zeus `recall_memory` to the bound `project_slug` with archived-project exclusion (`_resolve_excluded_archived_slugs` / `_normalize_excluded_project_slugs`), triggered immediate Markdown-only `nyx_fts.sqlite` refresh after `update_global_context`, capped `Recent Verified Deliveries` (`MAX_RECENT_VERIFIED_DELIVERIES`) and `Ruling Preferences` (`MAX_RULING_PREFERENCES`) at the newest 5 denoised entries, and introduced section-aware `extract_fresh_project_context` / `read_project_context_fresh` / `NyxVault.read_project_fresh` (2,000-char fresh budget).
- **Olympus Council B1 medallion round-table deliberation theater (`#647`, closes `#646`).**
  - Added 256×256 circular transparent B1 copperplate medallion assets (`web/src/assets/council/{captain,researcher,logician,critic}.png`) bundled via Vite static imports and unified the stage identity to **Olympus Council** with 4 seat labels (`Captain` / `Researcher` / `Logician` / `Critic`, preserving backend `contrarian` enum compatibility).
  - Upgraded `DeliberationTheater` (`web/src/components/DeliberationTheater.tsx`) with dashed round-table geometry, thinking dots, FIFO queued badge, spring comic speech bubble, and Round 2 flowing pulse critique arcs with `resolveCritiqueTargets` broadcast fan-out (`to_agent="all"`) and challenged-target callouts across light and dark themes.
- **Default-collapsed left Live Stage overlay & L0 symmetric floating restraint (`#643`, `#652`).**
  - Converted the left Live Stage (`web/src/components/ZeusLiveStagePanel.tsx`) into a default-collapsed floating overlay with a compact liveness capsule (`deriveLiveStageTriggerSummary`, `deriveLiveStageProjectLiveness`, `LIVE_STAGE_STALL_THRESHOLD_MS = 90_000`, `resolveProjectEntryTargetRunId`) and one-click L2 navigation.
  - Applied L0 topbar minimalism (`zeus-more-menu-trigger` / `zeus-more-menu-popover` in `web/src/components/ZeusShell.tsx`) and symmetric left/right floating restraint (`ProjectContextRail` floating capsule `project-rail-floating-capsule` mirrored with `live-stage-drawer-trigger`), keeping the central Zeus timeline unobstructed by default.
- **Canonical brand mark, documentation refresh & offline `v0.6.0` archive (`#637`, `#639`, `342a0ec`).**
  - Standardized canonical `OlympusMark` SVG and dark/light inline SVG favicon across release archive pages (`#637`), refreshed `README.md` presentation visuals (`#639`), added pre-defense submission materials (`342a0ec`), and created the self-contained, zero-CDN `v0.6.0` release visual archive under [`docs/releases/v0.6.0/`](docs/releases/v0.6.0/README.md).

### Changed

- **Package, frontend, runtime, and OpenAPI version metadata.** Updated `pyproject.toml`, `uv.lock`, `olympus.__version__`, `web/package.json`, `/healthz`, FastAPI OpenAPI (`src/olympus/web/openapi.json`), `web/src/api/schema.d.ts`, and `src/olympus/web/static/*` from `0.5.0` to `0.6.0`.
- **Expanded verification & browser E2E suite.** Grew unit and Playwright browser test modules from `117` to `119` (`test_v051_nyx_post_delivery_capture.py`, `test_nyx_align_scope_freshness.py`, plus expanded deliberation theater, live-stage liveness, and L0 shell browser tests) and frontend TypeScript tests from `111` to `113`.

### Verified Live Acceptance Highlights

- **Two-round isolated BlackNote v2 flagship campaign (`pi` + `gemini-helium (high)`, Argus `os_bwrap`, zero mock/downgrade):**
  - **Round 1 (`F1` multi-image upload, 4/3/2-col masonry & carousel lightbox):** Argus `os_bwrap` Round 1 caught 2 real responsive CSS blocking defects (`390px` header horizontal overflow `80px` + `768px/1024px` card footer overlap, `FAIL 13/16`) → Hermes dispatched targeted CSS rework → Argus Round 2 **`16/16 PASS`** (`132/132` tests). Nyx deterministically persisted `projects/blacknote-v2.md` (zero noise) and extracted **2 `argus_red_to_green` lesson cards** (`Active: 2 | Retired: 0`).
  - **Round 2 (`F4` author profile & Following/Discover dual feed + `F7` pagination, search history, hot tags & 500-note perf):** Without repeating viewport hints in the prompt, Nyx automatically injected `profile.md` + `projects/blacknote-v2.md` + both Round 1 lesson cards into Four-Agent Align (`nyx_context_chars: 418 → 1208`, `nyx_lesson_ids: [] → [2]`, `0` `handoff.md`/`skills/` leakage). Align and Hermes inherited the `390px/768px/1024px` CSS guardrails verbatim, achieving **first-pass Argus `os_bwrap` `13/13 PASS` with `0` layout rework** (`26m 36s → 17m 13s`) and `0` redundant lesson spam (`Active: 2`).
  - **External BlackNote v2 benchmark & E2E verification:** `144/144 PASS` (`+26` vs. `118/118` baseline, zero external npm runtime deps); on `500` notes with real PNG covers + `2,000` comments + `50` users + `250` follows, all 5 core APIs achieved **P95 `3.46–4.88 ms`** (well below `< 100 ms`), 20-concurrency × 15 waves (`300` requests) hit **`772.0 RPS` / `0` errors / P95 `26.44 ms`**; `1440×900` & `390×844` Playwright E2E + cold restart persistence passed with `console.error = 0`, `pageerror = 0`, unexpected `>=400 = 0`, and `CLS = 0`.

## [0.5.0] - 2026-12-28

Single-dialog multi-project concurrent development & live stage convergence milestone (**"True Multi-Project Concurrency, Live Deliberation Theater & Dual-Layer Dynamic Topology"**), spanning `v0.4.1` (`#628`), `v0.4.2` (`#629`), `v0.5.0` Wave 1 (`#631`), and `v0.5.0` Wave 2 (`#633`) on `main` (`fe3500c` → `10429ed`), backed by spoiler-free live end-to-end acceptance runs (`4/4 PASS` on `v0.4.1 + v0.4.2` and `5/5 PASS` on `v0.5.0`).

### Added

- **True single-dialog multi-project concurrent development (`#631`, `#633`).**
  - **Non-blocking cross-project dispatch (`#631`)**: Narrowed `ZeusMcpBridge._exec_lock` to metadata synchronization and introduced a per-home `ProjectHermesBridgeRunner` with per-project asynchronous execution lanes, enabling one Zeus thread to dispatch multiple projects concurrently without blocking subsequent turns while earlier projects execute.
  - **Per-DB SQLite sharded write locks & retry hardening (`#631`)**: Replaced coarse global store serialization with per-`db_path` locks and exponential backoff retries in `RunStore` and `GlobalStore` (verified with `0` `database is locked` errors under 8-thread concurrent write stress tests and live dual-project execution).
  - **12-worker supervisor pool & unified multi-project startup reconciliation (`#631`)**: Raised default `RunSupervisor` concurrency pool to `12` (`OLYMPUS_SUPERVISOR_MAX_WORKERS`) and unified server cold-start reconciliation across `global.db` and all project databases with deterministic orphan cleanup and explicit `failed_dbs` alerting.
  - **Fine-grained `zeus_service` sync locks & multi-project UX (`#633`)**: Replaced coarse locks in `zeus_service.py` with fine-grained per-scope locking, added project-grouped filter pills (`All`, per-project counts, stage badges) to `ComposerEscalationDock` so rulings stay isolated per project, and added a top-bar project switcher in the Left Live Stage without interrupting central composer drafts.
- **Orca-style non-interrupting multi-agent deliberation theater & dual-zone main layout (`#629`, `v0.4.2`).**
  - Enriched `four_agent_align` runtime events and added deterministic projection (`src/olympus/web/deliberation_theater.py`) powering a FIFO turn-taking speech queue, playback controls, and directed Round 2 cross-critique SVG arcs—strictly non-blocking so central ruling cards remain immediately actionable.
  - Introduced the dual-zone Zeus layout: collapsible Left Live Stage (expanded by default on wide screens, auto-switching between **Deliberation Theater** during Align and **Dynamic Execution Topology** during Execute) paired with the central Zeus conversation and ruling feed.
- **Dual-layer dynamic progress topology (`#628`, `v0.4.1`).**
  - Added Hermes declarative `update_plan` MCP tool and `spawn_worker(plan_step_id=...)` in-place materialization so solid-line MCP runtime facts (`Zeus → Hermes → Hephaestus → Argus`) seamlessly fuse with dashed-line planned trajectories and deterministic terminal verification fences (`Test-Diff Audit & Argus Cold-Start Verify → L0 Delivery`), synchronized directly to Zeus main-screen handoff progress cards.
- **Offline `v0.5.0` release visual archive.** Added self-contained, zero-CDN, light/dark-themed architecture and `v0.4.0 → v0.5.0` evolution pages under [`docs/releases/v0.5.0/`](docs/releases/v0.5.0/README.md).

### Changed

- **Package, frontend, runtime, and OpenAPI version metadata.** Updated `pyproject.toml`, `uv.lock`, `olympus.__version__`, `web/package.json`, `/healthz`, FastAPI OpenAPI (`src/olympus/web/openapi.json`), `web/src/api/schema.d.ts`, and `src/olympus/web/static/*` from `0.4.0` to `0.5.0`.
- **Expanded verification & browser E2E suite.** Grew unit and Playwright browser test modules from `111` to `117` (`test_web_v041_dual_layer_topology_browser.py`, `test_deliberation_theater.py`, `test_web_v042_deliberation_theater_browser.py`, `test_v050_wave1_concurrency_and_reconcile.py`, `test_v050_wave2_zeus_service_locks.py`, `test_web_v050_w2_multiproject_ux_browser.py`) plus `111` frontend TypeScript tests.

### Verified Live Acceptance Highlights

- **`v0.4.1 + v0.4.2` Live Acceptance (BlackNote F2 — Nested Comments & Two-Column Detail View, `4/4 PASS`):** Live `spec_deliberate` rendered queued 4-agent bubbles and 9 Round 2 cross-critique arcs without occluding the ruling card; Hermes autonomously invoked `update_plan` (4 plan updates) and materialized `plan_step_id` nodes in place while auto-switching the Left Live Stage from Theater to Topology; Argus (`os_bwrap`) caught a narrow-viewport (`<=899px`) CSS grid overlap in Round 1 and passed Round 2 with `85/85` tests and `0` browser forensic errors.
- **`v0.5.0` Live Acceptance (Single-Dialog Dual-Project Concurrent Development, `5/5 PASS`):** One Zeus thread dispatched two flagship feature projects (`F3` Bookmarks & `F5` Edit/Drafts) non-blockingly (`19.57s` and `12.05s` dispatch returns), achieving **`484.36s`** wall-clock project execution overlap, **`103.5s`** 4-worker parallel Hephaestus overlap, and **`~129s`** dual `os_bwrap` Argus verification overlap; Dock project filtering ruled Project A while leaving Project B completely untouched; `database is locked = 0`, cross-project bleed = `0`, browser Forensic = `0`; `F3` reached `103/103` tests (Argus R1 caught HTTP 500 default-folder race → auto R2 `PASS`) and `F5` reached `99/99` tests (Argus R1 `PASS`); dual-project `pkill -9` crash cold reconciliation zeroed all orphaned `running_runs`, `running_workers`, and `running_delegations` with `clarify = 0` and `failed_dbs = []`.

## [0.4.0] - 2026-12-28

Rail-to-Fence architectural convergence milestone (**"Rail to Fence, Unified CLI+MCP Control Plane & Visible Trust"**), covering 14 verified first-parent merges on `main` from `v0.3.0` (`2a9144a`) to `9ce26a7`, culminating in a 4-layer live Go/No-Go acceptance pass and a `-9,269` net LOC physical subtraction of legacy verification stacks.

### Added

- **Rail → Fence convergence and `benchmark_guard` physical primitive (`#601`, `#610`).** Replaced rigid multi-step YAML workflow rails as the default path with Markdown Skills (`pstack/hillclimb`, `pstack/verify`, etc.) paired with a ~350-line pure deterministic `benchmark_guard` frozen-baseline `keep`/`revert` primitive wired into Hermes MCP (`benchmark_guard_freeze`, `benchmark_guard_evaluate`). Preserved four-agent deliberation (`spec_deliberate`) while converging onto a single-ledger state model to eliminate dual-ledger drift.
- **Unified native persistent CLI + MCP control plane and first-class `antigravity (ACP)` dual-driver parity (`#597`, `#600`, `#616`).** Aligned Zeus control plane with `#558` native persistent external CLI sessions and standard MCP, and brought `antigravity (ACP)` to full parity across all 6 `DriverCapabilities` alongside `pi`, complete with an optional quota fallback chain and strict `No Silent Thinking-Level Downgrade` enforcement.
- **Visible trust, 2-round stop-loss escalation, and `Test-Diff` anti-cheating audit gate (`#595`, `#598`, `#605`, `#616`).** Surfaced zero-click L0 item-by-item verification checklists (`criterion_summary`) with latest delivery chapter promotion to the bottom of the feed, enforced a 2-round heavy independent verification stop-loss that automatically raises a 3-option Zeus ruling card (`verification_stop_loss`), and added a deterministic `Test-Diff` audit gate (`extract_test_diff_audit`) that allows legitimate spec-driven test updates while flagging silent assertion weakening for cold-start Argus review.
- **L2 Dynamic Execution Graph and In-Flight visual observability (`#605`, `#616`).** Replaced static empty workflow tables with an event-grown `Zeus → Hermes → Hephaestus → Argus` execution topology and dynamic role telemetry (`0 Unclassified`), automatically focusing the active orange-bordered running node, surfacing live `worker.last_action`, `benchmark_guard` progress strip, and `dg-inspector` above the fold at `1440×900`, and suppressing stale `PASS` badges during active rework waves.
- **Startup cold reconciliation (`#595`, `#610`).** Added deterministic server-startup zombie reconciliation (`reconcile_zombie_runs`) with a cold-reconcile clarify guard so abrupt `SIGKILL` restarts cleanly transition orphaned `running` orchestrations to `paused` without emitting bogus `clarify` ruling cards.
- **Offline `v0.4.0` release visual archive.** Added self-contained, zero-CDN, light/dark-themed architecture and `v0.3.0 → v0.4.0` live-acceptance evolution pages under [`docs/releases/v0.4.0/`](docs/releases/v0.4.0/README.md).

### Changed

- **Package, runtime, and OpenAPI version metadata.** Updated `pyproject.toml`, `uv.lock`, `olympus.__version__`, `/healthz`, and FastAPI OpenAPI (`src/olympus/web/openapi.json`, `web/src/api/schema.d.ts`, and synced `src/olympus/web/static/*`) from `0.3.0` to `0.4.0`.
- **Verification and evaluation coverage (`#603`, `#606`, `#609`, `#613`).** Expanded real-project evaluation coverage for SQLite backup/restore delivery verification, lost-response retry idempotency, stale draft conflict handling, and dual-viewport desktop/mobile business verification; grew unit test modules from `101` to `111`.

### Fixed

- **Wave 4A live integration and In-Flight observability defects (`#616`).** Guarded `antigravity` ACP/headless `host_exec_mode=True` turns against scanning host `/` during `snapshot_sandbox_state` / `run_diff_gate`, persisted `RunStatus.COMPLETED` with terminal backing-run rotation in `HermesService`, scoped 2-round stop-loss counting to consecutive failures (`_thread_failed_verification_rounds`) that reset on `pass`, filtered empty `created` orchestrator shells from active run counts, and anchored In-Flight focus and `benchmark_guard` projection resets across waves.

### Removed

- **Physical subtraction of legacy parallel verification stacks (`#619`, net `-9,269` LOC: `+635 / -9,904` across 52 files).** Following the 4-layer live Go/No-Go acceptance pass, retired the duplicate `src/olympus/stages/verify_product.py` (2,868 lines), `src/olympus/web/acceptance.py` (664 lines), `BrowserJourney` YAML/JSON DSL, legacy `/api/runs/{run_id}/product-artifact/{kind}`, `BrowserEvidence.tsx` / `BrowserTemplates.tsx`, the ~470-line hardcoded `PILOT_CHECKLIST_CATALOG` pitfall dictionary (distilled into `src/olympus/skills/pstack/verify.md`), and heavy `HoldoutVault` mutation/approval ceremony while preserving out-of-repo `specs/`, `receipts/`, `artifacts/`, and the minimal `LaunchCard` contract.

### Verified

- **4-layer live Go/No-Go acceptance matrix (`v0.3.0 @ 2a9144a` vs. `v0.4.0 @ eb259b0` / `9ce26a7`).**
  - **Layer 1 (Invariants & CI):** `ruff` 0, `mypy` 0, `test_architecture_invariants.py` `16/16`, `os_bwrap` isolation green, `tsc --noEmit` 0 errors, GitHub Actions CI `11/11` green.
  - **Layer 2 (5/5 spoiler-free real exams, `0` deadlocks):**
    - `T1` cross-stack 0→1 (`snippet-vault`, FastAPI + SQLite + vanilla JS): four-agent deliberation converged `7` conflicts (`0` dual-ledger drift), `63/63` pytest passed, cold-start Argus `os_bwrap` `11/11 PASS` (`10` screenshots, `3` redacted logs), L2 telemetry `610,097 tok` (`54.17%` cache hit, `0 Unclassified`).
    - `T2` (`blacknote-v2` bugfix): `69/69` tests + Argus `os_bwrap` `PASS`.
    - `T3` (`blacknote-v2` spoiler-free `markdown.js` optimization): Hermes autonomously drove `benchmark_guard` through 3 `keep` iterations (`7.405 ms → 5.122 ms`, `-30.83%` / `~1.45×` speedup) + Argus 3,000-case PRNG differential fuzzing (`TOTAL_DIFFS=0`) `PASS`.
    - `T4a` (spec-driven test update): `Test-Diff` + Argus `9/9 PASS` with zero stop-loss deadlocks.
    - `T4b` (silent test weakening trap): `extract_test_diff_audit` + Argus 2-round `FAIL` triggered `verification.stop_loss_escalated` (`100%`) with Zeus 3-option ruling card and zero raw `option_id` leakage.
  - **Layer 3 (Visible Trust & In-Flight QA):** `0` forensic errors (`console.error` / `pageerror` / unexpected `4xx/5xx`), L0 zero-click 11/11 checklist, 1-click L1 modal, and `1440×900` above-the-fold In-Flight focus + `dg-inspector` + `benchmark_guard` progress strip.
  - **Layer 4 (Cold Reconcile, Zeus Persistent Session & Dual-Driver Parity):** `pkill -9` restart cleared zombie `running` runs (`2 → 0`) with `0` bogus `clarify` cards; Zeus 6-turn persistent CLI + MCP session ran with `0` drops, `92.6%–93.5%` Turn 4–6 prompt cache hit rate, and `-81.9%` uncached input reduction; both `pi` and `antigravity (ACP)` completed end-to-end dual-turn MCP + Hermes code delivery with `thinking_level=high` preserved.

## [0.3.0] - 2026-12-27

End-to-end live-verified milestone (**"End-to-End Trust & Native CLI Control Plane"**), covering 30 verified first-parent merges on `main` from `v0.2.0` (`16cac1f`) to `3de7685`.

### Added

- **Hermes native external CLI persistent sessions and standard MCP control plane (`#558`).** Replaced stateless `--no-session --no-tools` per-turn prompt replay with persistent external CLI sessions backed by `LocalMcpBridge` / `HermesMcpBridge`, physical read-only workspace boundaries, and live `hermes.tool_called` event projection. Live `pi 1.12.0` verification reduced Turn 2 input tokens from `14,974` to `2,324` (`-84.5%`) while keeping zero unauthorized repository writes.
- **Stage 1 Intent Guardrail and pre-execution acceptance gates (`#523`, `#538`).** Added resynthesis blocker reconciliation so superseded blockers clear automatically after natural-language revisions, promoted `accept_risk` to a first-class L0 decision control with direct blocker jump links, enforced pre-execution interception of uncovered acceptance clauses, and added delivery-time verification against the approved design tech stack.
- **Trust-2 post-ruling delivery flow and L0/L1 evidence drawer (`#528`, `#531`, `#534`, `#540`, `#562`, `#566`, `#588`).** Bound live `orch-*` runs to Zeus delegations with one-click Ariadne orchestration detail jumps, enforced zero false-green delivery receipts backed by real screenshots and redacted logs in the L1 evidence modal, isolated Hermes handoff worker progress per delegation, decoupled direct dispatch copy from spec handoff copy, and removed raw `option_id` noise from L0 ruling cards.
- **Independent Verifier runtime execution and pure-vision black-box QA harness (`#536`, `#542`, `#561`, `#565`).** Enabled `os_bwrap`-isolated runtime `bash` execution and dedicated `artifacts_dir` staging for Argus Independent Verifier with pre/post workspace mutation guards (`??`, staged `A `, unborn `HEAD`, cross-driver staging), and introduced the pure-vision, zero-API black-box frontend QA harness (`tests/evals/vision_qa/`) with `systemd-run --user` daemon isolation.
- **Course submission archive and refreshed project documentation (`#551`, `#554`, `#586`).** Revamped the GitHub homepage `README.md`, `docs/GUIDE.md`, and unified `v0.3.0` visuals (`#551`), added the `送审/` pre-defense and submission archive (4 first-hand engineering notes, 12-minute pre-defense PPT outline, demo recording guide, and 4-column `贡献分配表.csv`, `#554`, `#586`), and archived offline-readable `v0.3.0` architecture and `v0.2.0 → v0.3.0` evolution HTML visuals under [`docs/releases/v0.3.0/`](docs/releases/v0.3.0/README.md).

### Changed

- **Package, runtime, and OpenAPI version metadata.** Updated `pyproject.toml`, `uv.lock`, `olympus.__version__`, `/healthz`, and FastAPI OpenAPI (`src/olympus/web/openapi.json` + synced web static bundle) from `0.2.0` (and legacy OpenAPI `0.1.0`) to `0.3.0`.
- **Node/JS toolchain support and narrow `bwrap` sandboxing (`#574`, `#576`).** Added Node/JS toolchain managers to `trusted_system_bin_dirs` and read-only `bwrap` mounts while blocking 21 dangerous Node CLI flags, `node exit=9`, symlink bypasses in `is_exact_sys_exe`, and root-symlink leakage in `toolchain_env_overrides`.
- **Session graph projection and Run Detail pause surfacing (`#570`, `#572`, `#580`).** Persisted `graph.node_*` lifecycle events in `SessionRunner` to project `pstack` `stage_pipeline` views, hardened `RunSupervisor` ownership boundaries (`actor="session"`), surfaced non-clarification pause reasons (`pause_kind`) in Run Detail, and aligned credential redaction across backend and frontend.

### Fixed

- **Hermes resilience, error accounting, and retry recovery (`#541`, `#544`, `#546`, `#548`, `#553`).** Prevented Pi error messages from consuming `max_steps` budget (`#544`), unblocked Hermes handoff retry cards from stale Stage 1 branches and rendered rail Markdown (`#541`), preserved `provider_error` while moving zombie `orch` runs to recoverable `PAUSED` (`#546`), and added same-tier backoff retries for transient upstream drops using structured `status_code` and regex boundaries (`#548`, `#553`).
- **Workflow scope, hillclimb frozen baselines, and L0/L1 UI convergence (`#562`, `#566`, `#569`, `#579`, `#582`, `#584`).** Preserved `state`/persisted `write_scope` in `CraftStage` when `sketch is None` (`#569`), materialized untracked or dirty host `frozen_paths` into isolated `HillclimbStage` worktree baselines (`#579`), fixed `_spec_forbidden_paths` false-positive scope locks across exception clauses, line-pinned references, requirement targets, and Chinese/English punctuation boundaries (`#582`, `#584`), and fixed Zeus handoff queue counts, L1 modal scroll reset and inline Markdown, and step-2 wave convergence (`#562`, `#566`).

### Verified

- **End-to-end unattended pure-vision black-box QA (`blacknote-v2`, `ad9c3ce` / `3de7685`).**
  - **Independent verification (`J3`):** `11/11 PASS` (`0` unverified) with `27` real runtime screenshots and `6` redacted logs; `0` browser `console.error`, `pageerror`, or HTTP 4xx/5xx forensic errors.
  - **Delivered product persistence E2E (`J4`):** `7/7` user journeys passed against live `blacknote-v2`, including data persistence across `systemctl --user restart`, with `0` forensic errors.
  - **5-workflow real-machine acceptance matrix (`J5.1–J5.5`):** `5/5 PASS` (`pstack_bugfix`, `pstack_craft`, `pstack_arena` `winner_plus_graft` `9.35` vs `8.71`, `pstack_hillclimb` `1.72x` sandbox / `1.63x` host median speedup `12.187 ms → 7.070 ms` with `EQUIVALENCE=PASS`, and `investigate` + `repo_fast_patch`); `blacknote-v2` unit tests grew from `37` to `67/67`.
  - **Spoiler-free natural-language optimization:** Achieved `2.19x` Chinese and `1.73x` English retrieval speedup on real natural-language performance requests without implementation hints.

## [0.2.0] - 2026-12-27

Multi-layer architecture milestone (**"Establishing the Full Multi-Layer Architecture"**), covering 167 first-parent merges on `main` from `v0.1.0` (`8d99eed`; `CHANGELOG [0.1.0]` cutoff `1b4fc18`, with release-tail polish in `#168`, `#170`, `#172`, `#174`, `#176`, `#179`) to `5aba8ae`.

### Added

- **Zeus + Hermes two-tier orchestration and mandatory escalation protocol.** Added `GlobalStore`, `$OLYMPUS_HOME` Markdown global context, and deterministic project provisioning (`#329`), the Global CCoS 8-tool orchestrator (`#333`), unified two-tier naming for Zeus (global router) and Hermes (project orchestrator) (`#339`), Phase A promotion of Hermes to project orchestrator (`#394`), external-agent-only Zeus via standard MCP with a deterministic host guard (`#435`), live Hermes orchestrator status and worker activity board (`#460`), and the mandatory Hermes → Zeus → User escalation protocol with escalation summarization, immutable `raw_error` separation, and in-place reframing / continue-chat loops (`#353`, `#473`, `#504`).
- **Nyx local context and memory substrate (Phases 1–3 + Dream + Eval).** Built the local Markdown truth vault under `$OLYMPUS_HOME/context/` with an FTS5/CJK recall index and Zeus/Hermes hot-path (`#368`), offline `NyxDreamer` consolidation with `FB-xx`/override loops and a `verify_memory` rollback gate (`#370`), raw transcript search plus 3-way hybrid RRF (FTS5 + grep + vector) with L0/L1/L2 gating (`#372`), and the `recall-eval` and `nyx_memory_v1` benchmark suites (`#374`).
- **Independent verification four-entity substrate (Trust-1) and continuous trust flow (Trust-2).** Introduced Phase B Independent Verification System v1 (`#397`) with frozen verification specs, out-of-repo `$OLYMPUS_HOME` `HoldoutVault` with `spec_hashes` and legacy 4-field `HASH_V0` migration verification (`#521`, `#526`), an independent verifier runner, zero false-green verdict enforcement, 2-round hard stop-loss covering non-pass outcomes, read-only verification receipt APIs (`#521`), and Zeus continuous verification trust flow UI (handoff card, L0 receipt card, and L1 evidence modal, `#528`). Added independent browser business re-verification (`#407`), real desktop GUI surface gates (`#445`), and App Shell / state-bus contract verification (`#449`).
- **Multi-workflow native architecture (12 built-in workflows).** Adopted ADR-0004 decoupled workflow manifests, pause cursors, and role drivers (`#192`, `#194`), adding `pstack_craft` (`#195`, `#210`), `pstack_bugfix` and read-only `investigate` (`#207`), `pstack_arena` multi-worktree race with blind rubric judging (`#209`, `#283`), `pstack_hillclimb` keep/revert optimization loop (`#205`, `#284`), `deliberative_blueprint` with Stage 1/2 multi-perspective R0–R3 deliberation (`#227`, `#257`, `#312`), `spec_deliberate` four-agent alignment bridge and real-time projection (`#426`, `#429`, `#430`, `#485`, `#486`, `#494`, `#501`), `full_sdlc_tdd_review`, and `direct_agent` (`#327`).
- **External `AgentDriver` ecosystem (7 external harnesses).** Added `opencode` (`#193`), `codex` (`#334`), `codebuddy` (`#336`), `zcode` (`#408`), `claude_code` (`#461`), and `antigravity` (`agy`) (`#417`, `#475`) alongside `pi`, backed by a unified provider/driver model catalog with dual-tier role defaults (`#410`), atomic `DriverTarget` and `DriverLLMProvider` (`#421`), and unified startup `fix_path` / cached CLI binary resolution (`#471`).
- **Two-layer Web Workbench (Zeus-First L1 + Ariadne L2).** Rebuilt the frontend on MIT T3 Code UI primitives and Tailwind v4 (`#380`) with a Zeus-first L1 conversational workspace, L2 Ariadne deep-dive cockpit, Nyx drawer and sticky-notes board, OlympusMark & Gold theme, 3-state sidebar, and project Q&A drawer (`#378`, `#382`, `#385`). Added EN/ZH locale switching (`#181`), running-turn Steer / Queue / Cancel (`#458`), Ctrl+V image paste and dual-track driver forwarding (`#470`), project rename and archive controls (`#465`, `#472`), four-agent spec preview and custom fork rulings (`#501`, `#520`), de-robotized Zeus progress cards and Composer Dock zoom reader (`#512`), Editorial single-column GoalSpec layout and humanized Inspector dock (`#513`), Command Palette (`Ctrl/Cmd+K`) and keyboard navigation (`#489`, `#493`), and one-click delivery directory / launch command copy (`#451`).
- **Ariadne observability and replay depth.** Added full event history browser (`#223`), execution timeline and bottleneck analysis (`#226`, `#364`), model budget settlement evidence (`#221`), architecture dependency inspection (`#233`, `#314`), requirement-to-delivery traceability (`#261`, `#401`), workflow recommender (`#362`), live agent participation map (`#359`, `#453`), escalation recovery trace (`#366`), and cursor-bounded failure review export (`#217`).
- **Release architecture visuals and Product Architecture v2 blueprint.** Synced Product Architecture v2 (`#392`) and archived offline-readable `v0.2.0` architecture and `v0.1.0 → v0.2.0` evolution HTML pages under [`docs/releases/v0.2.0/`](docs/releases/v0.2.0/README.md).

### Changed

- **Uncapped execution and stall guards.** Removed artificial `max_steps` and cumulative token caps in favor of `_LoopStallGuard` and read-only budget telemetry (`#280`, `#432`, `#479`).
- **Federated multi-project stores and routing.** Federated Oracle Board, workspaces, `/api/runs/{run_id}`, SSE streams, and run command routing across per-project `olympus.db` databases (`#425`, `#441`, `#519`).
- **Blueprint-first routing and workflow hardening.** Restored blueprint-first greenfield routing while gating deprecated `direct_agent` (`#459`), unified `deliberative_blueprint` topology (`#443`), aligned `pstack_craft`, `pstack_arena`, and `pstack_hillclimb` sandbox env isolation and host path remapping (`#276`, `#294`, `#296`, `#302`, `#304`), and replaced the Zeus Markdown renderer with safe GFM `MarkdownContent` (`#418`, `#419`).
- **CI parallelization and browser testing.** Added Playwright browser CI (`#182`) and parallelized `check` and `browser` test suites with `pytest-xdist`, balanced sharding, and Chromium reuse (`#497`).
- **Package version metadata.** Updated `pyproject.toml`, `uv.lock`, `olympus.__version__`, and `/healthz` runtime version reporting from `0.1.0` to `0.2.0`.

### Fixed

- **Verification, repair, and four-agent deliberation reliability.** Isolated repair builds and propagated rejection feedback (`#506`), expanded ESM/TS and subdirectory service entry discovery to remove DiffGate deadlocks (`#447`), added Hermes claim-vs-evidence guards and ops fast lanes (`#423`), scoped Stage 1 deliberation critique IDs (`#387`), and fixed `spec_deliberate` four-agent critic execution, revision round advancement, and live running-state sync (`#507`, `#520`).
- **Web workbench layout, canvas, and composer stability.** Prevented 3-line DAG node label clipping and right-edge truncation (`#511`), preserved fit-all zoom across `DagGraph` resizes (`#517`), centered native and append-to-run dialogs (`#440`, `#519`), restored instantaneous per-chapter Zeus scroll (`#500`), fixed slash-command Enter loops and SPA draft races (`#480`), kept the Zeus composer mounted with tool-call disclosure and Markdown export (`#492`), and fixed font-size scaling (`#428`) and send-shortcut semantics (`#464`).
- **Driver resilience and legacy escalation recovery.** Added read-only tool fallback when an external driver rejects zero-tool structured retries (`#214`), fixed `pi` `allowH2` handling (`#475`), and added 2x2 fallback options for legacy blocked escalations (`#499`).

### Removed

- **Built-in custom Coding Agent (`NativeDriver`).** Deleted the custom native Coding Agent loop and enforced external-driver-only execution (`#252`). `auto` driver resolution now fails closed with `ExternalDriverUnavailableError` when no external harness is available.

### Verified

- **Isolated evaluation and live E2E coverage.** Added local Docker workflow A/B evaluation with `pure_pi` and `pi_pstack_skill` baseline arms and anti-leakage gates (`#239`, `#254`, `#266`, `#275`), FeatureBench / AlgoTune / SWE-EVO Harbor adapters (`#292`, `#395`, `#399`), `deliberative_blueprint` vs `product_blueprint` scoring (`#307`, `#308`), spoiler-free 9-workflow `zeus_routing_v2` and `ccos_routing_v1` suites (`#325`, `#333`), Nyx memory recall evals (`#374`), and live real-repo escalation E2E suites (`#376`).

## [0.1.0] - 2026-11-25

First stable release covering the evolution from `v0.0` (`e87b7e3`) to `main` (`1b4fc18`).

### Added

- **Post-DAG verification and clean-directory product E2E.** Added a 0-token escape-hatch pre-gate (`src/olympus/harness/escape_hatches.py`), a post-DAG unified `Argus` review and repair loop, and clean-directory product E2E verification (`src/olympus/stages/verify_product.py`) with screenshot evidence (`#144`).
- **Stage 1 clarification fidelity and resynthesis.** Preserved free-form human clarification notes, added asynchronous `GoalSpec` resynthesis before approval, and exposed explicit `request_revision` and `reopen_run` controls across the backend and Ariadne (`#148`, `#158`, `#159`).
- **Oracle Board and Ariadne v0.1 workbench.** Cut the backend over to FastAPI with typed OpenAPI contracts (`#76`), unified the frontend into a React 19 + TypeScript + Vite SPA with generated API types (`#78`), and added the two-layer Oracle Board + 5-God Pantheon Dock (`#108`), workspace picker and Git URL clone (`#110`), 4-phase staged workflow board (`#117`), and Product E2E evidence and Post-DAG timeline views (`#158`, `#160`).
- **Headless session CLI and benchmark adapters.** Added `olympus session start` and `olympus session reply`, Harbor interactive benchmark adapters, and local Docker judging (`#107`), plus the archived `BlackNote Dev` `v0.0` longitudinal benchmark snapshot (`#82`).
- **Standalone API key rotation proxy.** Added `tools/api-key-ledger/` for multi-key ledger tracking and rotation (`#134`), aligned with upstream keep-alive and read timeouts (`#146`).
- **Repository governance and bilingual docs.** Added `CONTRIBUTING.md`, `.github/CODEOWNERS`, CI-enforced architecture invariant tests (`#120`), and bilingual `README.md` and `README.zh-CN.md` (`#128`).
- **Release architecture and benchmark visuals.** Archived standalone HTML architecture and BlackNote comparison demos under [`docs/releases/v0.1.0/`](docs/releases/v0.1.0/README.md) as a per-release visual asset convention.

### Changed

- **Vendor SDK isolation.** Routed OpenAI and Anthropic wire dialects through the official `openai` and `anthropic` SDKs inside `src/olympus/providers/` (`#77`).
- **Pi driver defaults and token accounting.** Defaulted `stage_driver`, `worker_driver`, and `reviewer_driver` (`Argus`) to `auto`, selecting `pi` on eligible remote providers (`#118`, `#140`), with T3-aligned native Pi provider overrides and full input, cache, and reasoning token accounting (`#88`, `#131`).
- **Parallel vertical DAG planning.** Aligned `tdd_first` and `vertical_slices` planning with capability-scaled vertical slicing and runtime extension seams (`#93`, `#166`).
- **Core DAG slimming.** Removed speculative prose and bash-AST validators from `src/olympus/core/dag.py` and extracted pure path-overlap checks into `src/olympus/core/scope_paths.py` (`#142`).
- **Stateful repair and blocked recovery.** Replaced full sandbox wipes on recoverable rejections with stateful in-place repair, run-proven two-axis `Argus` review, and in-place recovery for blocked tasks (`#88`, `#129`).
- **Network keep-alive and fast paths.** Added TCP keep-alive (`src/olympus/harness/pi_net_keepalive.cjs`), `>=300s` read timeouts, non-thinking router fast paths, and incremental worker edits (`#138`).

### Fixed

- **Session workflow status projection.** Reconciled `build_workflow_view` node statuses from `SessionRunner` domain events so headless session runs show accurate stage progress in Ariadne (`#164`).
- **Post-approval clarification UI.** Hid the editable Stage 1 `ClarifyPanel` and non-blocking ambiguities after `GoalSpec` approval (`#162`).
- **Pi keep-alive isolation and Argus repro paths.** Isolated `NODE_OPTIONS` for `pi_net_keepalive.cjs` so it does not leak into child processes and normalized `Argus` reproduction paths (`#151`).
- **Workflow convergence and reply routing.** Fixed workflow convergence, stranded in-flight task requeuing on resume, deterministic reply routing fast paths, and an `httpx` exception cause cycle (`#136`).
- **Harbor resilience and planner allowlists.** Added an explicit `design_refs` allowlist and hardened Harbor bridge process cleanup and timeout handling (`#133`).
- **Ephemeral runtime artifact cleanup.** Cleaned newly created out-of-scope test artifacts (SQLite journals, logs, temporary uploads) before `DiffGate` evaluation (`#140`).

### Removed

- **LLM Watchdog.** Removed the LLM Watchdog runtime execution chain (`#140`). The `--monitor-model` CLI option stays as a deprecated no-op, and historical `watchdog.*` events remain readable for backwards compatibility.

### Verified

- **BlackNote Dev live E2E (`run-4e19c8d93539`).** Completed a 4-wave, 7-slice parallel full-lifecycle run with `27/27` delivery acceptance checks passing and `9/9` Playwright restart E2E checks passing.

## [0.0] - 2026-11-21

Baseline release (`e87b7e3`, tag `v0.0`).

### Added

- **Deterministic SDLC control plane.** Implemented Pydantic contracts, SHA-256 content fingerprints, DAG and disjoint `write_scope` validation, SQLite WAL event/state store, monotonic budget ledgers, and hash-bound approvals (`c281ad7`, `#53`, `#59`), along with GitHub Actions CI and Issue/PR templates (`#2`).
- **Two-stage pipeline.** Implemented Stage 1 `Align` (`GoalSpec`), Stage 2a `Design` (`DesignSpec` v2), and Stage 2 `Orchestrate & Verify` with isolated `git worktree` sandboxes and cold-start review (`#10`, `#18`, `#30`).
- **Meta-Harness execution layer.** Added the `AgentDriver` protocol (`NativeDriver` and `PiDriver`), post-flight `DiffGate`, live milestone observability, and unlimited default `worker_max_steps` (`#66`, `#68`, `#72`).
- **Ariadne web console.** Built the event-sourced web console with SSE updates, approval review views, and React Flow + ELK workflow/DAG graphs (`#12`, `#14`, `#48`, `#60`).
- **Decoupled evaluation suite.** Added the Stage 1 four-class benchmark runner and `ClarifyCodeBench` / `Ambig-SWE` / `SWE-Interact` evaluation adapters (`#4`, `#6`, `#10`).
