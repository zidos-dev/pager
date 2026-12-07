"""Audit S6: initData lives 1 h, /f/ links have their own key. Audit S8: dangerous mini-app actions need «Allow» in Telegram."""
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, ".."))
import zidos_pager as cc  # noqa: E402
from test_zidos_pager import TOKEN, WebEnv, make_init_data  # noqa: E402


class S6(unittest.TestCase):
    def test_init_data_lives_one_hour(self):
        now = 1_800_000_000
        self.assertIsNotNone(cc.verify_init_data(make_init_data(auth_date=now - 59 * 60), TOKEN, now))
        self.assertIsNone(cc.verify_init_data(make_init_data(auth_date=now - 61 * 60), TOKEN, now))

    def test_old_init_data_is_401_over_http(self):
        w = WebEnv(self)
        old = make_init_data(auth_date=int(w.e.bot.clock()) - 3 * 3600)
        import time
        old = make_init_data(auth_date=int(time.time()) - 3 * 3600)
        self.assertEqual(w.req("GET", "/api/sessions", auth=old)[0], 401)
        self.assertEqual(w.req("GET", "/api/sessions")[0], 200)

    def test_file_links_use_their_own_key(self):
        e = WebEnv(self).e
        bot, now = e.bot, e.bot.clock()
        self.assertIsNone(bot.file_for_token(cc.make_file_token(__file__, bot.cfg.token, now)))
        key = bot.file_key()
        self.assertNotEqual(key, bot.cfg.token)
        self.assertEqual(bot.file_key(), key)
        self.assertEqual(bot.store.data["file_key"], key)
        self.assertEqual(len(key), 64)
        with open(os.path.join(bot.cfg.home, "f.txt"), "w") as f:
            f.write("x")
        path = os.path.join(bot.cfg.home, "f.txt")
        self.assertEqual(bot.file_for_token(cc.make_file_token(path, key, now)), path)
