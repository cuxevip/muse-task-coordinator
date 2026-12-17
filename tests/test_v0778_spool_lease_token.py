"""v0.7.78: spool lease unique token/generation.

lease_owner is only an identity label. Every claim mints a unique
lease_token and bumps lease_generation; renewal, release and ACK
authorize by the token alone, and an unexpired lease blocks every
drain -- two processes sharing one --lease-owner execute a record
exactly once.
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
SPEC = importlib.util.spec_from_file_location("poll_hub_v0778", SCRIPT)
POLL = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(POLL)


class SpoolLeaseTokenTests(unittest.TestCase):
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

    def run_cli(self, *args, env_extra=None):
        env = dict(os.environ)
        if env_extra:
            env.update(env_extra)
        return subprocess.run(
            [sys.executable, str(SCRIPT), *args],
            capture_output=True, text=True, timeout=30, env=env)

    # --- unique token / generation per claim -------------------------

    def test_each_claim_mints_unique_token_and_bumps_generation(self):
        self.append({"message_id": "m-gen"})
        first = POLL.drain_spool(self.path, lease_seconds=600,
                                 owner="twin")[0]
        self.assertTrue(first["lease_token"])
        self.assertEqual(first["lease_generation"], 1)
        stored = self.inflight_record("m-gen")
        self.assertEqual(stored["lease_token"], first["lease_token"])
        self.assertEqual(stored["lease_generation"], 1)
        # Release + reclaim under the SAME owner label: still a new
        # credential and the next generation.
        POLL._release_spool_delivery(self.path, first)
        second = POLL.drain_spool(self.path, lease_seconds=600,
                                  owner="twin")[0]
        self.assertNotEqual(second["lease_token"],
                            first["lease_token"])
        self.assertEqual(second["lease_generation"], 2)
        # Expiry takeover likewise.
        POLL._release_spool_delivery(self.path, second)
        third = POLL.drain_spool(self.path, lease_seconds=0.15,
                                 owner="twin")[0]
        time.sleep(0.2)
        fourth = POLL.drain_spool(self.path, lease_seconds=600,
                                  owner="twin")[0]
        self.assertEqual(
            len({r["lease_token"]
                 for r in (first, second, third, fourth)}), 4)
        self.assertEqual(fourth["lease_generation"], 4)

    def test_spool_row_cannot_forge_lease_fields(self):
        self.append({"message_id": "m-forge",
                     "lease_owner": "twin",
                     "lease_token": "forged-token",
                     "lease_generation": 99,
                     "lease_until": time.time() + 3600})
        record = POLL.drain_spool(self.path, lease_seconds=600,
                                  owner="twin")[0]
        self.assertNotEqual(record["lease_token"], "forged-token")
        self.assertEqual(record["lease_generation"], 1)

    # --- same --lease-owner: execute once -----------------------------

    def test_same_owner_second_drain_blocked_while_leased(self):
        self.append({"message_id": "m-twin"})
        first = POLL.drain_spool(self.path, lease_seconds=600,
                                 owner="twin")
        self.assertEqual([r["message_id"] for r in first], ["m-twin"])
        # Same label, unexpired lease: no duplicate delivery.
        self.assertEqual(POLL.drain_spool(self.path, lease_seconds=600,
                                          owner="twin"), [])

    def test_same_owner_two_cli_processes_drain_once(self):
        self.append({"message_id": "cli-twin"})
        first = self.run_cli("--drain-spool", self.path,
                             "--lease-owner", "twin")
        self.assertEqual(first.returncode, 0, first.stderr)
        records = json.loads(first.stdout)
        self.assertEqual([r["message_id"] for r in records],
                         ["cli-twin"])
        self.assertTrue(records[0]["lease_token"])
        second = self.run_cli("--drain-spool", self.path,
                              "--lease-owner", "twin")
        self.assertEqual(second.returncode, 0, second.stderr)
        self.assertEqual(json.loads(second.stdout), [])

    def test_same_owner_two_handler_processes_execute_once(self):
        self.append({"message_id": "h-twin"})
        out_file = os.path.join(self.tmp.name, "handled.txt")
        with open(os.path.join(self.tmp.name, "twin_handler_mod.py"),
                  "w", encoding="utf-8") as f:
            f.write(
                "import os, time\n"
                "def handle(record):\n"
                "    time.sleep(1.0)\n"
                "    with open(os.environ['HANDLER_OUT'], 'a', "
                "encoding='utf-8') as fh:\n"
                "        fh.write(record['message_id'] + '\\n')\n"
                "    return record['message_id']\n")
        env = dict(os.environ, PYTHONPATH=self.tmp.name,
                   HANDLER_OUT=out_file)
        procs = [subprocess.Popen(
            [sys.executable, str(SCRIPT), "--drain-spool", self.path,
             "--handler", "twin_handler_mod:handle",
             "--lease-owner", "twin", "--lease-seconds", "60",
             "--wait-timeout", "10"],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True, env=env) for _ in range(2)]
        summaries = []
        for proc in procs:
            out, err = proc.communicate(timeout=30)
            self.assertEqual(proc.returncode, 0, err)
            summaries.append(json.loads(out))
        self.assertEqual(
            sorted(s["processed"] for s in summaries), [0, 1])
        with open(out_file, encoding="utf-8") as f:
            self.assertEqual(f.read().split(), ["h-twin"])

    # --- renewal / release / ACK: token is the only credential -------

    def test_renew_requires_token_not_owner_label(self):
        self.append({"message_id": "m-renew"})
        record = POLL.drain_spool(self.path, lease_seconds=600,
                                  owner="twin")[0]
        before = self.inflight_record("m-renew")["lease_until"]
        self.assertFalse(POLL._renew_spool_lease(
            self.path, {"message_id": "m-renew",
                        "lease_owner": "twin"}, 600))
        self.assertFalse(POLL._renew_spool_lease(
            self.path, {"message_id": "m-renew",
                        "lease_owner": "twin",
                        "lease_token": "wrong-token"}, 600))
        self.assertEqual(
            self.inflight_record("m-renew")["lease_until"], before)
        # Right token renews even if the label differs: the owner
        # string identifies, it does not authorize.
        self.assertTrue(POLL._renew_spool_lease(
            self.path, {"message_id": "m-renew",
                        "lease_owner": "someone-else",
                        "lease_token": record["lease_token"]}, 600))
        self.assertGreater(
            self.inflight_record("m-renew")["lease_until"], before)

    def test_release_requires_token_not_owner_label(self):
        self.append({"message_id": "m-release"})
        record = POLL.drain_spool(self.path, lease_seconds=600,
                                  owner="twin")[0]
        POLL._release_spool_delivery(
            self.path, {"message_id": "m-release",
                        "lease_owner": "twin"})
        POLL._release_spool_delivery(
            self.path, {"message_id": "m-release",
                        "lease_owner": "twin",
                        "lease_token": "wrong-token"})
        self.assertGreater(
            self.inflight_record("m-release")["lease_until"],
            time.time())
        self.assertEqual(POLL.drain_spool(self.path, lease_seconds=600,
                                          owner="twin"), [])
        POLL._release_spool_delivery(self.path, record)
        self.assertEqual(
            self.inflight_record("m-release")["lease_until"], 0)

    def test_ack_requires_token_not_owner_label(self):
        self.append({"message_id": "m-ack"})
        record = POLL.drain_spool(self.path, lease_seconds=600,
                                  owner="twin")[0]
        for bad in ({"message_id": "m-ack"},
                    {"message_id": "m-ack", "lease_owner": "twin"},
                    {"message_id": "m-ack", "lease_owner": "twin",
                     "lease_token": "wrong-token"}):
            with self.assertRaisesRegex(RuntimeError,
                                        "stale spool lease"):
                POLL.ack_spool(self.path, bad)
        self.assertFalse(os.path.exists(
            POLL._acked_path(self.path, "m-ack")))
        self.assertTrue(os.path.isfile(
            POLL._inflight_path(self.path, "m-ack")))
        # Right token ACKs regardless of the owner label.
        self.assertEqual(POLL.ack_spool(
            self.path, {"message_id": "m-ack",
                        "lease_owner": "someone-else",
                        "lease_token": record["lease_token"]}),
            "m-ack")
        self.assertEqual(POLL.ack_spool(self.path, record), "m-ack")

    def test_stale_token_ack_rejected_after_same_owner_takeover(self):
        self.append({"message_id": "m-stale-twin"})
        stale = POLL.drain_spool(self.path, lease_seconds=0.15,
                                 owner="twin")[0]
        time.sleep(0.2)
        current = POLL.drain_spool(self.path, lease_seconds=600,
                                   owner="twin")[0]
        self.assertEqual(current["lease_generation"],
                         stale["lease_generation"] + 1)
        # Same owner label, old token: stale, rejected; the
        # current claim keeps its in-flight file and no ACK lands.
        with self.assertRaisesRegex(RuntimeError, "stale spool lease"):
            POLL.ack_spool(self.path, stale)
        self.assertFalse(os.path.exists(
            POLL._acked_path(self.path, "m-stale-twin")))
        self.assertEqual(
            self.inflight_record("m-stale-twin")["lease_token"],
            current["lease_token"])
        self.assertEqual(POLL.ack_spool(self.path, current),
                         "m-stale-twin")

    def test_repeat_ack_never_retires_newer_generation_inflight(self):
        self.append({"message_id": "m-repeat"})
        record = POLL.drain_spool(self.path, lease_seconds=600,
                                  owner="twin")[0]
        self.assertEqual(POLL.ack_spool(self.path, record), "m-repeat")
        # A newer generation's in-flight file reappears (operator
        # replay); the old delivery's repeat ACK stays idempotent
        # but must not delete the newer claim's file.
        newer = dict(record, lease_token="newer-token",
                     lease_generation=record["lease_generation"] + 1,
                     lease_until=time.time() + 600)
        POLL._atomic_json(POLL._inflight_path(self.path, "m-repeat"),
                          newer)
        self.assertEqual(POLL.ack_spool(self.path, record), "m-repeat")
        self.assertEqual(
            self.inflight_record("m-repeat")["lease_token"],
            "newer-token")


if __name__ == "__main__":
    unittest.main()
