"""Audit S3: /f/<token> is a sandboxed download, never an active document on our origin."""
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, ".."))
from test_zidos_pager import WebEnv  # noqa: E402
from test_zz_helpers_p2 import raw_req  # noqa: E402


class SignedFileSandbox(unittest.TestCase):
    def _get(self, name, body):
        w = WebEnv(self)
        home = w.e.bot.cfg.home
        os.makedirs(os.path.join(home, "code", "p"), exist_ok=True)
        with open(os.path.join(home, "code", "p", name), "w") as f:
            f.write(body)
        st, obj, _ = w.req("GET", "/api/file?path=~/code/p/" + name)
        self.assertEqual(st, 200, obj)
        return raw_req(w.srv.port, "GET", obj["url"], [("Host", "x")])

    def test_active_types_are_octet_stream_with_csp(self):
        for name in ("a.html", "a.htm", "a.svg", "a.xhtml", "A.HTML"):
            st, hdr, _ = self._get(name, "<script>1</script>")
            self.assertEqual(st, 200, name)
            self.assertEqual(hdr["content-type"], "application/octet-stream", name)
            self.assertEqual(hdr["content-security-policy"], "sandbox; default-src 'none'")
            self.assertEqual(hdr["x-content-type-options"], "nosniff")
            self.assertIn("attachment", hdr["content-disposition"])

    def test_plain_file_keeps_type_and_gets_csp(self):
        st, hdr, _ = self._get("a.txt", "hi")
        self.assertTrue(hdr["content-type"].startswith("text/plain"))
        self.assertIn("sandbox", hdr["content-security-policy"])
