"""Board quota label + language toggle consistency (both ends).

Owner screenshot: member table free-quota column showed bare English
"unknown" in the Chinese UI, and the top language button read
"English" while the interface was Chinese. Root cause: quota_tier's
internal "unknown" (never reported / stale) was rendered verbatim,
and applyLang labelled the toggle with the *target* language.

Fix: quotaLabel() localises the tier (未知（待上报） /
Unknown (not reported), 充足/偏低/已用完), the toggle shows the
*current* language, dynamic member rows re-apply the language, and
the static default button matches the default Chinese UI.
"""
import os
import sys
import unittest

sys.path.insert(0, ".")
from coordinator.board import render_board


def _worker_src():
    path = os.path.join("cloudflare-worker", "src", "worker.js")
    with open(path, encoding="utf-8") as f:
        return f.read()


def _board_html():
    return render_board(version="0.7.78", tasks=[], counts={},
                        workers=[], worker_names=["muse-2"],
                        events=[], messages=[], threads=[],
                        summary_md="")


class TestQuotaLangBothEnds(unittest.TestCase):
    def _check(self, src):
        # Localised quota label, no bare internal tier rendering.
        self.assertIn("function quotaLabel(w)", src)
        self.assertIn("未知（待上报）", src)
        self.assertIn("Unknown (not reported)", src)
        self.assertIn("escHtml(quotaLabel(w))", src)
        self.assertNotIn('escHtml(w.tier||"unknown")', src)
        self.assertIn('high:"充足"', src)
        self.assertIn('exhausted:"已用完"', src)
        # Stale percent with unknown tier must not read as fresh.
        self.assertIn('w.quota==null||tier==="unknown"', src)
        # Toggle shows current language, not the target.
        self.assertIn(
            'b.textContent=l==="en"?"English":"中文"', src)
        self.assertNotIn(
            'b.textContent=l==="en"?"中文":"English"', src)
        # Static default matches default Chinese UI.
        self.assertIn(
            'title="切换语言 / Switch language">中文</button>', src)
        self.assertIn(
            'id=lang-toggle-side class="btn side-lang" '
            'onclick="toggleLang()">中文</button>', src)
        # Dynamic member rows re-apply language after render.
        self.assertIn("applyLang(curLang())", src)
        self.assertIn("document.documentElement.lang", src)
        # Narrow screens: member table becomes cards, no h-scroll,
        # action buttons wrap in rows instead of squeezing vertical.
        self.assertIn('class="data members-table"', src)
        for cls in ("m-name", "m-status", "m-caps", "m-mc", "m-prio",
                    "m-quota", "m-done", "m-time", "m-ops"):
            self.assertIn("class=" + cls, src.replace(
                'class="muted m-time"', "class=m-time"))
        self.assertIn("#members .table-wrap{overflow:visible}", src)
        self.assertIn("table.members-table thead{display:none}", src)
        self.assertIn(
            'grid-template-areas:"name status" "caps caps" '
            '"mc prio" "quota done" "time time" "ops ops"', src)
        self.assertIn(
            "table.members-table td.m-ops .btn{flex:1 1 "
            "calc(50% - 3px);justify-content:center;"
            "white-space:normal", src)
        # Card field labels localised, hidden on desktop.
        self.assertIn(".m-label{display:none}", src)
        self.assertIn('data-zh="免费额度 "', src)

    def test_python_board(self):
        self._check(_board_html())

    def test_worker_board(self):
        self._check(_worker_src())


if __name__ == "__main__":
    unittest.main()
