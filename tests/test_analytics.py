"""Unit and integration tests for optional server-side Amplitude analytics."""
import ast
import hashlib
import hmac
import importlib.util
import io
import json
import os
import re
import socket
import sys
import tempfile
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import analytics  # noqa: E402
import sdk_runner  # noqa: E402
import zidos_pager as cc  # noqa: E402


class _FakeResp:
    def __init__(self, status=200, body=b'{"code":200}'):
        self.status = status
        self._body = body

    def read(self, n=-1):
        return self._body if n < 0 else self._body[:n]

    def getcode(self):
        return self.status

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class _RecordingOpener:
    def __init__(self, handler=None):
        self.calls = []
        self._handler = handler

    def open(self, req, timeout=None):
        body = req.data.decode("utf-8") if isinstance(req.data, (bytes, bytearray)) else ""
        self.calls.append({
            "url": req.full_url,
            "method": req.get_method(),
            "headers": dict(req.header_items()),
            "timeout": timeout,
            "raw_body": body,
            "payload": json.loads(body) if body else None,
        })
        if self._handler is not None:
            return self._handler(req, timeout, len(self.calls))
        return _FakeResp(200)


class TestAnalyticsModule(unittest.TestCase):
    API_KEY = "amp_test_fixture_key_not_real_0001"
    SALT = "amp_test_fixture_salt_not_real_0001"

    def test_disabled_by_default_and_missing_creds_zero_network(self):
        opener = _RecordingOpener()
        cases = [
            {},
            {"PAGER_AMPLITUDE": "0", "PAGER_AMPLITUDE_API_KEY": self.API_KEY, "PAGER_AMPLITUDE_ID_SALT": self.SALT},
            {"PAGER_AMPLITUDE": "true", "PAGER_AMPLITUDE_API_KEY": self.API_KEY, "PAGER_AMPLITUDE_ID_SALT": self.SALT},
            {"PAGER_AMPLITUDE": "1", "PAGER_AMPLITUDE_ID_SALT": self.SALT},
            {"PAGER_AMPLITUDE": "1", "PAGER_AMPLITUDE_API_KEY": self.API_KEY},
            {"PAGER_AMPLITUDE": "1", "PAGER_AMPLITUDE_API_KEY": "", "PAGER_AMPLITUDE_ID_SALT": self.SALT},
            {"PAGER_AMPLITUDE": "1", "PAGER_AMPLITUDE_API_KEY": self.API_KEY, "PAGER_AMPLITUDE_ID_SALT": ""},
        ]
        for env in cases:
            client = analytics.AmplitudeClient.from_environ(env, opener=opener, auto_start=False)
            self.assertFalse(client.enabled, env)
            self.assertFalse(client.track("pager_user_started", 12345, {"platform": "telegram"}))
            self.assertEqual(client.flush(), 0)
            self.assertIsNone(client._worker)
        self.assertEqual(len(opener.calls), 0)

    def test_exact_eu_endpoint_and_validation(self):
        self.assertEqual(analytics.AMPLITUDE_ENDPOINT, "https://api.eu.amplitude.com/2/httpapi")
        self.assertTrue(analytics.validate_endpoint("https://api.eu.amplitude.com/2/httpapi"))
        self.assertTrue(analytics.validate_endpoint("https://api.eu.amplitude.com:443/2/httpapi"))

        bad_urls = [
            "",
            "http://api.eu.amplitude.com/2/httpapi",
            "https://api.amplitude.com/2/httpapi",
            "https://evil.api.eu.amplitude.com/2/httpapi",
            "https://api.eu.amplitude.com.evil.com/2/httpapi",
            "https://user:pass@api.eu.amplitude.com/2/httpapi",
            "https://api.eu.amplitude.com:8443/2/httpapi",
            "https://api.eu.amplitude.com/2/../2/httpapi",
            "https://api.eu.amplitude.com/2/httpapi/",
            "https://api.eu.amplitude.com/2/httpapi?extra=1",
            "https://api.eu.amplitude.com/2/httpapi#frag",
            "https://127.0.0.1/2/httpapi",
        ]
        for url in bad_urls:
            self.assertFalse(analytics.validate_endpoint(url), url)

        opener = _RecordingOpener()
        logs = []
        client = analytics.AmplitudeClient(
            enabled=True, api_key=self.API_KEY, id_salt=self.SALT,
            opener=opener, log_fn=logs.append, auto_start=False,
        )
        client.track("pager_user_started", 42, {"platform": "telegram"})
        self.assertEqual(client.flush(), 1)
        self.assertEqual(len(opener.calls), 1)
        self.assertEqual(opener.calls[0]["url"], "https://api.eu.amplitude.com/2/httpapi")
        self.assertEqual(opener.calls[0]["method"], "POST")
        self.assertLessEqual(opener.calls[0]["timeout"], 3.0)

        # Mutated endpoint must be rejected before any network call
        client._endpoint = "https://evil.amplitude.com/2/httpapi"
        client.track("pager_user_started", 42, {"platform": "telegram"})
        self.assertEqual(client.flush(), 0)
        self.assertEqual(len(opener.calls), 1)
        self.assertIn("analytics: invalid endpoint", logs)

    def test_allowlist_and_no_pii_in_payload(self):
        opener = _RecordingOpener()
        client = analytics.AmplitudeClient(
            enabled=True, api_key=self.API_KEY, id_salt=self.SALT,
            opener=opener, auto_start=False, clock=lambda: 1700000000.5,
        )
        raw_tg_id = 987654321
        dirty_props = {
            "platform": "telegram",
            "locale": "ru",
            "role": "console",
            "engine": "sdk",
            "email": "alice@example.com",
            "username": "@alice_secret",
            "name": "Alice Ivanov",
            "text": "secret prompt content",
            "prompt": "do not leak me",
            "path": "/home/alice/.ssh/id_rsa",
            "telegram_id": raw_tg_id,
            "amount": 999.99,
            "nested": {"a": "b"},
        }
        self.assertTrue(client.track("pager_message_sent", raw_tg_id, dirty_props))
        # Unknown event name is rejected
        self.assertFalse(client.track("arbitrary_unlisted_event", raw_tg_id, {"platform": "telegram"}))
        # Missing user id is rejected
        self.assertFalse(client.track("pager_message_sent", "", {"platform": "telegram"}))
        self.assertFalse(client.track("pager_message_sent", None, {"platform": "telegram"}))

        self.assertEqual(client.flush(), 1)
        self.assertEqual(len(opener.calls), 1)
        raw_body = opener.calls[0]["raw_body"]
        payload = opener.calls[0]["payload"]

        self.assertEqual(len(payload["events"]), 1)
        ev = payload["events"][0]
        expected_uid = hmac.new(self.SALT.encode(), str(raw_tg_id).encode(), hashlib.sha256).hexdigest()
        self.assertEqual(ev["user_id"], expected_uid)
        self.assertEqual(ev["event_type"], "pager_message_sent")
        self.assertEqual(ev["time"], 1700000000500)
        self.assertTrue(ev["insert_id"])

        props = ev["event_properties"]
        self.assertEqual(set(props.keys()), {"platform", "source", "surface", "locale", "role", "engine"})
        for forbidden in (
            "alice@example.com", "@alice_secret", "Alice Ivanov",
            "secret prompt content", "do not leak me", "/home/alice/.ssh/id_rsa",
            str(raw_tg_id), "999.99", "email", "username", "prompt", "telegram_id",
        ):
            self.assertNotIn(forbidden, raw_body)

    def test_long_properties_truncated_newlines_collapsed_and_batch_queue_capped(self):
        opener = _RecordingOpener()
        client = analytics.AmplitudeClient(
            enabled=True, api_key=self.API_KEY, id_salt=self.SALT,
            opener=opener, auto_start=False, max_queue_size=1000, max_batch_size=50,
        )
        # Worst-case 2 MB input with unique substrings (no early match) must be bounded before regex
        huge_unique = "".join(f"{i:08x}" for i in range(262144))
        t0 = time.monotonic()
        client.track("pager_wizard_failed", 7, {
            "platform": huge_unique,
            "error": huge_unique,
            "provider": huge_unique,
            "os": huge_unique,
            "locale": huge_unique,
        })
        self.assertLess(time.monotonic() - t0, 0.5)
        self.assertEqual(client.flush(), 1)
        props = opener.calls[0]["payload"]["events"][0]["event_properties"]
        self.assertEqual(props["platform"], "server")
        self.assertEqual(props["error"], "other")
        self.assertEqual(props["provider"], "other")
        self.assertEqual(props["os"], "other")
        self.assertNotIn("locale", props)

        # Queue bounded at 1000: excess events dropped cleanly
        opener.calls.clear()
        for i in range(1050):
            client.track("pager_message_sent", i + 1, {"platform": "telegram"})
        self.assertEqual(len(client._queue), 1000)
        self.assertEqual(client.dropped, 50)

        # Flush sends bounded batches of <= 50 events
        sent = client.flush()
        self.assertEqual(sent, 1000)
        self.assertEqual(len(opener.calls), 20)
        for call in opener.calls:
            self.assertLessEqual(len(call["payload"]["events"]), 50)

        # Direct _send_batch also caps batch size before serialization
        opener.calls.clear()
        fake_events = [{"user_id": "a" * 64, "event_type": "pager_message_sent", "time": 1}] * 120
        self.assertTrue(client._send_batch(fake_events))
        self.assertEqual(len(opener.calls), 1)
        self.assertEqual(len(opener.calls[0]["payload"]["events"]), 50)

    def test_property_value_allowlists_and_validation(self):
        # Paths, emails, arbitrary strings in enum/error props normalize to "other"
        sanitized = analytics.sanitize_properties({
            "platform": "unknown_ui",
            "source": "carrier_pigeon",
            "surface": "unknown_ui",
            "role": "superadmin",
            "engine": "arbitrary_engine",
            "decision": "sudo",
            "step": "secret_step",
            "mode": "telnet",
            "provider": "alice@example.com\nx",
            "os": "FreeBSD 14.0",
            "action": "rm_rf",
            "update": "yes",
            "error": "/home/x/.ssh/id_rsa",
            "count": -1,
            "is_first": "true",
            "locale": "en_US",
        })
        self.assertEqual(sanitized, {
            "platform": "other",
            "source": "other",
            "surface": "other",
            "role": "other",
            "engine": "other",
            "decision": "other",
            "step": "other",
            "mode": "other",
            "provider": "other",
            "os": "other",
            "action": "other",
            "update": "other",
            "error": "other",
        })

        # Valid values pass strictly
        valid = analytics.sanitize_properties({
            "platform": "server",
            "source": "bot",
            "surface": "telegram",
            "role": "console",
            "engine": "sdk",
            "decision": "everywhere",
            "step": "model",
            "mode": "ssh",
            "provider": "anthropic",
            "os": "Linux",
            "action": "voice_stt",
            "update": True,
            "error": "http.429:rate_limit-1",
            "count": 0,
            "is_first": False,
            "locale": "en-US",
        })
        self.assertEqual(valid, {
            "platform": "server",
            "source": "bot",
            "surface": "telegram",
            "role": "console",
            "engine": "sdk",
            "decision": "everywhere",
            "step": "model",
            "mode": "ssh",
            "provider": "anthropic",
            "os": "Linux",
            "action": "voice_stt",
            "update": True,
            "error": "http.429:rate_limit-1",
            "count": 0,
            "is_first": False,
            "locale": "en-US",
        })

        # Edge cases: bool vs int for count, error >64 chars, uppercase/space in error, invalid locale
        edge = analytics.sanitize_properties({
            "count": True,
            "is_first": 1,
            "error": "a" * 65,
            "locale": "/etc/passwd",
        })
        self.assertEqual(edge, {"error": "other"})
        self.assertEqual(analytics.sanitize_properties({"error": "1.0\n\r2"}), {"error": "other"})
        self.assertEqual(analytics.sanitize_properties({"error": "RuntimeError"}), {"error": "other"})

        # Provider enum matches MODEL_PRESETS + CLAUDE_LOGIN
        expected_providers = set(cc.MODEL_PRESETS.keys()) | {cc.CLAUDE_LOGIN["id"]}
        self.assertTrue(expected_providers.issubset(analytics.ENUM_PROPS["provider"]))

    def test_failures_do_not_raise_bounded_retry_and_no_secrets_in_logs(self):
        uid = 555111222
        uid_hash = analytics.hash_user_id(self.SALT, uid)

        # 1. Timeout: max 1 retry (2 attempts total), no raise, no secrets in logs
        logs = []

        def on_timeout(req, timeout, n):
            raise socket.timeout(f"timed out key={self.API_KEY} salt={self.SALT} uid={uid_hash} raw={uid}")

        opener = _RecordingOpener(on_timeout)
        client = analytics.AmplitudeClient(
            enabled=True, api_key=self.API_KEY, id_salt=self.SALT,
            opener=opener, log_fn=logs.append, retry_delay=0.0, max_retries=1, auto_start=False,
        )
        client.track("pager_user_started", uid, {"platform": "telegram"})
        self.assertEqual(client.flush(), 0)
        self.assertEqual(len(opener.calls), 2)  # initial + 1 retry max
        self.assertEqual(len(logs), 1)
        joined = "\n".join(logs)
        for secret in (self.API_KEY, self.SALT, uid_hash, str(uid)):
            self.assertNotIn(secret, joined)
            self.assertNotIn(secret, repr(client))

        # 2. HTTP 500: max 1 retry (2 attempts total), no raise, no secrets in logs
        logs.clear()

        def on_500(req, timeout, n):
            raise urllib.error.HTTPError(
                req.full_url, 500, f"boom {self.API_KEY} {uid_hash}", {}, io.BytesIO(b"err")
            )

        opener500 = _RecordingOpener(on_500)
        client500 = analytics.AmplitudeClient(
            enabled=True, api_key=self.API_KEY, id_salt=self.SALT,
            opener=opener500, log_fn=logs.append, retry_delay=0.0, max_retries=1, auto_start=False,
        )
        client500.track("pager_user_started", uid, {"platform": "telegram"})
        self.assertEqual(client500.flush(), 0)
        self.assertEqual(len(opener500.calls), 2)
        self.assertEqual(logs, ["analytics: send failed (HTTP 500)"])

        # 3. HTTP 400: non-retryable (1 attempt only)
        logs.clear()

        def on_400(req, timeout, n):
            raise urllib.error.HTTPError(req.full_url, 400, "bad request", {}, io.BytesIO(b"bad"))

        opener400 = _RecordingOpener(on_400)
        client400 = analytics.AmplitudeClient(
            enabled=True, api_key=self.API_KEY, id_salt=self.SALT,
            opener=opener400, log_fn=logs.append, retry_delay=0.0, max_retries=1, auto_start=False,
        )
        client400.track("pager_user_started", uid, {"platform": "telegram"})
        self.assertEqual(client400.flush(), 0)
        self.assertEqual(len(opener400.calls), 1)
        self.assertEqual(logs, ["analytics: send failed (HTTP 400)"])

        # 4. Unexpected RuntimeError: caught, no retry storm, no raise
        logs.clear()
        opener_err = _RecordingOpener(lambda req, timeout, n: (_ for _ in ()).throw(RuntimeError("unexpected " + self.API_KEY)))
        client_err = analytics.AmplitudeClient(
            enabled=True, api_key=self.API_KEY, id_salt=self.SALT,
            opener=opener_err, log_fn=logs.append, retry_delay=0.0, max_retries=1, auto_start=False,
        )
        client_err.track("pager_user_started", uid, {"platform": "telegram"})
        self.assertEqual(client_err.flush(), 0)
        self.assertEqual(len(opener_err.calls), 1)
        self.assertEqual(logs, ["analytics: send failed (RuntimeError)"])

    def test_background_worker_delivers_off_critical_path(self):
        done = []
        import threading
        ev = threading.Event()

        def on_open(req, timeout, n):
            done.append(n)
            ev.set()
            return _FakeResp(200)

        opener = _RecordingOpener(on_open)
        client = analytics.AmplitudeClient(
            enabled=True, api_key=self.API_KEY, id_salt=self.SALT,
            opener=opener, flush_interval=0.05, auto_start=True,
        )
        self.addCleanup(client.close)
        self.assertTrue(client.track("pager_user_started", 42, {"platform": "telegram"}))
        self.assertTrue(ev.wait(timeout=2.0))
        self.assertEqual(len(opener.calls), 1)
        self.assertEqual(opener.calls[0]["url"], "https://api.eu.amplitude.com/2/httpapi")

    def test_no_redirect_handler_blocks_redirects(self):
        handler = analytics._NoRedirect()
        req = urllib.request.Request(analytics.AMPLITUDE_ENDPOINT, method="POST")
        self.assertIsNone(handler.redirect_request(req, None, 302, "Found", {}, "https://evil.example/steal"))

    def test_sdk_runner_scrubs_amplitude_env_vars(self):
        with mock.patch.dict(os.environ, {
            "PAGER_AMPLITUDE": "1",
            "PAGER_AMPLITUDE_API_KEY": self.API_KEY,
            "PAGER_AMPLITUDE_ID_SALT": self.SALT,
            "PAGER_AMPLITUDE_EXTRA": "secret",
        }, clear=False):
            sdk_runner.scrub_env()
            self.assertNotIn("PAGER_AMPLITUDE", os.environ)
            self.assertNotIn("PAGER_AMPLITUDE_API_KEY", os.environ)
            self.assertNotIn("PAGER_AMPLITUDE_ID_SALT", os.environ)
            self.assertNotIn("PAGER_AMPLITUDE_EXTRA", os.environ)

    def test_tracking_plan_matches_code_events_and_props(self):
        plan_path = Path(ROOT) / "docs" / "analytics" / "tracking-plan.md"
        text = plan_path.read_text(encoding="utf-8")

        plan_events = set(re.findall(r"^\|\s*`(pager_[a-z]+_[a-z]+)`\s*\|", text, re.MULTILINE))
        self.assertTrue(plan_events)
        self.assertEqual(plan_events, analytics.ALLOWED_EVENTS)

        plan_props = set(re.findall(r"^-\s*`([a-z_]+)`\s*\(`(?:str|bool|int|float)`\):", text, re.MULTILINE))
        self.assertEqual(plan_props, analytics.ALLOWED_PROPS)

        prop_lines = {
            m.group(1): m.group(2)
            for m in re.finditer(r"^-\s*`([a-z_]+)`\s*\(`(?:str|bool|int|float)`\):\s*(.+)$", text, re.MULTILINE)
        }
        for prop, allowed in analytics.ENUM_PROPS.items():
            line = prop_lines[prop]
            self.assertIn('"other"', line, prop)
            if prop == "update":
                self.assertIn("bool", line, prop)
            else:
                for val in allowed:
                    self.assertIn(f'"{val}"', line, f"{prop}: {val}")
        self.assertIn("^[a-z0-9_.:-]{1,64}$", prop_lines["error"])
        self.assertIn('"other"', prop_lines["error"])
        self.assertIn("^[a-z]{2}(-[A-Z]{2})?$", prop_lines["locale"])
        self.assertIn("int >= 0", prop_lines["count"])
        self.assertIn("`bool`", prop_lines["is_first"])

        code_events = set()
        for fname in ("zidos_pager.py", "setup.py"):
            tree = ast.parse((Path(ROOT) / fname).read_text(encoding="utf-8"), filename=fname)
            for node in ast.walk(tree):
                if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                    if node.func.attr in ("_track", "track") and node.args:
                        arg0 = node.args[0]
                        if isinstance(arg0, ast.Constant) and isinstance(arg0.value, str) and arg0.value.startswith("pager_"):
                            code_events.add(arg0.value)
        self.assertEqual(code_events, plan_events)

    def test_wizard_onboarding_and_install_events_without_pii(self):
        spec = importlib.util.spec_from_file_location("zp_setup_amp", Path(ROOT) / "setup.py")
        setup_mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(setup_mod)

        opener = _RecordingOpener()
        client = analytics.AmplitudeClient(
            enabled=True, api_key=self.API_KEY, id_salt=self.SALT,
            opener=opener, auto_start=False, clock=lambda: 1700000200.0,
        )
        w = setup_mod.Wizard(analytics_client=client)

        class _FakeTarget:
            mode = "ssh"
            os = "Linux"

            def connect(self):
                return True

            def run(self, cmd, stdin=None, timeout=60):
                if "uname -s" in cmd:
                    return 0, "os=Linux\npy=3.12\nclaude=1\nsystemd=1\n"
                return 1, ""

            def close(self):
                pass

        # Target failure (invalid host) -> pager_wizard_failed
        bad = w.set_target({"mode": "ssh", "host": "bad host name!"})
        self.assertFalse(bad["ok"])

        # Target success -> pager_wizard_completed(step="target")
        with mock.patch.object(setup_mod, "Target", return_value=_FakeTarget()):
            ok_t = w.set_target({"mode": "ssh", "host": "secret-host.internal", "user": "alice"})
        self.assertTrue(ok_t["ok"])

        # Bot failure (bad token format) -> pager_wizard_failed(step="bot")
        self.assertFalse(w.set_bot({"token": "bad-token"})["ok"])

        # Bot success -> pager_wizard_completed(step="bot")
        w.tg = lambda method, params=None, timeout=60: (
            {"ok": True, "result": {"username": "secret_bot", "first_name": "SecretBot"}}
            if method == "getMe" else {"ok": True, "result": []}
        )
        self.assertTrue(w.set_bot({"token": "123456:ABCDEFGHIJKLMNOPQRSTUVWXYZ012345"})["ok"])

        # Owner confirm fail + success -> pager_wizard_failed / pager_wizard_completed(step="owner")
        w.owner_code = "ABCD2345"
        w.owner_cand = {"id": 777001122, "name": "Alice Secret", "username": "alice_s"}
        self.assertFalse(w.get_owner({"confirm": 888001122})["ok"])
        self.assertTrue(w.get_owner({"confirm": 777001122})["ok"])

        # Model fail (email in provider -> normalized to "other") + success -> pager_wizard_failed / completed
        self.assertFalse(w.set_model({"provider": "alice@example.com\nx"})["ok"])
        self.assertTrue(w.set_model({"provider": setup_mod.CLAUDE_LOGIN["id"]})["ok"])

        # Install success -> pager_install_started + pager_install_completed
        w.target.run = lambda cmd, stdin=None, timeout=60: (1, "") if "systemd/user" in cmd else (0, "active\n")
        w.tg = lambda method, params=None, timeout=60: {"ok": True}
        w._install({"lang": "en"}, w.job)
        self.assertTrue(w.job["ok"])

        # Install failure -> pager_install_started + pager_install_failed
        w.target.run = lambda cmd, stdin=None, timeout=60: (1, "boom") if "tar -xzf" in cmd else (1, "")
        job2 = {"lines": [], "done": False, "ok": False, "error": ""}
        w._install({"lang": "en"}, job2)
        self.assertFalse(job2["ok"])

        sent = client.flush()
        self.assertEqual(sent, 12)
        raw_body = opener.calls[0]["raw_body"]
        events = opener.calls[0]["payload"]["events"]
        self.assertEqual(
            [(e["event_type"], e["event_properties"].get("step") or e["event_properties"].get("error") or "") for e in events],
            [
                ("pager_wizard_failed", "target"),
                ("pager_wizard_completed", "target"),
                ("pager_wizard_failed", "bot"),
                ("pager_wizard_completed", "bot"),
                ("pager_wizard_failed", "owner"),
                ("pager_wizard_completed", "owner"),
                ("pager_wizard_failed", "model"),
                ("pager_wizard_completed", "model"),
                ("pager_install_started", ""),
                ("pager_install_completed", ""),
                ("pager_install_started", ""),
                ("pager_install_failed", "upload_code"),
            ],
        )
        self.assertEqual(events[6]["event_properties"]["provider"], "other")
        for secret in (
            "secret-host.internal", "123456:ABCDEFGHIJKLMNOPQRSTUVWXYZ012345",
            "Alice Secret", "alice_s", "secret_bot", "777001122", "alice@example.com",
        ):
            self.assertNotIn(secret, raw_body)

        # Arbitrary uname -s from target host is normalized to "other" in wizard events
        opener.calls.clear()

        class _WeirdOSTarget(_FakeTarget):
            os = ""

            def run(self, cmd, stdin=None, timeout=60):
                if "uname -s" in cmd:
                    return 0, "os=FreeBSD\npy=3.12\nclaude=1\nsystemd=1\n"
                return 1, ""

        with mock.patch.object(setup_mod, "Target", return_value=_WeirdOSTarget()):
            self.assertTrue(w.set_target({"mode": "ssh", "host": "bsd.internal"})["ok"])
        self.assertEqual(client.flush(), 1)
        self.assertEqual(opener.calls[0]["payload"]["events"][0]["event_properties"]["os"], "other")

    def test_wizard_scrubs_amplitude_env_vars_before_child_processes(self):
        spec = importlib.util.spec_from_file_location("zp_setup_l3", Path(ROOT) / "setup.py")
        setup_mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(setup_mod)

        with mock.patch.dict(os.environ, {
            "PAGER_AMPLITUDE": "1",
            "PAGER_AMPLITUDE_API_KEY": self.API_KEY,
            "PAGER_AMPLITUDE_ID_SALT": self.SALT,
            "PAGER_AMPLITUDE_EXTRA": "secret",
        }, clear=False):
            w = setup_mod.Wizard()
            self.assertTrue(w._analytics.enabled)
            self.addCleanup(w._analytics.close)
            self.assertFalse(any(k.startswith("PAGER_AMPLITUDE") for k in os.environ))

            seen_envs = []

            def fake_subproc_run(argv, **kwargs):
                env_snap = dict(kwargs.get("env") if kwargs.get("env") is not None else os.environ)
                seen_envs.append(env_snap)
                return mock.Mock(returncode=0, stdout=b"ok\n", stderr=b"")

            t = setup_mod.Target("local")
            with mock.patch.object(setup_mod.subprocess, "run", side_effect=fake_subproc_run):
                rc, out = t.run("echo ok")
            self.assertEqual(rc, 0)
            self.assertEqual(out, "ok\n")
            self.assertEqual(len(seen_envs), 1)
            self.assertFalse(any(k.startswith("PAGER_AMPLITUDE") for k in seen_envs[0]))

    def test_setup_main_closes_target_before_bounded_analytics_flush_and_allows_second_ctrl_c(self):
        spec = importlib.util.spec_from_file_location("zp_setup_l4", Path(ROOT) / "setup.py")
        setup_mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(setup_mod)

        # 1. Verify target.close() runs before analytics.close(flush=True, flush_timeout<=3.0)
        order = []
        fake_target = mock.Mock()
        fake_target.close.side_effect = lambda: order.append("target.close")
        fake_analytics = mock.Mock()

        def fake_analytics_close(**kw):
            order.append(("analytics.close", kw))

        fake_analytics.close.side_effect = fake_analytics_close

        fake_srv = mock.Mock()
        fake_srv.server_port = 18999
        fake_srv.token = "tok"
        fake_srv.wizard = mock.Mock(target=fake_target, _analytics=fake_analytics)
        fake_srv.serve_forever.side_effect = KeyboardInterrupt
        fake_srv.server_close.side_effect = lambda: order.append("server_close")

        with mock.patch.object(setup_mod, "make_server", return_value=fake_srv), \
             mock.patch.object(sys, "argv", ["setup.py", "--no-browser", "--port", "0"]), \
             mock.patch.object(sys, "stdout", new_callable=io.StringIO):
            setup_mod.main()

        self.assertEqual(order[0], "server_close")
        self.assertEqual(order[1], "target.close")
        self.assertEqual(order[2][0], "analytics.close")
        self.assertTrue(order[2][1]["flush"])
        self.assertLessEqual(order[2][1]["flush_timeout"], 3.0)

        # 2. Second Ctrl-C during flush propagates cleanly and target.close() already ran
        order2 = []
        fake_target2 = mock.Mock()
        fake_target2.close.side_effect = lambda: order2.append("target.close")
        fake_analytics2 = mock.Mock()
        fake_analytics2.close.side_effect = KeyboardInterrupt
        fake_srv2 = mock.Mock()
        fake_srv2.server_port = 18999
        fake_srv2.token = "tok"
        fake_srv2.wizard = mock.Mock(target=fake_target2, _analytics=fake_analytics2)
        fake_srv2.serve_forever.side_effect = KeyboardInterrupt
        fake_srv2.server_close.side_effect = lambda: order2.append("server_close")

        with mock.patch.object(setup_mod, "make_server", return_value=fake_srv2), \
             mock.patch.object(sys, "argv", ["setup.py", "--no-browser", "--port", "0"]), \
             mock.patch.object(sys, "stdout", new_callable=io.StringIO):
            with self.assertRaises(KeyboardInterrupt):
                setup_mod.main()
        self.assertEqual(order2, ["server_close", "target.close"])

        # 3. Real AmplitudeClient.close(flush=True) respects overall time budget <= flush_timeout
        def slow_fail(req, timeout, n):
            time.sleep(0.08)
            raise socket.timeout("unreachable")

        opener = _RecordingOpener(slow_fail)
        client = analytics.AmplitudeClient(
            enabled=True, api_key=self.API_KEY, id_salt=self.SALT,
            opener=opener, log_fn=lambda msg: None,
            max_batch_size=1, retry_delay=0.1, max_retries=1, auto_start=False,
        )
        for i in range(10):
            client.track("pager_user_started", i + 1, {"platform": "wizard"})
        t0 = time.monotonic()
        client.close(flush=True, flush_timeout=0.2)
        elapsed = time.monotonic() - t0
        self.assertLess(elapsed, 0.5)
        self.assertLess(len(opener.calls), 10)


class _FakeTG:
    def __init__(self):
        self.on_message = None
        self.sent = []

    def send(self, chat_id, text, markup=None, reply_to=None, thread=None, silent=False):
        mid = len(self.sent) + 1
        self.sent.append((chat_id, text))
        return [{"message_id": mid}]

    def send_one(self, chat_id, text, markup=None, reply_to=None, parse_mode=None, thread=None, silent=False):
        mid = len(self.sent) + 1
        self.sent.append((chat_id, text))
        return {"message_id": mid}

    def send_rich(self, chat_id, html, plain, markup=None, reply_to=None, thread=None, silent=False):
        mid = len(self.sent) + 1
        self.sent.append((chat_id, plain))
        return {"message_id": mid}

    def edit(self, *args, **kwargs):
        return {}

    def edit_rich(self, *args, **kwargs):
        return {}

    def edit_markup(self, *args, **kwargs):
        return {}

    def delete(self, *args, **kwargs):
        return True

    def react(self, *args, **kwargs):
        return True

    def pin(self, *args, **kwargs):
        return True

    def answer_cb(self, *args, **kwargs):
        return True


class TestBotAnalyticsIntegration(unittest.TestCase):
    API_KEY = "amp_bot_fixture_key_not_real_0002"
    SALT = "amp_bot_fixture_salt_not_real_0002"

    def _make_bot(self, env_extra=None, opener=None, auto_start=False):
        tmp = tempfile.TemporaryDirectory(prefix="pager-amp-test-")
        self.addCleanup(tmp.cleanup)
        envf = os.path.join(tmp.name, "env")
        with open(envf, "w", encoding="utf-8") as f:
            f.write("TG_BOT_TOKEN=123:test\nTG_ALLOWED_USERS=101\nCC_LANG=en\n")
            for k, v in (env_extra or {}).items():
                f.write("%s=%s\n" % (k, v))
        cfg = cc.Config(env_path=envf, environ={"HOME": tmp.name})
        tg = _FakeTG()
        tmux = cc.Tmux("/bin/false", runner=lambda *a, **k: (1, ""))
        self.now = 1700000100.0
        bot = cc.Bot(cfg, tg=tg, runner=lambda *a, **k: (0, "[]"), tmux=tmux,
                     spawn=lambda fn, *a: fn(*a), sleep=lambda s: None, clock=lambda: self.now)
        if opener is not None:
            bot.analytics = analytics.AmplitudeClient(
                enabled=cfg.amplitude_enabled,
                api_key=cfg.amplitude_api_key,
                id_salt=cfg.amplitude_id_salt,
                opener=opener,
                log_fn=lambda msg: None,
                clock=bot.clock,
                retry_delay=0.0,
                auto_start=auto_start,
            )
        self.addCleanup(bot.analytics.close)
        return bot, tmp.name

    def test_bot_default_off_makes_zero_calls(self):
        opener = _RecordingOpener()
        bot, _ = self._make_bot(opener=opener)
        self.assertFalse(bot.analytics.enabled)
        bot.injector = lambda sid, text: (True, None)
        ok, _ = bot.deliver(101, "aaaa1111", "secret hello")
        self.assertTrue(ok)
        bot._on_message({"chat": {"id": 101}, "from": {"id": 101}, "text": "/start"})
        self.assertEqual(bot.analytics.flush(), 0)
        self.assertEqual(len(opener.calls), 0)

    def test_bot_tracks_key_events_without_pii(self):
        opener = _RecordingOpener()
        bot, workdir = self._make_bot(
            env_extra={
                "PAGER_AMPLITUDE": "1",
                "PAGER_AMPLITUDE_API_KEY": self.API_KEY,
                "PAGER_AMPLITUDE_ID_SALT": self.SALT,
            },
            opener=opener,
        )
        bot.injector = lambda sid, text: (True, None)
        bot.run = lambda argv, **kw: (0, "backgrounded · a1b2c3d4 · demo") if "--bg" in argv else (0, "[]")
        bot._claude_chk = (bot.clock(), False)

        # 1. /start -> pager_user_started (telegram, is_first=True)
        bot._on_message({"chat": {"id": 101}, "from": {"id": 101}, "text": "/start"})

        # 2. PWA login -> pager_user_started (pwa, is_first=False)
        token = bot.new_login_token(101)
        code, resp = bot.api_login("127.0.0.1", token, "Mozilla/5.0")
        self.assertEqual(code, 200)
        self.assertTrue(resp["ok"])

        # 3. Mini-app session -> pager_user_started (miniapp, is_first=False)
        code, resp = bot.api_tg_session(101, "Mozilla/5.0")
        self.assertEqual(code, 200)

        # 4. First session from Telegram -> pager_session_started (is_first=True) + pager_user_activated
        sid = bot.do_new(101, workdir, "top secret prompt with email@example.com")
        self.assertEqual(sid, "a1b2c3d4")

        # 5. Deliver message from webapp -> pager_message_sent (webapp, claude)
        ok, _ = bot.deliver(101, "a1b2c3d4", "another secret prompt", origin="webapp")
        self.assertTrue(ok)

        # 6. Second session from webapp -> pager_session_started (is_first=False), no second activation
        code, resp = bot.api_new(101, {"cwd": workdir, "text": "webapp secret task"}, confirmed=True)
        self.assertEqual(code, 200)
        self.assertTrue(resp["ok"])

        # 7. Permission decision from Telegram SDK -> pager_permission_decided (telegram, sdk, allow)
        bot.store.data["qmap"]["77"] = ["sdkperm", "sdk-1", "req-9", "allow"]
        bot.sdk_perms()["101:req-9"] = {
            "sid": "sdk-1", "req": "req-9", "tool": "Bash", "rule": "Bash(rm -rf /secret)",
            "can_always": True, "chat": 101, "mid": 5, "head": "h", "body": "b",
        }
        bot.tmux.sdk = mock.Mock()
        bot.tmux.sdk.call.return_value = {"ok": True}
        bot.sdk_perm_press(101, 5, 77)

        # 8. File upload -> pager_message_sent + pager_file_uploaded
        boundary = "----ampboundary"
        raw_mp = (
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="file"; filename="secret_notes.txt"\r\n'
            f"Content-Type: text/plain\r\n\r\n"
            f"secret file body\r\n"
            f"--{boundary}--\r\n"
        ).encode("utf-8")
        code, resp = bot.api_upload(101, "a1b2c3d4", {
            "content_type": f"multipart/form-data; boundary={boundary}",
            "raw": raw_mp,
        })
        self.assertEqual(code, 200)
        self.assertTrue(resp["ok"])

        # 9. Voice transcription -> pager_voice_transcribed
        bot.stt_bytes = lambda data, ext=".ogg": ("ok", {"text": "secret spoken words", "seconds": 1.2, "engine": "local"})
        code, resp = bot.api_voice(101, {"content_type": "audio/ogg", "raw": b"OggS\x00\x02"})
        self.assertEqual(code, 200)
        self.assertTrue(resp["ok"])

        # 10. Action failure -> pager_action_failed (message_send)
        bot.injector = lambda sid, text: (False, "session busy")
        res_send = bot.api_send(101, "a1b2c3d4", "secret failing prompt")
        self.assertFalse(res_send["ok"])

        # 11. Repeat visit on next UTC day -> pager_user_returned
        self.now += 86400.0
        bot.api_sessions(101)

        sent = bot.analytics.flush()
        self.assertEqual(sent, 13)
        self.assertEqual(len(opener.calls), 1)
        call = opener.calls[0]
        self.assertEqual(call["url"], "https://api.eu.amplitude.com/2/httpapi")

        events = call["payload"]["events"]
        types_and_platforms = [(e["event_type"], e["event_properties"]["surface"]) for e in events]
        for e in events:
            ep = e["event_properties"]
            self.assertIn(ep["platform"], {"web", "ios", "android", "server"})
            self.assertIn(ep["source"], {"app", "landing", "email", "bot"})
            self.assertEqual(ep["platform"], "server")
            self.assertEqual(ep["source"] == "bot", ep["surface"] == "telegram")
            self.assertNotIn("ip", e["event_properties"])
            self.assertNotIn("ip", e)  # no request: telegram and in-process calls carry no IP
            self.assertNotIn("country", ep)
        self.assertEqual(types_and_platforms, [
            ("pager_user_started", "telegram"),
            ("pager_user_started", "pwa"),
            ("pager_user_started", "miniapp"),
            ("pager_session_started", "telegram"),
            ("pager_user_activated", "telegram"),
            ("pager_message_sent", "webapp"),
            ("pager_session_started", "webapp"),
            ("pager_permission_decided", "telegram"),
            ("pager_message_sent", "webapp"),
            ("pager_file_uploaded", "webapp"),
            ("pager_voice_transcribed", "webapp"),
            ("pager_action_failed", "webapp"),
            ("pager_user_returned", "webapp"),
        ])
        self.assertTrue(events[0]["event_properties"]["is_first"])
        self.assertFalse(events[1]["event_properties"]["is_first"])
        self.assertTrue(events[3]["event_properties"]["is_first"])
        self.assertFalse(events[6]["event_properties"]["is_first"])
        self.assertEqual(events[7]["event_properties"]["decision"], "allow")
        self.assertEqual(events[7]["event_properties"]["engine"], "sdk")
        self.assertEqual(events[9]["event_properties"]["count"], 1)
        self.assertEqual(events[10]["event_properties"]["engine"], "local")
        self.assertEqual(events[11]["event_properties"]["action"], "message_send")
        self.assertEqual(events[11]["event_properties"]["error"], "deliver_failed")

        expected_uid = analytics.hash_user_id(self.SALT, 101)
        for e in events:
            self.assertEqual(e["user_id"], expected_uid)
            self.assertTrue(set(e["event_properties"].keys()).issubset(analytics.ALLOWED_PROPS))

        for secret in (
            "top secret prompt", "email@example.com", "another secret prompt",
            "webapp secret task", "rm -rf /secret", "secret_notes.txt",
            "secret file body", "secret spoken words", "secret failing prompt",
            workdir, '"101"',
        ):
            self.assertNotIn(secret, call["raw_body"])

    def test_bot_main_flow_succeeds_when_amplitude_unavailable(self):
        def always_down(req, timeout, n):
            raise socket.timeout("amplitude unreachable")

        opener = _RecordingOpener(always_down)
        bot, workdir = self._make_bot(
            env_extra={
                "PAGER_AMPLITUDE": "1",
                "PAGER_AMPLITUDE_API_KEY": self.API_KEY,
                "PAGER_AMPLITUDE_ID_SALT": self.SALT,
            },
            opener=opener,
        )
        bot.injector = lambda sid, text: (True, None)

        # Main user actions succeed without any exception even when Amplitude fails
        bot._on_message({"chat": {"id": 101}, "from": {"id": 101}, "text": "/start"})
        ok, err = bot.deliver(101, "a1b2c3d4", "hello session", origin="webapp")
        self.assertTrue(ok)
        self.assertIsNone(err)

        token = bot.new_login_token(101)
        code, resp = bot.api_login("127.0.0.1", token, "Mozilla/5.0")
        self.assertEqual(code, 200)
        self.assertTrue(resp["ok"])

        # Flushing against failing Amplitude logs and returns 0 without raising
        self.assertEqual(bot.analytics.flush(), 0)
        self.assertEqual(len(opener.calls), 2)  # 1 batch, 1 initial + 1 retry



class _Hdrs(dict):
    """Case-insensitive stand-in for http.client.HTTPMessage in context tests."""
    def __init__(self, **kw):
        super().__init__((k.replace("_", "-").lower(), v) for k, v in kw.items())

    def get(self, k, d=None):
        return super().get(k.lower(), d)

    def get_all(self, k, d=None):
        v = super().get(k.lower())
        return d if v is None else ([v] if isinstance(v, str) else list(v))


class TestOwnerStandards(unittest.TestCase):
    """Owner standards 20.12: platform+source on every event, IP/country only via Cloudflare, EU deletion."""
    API_KEY = "amp_std_fixture_key_not_real_0003"
    SALT = "amp_std_fixture_salt_not_real_0003"
    SECRET = "amp_std_fixture_secret_not_real_0003"

    def _client(self, opener, **kw):
        return analytics.AmplitudeClient(
            enabled=True, api_key=self.API_KEY, id_salt=self.SALT, secret_key=self.SECRET,
            opener=opener, auto_start=False, retry_delay=0.0, log_fn=lambda m: None, **kw)

    # -- platform / source / surface
    def test_surface_maps_to_platform_and_source_on_every_event(self):
        opener = _RecordingOpener()
        client = self._client(opener)
        want = {"wizard": ("server", "app"), "telegram": ("server", "bot"), "pwa": ("server", "app"),
                "miniapp": ("server", "app"), "webapp": ("server", "app")}
        for surface in want:
            client.track("pager_user_started", 1, {"platform": surface})
        client.track("pager_user_started", 1, {})  # no platform at all
        client.track("pager_user_started", 1, {"platform": "ios"})  # already a standard value
        client.flush()
        evs = [e["event_properties"] for e in opener.calls[0]["payload"]["events"]]
        for surface, ep in zip(want, evs):
            self.assertEqual((ep["platform"], ep["source"], ep["surface"]), want[surface] + (surface,))
        self.assertEqual((evs[5]["platform"], evs[5]["source"]), ("server", "app"))
        self.assertNotIn("surface", evs[5])
        self.assertEqual((evs[6]["platform"], evs[6]["source"]), ("ios", "app"))

    def test_ip_and_country_cannot_be_passed_as_properties(self):
        self.assertEqual(analytics.sanitize_properties({"ip": "8.8.8.8", "country": "RS", "$ip": "8.8.8.8"}), {})
        opener = _RecordingOpener()
        client = self._client(opener)
        client.track("pager_user_started", 1, {"platform": "pwa", "country": "RS", "ip": "8.8.8.8"})
        client.flush()
        ev = opener.calls[0]["payload"]["events"][0]
        self.assertNotIn("ip", ev)
        self.assertNotIn("country", ev["event_properties"])

    # -- request context trust rules
    def test_request_context_trust_rules(self):
        good = _Hdrs(cf_connecting_ip="8.8.8.8", cf_ipcountry="RS", cf_ray="abc-FRA")
        self.assertEqual(analytics.request_context("127.0.0.1", good), {"ip": "8.8.8.8", "country": "RS"})
        self.assertEqual(analytics.request_context("::1", _Hdrs(
            cf_connecting_ip="2001:4860:4860::8888", cf_ipcountry="DE", cf_ray="x")),
            {"ip": "2001:4860:4860::8888", "country": "DE"})
        bad = [
            ("203.0.113.9", good),                                                   # peer is not the tunnel: forgery
            ("127.0.0.1", _Hdrs(x_forwarded_for="8.8.8.8", cf_ipcountry="RS")),      # XFF is never trusted
            ("127.0.0.1", _Hdrs(cf_connecting_ip="8.8.8.8", cf_ipcountry="RS")),     # no Cf-Ray: not via Cloudflare
            ("127.0.0.1", _Hdrs(cf_connecting_ip="8.8.8.8", cf_ray="x", cf_ipcountry="RS", x_forwarded_for="1.1.1.1")),
            ("127.0.0.1", _Hdrs(cf_connecting_ip=["8.8.8.8", "1.1.1.1"], cf_ray="x", cf_ipcountry="RS")),  # duplicated
        ]
        for peer, h in bad[:3]:
            self.assertIsNone(analytics.request_context(peer, h), (peer, dict(h)))
        # XFF next to valid CF headers is ignored, not trusted: ip is still the CF one
        self.assertEqual(analytics.request_context("127.0.0.1", bad[3][1]), {"ip": "8.8.8.8", "country": "RS"})
        self.assertIsNone(analytics.request_context(*bad[4]))
        # a private / loopback / garbage address drops the whole context (country only travels with a valid IP, like Trail)
        for ip in ("10.0.0.5", "127.0.0.1", "192.168.1.1", "fe80::1", "not-an-ip", "8.8.8.8\nx", ""):
            self.assertIsNone(analytics.request_context("127.0.0.1", _Hdrs(
                cf_connecting_ip=ip, cf_ipcountry="RS", cf_ray="x")), ip)
        # country: two capital letters, not the unknown/Tor markers
        for c in ("XX", "T1", "rs", "RSX", "R", "", "R1", "1R", "R\n"):
            self.assertEqual(analytics.request_context("127.0.0.1", _Hdrs(
                cf_connecting_ip="8.8.8.8", cf_ipcountry=c, cf_ray="x")), {"ip": "8.8.8.8"}, c)
        self.assertIsNone(analytics.request_context("127.0.0.1", _Hdrs(cf_ray="x", cf_ipcountry="XX")))
        self.assertIsNone(analytics.request_context("127.0.0.1", _Hdrs(cf_ray="x", cf_ipcountry="RS")))  # no IP: no country

    def test_track_attaches_ip_top_level_and_country_property_only_when_bound(self):
        opener = _RecordingOpener()
        client = self._client(opener)
        client.track("pager_user_started", 1, {"platform": "pwa"})  # nothing bound
        tok = analytics.bind_request("127.0.0.1", _Hdrs(cf_connecting_ip="8.8.8.8", cf_ipcountry="RS", cf_ray="x"))
        try:
            client.track("pager_user_started", 1, {"platform": "pwa"})
        finally:
            analytics.unbind_request(tok)
        client.track("pager_user_started", 1, {"platform": "pwa"})  # unbound again
        client.flush()
        a, b, c = opener.calls[0]["payload"]["events"]
        for e in (a, c):
            self.assertNotIn("ip", e)
            self.assertNotIn("country", e["event_properties"])
        self.assertEqual((b["ip"], b["event_properties"]["country"]), ("8.8.8.8", "RS"))
        self.assertNotIn("ip", b["event_properties"])
        self.assertNotIn("country", b)

    def test_context_is_captured_in_the_calling_thread_not_the_sender(self):
        """Trail bug: the context was read in the pool thread and lost. Flush from another thread, after unbind."""
        import threading
        opener = _RecordingOpener()
        client = self._client(opener)
        tok = analytics.bind_request("127.0.0.1", _Hdrs(cf_connecting_ip="8.8.4.4", cf_ipcountry="DE", cf_ray="x"))
        client.track("pager_user_started", 5, {"platform": "webapp"})
        analytics.unbind_request(tok)
        t = threading.Thread(target=client.flush)
        t.start()
        t.join(5)
        ev = opener.calls[0]["payload"]["events"][0]
        self.assertEqual((ev["ip"], ev["event_properties"]["country"]), ("8.8.4.4", "DE"))

    # -- real HTTP handler, real threads (the _make_bot fixture spawns synchronously: it cannot see this class of bug)
    def test_real_http_login_carries_cloudflare_ip_country_and_ignores_forged_headers(self):
        import http.client
        opener = _RecordingOpener()
        helper = TestBotAnalyticsIntegration()
        helper.addCleanup = self.addCleanup
        bot, workdir = helper._make_bot(env_extra={
            "PAGER_AMPLITUDE": "1", "PAGER_AMPLITUDE_API_KEY": self.API_KEY,
            "PAGER_AMPLITUDE_ID_SALT": self.SALT}, opener=opener)
        static = os.path.join(workdir, "static")
        os.makedirs(static)
        srv = cc.WebServer(bot, "127.0.0.1", 0, static, io_timeout=5)
        srv.start()
        self.addCleanup(srv.stop)

        def login(headers):
            token = bot.new_login_token(101)
            c = http.client.HTTPConnection("127.0.0.1", srv.port, timeout=5)
            try:
                c.request("POST", "/api/login", body=json.dumps({"token": token}),
                          headers=dict({"Content-Type": "application/json"}, **headers))
                r = c.getresponse()
                r.read()
                return r.status
            finally:
                c.close()

        self.assertEqual(login({"Cf-Connecting-Ip": "8.8.8.8", "Cf-Ipcountry": "RS", "Cf-Ray": "1-FRA",
                                "X-Forwarded-For": "1.2.3.4"}), 200)
        self.assertEqual(login({"X-Forwarded-For": "1.2.3.4", "Cf-Ipcountry": "XX"}), 200)  # not via CF
        bot.analytics.flush()
        evs = [e for call in opener.calls for e in call["payload"]["events"] if e["event_type"] == "pager_user_started"]
        self.assertEqual(len(evs), 2, evs)
        self.assertEqual((evs[0]["ip"], evs[0]["event_properties"]["country"]), ("8.8.8.8", "RS"))
        self.assertEqual((evs[0]["event_properties"]["platform"], evs[0]["event_properties"]["source"]), ("server", "app"))
        self.assertNotIn("ip", evs[1])
        self.assertNotIn("country", evs[1]["event_properties"])
        self.assertNotIn("1.2.3.4", json.dumps(opener.calls))

    # -- deletion (User Privacy API, EU)
    def test_delete_user_posts_hashed_id_to_eu_privacy_api_with_basic_auth(self):
        import base64
        opener = _RecordingOpener()
        client = self._client(opener)
        self.assertTrue(client.delete_user(987654321))
        call = opener.calls[0]
        self.assertEqual(call["url"], "https://analytics.eu.amplitude.com/api/2/deletions/users")
        self.assertEqual(call["method"], "POST")
        auth = {k.lower(): v for k, v in call["headers"].items()}["authorization"]
        self.assertEqual(auth, "Basic " + base64.b64encode(("%s:%s" % (self.API_KEY, self.SECRET)).encode()).decode())
        body = call["payload"]
        self.assertEqual(body["user_ids"], [analytics.hash_user_id(self.SALT, 987654321)])
        self.assertEqual(body["ignore_invalid_id"], "True")
        self.assertNotIn("987654321", call["raw_body"])
        self.assertNotIn(self.SECRET, call["raw_body"])

    def test_delete_user_needs_secret_enabled_and_never_raises(self):
        opener = _RecordingOpener()
        no_secret = analytics.AmplitudeClient(enabled=True, api_key=self.API_KEY, id_salt=self.SALT,
                                              opener=opener, auto_start=False)
        self.assertFalse(no_secret.delete_user(1))
        off = analytics.AmplitudeClient(enabled=False, api_key=self.API_KEY, id_salt=self.SALT,
                                        secret_key=self.SECRET, opener=opener, auto_start=False)
        self.assertFalse(off.delete_user(1))
        self.assertFalse(self._client(opener).delete_user(None))
        self.assertEqual(opener.calls, [])

        def down(req, timeout, n):
            raise urllib.error.HTTPError(req.full_url, 403, "no", {}, io.BytesIO(b"x"))
        self.assertFalse(self._client(_RecordingOpener(down)).delete_user(1))

        def boom(req, timeout, n):
            raise socket.timeout("down")
        self.assertFalse(self._client(_RecordingOpener(boom)).delete_user(1))

    def test_validate_privacy_endpoint_is_exact(self):
        ok = "https://analytics.eu.amplitude.com/api/2/deletions/users"
        self.assertTrue(analytics.validate_endpoint(ok, kind="delete"))
        self.assertFalse(analytics.validate_endpoint(ok))  # the ingest check does not accept it
        for bad in ("https://amplitude.com/api/2/deletions/users", ok + "?x=1", ok.replace("https", "http"),
                    "https://analytics.eu.amplitude.com.evil.io/api/2/deletions/users", ok + "/../x"):
            self.assertFalse(analytics.validate_endpoint(bad, kind="delete"), bad)

    def test_secret_key_comes_from_env_and_is_scrubbed_from_children(self):
        env = {"PAGER_AMPLITUDE": "1", "PAGER_AMPLITUDE_API_KEY": self.API_KEY,
               "PAGER_AMPLITUDE_ID_SALT": self.SALT, "PAGER_AMPLITUDE_SECRET_KEY": self.SECRET}
        c = analytics.AmplitudeClient.from_environ(env, auto_start=False)
        self.assertTrue(c.can_delete)
        analytics.scrub_environ(env)
        self.assertEqual(env, {})

    def test_forget_cli_deletes_by_pseudonym_and_reports_exit_code(self):
        opener = _RecordingOpener()
        helper = TestBotAnalyticsIntegration()
        helper.addCleanup = self.addCleanup
        bot, _ = helper._make_bot(env_extra={
            "PAGER_AMPLITUDE": "1", "PAGER_AMPLITUDE_API_KEY": self.API_KEY,
            "PAGER_AMPLITUDE_ID_SALT": self.SALT, "PAGER_AMPLITUDE_SECRET_KEY": self.SECRET}, opener=opener)
        cfg = bot.cfg
        out = io.StringIO()
        self.assertEqual(cc.amplitude_forget_main(cfg, ["101"], client=self._client(opener), out=out), 0)
        self.assertEqual(opener.calls[0]["payload"]["user_ids"], [analytics.hash_user_id(self.SALT, 101)])
        self.assertNotIn(self.SECRET, out.getvalue())
        self.assertEqual(cc.amplitude_forget_main(cfg, [], client=self._client(opener), out=io.StringIO()), 2)
        self.assertEqual(cc.amplitude_forget_main(cfg, ["abc"], client=self._client(opener), out=io.StringIO()), 2)
        off = analytics.AmplitudeClient(enabled=False)
        self.assertEqual(cc.amplitude_forget_main(cfg, ["101"], client=off, out=io.StringIO()), 1)

        def down(req, timeout, n):
            raise socket.timeout("down")
        self.assertEqual(cc.amplitude_forget_main(cfg, ["101"], client=self._client(_RecordingOpener(down)),
                                                  out=io.StringIO()), 1)

if __name__ == "__main__":
    unittest.main()
