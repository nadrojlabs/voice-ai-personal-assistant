"""One-time local OAuth script to generate a Google refresh token for Gmail, Calendar, Docs & Drive.

Usage:
    1. In Google Cloud Console, enable:
       - Google Calendar API
       - Gmail API
       - Google Docs API
       - Google Drive API
       - Places API (New)
    2. Create an OAuth 2.0 Client ID of type "Desktop app" and download the JSON file
       (e.g., client_secret.json), OR set GOOGLE_OAUTH_CLIENT_ID and
       GOOGLE_OAUTH_CLIENT_SECRET in .env.local.
    3. Run:
       uv run python scripts/google_oauth_setup.py
       (or pass --client-secret client_secret.json)
    4. Copy the printed GOOGLE_OAUTH_* values into .env.local and LiveKit Cloud secrets.
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

from dotenv import load_dotenv
from google_auth_oauthlib.flow import InstalledAppFlow

from driving_assistant.tools.google_auth import GOOGLE_SCOPES


def main() -> int:
    project_root = Path(__file__).resolve().parents[1]
    load_dotenv(project_root / ".env.local", override=False)
    load_dotenv(project_root / ".env", override=False)

    parser = argparse.ArgumentParser(
        description="Authorize Gmail + Google Calendar and print a refresh token."
    )
    parser.add_argument(
        "--client-secret",
        type=Path,
        default=None,
        help="Path to downloaded Google OAuth Desktop client_secret.json file.",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=0,
        help="Local redirect port (default 0 picks an available port).",
    )
    args = parser.parse_args()

    if args.client_secret is not None:
        if not args.client_secret.exists():
            print(f"Error: file not found: {args.client_secret}", file=sys.stderr)
            return 1
        flow = InstalledAppFlow.from_client_secrets_file(
            str(args.client_secret), scopes=GOOGLE_SCOPES
        )
    else:
        client_id = os.getenv("GOOGLE_OAUTH_CLIENT_ID", "").strip()
        client_secret = os.getenv("GOOGLE_OAUTH_CLIENT_SECRET", "").strip()
        if not client_id or not client_secret:
            print(
                "Error: pass --client-secret /path/to/client_secret.json, or set "
                "GOOGLE_OAUTH_CLIENT_ID and GOOGLE_OAUTH_CLIENT_SECRET in .env.local.",
                file=sys.stderr,
            )
            return 1
        client_config = {
            "installed": {
                "client_id": client_id,
                "client_secret": client_secret,
                "auth_uri": "https://accounts.google.com/o/oauth2/auth",
                "token_uri": "https://oauth2.googleapis.com/token",
                "redirect_uris": ["http://localhost"],
            }
        }
        flow = InstalledAppFlow.from_client_config(client_config, scopes=GOOGLE_SCOPES)

    creds = flow.run_local_server(
        port=args.port,
        access_type="offline",
        prompt="consent",
    )

    if not creds.refresh_token:
        print(
            "Warning: Google did not return a refresh_token. "
            "Revoke prior app access at https://myaccount.google.com/permissions and re-run.",
            file=sys.stderr,
        )
        return 1

    print("\nSuccess! Add these to your .env.local and LiveKit Cloud secrets:\n")
    print(f"GOOGLE_OAUTH_CLIENT_ID={creds.client_id}")
    print(f"GOOGLE_OAUTH_CLIENT_SECRET={creds.client_secret}")
    print(f"GOOGLE_OAUTH_REFRESH_TOKEN={creds.refresh_token}")
    print()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
