"""LiveKit Cloud telephony voice agent (Voice AI Personal Assistant) powered by Gemini Live."""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from google.genai import types as genai_types
from livekit import agents, api, rtc
from livekit.agents import Agent, AgentServer, AgentSession, JobContext, room_io
from livekit.plugins import google, noise_cancellation

from voice_assistant.audio_acks import ToolAckPlayer
from voice_assistant.config import Settings, normalize_phone_number
from voice_assistant.prompts import (
    build_outbound_instructions,
    build_system_instructions,
)
from voice_assistant.tools import build_all_tools
from voice_assistant.tools.email_tools import _send_email_to_self_sync
from voice_assistant.tools.outbound_tools import (
    build_outcome_email_html,
    make_outbound_call_tools,
    parse_job_metadata,
)
from voice_assistant.tools.telegram_hitl import notify_owner_of_outcome

logger = logging.getLogger(__name__)

_BOOTSTRAP_SETTINGS = Settings.from_env()
server = AgentServer()


class VoicePersonalAssistant(Agent):
    """Hands-free Voice AI Personal Assistant."""

    def __init__(
        self,
        *,
        instructions: str,
        settings: Settings,
        ack_player: ToolAckPlayer | None = None,
    ) -> None:
        super().__init__(
            instructions=instructions,
            tools=build_all_tools(settings, ack_player=ack_player),
        )


class OutboundBookingAgent(Agent):
    """Automated outbound voice agent for making calls on the user's behalf."""

    def __init__(
        self,
        *,
        instructions: str,
        tools: list[Any],
    ) -> None:
        super().__init__(
            instructions=instructions,
            tools=tools,
        )


def _select_noise_cancellation(params: room_io.types.NoiseCancellationParams):
    if params.participant.kind == rtc.ParticipantKind.PARTICIPANT_KIND_SIP:
        return noise_cancellation.BVCTelephony()
    return noise_cancellation.BVC()


def _build_realtime_input_config(settings: Settings) -> genai_types.RealtimeInputConfig | None:
    """Configure Gemini Live server-side VAD to resist road noise and false barge-ins."""
    sensitivity_map = {
        "LOW": genai_types.StartSensitivity.START_SENSITIVITY_LOW,
        "HIGH": genai_types.StartSensitivity.START_SENSITIVITY_HIGH,
    }
    start_sensitivity = sensitivity_map.get(settings.gemini_vad_start_sensitivity)
    if start_sensitivity is None:
        return None
    return genai_types.RealtimeInputConfig(
        automatic_activity_detection=genai_types.AutomaticActivityDetection(
            start_of_speech_sensitivity=start_sensitivity,
            prefix_padding_ms=250,
            silence_duration_ms=max(200, settings.gemini_vad_silence_ms),
        )
    )


def _build_thinking_config(
    model_id: str, settings: Settings, *, level_override: str = ""
) -> genai_types.ThinkingConfig | None:
    """Configure thinking_level for Gemini Live models that support it (e.g. gemini-live-1)."""
    if model_id.removeprefix("models/") == "gemini-3.8-live":
        return None
    level_map = {
        "MINIMAL": genai_types.ThinkingLevel.MINIMAL,
        "LOW": genai_types.ThinkingLevel.LOW,
        "MEDIUM": genai_types.ThinkingLevel.MEDIUM,
        "HIGH": genai_types.ThinkingLevel.HIGH,
    }
    raw_level = (level_override or settings.gemini_thinking_level).strip().upper()
    level = level_map.get(raw_level)
    if level is None:
        return None
    return genai_types.ThinkingConfig(thinking_level=level)


def _build_ack_player(settings: Settings) -> ToolAckPlayer | None:
    """Create the spoken tool-acknowledgment player when THINKING_SOUND_VOLUME > 0."""
    if settings.thinking_sound_volume <= 0.0:
        return None
    return ToolAckPlayer(volume=min(1.0, max(0.85, settings.thinking_sound_volume)))


def _build_realtime_model(
    *,
    settings: Settings,
    instructions: str,
    temperature: float = 0.6,
    thinking_level_override: str = "",
) -> google.realtime.RealtimeModel:
    model_id = settings.gemini_live_model.removeprefix("google/")
    realtime_kwargs: dict[str, object] = {
        "model": model_id,
        "voice": settings.gemini_voice,
        "instructions": instructions,
        "temperature": temperature,
    }
    if settings.google_api_key:
        realtime_kwargs["api_key"] = settings.google_api_key

    realtime_input_config = _build_realtime_input_config(settings)
    if realtime_input_config is not None:
        realtime_kwargs["realtime_input_config"] = realtime_input_config

    thinking_config = _build_thinking_config(
        model_id, settings, level_override=thinking_level_override
    )
    if thinking_config is not None:
        realtime_kwargs["thinking_config"] = thinking_config

    return google.realtime.RealtimeModel(**realtime_kwargs)


async def _run_outbound_session(
    ctx: JobContext,
    settings: Settings,
    task_data: dict[str, Any],
) -> None:
    """Dial the target phone number over the outbound SIP trunk (e.g. Twilio) and run OutboundBookingAgent."""
    target_phone = normalize_phone_number(str(task_data.get("target_phone_e164", "")))
    target_name = str(task_data.get("target_name") or target_phone or "Outbound Target")
    trunk_id = settings.livekit_outbound_trunk_id

    if not trunk_id or not target_phone:
        reason = (
            "Missing LIVEKIT_OUTBOUND_TRUNK_ID."
            if not trunk_id
            else f"Invalid target phone number: {task_data.get('target_phone_e164')!r}."
        )
        logger.error("Outbound call aborted before dialing: %s", reason)
        try:
            subject, html_body = build_outcome_email_html(
                task_data=task_data,
                status="failed",
                summary=f"Could not place outbound call: {reason}",
                timezone_name=settings.timezone,
            )
            await asyncio.to_thread(_send_email_to_self_sync, settings, subject, html_body)
        except Exception:
            logger.exception("Failed to send outbound failure notification email")
        await notify_owner_of_outcome(
            settings,
            target_name=target_name,
            status="failed",
            summary=f"Could not place outbound call: {reason}",
        )
        await ctx.delete_room()
        return

    instructions = build_outbound_instructions(task_data, settings)
    outbound_tools = make_outbound_call_tools(
        ctx=ctx,
        settings=settings,
        task_data=task_data,
    )
    session = AgentSession(
        llm=_build_realtime_model(
            settings=settings,
            instructions=instructions,
            temperature=0.5,
            thinking_level_override=settings.gemini_outbound_thinking_level,
        ),
        user_away_timeout=300.0,  # Tolerate up to 5 minutes on hold music
    )
    outbound_agent = OutboundBookingAgent(
        instructions=instructions,
        tools=outbound_tools,
    )

    await session.start(
        agent=outbound_agent,
        room=ctx.room,
        room_options=room_io.RoomOptions(
            audio_input=room_io.AudioInputOptions(
                noise_cancellation=_select_noise_cancellation,
            ),
            delete_room_on_close=True,
        ),
    )

    logger.info(
        "Dialing outbound SIP call to %s (%s) via trunk=%s in room=%s",
        target_name,
        target_phone,
        trunk_id,
        ctx.room.name,
    )
    sip_kwargs: dict[str, Any] = {
        "sip_trunk_id": trunk_id,
        "sip_call_to": target_phone,
        "room_name": ctx.room.name,
        "participant_identity": f"sip-{target_phone.lstrip('+')}",
        "participant_name": target_name,
        "play_ringtone": True,
        "wait_until_answered": True,
    }
    if settings.outbound_caller_id:
        sip_kwargs["sip_number"] = settings.outbound_caller_id

    try:
        await ctx.api.sip.create_sip_participant(
            api.CreateSIPParticipantRequest(**sip_kwargs)
        )
        logger.info("Outbound SIP call answered by %s (%s)", target_name, target_phone)
    except Exception as exc:
        logger.exception("Outbound SIP dial failed for %s (%s)", target_name, target_phone)
        try:
            subject, html_body = build_outcome_email_html(
                task_data=task_data,
                status="dial_failed",
                summary=f"Outbound call to {target_name} ({target_phone}) did not connect: {exc}",
                timezone_name=settings.timezone,
            )
            await asyncio.to_thread(_send_email_to_self_sync, settings, subject, html_body)
        except Exception:
            logger.exception("Failed to send dial_failed notification email")
        await notify_owner_of_outcome(
            settings,
            target_name=target_name,
            status="dial_failed",
            summary=f"Outbound call to {target_name} ({target_phone}) did not connect: {exc}",
        )
        await ctx.delete_room()


@server.rtc_session(agent_name=_BOOTSTRAP_SETTINGS.agent_name)
async def voice_assistant_session(ctx: JobContext) -> None:
    """Handle an incoming phone call, LiveKit room session, or scheduled outbound call."""
    settings = Settings.from_env()
    await ctx.connect()

    metadata = parse_job_metadata(ctx.job.metadata)
    if metadata.get("mode") == "outbound":
        await _run_outbound_session(ctx, settings, metadata)
        return

    participant = await ctx.wait_for_participant()
    is_sip_call = participant.kind == rtc.ParticipantKind.PARTICIPANT_KIND_SIP

    if is_sip_call:
        caller_number = participant.attributes.get("sip.phoneNumber")
        normalized_caller = normalize_phone_number(caller_number)
        if not settings.is_caller_allowed(caller_number):
            logger.warning(
                "Rejected unauthorized SIP caller=%r (normalized=%r) in room=%s",
                caller_number,
                normalized_caller,
                ctx.room.name,
            )
            await ctx.delete_room()
            return
        logger.info(
            "Authorized SIP caller=%s connected to room=%s",
            normalized_caller or "<allow_all>",
            ctx.room.name,
        )
    else:
        logger.info(
            "Non-SIP participant=%s connected to room=%s",
            participant.identity,
            ctx.room.name,
        )

    instructions = build_system_instructions(
        owner_email=settings.owner_email or "you@example.com",
        timezone_name=settings.timezone,
        default_location_text=settings.default_location_text,
        use_native_search=settings.gemini_native_search,
    )

    session = AgentSession(
        llm=_build_realtime_model(
            settings=settings,
            instructions=instructions,
            temperature=0.6,
        ),
    )

    ack_player = _build_ack_player(settings)
    assistant = VoicePersonalAssistant(
        instructions=instructions,
        settings=settings,
        ack_player=ack_player,
    )

    await session.start(
        agent=assistant,
        room=ctx.room,
        room_options=room_io.RoomOptions(
            audio_input=room_io.AudioInputOptions(
                noise_cancellation=_select_noise_cancellation,
            ),
            delete_room_on_close=True,
        ),
    )

    if ack_player is not None:
        await ack_player.start(room=ctx.room, agent_session=session)
        ctx.add_shutdown_callback(ack_player.aclose)

    await session.generate_reply(
        instructions=f'Greet the user by saying verbatim: "{settings.greeting}"'
    )


def main() -> None:
    agents.cli.run_app(server)


if __name__ == "__main__":
    main()
