# Zidos Pager — Amplitude Tracking Plan

Server-side product analytics for Zidos Pager. Strictly opt-in and **disabled by default**.

## Configuration & Opt-Out

Events are sent only when all three environment variables are set:

- `PAGER_AMPLITUDE=1` (any other value or unset keeps analytics completely off with zero network calls)
- `PAGER_AMPLITUDE_API_KEY` — Amplitude project API key
- `PAGER_AMPLITUDE_ID_SALT` — HMAC-SHA256 salt for pseudonymizing user IDs

Delivery details:
- Transport: Python stdlib `urllib.request` with `_NoRedirect` handler to exact EU endpoint `https://api.eu.amplitude.com/2/httpapi` (timeout ≤ 3 s, bounded background queue ≤ 1000 events, max batch size 50, max 1 retry).
- No browser SDK and no session replay in Pager (server-side only).
- Child Claude Code / SDK processes spawned by `sdk_runner.py` have all `PAGER_AMPLITUDE*` environment variables scrubbed.
- Instance-level opt-out: leave `PAGER_AMPLITUDE` unset or set `PAGER_AMPLITUDE=0` in `~/.config/zidos-pager/env`. (Pager has no per-user telemetry toggle in bot/webapp UI settings.)
- Project: one EU Amplitude project for Pager (your own, on a self-host). No UTM and no browser SDK: Pager has no acquisition page, the landing site is tracked separately.

## IP address and country

- Web events carry an `ip` (top-level Amplitude field) and a `country` event property **only** when the request reached Pager through the Cloudflare tunnel: the peer is loopback, `Cf-Ray` is present, `Cf-Connecting-Ip` is a single public address and `Cf-Ipcountry` is two capital letters other than `XX`/`T1`. `country` travels only together with a valid IP (same rule as Trail). `X-Forwarded-For` is never read; a duplicated header drops the whole context. Callers cannot pass either value: `ip` and `country` are set by the client from the trusted context alone, so `country` is not in `ALLOWED_PROPS`.
- The context is bound in the HTTP handler and read in `AmplitudeClient.track()` on the calling thread, before the event goes to the sender thread.
- Events from the Telegram bot, the setup wizard and any request that did not come through Cloudflare carry neither value, and Pager never sends `$remote`, so Amplitude does not geolocate the server's own address.
- Amplitude resolves the approximate location from the IP it receives (the `country` property is Cloudflare's, sent next to it). To keep no IP at rest, ask Amplitude support to drop IP addresses after ingestion.

## Deleting a user

`zidos_pager.py amplitude-forget TELEGRAM_ID ...` posts the HMAC pseudonym to the EU User Privacy API (`https://analytics.eu.amplitude.com/api/2/deletions/users`, Basic auth with the API key and `PAGER_AMPLITUDE_SECRET_KEY`). Exit code 0 means Amplitude accepted the request, 1 refused or not configured, 2 bad arguments. Remove the user from `TG_ALLOWED_USERS` (or revoke the device) first, otherwise new events recreate the profile. Do not keep the secret key in the service's env file; pass it only for this command.

## Identity & Privacy (What We Never Send)

- `user_id` is always `HMAC-SHA256(PAGER_AMPLITUDE_ID_SALT, internal_id)` in lowercase hex (never raw Telegram `chat_id`, user ID, or username). For the local setup wizard before owner confirmation, `internal_id` is an ephemeral per-run random token.
- All event properties pass through both a key allowlist (`analytics.ALLOWED_PROPS`) and strict per-property value validation (`analytics.ENUM_PROPS` / regex / type checks; unknown enum or `error` values normalize to `"other"`).
- **Never sent:** message texts, prompts, assistant replies, file paths, file contents, directory names, user names, `@username`, emails, raw `chat_id`, tokens, API keys, SSH hostnames, or raw exception messages.

## Events

Naming convention: `pager_<object>_<action>`. Every event listed below matches `analytics.ALLOWED_EVENTS` in `analytics.py` and the emitters in `setup.py` and `zidos_pager.py`.

| Event | Stage | Trigger (When Sent) | Properties (Name: Type) |
|---|---|---|---|
| `pager_wizard_completed` | Wizard onboarding | Setup wizard step succeeds (`target`, `bot`, `owner`, `model`) in `setup.py` | `platform: str`, `locale: str`, `step: str`, `mode: str?`, `os: str?`, `provider: str?` |
| `pager_wizard_failed` | Errors & drop-offs | Setup wizard step returns an error (`target`, `bot`, `owner`, `model`) in `setup.py` | `platform: str`, `locale: str`, `step: str`, `error: str`, `mode: str?`, `os: str?`, `provider: str?` |
| `pager_install_started` | Install & first run | Install wizard starts deploying service in `setup.py` | `platform: str`, `locale: str`, `mode: str`, `os: str`, `provider: str`, `update: bool` |
| `pager_install_completed` | Install & first run | Install wizard finishes deployment and verifies service + test message | `platform: str`, `locale: str`, `mode: str`, `os: str`, `provider: str`, `update: bool` |
| `pager_install_failed` | Errors & drop-offs | Install wizard fails during deployment (reports static stage code only) | `platform: str`, `locale: str`, `mode: str`, `os: str`, `provider: str`, `update: bool`, `error: str` |
| `pager_user_started` | Install & first run | User runs `/start` in Telegram, logs into PWA (`/api/login`), or opens Mini App (`/api/tg/session`) | `platform: str`, `locale: str`, `role: str`, `is_first: bool` |
| `pager_user_returned` | Repeat visits | Previously seen user returns on a new UTC day via `/start`, PWA login, Mini App auth, or `/api/sessions` | `platform: str`, `locale: str`, `role: str` |
| `pager_user_activated` | Activation | User's first successful Claude Code / SDK session created via Pager (`do_new`) | `platform: str`, `locale: str`, `role: str`, `engine: str` |
| `pager_session_started` | Key features | New Claude Code / SDK session starts in `do_new` | `platform: str`, `locale: str`, `role: str`, `engine: str`, `is_first: bool` |
| `pager_message_sent` | Key features | Prompt/message delivered to a session (`deliver` or Codex `api_send`) | `platform: str`, `locale: str`, `role: str`, `engine: str` |
| `pager_permission_decided` | Key features | Owner resolves a permission request in Telegram or webapp (`allow`, `deny`, `everywhere`, `decided`) | `platform: str`, `locale: str`, `role: str`, `engine: str`, `decision: str` |
| `pager_file_uploaded` | Key features | File upload from webapp (`/api/upload`) saved and delivered to a session | `platform: str`, `locale: str`, `role: str`, `engine: str`, `count: int` |
| `pager_voice_transcribed` | Key features | Voice message transcribed via STT (`api_voice` or Telegram `do_voice`) | `platform: str`, `locale: str`, `role: str`, `engine: str` |
| `pager_action_failed` | Errors & drop-offs | Runtime failure or refusal (`session_start`, `message_send`, `file_upload`, `voice_stt`) | `platform: str`, `locale: str`, `role: str`, `action: str`, `error: str`, `engine: str?` |

## Allowed Properties Reference

All property keys are restricted to `analytics.ALLOWED_PROPS`, and every value is validated before enqueuing:

- `platform` (`str`): `"web"`, `"ios"`, `"android"`, `"server"` (unknown → `"other"`; set on every event; Pager sends everything from its server process, so it is `"server"`, the client is in `surface`)
- `source` (`str`): `"app"`, `"landing"`, `"email"`, `"bot"` (unknown → `"other"`; set on every event, `"bot"` for Telegram, `"app"` otherwise)
- `surface` (`str`): `"wizard"`, `"telegram"`, `"pwa"`, `"miniapp"`, `"webapp"` (unknown → `"other"`; where inside Pager the event came from)
- `locale` (`str`): `"en"`, `"ru"` (validated against `^[a-z]{2}(-[A-Z]{2})?$`)
- `role` (`str`): `"console"`, `"responder"` (unknown → `"other"`)
- `engine` (`str`): `"claude"`, `"sdk"`, `"codex"`, `"local"`, `"groq"`, `"openai"`, `"stt"` (unknown → `"other"`)
- `decision` (`str`): `"allow"`, `"deny"`, `"always"`, `"everywhere"`, `"decided"` (unknown → `"other"`)
- `step` (`str`): `"target"`, `"bot"`, `"owner"`, `"model"` (unknown → `"other"`)
- `mode` (`str`): `"local"`, `"ssh"`, `"wsl"` (unknown → `"other"`)
- `os` (`str`): `"Linux"`, `"Darwin"`, `"Windows"` (unknown → `"other"`)
- `provider` (`str`): `"claude_login"`, `"deepseek"`, `"glm"`, `"kimi"`, `"openrouter"`, `"anthropic"`, `"custom"`, `"grok"`, `"gemini"` (unknown → `"other"`)
- `update` (`bool`): `true`, `false` (`bool`; unknown → `"other"`)
- `is_first` (`bool`): `true`, `false` (`bool`; whether this is the user's first start or first session)
- `action` (`str`): `"session_start"`, `"message_send"`, `"file_upload"`, `"voice_stt"` (unknown → `"other"`)
- `error` (`str`): static error/stage code matching `^[a-z0-9_.:-]{1,64}$` (otherwise `"other"`; never raw exception text or user input)
- `count` (`int`): non-negative integer (`int >= 0`), count of uploaded files in `pager_file_uploaded`
