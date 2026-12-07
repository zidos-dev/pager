"""Audit S7: the X-Dev path needs Host 127.0.0.1:port or localhost:port (DNS rebinding)."""
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, ".."))
from test_zidos_pager import WebEnv  # noqa: E402
from test_zz_helpers_p2 import raw_req  # noqa: E402


class DevHostCheck(unittest.TestCase):
    def test_dev_needs_local_host(self):
        w = WebEnv(self)
        w.e.bot.cfg.webapp_dev = True
        p = w.srv.port
        for host, want in (("rebind.attacker.example:%d" % p, 401), ("x", 401), ("127.0.0.1", 401),
                           ("127.0.0.1:%d" % p, 200), ("localhost:%d" % p, 200), ("LOCALHOST:%d" % p, 200)):
            self.assertEqual(raw_req(p, "GET", "/api/sessions", [("Host", host), ("X-Dev", "1")])[0], want, host)

    def test_bearer_path_is_unchanged(self):
        w = WebEnv(self)
        ok = [("Host", "x"), ("Authorization", "Bearer " + w.srv.local_token)]
        self.assertEqual(raw_req(w.srv.port, "GET", "/api/sessions", ok)[0], 200)
