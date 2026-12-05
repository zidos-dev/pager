# Herdr native sessions

Pager's optional native backend is enabled by `CC_HERDR=auto` (the default) when
its Unix socket exists. `CC_HERDR=off` disables it. Set `CC_HERDR_SOCKET` to an
explicit local socket, or `CC_HERDR_SESSION` to use
`~/.config/herdr/sessions/<name>/herdr.sock`. Deployment configuration may
explicitly disable the backend; enabling a separate panel does not override it.
This change does not edit or restart any running service.

The installed offline schema (`herdr api schema --json`, protocol 22) defines:

* `agent.list {}` -> `result.agents`.
* `agent.get {target: pane_id}` -> `result.agent`.
* `agent.prompt {target: pane_id, text}` -> `result.type: agent_prompted`.
* `pane.read {pane_id, source: visible|recent, lines?}` -> `result.read.text`.

A terminal ID identifies the observed occupant; it is **not** an agent target.
Native references are separate `agent_session` objects with
`{source, agent, kind: id|path, value}`. Pager exposes only a matching-provider UUID
reference of kind `id` as `native_session_id` and `sessionId`. Path references are
never read as provider transcripts.

Protocol 22 is read-only in Pager. Its prompt operation cannot condition the write
on the captured native conversation identity. A process can change conversations
before observation catches up; checking identity before a normal prompt does not
close that race. Pager therefore advertises `capabilities.reply=false` and refuses
native sends. No guarded prompt capability is currently implemented or enabled.
A future writer requires an explicit supported contract; a protocol number or
provider name alone cannot grant reply access.

`GET /api/session/<h-id>` and list rows include canonical `provider`, opaque
`binding`, `native_session_id` (or null), and `capabilities`. The binding covers
socket incarnation, pane, terminal, provider, and observed native session reference.
An empty provider transcript is not represented as an assistant conversation;
read the pane screen instead.

`GET /api/session/<h-id>/screen?binding=<observed-binding>` uses the normal
authenticated local API. It requires the exact binding from the visible session
row, validates a unique matching pane/terminal before and after the read, and
returns `{menu:false, screen:string, binding:<same-binding>}` only on success.
Missing, stale, ambiguous, or changed bindings return `screen:null` without
contents or a binding echo. Cached list details are checked in the same way and
are invalidated when the observed binding changes. Existing Telegram Screen
uses the cached observed binding and the same checks. Read checks protect the
observed identity; they cannot detect a native conversation change that Herdr
has not yet observed.

Upload, archive, stop, permission, raw key, and command actions are denied for
Herdr sessions, including Telegram/group delivery routes. Claude and SDK routes
retain their existing contracts.

Run `python3 tests/herdr_native_smoke.py` for the opt-in real-binary smoke. It uses
a temporary HOME, disabled version/manifest update checks, and compiled synthetic
`codex`, `agy`, and `grok` executables. Its assertions cover discovery, native
send refusal with zero input bytes, and a bound local Screen API read. No real
provider is invoked and the isolated server is stopped afterward.
