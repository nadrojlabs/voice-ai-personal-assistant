"""Find your Telegram chat ID for owner check-ins and save it to .env.local.

Before running:
  1. Create a NEW bot with @BotFather (/newbot), used only by this agent.
  2. Put its token in .env.local as TELEGRAM_BOT_TOKEN.
  3. Open your bot in Telegram and tap Start (or send "hi").

Usage:
  uv run python scripts/telegram_setup.py

The token is never printed.
"""

from __future__ import annotations

import os
import re
import sys
from pathlib import Path

import httpx
from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parents[1]
ENV_LOCAL = PROJECT_ROOT / ".env.local"


def _upsert_env_value(env_path: Path, key: str, value: str) -> None:
    text = env_path.read_text() if env_path.exists() else ""
    pattern = re.compile(rf"^{re.escape(key)}=.*$", re.MULTILINE)
    new_line = f"{key}={value}"
    if pattern.search(text):
        updated = pattern.sub(new_line, text, count=1)
    else:
        suffix = "" if (not text or text.endswith("\n")) else "\n"
        updated = f"{text}{suffix}{new_line}\n"
    env_path.write_text(updated)


def _call(client: httpx.Client, token: str, method: str, **params: object) -> dict:
    try:
        return client.get(f"https://api.telegram.org/bot{token}/{method}", params=params).json()
    except Exception as exc:  # exception text can contain the URL (and token)
        return {"ok": False, "description": type(exc).__name__}


def main() -> int:
    load_dotenv(ENV_LOCAL, override=False)
    token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip().strip('"').strip("'")
    if not token:
        print("TELEGRAM_BOT_TOKEN is not set in .env.local. Add it first (see the docstring).")
        return 1

    with httpx.Client(timeout=30) as client:
        me = _call(client, token, "getMe")
        if not me.get("ok"):
            print(f"Telegram rejected the token: {me.get('description')}")
            return 1
        print(f"Bot: @{me['result'].get('username')}")

        webhook = _call(client, token, "getWebhookInfo").get("result") or {}
        if webhook.get("url"):
            print("This bot has a webhook set, which blocks the polling the agent uses.")
            if input("Remove it? Only do this if the bot is dedicated to this agent [y/N]: ").strip().lower() != "y":
                return 1
            _call(client, token, "deleteWebhook")
            print("Webhook removed.")

        print("Looking for your message to the bot (waiting up to 20s)...")
        updates = _call(client, token, "getUpdates", timeout=20).get("result") or []

    chats: dict[str, str] = {}
    for update in updates:
        message = update.get("message") or {}
        chat = message.get("chat") or {}
        if chat.get("type") == "private":
            chats[str(chat["id"])] = chat.get("first_name") or chat.get("username") or "?"

    if not chats:
        print("No messages found. Open your bot in Telegram, tap Start or send 'hi', then rerun.")
        return 1
    if len(chats) > 1:
        print("More than one person has messaged this bot:")
        for chat_id, name in chats.items():
            print(f"  {chat_id}  {name}")
        chat_id = input("Enter YOUR chat ID: ").strip()
        if chat_id not in chats:
            print("That ID isn't in the list.")
            return 1
    else:
        chat_id, name = next(iter(chats.items()))
        print(f"Found chat ID {chat_id} ({name}).")

    _upsert_env_value(ENV_LOCAL, "TELEGRAM_OWNER_CHAT_ID", chat_id)
    print(f"Saved TELEGRAM_OWNER_CHAT_ID to {ENV_LOCAL}.")
    print("Sync to LiveKit Cloud: lk agent update-secrets --secrets-file .env.local --ignore-empty-secrets")
    return 0


if __name__ == "__main__":
    sys.exit(main())
