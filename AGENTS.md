# AGENTS.md — AI Coding Agent Setup & Maintenance Guide

This repository is designed so any AI coding agent (Antigravity, Claude Code, Gemini CLI, Codex, Cursor) can set up, customize, test, and deploy **Voice AI Personal Assistant** end-to-end for a user.

## Repository Map
- `src/voice_assistant/agent.py` — LiveKit Cloud `AgentServer` entrypoint (dual-mode: inbound personal assistant + `mode == "outbound"` automated calling agent).
- `src/voice_assistant/config.py` — Environment-driven `Settings` dataclass and E.164 phone normalization / caller-ID allowlist.
- `src/voice_assistant/prompts.py` — Inbound (`build_system_instructions`) and outbound (`build_outbound_instructions`) system prompts.
- `src/voice_assistant/tools/` — LiveKit function tools (`search_tool.py`, `places_tool.py`, `calendar_tools.py`, `email_tools.py`, `docs_tools.py`, `gemini_agent_tools.py`, `outbound_tools.py`, `telegram_hitl.py`, `call_control.py`).
- `scripts/setup_env.py` — Interactive personalization wizard (asks for name, email, phone, timezone, city/ZIP, greeting) and writes `.env.local`.
- `scripts/google_oauth_setup.py` — One-time local OAuth flow to obtain a Google refresh token (Calendar, Gmail, Docs, Drive).
- `scripts/telegram_setup.py` — Finds the owner's Telegram chat ID for outbound-call check-ins and writes `TELEGRAM_OWNER_CHAT_ID` to `.env.local`.
- `scripts/twilio_outbound_setup.py` — One-command Twilio Elastic SIP Trunk + LiveKit Outbound SIP Trunk provisioning script.
- `scheduler-worker/` — Free Cloudflare Worker + D1 1-minute cron scheduler (`* * * * *`) for future outbound calls.
- `dispatch-rule.json` — LiveKit inbound SIP dispatch rule template.
- `tests/test_assistant.py` — Offline unit test suite (`uv run pytest`).

## Setup Sequence for Agents
Follow this exact order when a user asks you to set up the project:

1. **Preflight tools**: Check `uv --version`, `lk --version`, `node --version`, `npm --version`. Install missing CLIs (`brew install uv livekit-cli` on macOS).
2. **Install Python dependencies & verify tests**:
   ```bash
   uv sync
   uv run pytest
   ```
3. **Personalize `.env.local`** (run the interactive wizard or ask the user for these values once):
   ```bash
   uv run python scripts/setup_env.py
   ```
   Collects `USER_FULL_NAME`, `OWNER_EMAIL`, `ALLOWED_CALLER_NUMBERS` / `USER_CALLBACK_PHONE`, `TIMEZONE`, `DEFAULT_LOCATION_TEXT`, `ASSISTANT_GREETING`, and optional `USER_VEHICLE_INFO`.
4. **LiveKit Cloud auth & env**:
   - Have the user run `lk cloud auth` (interactive browser sign-in), then run `lk app env -w` to populate `LIVEKIT_URL`, `LIVEKIT_API_KEY`, `LIVEKIT_API_SECRET` in `.env.local`.
5. **Google APIs**:
   - Ask the user for `GOOGLE_API_KEY` (Google AI Studio) and optionally `GOOGLE_PLACES_API_KEY` (Google Cloud Places API New).
   - For Google Calendar/Gmail/Docs: have the user download OAuth Desktop `client_secret.json` and run `uv run python scripts/google_oauth_setup.py --client-secret /path/to/client_secret.json`, then save the 3 OAuth values to `.env.local`.
6. **Deploy LiveKit Cloud Agent & Inbound Phone Number**:
   - Always source `.env.local` before running `lk` commands so `lk` uses the project's active API key:
     ```bash
     set -a && source .env.local && set +a
     lk agent create --secrets-file .env.local --ignore-empty-secrets
     ```
   - Have the user purchase a phone number in **LiveKit Cloud → Telephony → Phone Numbers**, then register the inbound dispatch rule:
     ```bash
     set -a && source .env.local && set +a
     lk sip dispatch create dispatch-rule.json
     ```
7. **Optional: Scheduled Outbound Calling (Cloudflare Worker + Twilio)**:
   - In `scheduler-worker/`: copy `wrangler.example.jsonc` to `wrangler.jsonc`, run `npm install`, have the user run `npx wrangler login`, then run `npx wrangler d1 create voice-ai-outbound-calls`, paste `database_id` into `scheduler-worker/wrangler.jsonc` under binding `DB`, run `npm run db:migrate:remote` and `npm run deploy`.
   - Generate a random `DISPATCH_WEBHOOK_SECRET`, upload `LIVEKIT_URL`, `LIVEKIT_API_KEY`, `LIVEKIT_API_SECRET`, `DISPATCH_WEBHOOK_SECRET` via `wrangler secret bulk` or `wrangler secret put`, and save `OUTBOUND_SCHEDULER_URL` + `DISPATCH_WEBHOOK_SECRET` in `.env.local`.
   - Have the user buy a US Local number in Twilio, then run `uv run python scripts/twilio_outbound_setup.py` locally (never paste Auth Tokens into chat).
   - Sync updated secrets to LiveKit Cloud:
     ```bash
     set -a && source .env.local && set +a
     lk agent update-secrets --secrets-file .env.local --ignore-empty-secrets
     ```

8. **Optional: Telegram owner check-ins (outbound calls)**:
   - Have the user create a NEW bot with @BotFather (never reuse a bot another program polls), paste the token into `.env.local` as `TELEGRAM_BOT_TOKEN` themselves, and tap Start on the bot.
   - Run `uv run python scripts/telegram_setup.py`, then sync secrets with `lk agent update-secrets`.

## Rules & Gotchas
- **Never print, log, or commit `.env.local`**, OAuth tokens, API keys, or SIP passwords.
- **Always source `.env.local`** (`set -a && source .env.local && set +a`) before `lk` CLI commands if `~/.livekit` has stale credentials.
- **Defaults**: Keep `GEMINI_LIVE_MODEL=gemini-live-1`, `GEMINI_THINKING_LEVEL=LOW`, `GEMINI_NATIVE_SEARCH=true`, `GEMINI_VOICE=Aoede`, `GEMINI_VAD_START_SENSITIVITY=DEFAULT`, and `THINKING_SOUND_VOLUME=0.0` unless the user asks to change them.
- **Verification**: Run `uv run pytest` before any commit or deploy.
