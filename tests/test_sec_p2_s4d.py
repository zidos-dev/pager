"""Audit S4d: the scanned bytes are the sent bytes (snapshot), no symlinked directory on the path, group channel checks
nlink and size twice, detector gaps. Every key below is FAKE."""
import os
import sys
import tempfile
import types
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, ".."))
import zidos_pager as cc  # noqa: E402

SSH = ("-----BEGIN OPENSSH " "PRIVATE KEY-----\nb3BlbnNzaC1rZXktdjEAAAAAFAKEFAKEFAKEFAKE\n"
       "-----END OPENSSH PRIVATE KEY-----\n")
MARK = b"VAULT-MARKER-not-matched-by-regex-0123"
TG = "123456789:" + "A" * 35


class Env(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home = os.path.realpath(self.tmp.name) + "/h"
        os.makedirs(self.home + "/code/p")
        os.makedirs(self.home + "/.vault")
        self.clone = os.path.realpath(self.tmp.name) + "/clone"
        os.makedirs(self.clone + "/docs")

    def put(self, name, data, sub="code/p"):
        p = os.path.join(self.home, sub, name)
        with open(p, "wb") as f:
            f.write(data if isinstance(data, bytes) else data.encode())
        return p

    def served(self, raw):
        f = cc.open_file_ok(raw, self.home)
        if f is None:
            return None
        with f:
            return f.read()

    def group(self, line):
        fake = types.SimpleNamespace(cfg=types.SimpleNamespace(responder_cwd=self.clone))
        return cc.Bot.responder_files(fake, line)

    def group_sent(self, p):
        f = cc._open_group_file(p)
        if f is None:
            return None
        with f:
            return f.read()


class Snapshot(Env):
    def test_same_inode_write_after_scan_owner(self):
        p = self.put("n.txt", "harmless\n" * 50)
        real = cc._scan_content

        def hook(data, ext):
            r = real(data, ext)
            with open(p, "r+b") as w:
                w.write(SSH.encode())
            return r
        with mock.patch.object(cc, "_scan_content", hook):
            data = self.served("~/code/p/n.txt")
        self.assertNotIn(b"PRIVATE KEY", data or b"")

    def test_same_inode_write_after_scan_group(self):
        p = os.path.join(self.clone, "docs", "a.txt")
        with open(p, "w", encoding="utf-8") as f:
            f.write("guide " * 200)
        self.assertEqual(self.group("[[файл: docs/a.txt]]")[1], [p])
        real = cc._scan_content

        def hook(data, ext):
            r = real(data, ext)
            with open(p, "r+b") as w:
                w.write(SSH.encode())
            return r
        with mock.patch.object(cc, "_scan_content", hook):
            data = self.group_sent(p)
        self.assertNotIn(b"PRIVATE KEY", data or b"")


class Directory(Env):
    def test_intermediate_dir_swapped_for_symlink_owner(self):
        self.put("n.txt", "harmless\n")
        self.put("n.txt", MARK, sub=".vault")
        real = cc._open_scanned
        pdir = os.path.join(self.home, "code", "p")

        def swapped(rp, ext=None):
            os.rename(pdir, pdir + "_old")
            os.symlink(os.path.join(self.home, ".vault"), pdir)
            return real(rp, ext)
        with mock.patch.object(cc, "_open_scanned", swapped):
            data = self.served("~/code/p/n.txt")
        self.assertNotIn(MARK, data or b"")

    def test_intermediate_dir_swapped_for_symlink_group(self):
        p = os.path.join(self.clone, "docs", "a.txt")
        with open(p, "w", encoding="utf-8") as f:
            f.write("guide\n")
        vault = os.path.join(self.tmp.name, "vault")
        os.makedirs(vault)
        with open(os.path.join(vault, "a.txt"), "wb") as f:
            f.write(MARK)
        self.assertEqual(self.group("[[файл: docs/a.txt]]")[1], [p])
        os.rename(os.path.join(self.clone, "docs"), os.path.join(self.clone, "docs_old"))
        os.symlink(vault, os.path.join(self.clone, "docs"))
        self.assertIsNone(self.group_sent(p))


class GroupLimits(Env):
    def test_hardlink_refused(self):
        p = os.path.join(self.clone, "docs", "a.txt")
        with open(p, "w", encoding="utf-8") as f:
            f.write("guide\n")
        os.link(p, os.path.join(self.clone, "docs", "b.txt"))
        self.assertEqual(self.group("[[файл: docs/a.txt]]")[1], [])
        self.assertIsNone(self.group_sent(p))

    def test_big_pdf_refused_both_steps(self):
        p = os.path.join(self.clone, "docs", "big.pdf")
        with open(p, "wb") as f:
            f.write(b"%PDF-1.4\n")
            f.truncate(25 * 1024 * 1024)
        self.assertEqual(self.group("[[файл: docs/big.pdf]]")[1], [])
        self.assertIsNone(self.group_sent(p))


class Detector(Env):
    def refused(self, name, text):
        self.put(name, text)
        return cc.file_ok("~/code/p/" + name, self.home) is None

    def test_must_be_refused(self):
        for i, text in enumerate((
                "curl https://api.telegram.org/bot%s/getMe\n" % TG, "TG_%s\n" % TG,
                "github_pat_11ABCDEFG0" + "a" * 70, "rk_live_" + "a" * 24,
                "aws_secret_access_key = wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY",
                'password = "hunter2hunter2"', "api_key: sk-" + "a" * 20, "token=abcdEFGH1234zzzz",
                "tok" "en = eyJhbGciOiJIUzI1NiJ9." "eyJzdWIiOiIxMjM0NTY3ODkwIn0.c2lnbmF0dXJl", "sec" "ret=abc_9f3kQ7zP2mXw")):
            self.assertTrue(self.refused("t%d.txt" % i, text), text)

    def test_must_be_allowed(self):
        for i, text in enumerate((
                ".task-list-item-checkbox { margin: 0 }", "See the risk-assessment-matrix-v2 page.",
                "api_key = settings.api_key_value", "user = User(name=name, password=hashed_password)",
                'token: "${TOKEN_FROM_ENV}"')):
            self.assertFalse(self.refused("c%d.txt" % i, text), text)


if __name__ == "__main__":
    unittest.main()
