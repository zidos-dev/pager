"""Optional server-side Amplitude analytics for Zidos Pager (off by default).

Standard library only. Events are sent ONLY when all three env vars are set:
  PAGER_AMPLITUDE=1
  PAGER_AMPLITUDE_API_KEY=<project api key>
  PAGER_AMPLITUDE_ID_SALT=<hmac salt>
Optional: PAGER_AMPLITUDE_SECRET_KEY (only for `zidos_pager.py amplitude-forget`, the EU User Privacy API deletion).

All user IDs are HMAC-SHA256 hashed with PAGER_AMPLITUDE_ID_SALT before leaving
the process. Only explicit allowlisted event names and property keys are kept.
Network delivery happens asynchronously on a bounded background queue and never
blocks or breaks the main bot/webapp request path.
"""
from collections import deque
import hashlib
import contextvars
import hmac
import ipaddress
import json
import math
import os
import posixpath
import re
import secrets
import socket
import sys
import threading
import time
import base64
import urllib.error
import urllib.parse
import urllib.request

AMPLITUDE_ENDPOINT = "https://api.eu.amplitude.com/2/httpapi"
ALLOWED_HOST = "api.eu.amplitude.com"
ALLOWED_PATH = "/2/httpapi"
DELETE_ENDPOINT = "https://analytics.eu.amplitude.com/api/2/deletions/users"
# kind -> (host, path): the User Privacy API lives on another host than ingest, each with its own exact allowlist entry
_ENDPOINTS = {"ingest": (ALLOWED_HOST, ALLOWED_PATH), "delete": ("analytics.eu.amplitude.com", "/api/2/deletions/users")}
DELETE_TIMEOUT_SECONDS = 10.0

MAX_QUEUE_SIZE = 1000
MAX_BATCH_SIZE = 50
MAX_PROP_LEN = 128
MAX_RAW_PROP_LEN = 512
MAX_RAW_ID_LEN = 256
HTTP_TIMEOUT_SECONDS = 3.0
MAX_RETRIES = 1
RETRY_DELAY_SECONDS = 1.0
FLUSH_INTERVAL_SECONDS = 5.0
MAX_RESPONSE_BYTES = 4096

ALLOWED_EVENTS = frozenset({
    "pager_wizard_completed",
    "pager_wizard_failed",
    "pager_install_started",
    "pager_install_completed",
    "pager_install_failed",
    "pager_user_started",
    "pager_user_returned",
    "pager_user_activated",
    "pager_session_started",
    "pager_message_sent",
    "pager_permission_decided",
    "pager_file_uploaded",
    "pager_voice_transcribed",
    "pager_action_failed",
})

ALLOWED_PROPS = frozenset({
    "platform",
    "source",
    "surface",
    "locale",
    "role",
    "engine",
    "decision",
    "step",
    "mode",
    "os",
    "provider",
    "update",
    "is_first",
    "action",
    "error",
    "count",
})

PLATFORMS = frozenset({"web", "ios", "android", "server"})
SOURCES = frozenset({"app", "landing", "email", "bot"})
# where the event came from (kept as `surface`) -> the owner-standard (platform, source). Pager sends every event from
# its server process, so platform is always "server"; the client is in `surface`. Telegram is the bot.
SURFACES = {
    "wizard": ("server", "app"),
    "telegram": ("server", "bot"),
    "pwa": ("server", "app"),
    "miniapp": ("server", "app"),
    "webapp": ("server", "app"),
}

ENUM_PROPS = {
    "platform": PLATFORMS,
    "source": SOURCES,
    "surface": frozenset(SURFACES),
    "role": frozenset({"console", "responder"}),
    "engine": frozenset({"claude", "sdk", "codex", "local", "groq", "openai", "stt"}),
    "decision": frozenset({"allow", "deny", "always", "everywhere", "decided"}),
    "step": frozenset({"target", "bot", "owner", "model"}),
    "mode": frozenset({"local", "ssh", "wsl"}),
    "provider": frozenset({
        "claude_login", "deepseek", "glm", "kimi", "openrouter",
        "anthropic", "custom", "grok", "gemini",
    }),
    "os": frozenset({"Linux", "Darwin", "Windows"}),
    "action": frozenset({"session_start", "message_send", "file_upload", "voice_stt"}),
    "update": frozenset({True, False}),
}

_ERROR_RE = re.compile(r"\A[a-z0-9_.:-]{1,64}\Z")
_LOCALE_RE = re.compile(r"\A[a-z]{2}(?:-[A-Z]{2})?\Z")


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


_DEFAULT_OPENER = urllib.request.build_opener(_NoRedirect)


def _default_log(msg):
    print(msg, file=sys.stderr, flush=True)


def validate_endpoint(url, kind="ingest"):
    """Verify URL matches the exact EU allowlist entry: ingest https://api.eu.amplitude.com/2/httpapi,
    delete https://analytics.eu.amplitude.com/api/2/deletions/users."""
    allowed_host, allowed_path = _ENDPOINTS[kind]
    if not isinstance(url, str) or not url or len(url) > 256:
        return False
    try:
        parts = urllib.parse.urlsplit(url)
        port = parts.port
    except ValueError:
        return False
    if parts.scheme.lower() != "https":
        return False
    if parts.username is not None or parts.password is not None:
        return False
    if port not in (None, 443):
        return False
    host = (parts.hostname or "").lower()
    if host != allowed_host:
        return False
    if parts.query or parts.fragment:
        return False
    norm_path = posixpath.normpath(parts.path or "")
    if norm_path != allowed_path or parts.path != allowed_path:
        return False
    return True


def hash_user_id(salt, raw_user_id):
    """Compute HMAC-SHA256 hex user_id. Returns None if salt or raw_user_id is missing."""
    if not isinstance(salt, str) or not salt:
        return None
    if raw_user_id is None or isinstance(raw_user_id, bool):
        return None
    raw = str(raw_user_id)[:MAX_RAW_ID_LEN].strip()
    if not raw:
        return None
    return hmac.new(salt.encode("utf-8"), raw.encode("utf-8"), hashlib.sha256).hexdigest()


def scrub_environ(environ=None):
    """Remove all PAGER_AMPLITUDE* variables from environ so child processes do not inherit them."""
    env = os.environ if environ is None else environ
    for k in [key for key in list(env) if key.startswith("PAGER_AMPLITUDE")]:
        env.pop(k, None)


_COUNTRY_RE = re.compile(r"[A-Z]{2}")
_NO_COUNTRY = frozenset({"XX", "T1"})  # Cloudflare: unknown / Tor
_REQUEST = contextvars.ContextVar("pager_amplitude_request", default=None)


def request_context(peer, headers):
    """{"ip", "country"} of the end user, ONLY for a request that came through the Cloudflare tunnel (country is an
    event property, ip a top-level field; the country travels only with a valid IP, as in Trail).

    The tunnel connects from loopback, so Cf-Connecting-Ip / Cf-Ipcountry are believed only from a loopback peer that also
    carries Cf-Ray (every Cloudflare request has it). X-Forwarded-For is never read. Duplicated headers are a forgery.
    A non-public or missing address drops the whole context, the country must be two capitals and not XX/T1. -> dict or None."""
    try:
        if peer not in ("127.0.0.1", "::1") or not headers.get("Cf-Ray"):
            return None
        ctx = {}
        ips, countries = headers.get_all("Cf-Connecting-Ip") or [], headers.get_all("Cf-Ipcountry") or []
        if len(ips) > 1:
            return None
        try:
            if not ips or not ipaddress.ip_address(ips[0].strip()).is_global:
                return None
        except ValueError:
            return None
        ctx["ip"] = ips[0].strip()
        if len(countries) == 1 and _COUNTRY_RE.fullmatch(countries[0]) and countries[0] not in _NO_COUNTRY:
            ctx["country"] = countries[0]
        return ctx or None
    except Exception:
        return None


def bind_request(peer, headers):
    """Bind the request context for the current thread (read in track() on the calling thread). -> token for unbind."""
    return _REQUEST.set(request_context(peer, headers))


def unbind_request(token):
    try:
        _REQUEST.reset(token)
    except (ValueError, TypeError):
        _REQUEST.set(None)


def _with_standard_platform(props):
    """Every event carries platform (web|ios|android|server) and source (app|landing|email|bot). Call sites pass the old
    surface name as `platform`; it moves to `surface`. Unknown or missing -> server/app."""
    if not isinstance(props, dict):
        return props
    out = dict(props)
    raw = out.get("platform")
    if isinstance(raw, str) and raw[:MAX_RAW_PROP_LEN] in SURFACES:
        out["surface"] = raw[:MAX_RAW_PROP_LEN]
        out["platform"], default_source = SURFACES[out["surface"]]
        out.setdefault("source", default_source)
    return out


def sanitize_enum_value(key, value):
    """Return allowlisted enum value for key, or 'other' when unknown."""
    allowed = ENUM_PROPS.get(key)
    if allowed is None:
        return "other"
    if key == "update":
        return value if isinstance(value, bool) else "other"
    if isinstance(value, str):
        bounded = value[:MAX_RAW_PROP_LEN]
        if bounded in allowed:
            return bounded
    return "other"


def sanitize_properties(props):
    """Keep only allowlisted keys with strictly validated, bounded scalar values."""
    if not isinstance(props, dict):
        return {}
    out = {}
    for key in ALLOWED_PROPS:
        if key not in props:
            continue
        val = props[key]
        if val is None:
            continue
        if key == "update":
            out[key] = val if isinstance(val, bool) else "other"
        elif key in ENUM_PROPS:
            out[key] = sanitize_enum_value(key, val)
        elif key == "error":
            if isinstance(val, str):
                bounded = val[:MAX_RAW_PROP_LEN]
                out[key] = bounded if _ERROR_RE.fullmatch(bounded) else "other"
            else:
                out[key] = "other"
        elif key == "count":
            if isinstance(val, int) and not isinstance(val, bool) and val >= 0:
                out[key] = val
        elif key == "is_first":
            if isinstance(val, bool):
                out[key] = val
        elif key == "locale":
            if isinstance(val, str):
                bounded = val[:MAX_RAW_PROP_LEN]
                if _LOCALE_RE.fullmatch(bounded):
                    out[key] = bounded
    return out


class AmplitudeClient:
    """Non-blocking, bounded-queue Amplitude HTTP V2 batch client (off by default)."""

    def __init__(
        self,
        enabled=False,
        api_key="",
        id_salt="",
        opener=None,
        log_fn=None,
        clock=time.time,
        max_queue_size=MAX_QUEUE_SIZE,
        max_batch_size=MAX_BATCH_SIZE,
        timeout=HTTP_TIMEOUT_SECONDS,
        flush_interval=FLUSH_INTERVAL_SECONDS,
        retry_delay=RETRY_DELAY_SECONDS,
        max_retries=MAX_RETRIES,
        auto_start=True,
        secret_key="",
    ):
        self._enabled_flag = bool(enabled)
        self._api_key = api_key.strip() if isinstance(api_key, str) else ""
        self._id_salt = id_salt.strip() if isinstance(id_salt, str) else ""
        self._secret_key = secret_key.strip() if isinstance(secret_key, str) else ""
        self._endpoint = AMPLITUDE_ENDPOINT
        self._opener = opener if opener is not None else _DEFAULT_OPENER
        self._log = log_fn if log_fn is not None else _default_log
        self._clock = clock
        self.max_queue_size = max(1, min(int(max_queue_size), MAX_QUEUE_SIZE))
        self.max_batch_size = max(1, min(int(max_batch_size), MAX_BATCH_SIZE))
        self.timeout = max(0.1, min(float(timeout), HTTP_TIMEOUT_SECONDS))
        self.flush_interval = max(0.05, float(flush_interval))
        self.retry_delay = max(0.0, float(retry_delay))
        self.max_retries = max(0, min(int(max_retries), MAX_RETRIES))
        self._auto_start = bool(auto_start)

        self._lock = threading.Lock()
        self._queue = deque()
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._worker = None
        self.dropped = 0

    def __repr__(self):
        return "<AmplitudeClient enabled=%s queued=%d>" % (self.enabled, len(self._queue))

    @classmethod
    def from_environ(cls, environ=None, **kwargs):
        env = os.environ if environ is None else environ
        return cls(
            enabled=(env.get("PAGER_AMPLITUDE") or "").strip() == "1",
            api_key=(env.get("PAGER_AMPLITUDE_API_KEY") or "").strip(),
            id_salt=(env.get("PAGER_AMPLITUDE_ID_SALT") or "").strip(),
            secret_key=(env.get("PAGER_AMPLITUDE_SECRET_KEY") or "").strip(),
            **kwargs,
        )

    @property
    def enabled(self):
        return bool(self._enabled_flag and self._api_key and self._id_salt)

    @property
    def can_delete(self):
        return bool(self.enabled and self._secret_key)

    def _ensure_worker_locked(self):
        if self._worker is None and not self._stop.is_set():
            t = threading.Thread(target=self._run_loop, name="zidos-pager-analytics", daemon=True)
            self._worker = t
            t.start()

    def start(self):
        """Start background sender thread if enabled."""
        if not self.enabled:
            return
        with self._lock:
            self._ensure_worker_locked()

    def track(self, event_type, raw_user_id, properties=None):
        """Enqueue a sanitized event off the critical path. Never raises."""
        try:
            if not self.enabled:
                return False
            if not isinstance(event_type, str) or event_type not in ALLOWED_EVENTS:
                return False
            user_id = hash_user_id(self._id_salt, raw_user_id)
            if not user_id:
                return False
            clean_props = sanitize_properties(_with_standard_platform(properties))
            if clean_props.get("platform") not in PLATFORMS:
                clean_props["platform"] = "server"
            if clean_props.get("source") not in SOURCES:
                clean_props["source"] = "app"
            ctx = _REQUEST.get()  # read HERE, in the calling thread: the sender thread has no request
            event = {
                "user_id": user_id,
                "event_type": event_type,
                "time": int(self._clock() * 1000),
                "insert_id": secrets.token_hex(16),
            }
            if ctx and ctx.get("ip"):
                event["ip"] = ctx["ip"]  # top-level field, never a caller-supplied property
                if ctx.get("country"):
                    clean_props["country"] = ctx["country"]  # trusted source only: not in ALLOWED_PROPS
            event["event_properties"] = clean_props
            with self._lock:
                if len(self._queue) >= self.max_queue_size:
                    self.dropped += 1
                    return False
                self._queue.append(event)
                if self._auto_start:
                    self._ensure_worker_locked()
                if len(self._queue) >= self.max_batch_size:
                    self._wake.set()
            return True
        except Exception:
            self._safe_log("analytics: track error")
            return False

    def delete_user(self, raw_user_id):
        """Ask the Amplitude EU User Privacy API to delete this user (by pseudonym). Never raises; True when accepted."""
        try:
            if not self.can_delete or not validate_endpoint(DELETE_ENDPOINT, kind="delete"):
                return False
            uid = hash_user_id(self._id_salt, raw_user_id)
            if not uid:
                return False
            body = json.dumps({"user_ids": [uid], "requester": "zidos-pager-forget", "ignore_invalid_id": "True"},
                              separators=(",", ":")).encode("utf-8")
            basic = base64.b64encode(("%s:%s" % (self._api_key, self._secret_key)).encode("utf-8")).decode("ascii")
            req = urllib.request.Request(
                DELETE_ENDPOINT, data=body, method="POST",
                headers={"Content-Type": "application/json", "Authorization": "Basic " + basic})
            with self._opener.open(req, timeout=DELETE_TIMEOUT_SECONDS) as resp:
                status = int(getattr(resp, "status", None) or resp.getcode() or 0)
                resp.read(MAX_RESPONSE_BYTES)
            return 200 <= status < 300
        except urllib.error.HTTPError as e:
            self._safe_log("analytics: deletion refused (HTTP %d)" % int(getattr(e, "code", 0) or 0))
            return False
        except Exception as e:
            self._safe_log("analytics: deletion failed (%s)" % type(e).__name__)
            return False

    def _pop_batch(self):
        batch = []
        with self._lock:
            while self._queue and len(batch) < self.max_batch_size:
                batch.append(self._queue.popleft())
        return batch

    def _safe_log(self, msg):
        try:
            self._log(msg)
        except Exception:
            pass

    def _send_batch(self, events, deadline=None):
        """Send one bounded batch to Amplitude EU HTTP V2 API. Never raises."""
        if not self.enabled or not events:
            return True
        batch = list(events)[:self.max_batch_size]
        if not validate_endpoint(self._endpoint):
            self._safe_log("analytics: invalid endpoint")
            return False
        try:
            payload = {"api_key": self._api_key, "events": batch}
            body = json.dumps(payload, separators=(",", ":"), ensure_ascii=True).encode("utf-8")
        except Exception as e:
            self._safe_log("analytics: encode failed (%s)" % type(e).__name__)
            return False

        req = urllib.request.Request(
            self._endpoint,
            data=body,
            headers={"Content-Type": "application/json", "Accept": "*/*"},
            method="POST",
        )

        for attempt in range(self.max_retries + 1):
            req_timeout = self.timeout
            if deadline is not None:
                remaining = deadline - time.monotonic()
                if remaining <= 0.0:
                    return False
                req_timeout = min(self.timeout, remaining)
            retryable = False
            err_msg = None
            try:
                with self._opener.open(req, timeout=req_timeout) as resp:
                    status = int(getattr(resp, "status", None) or resp.getcode() or 0)
                    resp.read(MAX_RESPONSE_BYTES)
                if 200 <= status < 300:
                    return True
                retryable = status == 429 or status >= 500
                err_msg = "analytics: send failed (HTTP %d)" % status
            except urllib.error.HTTPError as e:
                code = int(getattr(e, "code", 0) or 0)
                try:
                    e.read(MAX_RESPONSE_BYTES)
                except Exception:
                    pass
                try:
                    e.close()
                except Exception:
                    pass
                retryable = code == 429 or code >= 500
                err_msg = "analytics: send failed (HTTP %d)" % code
            except (urllib.error.URLError, TimeoutError, socket.timeout, OSError) as e:
                retryable = True
                err_msg = "analytics: send failed (%s)" % type(e).__name__
            except Exception as e:
                retryable = False
                err_msg = "analytics: send failed (%s)" % type(e).__name__

            if retryable and attempt < self.max_retries:
                wait_s = self.retry_delay
                if deadline is not None:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0.05:
                        self._safe_log(err_msg)
                        return False
                    wait_s = min(wait_s, remaining)
                if self._stop.wait(wait_s):
                    self._safe_log(err_msg)
                    return False
                if deadline is not None and time.monotonic() >= deadline:
                    self._safe_log(err_msg)
                    return False
                continue
            self._safe_log(err_msg)
            return False
        return False

    def flush(self, max_batches=None, timeout=None):
        """Synchronously drain queued events in bounded batches. Returns count of sent events."""
        if not self.enabled:
            return 0
        deadline = None
        if timeout is not None:
            deadline = time.monotonic() + max(0.0, float(timeout))
        sent = 0
        batches = 0
        while True:
            if max_batches is not None and batches >= max_batches:
                break
            if deadline is not None and time.monotonic() >= deadline:
                break
            batch = self._pop_batch()
            if not batch:
                break
            batches += 1
            if self._send_batch(batch, deadline=deadline):
                sent += len(batch)
            elif deadline is not None and time.monotonic() >= deadline:
                break
        return sent

    def _run_loop(self):
        while not self._stop.is_set():
            self._wake.wait(self.flush_interval)
            self._wake.clear()
            if self._stop.is_set():
                break
            try:
                self.flush()
            except Exception:
                self._safe_log("analytics: worker error")

    def close(self, flush=False, join_timeout=2.0, flush_timeout=HTTP_TIMEOUT_SECONDS):
        """Stop background thread cleanly (optional time-bounded final flush)."""
        deadline = None
        if flush and self.enabled:
            budget = max(0.0, min(float(flush_timeout), HTTP_TIMEOUT_SECONDS))
            deadline = time.monotonic() + budget
            try:
                self.flush(timeout=budget)
            except Exception:
                pass
        self._stop.set()
        self._wake.set()
        with self._lock:
            worker = self._worker
        if worker is not None and worker.is_alive() and worker is not threading.current_thread():
            wait_join = float(join_timeout)
            if deadline is not None:
                wait_join = min(wait_join, max(0.0, deadline - time.monotonic()))
            worker.join(timeout=wait_join)
