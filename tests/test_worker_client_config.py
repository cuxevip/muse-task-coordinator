import json, os, sys, tempfile, unittest
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import worker_client


class TestLocalHubConfig(unittest.TestCase):
    def _write(self, d, cfg=None, token=None):
        cfg_path = os.path.join(d, "config.json")
        tok_path = os.path.join(d, "token")
        if cfg is not None:
            with open(cfg_path, "w", encoding="utf-8") as f:
                json.dump(cfg, f)
        if token is not None:
            with open(tok_path, "w", encoding="utf-8") as f:
                f.write(token + "\n")
            os.chmod(tok_path, 0o600)
        return cfg_path, tok_path

    def test_reads_hub_worker_token_from_onboarding_files(self):
        with tempfile.TemporaryDirectory() as d:
            cfg_path, tok_path = self._write(
                d,
                {"hub_url": "https://hub.example.com/muse/",
                 "worker": "muse-9", "token_file": ""},
                token="tok-abc")
            local = worker_client.load_local_hub_config(cfg_path, tok_path)
            self.assertEqual(local["hub"], "https://hub.example.com/muse")
            self.assertEqual(local["worker"], "muse-9")
            self.assertEqual(local["token"], "tok-abc")

    def test_missing_files_give_empty_defaults(self):
        with tempfile.TemporaryDirectory() as d:
            local = worker_client.load_local_hub_config(
                os.path.join(d, "nope.json"), os.path.join(d, "nope"))
            self.assertEqual(local, {"hub": "", "worker": "", "token": ""})

    def test_main_uses_local_defaults_without_env(self):
        with tempfile.TemporaryDirectory() as d:
            cfg_path, tok_path = self._write(
                d,
                {"hub_url": "https://hub.example.com/muse",
                 "worker": "muse-9"},
                token="tok-abc")
            seen = {}

            def fake_register(hub, token, worker, caps, **kw):
                seen.update(hub=hub, token=token, worker=worker)
                return 201, {"ok": True}

            argv = ["worker_client.py", "--config", cfg_path,
                    "--token-file", tok_path,
                    "--caps", "coding", "--command", "true", "--once"]
            with patch.object(sys, "argv", argv), \
                    patch.dict(os.environ, {}, clear=True), \
                    patch.object(worker_client, "register_worker",
                                 fake_register), \
                    patch.object(worker_client, "run_once",
                                 return_value=False):
                self.assertEqual(worker_client.main(), 0)
            self.assertEqual(seen, {"hub": "https://hub.example.com/muse",
                                    "token": "tok-abc",
                                    "worker": "muse-9"})

    def test_env_token_overrides_token_file(self):
        with tempfile.TemporaryDirectory() as d:
            cfg_path, tok_path = self._write(
                d,
                {"hub_url": "https://hub.example.com/muse",
                 "worker": "muse-9"},
                token="file-tok")
            seen = {}

            def fake_register(hub, token, worker, caps, **kw):
                seen["token"] = token
                return 201, {"ok": True}

            argv = ["worker_client.py", "--config", cfg_path,
                    "--token-file", tok_path,
                    "--command", "true", "--once"]
            with patch.object(sys, "argv", argv), \
                    patch.dict(os.environ,
                               {"COORDINATOR_TOKEN": "env-tok"},
                               clear=True), \
                    patch.object(worker_client, "register_worker",
                                 fake_register), \
                    patch.object(worker_client, "run_once",
                                 return_value=False):
                self.assertEqual(worker_client.main(), 0)
            self.assertEqual(seen["token"], "env-tok")


if __name__ == "__main__":
    unittest.main()
