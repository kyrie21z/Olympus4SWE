# pstack: Real-Surface Verification (`independent_verify`)

- Pair this cognitive checklist with the deterministic `independent_verify` primitive so verification executes cold-start against the real runnable artifact (tests, CLI, API, or browser surface), never a proxy or "it compiles".
- Report exact command exit codes and observed output excerpts verbatim.
- `inconclusive` NEVER counts as a pass; if 2 heavy verification rounds fail, stop and escalate to Zeus rather than looping.
- **Authoritative PASS Finality**: Once `run_independent_verification` returns `verdict == "pass"`, its returned tool payload (`receipt`, `receipt_summary`, `receipt_path`, `artifact_paths`) is already the authoritative final evidence. **NEVER** call `spawn_worker` after `pass` to inspect `verification/receipts` (masked by `os_bwrap` tmpfs inside worker sandboxes) or to re-verify passed results—proceed directly to the final delivery summary.

## General Pitfall Checklist (apply selectively to the real task surface)
- **Persistence & Cold Restart**: Verify writes survive a full reload/restart with zero stale state or cross-turn leakage.
- **Idempotency & Concurrency**: Check duplicate submits, retries, and boundary/invalid inputs fail cleanly without corrupting state.
- **Auth & Isolation**: Confirm unauthorized callers, cross-tenant/cross-path access, and escaping symlinks are rejected.
- **UI & Surface Integrity (Web UI Only)**: Only when the deliverable exposes a runnable Web UI (`LaunchCard.app_kind in {web, fullstack}`, `browser_runtime != none`, or visual/browser acceptance items), drive black-box visual verification via `olympus vision-qa` (`start` -> pixel actions -> `finish`) storing artifacts under `<artifacts_dir>/vision_qa/` so `steps/*.png`, `sidecar_forensics.json`, and `report.md` persist on disk; skip browser launch for pure CLI/API/library targets. Deterministic sidecar forensics block `pass` on `pageerror`, `console_error`, or `HTTP >= 500` while retaining `HTTP 4xx` as non-blocking advisory context for negative/auth tests.
- **Degraded External Deps & Redaction**: Explicitly mark unreachable third-party gateways or missing host Playwright/Chromium (`unavailable: true` from `olympus vision-qa start`) as `unverified` (never fake-pass) and ensure logs/errors redact secrets and host paths.
