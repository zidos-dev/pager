"""TG-4 p.3: the /send retry key and a server restart (fact check, not a wish)."""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import test_zidos_pager as T  # noqa: E402  (Env, mk; its TestCase classes are not imported into this module)

cc = T.cc


class SendKeyRestartTests(unittest.TestCase):
    def test_same_key_after_restart_is_pasted_again(self):
        # shortcut: retry keys live in self._send_keys (memory, TTL 600 s), a restart does not keep them; upgrade = persist keys in the state file
        e = T.Env(self)
        T.mk(e, "a1", "working", 1)
        e.bot.list_sessions(True)
        self.assertEqual(e.bot.api_send(1, "a1", "раз", "K")["ok"], True)
        self.assertEqual(e.bot.api_send(1, "a1", "раз", "K").get("dup"), True)  # the same process still dedups
        self.assertEqual(e.sent, [("a1", "раз")])
        # a restart: a NEW Bot over the same state directory and config
        bot2 = cc.Bot(e.cfg, tg=e.tg, runner=e.runner, tmux=e.bot.tmux, spawn=lambda fn, *a: fn(*a), sleep=lambda s: None)
        bot2.injector = e.inject
        bot2.claude_missing = lambda: False
        bot2.list_sessions(True)
        self.assertEqual(bot2._send_keys, {})  # nothing survived
        r = bot2.api_send(1, "a1", "раз", "K")
        self.assertEqual((r["ok"], r.get("dup")), (True, None))  # actual behaviour: NOT recognised as a retry
        self.assertEqual(e.sent, [("a1", "раз"), ("a1", "раз")])  # the duplicate reaches the session: a retry across a restart pastes twice

    def test_frontend_sends_only_from_the_retry_action(self):
        """The only /send call in the page is sendText(); a silent re-send would need another call site."""
        with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "assets", "webapp", "index.html"), encoding="utf-8") as f:
            html = f.read()
        self.assertEqual(html.count("/send`"), 1)
        self.assertEqual(html.count("sendText(key)"), 1)  # only the toast action passes the retry key


if __name__ == "__main__":
    unittest.main()
