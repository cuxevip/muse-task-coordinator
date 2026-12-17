import importlib.util
import os
import pathlib
import tempfile
import time
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent


def load_poll_hub():
    spec = importlib.util.spec_from_file_location(
        "poll_hub", ROOT / "scripts" / "poll-hub.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class AllowSitesMerge(unittest.TestCase):
    def setUp(self):
        self.ph = load_poll_hub()

    def test_merge_preserves_manual_and_appends_new(self):
        existing = "# manual list\ngithub.com\n\nExample.COM\n"
        merged, added = self.ph._merge_allow_sites(
            existing, ["example.com", "https://New-Site.io/path",
                       "github.com", "not a domain", ""])
        self.assertEqual(added, ["new-site.io"])
        self.assertTrue(merged.startswith(existing))
        self.assertTrue(merged.endswith("new-site.io\n"))

    def test_merge_no_change_returns_existing_verbatim(self):
        existing = "github.com"  # no trailing newline
        merged, added = self.ph._merge_allow_sites(
            existing, ["github.com"])
        self.assertEqual(added, [])
        self.assertEqual(merged, existing)

    def test_merge_adds_newline_before_append(self):
        merged, added = self.ph._merge_allow_sites(
            "github.com", ["example.com"])
        self.assertEqual(merged, "github.com\nexample.com\n")
        self.assertEqual(added, ["example.com"])


class AllowSitesSync(unittest.TestCase):
    def setUp(self):
        self.ph = load_poll_hub()
        self.dir = tempfile.mkdtemp()
        self.state_path = os.path.join(self.dir, "poll-state.json")
        self.list_path = os.path.join(self.dir, "allow-sites.txt")
        pathlib.Path(self.list_path).write_text(
            "# manual\ngithub.com\n")
        self.left = lambda cap: cap

    def sync(self, config=None, state=None):
        return self.ph.sync_approved_sites(
            config or {}, "https://hub.example", "tok", self.dir,
            state if state is not None else {},
            self.state_path, self.left)

    def test_sync_merges_and_hash_skips_rewrite(self):
        self.ph.http = lambda *a, **k: (
            200, {"approved_sites": ["github.com", "example.com"]})
        state = {}
        self.assertEqual(self.sync(state=state), 1)
        text = pathlib.Path(self.list_path).read_text()
        self.assertEqual(text, "# manual\ngithub.com\nexample.com\n")
        self.assertIn("allow_sites_hash", state)
        mtime = os.stat(self.list_path).st_mtime_ns
        state["last_allow_sites_sync"] = 0  # force due again
        self.assertEqual(self.sync(state=state), 0)
        self.assertEqual(os.stat(self.list_path).st_mtime_ns, mtime)

    def test_sync_failure_keeps_local_list(self):
        for status, data in [(500, {}), (None, "boom"),
                             (200, {"approved_sites": "nope"}),
                             (200, {})]:
            self.ph.http = lambda *a, _s=status, _d=data, **k: (_s, _d)
            self.assertEqual(self.sync(), 0)
            self.assertEqual(
                pathlib.Path(self.list_path).read_text(),
                "# manual\ngithub.com\n")

    def test_sync_interval_gate_and_off(self):
        calls = []
        self.ph.http = lambda *a, **k: calls.append(1) or (
            200, {"approved_sites": []})
        recent = {"last_allow_sites_sync": time.time()}
        self.assertEqual(self.sync(state=recent), 0)
        self.assertEqual(
            self.sync(config={"allow_sites_sync_seconds": 0}), 0)
        self.assertEqual(calls, [])

    def test_sync_creates_file_when_missing(self):
        os.unlink(self.list_path)
        self.ph.http = lambda *a, **k: (
            200, {"approved_sites": ["example.com"]})
        self.assertEqual(self.sync(), 1)
        self.assertEqual(pathlib.Path(self.list_path).read_text(),
                         "example.com\n")


class ClaimWaitAndVersion(unittest.TestCase):
    def test_wait_cap_unified_25(self):
        worker = (ROOT / "cloudflare-worker/src/worker.js").read_text()
        web = (ROOT / "coordinator/web.py").read_text()
        self.assertIn("Math.min(25, Math.max(0, body.wait))", worker)
        self.assertNotIn("Math.min(55", worker)
        self.assertIn("min(25, max(0, _wait))", web)

    def test_worker_tasks_version_gate(self):
        worker = (ROOT / "cloudflare-worker/src/worker.js").read_text()
        self.assertIn("this._tasksVersion = 0;", worker)
        self.assertIn("this._tasksVersion++;", worker)
        self.assertIn(
            "if (this._tasksVersion === seenTasksVersion)", worker)
        self.assertIn("let seenTasksVersion = null;", worker)
        # version captured before load so a mid-load commit
        # is reloaded on the next pass, never skipped
        self.assertLess(
            worker.index("const versionBeforeLoad"),
            worker.index("const fresh = await this.load();",
                         worker.index("const versionBeforeLoad")))


if __name__ == "__main__":
    unittest.main()
