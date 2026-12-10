"""One-command Twilio Elastic SIP Trunk + LiveKit Outbound Trunk setup helper.

Automates:
  1. Looking up your existing Twilio local phone number(s)
  2. Creating a Twilio Elastic SIP Trunk with a unique Termination SIP URI
  3. Creating a Twilio SIP Credential List + strong SIP username/password
  4. Attaching the Credential List and Phone Number to the SIP Trunk
  5. Registering the Outbound SIP Trunk in LiveKit Cloud
  6. Writing LIVEKIT_OUTBOUND_TRUNK_ID and OUTBOUND_CALLER_ID into .env.local

Usage:
  uv run python scripts/twilio_outbound_setup.py
"""

from __future__ import annotations

import asyncio
import getpass
import os
import re
import secrets
import sys
from pathlib import Path
from typing import Any

import httpx
from dotenv import load_dotenv
from livekit import api

PROJECT_ROOT = Path(__file__).resolve().parents[1]
ENV_LOCAL_PATH = PROJECT_ROOT / ".env.local"


def _twilio_request(
    client: httpx.Client,
    method: str,
    url: str,
    *,
    data: dict[str, Any] | None = None,
) -> dict[str, Any]:
    resp = client.request(method, url, data=data)
    if resp.status_code >= 400:
        raise RuntimeError(
            f"Twilio API error ({resp.status_code}) on {method} {url}: {resp.text}"
        )
    return resp.json()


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


async def _create_livekit_outbound_trunk(
    *,
    livekit_url: str,
    livekit_api_key: str,
    livekit_api_secret: str,
    domain_name: str,
    phone_number: str,
    sip_username: str,
    sip_password: str,
) -> str:
    lk_api = api.LiveKitAPI(
        url=livekit_url,
        api_key=livekit_api_key,
        api_secret=livekit_api_secret,
    )
    try:
        trunk = await lk_api.sip.create_sip_outbound_trunk(
            api.CreateSIPOutboundTrunkRequest(
                trunk=api.SIPOutboundTrunkInfo(
                    name="Voice AI Outbound (Twilio)",
                    address=domain_name,
                    numbers=[phone_number],
                    auth_username=sip_username,
                    auth_password=sip_password,
                )
            )
        )
        return trunk.sip_trunk_id
    finally:
        await lk_api.aclose()


def main() -> int:
    load_dotenv(ENV_LOCAL_PATH, override=False)

    livekit_url = os.getenv("LIVEKIT_URL", "").strip()
    livekit_api_key = os.getenv("LIVEKIT_API_KEY", "").strip()
    livekit_api_secret = os.getenv("LIVEKIT_API_SECRET", "").strip()
    if not (livekit_url and livekit_api_key and livekit_api_secret):
        print(
            "Error: LIVEKIT_URL, LIVEKIT_API_KEY, and LIVEKIT_API_SECRET must be set in .env.local.",
            file=sys.stderr,
        )
        return 1

    print("=== Twilio Elastic SIP Trunk -> LiveKit Outbound Setup ===")
    print("Find your Account SID and Auth Token on https://console.twilio.com\n")

    account_sid = (
        os.getenv("TWILIO_ACCOUNT_SID", "").strip()
        or input("Twilio Account SID (starts with AC...): ").strip()
    )
    auth_token = (
        os.getenv("TWILIO_AUTH_TOKEN", "").strip()
        or getpass.getpass("Twilio Auth Token (hidden): ").strip()
    )

    if not account_sid.startswith("AC") or not auth_token:
        print("Error: Valid Twilio Account SID (AC...) and Auth Token are required.", file=sys.stderr)
        return 1

    with httpx.Client(auth=(account_sid, auth_token), timeout=20.0) as client:
        # 1. Fetch existing Twilio phone numbers
        print("\n1/5 Looking up your Twilio phone numbers...")
        nums_resp = _twilio_request(
            client,
            "GET",
            f"https://api.twilio.com/2010-04-01/Accounts/{account_sid}/IncomingPhoneNumbers.json",
        )
        numbers = nums_resp.get("incoming_phone_numbers") or []
        if not numbers:
            print(
                "No phone numbers found in your Twilio account. Buy a US local number first.",
                file=sys.stderr,
            )
            return 1

        if len(numbers) == 1:
            chosen = numbers[0]
            print(f"    Using your Twilio number: {chosen['phone_number']} ({chosen['sid']})")
        else:
            print("    Multiple Twilio numbers found:")
            for idx, item in enumerate(numbers, start=1):
                print(f"      {idx}. {item['phone_number']} ({item.get('friendly_name', '')})")
            pick = input(f"    Choose number [1-{len(numbers)}]: ").strip()
            chosen = numbers[int(pick) - 1]

        phone_number = chosen["phone_number"]
        phone_sid = chosen["sid"]

        # 2. Create Elastic SIP Trunk with unique termination domain
        suffix = secrets.token_hex(4)
        domain_name = f"voice-ai-{suffix}.pstn.twilio.com"
        print(f"2/5 Creating Twilio Elastic SIP Trunk ({domain_name})...")
        trunk = _twilio_request(
            client,
            "POST",
            "https://trunking.twilio.com/v1/Trunks",
            data={
                "FriendlyName": "Voice AI Personal Assistant",
                "DomainName": domain_name,
            },
        )
        trunk_sid = trunk["sid"]
        print(f"    Created Trunk SID: {trunk_sid}")

        # 3. Create Credential List + SIP username/password
        sip_username = f"voiceai_{secrets.token_hex(4)}"
        # Satisfies Twilio SIP password policy (>=12 chars, upper, lower, digit)
        sip_password = f"VoiceAi9{secrets.token_hex(8)}Zz"
        print("3/5 Creating SIP Credential List and attaching credentials...")
        cred_list = _twilio_request(
            client,
            "POST",
            f"https://api.twilio.com/2010-04-01/Accounts/{account_sid}/SIP/CredentialLists.json",
            data={"FriendlyName": f"Voice AI Outbound ({suffix})"},
        )
        cred_list_sid = cred_list["sid"]

        _twilio_request(
            client,
            "POST",
            f"https://api.twilio.com/2010-04-01/Accounts/{account_sid}/SIP/CredentialLists/{cred_list_sid}/Credentials.json",
            data={"Username": sip_username, "Password": sip_password},
        )
        _twilio_request(
            client,
            "POST",
            f"https://trunking.twilio.com/v1/Trunks/{trunk_sid}/CredentialLists",
            data={"CredentialListSid": cred_list_sid},
        )

        # 4. Attach phone number to the SIP Trunk
        print(f"4/5 Attaching {phone_number} to Twilio SIP Trunk...")
        _twilio_request(
            client,
            "POST",
            f"https://trunking.twilio.com/v1/Trunks/{trunk_sid}/PhoneNumbers",
            data={"PhoneNumberSid": phone_sid},
        )

    # 5. Register Outbound SIP Trunk in LiveKit Cloud
    print("5/5 Registering Outbound SIP Trunk in LiveKit Cloud...")
    livekit_trunk_id = asyncio.run(
        _create_livekit_outbound_trunk(
            livekit_url=livekit_url,
            livekit_api_key=livekit_api_key,
            livekit_api_secret=livekit_api_secret,
            domain_name=domain_name,
            phone_number=phone_number,
            sip_username=sip_username,
            sip_password=sip_password,
        )
    )

    _upsert_env_value(ENV_LOCAL_PATH, "LIVEKIT_OUTBOUND_TRUNK_ID", livekit_trunk_id)
    _upsert_env_value(ENV_LOCAL_PATH, "OUTBOUND_CALLER_ID", phone_number)
    _upsert_env_value(ENV_LOCAL_PATH, "PLIVO_CALLER_ID", phone_number)

    print("\n=== Done! ===")
    print(f"Twilio Trunk SID:          {trunk_sid}")
    print(f"Twilio Termination URI:    {domain_name}")
    print(f"Outbound Caller ID:        {phone_number}")
    print(f"LiveKit Outbound Trunk ID: {livekit_trunk_id}")
    print(f"\nSaved LIVEKIT_OUTBOUND_TRUNK_ID and OUTBOUND_CALLER_ID to {ENV_LOCAL_PATH}")
    print("\nNext step — sync secrets to LiveKit Cloud:")
    print(
        '  set -a && source .env.local && set +a && lk agent update-secrets --secrets-file .env.local --ignore-empty-secrets'
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
