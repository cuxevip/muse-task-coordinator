"""v0.7.77: spool cross-process consumption lease (P1-04/P2-01).

Durable lease_owner/lease_until in the in-flight file, atomic claim
under the spool lock, lease-expiry recovery, stale-ACK rejection,
release-for-retry, message_id idempotency, long-handler renewal,
and the --drain-spool CLI handler/ACK modes.
"""
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "poll-hub.py"
SPEC = importlib.util.spec_from_file_location("poll_hub_v0777", SCRIPT)
POLL = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(POLL)


class SpoolLeaseTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.tmp.name, "claimed.jsonl")

    def tearDown(self):
        self.tmp.cleanup()

    def append(self, record):
        POLL._append_spool(self.path, record)

    def inflight_record(self, message_id):
        with open(POLL._inflight_path(self.path, message_id),
                  encoding="utf-8") as f:
            return json.load(f)

    # --- lease claim / blocking / expiry / release -----------------

    def test_unexpired_lease_blocks_other_owner(self):
        self.append({"message_id": "m-1", "payload": "x"})
        first = POLL.drain_spool(self.path, lease_seconds=60,
                                 owner="owner-a")
        self.assertEqual([r["message_id"] for r in first], ["m-1"])
        self.assertEqual(first[0]["lease_owner"], "owner-a")
        self.assertGreater(first[0]["lease_until"], time.time())
        # Durable: the lease is in the in-flight file, not just memory.
        stored = self.inflight_record("m-1")
        self.assertEqual(stored["lease_owner"], "owner-a")
        self.assertEqual(stored["lease_until"], first[0]["lease_until"])
        # Another owner gets nothing while the lease is unexpired,
        # and the same owner does not get a duplicate delivery.
        self.assertEqual(POLL.drain_spool(self.path, lease_seconds=60,
                                          owner="owner-b"), [])
        self.assertEqual(POLL.drain_spool(self.path, lease_seconds=60,
                                          owner="owner-a"), [])

    def test_expired_lease_is_reclaimed_by_new_owner(self):
        self.append({"message_id": "m-exp"})
        POLL.drain_spool(self.path, lease_seconds=0.15, owner="owner-a")
        self.assertEqual(POLL.drain_spool(self.path, lease_seconds=60,
                                          owner="owner-b"), [])
        time.sleep(0.2)
        reclaimed = POLL.drain_spool(self.path, lease_seconds=60,
                                     owner="owner-b")
        self.assertEqual([r["message_id"] for r in reclaimed], ["m-exp"])
        self.assertEqual(reclaimed[0]["lease_owner"], "owner-b")
        self.assertEqual(self.inflight_record("m-exp")["lease_owner"],
                         "owner-b")

    def test_release_allows_immediate_reclaim(self):
        self.append({"message_id": "m-rel"})
        record = POLL.drain_spool(self.path, lease_seconds=600,
                                  owner="owner-a")[0]
        POLL._release_spool_delivery(self.path, record)
        self.assertEqual(self.inflight_record("m-rel")["lease_until"], 0)
        reclaimed = POLL.drain_spool(self.path, lease_seconds=600,
                                     owner="owner-b")
        self.assertEqual([r["message_id"] for r in reclaimed], ["m-rel"])
        self.assertEqual(reclaimed[0]["lease_owner"], "owner-b")

    def test_release_by_non_owner_does_not_clear_lease(self):
        self.append({"message_id": "m-keep"})
        POLL.drain_spool(self.path, lease_seconds=600, owner="owner-a")
        POLL._release_spool_delivery(
            self.path, {"message_id": "m-keep", "lease_owner": "owner-b"})
        self.assertGreater(self.inflight_record("m-keep")["lease_until"],
                           time.time())
        self.assertEqual(POLL.drain_spool(self.path, lease_seconds=600,
                                          owner="owner-b"), [])

    # --- ACK ---------------------------------------------------------

    def test_stale_owner_ack_rejected_then_owner_ack_idempotent(self):
        self.append({"message_id": "m-stale"})
        stale = POLL.drain_spool(self.path, lease_seconds=0.15,
                                 owner="owner-a")[0]
        time.sleep(0.2)
        current = POLL.drain_spool(self.path, lease_seconds=600,
                                   owner="owner-b")[0]
        with self.assertRaisesRegex(RuntimeError, "stale spool lease"):
            POLL.ack_spool(self.path, stale)
        # Rejected ACK writes no marker and keeps the in-flight file.
        self.assertFalse(os.path.exists(
            POLL._acked_path(self.path, "m-stale")))
        self.assertTrue(os.path.isfile(
            POLL._inflight_path(self.path, "m-stale")))
        # Current owner ACKs; repeat ACK is idempotent; no redelivery.
        self.assertEqual(POLL.ack_spool(self.path, current), "m-stale")
        self.assertEqual(POLL.ack_spool(self.path, current), "m-stale")
        self.assertTrue(os.path.isfile(
            POLL._acked_path(self.path, "m-stale")))
        self.assertFalse(os.path.exists(
            POLL._inflight_path(self.path, "m-stale")))
        self.assertEqual(POLL.drain_spool(self.path, owner="owner-a"), [])
        self.assertEqual(POLL.drain_spool(self.path, owner="owner-b"), [])

    def test_ack_without_lease_fields_keeps_legacy_behavior(self):
        # Legacy = in-flight minted before lease tokens existed
        # (v0.7.78): no token stored, field-less ACK still works.
        # Against a tokened lease it is rejected -- see
        # test_v0778_spool_lease_token.
        self.append({"message_id": "m-legacy"})
        POLL.drain_spool(self.path, lease_seconds=600, owner="owner-a")
        stored = self.inflight_record("m-legacy")
        stored.pop("lease_token", None)
        stored.pop("lease_generation", None)
        POLL._atomic_json(POLL._inflight_path(self.path, "m-legacy"),
                          stored)
        self.assertEqual(
            POLL.ack_spool(self.path, {"message_id": "m-legacy"}),
            "m-legacy")
        self.assertEqual(POLL.drain_spool(self.path, owner="owner-b"), [])

    # --- message_id idempotency --------------------------------------

    def test_duplicate_message_id_delivered_once_and_acked_never(self):
        self.append({"message_id": "dup", "payload": 1})
        self.append({"message_id": "dup", "payload": 1})
        self.append({"message_id": "dup", "payload": 2})
        records = POLL.drain_spool(self.path, owner="owner-a")
        self.assertEqual([r["message_id"] for r in records], ["dup"])
        inflight_dir, _ = POLL._spool_paths(self.path)
        self.assertEqual(
            len([n for n in os.listdir(inflight_dir)
                 if n.endswith(".json")]), 1)
        POLL.ack_spool(self.path, records[0])
        # A later duplicate row for an ACKed id never redelivers.
        self.append({"message_id": "dup", "payload": 3})
        self.assertEqual(POLL.drain_spool(self.path, owner="owner-b"), [])

    # --- long-handler renewal -----------------------------------------

    def test_long_handler_lease_is_renewed(self):
        self.append({"message_id": "m-long"})
        seen = {}

        def handler(record):
            time.sleep(0.4)  # > lease_seconds: only renewal protects us
            seen["other"] = POLL.drain_spool(
                self.path, lease_seconds=60, owner="owner-b")
            return record["message_id"]

        out = POLL.drain_spool_concurrent(
            self.path, handler, max_workers=2, wait_timeout=5,
            lease_seconds=0.3, owner="owner-a")
        self.assertEqual(out, ["m-long"])
        self.assertEqual(seen["other"], [])
        self.assertTrue(os.path.isfile(
            POLL._acked_path(self.path, "m-long")))

    def test_failed_handler_releases_lease_for_retry(self):
        self.append({"message_id": "m-fail"})

        def handler(record):
            raise RuntimeError("boom")

        with self.assertRaisesRegex(RuntimeError, "boom"):
            POLL.drain_spool_concurrent(
                self.path, handler, max_workers=2, wait_timeout=5,
                lease_seconds=600, owner="owner-a")
        # No waiting for the 600s lease: another owner retries at once.
        retry = POLL.drain_spool(self.path, lease_seconds=600,
                                 owner="owner-b")
        self.assertEqual([r["message_id"] for r in retry], ["m-fail"])

    # --- two real processes racing ------------------------------------

    def test_two_processes_drain_without_overlap(self):
        ids = [f"race-{i}" for i in range(20)]
        for mid in ids:
            self.append({"message_id": mid})
        helper = os.path.join(self.tmp.name, "drain_once.py")
        with open(helper, "w", encoding="utf-8") as f:
            f.write(
                "import importlib.util, json, os, sys, time\n"
                f"spec = importlib.util.spec_from_file_location("
                f"'poll_hub', {str(SCRIPT)!r})\n"
                "mod = importlib.util.module_from_spec(spec)\n"
                "spec.loader.exec_module(mod)\n"
                "go = sys.argv[2]\n"
                "deadline = time.time() + 10\n"
                "while not os.path.exists(go) and time.time() < deadline:\n"
                "    time.sleep(0.005)\n"
                "records = mod.drain_spool(sys.argv[1], "
                "lease_seconds=600)\n"
                "print(json.dumps([r['message_id'] for r in records]))\n")
        go = os.path.join(self.tmp.name, "go")
        procs = [subprocess.Popen(
            [sys.executable, helper, self.path, go],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
            for _ in range(2)]
        with open(go, "w", encoding="utf-8") as f:
            f.write("go")
        results = []
        for proc in procs:
            out, err = proc.communicate(timeout=30)
            self.assertEqual(proc.returncode, 0, err)
            results.append(set(json.loads(out)))
        self.assertEqual(results[0] & results[1], set(),
                         "cross-process duplicate delivery")
        self.assertEqual(results[0] | results[1], set(ids))

    # --- CLI -----------------------------------------------------------

    def run_cli(self, *args, env_extra=None):
        env = dict(os.environ)
        if env_extra:
            env.update(env_extra)
        return subprocess.run(
            [sys.executable, str(SCRIPT), *args],
            capture_output=True, text=True, timeout=30, env=env)

    def test_cli_drain_without_handler_second_process_gets_nothing(self):
        self.append({"message_id": "cli-1"})
        self.append({"message_id": "cli-2"})
        first = self.run_cli("--drain-spool", self.path)
        self.assertEqual(first.returncode, 0, first.stderr)
        records = json.loads(first.stdout)
        self.assertEqual(sorted(r["message_id"] for r in records),
                         ["cli-1", "cli-2"])
        self.assertTrue(all(r["lease_owner"] for r in records))
        # A second process sees the unexpired lease and drains empty.
        second = self.run_cli("--drain-spool", self.path)
        self.assertEqual(second.returncode, 0, second.stderr)
        self.assertEqual(json.loads(second.stdout), [])
        # External executor ACKs with the drained lease token
        # (v0.7.78: owner is only a label, never the credential).
        owner = records[0]["lease_owner"]
        token = records[0]["lease_token"]
        wrong = self.run_cli("--ack-spool", self.path,
                             "--ack-message-id", "cli-1",
                             "--ack-lease-owner", "not-the-owner")
        # v0.7.99: stale ACK discarded, exit 0, no marker written
        self.assertEqual(wrong.returncode, 0, wrong.stderr)
        self.assertTrue(json.loads(wrong.stdout)["stale_discarded"])
        owner_only = self.run_cli("--ack-spool", self.path,
                                  "--ack-message-id", "cli-1",
                                  "--ack-lease-owner", owner)
        self.assertEqual(owner_only.returncode, 0, owner_only.stderr)
        self.assertTrue(json.loads(owner_only.stdout)["stale_discarded"])
        self.assertFalse(os.path.exists(
            POLL._acked_path(self.path, "cli-1")))
        acked = self.run_cli("--ack-spool", self.path,
                             "--ack-message-id", "cli-1",
                             "--ack-lease-owner", owner,
                             "--ack-lease-token", token)
        self.assertEqual(acked.returncode, 0, acked.stderr)
        self.assertEqual(json.loads(acked.stdout), {"acked": "cli-1"})
        again = self.run_cli("--ack-spool", self.path,
                             "--ack-message-id", "cli-1",
                             "--ack-lease-owner", owner,
                             "--ack-lease-token", token)
        self.assertEqual(again.returncode, 0, again.stderr)

    def test_cli_handler_mode_processes_and_acks(self):
        for mid in ("h-1", "h-2", "h-3"):
            self.append({"message_id": mid})
        out_file = os.path.join(self.tmp.name, "handled.txt")
        with open(os.path.join(self.tmp.name, "spool_handler_mod.py"),
                  "w", encoding="utf-8") as f:
            f.write(
                "import os\n"
                "def handle(record):\n"
                "    with open(os.environ['HANDLER_OUT'], 'a', "
                "encoding='utf-8') as fh:\n"
                "        fh.write(record['message_id'] + '\\n')\n"
                "    return record['message_id']\n")
        env = {"PYTHONPATH": self.tmp.name, "HANDLER_OUT": out_file}
        run = self.run_cli("--drain-spool", self.path,
                           "--handler", "spool_handler_mod:handle",
                           "--lease-seconds", "60",
                           "--max-workers", "2",
                           "--wait-timeout", "10",
                           env_extra=env)
        self.assertEqual(run.returncode, 0, run.stderr)
        summary = json.loads(run.stdout)
        self.assertEqual(summary["processed"], 3)
        self.assertEqual(summary["failed"], 0)
        with open(out_file, encoding="utf-8") as f:
            self.assertEqual(sorted(f.read().split()),
                             ["h-1", "h-2", "h-3"])
        inflight_dir, _ = POLL._spool_paths(self.path)
        self.assertEqual(
            [n for n in os.listdir(inflight_dir)
             if n.endswith(".json")], [])
        # Everything ACKed: a second handler run processes nothing.
        run2 = self.run_cli("--drain-spool", self.path,
                            "--handler", "spool_handler_mod:handle",
                            "--wait-timeout", "10", env_extra=env)
        self.assertEqual(run2.returncode, 0, run2.stderr)
        self.assertEqual(json.loads(run2.stdout)["processed"], 0)


if __name__ == "__main__":
    unittest.main()
