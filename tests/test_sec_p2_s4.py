"""Audit S4: file_ok refuses files owned by another OS user (/tmp is shared)."""
import os
import sys
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, ".."))
import zidos_pager as cc  # noqa: E402


class ForeignOwner(unittest.TestCase):
    def test_own_file_ok_foreign_uid_refused_and_symlink_does_not_help(self):
        with tempfile.TemporaryDirectory() as home:
            os.makedirs(os.path.join(home, "code", "p"))
            f = os.path.join(home, "code", "p", "a.txt")
            with open(f, "w") as fh:
                fh.write("x")
            os.symlink(f, os.path.join(home, "code", "p", "ln.txt"))
            self.assertIsNotNone(cc.file_ok("~/code/p/a.txt", home))
            with mock.patch("zidos_pager.os.getuid", return_value=os.getuid() + 1):
                self.assertIsNone(cc.file_ok("~/code/p/a.txt", home))
                self.assertIsNone(cc.file_ok("~/code/p/ln.txt", home))


class SecretContent(unittest.TestCase):
    def test_secret_config_refused_plain_files_ok(self):
        with tempfile.TemporaryDirectory() as home:
            d = os.path.join(home, "code", "p")
            os.makedirs(d)
            files = {"config.json": '{"api_key": "sk-live-FAKEFAKEFAKE1234"}', "package.json": '{"name": "x", "version": "1"}',
                     "README.md": "# x\nrun make\n", "shot.png": b"\x89PNG\r\n\x1a\n\0\0\0\rIHDR", ".env.local": "FOO=1",
                     "ok.toml": "password = 'hunter2hunter2'"}
            for n, c in files.items():
                with open(os.path.join(d, n), "wb") as fh:
                    fh.write(c if isinstance(c, bytes) else c.encode())
            ok = lambda n: cc.file_ok("~/code/p/" + n, home)  # noqa: E731
            self.assertIsNone(ok("config.json"))
            self.assertIsNone(ok("ok.toml"))
            for n in ("package.json", "README.md", "shot.png"):
                self.assertIsNotNone(ok(n), n)

    def test_audit_bypasses_refused_fail_closed(self):
        """Audit 881e626 probes: any text file is scanned whole; unknown binary and oversize text are refused."""
        secret = '{"api_key": "sk-live-XXXXXXXXXXXXXXXXXXXXXXXX"}'
        with tempfile.TemporaryDirectory() as home:
            d = os.path.join(home, "code", "p")
            os.makedirs(d)
            files = {"config": secret, "creds.txt": "token: ghp_" + "X" * 36 + "\n",
                     "big.json": " " * (300 * 1024) + secret, "app.py": 'KEY = "sk-live-XXXXXXXXXXXXXXXXXXXXXXXX"\n',
                     "huge.log": "a" * (cc.SEND_TEXT_MAX + 10), "out.zip": b"PK\x03\x04\0\0", "blob.bin": b"\0\1\2",
                     "notes.txt": "plain words only\n", "clip.mp4": b"\0\0\0\x18ftypmp42"}
            for n, c in files.items():
                with open(os.path.join(d, n), "wb") as fh:
                    fh.write(c if isinstance(c, bytes) else c.encode())
            os.symlink(os.path.join(d, "config"), os.path.join(d, "innocent.md"))
            ok = lambda n: cc.file_ok("~/code/p/" + n, home)  # noqa: E731
            for n in ("config", "creds.txt", "big.json", "app.py", "huge.log", "out.zip", "blob.bin", "innocent.md"):
                self.assertIsNone(ok(n), n)
            for n in ("notes.txt", "clip.mp4"):
                self.assertIsNotNone(ok(n), n)
