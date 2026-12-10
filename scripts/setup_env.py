"""Interactive setup wizard to personalize .env.local for a new user.

Asks for name, email, mobile phone number, timezone, city/state/ZIP code,
greeting, and optional vehicle/account info — without overwriting any API keys
already saved in .env.local.

Usage:
  uv run python scripts/setup_env.py
"""

from __future__ import annotations

import re
import shutil
from pathlib import Path

from driving_assistant.config import normalize_phone_number

PROJECT_ROOT = Path(__file__).resolve().parents[1]
ENV_EXAMPLE = PROJECT_ROOT / ".env.example"
ENV_LOCAL = PROJECT_ROOT / ".env.local"


def _upsert_env_value(env_path: Path, key: str, value: str, *, quote: bool = False) -> None:
    text = env_path.read_text() if env_path.exists() else ""
    formatted = f'"{value}"' if quote else value
    pattern = re.compile(rf"^{re.escape(key)}=.*$", re.MULTILINE)
    new_line = f"{key}={formatted}"
    if pattern.search(text):
        updated = pattern.sub(new_line, text, count=1)
    else:
        suffix = "" if (not text or text.endswith("\n")) else "\n"
        updated = f"{text}{suffix}{new_line}\n"
    env_path.write_text(updated)


def _prompt(label: str, default: str = "") -> str:
    suffix = f" [{default}]" if default else ""
    raw = input(f"{label}{suffix}: ").strip()
    return raw or default


def main() -> int:
    if not ENV_LOCAL.exists() and ENV_EXAMPLE.exists():
        shutil.copyfile(ENV_EXAMPLE, ENV_LOCAL)
        print(f"Created {ENV_LOCAL} from .env.example\n")

    print("=== Voice AI Personal Assistant — Personalization Setup ===\n")

    full_name = _prompt("Your full name (used for outbound calls)", "Alex Rivera")
    first_name = full_name.split()[0] if full_name else "there"
    email = _prompt("Your email address (for Gmail & call summaries)", "you@example.com")

    while True:
        raw_phone = _prompt("Your mobile phone number (for caller-ID allowlist & callbacks)")
        phone_e164 = normalize_phone_number(raw_phone)
        if len(phone_e164.lstrip("+")) >= 10:
            break
        print("  Please enter a valid 10-digit US or E.164 phone number (e.g. 555-123-4567 or +15551234567).")

    timezone = _prompt(
        "Your IANA timezone (e.g. America/New_York, America/Chicago, America/Phoenix, America/Los_Angeles)",
        "America/New_York",
    )
    city_state = _prompt("Default city & state for local restaurant/place search (e.g. Austin, Texas)")
    zip_code = _prompt("Default ZIP / postal code (e.g. 78701)")
    default_location = " ".join(part for part in (city_state, zip_code) if part).strip()

    default_greeting = f"Hi {first_name}, I'm here to help, what do you need?"
    greeting = _prompt("Custom phone greeting", default_greeting)
    vehicle_info = _prompt("Optional vehicle/account info for outbound appointment calls (press Enter to skip)")

    _upsert_env_value(ENV_LOCAL, "USER_FULL_NAME", full_name, quote=True)
    _upsert_env_value(ENV_LOCAL, "OWNER_EMAIL", email)
    _upsert_env_value(ENV_LOCAL, "USER_CALLBACK_PHONE", phone_e164)
    _upsert_env_value(ENV_LOCAL, "ALLOWED_CALLER_NUMBERS", phone_e164)
    _upsert_env_value(ENV_LOCAL, "TIMEZONE", timezone)
    _upsert_env_value(ENV_LOCAL, "DEFAULT_LOCATION_TEXT", default_location, quote=True)
    _upsert_env_value(ENV_LOCAL, "ASSISTANT_GREETING", greeting, quote=True)
    if vehicle_info:
        _upsert_env_value(ENV_LOCAL, "USER_VEHICLE_INFO", vehicle_info, quote=True)

    print(f"\nSaved your personalization settings to {ENV_LOCAL}")
    print("Next steps:")
    print("  1. Run `lk cloud auth` and `lk app env -w` to populate LiveKit credentials")
    print("  2. Add GOOGLE_API_KEY (and optional GOOGLE_PLACES_API_KEY) to .env.local")
    print("  3. Run `uv run python scripts/google_oauth_setup.py --client-secret /path/to/client_secret.json`")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
