# DESIGN.md — Olympus4SWE UI Design System & Visual Invariants

Olympus4SWE is a desktop-first, Agent-Native software engineering workbench (**Editorial Instrument**). The UI optimizes for calm cognitive load, progressive trust, and scannable operational truth across light and dark themes.

Every contributor and AI coding agent **must** read this document before modifying any file under `web/src/`.

---

## 1. Visual Lineage & Explicit System Rejections

Olympus4SWE synthesizes three mature systems into one non-conflicting grammar:

| Source System | Adopted Principle | Concrete Manifestation in Olympus4SWE |
| --- | --- | --- |
| **IBM Carbon** | **Surface Layering Model & 2–64px spacing rhythm** | Flat tonal surface hierarchy (`--surface-layer-0` → `--surface-layer-3`) and hairline dividers replace nested boxed cards. |
| **Apple HIG** | **Progressive Disclosure & Carrier-Width Adaptation** | L0 overview stays calm and collapsed by default; L1 floating overlays summarize pulse status; L2 full-screen views reveal deep topology, diffs, and event streams. |
| **Microsoft Fluent 2** | **4px Base Spatial Grid & Tactile Feedback** | Every padding, gap, and control rhythm snaps to 4px increments (`--space-1`..`--space-8`); interactive controls provide crisp press feedback and origin-aware transitions. |

### Why Ant Design and Material Design 3 Are Explicitly Rejected

Mixing incompatible design languages produces visual noise and box-nesting drift. Do **not** import or imitate either system:

- **No Ant Design (AntD)**: AntD targets form-heavy ERP back-office tables characterized by high-contrast card borders on every panel, dense pill/tag clusters, and nested bordered containers. Importing AntD conventions directly causes "boxes inside boxes" clutter and degrades engineering signal-to-noise ratio.
- **No Material Design 3 (MD3)**: MD3 is a mobile/touch-first consumer grammar relying on oversized radii (`16–28px`), heavy tinted tonal containers, and ripple effects. On dense desktop engineering workbenches, MD3 wastes viewport real estate, softens structural boundaries, and obscures status hierarchy.

---

## 2. Hard Invariants (Mechanically Auditable)

The following four invariants are mandatory. Violations are **P1 review blockers**.

### Invariant 1 — Surface Layering & Anti-Box-Nesting

- **Solid border nesting ceiling**: Any single visible view or floating overlay may have **at most 2 nested levels of solid borders** (`border: 1px solid ...`). Target **1 level** for narrow overlays.
- **Tonal ladder & hairlines over boxes**: Separate sections using background tonal shifts (`--surface-layer-0` through `--surface-layer-3`), 4px-aligned whitespace, and `1px` hairline rules (`var(--hairline)` / `var(--rule)` / `var(--edge-border)`).
- **Border entitlement whitelist**: Only three element classes may carry a full solid bounding border:
  1. Primary floating overlays, dialogs, and drawers (Level 1 container).
  2. Interactive decision / approval / escalation cards and interactive graph node cards (Level 2).
  3. Form inputs and explicit interactive action buttons when resting on flat surfaces.
- Decorative wrappers, metric summaries, sub-headers, and list rows inside a bordered container must **not** add another surrounding border.

### Invariant 2 — Carrier-Width Density Contract

Visual representation must match the physical width of its host container. Never shrink a wide visualization into a narrow carrier and rely on horizontal scrollbars.

| Carrier Class | Width Range | Permitted Information Form | Hard Prohibitions |
| --- | --- | --- | --- |
| **Narrow** (L0 floating overlays, slide-over drawers, side rails) | `<= 400px` | Single-column **Vertical Pulse Rail**, compact 1-line tabular metric bar, hairline-separated recent action list (2–3 items max). | **No** multi-column horizontal DAGs or swimlanes. **No** expanded nested detail cards. **Zero** horizontal overflow (`scrollWidth <= clientWidth`). **Zero** title/badge overlap or wrap collision. |
| **Medium** (split panes, tablets) | `401px – 1023px` | Single- or two-column responsive stack with collapsible summaries. | **No** forced horizontal-scroll swimlanes inside narrow cards. |
| **Wide** (L2 full-screen Olympus Run Detail / Execution Detail) | `>= 1024px` | Full horizontal multi-lane topology (`DynamicExecutionGraph`), side-by-side comparison matrices, resizable Inspector Dock. | Keep top banners restrained; do not stack redundant status frames above the primary workspace. |

### Invariant 3 — 4px Spacing Scale, Token Discipline & CTA/Badge Budget

All styles under `web/src/` must consume canonical tokens from [web/src/styles/tokens.css](web/src/styles/tokens.css):

- **4px Spacing Scale**: `--space-1` (`4px`), `--space-2` (`8px`), `--space-3` (`12px`), `--space-4` (`16px`), `--space-5` (`24px`), `--space-6` (`32px`), `--space-7` (`40px`), `--space-8` (`56px`). Avoid ad-hoc magic pixel margins/paddings outside the 4px rhythm (except `1px` hairlines and optical micro-adjustments `<= 2px`).
- **Surface Tonal Ladder** (light & dark synchronized automatically):
  - `--surface-layer-0` (`var(--surface-sunk)`): recessed wells, subtle metric bands
  - `--surface-layer-1` (`var(--surface-bg)`): main application canvas
  - `--surface-layer-2` (`var(--surface-paper)`): primary panels and cards
  - `--surface-layer-3` (`var(--surface-raised)`): elevated interactive cards, popovers, hover lifts
  - `--edge-panel-surface` & `--edge-border`: frosted L0 floating rails/overlays
- **Typography & Two-Weight Discipline** (mechanically enforced by `tests/unit/test_design_system.py`): Single-track `rem` scale (`--text-xs` through `--text-2xl` in component stylesheets, scaling uniformly with `html[data-font-size]`) and strictly two weights (`400` normal and `500` medium). Use `font-variant-numeric: tabular-nums` on all counters, durations, timestamps, and token totals. Never hardcode fixed `px` font sizes or `< 13px` (`--text-xs`) micro-text in stylesheets.
- **Radii & Elevation** (mechanically enforced by `tests/unit/test_design_system.py`): Use `--radius` (`8px`), `--radius-lg` (`12px`), `--shape-chip`, `--shape-circle`, `--shape-pill`, or `--shape-bubble` (`0` when square). Do not add `box-shadow` in component CSS outside floating menus/dialogs (`var(--shadow-md)` or Tailwind shadow utilities on top-level floating chrome).
- **Semantic Colors, 95% Neutral Discipline & Zero Raw Literals**: `tokens.css` is the **only** file allowed to declare raw hex/rgb/hsl/oklch colour literals. Consume `--ok`/`--ok-soft`, `--warn`/`--warn-soft`, `--bad`/`--bad-soft`, `--live`/`--live-soft`, `--accent`/`--accent-soft` everywhere else. Keep **95% of every surface in calm neutral grayscale** (T3 Code restraint): never paint adjacent cards, list rows, or status cells with competing pastel/colored fills or rainbow pill clusters. Reserve saturated semantic/accent colors strictly for micro-signals (`6px` status dots, `14px` checkmarks/icons, the single primary send/submit action, and genuine warning/error text). Bottom composer controls follow borderless lightweight triggers (`[<ProviderIcon> Model] [ThinkingLevel]`) with zero decorative pill borders.
- **Single-CTA Rule**: For any single destination or action (e.g., entering L2 Run Detail), display **at most 1** visible primary CTA button within a floating overlay and its expanded trigger assembly. Never duplicate the same navigation action across trigger, header, sub-bar, and footer simultaneously.
- **Zero-Pill Discipline (Flat Typography over Capsule Badges)**: Following T3 Code's calm neutral restraint, **forbid** `rounded-full` / `border-radius: 999px` / `var(--shape-pill)` / `var(--shape-chip)` bordered or tinted capsule badges across L0–L2 surfaces. The **only** permitted rounded-full / bubble shapes are:
  1. User chat message bubbles (`--shape-bubble`).
  2. The primary composer input container and circular primary send/stop action button.
  3. True circular controls and micro-signals (radio indicators, `6px` semantic status dots, circular avatars).
  Every status label, project name, risk tier, quantitative counter (`11/11`, `0/0`, `1 证`), requirement/criterion ID (`req-REQ-1`), filter tab, tool record status, and alias/tag must render as **flat borderless typography**: crisp primary ink or muted neutral secondary text, `tabular-nums` monospace counts, `14px` lightweight icons, `6px` semantic status dots (`●`), subtle `·` separators, and `1px` hairline rules (`var(--hairline)` / `var(--rule)`). Never wrap flat metrics or metadata items in nested bordered boxes or colored status washes.
- **Global Subtle Scrollbars**: Never expose thick OS native scrollbars or `▲▼◀▶` stepper arrows inside workbench panes or floating popovers. All scroll containers across both vertical and horizontal axes inherit global `5px` transparent-track rules (`html`, `body`, `*` with `::-webkit-scrollbar-button { display: none; width: 0; height: 0; }`) and whisper-light neutral thumbs (`--scrollbar-thumb-idle` → `--scrollbar-thumb` → `--scrollbar-thumb-hover`) that gently surface on hover; standard `scrollbar-width: thin` / `scrollbar-color` declarations stay isolated inside `@supports not selector(::-webkit-scrollbar)` so Chromium 121+ never falls back to coarse arrowed scrollbars. Floating popovers must enforce `overflow: hidden` on the outer shell with **at most one** inner vertical scroll pane (zero nested double scrollbars).

### Invariant 4 — Interaction & Motion Restraint

- **Frequency-gated motion**: Never animate high-frequency keyboard toggles or list focus changes. Reserve subtle motion (`140ms–200ms`, `--ease-out: cubic-bezier(0.23, 1, 0.32, 1)`) for spatial state changes such as opening/closing overlays and drawers.
- **Origin-aware entry, never `scale(0)`**: Floating overlays scale from their anchor corner (`transform-origin: top left` or `top right`) starting at `scale(0.96)` + `opacity: 0`, never `scale(0)`.
- **Responsive press feedback**: Interactive buttons and clickable rail rows provide subtle active feedback (`transform: scale(0.97)` on buttons, subtle surface shift on rows) without shifting layout geometry.
- **Accessibility**: Every interactive control must be a semantic `<button>` or `<a>`, keyboard reachable (`Tab` / `Enter` / `Space` / `Esc`), and carry explicit `aria-label` or visible text.

---

## 3. Mandatory UI Verification & Review Protocol

Every change touching `web/src/` must complete this loop before merge:

1. **Pre-edit**: Read `DESIGN.md` and load `ui-kit` (`oil-ui` + `emil-design-eng`).
2. **Automated checks**: Run `pnpm --dir web typecheck`, `pnpm --dir web test`, and `pnpm --dir web build` (keeping `src/olympus/web/static/` synchronized).
3. **Real-browser visual verification**: Boot an isolated backend with realistic multi-stage/multi-worker data (never disturb production ports) and capture real Chromium `.png` screenshots in **both light and dark themes** at target viewports (including narrow carriers `<= 400px` and narrow desktop `< 1280px`). Assert programmatically:
   - `el.scrollWidth <= el.clientWidth` on every narrow carrier (zero horizontal overflow)
   - Zero bounding-box overlap between titles, badges, and actions
   - Exactly 1 visible L2 navigation CTA inside an expanded floating overlay
   - Zero `console.error`, zero `pageerror`, and zero unexpected `HTTP >= 400` responses
4. **Independent Review P1 Blocklist**: Reviewers (Carbon) must treat any of the following as a **P1 blocking defect**:
   - Solid border nesting depth `> 2` in a single view
   - Residual capsule/pill badge clutter (`rounded-full` / `999px` / bordered status pills or competing colored surface fills) outside the Zero-Pill whitelist (user message bubble, composer input, circular primary send/stop button, and `6px` semantic dots)
   - Horizontal overflow (`scrollWidth > clientWidth`) or title/badge text collision in a narrow container (`<= 400px`)
   - Duplicate CTAs performing the same navigation/action in one visible carrier
   - Unverified UI edits lacking real-browser light + dark screenshots
