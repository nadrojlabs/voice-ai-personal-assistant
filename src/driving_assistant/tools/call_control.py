"""Call hangup tool that gracefully ends the Voice AI Personal Assistant call and deletes the SIP room."""

from __future__ import annotations

from livekit.agents import function_tool
from livekit.agents.beta.tools import EndCallTool
from livekit.agents.llm import ToolFlag
from livekit.agents.llm.tool_context import Toolset


class EndDrivingAssistantCallTool(EndCallTool):
    """LiveKit EndCallTool registered under the name 'end_voice_ai_assistant_call'."""

    def __init__(self) -> None:
        super().__init__(
            extra_description=(
                "Use when the user says goodbye or says they are done. "
                "Say a short goodbye and hang up the phone call cleanly."
            ),
            delete_room=True,
            end_instructions="Say a short, natural goodbye.",
            ignore_on_enter=True,
        )
        # Re-register the underlying tool with the exact tool name expected by the prompt
        renamed_tool = function_tool(
            self._end_call,
            name="end_voice_ai_assistant_call",
            description=(
                "End the Voice AI Personal Assistant phone call and hang up after saying a short goodbye. "
                "Call this when the user says goodbye or says they are done."
            ),
            flags=ToolFlag.IGNORE_ON_ENTER,
        )
        Toolset.__init__(self, id="end_voice_ai_assistant_call", tools=[renamed_tool])
