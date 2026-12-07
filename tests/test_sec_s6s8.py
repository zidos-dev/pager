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
from test_zidos_pager import SID, TOKEN, FakeSdk, WebEnv, make_init_data, perm_req, sdk_env  # noqa: E402


class EverywhereCard(unittest.TestCase):
    """The mini-app's «Everywhere» (option 4) writes a durable allow rule: it waits for «Allow» in Telegram."""

    def setUp(self):
        self.fake = FakeSdk(self)
        self.fake.sessions[SID] = self.fake.session(state="blocked", pending=[perm_req()])
        self.e = sdk_env(self, self.fake)
        self.path = cc.perms_path(self.e.cfg)
        self.e.tg.calls.clear()

    def rules(self):
        return cc.perms_read(self.path)["sessions"]["allow"]

    def ask(self):
        st, obj = self.e.bot.api_perm(1, SID, {"option": 4, "req": "r-00000001"})
        self.assertEqual(st, 202)
        self.assertEqual(self.rules(), [])
        self.assertEqual(self.fake.calls("session.answer"), [])
        self.assertIn("allow +: Bash(ls:*)", json.dumps(self.e.tg.of("sendMessage")[-1], ensure_ascii=False))
        return obj["confirm"]

    def test_allow_writes_the_rule_and_answers(self):
        cid = self.ask()
        self.e.bot.handle_update(self.e.cb("cf:%s:y" % cid))
        self.assertEqual(self.rules(), ["Bash(ls:*)"])
        self.assertEqual([p["decision"] for p in self.fake.calls("session.answer")], ["allow"])

    def test_deny_does_nothing(self):
        cid = self.ask()
        self.e.bot.handle_update(self.e.cb("cf:%s:n" % cid))
        self.assertEqual(self.rules(), [])
        self.assertEqual(self.fake.calls("session.answer"), [])

    def test_closed_request_is_refused_after_allow(self):
        cid = self.ask()
        self.fake.sessions[SID]["pending"] = []
        self.e.bot.handle_update(self.e.cb("cf:%s:y" % cid))
        self.assertEqual(self.rules(), [])
        self.assertEqual(self.fake.calls("session.answer"), [])

    def test_one_time_options_need_no_confirmation(self):
        self.assertEqual(self.e.bot.api_perm(1, SID, {"option": 1, "req": "r-00000001"})[0], 200)
        self.assertEqual(self.rules(), [])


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
        self.set_pol(mode="edits")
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

    # -- any widening of the policy asks (P1-1)
    def pol(self, target="sessions"):
        return self.w.req("GET", "/api/perms")[1][target]

    def post_pol(self, target="sessions", **kw):
        return self.w.req("POST", "/api/perms", dict(kw, target=target))

    def set_pol(self, target="sessions", **kw):
        cid = self.post_pol(target, **kw)
        if cid[0] == 202:
            self.press(cid[1]["confirm"], "y")
        self.assertEqual(self.pol(target), dict({"mode": "ask", "allow": [], "deny": []}, **kw))

    def test_widening_asks_and_changes_nothing_until_allowed(self):
        cases = [
            ({"mode": "ask", "allow": ["Bash"]}, {}),  # new allow rule
            ({"mode": "ask", "allow": ["Write"]}, {}),
            ({"mode": "ask", "allow": ["Bash(sh:*)"]}, {}),
            ({"mode": "ask", "allow": [], "deny": []}, {"deny": ["Bash(rm:*)"]}),  # a deny rule goes away
            ({"mode": "edits"}, {}),  # mode toward fewer questions
            ({"mode": "all"}, {"mode": "edits"}),
        ]
        for want, start in cases:
            for target in ("sessions", "chat"):
                if target == "chat" and want["mode"] == "all":
                    continue
                with self.subTest(want=want, start=start, target=target):
                    self.set_pol(target, **dict({"mode": "ask", "allow": [], "deny": []}, **start))
                    before = self.pol(target)
                    st, obj, _ = self.post_pol(target, **dict({"allow": [], "deny": []}, **want))
                    self.assertEqual(st, 202)
                    self.assertEqual(self.pol(target), before)
                    self.press(obj["confirm"], "y")
                    self.assertEqual(self.pol(target)["mode"], want["mode"])
                    self.set_pol(target, mode="ask")

    def test_narrowing_and_same_policy_go_through(self):
        self.set_pol(mode="edits", allow=["Read", "Bash(ls:*)"], deny=["Bash(rm:*)"])
        n = len(self.asks())
        for body in ({"mode": "ask", "allow": ["Read", "Bash(ls:*)"], "deny": ["Bash(rm:*)"]},  # stricter mode
                     {"mode": "ask", "allow": ["Read"], "deny": ["Bash(rm:*)", "Write"]}):  # less allow, more deny
            self.assertEqual(self.post_pol(**body)[0], 200)
        self.assertEqual(self.post_pol(mode="ask", allow=["Read"], deny=["Bash(rm:*)", "Write"])[0], 200)  # unchanged
        self.assertEqual(len(self.asks()), n)

    def test_mixed_change_asks(self):
        self.set_pol(mode="edits", allow=["Read"], deny=[])
        st, _o, _ = self.post_pol(mode="ask", allow=["Bash"], deny=[])  # mode narrows, allow widens
        self.assertEqual(st, 202)
        self.assertEqual(self.pol()["mode"], "edits")

    def test_new_allow_rule_asks_even_if_in_deny(self):
        self.set_pol(mode="ask", allow=[], deny=["Bash"])
        self.assertEqual(self.post_pol(mode="ask", allow=["Bash"], deny=["Bash"])[0], 202)

    def test_stale_base_is_refused_on_allow(self):
        self.set_pol(mode="ask", allow=[], deny=[])
        cid = self.post_pol(mode="edits")[1]["confirm"]  # asks: base = ask
        path = cc.perms_path(self.e.cfg)
        with cc.perms_lock(path):  # the stored policy narrows meanwhile
            pol = cc.perms_read(path, strict=True)
            pol["sessions"]["deny"] = ["Bash(rm:*)"]
            cc.perms_write(path, pol)
        self.e.tg.calls.clear()
        self.press(cid, "y")
        self.assertEqual(self.pol()["mode"], "ask")
        self.assertIn("Политика изменилась", json.dumps(self.e.tg.of("editMessageText"), ensure_ascii=False))

    def test_prompts_show_the_substance(self):
        st, obj, _ = self.post_pol(mode="edits", allow=["Bash(sh:*)"])
        txt = json.dumps(self.asks()[-1], ensure_ascii=False)
        for want in ("sessions", "allow +: Bash(sh:*)", "mode: ask -> edits"):
            self.assertIn(want, txt)
        link = os.path.join(self.e.cfg.home, "code", "lnk")
        os.makedirs(os.path.dirname(link))
        os.symlink(self.out, link)
        self.w.req("POST", "/api/new", {"text": "do it", "cwd": link, "model": "opus"})
        txt = json.dumps(self.asks()[-1], ensure_ascii=False)
        self.assertIn(os.path.realpath(self.out), txt)
        self.assertIn("opus", txt)
        self.w.req("POST", "/api/bots/save", {"slug": "zzslug", "token": "123:SECRETTOKEN", "model": "mm"})
        txt = json.dumps(self.asks()[-1], ensure_ascii=False)
        self.assertIn("zzslug", txt)
        self.assertNotIn("SECRETTOKEN", txt)

    def test_pending_limit_and_logout_clears(self):
        for _ in range(cc.CONFIRM_MAX):
            self.assertEqual(self.post_new(self.out)[0], 202)
        n = len(self.asks())
        self.assertEqual(self.post_new(self.out)[0], 429)
        self.assertEqual(len(self.asks()), n)
        cid = next(iter(self.e.bot._confirms))
        self.assertEqual(self.w.req("POST", "/api/devices/logout", {})[0], 200)
        self.press(cid, "y")
        self.assertEqual(self.started(), [])
        self.assertEqual(self.post_new(self.out)[0], 202)
