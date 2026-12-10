"""Deterministic spoken acknowledgment player for tool calls on LiveKit telephony."""

from __future__ import annotations

import logging
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

from livekit import rtc
from livekit.agents import (
    AgentSession,
    AgentStateChangedEvent,
    AudioConfig,
    BackgroundAudioPlayer,
    PlayHandle,
)

logger = logging.getLogger(__name__)

ACK_ASSETS_DIR = Path(__file__).resolve().parent / "assets" / "acks"


class ToolAckPlayer:
    """Plays pre-rendered Aoede spoken acknowledgments the instant a tool starts.

    Uses a dedicated LiveKit BackgroundAudioPlayer track so acknowledgments:
    - Fire deterministically at 0ms when any tool begins (even when Gemini emits a silent tool call).
    - Pass cleanly through cellular/SIP noise gates (real human speech, not quiet clicks).
    - Stop smoothly the millisecond Gemini begins speaking the tool answer.
    """

    def __init__(self, *, volume: float = 0.95) -> None:
        self._volume = max(0.0, min(volume, 1.0))
        self._player = BackgroundAudioPlayer()
        self._session: AgentSession | None = None
        self._started = False
        self._current_handle: PlayHandle | None = None

    async def start(self, *, room: rtc.Room, agent_session: AgentSession) -> None:
        if self._volume <= 0.0:
            return
        self._session = agent_session
        await self._player.start(room=room, agent_session=agent_session)
        agent_session.on("agent_state_changed", self._on_agent_state_changed)
        self._started = True

    async def aclose(self) -> None:
        if self._session is not None:
            self._session.off("agent_state_changed", self._on_agent_state_changed)
        self._stop_current()
        self._started = False
        await self._player.aclose()

    def _stop_current(self) -> None:
        if self._current_handle is not None and not self._current_handle.done():
            self._current_handle.stop()
        self._current_handle = None

    def _on_agent_state_changed(self, ev: AgentStateChangedEvent) -> None:
        logger.info("Agent state changed: %s -> %s", ev.old_state, ev.new_state)
        if ev.new_state == "speaking":
            self._stop_current()

    def clip_path(self, category: str) -> Path | None:
        path = ACK_ASSETS_DIR / f"{category}.wav"
        return path if path.exists() else None

    def play_ack(self, category: str) -> bool:
        """Play the spoken acknowledgment clip for a tool category if safe to do so."""
        if not self._started or self._volume <= 0.0:
            return False
        if self._session is not None and self._session.agent_state == "speaking":
            logger.info("Skipping %s ack because agent is already speaking", category)
            return False

        path = self.clip_path(category)
        if path is None:
            logger.warning("Missing acknowledgment clip for category=%r", category)
            return False

        self._stop_current()
        self._current_handle = self._player.play(
            AudioConfig(
                str(path),
                volume=self._volume,
                fade_in=0.04,
                fade_out=0.15,
            )
        )
        logger.info("Playing spoken ack clip=%s", path.name)
        return True

    @asynccontextmanager
    async def track_tool(self, category: str, tool_name: str) -> AsyncIterator[None]:
        """Play the spoken acknowledgment and log exact tool execution timing."""
        t0 = time.monotonic()
        logger.info("Tool started: %s (category=%s)", tool_name, category)
        self.play_ack(category)
        try:
            yield
        finally:
            elapsed = time.monotonic() - t0
            logger.info("Tool finished: %s in %.2fs", tool_name, elapsed)


@asynccontextmanager
async def maybe_track_tool(
    ack_player: ToolAckPlayer | None, category: str, tool_name: str
) -> AsyncIterator[None]:
    """Track tool timing and play ack if an ack_player is attached."""
    if ack_player is not None:
        async with ack_player.track_tool(category, tool_name):
            yield
        return

    t0 = time.monotonic()
    logger.info("Tool started: %s (category=%s)", tool_name, category)
    try:
        yield
    finally:
        logger.info("Tool finished: %s in %.2fs", tool_name, time.monotonic() - t0)
