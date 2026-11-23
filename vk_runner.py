#!/usr/bin/env python3
"""Zidos Pager runner for a vibe-kanban board (0.1.46): shows the board's permission requests in Pager.

Speaks the same line protocol as sdk_runner.py on a unix socket. Reads the board's approvals stream over a WebSocket
(stdlib client below), reads the command of a request from the process's normalized log, answers over
POST /api/approvals/{id}/respond. Pager cannot start or steer board sessions: those methods are `unsupported`.
"""
import argparse
import asyncio
import base64
import datetime
import hashlib
import http.client
import ipaddress
import json
import os
import secrets
import signal
import struct
import sys
import time
import urllib.parse

VERSION = "1"
MAX_LINE = 1 << 20
MAX_WS_MSG = 8 << 20
WS_GUID = b"258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
DENY_REASON = "Denied from Zidos Pager"
CARD_LIMIT = 600  # SDK_INPUT_LIMIT of zidos_pager.py: a longer text is cut in the card, so it cannot be allowed there
PUBLIC = ("id", "session_id", "cwd", "name", "model", "state", "detail", "budget_usd",
          "cost_usd", "created", "updated", "always", "chat", "write", "perms", "auto")


def log(*a):
    print("vk_runner:", *a, file=sys.stderr, flush=True)


class VkError(Exception):
    def __init__(self, code, message=""):
        super().__init__(message or code)
        self.code = code
        self.message = message or code


def check_base(base):
    """(host, port) of a loopback http base URL; anything else is refused."""
    u = urllib.parse.urlsplit(base or "")
    host = u.hostname or ""
    ok = host == "localhost"
    try:
        ok = ok or ipaddress.ip_address(host).is_loopback
    except ValueError:
        pass
    if u.scheme != "http" or not ok:
        raise ValueError("the board address must be http on loopback")
    return host, u.port or 80


def short_id(prefix, text, taken):
    """prefix + 8 hex of sha256(text); a collision with another text is rehashed with a salt."""
    for n in range(1000):
        h = hashlib.sha256((text if n == 0 else "%d:%s" % (n, text)).encode()).hexdigest()[:8]
        if taken.get(prefix + h, text) == text:
            return prefix + h
    raise VkError("internal", "id space exhausted")


def to_epoch(v, default):
    try:
        return datetime.datetime.fromisoformat(v).timestamp()
    except (TypeError, ValueError):
        return default


def unescape(seg):
    return seg.replace("~1", "/").replace("~0", "~")


# ---- minimal WebSocket client (RFC 6455, text messages) --------------------------------------------------

class WS:
    def __init__(self, reader, writer):
        self.r, self.w = reader, writer

    @classmethod
    async def connect(cls, host, port, path, timeout=10):
        r, w = await asyncio.wait_for(asyncio.open_connection(host, port, limit=MAX_WS_MSG), timeout)
        try:
            key = base64.b64encode(secrets.token_bytes(16)).decode()
            w.write(("GET %s HTTP/1.1\r\nHost: %s:%d\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                     "Sec-WebSocket-Key: %s\r\nSec-WebSocket-Version: 13\r\n\r\n" % (path, host, port, key)).encode())
            await w.drain()
            head = await asyncio.wait_for(r.readuntil(b"\r\n\r\n"), timeout)
            lines = head.decode("latin-1").split("\r\n")
            hdr = {k.strip().lower(): v.strip() for k, _, v in (x.partition(":") for x in lines[1:] if ":" in x)}
            want = base64.b64encode(hashlib.sha1(key.encode() + WS_GUID).digest()).decode()
            if " 101" not in lines[0] or hdr.get("sec-websocket-accept") != want:
                raise ConnectionError("websocket handshake refused")
        except BaseException:
            w.close()
            raise
        return cls(r, w)

    async def _frame(self):
        b0, b1 = await self.r.readexactly(2)
        n = b1 & 0x7F
        if n == 126:
            n = struct.unpack(">H", await self.r.readexactly(2))[0]
        elif n == 127:
            n = struct.unpack(">Q", await self.r.readexactly(8))[0]
        if n > MAX_WS_MSG:
            raise ConnectionError("frame too big")
        mask = await self.r.readexactly(4) if b1 & 0x80 else None
        data = await self.r.readexactly(n)
        if mask:
            data = bytes(c ^ mask[i % 4] for i, c in enumerate(data))
        return b0 & 0x80, b0 & 0x0F, data

    def _send_frame(self, op, data=b""):
        mask = secrets.token_bytes(4)
        n = len(data)
        head = bytes([0x80 | op]) + (bytes([0x80 | n]) if n < 126 else
                                     b"\xfe" + struct.pack(">H", n) if n < 65536 else b"\xff" + struct.pack(">Q", n))
        self.w.write(head + mask + bytes(c ^ mask[i % 4] for i, c in enumerate(data)))

    async def recv(self):
        """The next text message (fragments joined, ping answered); None when the peer closed."""
        buf, started = b"", False
        while True:
            fin, op, data = await self._frame()
            if op == 0x8:
                try:
                    self._send_frame(0x8, data[:2])
                    await self.w.drain()
                except Exception:
                    pass
                return None
            if op == 0x9:
                self._send_frame(0xA, data)
                await self.w.drain()
                continue
            if op == 0xA:
                continue
            if op in (0x1, 0x2):
                buf, started = data, True
            elif op == 0x0 and started:
                buf += data
            else:
                raise ConnectionError("bad websocket frame")
            if len(buf) > MAX_WS_MSG:
                raise ConnectionError("message too big")
            if fin:
                return buf.decode()

    async def send(self, text):
        self._send_frame(0x1, text.encode())
        await self.w.drain()

    def close(self):
        try:
            self._send_frame(0x8, b"\x03\xe8")
        except Exception:
            pass
        self.w.close()


def _http_sync(host, port, method, path, body, timeout):
    c = http.client.HTTPConnection(host, port, timeout=timeout)
    try:
        c.request(method, path, body=None if body is None else json.dumps(body),
                  headers={"Content-Type": "application/json"} if body is not None else {})
        r = c.getresponse()
        raw = r.read(4 << 20)
        try:
            return r.status, json.loads(raw)
        except ValueError:
            return r.status, None
    finally:
        c.close()


# ---- runner --------------------------------------------------------------------------------------------------

class Runner:
    def __init__(self, socket_path, base, verify_timeout=5.0, recheck=5.0, retry=(1.0, 30.0)):
        self.host, self.port = check_base(base)
        self.socket_path = os.path.expanduser(socket_path)
        self.verify_timeout, self.recheck, self.retry = verify_timeout, recheck, retry
        self.board = False
        self.board_pending = {}   # approval_id -> ApprovalInfo, as the board last said
        self.ignored = set()      # approval ids of processes that are not coding agents
        self.opening = set()
        self.reqs = {}            # approval_id -> request dict (open in Pager)
        self.req_ids = {}         # r-xxxx -> approval_id
        self.sess_ids = {}        # s-xxxx -> board session uuid
        self.procs = {}           # process uuid -> {session, status, started, checked}
        self.sess = {}            # board session uuid -> {name, cwd, model, created, updated, pid}
        self.answered = {}        # approval_id -> decision given through us
        self.inflight = set()
        self.settling = set()     # requests of the last snapshot still being opened: the list is not complete yet
        self.subscribers = set()
        self.server = None
        self.tasks = set()

    # -- board access
    async def http(self, method, path, body=None):
        try:
            return await asyncio.to_thread(_http_sync, self.host, self.port, method, path, body, 10)
        except (OSError, http.client.HTTPException) as e:
            raise VkError("unavailable", "board unreachable: " + type(e).__name__)

    def spawn(self, coro):
        t = asyncio.get_running_loop().create_task(coro)
        self.tasks.add(t)
        t.add_done_callback(self.tasks.discard)
        return t

    async def board_loop(self):
        delay = self.retry[0]
        while True:
            try:
                ws = await WS.connect(self.host, self.port, "/api/approvals/stream/ws")
                try:
                    got = False
                    while True:
                        msg = await ws.recv()
                        if msg is None:
                            break
                        if self.on_approvals_msg(msg) and not got:
                            got = True
                            self.settling = set(self.opening)
                            self.board = True
                            delay = self.retry[0]
                finally:
                    ws.close()
            except asyncio.CancelledError:
                raise
            except Exception as e:
                log("board stream:", type(e).__name__)
            self.board = False
            await asyncio.sleep(delay)
            delay = min(delay * 2, self.retry[1])

    def on_approvals_msg(self, msg):
        """Apply a frame; True when it carried approvals state."""
        try:
            data = json.loads(msg)
            ops = data.get("JsonPatch") if isinstance(data, dict) else None
            if not isinstance(ops, list):
                return False
            self.apply_pending_ops(ops)
        except (ValueError, AttributeError, TypeError) as e:
            log("bad approvals frame:", type(e).__name__)
            return False
        self.sync()
        return True

    def apply_pending_ops(self, ops):
        for op in ops:
            path, kind = op.get("path", ""), op.get("op")
            if path == "/pending" and kind in ("replace", "add") and isinstance(op.get("value"), dict):
                self.board_pending = {k: v for k, v in op["value"].items() if isinstance(v, dict)}
            elif path.startswith("/pending/"):
                aid = unescape(path[len("/pending/"):])
                if kind in ("replace", "add") and isinstance(op.get("value"), dict):
                    self.board_pending[aid] = op["value"]
                elif kind == "remove":
                    self.board_pending.pop(aid, None)

    def sync(self):
        for aid, info in self.board_pending.items():
            if aid not in self.reqs and aid not in self.opening and aid not in self.ignored and aid not in self.answered:
                self.opening.add(aid)
                self.spawn(self.open_request(aid, info))
        self.ignored &= set(self.board_pending)
        for aid in [a for a in self.reqs if a not in self.board_pending]:
            self.close_request(aid, self.answered.pop(aid, "elsewhere"))
        for aid in [a for a in self.answered if a not in self.board_pending and a not in self.reqs]:
            self.answered.pop(aid, None)

    # -- processes and sessions
    async def load_proc(self, pid):
        st, js = await self.http("GET", "/api/execution-processes/" + urllib.parse.quote(pid))
        d = js.get("data") if st == 200 and isinstance(js, dict) else None
        if not isinstance(d, dict) or not d.get("session_id"):
            raise VkError("unavailable", "process lookup failed")
        p = self.procs.setdefault(pid, {})
        p.update(session=d["session_id"], coding=d.get("run_reason") == "codingagent",
                 status=d.get("status"), started=d.get("started_at") or "", checked=time.monotonic())
        return p

    async def load_session(self, sid):
        info = self.sess.setdefault(sid, {"name": "", "cwd": "", "model": "", "created": time.time(),
                                          "updated": time.time(), "pid": None, "loaded": False})
        if info["loaded"]:
            return
        try:
            st, js = await self.http("GET", "/api/sessions/" + urllib.parse.quote(sid))
        except VkError:
            return
        d = js.get("data") if st == 200 and isinstance(js, dict) else None
        if isinstance(d, dict):
            info.update(name=d.get("name") or "", cwd=d.get("agent_working_dir") or "",
                        model=d.get("executor") or "", loaded=True,
                        created=to_epoch(d.get("created_at"), info["created"]),
                        updated=to_epoch(d.get("updated_at"), info["updated"]))

    def note_proc(self, pid, p):
        s = self.sess.setdefault(p["session"], {"name": "", "cwd": "", "model": "", "created": time.time(),
                                                "updated": time.time(), "pid": None, "loaded": False})
        cur = self.procs.get(s["pid"]) if s["pid"] else None
        if cur is None or p["started"] >= cur["started"]:
            s["pid"] = pid

    def sid_of(self, uuid):
        sid = short_id("s-", uuid, self.sess_ids)
        self.sess_ids[sid] = uuid
        return sid

    def open_reqs(self, uuid):
        return [r for r in self.reqs.values() if r["_session"] == uuid]

    def visible(self, uuid):
        s = self.sess[uuid]
        p = self.procs.get(s["pid"]) if s["pid"] else None
        return bool(self.open_reqs(uuid)) or bool(p and p["status"] == "running")

    def session_dict(self, uuid):
        s = self.sess[uuid]
        pend = self.open_reqs(uuid)
        p = self.procs.get(s["pid"]) if s["pid"] else None
        state = "blocked" if pend else "working" if p and p["status"] == "running" else "idle"
        d = {"id": self.sid_of(uuid), "session_id": uuid, "cwd": s["cwd"], "name": s["name"], "model": s["model"],
             "state": state, "detail": "", "budget_usd": None, "cost_usd": None, "created": s["created"],
             "updated": s["updated"], "always": [], "chat": False, "write": False, "perms": None, "auto": []}
        d["pending"] = [{k: v for k, v in r.items() if not k.startswith("_")} for r in pend]
        d["vk"] = True
        return d

    def emit(self, event, data):
        line = (json.dumps({"event": event, "data": data}, ensure_ascii=False) + "\n").encode()
        for w in list(self.subscribers):
            try:
                if w.is_closing():
                    raise ConnectionError
                w.write(line)
            except Exception:
                self.subscribers.discard(w)

    def emit_state(self, uuid):
        s = self.sess[uuid]
        s["updated"] = time.time()
        self.emit("session.state", {"session": self.session_dict(uuid)})

    async def refresh_running(self):
        """Re-read the status of running processes, at most once per `recheck` seconds each."""
        now = time.monotonic()
        todo = [(pid, p) for pid, p in self.procs.items()
                if p["status"] == "running" and now - p["checked"] >= self.recheck]
        for pid, p in todo:
            p["checked"] = now
        res = await asyncio.gather(*[self.load_proc(pid) for pid, _ in todo], return_exceptions=True)
        for (pid, p), r in zip(todo, res):
            if not isinstance(r, Exception) and r["status"] != "running":
                u = r["session"]
                if self.sess.get(u, {}).get("pid") == pid:
                    self.emit_state(u)

    async def tick_loop(self):
        while True:
            await asyncio.sleep(self.recheck)
            try:
                await self.refresh_running()
            except Exception as e:
                log("tick:", type(e).__name__)

    # -- requests
    async def open_request(self, aid, info):
        try:
            while aid in self.board_pending:
                try:
                    p = await self.load_proc(str(info.get("execution_process_id")))
                    break
                except VkError:
                    await asyncio.sleep(min(2.0, self.retry[1]))
            else:
                return
            if not p["coding"]:
                self.ignored.add(aid)
                return
            uuid = p["session"]
            self.note_proc(str(info.get("execution_process_id")), p)
            await self.load_session(uuid)
            found = None if info.get("is_question") else await self.find_command(str(info["execution_process_id"]), aid)
            if aid not in self.board_pending or aid in self.reqs:
                return
            tool, inp = found or (str(info.get("tool_name") or "Tool"), {})
            q = info.get("is_question") is True
            r = {"req": short_id("r-", aid, self.req_ids), "kind": "perm", "tool": tool, "tool_use_id": None,
                 "input": inp, "can_always": False, "created": to_epoch(info.get("created_at"), time.time()),
                 "title": ("Question from the agent: answer it on the board" if q else
                           "vibe-kanban: " + tool + ("" if found else " (command not confirmed)")),
                 "verified": found is not None, "board_only": q,
                 "_approval": aid, "_session": uuid, "_process": str(info["execution_process_id"])}
            self.req_ids[r["req"]] = aid
            self.reqs[aid] = r
            self.emit_state(uuid)  # first: Pager learns the session's name before it draws the card
            self.emit("request.opened", {"id": self.sid_of(uuid),
                                         "request": {k: v for k, v in r.items() if not k.startswith("_")}})
        except Exception as e:
            log("open request:", type(e).__name__)
        finally:
            self.opening.discard(aid)
            self.settling.discard(aid)

    async def find_command(self, pid, aid):
        """(tool, input) from the log entry whose pending_approval id is exactly `aid`, within verify_timeout.

        The board reads its history before it subscribes, so a patch landing between the two reaches neither:
        that connection never sees it, a new one finds it in the history."""
        start = time.monotonic()
        deadline = start + self.verify_timeout
        window, tries, why, seen = 0.3, 0, "timeout", 0
        while aid in self.board_pending and time.monotonic() < deadline:
            tries += 1
            hit, why, seen = await self.read_command(pid, aid, min(window, deadline - time.monotonic()))
            if hit:
                if tries > 1:
                    log("verified on reconnect", aid[:8], "tries=%d" % tries, "%.2fs" % (time.monotonic() - start))
                return hit
            if why != "timeout":
                break
            window *= 2
        log("unverified", aid[:8], "why=%s" % why, "tries=%d" % tries, "entries=%d" % seen,
            "%.2fs" % (time.monotonic() - start))
        return None

    async def read_command(self, pid, aid, window):
        """One connection to the log -> (hit or None, why it ended, entries seen)."""
        entries = {}
        deadline = time.monotonic() + window
        ws = None
        try:
            ws = await WS.connect(self.host, self.port, "/api/execution-processes/%s/normalized-logs/ws" % pid,
                                  timeout=window)
            while True:
                left = deadline - time.monotonic()
                if left <= 0:
                    return None, "timeout", len(entries)
                msg = await asyncio.wait_for(ws.recv(), left)
                if msg is None:
                    return None, "closed", len(entries)
                data = json.loads(msg)
                if not isinstance(data, dict):
                    continue
                if data.get("finished"):
                    return None, "finished", len(entries)
                changed = {}  # only this frame's entries: rescanning the whole log is quadratic on long runs
                for op in data.get("JsonPatch") or []:
                    path, kind, val = op.get("path", ""), op.get("op"), op.get("value")
                    if not path.startswith("/entries/"):
                        continue
                    if kind in ("add", "replace") and isinstance(val, dict) and val.get("type") == "NORMALIZED_ENTRY":
                        entries[path] = changed[path] = val.get("content")
                    elif kind == "remove":
                        entries.pop(path, None)
                        changed.pop(path, None)
                hit = self.match(changed, aid)
                if hit:
                    return hit, "found", len(entries)
        except asyncio.TimeoutError:
            return None, "timeout", len(entries)
        except (OSError, ValueError, ConnectionError, asyncio.IncompleteReadError, AttributeError, TypeError) as e:
            return None, type(e).__name__, len(entries)
        finally:
            if ws:
                ws.close()

    @staticmethod
    def match(entries, aid):
        for e in entries.values():
            t = (e or {}).get("entry_type") if isinstance(e, dict) else None
            t = t if isinstance(t, dict) else {}
            st = t.get("status") if isinstance(t.get("status"), dict) else {}
            if t.get("type") == "tool_use" and st.get("status") == "pending_approval" and st.get("approval_id") == aid:
                a = t.get("action_type") if isinstance(t.get("action_type"), dict) else {}
                if a.get("action") == "command_run" and isinstance(a.get("command"), str) and a["command"]:
                    return ("Bash", {"command": a["command"]}) if len(a["command"]) <= CARD_LIMIT else None
                if a.get("action") == "file_edit" and isinstance(a.get("path"), str) and a["path"]:
                    path, diff = Runner.changes_text(a.get("changes"), a["path"])
                    fits = len(path) <= 200 and len(path) + 1 + len(diff) <= CARD_LIMIT
                    return ("Edit", {"file_path": path, "diff": diff}) if diff and fits else None
        return None

    @staticmethod
    def diff_body(path, diff):
        """(path to show, text): the hunks without git's header when it names this file. A relative path may match
        another directory's file of that name, so the card then shows the full path the header declares."""
        lines = diff.split("\n")
        at = next((i for i, l in enumerate(lines) if l.startswith("@@")), -1)
        if at != 3 or any(l.startswith("diff --git") for l in lines[at:]):
            return path, diff
        old, new = lines[1], lines[2]
        name = old[6:]
        if not (old.startswith("--- a/") and new == "+++ b/" + name and lines[0] == "diff --git a/%s b/%s" % (name, name)):
            return path, diff
        same = name == path or (not path.startswith("/") and name.endswith("/" + path))
        return (name, "\n".join(lines[at:])) if same else (path, diff)

    @staticmethod
    def changes_text(changes, path):
        """(path to show, what the edit will do); the text is "" when any part is unknown, so it is never allowed unseen."""
        if not isinstance(changes, list) or not changes:
            return path, ""
        if len(changes) == 1 and isinstance(changes[0], dict) and changes[0].get("action") == "edit" and isinstance(changes[0].get("unified_diff"), str):
            return Runner.diff_body(path, changes[0]["unified_diff"])
        out = []
        for c in changes:
            kind = c.get("action") if isinstance(c, dict) else None
            key = {"write": "content", "edit": "unified_diff", "rename": "new_path"}.get(kind)
            if kind == "delete":
                out.append("delete file")
            elif key and isinstance(c.get(key), str):
                out.append("rename to " + c[key] if kind == "rename" else c[key])
            else:
                return path, ""
        return path, "\n".join(out)

    def close_request(self, aid, decision):
        r = self.reqs.pop(aid, None)
        if r is None:
            return
        self.emit("request.closed", {"id": self.sid_of(r["_session"]), "req": r["req"], "decision": decision})
        self.emit_state(r["_session"])

    # -- methods
    async def dispatch(self, method, p):
        if not isinstance(p, dict):
            raise VkError("bad_request", "params must be an object")
        fn = getattr(self, "m_" + method.replace(".", "_"), None) if isinstance(method, str) else None
        if fn is None:
            raise VkError("unsupported", "board sessions are driven on the board")
        return await fn(p)

    async def m_runner_info(self, p):
        return {"version": VERSION, "kind": "vk", "board": self.board}

    async def m_session_list(self, p):
        if not self.board or self.settling:  # an incomplete list would make Pager close live cards
            raise VkError("unavailable", "the board stream is not connected")
        return {"sessions":[self.session_dict(u) for u in list(self.sess) if self.visible(u)]}

    async def m_session_get(self, p):
        if not self.board or self.settling:
            raise VkError("unavailable", "the board stream is not connected")
        sid = p.get("id")
        uuid = self.sess_ids.get(sid) if isinstance(sid, str) else None
        if uuid not in self.sess:
            raise VkError("not_found", "no such session")
        return {"session": self.session_dict(uuid)}

    async def m_session_answer(self, p):
        sid, req, decision = p.get("id"), p.get("req"), p.get("decision")
        if decision not in ("allow", "always", "deny"):
            raise VkError("bad_request", "decision must be allow or deny")
        if decision == "always":
            raise VkError("bad_request", "always is not available for board requests")
        uuid = self.sess_ids.get(sid) if isinstance(sid, str) else None
        if uuid not in self.sess:
            raise VkError("not_found", "no such session")
        aid = self.req_ids.get(req) if isinstance(req, str) else None
        r = self.reqs.get(aid)
        if r is None or r["_session"] != uuid or aid in self.inflight:
            return {"ok": True, "already": True}
        if r["board_only"]:
            raise VkError("bad_request" if decision == "deny" else "unverified", "answer this question on the board")
        if decision == "allow" and not r["verified"]:
            raise VkError("unverified", "the command is not confirmed: decide on the board")
        body = {"execution_process_id": r["_process"],
                "status": {"status": "approved"} if decision == "allow"
                else {"status": "denied", "reason": DENY_REASON}}
        self.inflight.add(aid)
        self.answered[aid] = decision  # the board's remove patch may arrive before its HTTP answer
        try:
            st, _ = await self.http("POST", "/api/approvals/%s/respond" % urllib.parse.quote(aid, safe=""), body)
            if st == 200:
                self.close_request(aid, decision)
                return {"ok": True}
            if st == 500:  # the board also says 500 for a request that is already closed: look at its state
                if aid not in await self.fetch_pending():
                    self.close_request(aid, "elsewhere")
                    return {"ok": True, "already": True}
            raise VkError("unavailable", "the board refused the answer (HTTP %d)" % st)
        except BaseException:
            if aid in self.reqs:
                self.answered.pop(aid, None)
            raise
        finally:
            self.inflight.discard(aid)

    async def fetch_pending(self):
        ws = None
        try:
            ws = await WS.connect(self.host, self.port, "/api/approvals/stream/ws", timeout=5)
            while True:
                msg = await asyncio.wait_for(ws.recv(), 5)
                if msg is None:
                    break
                ops = (json.loads(msg) or {}).get("JsonPatch")
                for op in ops if isinstance(ops, list) else []:
                    if op.get("path") == "/pending" and isinstance(op.get("value"), dict):
                        return set(op["value"])
        except (asyncio.TimeoutError, OSError, ValueError, ConnectionError, asyncio.IncompleteReadError,
                AttributeError):
            pass
        finally:
            if ws:
                ws.close()
        raise VkError("unavailable", "the board state could not be read")

    # -- server
    async def handle(self, reader, writer):
        try:
            try:
                line = await reader.readline()
            except (ValueError, asyncio.LimitOverrunError):
                await self.send(writer, {"id": None, "error": {"code": "too_big", "message": "line too long"}})
                return
            if not line:
                return
            try:
                req = json.loads(line)
                if not isinstance(req, dict):
                    raise ValueError
            except ValueError:
                await self.send(writer, {"id": None, "error": {"code": "bad_request", "message": "invalid JSON"}})
                return
            rid, method = req.get("id"), req.get("method")
            if method == "events.subscribe":
                await self.send(writer, {"id": rid, "result": {"subscribed": True}})
                self.subscribers.add(writer)
                try:
                    while await reader.read(65536):
                        pass
                finally:
                    self.subscribers.discard(writer)
                return
            try:
                out = {"id": rid, "result": await self.dispatch(method, req.get("params") or {})}
            except VkError as e:
                out = {"id": rid, "error": {"code": e.code, "message": e.message}}
            except Exception as e:
                log("internal error", str(method), type(e).__name__)
                out = {"id": rid, "error": {"code": "internal", "message": type(e).__name__}}
            await self.send(writer, out)
        except (ConnectionError, asyncio.IncompleteReadError):
            pass
        finally:
            try:
                writer.close()
            except Exception:
                pass

    @staticmethod
    async def send(writer, obj):
        writer.write((json.dumps(obj, ensure_ascii=False) + "\n").encode())
        await writer.drain()

    async def start(self):
        d = os.path.dirname(self.socket_path)
        if d:
            os.makedirs(d, mode=0o700, exist_ok=True)
        try:
            os.unlink(self.socket_path)
        except FileNotFoundError:
            pass
        old = os.umask(0o177)
        try:
            self.server = await asyncio.start_unix_server(self.handle, path=self.socket_path, limit=MAX_LINE)
        finally:
            os.umask(old)
        os.chmod(self.socket_path, 0o600)
        self.spawn(self.board_loop())
        self.spawn(self.tick_loop())

    async def close(self):
        if self.server is not None:
            self.server.close()
        for t in list(self.tasks):
            t.cancel()
        await asyncio.gather(*self.tasks, return_exceptions=True)
        for w in list(self.subscribers):
            try:
                w.close()
            except Exception:
                pass
        self.subscribers.clear()
        try:
            os.unlink(self.socket_path)
        except OSError:
            pass


async def serve(socket_path, base):
    runner = Runner(socket_path, base)
    await runner.start()
    log("listening")
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, stop.set)
    await stop.wait()
    await runner.close()


def main(argv=None):
    ap = argparse.ArgumentParser(prog="vk_runner")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sp = sub.add_parser("serve")
    sp.add_argument("--socket")
    sp.add_argument("--base")
    a = ap.parse_args(argv)
    sock = a.socket or os.environ.get("CC_VK_SOCKET") or "~/.local/state/zidos-pager/vk.sock"
    base = a.base or os.environ.get("CC_VK_URL") or ""
    try:
        check_base(base)
    except ValueError as e:
        sys.exit("vk_runner: %s" % e)
    asyncio.run(serve(sock, base))


if __name__ == "__main__":
    main()
