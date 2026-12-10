"""Gmail tools for reading messages and saving HTML drafts (never sending)."""

from __future__ import annotations

import asyncio
import base64
import html
import logging
import re
from email.mime.text import MIMEText
from email.utils import parseaddr
from typing import Any

from livekit.agents import function_tool

from voice_assistant.audio_acks import ToolAckPlayer, maybe_track_tool
from voice_assistant.config import Settings
from voice_assistant.tools.google_auth import build_gmail_service

logger = logging.getLogger(__name__)

_TAG_RE = re.compile(r"<[^>]+>")
_WHITESPACE_RE = re.compile(r"\s+")
MAX_BODY_CHARS = 3500


def _decode_base64url(data: str) -> str:
    padded = data + "=" * (-len(data) % 4)
    return base64.urlsafe_b64decode(padded.encode("ascii")).decode("utf-8", errors="replace")


def _strip_html(raw_html: str) -> str:
    text = re.sub(r"(?i)<br\s*/?>", "\n", raw_html)
    text = _TAG_RE.sub(" ", text)
    text = html.unescape(text)
    return _WHITESPACE_RE.sub(" ", text).strip()


def extract_email_body(payload: dict[str, Any]) -> str:
    """Extract plain text body (or stripped HTML fallback) from a Gmail message payload."""
    mime_type = payload.get("mimeType", "")
    body_data = (payload.get("body") or {}).get("data")

    if mime_type == "text/plain" and body_data:
        return _decode_base64url(body_data).strip()

    parts = payload.get("parts") or []
    plain_chunks: list[str] = []
    html_chunks: list[str] = []

    def _walk(node_list: list[dict[str, Any]]) -> None:
        for part in node_list:
            p_mime = part.get("mimeType", "")
            p_data = (part.get("body") or {}).get("data")
            if p_mime == "text/plain" and p_data:
                plain_chunks.append(_decode_base64url(p_data).strip())
            elif p_mime == "text/html" and p_data:
                html_chunks.append(_strip_html(_decode_base64url(p_data)))
            elif part.get("parts"):
                _walk(part["parts"])

    if parts:
        _walk(parts)
        if plain_chunks:
            return "\n".join(plain_chunks).strip()
        if html_chunks:
            return "\n".join(html_chunks).strip()

    if mime_type == "text/html" and body_data:
        return _strip_html(_decode_base64url(body_data))

    return ""


def get_header(headers: list[dict[str, str]], name: str) -> str:
    """Case-insensitive Gmail header lookup."""
    target = name.lower()
    for header in headers:
        if header.get("name", "").lower() == target:
            return header.get("value", "")
    return ""


def build_raw_html_draft(
    *,
    to_email: str,
    subject: str,
    html_body: str,
    in_reply_to: str | None = None,
) -> str:
    """Build a base64url-encoded MIME HTML email message suitable for Gmail drafts."""
    message = MIMEText(html_body, "html", "utf-8")
    message["To"] = to_email
    message["Subject"] = subject
    if in_reply_to:
        message["In-Reply-To"] = in_reply_to
        message["References"] = in_reply_to
    raw_bytes = message.as_bytes()
    return base64.urlsafe_b64encode(raw_bytes).decode("ascii")


def _list_recent_emails_sync(settings: Settings, max_results: int, query: str) -> str:
    service = build_gmail_service(settings)
    limit = max(1, min(max_results, 5))
    list_kwargs: dict[str, Any] = {"userId": "me", "maxResults": limit}
    cleaned_query = query.strip()
    if cleaned_query:
        list_kwargs["q"] = cleaned_query
    else:
        list_kwargs["labelIds"] = ["INBOX"]

    listing = service.users().messages().list(**list_kwargs).execute()
    messages = listing.get("messages") or []
    if not messages:
        return "No matching emails found."

    lines = [f"Found {len(messages)} email(s):"]
    for idx, msg_stub in enumerate(messages, start=1):
        msg = (
            service.users()
            .messages()
            .get(
                userId="me",
                id=msg_stub["id"],
                format="metadata",
                metadataHeaders=["From", "Subject", "Date"],
            )
            .execute()
        )
        headers = (msg.get("payload") or {}).get("headers") or []
        sender = get_header(headers, "From") or "Unknown sender"
        subject = get_header(headers, "Subject") or "(No subject)"
        sent_date = get_header(headers, "Date") or ""
        snippet = html.unescape(msg.get("snippet") or "").strip()
        lines.append(
            f"{idx}. Message ID: {msg['id']} | From: {sender} | Date: {sent_date} | "
            f"Subject: {subject} | Snippet: {snippet}"
        )
    return "\n".join(lines)


def _read_email_sync(settings: Settings, message_id: str) -> str:
    service = build_gmail_service(settings)
    msg = (
        service.users()
        .messages()
        .get(userId="me", id=message_id.strip(), format="full")
        .execute()
    )
    payload = msg.get("payload") or {}
    headers = payload.get("headers") or []
    sender = get_header(headers, "From") or "Unknown sender"
    reply_to = get_header(headers, "Reply-To")
    _, sender_email = parseaddr(reply_to or sender)
    subject = get_header(headers, "Subject") or "(No subject)"
    sent_date = get_header(headers, "Date") or ""
    body = extract_email_body(payload) or html.unescape(msg.get("snippet") or "")
    if len(body) > MAX_BODY_CHARS:
        body = body[:MAX_BODY_CHARS] + "... [truncated]"

    return (
        f"Message ID: {msg['id']}\n"
        f"From: {sender}\n"
        f"Reply Address: {sender_email or settings.owner_email}\n"
        f"Date: {sent_date}\n"
        f"Subject: {subject}\n"
        f"Body:\n{body}"
    )


def _create_draft_sync(
    settings: Settings,
    subject: str,
    html_body: str,
    to_email: str | None,
    reply_to_message_id: str | None,
) -> str:
    service = build_gmail_service(settings)
    recipient = (to_email or "").strip()
    thread_id: str | None = None
    in_reply_to: str | None = None
    final_subject = subject.strip()

    if reply_to_message_id and reply_to_message_id.strip():
        orig = (
            service.users()
            .messages()
            .get(
                userId="me",
                id=reply_to_message_id.strip(),
                format="metadata",
                metadataHeaders=["From", "Reply-To", "Subject", "Message-ID"],
            )
            .execute()
        )
        headers = (orig.get("payload") or {}).get("headers") or []
        thread_id = orig.get("threadId")
        in_reply_to = get_header(headers, "Message-ID") or None
        if not recipient:
            reply_header = get_header(headers, "Reply-To") or get_header(headers, "From")
            _, parsed_addr = parseaddr(reply_header)
            recipient = parsed_addr
        if not final_subject:
            orig_subject = get_header(headers, "Subject")
            if orig_subject and not orig_subject.lower().startswith("re:"):
                final_subject = f"Re: {orig_subject}"
            else:
                final_subject = orig_subject or "Re:"

    if not recipient:
        recipient = settings.owner_email

    raw = build_raw_html_draft(
        to_email=recipient,
        subject=final_subject,
        html_body=html_body,
        in_reply_to=in_reply_to,
    )
    draft_message: dict[str, Any] = {"raw": raw}
    if thread_id:
        draft_message["threadId"] = thread_id

    created = (
        service.users()
        .drafts()
        .create(userId="me", body={"message": draft_message})
        .execute()
    )
    draft_id = created.get("id", "")
    return (
        f"Draft saved (not sent). Draft ID: {draft_id} | To: {recipient} | "
        f"Subject: {final_subject}"
    )


def _send_email_to_self_sync(
    settings: Settings,
    subject: str,
    html_body: str,
) -> str:
    """Send an HTML email strictly to settings.owner_email (never to third parties)."""
    service = build_gmail_service(settings)
    recipient = settings.owner_email
    final_subject = subject.strip() or "Note from Voice AI Personal Assistant"
    raw = build_raw_html_draft(
        to_email=recipient,
        subject=final_subject,
        html_body=html_body,
    )
    sent = (
        service.users()
        .messages()
        .send(userId="me", body={"raw": raw})
        .execute()
    )
    msg_id = sent.get("id", "")
    return (
        f"Email sent to {recipient}. Message ID: {msg_id} | "
        f"Subject: {final_subject}"
    )


def make_email_tools(
    settings: Settings, ack_player: ToolAckPlayer | None = None
) -> list[Any]:
    """Create the LiveKit function tools for Gmail."""

    @function_tool(
        name="list_recent_emails",
        description=(
            "List up to 5 recent Gmail messages from the inbox or matching a Gmail search query. "
            "Use only when the user asks about email."
        ),
    )
    async def list_recent_emails(max_results: int = 5, query: str = "") -> str:
        """List recent emails.

        Args:
            max_results: Number of messages to fetch (1 to 5, default 5).
            query: Optional Gmail search query (e.g. 'is:unread', 'from:alex').
        """
        async with maybe_track_tool(ack_player, "email", "list_recent_emails"):
            try:
                return await asyncio.to_thread(
                    _list_recent_emails_sync, settings, max_results, query
                )
            except Exception as exc:
                logger.exception("list_recent_emails failed")
                return f"Failed to list emails: {exc}"

    @function_tool(
        name="read_email",
        description=(
            "Read the full subject, sender, and body of a specific Gmail message by message_id."
        ),
    )
    async def read_email(message_id: str) -> str:
        """Read a single email in full.

        Args:
            message_id: The Gmail message ID returned by list_recent_emails.
        """
        async with maybe_track_tool(ack_player, "email", "read_email"):
            try:
                return await asyncio.to_thread(_read_email_sync, settings, message_id)
            except Exception as exc:
                logger.exception("read_email failed for message_id=%r", message_id)
                return f"Failed to read email: {exc}"

    @function_tool(
        name="create_email_draft",
        description=(
            "Save a Gmail draft with a simple HTML body. This tool ONLY saves a draft and NEVER sends. "
            "For a new draft, leave to_email empty so it defaults to the owner's email. "
            "For a reply, pass reply_to_message_id (and/or the sender's address)."
        ),
    )
    async def create_email_draft(
        subject: str,
        html_body: str,
        to_email: str | None = None,
        reply_to_message_id: str | None = None,
    ) -> str:
        """Create and save a Gmail draft without sending it.

        Args:
            subject: Email subject line.
            html_body: Simple HTML body using <br> within sections and <br><br> between restaurants.
            to_email: Optional recipient email. Leave empty for new drafts to default to owner email.
            reply_to_message_id: Optional Gmail message_id when drafting a reply.
        """
        async with maybe_track_tool(ack_player, "draft", "create_email_draft"):
            try:
                return await asyncio.to_thread(
                    _create_draft_sync,
                    settings,
                    subject,
                    html_body,
                    to_email,
                    reply_to_message_id,
                )
            except Exception as exc:
                logger.exception("create_email_draft failed")
                return f"Failed to save draft: {exc}"

    @function_tool(
        name="send_email_to_self",
        description=(
            "Send an HTML email directly to the user's own email address (OWNER_EMAIL). "
            "Use this whenever the user asks you to email them notes, restaurant lists, summaries, or reminders. "
            "Hard-locked to the owner's email address—never sends to anyone else."
        ),
    )
    async def send_email_to_self(
        subject: str,
        html_body: str,
    ) -> str:
        """Send an email directly to the owner's own inbox.

        Args:
            subject: Email subject line.
            html_body: Simple HTML body using <br> within sections and <br><br> between restaurants.
        """
        async with maybe_track_tool(ack_player, "draft", "send_email_to_self"):
            try:
                return await asyncio.to_thread(
                    _send_email_to_self_sync,
                    settings,
                    subject,
                    html_body,
                )
            except Exception as exc:
                logger.exception("send_email_to_self failed")
                return f"Failed to send email: {exc}"

    return [list_recent_emails, read_email, send_email_to_self, create_email_draft]
