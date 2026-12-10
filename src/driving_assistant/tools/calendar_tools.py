"""Google Calendar tools for reading, creating, and updating events."""

from __future__ import annotations

import asyncio
import logging
from datetime import date, datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from livekit.agents import function_tool

from driving_assistant.audio_acks import ToolAckPlayer, maybe_track_tool
from driving_assistant.config import Settings
from driving_assistant.tools.google_auth import build_calendar_service

logger = logging.getLogger(__name__)


def parse_local_datetime(value: str, timezone_name: str, *, end_of_day: bool = False) -> datetime:
    """Parse an ISO date or datetime string into an aware datetime in the user's timezone."""
    tz = ZoneInfo(timezone_name)
    cleaned = value.strip()

    # Date-only string (YYYY-MM-DD)
    if len(cleaned) == 10 and cleaned[4] == "-" and cleaned[7] == "-":
        parsed_date = date.fromisoformat(cleaned)
        boundary = time(23, 59, 59) if end_of_day else time(0, 0, 0)
        return datetime.combine(parsed_date, boundary, tzinfo=tz)

    if cleaned.endswith("Z"):
        cleaned = cleaned[:-1] + "+00:00"

    parsed = datetime.fromisoformat(cleaned)
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=tz)
    return parsed.astimezone(tz)


def format_event_for_voice(event: dict[str, Any], timezone_name: str) -> str:
    """Format a single Google Calendar event cleanly for the assistant."""
    tz = ZoneInfo(timezone_name)
    event_id = event.get("id", "")
    summary = event.get("summary") or "(No title)"
    location = event.get("location")

    start_info = event.get("start") or {}
    end_info = event.get("end") or {}

    if "dateTime" in start_info:
        start_dt = parse_local_datetime(start_info["dateTime"], timezone_name)
        end_dt = (
            parse_local_datetime(end_info["dateTime"], timezone_name)
            if "dateTime" in end_info
            else None
        )
        start_label = start_dt.strftime("%A, %B %d at %I:%M %p").replace(" 0", " ")
        if end_dt:
            end_label = end_dt.strftime("%I:%M %p").lstrip("0")
            when = f"{start_label} to {end_label}"
        else:
            when = start_label
    elif "date" in start_info:
        start_day = date.fromisoformat(start_info["date"])
        when = start_day.strftime("%A, %B %d (all day)").replace(" 0", " ")
    else:
        when = "time unknown"

    parts = [f"Title: {summary}", f"When: {when}"]
    if location:
        parts.append(f"Location: {location}")
    if event_id:
        parts.append(f"Event ID: {event_id}")
    return " | ".join(parts)


def _list_events_sync(
    settings: Settings,
    start_date: str,
    end_date: str | None,
    max_results: int,
) -> str:
    service = build_calendar_service(settings)
    start_dt = parse_local_datetime(start_date, settings.timezone, end_of_day=False)
    if end_date:
        end_dt = parse_local_datetime(end_date, settings.timezone, end_of_day=True)
    else:
        end_dt = datetime.combine(
            start_dt.date(), time(23, 59, 59), tzinfo=ZoneInfo(settings.timezone)
        )

    limit = max(1, min(max_results, 10))
    response = (
        service.events()
        .list(
            calendarId="primary",
            timeMin=start_dt.isoformat(),
            timeMax=end_dt.isoformat(),
            maxResults=limit,
            singleEvents=True,
            orderBy="startTime",
        )
        .execute()
    )
    items = response.get("items") or []
    if not items:
        return "No calendar events found in that time range."

    lines = [f"Found {len(items)} calendar event(s):"]
    for idx, item in enumerate(items, start=1):
        lines.append(f"{idx}. {format_event_for_voice(item, settings.timezone)}")
    return "\n".join(lines)


def _create_event_sync(
    settings: Settings,
    title: str,
    start_time: str,
    end_time: str | None,
    description: str,
    location: str,
) -> str:
    service = build_calendar_service(settings)
    start_dt = parse_local_datetime(start_time, settings.timezone)
    end_dt = (
        parse_local_datetime(end_time, settings.timezone)
        if end_time
        else start_dt + timedelta(hours=1)
    )
    if end_dt <= start_dt:
        end_dt = start_dt + timedelta(hours=1)

    body: dict[str, Any] = {
        "summary": title.strip(),
        "start": {"dateTime": start_dt.isoformat(), "timeZone": settings.timezone},
        "end": {"dateTime": end_dt.isoformat(), "timeZone": settings.timezone},
    }
    if description.strip():
        body["description"] = description.strip()
    if location.strip():
        body["location"] = location.strip()

    created = service.events().insert(calendarId="primary", body=body).execute()
    return "Calendar event saved. " + format_event_for_voice(created, settings.timezone)


def _update_event_sync(
    settings: Settings,
    event_id: str,
    title: str | None,
    start_time: str | None,
    end_time: str | None,
    description: str | None,
    location: str | None,
) -> str:
    service = build_calendar_service(settings)
    existing = service.events().get(calendarId="primary", eventId=event_id).execute()

    patch_body: dict[str, Any] = {}
    if title is not None and title.strip():
        patch_body["summary"] = title.strip()
    if description is not None:
        patch_body["description"] = description.strip()
    if location is not None:
        patch_body["location"] = location.strip()

    if start_time is not None and start_time.strip():
        new_start = parse_local_datetime(start_time, settings.timezone)
        patch_body["start"] = {
            "dateTime": new_start.isoformat(),
            "timeZone": settings.timezone,
        }
        if end_time is not None and end_time.strip():
            new_end = parse_local_datetime(end_time, settings.timezone)
        else:
            # Preserve existing duration when only start_time is updated
            old_start_raw = (existing.get("start") or {}).get("dateTime")
            old_end_raw = (existing.get("end") or {}).get("dateTime")
            if old_start_raw and old_end_raw:
                old_duration = parse_local_datetime(
                    old_end_raw, settings.timezone
                ) - parse_local_datetime(old_start_raw, settings.timezone)
                new_end = new_start + max(old_duration, timedelta(minutes=15))
            else:
                new_end = new_start + timedelta(hours=1)
        patch_body["end"] = {
            "dateTime": new_end.isoformat(),
            "timeZone": settings.timezone,
        }
    elif end_time is not None and end_time.strip():
        new_end = parse_local_datetime(end_time, settings.timezone)
        patch_body["end"] = {
            "dateTime": new_end.isoformat(),
            "timeZone": settings.timezone,
        }

    updated = (
        service.events()
        .patch(calendarId="primary", eventId=event_id, body=patch_body)
        .execute()
    )
    return "Calendar event updated. " + format_event_for_voice(updated, settings.timezone)


def make_calendar_tools(
    settings: Settings, ack_player: ToolAckPlayer | None = None
) -> list[Any]:
    """Create the LiveKit function tools for Google Calendar."""

    @function_tool(
        name="list_calendar_events",
        description=(
            "List events from the user's Google Calendar for a date or date range in Arizona time. "
            "Read at most three events at a time."
        ),
    )
    async def list_calendar_events(
        start_date: str,
        end_date: str | None = None,
        max_results: int = 3,
    ) -> str:
        """List upcoming calendar events.

        Args:
            start_date: Start date or ISO datetime in Arizona time (e.g. '2026-12-05' or '2026-12-05T09:00:00').
            end_date: Optional end date or ISO datetime in Arizona time. Defaults to end of start_date.
            max_results: Maximum number of events to return (default 3).
        """
        async with maybe_track_tool(ack_player, "calendar", "list_calendar_events"):
            try:
                return await asyncio.to_thread(
                    _list_events_sync, settings, start_date, end_date, max_results
                )
            except Exception as exc:
                logger.exception("list_calendar_events failed")
                return f"Calendar lookup failed: {exc}"

    @function_tool(
        name="create_calendar_event",
        description=(
            "Create a new Google Calendar event. Only call this AFTER confirming the title, "
            "date, and time with the user and receiving their yes."
        ),
    )
    async def create_calendar_event(
        title: str,
        start_time: str,
        end_time: str | None = None,
        description: str = "",
        location: str = "",
    ) -> str:
        """Create a Google Calendar event.

        Args:
            title: Event title.
            start_time: Start datetime in ISO-8601 Arizona time (e.g. '2026-12-05T14:00:00').
            end_time: Optional end datetime in ISO-8601 Arizona time. Defaults to 1 hour after start.
            description: Optional notes for the event.
            location: Optional event location.
        """
        async with maybe_track_tool(ack_player, "calendar", "create_calendar_event"):
            try:
                return await asyncio.to_thread(
                    _create_event_sync,
                    settings,
                    title,
                    start_time,
                    end_time,
                    description,
                    location,
                )
            except Exception as exc:
                logger.exception("create_calendar_event failed")
                return f"Failed to create calendar event: {exc}"

    @function_tool(
        name="update_calendar_event",
        description=(
            "Update an existing Google Calendar event by event_id (from list_calendar_events). "
            "Only call this AFTER confirming the title, date, and time with the user and receiving their yes."
        ),
    )
    async def update_calendar_event(
        event_id: str,
        title: str | None = None,
        start_time: str | None = None,
        end_time: str | None = None,
        description: str | None = None,
        location: str | None = None,
    ) -> str:
        """Update an existing Google Calendar event.

        Args:
            event_id: The Google Calendar event ID returned by list_calendar_events.
            title: Optional new event title.
            start_time: Optional new start datetime in ISO-8601 Arizona time.
            end_time: Optional new end datetime in ISO-8601 Arizona time.
            description: Optional new event notes.
            location: Optional new location.
        """
        async with maybe_track_tool(ack_player, "calendar", "update_calendar_event"):
            try:
                return await asyncio.to_thread(
                    _update_event_sync,
                    settings,
                    event_id,
                    title,
                    start_time,
                    end_time,
                    description,
                    location,
                )
            except Exception as exc:
                logger.exception("update_calendar_event failed")
                return f"Failed to update calendar event: {exc}"

    return [list_calendar_events, create_calendar_event, update_calendar_event]
