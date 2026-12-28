# pstack: Real-Surface Verification (`independent_verify`)

- Pair this cognitive checklist with the deterministic `independent_verify` primitive so verification executes cold-start against the real runnable artifact (tests, CLI, API, or browser surface), never a proxy or "it compiles".
- Report exact command exit codes and observed output excerpts verbatim.
- `inconclusive` NEVER counts as a pass; if 2 heavy verification rounds fail, stop and escalate to Zeus rather than looping.

## General Pitfall Checklist (apply selectively to the real task surface)
- **Persistence & Cold Restart**: Verify writes survive a full reload/restart with zero stale state or cross-turn leakage.
- **Idempotency & Concurrency**: Check duplicate submits, retries, and boundary/invalid inputs fail cleanly without corrupting state.
- **Auth & Isolation**: Confirm unauthorized callers, cross-tenant/cross-path access, and escaping symlinks are rejected.
- **UI & Surface Integrity**: Verify visible content, key interactive flows, desktop/narrow viewports, and zero `console.error` / uncaught exceptions / unexpected `4xx/5xx`.
- **Degraded External Deps & Redaction**: Explicitly mark unreachable third-party gateways `unverified` (never fake-pass) and ensure logs/errors redact secrets and host paths.
