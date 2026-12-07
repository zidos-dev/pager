"""Audit S6: initData lives 1 h, /f/ links have their own key. Audit S8: dangerous mini-app actions need «Allow» in Telegram."""
import json
import os
import shutil
import sys
import tempfile
import unittest
from unittest import mock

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


class S8(unittest.TestCase):
    def setUp(self):
        self.w = WebEnv(self)
        self.e = self.w.e
        self.out = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.out, True)
        self.e.tg.calls.clear()

    def asks(self):
        return [m for m in self.e.tg.of("sendMessage") if "cf:" in json.dumps(m.get("reply_markup", {}))]

    def press(self, cid, answer):
        self.e.bot.handle_update(self.e.cb("cf:%s:%s" % (cid, answer)))

    def post_new(self, cwd):
        return self.w.req("POST", "/api/new", {"text": "task", "cwd": cwd})

    def started(self):
        return [r for r in self.e.runs if "--bg" in r[0]]

    def test_new_outside_code_needs_allow(self):
        st, obj, _ = self.post_new(self.out)
        self.assertEqual(st, 202)
        self.assertEqual(len(self.asks()), 1)
        self.assertEqual(self.started(), [])
        self.press(obj["confirm"], "y")
        self.assertEqual(len(self.started()), 1)
        self.press(obj["confirm"], "y")  # single use
        self.assertEqual(len(self.started()), 1)

    def test_new_deny_and_expiry(self):
        cid = self.post_new(self.out)[1]["confirm"]
        self.press(cid, "n")
        self.press(cid, "y")
        self.assertEqual(self.started(), [])
        cid = self.post_new(self.out)[1]["confirm"]
        self.e.t["v"] += 301
        self.press(cid, "y")
        self.assertEqual(self.started(), [])

    def test_new_inside_code_runs_at_once_default_home_asks(self):
        inside = os.path.join(self.e.cfg.home, "code", "p")
        os.makedirs(inside)
        self.assertEqual(self.post_new(inside)[0], 200)
        self.assertEqual(self.asks(), [])
        self.e.cfg.default_cwd = self.e.cfg.home  # unset CC_DEFAULT_CWD = the home directory: not a free pass
        self.assertEqual(self.w.req("POST", "/api/new", {"text": "x"})[0], 202)

    def test_perms_all_needs_allow_others_do_not(self):
        self.assertEqual(self.w.req("POST", "/api/perms", {"target": "sessions", "mode": "edits"})[0], 200)
        st, obj, _ = self.w.req("POST", "/api/perms", {"target": "sessions", "mode": "all"})
        self.assertEqual(st, 202)
        self.assertEqual(self.w.req("GET", "/api/perms")[1]["sessions"]["mode"], "edits")
        self.press(obj["confirm"], "n")
        self.assertEqual(self.w.req("GET", "/api/perms")[1]["sessions"]["mode"], "edits")
        cid = self.w.req("POST", "/api/perms", {"target": "sessions", "mode": "all"})[1]["confirm"]
        self.press(cid, "y")
        self.assertEqual(self.w.req("GET", "/api/perms")[1]["sessions"]["mode"], "all")

    def test_bots_changes_need_allow_reading_does_not(self):
        self.assertEqual(self.w.req("GET", "/api/bots")[0], 200)
        self.assertEqual(self.asks(), [])
        calls = []
        with mock.patch.dict(cc.BOTS_ACTIONS, {"remove": lambda cfg, body: calls.append(body) or {"ok": True}}):
            st, obj, _ = self.w.req("POST", "/api/bots/remove", {"slug": "x"})
            self.assertEqual((st, calls), (202, []))
            self.press(obj["confirm"], "n")
            self.assertEqual(calls, [])
            cid = self.w.req("POST", "/api/bots/remove", {"slug": "x"})[1]["confirm"]
            self.press(cid, "y")
        self.assertEqual(calls, [{"slug": "x"}])

    def test_sign_out_everywhere_keeps_other_users_devices(self):
        devs = self.e.bot.store.data["devices"]
        for h, uid in (("a", 1), ("b", 1), ("c", 7)):
            devs[h] = {"uid": uid, "created": 0, "last_seen": 0}
        st, obj, _ = self.w.req("POST", "/api/devices/logout", {})
        self.assertEqual((st, obj["count"]), (200, 2))
        self.assertEqual(list(devs), ["c"])
        self.assertEqual(self.w.req("GET", "/api/devices/logout")[0], 405)
