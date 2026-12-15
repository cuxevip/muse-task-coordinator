"""nginx-auto.sh regression: single-file nginx.conf without an
include for sites-enabled/conf.d must get one inserted inside the
http block (backup + rollback + idempotent); an existing include is
left untouched; a domain server block living directly in nginx.conf
is adapted in place. All runs use the isolated MUSE_NGINX_ROOT mode
with a stubbed nginx -t (MUSE_NGINX_TEST_CMD)."""
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DOMAIN = "hub.example.com"

SINGLE_FILE = """user www-data;
worker_processes auto;
events { worker_connections 768; }
http {
    sendfile on;
    # include /etc/nginx/sites-enabled/*;  (commented out: must not count)
    server {
        listen 80 default_server;
        server_name _;
        return 404;
    }
}
"""


class NginxAutoTest(unittest.TestCase):
    def run_script(self, root, test_cmd="true"):
        env = dict(os.environ, MUSE_DOMAIN=DOMAIN, MUSE_NGINX_ROOT=str(root),
                   MUSE_NGINX_TEST_CMD=test_cmd, MUSE_CERTBOT="off")
        return subprocess.run(["sh", "deploy/nginx-auto.sh"], cwd=ROOT,
                              env=env, capture_output=True, text=True,
                              timeout=60)

    def make_etc(self, td, nginx_conf, sites=True, confd=False):
        etc = Path(td) / "etc" / "nginx"
        etc.mkdir(parents=True)
        (etc / "nginx.conf").write_text(nginx_conf)
        if sites:
            (etc / "sites-available").mkdir()
            (etc / "sites-enabled").mkdir()
        if confd:
            (etc / "conf.d").mkdir()
        return etc

    def test_single_file_gets_include_and_site(self):
        with tempfile.TemporaryDirectory() as td:
            etc = self.make_etc(td, SINGLE_FILE)
            r = self.run_script(td)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            conf = (etc / "nginx.conf").read_text()
            inc = f"include {etc}/sites-enabled/*;"
            self.assertEqual(conf.count(inc), 1)
            # inserted inside http: before the final closing brace,
            # after the existing default server block
            self.assertLess(conf.index("return 404;"), conf.index(inc))
            self.assertLess(conf.index(inc), conf.rindex("}"))
            site = etc / "sites-available" / "muse-hub.conf"
            self.assertIn(f"server_name {DOMAIN};", site.read_text())
            self.assertTrue((etc / "sites-enabled" / "muse-hub.conf").exists())
            backups = list(etc.glob("nginx.conf.muse-bak-*"))
            self.assertEqual(len(backups), 1)
            self.assertEqual(backups[0].read_text(), SINGLE_FILE)
            # rerun is idempotent: no second include, no new backup
            r = self.run_script(td)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            conf2 = (etc / "nginx.conf").read_text()
            self.assertEqual(conf2.count(inc), 1)
            self.assertEqual(len(list(etc.glob("nginx.conf.muse-bak-*"))), 1)

    def test_existing_include_untouched(self):
        conf_text = SINGLE_FILE.replace(
            "    # include /etc/nginx/sites-enabled/*;  (commented out: must not count)\n",
            "    include /etc/nginx/sites-enabled/*;\n")
        with tempfile.TemporaryDirectory() as td:
            etc = self.make_etc(td, conf_text)
            r = self.run_script(td)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertEqual((etc / "nginx.conf").read_text(), conf_text)
            self.assertEqual(list(etc.glob("nginx.conf.muse-bak-*")), [])

    def test_nginx_test_failure_rolls_back(self):
        with tempfile.TemporaryDirectory() as td:
            etc = self.make_etc(td, SINGLE_FILE)
            r = self.run_script(td, test_cmd="false")
            self.assertNotEqual(r.returncode, 0)
            self.assertEqual((etc / "nginx.conf").read_text(), SINGLE_FILE)

    def test_domain_block_in_nginx_conf_adapted_in_place(self):
        conf_text = SINGLE_FILE.replace("server_name _;",
                                        f"server_name {DOMAIN};")
        with tempfile.TemporaryDirectory() as td:
            etc = self.make_etc(td, conf_text)
            r = self.run_script(td)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            conf = (etc / "nginx.conf").read_text()
            self.assertIn("muse-hub-location.conf", conf)
            # no sites-enabled include added, no duplicate site file
            self.assertNotIn(f"include {etc}/sites-enabled/*;", conf)
            self.assertFalse((etc / "sites-available" / "muse-hub.conf").exists())

    def test_confd_layout_gets_include(self):
        with tempfile.TemporaryDirectory() as td:
            etc = self.make_etc(td, SINGLE_FILE, sites=False, confd=True)
            r = self.run_script(td)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            conf = (etc / "nginx.conf").read_text()
            self.assertEqual(conf.count(f"include {etc}/conf.d/*.conf;"), 1)
            self.assertTrue((etc / "conf.d" / "muse-hub.conf").exists())


if __name__ == "__main__":
    unittest.main()
