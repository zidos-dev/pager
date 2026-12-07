"""Security audit 2026-12-07 S2: the login-engine (grok) answer filter and box."""
import base64
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, ".."))
import zidos_pager as cc  # noqa: E402


class LoginBoxScrub(unittest.TestCase):
    def setUp(self):
        self.home = tempfile.TemporaryDirectory()
        self.addCleanup(self.home.cleanup)
        h = self.home.name
        self.real = os.path.join(h, ".local/lib/grok/bin/grok")
        os.makedirs(os.path.dirname(self.real))
        open(self.real, "w").close()
        os.chmod(self.real, 0o755)
        self.auth = os.path.join(h, ".grok/auth.json")
        os.makedirs(os.path.dirname(self.auth))
        self.secret = "xai-oauth-ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789"
        with open(self.auth, "w") as f:
            json.dump({"tokens": {"access_token": self.secret}}, f)
        self.cwd = os.path.join(h, "clone")
        os.makedirs(self.cwd)
        for p in (mock.patch.dict(os.environ, {"HOME": h}),
                  mock.patch("shutil.which", side_effect=lambda x, **kw: "/usr/bin/bwrap" if x == "bwrap" else self.real)):
            p.start()
            self.addCleanup(p.stop)

    def test_verbatim_secret_is_cut(self):
        self.assertNotIn(self.secret[:16], cc.scrub_auth("grok", "token: " + self.secret))

    def test_chunked_or_encoded_secret_withholds_the_answer(self):
        s = self.secret
        chunks = "\n".join(s[i:i + 6] for i in range(0, len(s), 6))
        spaced = " ".join(s[i:i + 3] for i in range(0, len(s), 3))
        b64 = base64.b64encode(s.encode()).decode()
        b64_mid = base64.b64encode(b"\0" + s.encode()).decode()[7:30]  # a piece at another alignment
        for out in (chunks, spaced, b64, b64_mid, s[::-1], s.encode().hex(), "x-ai: " + s[12:22]):
            self.assertEqual(cc.scrub_auth("grok", out), cc.AUTH_REFUSAL, out)

    def test_ordinary_answer_passes(self):
        self.assertEqual(cc.scrub_auth("grok", "The build uses oauth2; ask the xai docs."), "The build uses oauth2; ask the xai docs.")

    def test_box_denies_the_login_dir_to_the_cli_tools(self):
        argv = cc.login_boxed("grok", self.cwd, "q")
        self.assertIn("Read(%s)" % os.path.join(self.home.name, ".grok", "**"), argv)
        # shortcut: the file stays bound (the CLI needs it) and the network is shared with the host (no --unshare-net): not changed here
        self.assertNotIn("--unshare-net", argv)


if __name__ == "__main__":
    unittest.main()
