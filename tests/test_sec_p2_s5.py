"""Audit S5: /api/login has a global limit over all keys and a bounded attempts dict."""
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, ".."))
import zidos_pager as cc  # noqa: E402
from test_zidos_pager import WebEnv  # noqa: E402
from test_zz_helpers_p2 import raw_req  # noqa: E402


class LoginLimitGlobal(unittest.TestCase):
    def test_rotating_cf_ip_hits_429_and_per_key_limit_stays(self):
        w = WebEnv(self)
        codes = [raw_req(w.srv.port, "POST", "/api/login", [("Host", "x"), ("Cf-Connecting-Ip", "203.0.113.%d" % i)])[0]
                 for i in range(40)]
        self.assertEqual(codes.count(429), 40 - cc.LOGIN_GLOBAL_ATTEMPTS)
        self.assertNotIn(429, codes[:cc.LOGIN_GLOBAL_ATTEMPTS])

    def test_per_key_limit_stays(self):
        w = WebEnv(self)
        same = [w.e.bot.api_login("198.51.100.1", "x")[0] for _ in range(7)]
        self.assertEqual(same[:5], [401] * 5)
        self.assertEqual(same[5:], [429, 429])

    def test_dict_is_bounded(self):
        w = WebEnv(self)
        bot = w.e.bot
        for i in range(cc.LOGIN_KEYS_MAX + 500):
            bot.login_attempts["k%d" % i] = [bot.clock()]
        bot.api_login("1.2.3.4", "x")
        self.assertLessEqual(len(bot.login_attempts), cc.LOGIN_KEYS_MAX + 2)


class ValidTokenBypassesGlobal(unittest.TestCase):
    def test_valid_token_passes_after_global_exhausted(self):
        w = WebEnv(self)
        bot = w.e.bot
        bot.cfg.allowed = {42}
        token = bot.new_login_token(42)
        for i in range(cc.LOGIN_GLOBAL_ATTEMPTS):
            self.assertEqual(bot.api_login("10.0.%d.1" % i, "bad")[0], 401)
        self.assertEqual(bot.api_login("10.9.9.9", "bad")[0], 429)
        st, obj = bot.api_login("10.8.8.8", token)
        self.assertEqual(st, 200)
        self.assertIn("device_token", obj)
