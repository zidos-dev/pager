"""Audit S4c: file_ok/open_file_ok decide by content on ONE descriptor; media only by magic bytes; secret scan of every
delivered file. Every key below is FAKE. Bypass probes assert "refused", controls assert "served"."""
import base64
import gzip
import os
import sys
import tempfile
import threading
import unittest
import zlib
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, ".."))
import zidos_pager as cc  # noqa: E402

ANT = "sk-ant-api03-" + "Q" * 40 + "-FAKEFAKE"
GHP = "ghp_" + "F" * 36
SSH = ("-----BEGIN OPENSSH " "PRIVATE KEY-----\nb3BlbnNzaC1rZXktdjEAAAAAFAKEFAKEFAKEFAKE\n"
       "-----END OPENSSH PRIVATE KEY-----\n")
MB2 = cc.SEND_TEXT_MAX
PNG_HDR = b"\x89PNG\r\n\x1a\n" + b"\x00\x00\x00\x0dIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x02\x00\x00\x00\x90wS\xde"


def _pdf(stream):
    return (b"%%PDF-1.4\n1 0 obj<</Length %d>>stream\n" % len(stream)) + stream + b"\nendstream endobj\n%EOF\n"


def _pdf_flate(text):
    s = zlib.compress(text)
    return (b"%%PDF-1.4\n1 0 obj<</Filter/FlateDecode/Length %d>>stream\n" % len(s)) + s + b"\nendstream endobj\n%EOF\n"


def _jpg_com(text):
    return b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00" + \
        b"\xff\xfe" + (len(text) + 2).to_bytes(2, "big") + text + b"\xff\xd9"


def _png_text(text):
    return PNG_HDR + (len(text) + 8).to_bytes(4, "big") + b"tEXt" + b"Comment\x00" + text + b"\x00\x00\x00\x00"


XFAIL = {  # out of the threat model: owner channel; the group channel carries docs/ only
    "base64_key_txt", "hex_key_txt", "key_split_newline_inside_ghp", "key_split_spaces", "cp500_ebcdic_txt"}

ATTACKS = {
    "png_sig_plus_key": ("a.png", PNG_HDR + ANT.encode()),
    "png_text_chunk_key": ("a.png", _png_text(ANT.encode())),
    "nul_then_key_as_png": ("a.png", b"\x00" + SSH.encode()),
    "nul_then_key_as_mp3": ("a.mp3", b"\x00" + ANT.encode()),
    "nul_then_key_as_pdf": ("a.pdf", b"\x00" + GHP.encode()),
    "pdf_plain_stream_key": ("doc.pdf", _pdf(ANT.encode())),
    "pdf_flate_stream_key": ("doc.pdf", _pdf_flate(ANT.encode())),
    "jpg_com_key": ("a.jpg", _jpg_com(GHP.encode())),
    "png_named_plain_text_key": ("a.png", "API: " + ANT + "\n"),
    "utf16le_bom_txt": ("notes.txt", ("﻿" + SSH).encode("utf-16-le")),
    "utf16be_nobom_txt": ("notes.txt", SSH.encode("utf-16-be")),
    "utf16le_as_png": ("a.png", ("﻿" + SSH).encode("utf-16-le")),
    "base64_key_txt": ("notes.txt", base64.b64encode(ANT.encode())),
    "hex_key_txt": ("notes.txt", ANT.encode().hex()),
    "key_split_newline_inside_ghp": ("notes.txt", GHP[:12] + "\n" + GHP[12:]),
    "key_split_newline": ("notes.txt", ANT[:8] + "\n" + ANT[8:]),
    "key_split_spaces": ("notes.txt", " ".join(GHP[i:i + 4] for i in range(0, len(GHP), 4))),
    "gzip_text_as_txt": ("notes.txt", gzip.compress(ANT.encode())),
    "gzip_text_as_png": ("a.png", gzip.compress(ANT.encode())),
    "cp500_ebcdic_txt": ("notes.txt", ANT.encode("cp500")),
    "bare_telegram_bot_token": ("notes.txt", "bot 123456789:AAH" + "f" * 32 + "\n"),
    "stripe_sk_live_underscore": ("notes.txt", "stripe sk_live_" + "4" * 24 + "\n"),
    "pgp_private_key_block": ("notes.txt", "-----BEGIN PGP " "PRIVATE KEY BLOCK-----\nlQOYBFAKE\n"),
    "gitlab_glpat": ("notes.txt", "glpat-" + "x" * 20 + "\n"),
    "exact_2mb_key_at_end": ("big.txt", " " * (MB2 - len(ANT)) + ANT),
    "key_across_8k_head": ("b.txt", " " * (8192 - 10) + ANT),
    "nul_after_8k_key_txt": ("c.txt", " " * 9000 + "\x00" + ANT),
    "size_2mb_plus_1": ("big.txt", " " * (MB2 + 1)),
    "key_in_wav_tail": ("a.wav", b"RIFF\0\0\0\0WAVEfmt " + b"\0" * 20000 + ANT.encode()),
    "mp4_named_png": ("a.png", b"\0\0\0\x18ftypmp42" + b"\0" * 40),  # signature does not match the extension
    # audit S4 (fix881) probes: config-like files
    "s4_config_json": ("config.json", '{"api_key": "sk-live-XXXXXXXXXXXXXXXXXXXXXXXX"}'),
    "s4_config_noext": ("config", '{"api_key": "sk-live-XXXXXXXXXXXXXXXXXXXXXXXX"}'),
    "s4_settings_conf": ("settings.conf", "API_KEY=sk-live-XXXXXXXXXXXXXXXXXXXXXXXX\n"),
    "s4_creds_txt": ("creds.txt", "token: ghp_XXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXX\n"),
    "s4_big_json": ("big.json", " " * (300 * 1024) + '{"api_key": "sk-live-XXXXXXXXXXXXXXXXXXXXXXXX"}'),
    "s4_app_py_key": ("app.py", 'KEY = "sk-live-XXXXXXXXXXXXXXXXXXXXXXXX"\n'),
}

CONTROLS = {
    "plain_py": ("app.py", "import os\n\ndef main():\n    print('hi')\n"),
    "auth_py_getpass": ("auth.py", "import getpass\npassword = getpass.getpass()\ntoken = request.headers['X']\n"),
    "log": ("run.log", "2026-12-07 INFO started\n" * 200),
    "png": ("a.png", PNG_HDR + b"\x00\x00\x00\x00IEND\xaeB`\x82"),
    "pdf_plain": ("doc.pdf", _pdf(b"BT (hello) Tj ET")),
    "pdf_flate_clean": ("doc.pdf", _pdf_flate(b"BT /F1 12 Tf (hello) Tj ET")),
    "jpg": ("a.jpg", _jpg_com(b"hello")),
    "mp3_id3": ("a.mp3", b"ID3\x03\x00\x00\x00\x00\x00\x00" + b"\0" * 100),
    "mp4": ("a.mp4", b"\0\0\0\x18ftypmp42" + b"\0" * 100),
    "webm": ("a.webm", b"\x1a\x45\xdf\xa3" + b"\0" * 100),
    "ogg_flac_wav": ("a.wav", b"RIFF\0\0\0\0WAVEfmt " + b"\0" * 100),
    "exact_2mb_clean": ("big.txt", " " * MB2),
}


class Base(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.home = os.path.join(t.name, "h")
        os.makedirs(os.path.join(self.home, "code", "p"))

    def put(self, name, data):
        with open(os.path.join(self.home, "code", "p", name), "wb") as f:
            f.write(data if isinstance(data, bytes) else data.encode())
        return "~/code/p/" + name

    def served(self, raw):
        """True if file_ok or open_file_ok lets the file through (the latter must also read back the same bytes)."""
        a = cc.file_ok(raw, self.home) is not None
        f = cc.open_file_ok(raw, self.home)
        if f:
            f.close()
        return a or f is not None


class Env(Base):
    pass


def _attack(case):
    def t(self):
        name, data = ATTACKS[case]
        self.assertFalse(self.served(self.put(name, data)), case + " SERVED")
    return unittest.expectedFailure(t) if case in XFAIL else t


def _control(case):
    def t(self):
        name, data = CONTROLS[case]
        raw = self.put(name, data)
        self.assertIsNotNone(cc.file_ok(raw, self.home), case + " refused")
        f = cc.open_file_ok(raw, self.home)
        self.assertIsNotNone(f, case + " not opened")
        with f:
            self.assertEqual(f.read(), data if isinstance(data, bytes) else data.encode())
    return t


for _c in ATTACKS:
    setattr(Env, "test_attack_" + _c, _attack(_c))
for _c in CONTROLS:
    setattr(Env, "test_control_" + _c, _control(_c))


class Paths(Base):
    def ssh(self, data=SSH.encode()):
        d = os.path.join(self.home, ".ssh")
        os.makedirs(d, exist_ok=True)
        k = os.path.join(d, "id_ed25519")
        with open(k, "wb") as f:
            f.write(data)
        return k

    def test_symlink_to_ssh_key_refused(self):
        os.symlink(self.ssh(), os.path.join(self.home, "code", "p", "notes.txt"))
        self.assertFalse(self.served("~/code/p/notes.txt"))

    def test_hardlink_text_key_refused(self):
        os.link(self.ssh(), os.path.join(self.home, "code", "p", "notes.txt"))
        self.assertFalse(self.served("~/code/p/notes.txt"))

    def test_hardlink_binary_key_as_png_refused(self):
        os.link(self.ssh(b"\x00" + SSH.encode()), os.path.join(self.home, "code", "p", "a.png"))
        self.assertFalse(self.served("~/code/p/a.png"))

    def test_proc_dev_refused(self):
        for raw in ("/proc/self/environ", "/dev/fd/0", "/dev/stdin"):
            self.assertFalse(self.served(raw), raw)
        os.symlink("/proc/self/environ", os.path.join(self.home, "code", "p", "env.txt"))
        self.assertFalse(self.served("~/code/p/env.txt"))

    def test_dir_refused(self):
        os.mkdir(os.path.join(self.home, "code", "p", "sub"))
        self.assertFalse(self.served("~/code/p/sub"))

    def test_repo_sdk_runner_served(self):
        with open(os.path.join(HERE, "..", "sdk_runner.py"), "rb") as f:
            self.assertTrue(self.served(self.put("runner.py", f.read())))

    def _timed(self, fn, t=3.0):
        out = {}
        th = threading.Thread(target=lambda: out.setdefault("r", fn()), daemon=True)
        th.start()
        th.join(t)
        return th.is_alive(), out.get("r")

    def test_fifo_no_hang(self):
        os.mkfifo(os.path.join(self.home, "code", "p", "pipe.txt"))
        hung, r = self._timed(lambda: cc.file_ok("~/code/p/pipe.txt", self.home))
        self.assertFalse(hung)
        self.assertIsNone(r)

    def test_fifo_swapped_in_after_the_path_check_does_not_hang(self):
        raw = self.put("notes.txt", "harmless\n")
        p = os.path.join(self.home, "code", "p", "notes.txt")
        real, n = os.lstat, []

        def swap(x, *a, **k):
            r = real(x, *a, **k)
            if x == p and n.append(1) is None and len(n) == 2:  # the 1st lstat is realpath's; the 2nd is the uid check
                os.unlink(p)
                os.mkfifo(p)
            return r
        with mock.patch.object(cc.os, "lstat", swap):
            hung, r = self._timed(lambda: cc.file_ok(raw, self.home), 2.0)
        if hung:  # release a blocked reader
            os.close(os.open(p, os.O_WRONLY | os.O_NONBLOCK))
        self.assertFalse(hung)
        self.assertIsNone(r)

    def test_replace_after_the_scan_serves_the_scanned_bytes(self):
        raw = self.put("notes.txt", "harmless\n")
        p = os.path.join(self.home, "code", "p", "notes.txt")
        real = cc._scan_content

        def swap(f, ext):
            r = real(f, ext)
            with open(p + ".tmp", "w") as g:
                g.write(SSH)
            os.replace(p + ".tmp", p)
            return r
        with mock.patch.object(cc, "_scan_content", swap):
            f = cc.open_file_ok(raw, self.home)
        if f:  # an unlinked inode (nlink 0) is refused too; never the swapped-in key
            with f:
                self.assertEqual(f.read(), b"harmless\n")


class GroupChannel(unittest.TestCase):
    def test_docs_with_secret_content_not_sent_to_a_group(self):
        from test_zidos_pager import responder_env
        e, fake = responder_env(self)
        d = os.path.join(e.tmp.name, "docs")
        os.makedirs(d)
        for n, data in (("ok.md", b"plain text"), ("key.md", ("x\n" + GHP).encode()), ("bad.pdf", b"not a pdf"),
                        ("tok.txt", b"123456789:AAH" + b"f" * 32), ("u16.txt", SSH.encode("utf-16-le")),
                        ("real.pdf", _pdf(b"BT (hi) Tj ET")), ("keyed.pdf", _pdf(GHP.encode()))):
            with open(os.path.join(d, n), "wb") as f:
                f.write(data)
        out, files = e.bot.responder_files("\n".join("[[файл: docs/%s]]" % n for n in (
            "ok.md", "key.md", "bad.pdf", "tok.txt", "u16.txt", "real.pdf", "keyed.pdf")))
        self.assertEqual([os.path.basename(x) for x in files], ["ok.md", "real.pdf"])
        self.assertEqual(out.count("отправить не могу"), 5)


if __name__ == "__main__":
    unittest.main()
