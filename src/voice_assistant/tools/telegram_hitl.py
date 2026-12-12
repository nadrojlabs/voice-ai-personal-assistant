"""Human-in-the-loop owner check-ins over Telegram during live outbound calls.

When the person on an outbound call asks something the agent can't answer (a different
time, a price, an option outside the constraints), the agent sends the owner a Telegram
message with Yes/No buttons, waits for a tap or a typed reply, and hands the answer back
to Gemini as the tool result.

Replies are read by long-polling ``getUpdates`` on a bot token dedicated to this agent.
A process-wide lock keeps one question pending at a time, and every update is checked
against the pending question (button callback ID, owner chat ID, reply target) so an
unrelated message is never taken as the answer.
"""

from __future__ import annotations

import asyncio
import html
import logging
import time
import uuid
from dataclasses import dataclass
from typing import Any

import httpx
from livekit.agents import function_tool

from voice_assistant.config import Settings

logger = logging.getLogger(__name__)

# httpx logs every request URL at INFO, and Telegram puts the bot token in the URL path.
logging.getLogger("httpx").setLevel(logging.WARNING)

_TELEGRAM_API = "https://api.telegram.org"
_MAX_POLL_SECONDS = 10
_POLL_LOCK = asyncio.Lock()


@dataclass(frozen=True)
class OwnerAnswer:
    """An answer from the owner: a button tap ("yes"/"no") or a typed reply."""

    kind: str  # "button" or "text"
    value: str
    callback_query_id: str = ""


def build_question_html(
    *,
    question: str,
    context: str,
    target_name: str,
    timeout_seconds: float,
) -> str:
    """Render the Telegram message (HTML parse mode, all dynamic text escaped)."""
    lines = [f"📞 <b>Live call: {html.escape(target_name or 'outbound call')}</b>", ""]
    lines.append(f"<b>Question:</b> {html.escape(question.strip())}")
    if context.strip():
        lines.append(f"<b>Context:</b> {html.escape(context.strip())}")
    lines.append("")
    lines.append(
        f"<i>Tap a button or type a reply within {int(timeout_seconds)}s. "
        "They're waiting on the line.</i>"
    )
    return "\n".join(lines)


def build_reply_markup(request_id: str) -> dict[str, Any]:
    return {
        "inline_keyboard": [
            [
                {"text": "✅ Yes", "callback_data": f"hitl:{request_id}:yes"},
                {"text": "❌ No", "callback_data": f"hitl:{request_id}:no"},
            ]
        ]
    }


def parse_owner_answer(
    update: dict[str, Any],
    *,
    owner_chat_id: str,
    request_id: str,
    question_message_id: int,
) -> OwnerAnswer | None:
    """Return the owner's answer if this update answers the pending question, else None.

    Accepted:
    - A tap on this question's Yes/No button, by the owner.
    - A text message in the owner's chat that is either a reply to this question or not a
      reply to anything. Replies to older messages and slash commands are ignored.
    """
    callback = update.get("callback_query")
    if callback:
        from_id = str((callback.get("from") or {}).get("id", ""))
        data = str(callback.get("data") or "")
        prefix = f"hitl:{request_id}:"
        if from_id == owner_chat_id and data.startswith(prefix):
            choice = data[len(prefix):]
            if choice in {"yes", "no"}:
                return OwnerAnswer(
                    kind="button",
                    value=choice,
                    callback_query_id=str(callback.get("id", "")),
                )
        return None

    message = update.get("message")
    if not message:
        return None
    chat_id = str((message.get("chat") or {}).get("id", ""))
    text = str(message.get("text") or "").strip()
    if chat_id != owner_chat_id or not text or text.startswith("/"):
        return None
    reply_to = message.get("reply_to_message")
    if reply_to and reply_to.get("message_id") != question_message_id:
        return None
    return OwnerAnswer(kind="text", value=text)


def format_answer_for_model(answer: OwnerAnswer | None, owner_name: str) -> str:
    """Turn the owner's answer (or a timeout) into the tool result Gemini reads."""
    if answer is None:
        return (
            f"{owner_name} did not answer in time. Do not agree to anything that needs "
            f"{owner_name}'s approval. Tell them you couldn't confirm right now and follow "
            "the Fallback Instructions."
        )
    if answer.kind == "button":
        decision = "YES" if answer.value == "yes" else "NO"
        return (
            f"{owner_name} answered {decision}. Continue the call accordingly and relay "
            "the decision naturally; don't mention Telegram."
        )
    return (
        f'{owner_name} replied: "{answer.value}". Treat this as {owner_name}\'s instruction '
        "for this call, continue accordingly, and don't mention Telegram."
    )


def _owner_first_name(settings: Settings) -> str:
    name = settings.user_full_name.strip()
    return name.split()[0] if name else "The owner"


async def _post(client: httpx.AsyncClient, base: str, method: str, **payload: Any) -> dict:
    resp = await client.post(f"{base}/{method}", json=payload)
    return resp.json()


async def _best_effort(client: httpx.AsyncClient, base: str, method: str, **payload: Any) -> None:
    try:
        await _post(client, base, method, **payload)
    except Exception as exc:  # never log the exception text: it can contain the URL
        logger.warning("Telegram %s failed (%s)", method, type(exc).__name__)


async def ask_owner(
    settings: Settings,
    *,
    question: str,
    context: str = "",
    target_name: str = "",
    client: httpx.AsyncClient | None = None,
) -> str:
    """Send the question to the owner on Telegram and wait for an answer or the timeout."""
    owner_name = _owner_first_name(settings)
    if not settings.telegram_hitl_enabled:
        return (
            f"Unable to reach {owner_name} right now. Don't agree to anything that needs "
            "their approval; follow the Fallback Instructions."
        )

    owns_client = client is None
    if client is None:
        client = httpx.AsyncClient(timeout=_MAX_POLL_SECONDS + 10)
    base = f"{_TELEGRAM_API}/bot{settings.telegram_bot_token}"
    chat_id = settings.telegram_owner_chat_id
    timeout = settings.telegram_hitl_timeout_seconds
    request_id = uuid.uuid4().hex[:10]
    text = build_question_html(
        question=question, context=context, target_name=target_name, timeout_seconds=timeout
    )

    try:
        async with _POLL_LOCK:
            # Skip anything that arrived before this question (offset=-1 returns only the latest).
            offset: int | None = None
            try:
                latest = (await client.get(f"{base}/getUpdates", params={"offset": -1})).json()
                results = latest.get("result") or []
                if results:
                    offset = int(results[-1]["update_id"]) + 1
            except Exception as exc:
                logger.warning("Telegram getUpdates (flush) failed (%s)", type(exc).__name__)

            try:
                sent = await _post(
                    client,
                    base,
                    "sendMessage",
                    chat_id=chat_id,
                    text=text,
                    parse_mode="HTML",
                    reply_markup=build_reply_markup(request_id),
                )
            except Exception as exc:
                logger.error("Telegram sendMessage failed (%s)", type(exc).__name__)
                return format_answer_for_model(None, owner_name)
            if not sent.get("ok"):
                logger.error("Telegram sendMessage rejected: %s", sent.get("description"))
                return format_answer_for_model(None, owner_name)
            message_id = int(sent["result"]["message_id"])
            logger.info("HITL question %s sent to owner (target=%s)", request_id, target_name)

            answer: OwnerAnswer | None = None
            try:
                answer = await _wait_for_answer(
                    client, base, chat_id, request_id, message_id, offset, timeout
                )
            except asyncio.CancelledError:
                await _best_effort(
                    client, base, "editMessageText",
                    chat_id=chat_id, message_id=message_id, parse_mode="HTML",
                    text=f"{text}\n\n☎️ <b>Call ended before an answer.</b>",
                )
                raise

            if answer is None:
                status = "⏰ <b>Timed out.</b> The agent followed your fallback instructions."
            elif answer.kind == "button":
                await _best_effort(
                    client, base, "answerCallbackQuery",
                    callback_query_id=answer.callback_query_id,
                    text=f"Sent '{answer.value.title()}' to your assistant.",
                )
                status = f"✅ <b>Answered:</b> {answer.value.title()}"
            else:
                status = f"💬 <b>Replied:</b> {html.escape(answer.value)}"
            # Editing without reply_markup also removes the buttons.
            await _best_effort(
                client, base, "editMessageText",
                chat_id=chat_id, message_id=message_id, parse_mode="HTML",
                text=f"{text}\n\n{status}",
            )
            logger.info(
                "HITL question %s resolved: %s", request_id, answer.kind if answer else "timeout"
            )
            return format_answer_for_model(answer, owner_name)
    finally:
        if owns_client:
            await client.aclose()


async def _wait_for_answer(
    client: httpx.AsyncClient,
    base: str,
    chat_id: str,
    request_id: str,
    message_id: int,
    offset: int | None,
    timeout: float,
) -> OwnerAnswer | None:
    deadline = time.monotonic() + timeout
    while (remaining := deadline - time.monotonic()) > 0:
        params: dict[str, Any] = {
            "timeout": max(1, min(_MAX_POLL_SECONDS, int(remaining))),
            "allowed_updates": '["message","callback_query"]',
        }
        if offset is not None:
            params["offset"] = offset
        try:
            updates = (await client.get(f"{base}/getUpdates", params=params)).json()
        except Exception as exc:
            logger.warning("Telegram getUpdates failed (%s)", type(exc).__name__)
            await asyncio.sleep(1.0)
            continue
        if not updates.get("ok"):
            logger.warning("Telegram getUpdates rejected: %s", updates.get("description"))
            await asyncio.sleep(1.0)
            continue
        for update in updates.get("result") or []:
            offset = int(update["update_id"]) + 1
            answer = parse_owner_answer(
                update,
                owner_chat_id=chat_id,
                request_id=request_id,
                question_message_id=message_id,
            )
            if answer is not None:
                return answer
    return None


_OUTCOME_ICONS = {
    "confirmed": "✅",
    "callback_requested": "📞",
    "voicemail": "📼",
    "no_answer": "🔕",
    "dial_failed": "⚠️",
    "failed": "⚠️",
}


def build_outcome_html(*, target_name: str, status: str, summary: str) -> str:
    """Render a short Telegram summary of how an outbound call ended."""
    status = status.strip() or "unknown"
    icon = _OUTCOME_ICONS.get(status.lower(), "📋")
    label = status.replace("_", " ")
    return (
        f"{icon} <b>Call finished: {html.escape(target_name or 'outbound call')}</b>\n"
        f"<b>Status:</b> {html.escape(label)}\n\n"
        f"{html.escape(summary.strip())}"
    )


async def notify_owner_of_outcome(
    settings: Settings,
    *,
    target_name: str,
    status: str,
    summary: str,
    client: httpx.AsyncClient | None = None,
) -> bool:
    """Text the owner the call outcome on Telegram. Best effort: never raises.

    Returns True when Telegram accepted the message, False when it's not configured or failed.
    """
    if not settings.telegram_hitl_enabled:
        return False
    owns_client = client is None
    if client is None:
        client = httpx.AsyncClient(timeout=15)
    base = f"{_TELEGRAM_API}/bot{settings.telegram_bot_token}"
    try:
        result = await _post(
            client,
            base,
            "sendMessage",
            chat_id=settings.telegram_owner_chat_id,
            text=build_outcome_html(target_name=target_name, status=status, summary=summary),
            parse_mode="HTML",
        )
        if not result.get("ok"):
            logger.warning("Telegram outcome message rejected: %s", result.get("description"))
            return False
        return True
    except Exception as exc:  # never log the exception text: it can contain the URL
        logger.warning("Telegram outcome message failed (%s)", type(exc).__name__)
        return False
    finally:
        if owns_client:
            await client.aclose()


def make_telegram_hitl_tools(settings: Settings, *, target_name: str = "") -> list[Any]:
    """Return the owner check-in tool, or nothing when Telegram isn't configured."""
    if not settings.telegram_hitl_enabled:
        return []
    owner_name = _owner_first_name(settings)
    timeout = int(settings.telegram_hitl_timeout_seconds)

    @function_tool(
        name="ask_owner_via_telegram",
        description=(
            f"Ask {owner_name} a quick question by text message during this live call, when "
            "the other person asks something you can't answer from your instructions or "
            "proposes something outside the Strict Constraints. Waits up to "
            f"{timeout} seconds for the answer. Before calling, tell them you're checking "
            f"with {owner_name} and it may take a minute or so."
        ),
    )
    async def ask_owner_via_telegram(question: str, context: str = "") -> str:
        """Ask the owner one short, specific question and wait for the answer.

        Args:
            question: One short question, yes/no when possible (e.g. "They only have 8:15 PM, not 7. OK?").
            context: Brief context on what's been discussed, so the owner can decide fast.
        """
        return await ask_owner(
            settings, question=question, context=context, target_name=target_name
        )

    return [ask_owner_via_telegram]
