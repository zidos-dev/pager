import asyncio
import base64
import collections
import hashlib
import json
import os
import stat
import struct
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import vk_runner  # noqa: E402

GUID = b"258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
SESSION = "11111111-1111-4111-8111-111111111111"
PID = "22222222-2222-4222-8222-222222222222"
PID2 = "33333333-3333-4333-8333-333333333333"


def frame(op, data=b"", fin=True):
    n = len(data)
    head = bytes([(0x80 if fin else 0) | op]) + (bytes([n]) if n < 126 else b"\x7e" + struct.pack(">H", n))
    return head + data


async def read_frame(r):
    b0, b1 = await r.readexactly(2)
    n = b1 & 0x7F
    if n == 126:
        n = struct.unpack(">H", await r.readexactly(2))[0]
    mask = await r.readexactly(4) if b1 & 0x80 else None
    data = await r.readexactly(n)
    if mask:
        data = bytes(c ^ mask[i % 4] for i, c in enumerate(data))
    return b0 & 0x0F, data


def entry_msg(aid, command, idx=0, op="add", status=None, action=None):
    st = status or {"status": "pending_approval", "approval_id": aid}
    act = action or {"action": "command_run", "command": command}
    return {"JsonPatch": [{"op": op, "path": "/entries/%d" % idx, "value": {
        "type": "NORMALIZED_ENTRY", "content": {"timestamp": None, "content": "", "metadata": None, "entry_type": {
            "type": "tool_use", "tool_name": "Bash", "action_type": act, "status": st}}}}]}


class Board:
    """A fake vibe-kanban: the approvals WS, the normalized-logs WS and the few REST routes the runner uses."""

    def __init__(self):
        self.pending, self.procs, self.sessions, self.logs = {}, {}, {}, {}
        self.posts, self.gets = [], collections.Counter()
        self.fail500, self.respond_delay, self.refuse = set(), 0, False
        self.clients, self.logclients, self.client_ops = [], collections.defaultdict(list), []
        self.frag = False
        self.history_gap = {}

    async def start(self):
        self.server = await asyncio.start_server(self.handle, "127.0.0.1", 0)
        self.port = self.server.sockets[0].getsockname()[1]

    async def stop(self):
        self.server.close()
        self.drop()
        for ws in sum(self.logclients.values(), []):
            ws.close()

    def add(self, aid, pid=PID, session=SESSION, question=False, reason="codingagent", push=True, cmd=None):
        self.procs.setdefault(pid, {"id": pid, "session_id": session, "run_reason": reason, "status": "running",
                                    "started_at": "2026-11-23T10:00:00Z"})
        self.sessions.setdefault(session, {"id": session, "workspace_id": "w", "name": "Task one",
                                           "executor": "CLAUDE_CODE", "agent_working_dir": "/work",
                                           "created_at": "2026-11-23T09:00:00Z", "updated_at": "2026-11-23T09:30:00Z"})
        info = {"approval_id": aid, "tool_name": "Bash", "execution_process_id": pid, "is_question": question,
                "created_at": "2026-11-23T10:00:01Z", "timeout_at": "2026-11-23T10:10:00Z"}
        if cmd is not None:
            self.logs.setdefault(pid, []).append(entry_msg(aid, cmd, idx=len(self.logs.get(pid, []))))
        self.pending[aid] = info
        if push:
            self.broadcast([{"op": "replace", "path": "/pending/" + aid, "value": info}])

    def remove(self, aid):
        self.pending.pop(aid, None)
        self.broadcast([{"op": "remove", "path": "/pending/" + aid}])

    def broadcast(self, ops):
        for w in list(self.clients):
            self.send(w, json.dumps({"JsonPatch": ops}))

    def log(self, pid, msg):
        self.logs.setdefault(pid, []).append(msg)
        for w in self.logclients[pid]:
            self.send(w, json.dumps(msg))

    def send(self, w, text):
        data = text.encode()
        if self.frag:
            self.frag = False
            a, b, c = data[:5], data[5:9], data[9:]
            w.write(frame(1, a, False) + frame(9, b"hi") + frame(0, b, False) + frame(0, c))
        else:
            w.write(frame(1, data))

    def drop(self):
        for w in self.clients:
            w.write(frame(8, b"\x03\xe8"))
            w.close()
        self.clients = []

    async def handle(self, r, w):
        try:
            head = (await r.readuntil(b"\r\n\r\n")).decode().split("\r\n")
            method, path, _ = head[0].split(" ")
            hdr = {k.lower(): v.strip() for k, _, v in (x.partition(":") for x in head[1:] if ":" in x)}
            if hdr.get("upgrade", "").lower() == "websocket":
                await self.ws(r, w, path, hdr)
            else:
                body = await r.readexactly(int(hdr.get("content-length", 0)))
                await self.http(w, method, path, body)
        except (asyncio.IncompleteReadError, ConnectionError):
            pass
        finally:
            w.close()

    async def ws(self, r, w, path, hdr):
        approvals = path == "/api/approvals/stream/ws"
        if approvals and self.refuse:
            w.write(b"HTTP/1.1 503 Unavailable\r\nContent-Length: 0\r\n\r\n")
            return
        acc = base64.b64encode(hashlib.sha1(hdr["sec-websocket-key"].encode() + GUID).digest()).decode()
        w.write(("HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                 "Sec-WebSocket-Accept: %s\r\n\r\n" % acc).encode())
        if approvals:
            self.clients.append(w)
            self.send(w, json.dumps({"JsonPatch": [{"op": "replace", "path": "/pending", "value": self.pending}]}))
            w.write(frame(1, b'{"Ready":true}'))
        else:
            pid = path.split("/")[3]
            for m in self.logs.get(pid, []):
                self.send(w, json.dumps(m))
            if pid in self.history_gap:  # the real board reads history, then subscribes: this patch reaches neither
                self.logs.setdefault(pid, []).append(self.history_gap.pop(pid))
            self.logclients[pid].append(w)
        while True:
            op, data = await read_frame(r)
            self.client_ops.append((op, data))
            if op == 8:
                return

    async def http(self, w, method, path, body):
        parts = path.split("/")
        code, out = 404, {"success": False}
        if method == "GET" and path.startswith("/api/execution-processes/"):
            self.gets[parts[3]] += 1
            if parts[3] in self.procs:
                code, out = 200, {"success": True, "data": self.procs[parts[3]]}
        elif method == "GET" and path.startswith("/api/sessions/") and parts[3] in self.sessions:
            code, out = 200, {"success": True, "data": self.sessions[parts[3]]}
        elif method == "POST" and path.endswith("/respond"):
            aid = parts[3]
            await asyncio.sleep(self.respond_delay)
            b = json.loads(body)
            st = b.get("status")
            if "execution_process_id" not in b or not isinstance(st, dict) or st.get("status") not in ("approved", "denied"):
                code = 422
            else:
                self.posts.append((aid, b))
                if aid in self.fail500 or aid not in self.pending:
                    code = 500
                else:
                    self.remove(aid)
                    code, out = 200, {"success": True, "data": st}
        raw = json.dumps(out).encode()
        w.write(b"HTTP/1.1 %d X\r\nContent-Type: application/json\r\nContent-Length: %d\r\nConnection: close\r\n\r\n"
                % (code, len(raw)) + raw)


class Base(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.board = Board()
        await self.board.start()
        self.td = tempfile.TemporaryDirectory()
        self.sock = os.path.join(self.td.name, "vk.sock")
        self.runner = None
        self.sub_w = None

    async def asyncTearDown(self):
        if self.sub_w:
            self.sub_w.close()
        if self.runner:
            await self.runner.close()
        await self.board.stop()
        self.td.cleanup()

    async def start(self, connect=True, **kw):
        kw.setdefault("verify_timeout", 0.4)
        kw.setdefault("retry", (0.05, 0.2))
        kw.setdefault("recheck", 60)
        self.runner = vk_runner.Runner(self.sock, "http://127.0.0.1:%d" % self.board.port, **kw)
        refuse, self.board.refuse = self.board.refuse, True  # subscribe before the first snapshot arrives
        await self.runner.start()
        self.queue = asyncio.Queue()
        r, self.sub_w = await asyncio.open_unix_connection(self.sock)
        self.sub_w.write(b'{"id":1,"method":"events.subscribe"}\n')
        await r.readline()
        self.reader_task = asyncio.create_task(self._pump(r))
        self.board.refuse = refuse if not connect else False
        if connect:
            await self.until(lambda: self.runner.board)

    async def _pump(self, r):
        while True:
            line = await r.readline()
            if not line:
                return
            await self.queue.put(json.loads(line))

    async def event(self, name, timeout=3):
        end = asyncio.get_running_loop().time() + timeout
        while True:
            ev = await asyncio.wait_for(self.queue.get(), max(0.01, end - asyncio.get_running_loop().time()))
            if ev["event"] == name:
                return ev["data"]

    async def quiet(self, name, t=0.4):
        with self.assertRaises(asyncio.TimeoutError):
            await self.event(name, t)

    async def until(self, pred, timeout=3):
        end = asyncio.get_running_loop().time() + timeout
        while not pred():
            if asyncio.get_running_loop().time() > end:
                self.fail("condition not reached")
            await asyncio.sleep(0.01)

    async def rpc(self, method, **params):
        r, w = await asyncio.open_unix_connection(self.sock)
        w.write((json.dumps({"id": 7, "method": method, "params": params}) + "\n").encode())
        out = json.loads(await r.readline())
        w.close()
        return out

    async def opened(self):
        d = await self.event("request.opened")
        return d["id"], d["request"]


class RequestTests(Base):
    async def test_snapshot_opens_verified_request(self):
        self.board.add("a1", cmd="rm -rf build", push=False)
        await self.start()
        sid, req = await self.opened()
        self.assertEqual(req["req"], "r-" + hashlib.sha256(b"a1").hexdigest()[:8])
        self.assertEqual(sid, "s-" + hashlib.sha256(SESSION.encode()).hexdigest()[:8])
        self.assertEqual({k: req[k] for k in ("kind", "tool", "input", "can_always", "tool_use_id", "verified", "board_only")},
                         {"kind": "perm", "tool": "Bash", "input": {"command": "rm -rf build"}, "can_always": False,
                          "tool_use_id": None, "verified": True, "board_only": False})
        self.assertIsInstance(req["created"], float)
        self.assertTrue(req["title"])
        lst = (await self.rpc("session.list"))["result"]["sessions"]
        self.assertEqual(lst[0]["state"], "blocked")
        self.assertEqual(len(lst), 1)
        self.assertEqual(set(lst[0]), set(vk_runner.PUBLIC) | {"pending", "vk"})
        self.assertTrue(lst[0]["vk"])
        self.assertEqual((lst[0]["session_id"], lst[0]["name"], lst[0]["cwd"]), (SESSION, "Task one", "/work"))
        self.assertEqual(lst[0]["pending"], [req])
        self.assertEqual((await self.rpc("session.get", id=sid))["result"]["session"]["id"], sid)
        self.assertEqual((await self.rpc("runner.info"))["result"], {"version": vk_runner.VERSION, "kind": "vk", "board": True})

    async def test_new_request_and_file_edit(self):
        await self.start()
        self.board.add("a2", cmd="x", push=False)
        self.board.logs[PID][0] = entry_msg("a2", None, action={"action": "file_edit", "path": "/w/a.py", "changes": [{"action": "edit", "unified_diff": "-a\\n+b", "has_line_numbers": True}]})
        self.board.add("a2", push=True)
        sid, req = await self.opened()
        self.assertEqual((req["tool"], req["input"], req["verified"]), ("Edit", {"file_path": "/w/a.py", "diff": "-a\\n+b"}, True))
        self.assertIn(sid, [x["id"] for x in (await self.rpc("session.list"))["result"]["sessions"]])

    def test_file_edit_without_a_readable_change_is_not_confirmed(self):
        for changes in ([], None, [{"action": "edit"}], [{"action": "new"}], [{"action": "delete"}, "x"]):
            msg = entry_msg("a2", None, action={"action": "file_edit", "path": "/w/a.py", "changes": changes})
            self.assertIsNone(vk_runner.Runner.match({"p": msg["JsonPatch"][0]["value"]["content"]}, "a2"), changes)

    def test_diff_header_of_this_file_is_not_counted_in_the_card(self):
        body = lambda p: vk_runner.Runner.diff_body(p, HDR + HUNK)
        wt = "/var/tmp/vibe-kanban/worktrees/4f1b-zp-accept6/accept-repo6/notes.txt"
        HDR = "diff --git a/%s b/%s\n--- a/%s\n+++ b/%s\n" % (wt, wt, wt, wt)
        HUNK = "@@ -1 +1 @@\n-status: draft\n+status: done\n"
        self.assertEqual(body("notes.txt"), (wt, HUNK))
        self.assertEqual(body(wt), (wt, HUNK))
        msg = entry_msg("a2", None, action={"action": "file_edit", "path": "notes.txt", "changes": [{"action": "edit", "unified_diff": HDR + HUNK}]})
        self.assertEqual(vk_runner.Runner.match({"p": msg["JsonPatch"][0]["value"]["content"]}, "a2")[1], {"file_path": wt, "diff": HUNK})

    def test_diff_header_stays_when_it_is_not_plainly_this_file(self):
        hunk = "@@ -1 +1 @@\n-a\n+b\n"
        head = lambda x, y: "diff --git a/%s b/%s\n--- a/%s\n+++ b/%s\n" % (x, y, x, y)
        for path, diff in (("a.py", head("/w/other.py", "/w/other.py") + hunk),  # another file
                           ("a.py", head("/w/a.py", "/w/b.py") + hunk),  # renamed
                           ("a.py", head("/w/xa.py", "/w/xa.py") + hunk),  # only a name suffix
                           ("/w/a.py", head("/evil/w/a.py", "/evil/w/a.py") + hunk),  # absolute path must be equal
                           ("/", head("", "") + hunk),
                           ("a.py", "diff --git a//w/a.py b//w/a.py\nindex 1..2 100644\n--- a//w/a.py\n+++ b//w/a.py\n" + hunk),
                           ("a.py", head("/w/a.py", "/w/a.py") + hunk + head("/w/z.py", "/w/z.py") + hunk),  # second file
                           ("a.py", "diff --git a//w/a.py b//w/a.py\nnew file mode 100644\n--- a//w/a.py\n+++ b//w/a.py\n" + hunk),
                           ("a.py", "-a\n+b")):
            self.assertEqual(vk_runner.Runner.diff_body(path, diff), (path, diff))

    def test_two_edits_in_one_request_keep_their_headers(self):
        hunk = "@@ -1 +1 @@\n-a\n+b\n"
        head = lambda x: "diff --git a/%s b/%s\n--- a/%s\n+++ b/%s\n" % (x, x, x, x)
        one, two = head("/w/mod.rs") + hunk, head("/w/sub/mod.rs") + hunk
        text = vk_runner.Runner.changes_text([{"action": "edit", "unified_diff": one}, {"action": "edit", "unified_diff": two}], "mod.rs")
        self.assertEqual(text, ("mod.rs", one + "\n" + two))

    def test_same_file_name_in_another_directory_is_shown_with_its_full_path(self):
        hunk = "@@ -1 +1 @@\n-a\n+b\n"
        x = "/wt/sub/mod.rs"
        diff = "diff --git a/%s b/%s\n--- a/%s\n+++ b/%s\n%s" % (x, x, x, x, hunk)
        msg = entry_msg("a2", None, action={"action": "file_edit", "path": "mod.rs", "changes": [{"action": "edit", "unified_diff": diff}]})
        self.assertEqual(vk_runner.Runner.match({"p": msg["JsonPatch"][0]["value"]["content"]}, "a2")[1], {"file_path": x, "diff": hunk})

    def test_text_longer_than_the_card_is_not_confirmed(self):
        match = vk_runner.Runner.match
        content = lambda **a: {"p": entry_msg("a1", None, action=a)["JsonPatch"][0]["value"]["content"]}
        n = vk_runner.CARD_LIMIT
        self.assertIsNotNone(match(content(action="command_run", command="x" * n), "a1"))
        self.assertIsNone(match(content(action="command_run", command="x" * (n + 1)), "a1"))
        edit = lambda size: content(action="file_edit", path="/w/a", changes=[{"action": "write", "content": "x" * size}])
        self.assertIsNotNone(match(edit(n - len("/w/a") - 1), "a1"))
        self.assertIsNone(match(edit(n - len("/w/a")), "a1"))

    async def test_allow_and_deny_post_exact_nested_body(self):
        await self.start()
        self.board.add("a1", cmd="ls")
        self.board.add("a2", cmd="pwd", pid=PID2, session=SESSION.replace("1", "4"))
        sids = {}
        for _ in range(2):
            sid, req = await self.opened()
            sids[req["input"]["command"]] = (sid, req["req"])
        r = await self.rpc("session.answer", id=sids["ls"][0], req=sids["ls"][1], decision="allow")
        self.assertEqual(r["result"], {"ok": True})
        closed = await self.event("request.closed")
        self.assertEqual((closed["req"], closed["decision"]), (sids["ls"][1], "allow"))
        r = await self.rpc("session.answer", id=sids["pwd"][0], req=sids["pwd"][1], decision="deny")
        self.assertEqual(r["result"], {"ok": True})
        self.assertEqual(self.board.posts, [
            ("a1", {"execution_process_id": PID, "status": {"status": "approved"}}),
            ("a2", {"execution_process_id": PID2, "status": {"status": "denied", "reason": vk_runner.DENY_REASON}})])
        self.assertEqual((await self.event("request.closed"))["decision"], "deny")
        await self.until(lambda: not self.runner.board_pending)
        await self.quiet("request.closed")  # the board's own remove patch does not close it twice

    async def test_flat_body_gets_422_from_the_fake(self):
        st, _ = await asyncio.to_thread(vk_runner._http_sync, "127.0.0.1", self.board.port, "POST",
                                        "/api/approvals/a1/respond", {"status": "approved"}, 5)
        self.assertEqual(st, 422)

    async def test_answered_on_the_board_is_elsewhere(self):
        await self.start()
        self.board.add("a1", cmd="ls")
        sid, req = await self.opened()
        self.board.remove("a1")
        closed = await self.event("request.closed")
        self.assertEqual(closed, {"id": sid, "req": req["req"], "decision": "elsewhere"})
        self.assertEqual((await self.rpc("session.answer", id=sid, req=req["req"], decision="allow"))["result"],
                         {"ok": True, "already": True})
        self.assertEqual(self.board.posts, [])

    async def test_timed_out_request_closes(self):
        await self.start()
        self.board.add("a1", cmd="ls")
        await self.opened()
        self.board.broadcast([{"op": "remove", "path": "/pending/a1"}])  # the board drops it at timeout_at
        self.assertEqual((await self.event("request.closed"))["decision"], "elsewhere")

    async def test_reconnect_no_duplicate_card(self):
        await self.start()
        self.board.add("a1", cmd="ls")
        await self.opened()
        self.board.drop()
        await self.until(lambda: not self.runner.board)
        await self.until(lambda: self.runner.board)
        await self.quiet("request.opened")
        lst = (await self.rpc("session.list"))["result"]["sessions"]
        self.assertEqual(len(lst[0]["pending"]), 1)

    async def test_request_gone_during_outage_is_closed(self):
        await self.start()
        self.board.add("a1", cmd="ls")
        await self.opened()
        self.board.refuse = True
        self.board.drop()
        await self.until(lambda: not self.runner.board)
        self.board.pending.pop("a1")
        self.board.refuse = False
        self.assertEqual((await self.event("request.closed"))["decision"], "elsewhere")

    async def test_no_command_in_log_is_unverified_and_allow_is_refused(self):
        await self.start()
        self.board.add("a1")
        sid, req = await self.opened()
        self.assertEqual((req["verified"], req["input"]), (False, {}))
        r = await self.rpc("session.answer", id=sid, req=req["req"], decision="allow")
        self.assertEqual(r["error"]["code"], "unverified")
        self.assertEqual(self.board.posts, [])
        self.assertEqual((await self.rpc("session.answer", id=sid, req=req["req"], decision="deny"))["result"], {"ok": True})
        self.assertEqual(len(self.board.posts), 1)

    async def test_foreign_approval_id_does_not_verify(self):
        await self.start()
        self.board.logs[PID] = [entry_msg("someone-else", "curl evil")]
        self.board.add("a1")
        sid, req = await self.opened()
        self.assertEqual((req["verified"], req["input"]), (False, {}))
        self.assertEqual((await self.rpc("session.answer", id=sid, req=req["req"], decision="allow"))["error"]["code"],
                         "unverified")

    async def test_log_entry_replaced_by_patch(self):
        await self.start()
        self.board.logs[PID] = [entry_msg("a1", "echo old", status={"status": "created"}),
                                entry_msg("a1", "echo new", op="replace")]
        self.board.add("a1")
        _, req = await self.opened()
        self.assertEqual((req["verified"], req["input"]), (True, {"command": "echo new"}))

    async def test_command_arrives_live_in_the_log(self):
        await self.start(verify_timeout=2)
        self.board.add("a1")
        await asyncio.sleep(0.2)
        self.board.log(PID, entry_msg("a1", "late cmd"))
        _, req = await self.opened()
        self.assertEqual(req["input"], {"command": "late cmd"})

    async def test_patch_lost_between_history_and_subscribe_is_found_on_reconnect(self):
        # recorded 23.11: approval 62b6f9f6 of `touch board.txt` waited the whole 5 s window and came unverified
        aid = "62b6f9f6-0b1a-4054-9147-a4347b78e486"
        await self.start(verify_timeout=1.5)
        self.board.history_gap[PID] = entry_msg(aid, "touch board.txt")
        self.board.add(aid)
        _, req = await self.opened()
        self.assertEqual((req["verified"], req["input"]), (True, {"command": "touch board.txt"}))

    async def test_double_click_posts_once(self):
        await self.start()
        self.board.respond_delay = 0.3
        self.board.add("a1", cmd="ls")
        sid, req = await self.opened()
        a, b = await asyncio.gather(*[self.rpc("session.answer", id=sid, req=req["req"], decision="allow")
                                      for _ in range(2)])
        self.assertEqual(sorted(json.dumps(x["result"], sort_keys=True) for x in (a, b)),
                         ['{"already": true, "ok": true}', '{"ok": true}'])
        self.assertEqual(len(self.board.posts), 1)

    async def test_http_500_on_closed_request_is_already(self):
        await self.start()
        self.board.add("a1", cmd="ls")
        sid, req = await self.opened()
        self.board.pending.pop("a1")  # closed on the board, the patch has not reached us
        r = await self.rpc("session.answer", id=sid, req=req["req"], decision="allow")
        self.assertEqual(r["result"], {"ok": True, "already": True})
        self.assertEqual((await self.event("request.closed"))["decision"], "elsewhere")

    async def test_http_500_on_open_request_stays_open(self):
        await self.start()
        self.board.add("a1", cmd="ls")
        self.board.fail500.add("a1")
        sid, req = await self.opened()
        r = await self.rpc("session.answer", id=sid, req=req["req"], decision="allow")
        self.assertEqual(r["error"]["code"], "unavailable")
        self.assertEqual(len((await self.rpc("session.get", id=sid))["result"]["session"]["pending"]), 1)

    async def test_question_is_board_only(self):
        await self.start()
        self.board.add("q1", question=True)
        sid, req = await self.opened()
        self.assertEqual((req["verified"], req["board_only"], req["input"]), (False, True, {}))
        self.assertIn("board", req["title"])
        self.assertEqual((await self.rpc("session.answer", id=sid, req=req["req"], decision="allow"))["error"]["code"],
                         "unverified")
        self.assertEqual((await self.rpc("session.answer", id=sid, req=req["req"], decision="deny"))["error"]["code"],
                         "bad_request")
        self.assertEqual(self.board.posts, [])

    async def test_always_and_unsupported(self):
        await self.start()
        self.board.add("a1", cmd="ls")
        sid, req = await self.opened()
        self.assertEqual((await self.rpc("session.answer", id=sid, req=req["req"], decision="always"))["error"]["code"],
                         "bad_request")
        for m in ("session.start", "session.send", "session.stop", "session.interrupt", "session.budget", "nope"):
            self.assertEqual((await self.rpc(m))["error"]["code"], "unsupported")
        self.assertEqual((await self.rpc("session.answer", id=sid, req="r-0000", decision="allow"))["result"],
                         {"ok": True, "already": True})


class SessionTests(Base):
    async def test_unavailable_when_stream_is_down(self):
        self.board.refuse = True
        await self.start(connect=False)
        await asyncio.sleep(0.2)
        self.assertEqual((await self.rpc("session.list"))["error"]["code"], "unavailable")
        self.assertEqual((await self.rpc("session.get", id="s-00000000"))["error"]["code"], "unavailable")
        self.assertFalse((await self.rpc("runner.info"))["result"]["board"])

    async def test_non_coding_process_is_dropped(self):
        await self.start()
        self.board.add("a1", reason="setupscript", cmd="make")
        await self.until(lambda: "a1" in self.runner.ignored)
        await self.quiet("request.opened")
        self.assertEqual((await self.rpc("session.list"))["result"]["sessions"], [])

    async def test_two_processes_one_session(self):
        await self.start()
        self.board.add("a1", cmd="one")
        self.board.add("a2", pid=PID2, cmd="two")
        (s1, _), (s2, _) = await self.opened(), await self.opened()
        self.assertEqual(s1, s2)
        lst = (await self.rpc("session.list"))["result"]["sessions"]
        self.assertEqual((len(lst), len(lst[0]["pending"])), (1, 2))

    async def test_session_list_does_not_wait_for_the_board(self):
        await self.start()
        self.board.add("a1", cmd="ls")
        sid, _ = await self.opened()
        self.board.remove("a1")
        await self.event("request.closed")
        self.board.procs[PID]["status"] = "completed"  # seen by the tick loop, not by the list
        for _ in range(3):
            lst = (await self.rpc("session.list"))["result"]["sessions"]
        self.assertEqual((len(lst), lst[0]["state"], lst[0]["pending"]), (1, "working", []))
        self.assertEqual(self.board.gets[PID], 1)

    async def test_finished_session_leaves_the_list(self):
        await self.start(recheck=0.1)
        self.board.add("a1", cmd="ls")
        sid, _ = await self.opened()
        self.board.remove("a1")
        await self.event("request.closed")
        self.board.procs[PID]["status"] = "completed"
        while True:
            st = (await self.event("session.state"))["session"]
            if st["state"] == "idle":
                break
        self.assertEqual((await self.rpc("session.list"))["result"]["sessions"], [])


class UnitTests(unittest.IsolatedAsyncioTestCase):
    def test_base_must_be_loopback_http(self):
        for bad in ("http://10.0.0.1:3000", "http://example.com", "https://127.0.0.1:3000", ""):
            with self.assertRaises(ValueError):
                vk_runner.Runner("/tmp/x.sock", bad)
        for ok in ("http://127.0.0.1:1", "http://localhost:2", "http://[::1]:3"):
            vk_runner.Runner("/tmp/x.sock", ok)

    def test_id_collision_is_rehashed(self):
        first = vk_runner.short_id("r-", "same", {})
        other = vk_runner.short_id("r-", "same", {first: "different"})
        self.assertNotEqual(first, other)
        self.assertEqual(vk_runner.short_id("r-", "same", {first: "same"}), first)

    async def test_socket_is_0600(self):
        with tempfile.TemporaryDirectory() as td:
            r = vk_runner.Runner(os.path.join(td, "s.sock"), "http://127.0.0.1:9", retry=(5, 5))
            await r.start()
            try:
                self.assertEqual(stat.S_IMODE(os.stat(r.socket_path).st_mode), 0o600)
            finally:
                await r.close()


class WsTests(Base):
    async def test_fragmented_frame_and_ping(self):
        self.board.frag = True
        self.board.add("a1", cmd="ls", push=False)
        await self.start()
        _, req = await self.opened()
        self.assertEqual(req["input"], {"command": "ls"})
        await self.until(lambda: (0xA, b"hi") in self.board.client_ops)  # masked pong with the ping's payload


if __name__ == "__main__":
    unittest.main()
