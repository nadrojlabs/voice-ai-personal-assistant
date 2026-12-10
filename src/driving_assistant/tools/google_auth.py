"""Google OAuth credential management for Gmail, Google Calendar, Google Docs, and Drive."""

from __future__ import annotations

from typing import Any

from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build

from driving_assistant.config import Settings

GOOGLE_SCOPES = [
    "https://www.googleapis.com/auth/calendar",
    "https://www.googleapis.com/auth/gmail.readonly",
    "https://www.googleapis.com/auth/gmail.compose",
    "https://www.googleapis.com/auth/documents",
    "https://www.googleapis.com/auth/drive.readonly",
]

TOKEN_URI = "https://oauth2.googleapis.com/token"


class GoogleAuthConfigError(RuntimeError):
    """Raised when Google OAuth environment variables are missing."""


def build_google_credentials(settings: Settings) -> Credentials:
    """Create and refresh Google OAuth credentials from environment secrets."""
    missing = [
        name
        for name, value in (
            ("GOOGLE_OAUTH_CLIENT_ID", settings.google_oauth_client_id),
            ("GOOGLE_OAUTH_CLIENT_SECRET", settings.google_oauth_client_secret),
            ("GOOGLE_OAUTH_REFRESH_TOKEN", settings.google_oauth_refresh_token),
        )
        if not value
    ]
    if missing:
        raise GoogleAuthConfigError(
            "Google OAuth is not configured. Missing: " + ", ".join(missing)
        )

    # Omit scopes on refresh so existing refresh tokens continue working cleanly
    # while newly authorized tokens automatically carry all granted scopes.
    creds = Credentials(
        token=None,
        refresh_token=settings.google_oauth_refresh_token,
        token_uri=TOKEN_URI,
        client_id=settings.google_oauth_client_id,
        client_secret=settings.google_oauth_client_secret,
    )
    if not creds.valid:
        creds.refresh(Request())
    return creds


def build_calendar_service(settings: Settings) -> Any:
    """Build an authenticated Google Calendar v3 API client."""
    creds = build_google_credentials(settings)
    return build("calendar", "v3", credentials=creds, cache_discovery=False)


def build_gmail_service(settings: Settings) -> Any:
    """Build an authenticated Gmail v1 API client."""
    creds = build_google_credentials(settings)
    return build("gmail", "v1", credentials=creds, cache_discovery=False)


def build_docs_service(settings: Settings) -> Any:
    """Build an authenticated Google Docs v1 API client."""
    creds = build_google_credentials(settings)
    return build("docs", "v1", credentials=creds, cache_discovery=False)


def build_drive_service(settings: Settings) -> Any:
    """Build an authenticated Google Drive v3 API client."""
    creds = build_google_credentials(settings)
    return build("drive", "v3", credentials=creds, cache_discovery=False)
