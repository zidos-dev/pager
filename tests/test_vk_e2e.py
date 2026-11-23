"""The real adapter on a fake board, driven through the real Pager bot and router."""
import asyncio
import os
import sys
import tempfile
import threading
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import vk_runner  # noqa: E402
import zidos_pager as cc  # noqa: E402
from test_vk_runner import Board  # noqa: E402
from test_zidos_pager import Env, FakeSdk, buttons  # noqa: E402

AID = "aaaaaaaa-0000-4000-8000-000000000001"


class Stand:
    def __init__(self, tc):
        self.loop = asyncio.new_event_loop()
        threading.Thread(target=self.loop.run_forever, daemon=True).start()
        self.td = tempfile.TemporaryDirectory()
        self.sock = os.path.join(self.td.name, "vk.sock")
        self.board = Board()
        self.do(self.board.start())
        self.runner = None
        tc.addCleanup(self.close)

    def do(self, coro):
        return asyncio.run_coroutine_threadsafe(coro, self.loop).result(10)

    def on_loop(self, fn, *a):
        async def run():
            return fn(*a)
        return self.do(run())

    def start_runner(self):
        self.runner = vk_runner.Runner(self.sock, "http://127.0.0.1:%d" % self.board.port,
                                       verify_timeout=0.6, retry=(0.05, 0.2), recheck=60)
        self.do(self.runner.start())

    def stop_runner(self):
        self.do(self.runner.close())
        self.runner = None

    def close(self):
        if self.runner:
            self.stop_runner()
        self.do(self.board.stop())
        self.loop.call_soon_threadsafe(self.loop.stop)
        self.td.cleanup()


def until(pred, t=5):
    end = time.monotonic() + t
    while time.monotonic() < end:
        if pred():
            return True
        time.sleep(0.02)
    return False


class EndToEnd(unittest.TestCase):
    def setUp(self):
        self.st = Stand(self)
        self.st.start_runner()
        self.assertTrue(until(lambda: self.st.runner.board))
        self.e = Env(self)
        self.main = FakeSdk(self)
        self.main.sessions = {}
        self.vk = cc.SdkClient(self.st.sock)
        self.e.bot.sdk = cc.SdkRouter(cc.SdkClient(self.main.path), self.vk)
        self.stop = threading.Event()
        self.e.bot.stop_event = self.stop
        self.addCleanup(self.stop.set)
        threading.Thread(target=self.e.bot.vk_watch, daemon=True).start()
        self.assertTrue(until(lambda: self.st.runner.subscribers))

    def card(self):
        return next((r for r in self.e.bot.sdk_perms().values() if not r.get("closed")), None)

    def open(self, cmd="git status"):
        self.st.on_loop(self.st.board.add, AID, *(), )if cmd is None else self.st.on_loop(lambda: self.st.board.add(AID, cmd=cmd))
        self.assertTrue(until(lambda: self.card() is not None), "no card")
        return self.card()

    def press(self, rec, action):
        qmap = self.e.bot.store.data.get("qmap", {})
        n = next(k for k, v in qmap.items() if v[2] == rec["req"] and v[3] == action)
        self.e.bot.sdk_perm_press(rec["chat"], rec.get("mid"), n)

    def test_card_shows_the_command_and_session_name(self):
        rec = self.open()
        self.assertTrue(rec["verified"])
        self.assertIn("git status", rec["desc"])
        self.assertIn("Task one", rec["name"])
        self.assertEqual([b["text"] for b in buttons(self.e.bot.sdk_perm_markup(rec["chat"], rec))],
                         [cc._t("✅ Allow"), cc._t("✖ Deny")])

    def test_allow_posts_the_exact_body_and_closes(self):
        rec = self.open()
        self.press(rec, "allow")
        self.assertEqual(self.st.board.posts[0][1]["status"], {"status": "approved"})
        self.assertEqual(len(self.st.board.posts), 1)
        self.assertTrue(rec["closed"])

    def test_deny_posts_denied_and_closes(self):
        rec = self.open()
        self.press(rec, "deny")
        self.assertEqual(self.st.board.posts[0][1]["status"]["status"], "denied")
        self.assertTrue(rec["closed"])

    def test_answer_on_the_board_closes_the_card(self):
        rec = self.open()
        self.st.on_loop(self.st.board.remove, AID)
        self.assertTrue(until(lambda: rec["closed"]))
        self.assertEqual(self.st.board.posts, [])

    def test_adapter_restart_keeps_the_open_card_answerable(self):
        rec = self.open()
        self.st.stop_runner()
        self.e.bot.sdk_reconcile()
        self.assertFalse(rec["closed"])
        self.st.start_runner()
        for _ in range(20):  # reconcile right through the window while the adapter re-reads the request
            self.e.bot.sdk_reconcile()
            self.assertFalse(rec["closed"])
            time.sleep(0.02)
        self.assertTrue(until(lambda: self.st.runner.reqs and not self.st.runner.settling))
        self.e.bot.sdk_reconcile()
        self.assertFalse(rec["closed"])
        self.press(rec, "deny")
        self.assertEqual(len(self.st.board.posts), 1)

    def test_no_log_entry_means_no_allow_anywhere(self):
        self.st.on_loop(lambda: self.st.board.add(AID))
        self.assertTrue(until(lambda: self.card() is not None))
        rec = self.card()
        self.assertFalse(rec["verified"])
        self.assertEqual([b["text"] for b in buttons(self.e.bot.sdk_perm_markup(rec["chat"], rec))], [cc._t("✖ Deny")])
        with self.assertRaises(cc.HerdrError) as c:
            self.e.bot.sdk.call("session.answer", {"id": rec["sid"], "req": rec["req"], "decision": "allow"})
        self.assertEqual(c.exception.code, "unverified")
        self.assertEqual(self.st.board.posts, [])


if __name__ == "__main__":
    unittest.main()
