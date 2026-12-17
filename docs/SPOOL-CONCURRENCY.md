# Spool concurrency contract

`poll-hub.py` now serializes its own append/validation/repair operations with
a per-file thread lock and an advisory `flock` on `<spool-path>.lock`.
Any separate executor that reads, truncates, drains, or rewrites
`inbox.jsonl`, `claimed.jsonl`, or `update.jsonl` MUST acquire the same
lock file before touching the spool. The lock file is persistent and is
not itself a spool record.

On Linux, the consumer protocol is:

1. Open `<path>.lock` with `O_CREAT|O_RDWR`, mode `0600`.
2. Acquire `fcntl.flock(fd, LOCK_EX)`.
3. Read/drain/atomically replace the JSONL file. Preserve any complete
   records not consumed; never rename the whole file because of one bad
   trailing line.
4. Release `flock` and close the descriptor.

The producer uses `O_APPEND`, writes a complete JSON line, and `fsync`s
while holding this lock. The executor side ships in this repository:
`poll-hub.py --drain-spool <path>` (and `drain_spool()`) takes records
under the same `<path>.lock` flock; concurrent append/drain is covered
by regression tests proving no record loss. A consumer that bypasses
this entrypoint and touches spool files directly can still race.
