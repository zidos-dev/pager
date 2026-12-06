"""Codex is off everywhere (owner, 06.12): not a login engine, no binary, no native rows, an unavailable-text on reply."""
import os
import sys
import tempfile
import unittest
from pathlib import Path

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
import zidos_pager as cc  # noqa: E402


class CodexOffTests(unittest.TestCase):
    def test_not_a_login_engine(self):
        self.assertNotIn("codex", cc.LOGIN_ENGINES)
        self.assertEqual(cc.bots_engine({"CC_RESPONDER_ENGINE": "codex"}), "sdk")

    def test_native_codex_is_unavailable(self):
        with tempfile.TemporaryDirectory() as home:
            n = cc.LocalNativeSessions(Path(home))
            self.assertIsNone(n.codex_bin())
            self.assertEqual(n._codex(0), [])
            ok, text = n.send("n-codex-" + "0" * 8 + "-0000-0000-0000-" + "0" * 12, "hi")
            self.assertFalse(ok)
            self.assertIn("Codex", text)

    def test_quota_rows_drop_codex(self):
        with tempfile.TemporaryDirectory() as d:
            f = os.path.join(d, "status.json")
            Path(f).write_text('[{"id":"codex","title":"Codex","pct":41},{"id":"grok","title":"Grok","pct":1}]')
            e = type("E", (), {})()
            cfg = type("C", (), {"status_file": f})()
            rows, _ = cc.Bot.status_rows(type("B", (), {"cfg": cfg, "clock": staticmethod(lambda: 1e10)})())
            self.assertEqual([r["id"] for r in rows], ["grok"])


if __name__ == "__main__":
    unittest.main()
