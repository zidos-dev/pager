# Zidos Pager local API

A stable way for processes on the same host to talk to the Pager web server
without Telegram. Same endpoints as the mini-app (`/api/...`), authenticated by
a per-start bearer token.

## Token

On every start the web server generates a new random token and writes it
(mode `0600`) to `local-api.token` next to the state file, i.e.
`dirname(ZIDOS_PAGER_STATE)/local-api.token`
(default `~/.local/state/zidos-pager/local-api.token`; group bots have their own
state directory). Override the path with `CC_LOCAL_API_TOKEN_FILE`.
The file is removed on a clean stop. Re-read it after a restart.

## Request rules

- Server: `127.0.0.1:<CC_WEBAPP_PORT>` (default 18795).
- Header: `Authorization: Bearer <token>`.
- The request must come from `127.0.0.1` and must NOT carry `Cf-Connecting-Ip`,
  `X-Forwarded-For` or `Cf-Ray` (requests through the tunnel are rejected).
- Wrong or missing credentials: `401 {"error": "auth"}`.
- Acts as the first (sorted) allowed Telegram user.
- JSON request bodies up to 64 KiB (`Content-Type: application/json`).
  Wrong method on a known path: `405 {"error": "method"}`; unknown session id:
  `404 {"error": "no such session"}`; bad JSON: `400 {"error": "bad json"}`.

```sh
TOKEN=$(cat ~/.local/state/zidos-pager/local-api.token)
curl -s -H "Authorization: Bearer $TOKEN" http://127.0.0.1:18795/api/sessions
curl -s -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
  -d '{"text":"hello","key":"job-42-1"}' \
  http://127.0.0.1:18795/api/session/<id>/send
```

## GET /api/sessions

`200` with `{"quota", "topics", "bot", "lang", "voice", "sessions": [...]}`.
Each session row includes `id`, `name`, `group` (`wait|work|done|old|archived`),
`state` (e.g. `working`, `blocked`, `done`, `failed`), `detail`, `updated`,
`sdk`, `herdr`, `perm` (bool: a permission dialog is open), `perm_title`,
`perm_body`, `wait_question` (open question summary or `null`), `archived_at`.
`GET /api/session/<id>` returns one row plus its history and the open
question/permission.

## GET /api/session/<id>/history?before=<uuid>

An older page of the session feed. `before` is the `uuid` of the oldest entry
you already have (from `GET /api/session/<id>` or a previous page).

- `200 {"history": [...], "more": bool}`: up to 24 entries right before that
  entry, oldest first; `more` is `true` when older entries may exist (a cheap
  over-estimate: an empty next page is possible).
- Unknown `uuid` or no transcript: `{"history": [], "more": false}`.

## POST /api/session/<id>/stop

Stops the session of any kind (tmux: `claude stop <id>`, up to 30 s; SDK: the
runner stops it). Body is ignored.
`200 {"ok": bool, "stopped": bool, "error": str|null}`.

## POST /api/session/<id>/rename

Body: `{"name": "..."}`. The name is trimmed and cleaned; a manual name is never
replaced by an auto-generated one later.
`200 {"ok": bool, "status": "...", "error": str|null}`; an empty name gives
`ok: false`, `status: "empty"`.

## POST /api/session/<id>/send

Body: `{"text": "...", "key": "<idempotency key>"}`.

- Reply `200`: `{"ok": true, "error": null, "code": null}` on success.
- Failure: `{"ok": false, "error": "...", "code": ...}` with `code`:
  `empty` (blank text), `menu` (the session is waiting for an answer to a
  question or a dialog: use `answer`/`perm`), `error` (not delivered).
- `key` (optional, first 64 chars used, scoped to the session): a repeated send
  with the same key is not pasted again; the reply carries the first try's
  outcome plus `"dup": true`. A failed send releases the key so a retry really
  sends. Keys expire after a short TTL.
- Text that is a bare slash command known to the Pager is run as a command and
  the command's reply is returned instead.

## POST /api/session/<id>/answer

Answers the session's open question (AskUserQuestion). Body fields:

- `action`: `option` (with `index`, 1-based), `own` (with `text`), `next`,
  `submit`, `cancel`.
- `step` (optional int): the step you are answering. If the server is already on
  another step: `{"ok": false, "error": "The question is already on another
  step.", "question": {...}}` (stale).

Reply is always `200`: `{"ok": bool, "error": str|null, "question": view|null}`.
`question` is the current state: `tool_id`, `step`, `n`, `header`, `question`,
`multi`, `review` (all steps done, waiting for `submit`), `options`
(`label`, `description`, `marked`), `answers`. Errors: no open or already closed
question (`question: null`), `No such option`, `Empty answer`, `Unknown action`.

There is no polling interval: each call reads the session transcript tail at
that moment. A question you learned about elsewhere (e.g. the session's state)
may not be in the transcript yet for a second or two: on `question: null` right
after a new ask, retry after 1-2 s.

## POST /api/session/<id>/perm

Answers an open permission dialog. Body: `{"option": 1..9, "label": "...",
"sig": "...", "req": "..."}`.

- tmux sessions: `option` is the dialog row number `n`; `label` must equal that
  row's label and `sig` must equal the `sig` of the dialog you saw (from the
  session's `perm` view) - this protects against pressing a changed dialog.
- SDK sessions: `option` 1 allow, 2 always (this session), 3 deny, 4 allow with
  a broader rule; `req` is optional (defaults to the first pending request).
  `label`/`sig` are not used.
- Replies: `{"ok": true, "perm": view|null}` (the next dialog, if any);
  `{"ok": true, "already": true}`; `{"ok": false, "code": "closed"}` (no such
  dialog any more); `{"ok": false, "code": "stale", "perm": view}` (dialog
  changed; re-read `perm` and retry); `{"ok": false, "code": "stopped"}`;
  `{"ok": false, "code": "error", "error": "..."}`. Malformed option or label:
  `400 {"ok": false, "code": "bad", "error": "..."}`.

## POST /api/new

Creates a session. Body: `{"text": "<task, required>", "cwd": "<dir>",
"sdk": true|false, "model": "<name>"}`; `cwd` defaults to the configured default
folder, `model` empty means the default. (Multipart with files is also
accepted; see the mini-app.)

- `200 {"ok": true, "id": "<session id>"}`.
- `400 {"ok": false, "error": ...}`: empty text, folder not found, bad `model`,
  SDK runner unavailable.
- `502 {"ok": false, "error": ...}`: the session could not be created.
