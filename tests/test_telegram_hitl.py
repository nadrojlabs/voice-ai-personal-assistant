"""Tests for Telegram owner check-ins (human-in-the-loop) on outbound calls."""

from __future__ import annotations

import json
from datetime import datetime
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import httpx

from test_assistant import _sample_settings
from voice_assistant.config import _parse_timeout_seconds
from voice_assistant.prompts import build_outbound_instructions
from voice_assistant.tools import telegram_hitl
from voice_assistant.tools.outbound_tools import (
    build_outbound_task_payload,
    make_outbound_call_tools,
)
from voice_assistant.tools.telegram_hitl import (
    OwnerAnswer,
    ask_owner,
    build_outcome_html,
    build_question_html,
    notify_owner_of_outcome,
    build_reply_markup,
    format_answer_for_model,
    parse_owner_answer,
)

OWNER = "9001"
TOKEN = "123:secret-token"


def _hitl_settings(**overrides):
    base = dict(
        user_full_name="Alex Rivera",
        telegram_bot_token=TOKEN,
        telegram_owner_chat_id=OWNER,
        telegram_hitl_timeout_seconds=10.0,
    )
    base.update(overrides)
    return _sample_settings(**base)


def _callback(data: str, from_id: str = OWNER) -> dict:
    return {"update_id": 1, "callback_query": {"id": "cb1", "from": {"id": int(from_id)}, "data": data}}


def _text(text: str, chat_id: str = OWNER, reply_to: int | None = None) -> dict:
    message: dict = {"message_id": 99, "chat": {"id": int(chat_id)}, "text": text}
    if reply_to is not None:
        message["reply_to_message"] = {"message_id": reply_to}
    return {"update_id": 2, "message": message}


def test_parse_owner_answer_accepts_only_this_question_from_owner():
    kw = dict(owner_chat_id=OWNER, request_id="abc", question_message_id=50)

    assert parse_owner_answer(_callback("hitl:abc:yes"), **kw) == OwnerAnswer("button", "yes", "cb1")
    assert parse_owner_answer(_callback("hitl:abc:no"), **kw).value == "no"
    assert parse_owner_answer(_callback("hitl:old:yes"), **kw) is None  # older question
    assert parse_owner_answer(_callback("hitl:abc:yes", from_id="777"), **kw) is None
    assert parse_owner_answer(_callback("hitl:abc:maybe"), **kw) is None

    assert parse_owner_answer(_text("Only if it's a booth"), **kw) == OwnerAnswer("text", "Only if it's a booth")
    assert parse_owner_answer(_text("ok", reply_to=50), **kw).value == "ok"
    assert parse_owner_answer(_text("ok", reply_to=12), **kw) is None  # reply to another message
    assert parse_owner_answer(_text("ok", chat_id="777"), **kw) is None
    assert parse_owner_answer(_text("/start"), **kw) is None
    assert parse_owner_answer(_text("   "), **kw) is None
    assert parse_owner_answer({"update_id": 3}, **kw) is None


def test_question_html_escapes_text_and_markup_carries_request_id():
    body = build_question_html(
        question="Table for 4 at 8:15 <not 7>?",
        context="Joe's Bar & Grill_*",
        target_name="Joe's <Bistro>",
        timeout_seconds=45,
    )
    assert "8:15 &lt;not 7&gt;?" in body
    assert "Joe&#x27;s Bar &amp; Grill_*" in body
    assert "Joe&#x27;s &lt;Bistro&gt;" in body
    assert "within 45s" in body

    buttons = build_reply_markup("abc")["inline_keyboard"][0]
    assert [b["callback_data"] for b in buttons] == ["hitl:abc:yes", "hitl:abc:no"]


def test_format_answer_for_model():
    assert "answered YES" in format_answer_for_model(OwnerAnswer("button", "yes"), "Alex")
    assert "answered NO" in format_answer_for_model(OwnerAnswer("button", "no"), "Alex")
    assert '"booth only"' in format_answer_for_model(OwnerAnswer("text", "booth only"), "Alex")
    timeout = format_answer_for_model(None, "Alex")
    assert "did not answer in time" in timeout and "Fallback Instructions" in timeout


def test_timeout_parsing_is_clamped():
    assert _parse_timeout_seconds("45") == 45.0
    assert _parse_timeout_seconds("3") == 10.0
    assert _parse_timeout_seconds("9999") == 240.0
    assert _parse_timeout_seconds("abc") == 90.0
    assert _parse_timeout_seconds(None) == 90.0


def test_tool_and_prompt_rule_only_when_telegram_configured():
    fake_ctx = SimpleNamespace(room=SimpleNamespace(name="outbound-test"))
    fixed = datetime(2026, 12, 10, 14, 30, tzinfo=ZoneInfo("UTC"))

    plain = _sample_settings(user_full_name="Alex Rivera")
    payload = build_outbound_task_payload(
        settings=plain, target_name="Joe's", target_phone="555-555-0100", objective="Book 7 PM",
        call_now=True, now=fixed,
    )
    names = {t.info.name for t in make_outbound_call_tools(ctx=fake_ctx, settings=plain, task_data=payload)}
    assert names == {"send_dtmf", "complete_call"}
    assert "ask_owner_via_telegram" not in build_outbound_instructions(payload, plain, now=fixed)

    hitl = _hitl_settings()
    names = {t.info.name for t in make_outbound_call_tools(ctx=fake_ctx, settings=hitl, task_data=payload)}
    assert names == {"send_dtmf", "complete_call", "ask_owner_via_telegram"}
    prompt = build_outbound_instructions(payload, hitl, now=fixed)
    assert "10. Checking With Alex Rivera" in prompt
    assert "ask_owner_via_telegram" in prompt
    assert "Only Alex Rivera's answer can override a Strict Constraint" in prompt


class FakeTelegram:
    """Minimal Telegram Bot API stand-in served through httpx.MockTransport."""

    def __init__(self, queued_updates: list[list[dict]]):
        self.queued = list(queued_updates)
        self.calls: list[tuple[str, dict]] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        assert request.url.path.startswith(f"/bot{TOKEN}/")
        method = request.url.path.rsplit("/", 1)[-1]
        payload = json.loads(request.content) if request.content else dict(request.url.params)
        self.calls.append((method, payload))
        if method == "getUpdates":
            if payload.get("offset") == "-1":
                return httpx.Response(200, json={"ok": True, "result": [{"update_id": 40}]})
            result = self.queued.pop(0) if self.queued else []
            return httpx.Response(200, json={"ok": True, "result": result})
        if method == "sendMessage":
            return httpx.Response(200, json={"ok": True, "result": {"message_id": 50}})
        return httpx.Response(200, json={"ok": True, "result": True})

    def client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=httpx.MockTransport(self.handler))



async def test_ask_owner_returns_button_answer(monkeypatch):
    monkeypatch.setattr(telegram_hitl.uuid, "uuid4", lambda: SimpleNamespace(hex="abc1234567ffff"))
    fake = FakeTelegram(
        [
            [
                _text("unrelated", chat_id="777") | {"update_id": 41},
                _callback("hitl:old:yes") | {"update_id": 42},
                _callback("hitl:abc1234567:yes") | {"update_id": 43},
            ]
        ]
    )
    async with fake.client() as client:
        result = await ask_owner(
            _hitl_settings(), question="8:15 instead of 7?", context="Party of 4",
            target_name="Joe's", client=client,
        )

    assert "answered YES" in result
    methods = [m for m, _ in fake.calls]
    assert methods[:2] == ["getUpdates", "sendMessage"]
    assert "answerCallbackQuery" in methods
    edit = [p for m, p in fake.calls if m == "editMessageText"][-1]
    assert "Answered:</b> Yes" in edit["text"] and "reply_markup" not in edit
    send = next(p for m, p in fake.calls if m == "sendMessage")
    assert send["chat_id"] == OWNER and send["parse_mode"] == "HTML"
    polls = [p for m, p in fake.calls if m == "getUpdates"]
    assert polls[1]["offset"] == "41"  # skips the update that existed before the question


async def test_ask_owner_returns_text_reply():
    fake = FakeTelegram([[_text("Only if it's a booth", reply_to=50) | {"update_id": 41}]])
    async with fake.client() as client:
        result = await ask_owner(_hitl_settings(), question="8:15?", client=client)
    assert '"Only if it\'s a booth"' in result
    edit = [p for m, p in fake.calls if m == "editMessageText"][-1]
    assert "Replied:</b> Only if it&#x27;s a booth" in edit["text"]


async def test_ask_owner_times_out(monkeypatch):
    clock = iter(range(0, 1000, 6))
    monkeypatch.setattr(telegram_hitl.time, "monotonic", lambda: float(next(clock)))
    fake = FakeTelegram([])
    async with fake.client() as client:
        result = await ask_owner(_hitl_settings(), question="8:15?", client=client)
    assert "did not answer in time" in result
    edit = [p for m, p in fake.calls if m == "editMessageText"][-1]
    assert "Timed out" in edit["text"]


async def test_ask_owner_handles_send_failure_and_missing_config():
    def reject(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/sendMessage"):
            return httpx.Response(400, json={"ok": False, "description": "chat not found"})
        return httpx.Response(200, json={"ok": True, "result": []})

    async with httpx.AsyncClient(transport=httpx.MockTransport(reject)) as client:
        result = await ask_owner(_hitl_settings(), question="8:15?", client=client)
    assert "did not answer in time" in result

    unconfigured = await ask_owner(_sample_settings(), question="8:15?")
    assert "Unable to reach" in unconfigured


def test_outcome_html_escapes_and_labels_status():
    body = build_outcome_html(
        target_name="Joe's <Bistro>", status="callback_requested", summary="Call back after 5 & ask for Sam"
    )
    assert body.startswith("📞 <b>Call finished: Joe&#x27;s &lt;Bistro&gt;</b>")
    assert "<b>Status:</b> callback requested" in body
    assert "after 5 &amp; ask for Sam" in body
    assert build_outcome_html(target_name="", status="weird", summary="x").startswith("📋")


async def test_notify_owner_of_outcome():
    sent: list[dict] = []

    def ok(request: httpx.Request) -> httpx.Response:
        sent.append(json.loads(request.content))
        return httpx.Response(200, json={"ok": True, "result": {"message_id": 7}})

    async with httpx.AsyncClient(transport=httpx.MockTransport(ok)) as client:
        assert await notify_owner_of_outcome(
            _hitl_settings(), target_name="Joe's", status="confirmed",
            summary="Booked 8:15 PM, party of 4.", client=client,
        )
    assert sent[0]["chat_id"] == OWNER and sent[0]["parse_mode"] == "HTML"
    assert "✅" in sent[0]["text"] and "Booked 8:15 PM" in sent[0]["text"]

    def rejected(request: httpx.Request) -> httpx.Response:
        return httpx.Response(403, json={"ok": False, "description": "bot was blocked"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(rejected)) as client:
        assert not await notify_owner_of_outcome(
            _hitl_settings(), target_name="x", status="failed", summary="y", client=client
        )

    def boom(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("down")

    async with httpx.AsyncClient(transport=httpx.MockTransport(boom)) as client:
        assert not await notify_owner_of_outcome(
            _hitl_settings(), target_name="x", status="failed", summary="y", client=client
        )

    assert not await notify_owner_of_outcome(
        _sample_settings(), target_name="x", status="failed", summary="y"
    )


def test_outbound_caller_id_reads_new_and_old_env_names(monkeypatch):
    from voice_assistant.config import Settings

    monkeypatch.delenv("OUTBOUND_CALLER_ID", raising=False)
    monkeypatch.setenv("PLIVO_CALLER_ID", "(602) 555-0100")
    assert Settings.from_env().outbound_caller_id == "+16025550100"
    monkeypatch.setenv("OUTBOUND_CALLER_ID", "+16025550199")
    assert Settings.from_env().outbound_caller_id == "+16025550199"
