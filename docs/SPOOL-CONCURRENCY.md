# Spool delivery and concurrency contract (v0.7.75 reliability patch)

Producer append, spool-to-inflight claiming, ACK markers, and in-flight cleanup
are coordinated by the per-file `<path>.lock` flock where they touch the source
JSONL. Source records are never discarded before a durable in-flight copy is
fsynced and atomically renamed into `<path>.inflight/`.

## Delivery protocol

1. `_append_spool()` writes a stable `message_id` into every object record. It
   prefers upstream `message_id`, `update_id`, `event_id`, or `id`; legacy rows
   without one receive a deterministic SHA-256 ID over canonical JSON.
2. `drain_spool()` copies each unacknowledged row to a durable JSON file under
   `<path>.inflight/`, fsyncs it, and only then atomically replaces the source
   spool. A crash before source replacement can leave a source duplicate, but
   the same ID maps to the same in-flight file and is delivered once.
3. Unacknowledged in-flight files are scanned on each drain. Process-local
   active IDs prevent concurrent duplicate scheduling in one process. After a
   process restart this memory is gone, so all unacknowledged in-flight files
   are replayed.
4. Call `ack_spool(path, record)` only after successful handling. ACK writes
   and fsyncs a stable `<path>.acked/<sha256(message_id)>.ack` marker before
   deleting the in-flight file. Repeated source/in-flight copies with an ACK
   marker are ignored.
5. `drain_spool_concurrent()` does the ACK after a successful handler return.
   Handler exceptions leave the in-flight record unacked for retry.

This is **at-least-once delivery**, not exactly-once side effects. A process can
crash after a handler performs an external side effect but before ACK is
persisted. Therefore handlers MUST use `record['message_id']` as an idempotency
key at the external side-effect boundary. The ACK ledger is durable; markers
carry `acked_at` (legacy markers fall back to file mtime).

## ACK retention / compaction (v0.7.77)

Default retention is 30 days. `compact_acked(path)` (CLI:
`poll-hub.py --compact-acked <spool> [--ack-retention-days N]
[--ack-compact-dry-run]`, retention <= 0 disables) deletes a marker only
when it is older than the retention window AND no in-flight copy exists AND
the source spool no longer contains that `message_id`; corrupt, symlinked,
mismatched, non-finite or future-dated markers are kept, and a corrupt
source row fails the whole run closed (nothing deleted). Re-ACKing slides
`acked_at` forward under the spool lock. Scan+delete runs under the
spool lock, is batch-capped (1000/run), fsyncs the directory, and returns
stats. Run it daily per spool (cron/systemd timer); never delete markers by
hand while older duplicates may still be replayed. Stress coverage:
`scripts/stress-spool.py` (10-way concurrency + random delay, dual-process
competition, SIGKILL-before-ACK recovery, compaction safety).

The low-level `drain_spool()` and `--drain-spool` interface only claim and print
records; a custom consumer must call `ack_spool()` after success. A record not
ACKed is intentionally replayed after process restart.

## Execution pool

`drain_spool_concurrent()` uses a persistent per-spool `ThreadPoolExecutor`.
The worker count is clamped to 1..10. A blocked handler occupies one worker;
when another worker finishes, it can take the next queued record. A later drain
call can enqueue newly arrived records while an earlier caller is still waiting
for a blocked handler. `wait_timeout` defaults to one second and limits only
the caller's wait; it does not cancel a running Python thread. The caller can
return to its loop and invoke another drain to submit new spool records while
the old handler remains blocked. Python cannot safely kill a blocked thread, so
external handlers must enforce their own network/process timeouts. The pool
never exceeds ten concurrently executing handlers.

All producers must use `_append_spool()` and all consumers must use
`drain_spool()` / `drain_spool_concurrent()` plus ACK. Direct file edits bypass
the protocol and can reintroduce loss or duplication.
