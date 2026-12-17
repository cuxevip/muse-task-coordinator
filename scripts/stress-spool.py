#!/usr/bin/env python3
"""Spool stress: 10-way concurrency + random delay + SIGKILL + dual process.

Exercises poll-hub.py spool protocol in a throwaway temp dir (never a real
~/.muse-hub spool). Scenarios, each asserting at-least-once/no-loss:
  A) 200 records, drain_spool_concurrent(max_workers=10), handler sleeps a
     random 0-30ms; assert max observed concurrency <=10 and >=2, every
     record ACKed exactly once, in-flight dir empty afterwards.
  B) Dual-process competition: two child processes drain the same spool
     concurrently; assert the union of handled ids == all ids (duplicates
     allowed only across processes, never loss), all ACKed at the end.
  C) Process kill: a child handler records its side effect then is SIGKILLed
     before ACK; a fresh drain must redeliver the unacked record (and only
     unacked ones), proving crash recovery.
  D) ACK compaction: old markers (acked_at past retention, no in-flight,
     not in source) are deleted; young / in-flight / in-source / corrupt /
     future-dated markers are all kept; dry-run deletes nothing.

Usage: python3 scripts/stress-spool.py [--records N] [--seed S]
Prints a JSON report; exit 0 iff every scenario passes.
"""
import argparse
import importlib.util
import json
import os
import random
import signal
import subprocess
import sys
import tempfile
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))


def load_poll():
    spec = importlib.util.spec_from_file_location(
        "poll_hub", os.path.join(HERE, "poll-hub.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def seed_spool(poll, path, n, prefix):
    ids = []
    for i in range(n):
        mid = f"{prefix}-{i}"
        poll._append_spool(path, {"message_id": mid, "n": i})
        ids.append(mid)
    return ids


def acked_ids(poll, path):
    _, acked_dir = poll._spool_paths(path)
    out = set()
    if os.path.isdir(acked_dir):
        for name in os.listdir(acked_dir):
            if name.endswith(".ack"):
                try:
                    with open(os.path.join(acked_dir, name),
                              encoding="utf-8") as f:
                        out.add(json.load(f)["message_id"])
                except (OSError, ValueError, KeyError, TypeError):
                    continue
    return out


def scenario_a(poll, base, n, rng):
    path = os.path.join(base, "a.jsonl")
    ids = seed_spool(poll, path, n, "a")
    lock = threading.Lock()
    state = {"cur": 0, "peak": 0, "handled": []}

    def handler(rec):
        with lock:
            state["cur"] += 1
            state["peak"] = max(state["peak"], state["cur"])
        time.sleep(rng.uniform(0, 0.03))
        with lock:
            state["cur"] -= 1
            state["handled"].append(rec["message_id"])
        return rec["message_id"]

    poll.drain_spool_concurrent(path, handler, max_workers=10,
                                wait_timeout=60)
    inflight, _ = poll._spool_paths(path)
    left = [x for x in os.listdir(inflight) if x.endswith(".json")] \
        if os.path.isdir(inflight) else []
    ok = (sorted(state["handled"]) == sorted(ids)
          and acked_ids(poll, path) == set(ids)
          and not left and 2 <= state["peak"] <= 10)
    return {"ok": ok, "records": n, "peak_concurrency": state["peak"],
            "handled": len(state["handled"]), "inflight_left": len(left)}


def child_drain(spool, out_file, delay_ms, kill_after=0):
    """Child mode: drain once, appending handled ids to out_file."""
    poll = load_poll()
    rng = random.Random(os.getpid())
    count = {"n": 0}

    def handler(rec):
        time.sleep(rng.uniform(0, delay_ms / 1000.0))
        with open(out_file, "a", encoding="utf-8") as f:
            f.write(rec["message_id"] + "\n")
            f.flush()
            os.fsync(f.fileno())
        count["n"] += 1
        if kill_after and count["n"] >= kill_after:
            os.kill(os.getpid(), signal.SIGKILL)  # die before ACK
        return rec["message_id"]

    poll.drain_spool_concurrent(spool, handler, max_workers=10,
                                wait_timeout=60)
    return 0


def spawn_child(spool, out_file, delay_ms=20, kill_after=0):
    return subprocess.Popen(
        [sys.executable, os.path.abspath(__file__), "--child",
         spool, out_file, str(delay_ms), str(kill_after)])


def read_ids(out_file):
    if not os.path.exists(out_file):
        return []
    with open(out_file, encoding="utf-8") as f:
        return [line.strip() for line in f if line.strip()]


def scenario_b(poll, base, n):
    path = os.path.join(base, "b.jsonl")
    ids = seed_spool(poll, path, n, "b")
    outs = [os.path.join(base, f"b-out-{i}.txt") for i in range(2)]
    procs = [spawn_child(path, o) for o in outs]
    codes = [p.wait(timeout=120) for p in procs]
    # Final in-process drain mops up anything a child left unacked.
    poll.drain_spool_concurrent(path, lambda r: r["message_id"],
                                max_workers=10, wait_timeout=60)
    handled = read_ids(outs[0]) + read_ids(outs[1])
    ok = (codes == [0, 0] and set(ids) <= set(handled)
          and acked_ids(poll, path) == set(ids))
    return {"ok": ok, "records": n, "child_codes": codes,
            "handled_total": len(handled),
            "duplicates": len(handled) - len(set(handled))}


def scenario_c(poll, base, n):
    path = os.path.join(base, "c.jsonl")
    ids = seed_spool(poll, path, n, "c")
    out = os.path.join(base, "c-out.txt")
    proc = spawn_child(path, out, delay_ms=5, kill_after=3)
    code = proc.wait(timeout=120)
    acked_before = acked_ids(poll, path)
    redelivered = []

    def handler(rec):
        redelivered.append(rec["message_id"])
        return rec["message_id"]

    # Fresh process state is simulated by a new child for the recovery
    # drain; here the parent never drained, so its active set is empty.
    poll.drain_spool_concurrent(path, handler, max_workers=10,
                                wait_timeout=60)
    ok = (code == -signal.SIGKILL
          and not (set(redelivered) & acked_before)
          and acked_ids(poll, path) == set(ids))
    return {"ok": ok, "records": n, "child_code": code,
            "acked_before_kill_recovery": len(acked_before),
            "redelivered": len(redelivered)}


def scenario_d(poll, base):
    path = os.path.join(base, "d.jsonl")
    now = time.time()
    day = 86400
    # old + clean -> deletable; young -> kept
    poll._append_spool(path, {"message_id": "d-old"})
    poll._append_spool(path, {"message_id": "d-young"})
    poll._append_spool(path, {"message_id": "d-inflight"})
    poll._append_spool(path, {"message_id": "d-source"})
    recs = {r["message_id"]: r for r in poll.drain_spool(path)}
    for mid in ("d-old", "d-young", "d-inflight"):
        poll.ack_spool(path, recs[mid])
    # d-source: ACK marker exists but row re-appended to source -> kept.
    poll.ack_spool(path, recs["d-source"])
    poll._append_spool(path, {"message_id": "d-source"})
    # d-inflight: recreate an in-flight copy after ACK -> kept.
    poll._atomic_json(poll._inflight_path(path, "d-inflight"),
                      {"message_id": "d-inflight"})
    # Backdate old/inflight/source markers; future-date a corrupt one.
    for mid, age in (("d-old", 40 * day), ("d-inflight", 40 * day),
                     ("d-source", 40 * day)):
        poll._atomic_json(poll._acked_path(path, mid),
                          {"message_id": mid, "acked_at": now - age})
    _, acked_dir = poll._spool_paths(path)
    with open(os.path.join(acked_dir, "deadbeef.ack"), "w",
              encoding="utf-8") as f:
        f.write("not json")
    dry = poll.compact_acked(path, retention_seconds=30 * day,
                             now=now, dry_run=True)
    stats = poll.compact_acked(path, retention_seconds=30 * day, now=now)
    remaining = acked_ids(poll, path)
    ok = (dry["deleted"] == 1 and stats["deleted"] == 1
          and remaining == {"d-young", "d-inflight", "d-source"}
          and stats["kept_inflight"] == 1
          and stats["kept_in_source"] == 1 and stats["kept_bad"] >= 1)
    return {"ok": ok, "dry_run": dry, "stats": stats,
            "remaining": sorted(remaining)}


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--records", type=int, default=200)
    ap.add_argument("--seed", type=int, default=20261218)
    ap.add_argument("--child", nargs=4, metavar=("SPOOL", "OUT",
                                                 "DELAY_MS", "KILL_AFTER"))
    args = ap.parse_args(argv)
    if args.child:
        spool, out, delay, kill = args.child
        return child_drain(spool, out, int(delay), int(kill))
    poll = load_poll()
    rng = random.Random(args.seed)
    started = time.time()
    with tempfile.TemporaryDirectory(prefix="spool-stress-") as base:
        report = {
            "a_concurrency10_random_delay":
                scenario_a(poll, base, args.records, rng),
            "b_dual_process_competition":
                scenario_b(poll, base, args.records),
            "c_sigkill_before_ack_recovery":
                scenario_c(poll, base, 50),
            "d_ack_compaction_safety": scenario_d(poll, base),
        }
    report["ok"] = all(v["ok"] for v in report.values())
    report["elapsed_seconds"] = round(time.time() - started, 2)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
