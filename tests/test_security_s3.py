"""Security audit 2026-12-07 (NEON-VERIFY): P0-2 clone secrets in denyRead, P1-1 auto-approve limits, P1-2 Bash deny parsing, P1-6 hist toast."""
import os
import re
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, ".."))
import sdk_runner as sr  # noqa: E402
from test_zidos_pager import responder_env  # noqa: E402


class CloneSecretsDenyRead(unittest.TestCase):
    def test_real_secret_paths_are_in_denyread(self):
        with tempfile.TemporaryDirectory() as d:
            os.makedirs(os.path.join(d, ".git"))
            os.makedirs(os.path.join(d, "app", "sub"))
            names = [".env", ".env.local", "deploy.key", os.path.join("app", "sub", "tls.pem"), os.path.join(".git", "config")]
            for n in names + ["README.md"]:
                open(os.path.join(d, n), "w").close()
            root = os.path.realpath(d)
            for write in (False, True):
                fs = sr.chat_sandbox(d, write=write)["filesystem"]
                self.assertEqual(fs["denyRead"][0], "/")
                self.assertIn(root, fs["allowRead"])
                for n in names:
                    self.assertIn(os.path.join(root, n), fs["denyRead"], n)
                self.assertNotIn(os.path.join(root, "README.md"), fs["denyRead"])


class AutoSafeInstructionFiles(unittest.TestCase):
    def test_instruction_files_and_new_toplevel_files_ask(self):
        e, _ = responder_env(self)
        root = e.tmp.name
        os.makedirs(os.path.join(root, "src"))
        open(os.path.join(root, "main.py"), "w").close()
        ok = lambda tool, p: e.bot.responder_auto_safe({"tool": tool, "input": {"file_path": p}})
        for p in ("CLAUDE.md", "claude.MD", "src/Claude.md", "sub/CLAUDE.md", ".claude/settings.json", "new_top.txt"):
            for tool in ("Write", "Edit"):
                self.assertFalse(ok(tool, p), (tool, p))
        self.assertFalse(e.bot.responder_auto_safe({"tool": "NotebookEdit", "input": {"notebook_path": "CLAUDE.md"}}))
        self.assertTrue(ok("Write", "src/new.py"))  # a new file below the top level
        self.assertTrue(ok("Edit", "main.py"))  # an existing top-level file
        self.assertTrue(ok("Read", "CLAUDE.md"))  # reading is not editing


class BashDenyParsing(unittest.TestCase):
    POL = {"mode": "all", "allow": [], "deny": ["Bash(rm:*)"]}

    def run_cmd(self, cmd):
        return sr.perm_decide(self.POL, "Bash", {"command": cmd}, "/tmp", False)[0]

    def test_bypasses_are_denied_or_asked(self):
        self.assertIsNone(self.run_cmd("echo \"'\" $(rm -rf /tmp/x) \"'\""))  # a substitution is not read: ask, never mode:all
        self.assertEqual(self.run_cmd('/bin/rm "a;b" /target'), "deny")
        self.assertEqual(self.run_cmd("echo ok; /usr/bin/rm x"), "deny")
        self.assertIsNone(self.run_cmd("echo \"$(rm x)\""))
        self.assertIsNone(self.run_cmd('echo "unbalanced'))  # unreadable: ask

    def test_ansi_c_quotes_and_comments_do_not_allow(self):
        for c in ("echo $'\\'' ; rm -rf /tmp/x", "echo a #'; rm x", "echo $'a'", "ls #x\nrm y"):
            self.assertNotEqual(self.run_cmd(c), "allow", c)
        self.assertEqual(self.run_cmd("ls # note"), "allow")

    def test_plain_commands_still_allow(self):
        for c in ("ls -la", 'echo "a;b"', "git status | head", "echo 'it' && ls", "echo '$(x)'", "grep -r 'a;b' ."):
            self.assertEqual(self.run_cmd(c), "allow", c)


class GrokGuestNeverBoxed(unittest.TestCase):
    """S2: a guest of a grok or gemini bot goes to the sdk runner; the login file is bound only into the owner's box."""
    def case(self, uid, engine="grok"):
        import subprocess
        from unittest import mock
        import zidos_pager as cc
        from test_zidos_pager import gmsg
        e, fake = responder_env(self)
        e.bot.cfg.responder_engine = engine
        e.bot.cfg.allowed = {1}
        boxed = []
        e.bot._spawn = lambda fn, *a: fn(*a)
        with mock.patch.object(cc, "login_boxed", lambda *a, **k: boxed.append(a) or ["true"]), \
                mock.patch.object(cc.subprocess, "run", lambda c, **k: subprocess.CompletedProcess(c, 0, "ok", "")):
            e.bot.handle_update(gmsg("@cctg_bot вопрос", uid=uid))
        return fake, boxed

    def test_guest_goes_to_sdk_and_no_box_is_built(self):
        fake, boxed = self.case(777)
        self.assertEqual(boxed, [])
        starts = fake.calls("session.start")
        self.assertEqual(len(starts), 1)
        self.assertFalse(starts[0]["write"])

    def test_owner_still_goes_to_grok(self):
        fake, boxed = self.case(1)
        self.assertEqual([b[0] for b in boxed], ["grok"])
        self.assertEqual(fake.calls("session.start"), [])

    def test_gemini_guest_goes_to_sdk_owner_to_gemini(self):
        fake, boxed = self.case(777, "gemini")
        self.assertEqual(boxed, [])
        self.assertEqual(len(fake.calls("session.start")), 1)
        fake, boxed = self.case(1, "gemini")
        self.assertEqual([b[0] for b in boxed], ["gemini"])

    def test_only_owner_kind_reaches_a_login_engine(self):
        e, _ = responder_env(self)
        for eng in ("grok", "gemini"):
            e.bot.cfg.responder_engine = eng
            for kind in ("guest", "trusted"):
                e.bot.responder_kind = lambda rec, k=kind: k
                self.assertEqual(e.bot.responder_engine_for({"from": 5}), "sdk", (eng, kind))
            e.bot.responder_kind = lambda rec: "owner"
            self.assertEqual(e.bot.responder_engine_for({"from": 1}), eng)


class HistToast(unittest.TestCase):
    def test_hist_handler_keeps_t_function(self):
        with open(os.path.join(HERE, "..", "assets", "webapp", "index.html"), encoding="utf-8") as f:
            src = f.read()
        self.assertNotRegex(src, r"\bt = e\.target\.closest\(\"\[data-tg\]\"\)")


if __name__ == "__main__":
    unittest.main()
