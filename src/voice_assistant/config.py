"""Runtime configuration and caller-ID allowlist helpers."""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

# Load local env files if present without overriding environment variables
# injected by LiveKit Cloud or the host shell.
_PROJECT_ROOT = Path(__file__).resolve().parents[2]
load_dotenv(_PROJECT_ROOT / ".env.local", override=False)
load_dotenv(_PROJECT_ROOT / ".env", override=False)

_NON_DIGIT_RE = re.compile(r"\D+")


def normalize_phone_number(raw: str | None) -> str:
    """Normalize a phone number or SIP URI into E.164-like form (e.g. +14805551234)."""
    if not raw:
        return ""

    value = raw.strip()
    if value.lower().startswith("sip:"):
        value = value[4:]
    if value.lower().startswith("tel:"):
        value = value[4:]
    if "@" in value:
        value = value.split("@", 1)[0]
    if ";" in value:
        value = value.split(";", 1)[0]

    has_plus = value.startswith("+")
    digits = _NON_DIGIT_RE.sub("", value)
    if not digits:
        return ""

    if has_plus:
        return f"+{digits}"
    if len(digits) == 10:
        return f"+1{digits}"
    if len(digits) == 11 and digits.startswith("1"):
        return f"+{digits}"
    return f"+{digits}"


def parse_allowed_callers(raw: str | None) -> frozenset[str]:
    """Parse a comma-separated list of phone numbers into normalized E.164 values."""
    if not raw:
        return frozenset()
    numbers = set()
    for part in raw.split(","):
        normalized = normalize_phone_number(part)
        if normalized:
            numbers.add(normalized)
    return frozenset(numbers)


def _parse_timeout_seconds(raw: str | None, default: float = 90.0) -> float:
    """Parse a timeout in seconds, clamped to 10-240s (outbound calls tolerate 300s of silence)."""
    try:
        value = float((raw or "").strip())
    except ValueError:
        return default
    return max(10.0, min(value, 240.0))


@dataclass(frozen=True)
class Settings:
    agent_name: str
    google_api_key: str
    gemini_live_model: str
    gemini_voice: str
    gemini_search_model: str
    gemini_analysis_model: str
    gemini_deep_research_agent: str
    gemini_vad_start_sensitivity: str
    gemini_vad_silence_ms: int
    gemini_thinking_level: str
    thinking_sound_volume: float
    google_places_api_key: str
    google_oauth_client_id: str
    google_oauth_client_secret: str
    google_oauth_refresh_token: str
    owner_email: str
    timezone: str
    greeting: str
    default_location_text: str
    default_lat: float
    default_lng: float
    default_radius_meters: float
    allowed_caller_numbers: frozenset[str]
    allow_all_callers: bool
    livekit_url: str = ""
    livekit_api_key: str = ""
    livekit_api_secret: str = ""
    livekit_outbound_trunk_id: str = ""
    outbound_caller_id: str = ""
    outbound_scheduler_url: str = ""
    dispatch_webhook_secret: str = ""
    user_full_name: str = ""
    user_callback_phone: str = ""
    user_vehicle_info: str = ""
    telegram_bot_token: str = ""
    telegram_owner_chat_id: str = ""
    telegram_hitl_timeout_seconds: float = 90.0
    gemini_native_search: bool = True
    gemini_outbound_thinking_level: str = ""

    @property
    def telegram_hitl_enabled(self) -> bool:
        """True when both Telegram credentials needed for owner check-ins are set."""
        return bool(self.telegram_bot_token and self.telegram_owner_chat_id)

    @classmethod
    def from_env(cls) -> Settings:
        return cls(
            agent_name=os.getenv(
                "LIVEKIT_AGENT_NAME", "voice-ai-personal-assistant"
            ).strip(),
            google_api_key=os.getenv("GOOGLE_API_KEY", "").strip(),
            gemini_live_model=os.getenv(
                "GEMINI_LIVE_MODEL",
                "gemini-live-1",
            ).strip(),
            gemini_voice=os.getenv("GEMINI_VOICE", "Aoede").strip(),
            gemini_search_model=os.getenv(
                "GEMINI_SEARCH_MODEL",
                "gemini-3.8-flash",
            ).strip(),
            gemini_analysis_model=os.getenv(
                "GEMINI_ANALYSIS_MODEL",
                "gemini-4-hydrogen",
            ).strip(),
            gemini_deep_research_agent=os.getenv(
                "GEMINI_DEEP_RESEARCH_AGENT",
                "deep-research-preview-04-2026",
            ).strip(),
            gemini_vad_start_sensitivity=os.getenv(
                "GEMINI_VAD_START_SENSITIVITY",
                "DEFAULT",
            )
            .strip()
            .upper(),
            gemini_vad_silence_ms=int(os.getenv("GEMINI_VAD_SILENCE_MS", "1000").strip()),
            gemini_thinking_level=os.getenv("GEMINI_THINKING_LEVEL", "LOW")
            .strip()
            .upper(),
            thinking_sound_volume=float(
                os.getenv("THINKING_SOUND_VOLUME", "0.0").strip()
            ),
            google_places_api_key=os.getenv("GOOGLE_PLACES_API_KEY", "").strip(),
            google_oauth_client_id=os.getenv("GOOGLE_OAUTH_CLIENT_ID", "").strip(),
            google_oauth_client_secret=os.getenv(
                "GOOGLE_OAUTH_CLIENT_SECRET", ""
            ).strip(),
            google_oauth_refresh_token=os.getenv(
                "GOOGLE_OAUTH_REFRESH_TOKEN", ""
            ).strip(),
            owner_email=os.getenv("OWNER_EMAIL", "").strip(),
            timezone=os.getenv("TIMEZONE", "America/New_York").strip(),
            greeting=os.getenv(
                "ASSISTANT_GREETING",
                "Hi, I'm your voice assistant. How can I help?",
            ).strip(),
            default_location_text=os.getenv("DEFAULT_LOCATION_TEXT", "").strip(),
            default_lat=float(os.getenv("DEFAULT_LAT", "0.0").strip()),
            default_lng=float(os.getenv("DEFAULT_LNG", "0.0").strip()),
            default_radius_meters=float(
                os.getenv("DEFAULT_RADIUS_METERS", "10000.0").strip()
            ),
            allowed_caller_numbers=parse_allowed_callers(
                os.getenv("ALLOWED_CALLER_NUMBERS", "")
            ),
            allow_all_callers=os.getenv("ALLOW_ALL_CALLERS", "false").strip().lower()
            in {"1", "true", "yes"},
            livekit_url=os.getenv("LIVEKIT_URL", "").strip(),
            livekit_api_key=os.getenv("LIVEKIT_API_KEY", "").strip(),
            livekit_api_secret=os.getenv("LIVEKIT_API_SECRET", "").strip(),
            livekit_outbound_trunk_id=os.getenv("LIVEKIT_OUTBOUND_TRUNK_ID", "").strip(),
            # PLIVO_CALLER_ID is the old name, still read so existing .env.local files work.
            outbound_caller_id=normalize_phone_number(
                os.getenv("OUTBOUND_CALLER_ID") or os.getenv("PLIVO_CALLER_ID", "")
            ),
            outbound_scheduler_url=os.getenv("OUTBOUND_SCHEDULER_URL", "")
            .strip()
            .rstrip("/"),
            dispatch_webhook_secret=os.getenv("DISPATCH_WEBHOOK_SECRET", "").strip(),
            user_full_name=os.getenv("USER_FULL_NAME", "").strip(),
            user_callback_phone=normalize_phone_number(
                os.getenv("USER_CALLBACK_PHONE", "")
            ),
            user_vehicle_info=os.getenv("USER_VEHICLE_INFO", "").strip(),
            telegram_bot_token=os.getenv("TELEGRAM_BOT_TOKEN", "").strip(),
            telegram_owner_chat_id=os.getenv("TELEGRAM_OWNER_CHAT_ID", "").strip(),
            telegram_hitl_timeout_seconds=_parse_timeout_seconds(
                os.getenv("TELEGRAM_HITL_TIMEOUT_SECONDS", "90")
            ),
            gemini_native_search=os.getenv("GEMINI_NATIVE_SEARCH", "true")
            .strip()
            .lower()
            in {"1", "true", "yes"},
            gemini_outbound_thinking_level=os.getenv(
                "GEMINI_OUTBOUND_THINKING_LEVEL", ""
            )
            .strip()
            .upper(),
        )

    def is_caller_allowed(self, caller_number: str | None) -> bool:
        """Check whether an inbound SIP caller number is allowed."""
        if self.allow_all_callers:
            return True
        if not self.allowed_caller_numbers:
            return False
        normalized = normalize_phone_number(caller_number)
        if not normalized:
            return False
        return normalized in self.allowed_caller_numbers
