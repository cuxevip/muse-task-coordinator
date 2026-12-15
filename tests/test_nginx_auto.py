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
    def run_script(self, root, test_cmd="true", **extra):
        env = dict(os.environ, MUSE_DOMAIN=DOMAIN, MUSE_NGINX_ROOT=str(root),
                   MUSE_NGINX_TEST_CMD=test_cmd, MUSE_CERTBOT="off")
        env.update(extra)
        return subprocess.run(["sh", "deploy/nginx-auto.sh"], cwd=ROOT,
                              env=env, capture_output=True, text=True,
                              timeout=60)

    def certbot_stub(self, td):
        """Stub certbot: logs argv, creates the live cert files."""
        log = Path(td) / "certbot.log"
        stub = Path(td) / "certbot-stub.sh"
        stub.write_text(
            "#!/bin/sh\n"
            f'echo "$@" >> "{log}"\n'
            'd="$MUSE_NGINX_ROOT/etc/letsencrypt/live/hub.example.com"\n'
            'mkdir -p "$d"\n'
            'printf x > "$d/fullchain.pem"\n'
            'printf x > "$d/privkey.pem"\n')
        stub.chmod(0o755)
        return stub, log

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

    def test_no_domain_self_signed_fallback(self):
        with tempfile.TemporaryDirectory() as td:
            etc = self.make_etc(td, SINGLE_FILE)
            r = self.run_script(td, MUSE_DOMAIN="")
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertIn("自签", r.stdout)
            site = (etc / "sites-available" / "muse-hub.conf").read_text()
            self.assertIn("listen 443 ssl default_server;", site)
            self.assertIn("muse-hub-selfsigned.crt", site)
            key = Path(td) / "etc/muse-hub/ssl/muse-hub-selfsigned.key"
            self.assertTrue(key.exists())
            self.assertEqual(oct(key.stat().st_mode)[-3:], "600")

    def test_cf_credentials_use_dns01_and_renewal_hook(self):
        with tempfile.TemporaryDirectory() as td:
            etc = self.make_etc(td, SINGLE_FILE)
            stub, log = self.certbot_stub(td)
            r = self.run_script(
                td, MUSE_CERTBOT="auto", MUSE_CERTBOT_CMD=str(stub),
                CF_API_TOKEN="cf-test-token")
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            args = log.read_text()
            self.assertIn("certonly --dns-cloudflare", args)
            self.assertNotIn("--webroot", args)
            self.assertNotIn("cf-test-token", args)
            site = (etc / "sites-available" / "muse-hub.conf").read_text()
            self.assertIn("listen 443 ssl;", site)
            self.assertIn("letsencrypt/live/hub.example.com/fullchain.pem",
                          site)
            hook = (Path(td) / "etc/letsencrypt/renewal-hooks/deploy"
                    / "muse-hub-reload-nginx.sh")
            self.assertTrue(hook.exists())
            self.assertTrue(os.access(hook, os.X_OK))

    def test_no_cf_uses_webroot_certonly(self):
        with tempfile.TemporaryDirectory() as td:
            self.make_etc(td, SINGLE_FILE)
            stub, log = self.certbot_stub(td)
            r = self.run_script(
                td, MUSE_CERTBOT="auto", MUSE_CERTBOT_CMD=str(stub),
                CF_API_TOKEN="", CF_API_KEY="", CF_EMAIL="")
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            args = log.read_text()
            self.assertIn("certonly --webroot", args)
            self.assertNotIn("--nginx", args)

    def test_port80_holder_blocks_http01_with_four_elements(self):
        with tempfile.TemporaryDirectory() as td:
            self.make_etc(td, SINGLE_FILE)
            stub, log = self.certbot_stub(td)
            r = self.run_script(
                td, MUSE_CERTBOT="auto", MUSE_CERTBOT_CMD=str(stub),
                CF_API_TOKEN="", CF_API_KEY="", CF_EMAIL="",
                MUSE_PORT80_HOLDER="xray pid=1")
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertFalse(log.exists())
            for k in ("现象：", "根因：", "证据：", "下一步："):
                self.assertIn(k, r.stderr)

    def test_entry_validation_rejects_injection_samples(self):
        # H7: every value that lands in nginx config / cron is
        # validated fail-closed before any file is written.
        samples = [
            {"MUSE_DOMAIN": "hub.example.com; } location / "
                            "{ root /; } #"},
            {"MUSE_DOMAIN": "hub.example.com\n} evil {"},
            {"MUSE_DOMAIN": "hub_example.com"},
            {"MUSE_DOMAIN": "-hub.example.com"},
            {"MUSE_DOMAIN": "hub..example.com"},
            {"MUSE_DOMAIN": "192.0.2.10"},
            {"MUSE_PATH": "/muse;} location / { root /; }"},
            {"MUSE_PATH": "/muse/$(id)"},
            {"MUSE_PATH": "/a b"},
            {"MUSE_PATH": "/a//b"},
            {"MUSE_PATH": "/a/../b"},
            {"MUSE_PORT": "9529;} evil"},
            {"MUSE_PORT": "0"},
            {"MUSE_PORT": "99999"},
            {"MUSE_PORT": "abc"},
            {"MUSE_PORT": " 9529"},
            {"MUSE_EMAIL": "ops@example.com\n17 3 * * * root id"},
            {"MUSE_EMAIL": "not-an-email"},
            {"MUSE_EMAIL": "ops@example"},
            {"MUSE_EMAIL": "ops @example.com"},
            {"MUSE_DOMAIN": "", "MUSE_PUBLIC_IP": "999.1.1.1"},
            {"MUSE_DOMAIN": "", "MUSE_PUBLIC_IP": "192.0.2.1;id"},
            {"MUSE_DOMAIN": "",
             "MUSE_PUBLIC_IP": "192.0.2.1\n17 3 * * * root id"},
            {"CF_EMAIL": "ops@example.com;evil"},
            {"CF_API_TOKEN": "token\ninjected = 1"},
        ]
        for extra in samples:
            with tempfile.TemporaryDirectory() as td:
                etc = self.make_etc(td, SINGLE_FILE)
                r = self.run_script(td, **extra)
                self.assertNotEqual(r.returncode, 0,
                                    (extra, r.stdout, r.stderr))
                self.assertIn("入口校验未通过", r.stderr, extra)
                # nothing written: no snippet, no site, conf intact
                self.assertFalse(
                    (etc / "snippets"
                     / "muse-hub-location.conf").exists(), extra)
                self.assertFalse(
                    (etc / "sites-available"
                     / "muse-hub.conf").exists(), extra)
                self.assertEqual(
                    (etc / "nginx.conf").read_text(), SINGLE_FILE,
                    extra)

    def test_similar_domain_block_not_matched(self):
        # server_name matching is exact-token, not grep regex:
        # xhub.example.com / hub.example.com.evil.com / a comment
        # must not count as the hub.example.com block.
        conf_text = SINGLE_FILE.replace(
            "server_name _;",
            "server_name xhub.example.com "
            "hub.example.com.evil.com;")
        conf_text += "# server_name hub.example.com;\n"
        with tempfile.TemporaryDirectory() as td:
            etc = self.make_etc(td, conf_text)
            r = self.run_script(td)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            # a fresh site was created instead of adapting the
            # look-alike block in nginx.conf
            site = etc / "sites-available" / "muse-hub.conf"
            self.assertTrue(site.exists())
            self.assertIn(f"server_name {DOMAIN};",
                          site.read_text())
            self.assertNotIn("muse-hub-location.conf",
                             (etc / "nginx.conf").read_text())

    def test_valid_custom_path_port_email_accepted(self):
        with tempfile.TemporaryDirectory() as td:
            etc = self.make_etc(td, SINGLE_FILE)
            r = self.run_script(td, MUSE_PATH="/hub-1",
                                MUSE_PORT="8080",
                                MUSE_EMAIL="ops@example.com")
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            snippet = (etc / "snippets"
                       / "muse-hub-location.conf").read_text()
            self.assertIn("location /hub-1/ {", snippet)
            self.assertIn("proxy_pass http://127.0.0.1:8080/;",
                          snippet)


if __name__ == "__main__":
    unittest.main()
