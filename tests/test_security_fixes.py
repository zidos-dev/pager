"""Regression tests for the web API security audit (H1, L1, M1, M2, L2, L3, L6, L8)."""
import email.message
import json
import os
import socket
import sys
import threading
import time
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, ".."))
import zidos_pager as cc  # noqa: E402
from test_zidos_pager import WebEnv, make_init_data, mk  # noqa: E402


def raw(port, data, wait=1.0):
    s = socket.create_connection(("127.0.0.1", port), timeout=5)
    s.sendall(data)
    out, end = b"", time.time() + wait
    s.settimeout(0.2)
    while time.time() < end:
        try:
            c = s.recv(65536)
        except socket.timeout:
            continue
        if not c:
            break
        out += c
    s.close()
    return out


def statuses(r):
    return [l for l in r.split(b"\r\n") if l.startswith(b"HTTP/1.")]


class FramingTests(unittest.TestCase):
    def setUp(self):
        self.w = WebEnv(self)

    def test_get_and_head_with_a_body_get_400_and_close(self):  # H1
        smuggled = b"GET /api/sessions HTTP/1.1\r\nHost: x\r\nX-Dev: 1\r\n\r\n"
        for method, path in (("GET", "/app/index.html"), ("HEAD", "/app/index.html"), ("GET", "/api/sessions")):
            req = (b"%s %s HTTP/1.1\r\nHost: x\r\nX-Tg-Init-Data: %s\r\nContent-Length: %d\r\n\r\n%s"
                   % (method.encode(), path.encode(), make_init_data().encode(), len(smuggled), smuggled))
            r = raw(self.w.srv.port, req)
            self.assertEqual(len(statuses(r)), 1, (method, r))
            self.assertIn(b" 400 ", statuses(r)[0])
            self.assertIn(b"connection: close", r.lower())

    def test_get_with_transfer_encoding_is_closed(self):  # H1
        r = raw(self.w.srv.port, b"GET /app/index.html HTTP/1.1\r\nHost: x\r\nTransfer-Encoding: chunked\r\n\r\n0\r\n\r\n")
        self.assertEqual(len(statuses(r)), 1)
        self.assertIn(b" 400 ", statuses(r)[0])

    def test_plain_get_stays_keepalive(self):  # H1: no regression for honest clients
        one = b"GET /app/index.html HTTP/1.1\r\nHost: x\r\nContent-Length: 0\r\n\r\n"
        r = raw(self.w.srv.port, one + one)
        self.assertEqual(r.count(b"HTTP/1.1 200"), 2)  # the body has no trailing CRLF, so count rather than split

    def test_chunked_post_gets_411_without_a_second_400(self):  # L1
        body = json.dumps({"text": "hello"}).encode()
        req = (b"POST /api/session/a1/send HTTP/1.1\r\nHost: x\r\nX-Tg-Init-Data: " + make_init_data().encode() +
               b"\r\nTransfer-Encoding: chunked\r\n\r\n" + b"%x\r\n" % len(body) + body + b"\r\n0\r\n\r\n")
        r = raw(self.w.srv.port, req)
        self.assertEqual(len(statuses(r)), 1, r)
        self.assertIn(b" 411 ", statuses(r)[0])
        self.assertIn(b"connection: close", r.lower())


class DeadlineTests(unittest.TestCase):
    def test_slow_client_does_not_hold_a_slot_past_the_deadline(self):  # M1
        w = WebEnv(self)
        w.srv.stop()
        srv = cc.WebServer(w.e.bot, "127.0.0.1", 0, w.static, io_timeout=5, max_handlers=2, request_deadline=1.0)
        srv.start()
        self.addCleanup(srv.stop)
        socks = []
        for _ in range(2):
            s = socket.create_connection(("127.0.0.1", srv.port))
            s.sendall(b"POST /api/login HTTP/1.1\r\nHost: x\r\nContent-Length: 100\r\n\r\n{")
            socks.append(s)
        time.sleep(0.3)
        self.assertIn(b" 503 ", raw(srv.port, b"GET /app/index.html HTTP/1.1\r\nHost: x\r\nConnection: close\r\n\r\n", 0.5))
        for _ in range(8):  # a byte every 0.25 s resets a per-recv timeout, but not the deadline
            for s in socks:
                try:
                    s.sendall(b" ")
                except OSError:
                    pass
            time.sleep(0.25)
        r = raw(srv.port, b"GET /app/index.html HTTP/1.1\r\nHost: x\r\nConnection: close\r\n\r\n", 0.5)
        self.assertIn(b" 200 ", r.split(b"\r\n")[0])
        for s in socks:
            s.close()


    def test_authenticated_slow_body_is_allowed_and_deadline_rearms(self):  # M1 regression: big uploads
        w = WebEnv(self)
        w.srv.stop()
        srv = cc.WebServer(w.e.bot, "127.0.0.1", 0, w.static, io_timeout=5, max_handlers=4, request_deadline=1.0)
        srv.start()
        self.addCleanup(srv.stop)
        body = json.dumps({"text": ""}).encode()
        hdr = (b"POST /api/session/a1/send HTTP/1.1\r\nHost: x\r\nX-Tg-Init-Data: %s\r\nContent-Length: %d\r\n\r\n"
               % (make_init_data().encode(), len(body)))
        s = socket.create_connection(("127.0.0.1", srv.port), timeout=5)
        s.sendall(hdr)
        for i in range(0, len(body), 4):  # slower than the 1 s deadline in total, each chunk well within io_timeout
            s.sendall(body[i:i + 4])
            time.sleep(0.4)
        out = s.recv(65536)
        self.assertTrue(out.startswith(b"HTTP/1.1 "), out)
        self.assertNotIn(b" 401 ", out.split(b"\r\n")[0])  # authenticated, not cut by the 1 s deadline
        # keep-alive: the next request gets a fresh deadline, so a slow unauthenticated one is cut (closed, no reply)
        s.sendall(b"POST /api/login HTTP/1.1\r\nHost: x\r\nContent-Length: 100\r\n\r\n{")
        time.sleep(1.6)
        self.assertEqual(s.recv(1), b"")
        s.close()


class JsonAndLogTests(unittest.TestCase):
    def setUp(self):
        self.w = WebEnv(self)

    def test_deeply_nested_json_is_400(self):  # L2
        for path in ("/api/login", "/api/archive_done"):
            body = b"[" * 60000
            r = raw(self.w.srv.port, b"POST %s HTTP/1.1\r\nHost: x\r\nX-Tg-Init-Data: %s\r\nContent-Length: %d\r\n\r\n%s"
                    % (path.encode(), make_init_data().encode(), len(body), body))
            self.assertIn(b" 400 ", r.split(b"\r\n")[0], (path, r[:80]))

    def test_report_token_is_not_logged(self):  # L3
        with mock.patch.object(cc, "log") as lg:
            self.w.req("GET", "/r/SECRETTOKEN123456789.json", auth=False)
            self.w.req("GET", "/f/FILETOKEN", auth=False)
        text = " ".join(str(c) for c in lg.call_args_list)
        self.assertNotIn("SECRETTOKEN", text)
        self.assertNotIn("FILETOKEN", text)
        self.assertIn("/r/<hidden>", text)


class DevHeaderTests(unittest.TestCase):
    def test_has_proxy_headers_checks_presence(self):  # L8
        m = email.message.Message()
        self.assertFalse(cc.has_proxy_headers(m))
        m["Cf-Ray"] = ""
        self.assertTrue(cc.has_proxy_headers(m))
        m2 = email.message.Message()
        m2["x-forwarded-for"] = ""
        self.assertTrue(cc.has_proxy_headers(m2))

    def test_dev_bypass_refused_with_empty_proxy_headers(self):  # L8
        w = WebEnv(self)
        w.e.bot.cfg.webapp_dev = True
        host = b"127.0.0.1:%d" % w.srv.port
        ok = raw(w.srv.port, b"GET /api/sessions HTTP/1.1\r\nHost: " + host + b"\r\nX-Dev: 1\r\nConnection: close\r\n\r\n")
        self.assertIn(b" 200 ", ok.split(b"\r\n")[0])
        for hdr in (b"Cf-Connecting-Ip: ", b"Cf-Ray: ", b"Cf-Ray: \r\nCf-Ray: x"):
            r = raw(w.srv.port, b"GET /api/sessions HTTP/1.1\r\nHost: " + host + b"\r\nX-Dev: 1\r\n" + hdr + b"\r\nConnection: close\r\n\r\n")
            self.assertIn(b" 401 ", r.split(b"\r\n")[0], hdr)


class SendKeyTests(unittest.TestCase):
    def test_exception_in_deliver_does_not_poison_the_key(self):  # M2
        w = WebEnv(self)
        e = w.e
        mk(e, "a1", "working", 1)
        e.bot.list_sessions(True)
        calls = []

        def flaky(chat, sid, text, origin="chat"):
            calls.append(text)
            if len(calls) == 1:
                raise RuntimeError("tmux died")
            return True, None
        e.bot.deliver = flaky
        st1, _, _ = w.req("POST", "/api/session/a1/send", {"text": "hi", "key": "k1"})
        self.assertEqual(st1, 500)
        st2, obj, _ = w.req("POST", "/api/session/a1/send", {"text": "hi", "key": "k1"})
        self.assertEqual((st2, obj["ok"], obj.get("dup")), (200, True, None))
        self.assertEqual(len(calls), 2)  # the retry really delivered

    def test_wait_timeout_does_not_claim_success(self):  # M2
        w = WebEnv(self)
        e = w.e
        mk(e, "a1", "working", 1)
        e.bot.list_sessions(True)
        gate = threading.Event()
        e.bot.deliver = lambda chat, sid, text, origin="chat": (gate.wait(5), None)
        t = threading.Thread(target=lambda: e.bot.api_send(1, "a1", "x", "kk"))
        t.start()
        time.sleep(0.2)
        with mock.patch.object(cc, "SEND_KEY_WAIT", 0.2):
            res = e.bot.api_send(1, "a1", "x", "kk")
        gate.set()
        t.join()
        self.assertFalse(res["ok"])
        self.assertEqual(res["code"], "pending")


class LoginLockTests(unittest.TestCase):
    def test_login_attempts_survive_concurrent_calls(self):  # L6
        w = WebEnv(self)
        bot = w.e.bot
        self.assertTrue(hasattr(bot, "_login_lock"))
        errs = []

        def hammer(n):
            try:
                for i in range(300):
                    bot.api_login("10.%d.%d.1" % (n, i % 50), "nope")
            except Exception as ex:  # noqa: BLE001
                errs.append(ex)
        ts = [threading.Thread(target=hammer, args=(n,)) for n in range(8)]
        for t in ts:
            t.start()
        for t in ts:
            t.join()
        self.assertEqual(errs, [])


if __name__ == "__main__":
    unittest.main()
