"""Device tokens: the mini-app trades a fresh initData for one, tokens rotate hourly, 30 days sliding, theft kills the chain."""
import os
import sys
import time
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, ".."))
import zidos_pager as cc  # noqa: E402
from test_zidos_pager import WebEnv, device_login, make_init_data  # noqa: E402

NEW = "X-Device-Token-New"


class Rotation(unittest.TestCase):
    def setUp(self):
        self.w = WebEnv(self)
        self.e = self.w.e
        self.devs = self.e.bot.store.data["devices"]

    def get(self, tok, path="/api/sessions"):
        st, _o, r = self.w.req("GET", path, headers={"X-Device-Token": tok}, auth=False)
        return st, r.getheader(NEW)

    def login(self):
        return device_login(self.w, self.e)[1]["device_token"]

    # -- exchange
    def test_fresh_init_data_buys_a_device_token_old_one_does_not(self):
        st, obj, _ = self.w.req("POST", "/api/tg/session", {})
        self.assertEqual(st, 200)
        tok = obj["device_token"]
        self.assertEqual(self.devs[cc.sha256_hex(tok)]["via"], "tg")
        self.assertEqual(self.get(tok)[0], 200)
        old = make_init_data(auth_date=int(time.time()) - 3700)
        self.assertEqual(self.w.req("POST", "/api/tg/session", {}, auth=old)[0], 401)
        self.assertEqual(self.w.req("POST", "/api/tg/session", {}, auth=False)[0], 401)
        self.assertEqual(self.w.req("POST", "/api/tg/session", {}, auth=False, headers={"X-Device-Token": tok})[0], 403)

    def test_mini_app_sessions_are_capped(self):
        for _ in range(cc.TG_DEVICES_MAX + 3):
            self.assertEqual(self.w.req("POST", "/api/tg/session", {})[0], 200)
        self.assertEqual(len([d for d in self.devs.values() if d.get("via") == "tg"]), cc.TG_DEVICES_MAX)

    # -- rotation
    def test_old_token_gets_a_new_one_and_works_in_the_window(self):
        tok = self.login()
        self.assertEqual(self.get(tok), (200, None))
        self.e.t["v"] += cc.ROTATE_AFTER + 1
        st, new = self.get(tok)
        self.assertEqual(st, 200)
        self.assertTrue(new)
        self.assertEqual(self.get(new), (200, None))
        self.e.t["v"] += 20  # inside the 30 s window: the old one still works and gets the same answer, no third record
        self.assertEqual(self.get(tok), (200, new))
        self.assertEqual(len(self.devs), 2)
        self.assertEqual(self.devs[cc.sha256_hex(new)]["label"], self.devs[cc.sha256_hex(tok)]["label"])

    def test_old_token_after_the_window_kills_the_chain(self):
        tok = self.login()
        self.e.t["v"] += cc.ROTATE_AFTER + 1
        new = self.get(tok)[1]
        self.e.t["v"] += cc.ROTATE_GRACE + 1
        self.assertEqual(self.get(new)[0], 200)  # the new token lives on until the old one is replayed
        self.assertEqual(self.get(tok)[0], 401)
        self.assertEqual(self.get(new)[0], 401)
        self.assertEqual(self.devs, {})

    def test_new_token_in_the_window_lives_in_memory_only(self):
        tok = self.login()
        self.e.t["v"] += cc.ROTATE_AFTER + 1
        new = self.get(tok)[1]
        with open(self.e.bot.store.path, encoding="utf-8") as f:
            self.assertNotIn(new, f.read())
        self.assertNotIn("rotated_token", self.devs[cc.sha256_hex(tok)])
        self.assertEqual(cc.ROTATE_GRACE, 30)
        self.e.bot._grace.clear()  # the process restarted inside the window: no token to hand out, but no theft verdict
        self.e.t["v"] += 10
        self.assertEqual(self.get(tok)[0], 401)
        self.assertEqual(self.get(new)[0], 200)  # the chain stays: the client may already hold the new token

    def test_push_subscription_follows_the_device(self):
        tok = self.login()
        self.e.bot.store.data["push"]["https://push.example/a"] = {"uid": 1, "device_hash": cc.sha256_hex(tok), "p256dh": "x",
                                                                   "auth": "y", "created": 1, "fails": 0}
        self.e.t["v"] += cc.ROTATE_AFTER + 1
        new = self.get(tok)[1]
        self.assertEqual(self.e.bot.store.data["push"]["https://push.example/a"]["device_hash"], cc.sha256_hex(new))

    # -- lifetime
    def test_idle_29_days_lives_31_days_does_not(self):
        a, b = self.login(), self.login()
        self.e.t["v"] += 29 * 86400
        self.assertEqual(self.get(a)[0], 200)
        self.e.t["v"] += 2 * 86400
        self.assertEqual(self.get(b)[0], 401)

    def test_daily_use_for_60_days_stays_logged_in(self):
        tok = self.login()
        for _ in range(60):
            self.e.t["v"] += 86400
            st, new = self.get(tok)
            self.assertEqual(st, 200)
            tok = new or tok

    def test_record_without_dates_is_expired(self):
        tok = self.login()
        del self.devs[cc.sha256_hex(tok)]["created"]
        self.assertEqual(self.get(tok)[0], 401)

    # -- sign out
    def test_sign_out_everywhere_kills_rotated_chains(self):
        tok = self.login()
        self.e.t["v"] += cc.ROTATE_AFTER + 1
        new = self.get(tok)[1]
        other = self.login()
        st, obj, _ = self.w.req("POST", "/api/devices/logout", {}, auth=False, headers={"X-Device-Token": new})
        self.assertEqual((st, obj["count"]), (200, 2))
        self.assertEqual(self.devs, {})
        for t in (tok, new, other):
            self.assertEqual(self.get(t)[0], 401)

    def test_devices_list_hides_replaced_tokens(self):
        tok = self.login()
        self.e.t["v"] += cc.ROTATE_AFTER + 1
        self.get(tok)
        text, markup = self.e.bot.devices_view(1)
        self.assertEqual(sum(1 for r in markup["inline_keyboard"] for b in r if b["callback_data"].startswith("dvx:")), 1)

    # -- audit follow-ups
    def test_theft_leaves_a_log_line_and_a_telegram_message_without_the_token(self):
        tok = self.login()
        self.e.t["v"] += cc.ROTATE_AFTER + 1
        new = self.get(tok)[1]
        self.e.t["v"] += cc.ROTATE_GRACE + 1
        self.e.tg.calls.clear()
        lines = []
        with mock.patch.object(cc, "log", lambda m: lines.append(m)):
            self.assertEqual(self.get(tok)[0], 401)
        sent = self.e.tg.of("sendMessage")
        self.assertEqual(len(sent), 1)
        self.assertEqual(sent[0]["chat_id"], 1)
        self.assertIn("iPhone", sent[0]["text"])
        self.assertIn("Выйти", sent[0]["text"])
        log_text = "\n".join(lines)
        self.assertIn(cc.sha256_hex(tok)[:8], log_text)
        for secret in (tok, new, cc.sha256_hex(tok), cc.sha256_hex(new)):
            self.assertNotIn(secret, sent[0]["text"] + log_text)

    def test_telegram_failure_does_not_break_the_request(self):
        tok = self.login()
        self.e.t["v"] += cc.ROTATE_AFTER + 1
        self.get(tok)
        self.e.t["v"] += cc.ROTATE_GRACE + 1
        with mock.patch.object(self.e.tg, "send", side_effect=cc.TGError("down")):
            self.assertEqual(self.get(tok)[0], 401)

    def test_plain_expiry_and_sign_out_send_no_message(self):
        tok = self.login()
        self.e.tg.calls.clear()
        self.e.t["v"] += 31 * 86400
        self.assertEqual(self.get(tok)[0], 401)
        self.assertEqual(self.e.tg.of("sendMessage"), [])

    def test_chain_has_an_absolute_180_days(self):
        tok = self.login()
        for day in range(179):
            self.e.t["v"] += 86400
            st, new = self.get(tok)
            self.assertEqual(st, 200, day)
            tok = new or tok
        self.e.t["v"] += 2 * 86400
        self.e.tg.calls.clear()
        self.assertEqual(self.get(tok)[0], 401)
        self.assertEqual(self.devs, {})
        self.assertEqual(self.e.tg.of("sendMessage"), [])  # an expiry, not theft

    def test_tg_cap_evicts_by_last_seen(self):
        toks = []
        for _ in range(cc.TG_DEVICES_MAX):
            self.e.t["v"] += 400
            toks.append(self.w.req("POST", "/api/tg/session", {})[1]["device_token"])
        self.e.t["v"] += 400
        st, new = self.get(toks[0])  # the first one is in use now (and rotated: it is an hour old)
        self.assertEqual(st, 200)
        self.e.t["v"] += 400
        fresh = self.w.req("POST", "/api/tg/session", {})[1]["device_token"]
        self.assertEqual(self.get(new or toks[0])[0], 200)
        self.assertEqual(self.get(toks[1])[0], 401)  # the idlest went
        self.assertEqual(self.get(fresh)[0], 200)

    def test_devices_button_survives_a_rotation(self):
        tok = self.login()
        shown = next(h for h in self.devs if True)
        self.e.t["v"] += cc.ROTATE_AFTER + 1
        new = self.get(tok)[1]
        self.e.bot.handle_update(self.e.cb("dvx:" + shown[:16], mid=44))
        self.assertEqual(self.devs, {})
        self.assertEqual(self.get(new)[0], 401)
