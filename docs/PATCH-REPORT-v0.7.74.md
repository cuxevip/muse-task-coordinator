# v0.7.74 Audit Fix Report

Base: the uploaded, desensitized `muse-task-coordinator-v0.7.73` source.
This package is a source-level hotfix release; no deployment or production
service was changed.

## Implemented fixes

1. **Claim idempotency race**
   - Python: `ExtrasStore.claim_guard()` holds the shared re-entrant lock across
     replay lookup, card registration, queue claim, and outcome recording.
   - Cloudflare Worker: `/api/claim` requests are serialized at the Durable
     Object entrypoint, before `fetchInner()` loads its task snapshot. A second
     same-key request therefore observes the first request's persisted outcome.
   - Scope: one Python coordinator process / one Durable Object instance.

2. **Spool writer/checker race and corruption recovery**
   - `poll-hub.py` now uses a per-file thread lock plus Linux advisory `flock`
     on `<spool>.lock` for append, check, and repair.
   - Valid JSONL records are streamed to a temporary file and atomically
     retained; malformed/partial/invalid-UTF8 records are isolated separately.
     One bad line no longer quarantines all valid neighboring records.
   - File stat signatures cache the last valid-line count to avoid reparsing an
     unchanged spool on every heartbeat.
   - **Important integration boundary:** the external executor is not included
     in the uploaded source. It must acquire the same `<spool>.lock` before
     reading/draining/truncating/replacing spool files. See
     `docs/SPOOL-CONCURRENCY.md`. Until that external consumer is updated and
     verified, end-to-end producer/consumer mutual exclusion is not proven.

3. **Inbox scan cursor stalls on invisible messages**
   - Python and Worker now return `scanned_after` separately from the visible
     `next_after` cursor. It advances over bounded raw scan windows even when
     the current member has no visible messages.
   - Initial polling records the newest raw-message baseline, so a member with
     no visible messages does not repeatedly scan the same history.
   - Python server scans at most four 200-row batches per request; poll-hub
     continues across bounded pages when a scan cursor exists.

4. **Health pool classification and half-open requests**
   - Only complete HTTP headers for exact `GET /health` or `HEAD /health`
     requests enter the dedicated health semaphore.
   - `/healthXYZ`, non-health methods, and incomplete/half-open requests remain
     in the bounded business pool.

5. **Stale busy metadata**
   - A running lease remains busy regardless of heartbeat age.
   - Busy/executing metadata alone is trusted for at most 10 minutes after the
     last heartbeat; old metadata no longer suppresses offline/alert status.
   - Python and Worker use the same rule.

6. **Owner wake timeout parity**
   - Python watchdog now requeues stale `pending` and `input_required`
     `owner_chat_wake` tasks after 180 seconds, clears stale claim/input state,
     and fails visibly after three re-dispatches, matching Worker behavior.

## Regression tests added/updated

- Concurrent same-key claim requests (Python and Worker).
- Invisible inbox rows advance `scanned_after` (Python and Worker).
- Spool corruption preserves valid neighboring records.
- Health path exact-match and half-open classification.
- Stale busy metadata expires; active leases remain busy.
- Owner wake `input_required` timeout requeue and retry ceiling.

## Verification performed

- `python3 -m py_compile coordinator/*.py scripts/*.py`: passed.
- `node --check cloudflare-worker/src/worker.js`: passed.
- Python targeted suites:
  - `tests.test_inbox_pagination` + `tests.test_heartbeat_separation`: 20 passed.
  - `tests.test_audit_v0762`: 12 passed.
  - `tests.test_board_regressions`: 11 passed.
- Cloudflare Worker `npm test`: 224 passed, 0 failed.
- Full Python `unittest discover -s tests` did **not** finish within the
  available 600-second execution window; verbose run was still inside the
  large `test_coordinator` module. Therefore this package does not claim the
  complete 435-test Python suite passed. The full suite must be rerun in the
  project's normal CI/runtime before production release.

## Remaining release gates

1. Update the external executor to use the `.lock` protocol and test concurrent
   producer/consumer append/drain plus crash recovery.
2. Run the complete Python suite to completion in CI.
3. Run staging load tests for simultaneous long-poll claims, 4-page inbox scans,
   spool growth, and Durable Object concurrent requests.
4. Only then promote to production.
