"""Tool bundle for the driving personal voice assistant."""

from __future__ import annotations

from typing import Any

from driving_assistant.audio_acks import ToolAckPlayer
from driving_assistant.config import Settings
from driving_assistant.tools.calendar_tools import make_calendar_tools
from driving_assistant.tools.call_control import EndDrivingAssistantCallTool
from driving_assistant.tools.docs_tools import make_docs_tools
from driving_assistant.tools.email_tools import make_email_tools
from driving_assistant.tools.gemini_agent_tools import make_gemini_agent_tools
from driving_assistant.tools.outbound_tools import make_outbound_scheduling_tools
from driving_assistant.tools.places_tool import make_find_places_tool
from driving_assistant.tools.search_tool import make_web_search_tool


def build_all_tools(
    settings: Settings, ack_player: ToolAckPlayer | None = None
) -> list[Any]:
    """Assemble all function tools registered on the driving assistant."""
    end_call = EndDrivingAssistantCallTool()
    return [
        make_web_search_tool(settings, ack_player=ack_player),
        make_find_places_tool(settings, ack_player=ack_player),
        *make_calendar_tools(settings, ack_player=ack_player),
        *make_email_tools(settings, ack_player=ack_player),
        *make_docs_tools(settings, ack_player=ack_player),
        *make_gemini_agent_tools(settings, ack_player=ack_player),
        *make_outbound_scheduling_tools(settings, ack_player=ack_player),
        *end_call.tools,
    ]
