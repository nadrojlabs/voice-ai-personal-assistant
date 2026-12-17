# Voice AI Personal Assistant (LiveKit Cloud + Gemini Live)

An open-source, phone-first **personal voice AI assistant** you can call anytime from a regular phone number — and instruct to place scheduled outbound phone calls on your behalf. Think of it like ChatGPT's voice/phone experience or Grok Voice, except self-hosted on your own **LiveKit Cloud** + **Gemini API** accounts with **no ChatGPT or Grok subscription required**.

Use it anytime you want a hands-free personal assistant — while driving, walking, cooking, brainstorming, or offloading tedious phone calls like **outbound appointment scheduling** and **restaurant reservations**.

### Example Use Cases
- **Hands-Free Dinner Reservations & Appointments (No Phone Number Needed):** Say *"Call [Restaurant Name] in [City] tomorrow at 11 AM and book a table for 4 at 7 PM."* You don't need to know the phone number — **when connected to Google Places API (`GOOGLE_PLACES_API_KEY`)**, the assistant automatically looks up the verified business phone number, confirms the details with you, schedules the outbound call, navigates phone trees (`send_dtmf`), waits on hold, and emails you the confirmation. *(Without Google APIs connected, just give the phone number directly.)*
- **Hands-Free Driving & Daily Productivity:** Check or update Google Calendar, read/send emails to yourself, create or append to Google Docs, get verified restaurant recommendations, or kick off Gemini Deep Research while on the go.
- **Thought Partner & Pitch Rehearsal:** Ask it to *"challenge me"* or *"pressure test this"* for a sharp, low-latency voice sparring session.

Powered by:
- **Gemini Live 1 (`gemini-live-1`)** (real-time speech-to-speech audio, native Google Search, and `LOW` thinking level) + **LiveKit BVCTelephony** noise cancellation
- **Google Calendar**, **Gmail**, **Google Docs**, **Google Places (New)**, **Google Search** grounding, and **Gemini Deep Research**
- **Scheduled Outbound Calling** via **Twilio Elastic SIP Trunking** (or any SIP provider) + a free **Cloudflare Worker + D1** 1-minute cron scheduler, complete with IVR touch-tone (`send_dtmf`), 5-minute hold tolerance, and automatic post-call Gmail summaries

---

## Quick Start with Your AI Coding Agent (Easiest Way)

You don't need to set this up manually. Open **Antigravity, Claude Code, Gemini CLI, Codex, or Cursor**, and paste this prompt:

> *"Clone `https://github.com/nadrojlabs/voice-ai-personal-assistant` and follow `AGENTS.md` and `README.md` step by step to set it up for me. Run all local commands and tests automatically, and pause only when you need me to sign in (LiveKit, Google OAuth, Cloudflare, Twilio) or provide my API keys and phone number."*

### Agent Setup Checklist (Order of Operations)
1. **Preflight & Tests**: Verify `uv`, `lk`, `node`, `npm`; run `uv sync && uv run pytest`.
2. **Personalize `.env.local`**: Run `uv run python scripts/setup_env.py` (asks for name, email, phone number, timezone, city/ZIP, and greeting).
3. **LiveKit Cloud**: Sign in (`lk cloud auth`), run `lk app env -w`, deploy with `lk agent create --secrets-file .env.local --ignore-empty-secrets`, buy a LiveKit phone number, and run `lk sip dispatch create dispatch-rule.json`.
4. **Google APIs**: Add `GOOGLE_API_KEY` + `GOOGLE_PLACES_API_KEY` to `.env.local`, and run `uv run python scripts/google_oauth_setup.py --client-secret /path/to/client_secret.json` for Calendar/Gmail/Docs.
5. **Outbound Calling (Optional)**: Deploy `scheduler-worker/` to Cloudflare Workers + D1, run `uv run python scripts/twilio_outbound_setup.py`, and sync secrets with `lk agent update-secrets --secrets-file .env.local --ignore-empty-secrets`.

*(Never commit or print `.env.local` or API secrets.)*

---

## 1. Optional: Connect the LiveKit Docs MCP Server to Your Coding Agent

LiveKit's official MCP server (`https://docs.livekit.io/mcp`) gives your AI coding harness live access to LiveKit documentation, SDK changelogs, and examples.

### Antigravity
Add to `~/.gemini/config/mcp_config.json` (or via **Additional Options (...) → MCP Servers**):
```json
{
  "mcpServers": {
    "livekit-docs": {
      "url": "https://docs.livekit.io/mcp"
    }
  }
}
```

### Claude Code / Claude CLI
```bash
claude mcp add --transport http livekit-docs https://docs.livekit.io/mcp
```

### Gemini CLI
```bash
gemini mcp add --transport http livekit-docs https://docs.livekit.io/mcp
```
Or add to `~/.gemini/settings.json`:
```json
{
  "mcpServers": {
    "livekit-docs": {
      "httpUrl": "https://docs.livekit.io/mcp"
    }
  }
}
```

### Codex Desktop / Codex CLI
```bash
codex mcp add livekit-docs --url https://docs.livekit.io/mcp
```
Or add to `~/.codex/config.toml`:
```toml
[mcp_servers.livekit-docs]
url = "https://docs.livekit.io/mcp"
```

### Cursor
Add to `.cursor/mcp.json` (project) or `~/.cursor/mcp.json` (global):
```json
{
  "mcpServers": {
    "livekit-docs": {
      "url": "https://docs.livekit.io/mcp"
    }
  }
}
```

---

## 2. Prerequisites & API Keys

### A. Install LiveKit CLI (`lk`) and `uv`
```bash
brew install livekit-cli uv
lk cloud auth
```

### B. Google APIs Setup
1. **Gemini API Key (`GOOGLE_API_KEY`)**: Create one in [Google AI Studio](https://aistudio.google.com/apikey). This powers **Gemini Live** (speech-to-speech), **`web_search`** (Google Search grounding), and **Gemini Deep Research**.
2. **Google Cloud Console** (for Calendar, Gmail, Docs, and Places):
   - Enable **Google Calendar API**, **Gmail API**, **Google Docs API**, **Google Drive API**, and **Places API (New)**.
   - Create an API key restricted to **Places API (New)** → `GOOGLE_PLACES_API_KEY`.
   - Configure the OAuth consent screen (External with your email as a Test User, or Internal if Google Workspace).
   - Create an **OAuth 2.0 Client ID** of type **Desktop app** and download `client_secret.json`.
   - *Note*: In "Testing" mode on personal Gmail, Google OAuth refresh tokens expire after 7 days unless you publish the OAuth app (or use a Workspace Internal app).

### C. Personalize `.env.local` & Generate Your Google OAuth Refresh Token (One-Time)
Run the interactive personalization wizard (asks for your name, email, phone number, timezone, city/ZIP code, and greeting):
```bash
uv sync
uv run python scripts/setup_env.py
```
Then generate your Google OAuth refresh token:
```bash
uv run python scripts/google_oauth_setup.py --client-secret /path/to/client_secret.json
```
Copy the printed `GOOGLE_OAUTH_CLIENT_ID`, `GOOGLE_OAUTH_CLIENT_SECRET`, and `GOOGLE_OAUTH_REFRESH_TOKEN` into `.env.local`, along with `GOOGLE_API_KEY` and `GOOGLE_PLACES_API_KEY`.

Populate your LiveKit Cloud credentials automatically:
```bash
lk app env -w
```

---

## 3. Test Locally Before Calling by Phone

Run in terminal voice console mode (uses your computer mic/speakers, bypasses SIP allowlist):
```bash
uv run python -m voice_assistant.agent console
```

Or connect to LiveKit Cloud's Agents Playground in dev mode:
```bash
uv run python -m voice_assistant.agent dev
```

Run the unit test suite:
```bash
uv run pytest
```

---

## 4. Deploy to LiveKit Cloud

1. **Create and deploy the cloud agent** (generates `livekit.toml`, builds `Dockerfile`, and deploys):
   ```bash
   lk agent create --secrets-file .env.local --ignore-empty-secrets
   ```
2. **Subsequent code updates**:
   ```bash
   lk agent deploy
   ```
3. **Update secrets later** (e.g. after adding Twilio or Cloudflare settings):
   ```bash
   set -a && source .env.local && set +a
   lk agent update-secrets --secrets-file .env.local --ignore-empty-secrets
   ```
4. **Watch live logs**:
   ```bash
   lk agent logs
   ```

---

## 5. Connect an Inbound Phone Number

1. Open **LiveKit Cloud Dashboard → Telephony → Phone Numbers** and purchase a local or toll-free US phone number.
2. Register the inbound dispatch rule (`hide_phone_number` stays `false` so caller-ID allowlisting receives `sip.phoneNumber`):
   ```bash
   set -a && source .env.local && set +a
   lk sip dispatch create dispatch-rule.json
   ```
3. Call your LiveKit phone number from the phone listed in `ALLOWED_CALLER_NUMBERS`.
   - Calls from any other number are disconnected immediately before Gemini Live or any personal tools initialize.

---

## 6. Scheduled Outbound Calling (Cloudflare Worker + Twilio SIP)

Outbound calling lets you ask your assistant (on a normal phone call) to dial a business or person right now or at a scheduled future time, navigate IVR menus with DTMF touch-tones, wait on hold for up to 5 minutes, and email you the outcome afterward.

### A. Deploy the Free Cloudflare Worker Cron Scheduler
Runs on Cloudflare's free tier (D1 + 1-minute Cron Trigger `* * * * *`):
```bash
cd scheduler-worker
cp wrangler.example.jsonc wrangler.jsonc
npm install
npx wrangler login
npx wrangler d1 create voice-ai-outbound-calls
```
1. Paste the returned `database_id` into `scheduler-worker/wrangler.jsonc` under the `DB` binding.
2. Run the schema migration, deploy, and upload the 4 Worker secrets:
   ```bash
   npm run db:migrate:remote
   npm run deploy
   npx wrangler secret put LIVEKIT_URL
   npx wrangler secret put LIVEKIT_API_KEY
   npx wrangler secret put LIVEKIT_API_SECRET
   npx wrangler secret put DISPATCH_WEBHOOK_SECRET
   ```
3. Add the deployed Worker URL (`OUTBOUND_SCHEDULER_URL`) and the same `DISPATCH_WEBHOOK_SECRET` to `.env.local`.

### B. One-Command Twilio Elastic SIP Trunk + LiveKit Setup
Twilio allows personal Gmail signups and costs roughly **~$1.75/month** for 60 outbound minutes in the US ($1.15/mo US local number + $0.01/min outbound). Any other SIP provider (Telnyx, Plivo, etc.) also works as a drop-in replacement.

1. Create an account at https://console.twilio.com, upgrade out of Trial, and buy a US Local phone number (**Phone Numbers → Manage → Buy a number**).
2. Run the automated setup script — it prompts for your Twilio **Account SID** and **Auth Token** locally, creates the Elastic SIP Trunk, creates a SIP Credential List, attaches your phone number, registers the Outbound SIP Trunk in LiveKit Cloud, and writes `LIVEKIT_OUTBOUND_TRUNK_ID` and `OUTBOUND_CALLER_ID` into `.env.local`:
   ```bash
   uv run python scripts/twilio_outbound_setup.py
   ```
3. Sync the updated `.env.local` secrets to LiveKit Cloud:
   ```bash
   set -a && source .env.local && set +a
   lk agent update-secrets --secrets-file .env.local --ignore-empty-secrets
   ```
4. **Tip for calling real businesses (avoiding `603 Network Blocked`):** In **Twilio Console → Trust Hub**, register **SHAKEN/STIR** for your Twilio number so receiving carriers see verified caller attestation instead of flagging new numbers as spam. When testing to your own mobile phone, save your Twilio number in your phone's Contacts app.

### C. Optional: Telegram Check-Ins During Outbound Calls (Human-in-the-Loop)
When the business asks something the assistant can't answer (*"We only have 8:15, does that work?"*), it tells them it's checking with you, texts you the question on Telegram with **Yes / No** buttons, and waits (90 seconds by default). Tap a button or type a reply (for example *"Only if it's a booth"*) and the assistant carries on with your answer. If you don't answer in time, it follows the call's fallback instructions and never agrees to anything outside your constraints.

1. In Telegram, message **@BotFather**, send `/newbot`, and create a bot used **only** by this assistant (another program polling the same bot would steal its replies).
2. Paste the token into `.env.local` as `TELEGRAM_BOT_TOKEN`.
3. Open your new bot in Telegram and tap **Start**.
4. Find and save your chat ID, then sync secrets:
   ```bash
   uv run python scripts/telegram_setup.py
   set -a && source .env.local && set +a
   lk agent update-secrets --secrets-file .env.local --ignore-empty-secrets
   ```

When Telegram is set up, the assistant also texts you how each outbound call ended (confirmed, voicemail, no answer, or failed to connect) alongside the email summary.

Only messages from your chat ID count as answers. A typed reply counts if it's a plain message or a reply to that question; replies to older questions are ignored. One question is pending at a time per agent process.

---

## Tool Summary

| Tool | Purpose | Safety / Rules |
| --- | --- | --- |
| `Google Search` (native) | News, weather, sports, live facts | Built-in `google.tools.GoogleSearch()` inside the single Gemini Live WebSocket session (falls back to `web_search` if `GEMINI_NATIVE_SEARCH=false`) |
| `find_places` | Restaurant & business lookup (including phone numbers) | Google Places (New); returns phone numbers for outbound calls; >= 4.3 stars & >= 100 reviews for cuisine searches; no cutoff for named places |
| `list_calendar_events` | Check schedule | Up to 3 events at a time |
| `create_calendar_event` / `update_calendar_event` | Create or edit events | Always confirms title, date, and time first |
| `list_recent_emails` / `read_email` | Read inbox messages | Up to 5 messages aloud, one sentence each |
| `send_email_to_self` | Email yourself notes/summaries | Hard-locked to `OWNER_EMAIL` (never sends to third parties) |
| `create_email_draft` | Save HTML Gmail draft | **Draft only — never sends**; defaults `To` to `OWNER_EMAIL` |
| `create_google_doc` / `append_to_google_doc` / `find_google_docs` / `read_google_doc` | Google Docs management | Creates, appends, searches, and reads personal Google Docs |
| `start_deep_research` / `check_deep_research` / `draft_deep_analysis` | Gemini Deep Research & analysis | Saves reports to Google Docs and/or Gmail |
| `schedule_outbound_call` / `list_scheduled_calls` / `cancel_scheduled_call` | Outbound call scheduling | Confirms details first; supports `delay_minutes`, `call_at_iso`, or explicit `call_now` |
| `send_dtmf` / `complete_call` | Active outbound call mode | Paced RFC 2833 DTMF tones for IVR menus; emails summary to `OWNER_EMAIL` (and Telegram, if set up) and hangs up |
| `ask_owner_via_telegram` | Check with you mid-call (outbound only, optional) | Telegram Yes/No buttons or typed reply; only your chat ID counts; times out to the fallback instructions |
| `end_voice_ai_assistant_call` | Hang up assistant phone call | Speaks a short goodbye, then deletes the room (`SIP BYE`) |
