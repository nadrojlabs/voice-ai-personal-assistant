"""Tool bundle for the Voice AI Personal Assistant."""

from __future__ import annotations

from typing import Any

from livekit.plugins import google

from voice_assistant.audio_acks import ToolAckPlayer
from voice_assistant.config import Settings
from voice_assistant.tools.calendar_tools import make_calendar_tools
from voice_assistant.tools.call_control import EndVoiceAssistantCallTool
from voice_assistant.tools.docs_tools import make_docs_tools
from voice_assistant.tools.email_tools import make_email_tools
from voice_assistant.tools.gemini_agent_tools import make_gemini_agent_tools
from voice_assistant.tools.outbound_tools import make_outbound_scheduling_tools
from voice_assistant.tools.places_tool import make_find_places_tool
from voice_assistant.tools.search_tool import make_web_search_tool


def build_all_tools(
    settings: Settings, ack_player: ToolAckPlayer | None = None
) -> list[Any]:
    """Assemble all function tools registered on the voice assistant."""
    end_call = EndVoiceAssistantCallTool()
    search_tool: Any = (
        google.tools.GoogleSearch()
        if settings.gemini_native_search
        else make_web_search_tool(settings, ack_player=ack_player)
    )
    return [
        search_tool,
        make_find_places_tool(settings, ack_player=ack_player),
        *make_calendar_tools(settings, ack_player=ack_player),
        *make_email_tools(settings, ack_player=ack_player),
        *make_docs_tools(settings, ack_player=ack_player),
        *make_gemini_agent_tools(settings, ack_player=ack_player),
        *make_outbound_scheduling_tools(settings, ack_player=ack_player),
        *end_call.tools,
    ]
