"""Unit tests for the Voice AI Personal Assistant."""

from __future__ import annotations

import base64
from datetime import datetime
from email import message_from_bytes
from zoneinfo import ZoneInfo

from types import SimpleNamespace

import pytest
from livekit.agents.llm import ChatContext, ChatMessage, FunctionCallOutput
from livekit.plugins import google

from voice_assistant.agent import (
    VoicePersonalAssistant,
    OutboundBookingAgent,
    _build_ack_player,
    _build_realtime_input_config,
    _build_thinking_config,
)
from voice_assistant.config import Settings, normalize_phone_number
from voice_assistant.prompts import (
    build_outbound_instructions,
    build_system_instructions,
)
from voice_assistant.tools.outbound_tools import (
    OutboundOutcomeReporter,
    build_outbound_task_payload,
    build_outcome_email_html,
    format_session_transcript,
    make_outbound_call_tools,
    parse_dtmf_sequence,
    parse_job_metadata,
    summarize_outbound_transcript,
)
from voice_assistant.tools.calendar_tools import (
    format_event_for_voice,
    parse_local_datetime,
)
from voice_assistant.tools.docs_tools import (
    escape_drive_query,
    extract_doc_text,
    get_doc_append_index,
)
from voice_assistant.tools.email_tools import (
    build_raw_html_draft,
    extract_email_body,
)
from voice_assistant.tools.gemini_agent_tools import (
    extract_interaction_text,
    format_deep_research_bookmark,
    parse_deep_research_bookmark,
    plain_text_to_simple_html,
)
from voice_assistant.tools.places_tool import (
    extract_neighborhood,
    format_places_response,
    format_price_level,
    normalize_places_query,
    rank_and_filter_places,
)


def _sample_settings(**overrides) -> Settings:
    base = dict(
        agent_name="voice-ai-personal-assistant",
        google_api_key="test-key",
        gemini_live_model="gemini-live-1",
        gemini_voice="Aoede",
        gemini_search_model="gemini-3.8-flash",
        gemini_analysis_model="gemini-4-hydrogen",
        gemini_deep_research_agent="deep-research-preview-04-2026",
        gemini_vad_start_sensitivity="LOW",
        gemini_vad_silence_ms=700,
        gemini_thinking_level="LOW",
        thinking_sound_volume=0.65,
        google_places_api_key="places-key",
        google_oauth_client_id="client-id",
        google_oauth_client_secret="client-secret",
        google_oauth_refresh_token="refresh-token",
        owner_email="user@example.com",
        timezone="America/Phoenix",
        greeting="Hi Alex, I'm here to help, what do you need?",
        default_location_text="Austin, Texas 78701",
        default_lat=30.2672,
        default_lng=-97.7431,
        default_radius_meters=10000.0,
        allowed_caller_numbers=frozenset({"+15555551234"}),
        allow_all_callers=False,
    )
    base.update(overrides)
    return Settings(**base)


def test_build_system_instructions_injects_local_datetime():
    fixed = datetime(2026, 12, 5, 16, 5, tzinfo=ZoneInfo("UTC"))  # 9:05 AM MST
    prompt = build_system_instructions(
        owner_email="user@example.com",
        timezone_name="America/Phoenix",
        default_location_text="Austin, Texas 78701",
        now=fixed,
    )
    assert "Today is Saturday, December 5, 2026." in prompt
    assert "The current time is 9:05 AM." in prompt
    assert "{{" not in prompt
    assert "user@example.com" in prompt
    assert "Austin, Texas 78701" in prompt
    assert "end_voice_ai_assistant_call" in prompt
    assert "I am driving" not in prompt
    assert "outbound appointment scheduling" in prompt
    assert "Use Google Search" in prompt
    assert "web_search" not in prompt

    fallback_prompt = build_system_instructions(
        owner_email="user@example.com",
        timezone_name="America/Phoenix",
        default_location_text="Austin, Texas 78701",
        use_native_search=False,
        now=fixed,
    )
    assert "Use web_search" in fallback_prompt


def test_phone_normalization_and_caller_allowlist():
    assert normalize_phone_number("(555) 555-1234") == "+15555551234"
    assert normalize_phone_number("1-555-555-1234") == "+15555551234"
    assert normalize_phone_number("sip:+15555551234@sip.livekit.cloud") == "+15555551234"
    assert normalize_phone_number("tel:+15555551234") == "+15555551234"
    assert normalize_phone_number("") == ""

    settings = _sample_settings(allowed_caller_numbers=frozenset({"+15555551234"}))
    assert settings.is_caller_allowed("+15555551234") is True
    assert settings.is_caller_allowed("(555) 555-1234") is True
    assert settings.is_caller_allowed("sip:+15555551234@sip.livekit.cloud") is True
    assert settings.is_caller_allowed("+15555559999") is False
    assert settings.is_caller_allowed(None) is False

    # Fail closed when allowlist is empty and allow_all_callers is False
    closed = _sample_settings(allowed_caller_numbers=frozenset(), allow_all_callers=False)
    assert closed.is_caller_allowed("+15555551234") is False

    # Explicit opt-in allows callers
    open_cfg = _sample_settings(allowed_caller_numbers=frozenset(), allow_all_callers=True)
    assert open_cfg.is_caller_allowed("+15555559999") is True


def test_places_filtering_ranking_and_formatting():
    sample_places = [
        {
            "displayName": {"text": "Low Rating Spot"},
            "rating": 4.2,
            "userRatingCount": 800,
            "priceLevel": "PRICE_LEVEL_INEXPENSIVE",
            "formattedAddress": "100 Main St, Austin, TX 78701",
            "addressComponents": [{"longText": "Downtown", "types": ["neighborhood"]}],
        },
        {
            "displayName": {"text": "Too Few Reviews"},
            "rating": 4.9,
            "userRatingCount": 42,
            "priceLevel": "PRICE_LEVEL_MODERATE",
            "formattedAddress": "200 Main St, Austin, TX 78701",
        },
        {
            "displayName": {"text": "Top Rated Gem"},
            "rating": 4.8,
            "userRatingCount": 950,
            "priceLevel": "PRICE_LEVEL_MODERATE",
            "primaryTypeDisplayName": {"text": "Chinese Restaurant"},
            "formattedAddress": "300 Congress Ave, Austin, TX 78701",
            "addressComponents": [{"longText": "East Cesar Chavez", "types": ["neighborhood"]}],
            "nationalPhoneNumber": "(512) 555-0199",
            "websiteUri": "https://topgem.example.com",
            "googleMapsUri": "https://maps.google.com/?cid=1",
        },
        {
            "displayName": {"text": "Solid Favorite"},
            "rating": 4.5,
            "userRatingCount": 1200,
            "priceLevel": "PRICE_LEVEL_INEXPENSIVE",
            "primaryTypeDisplayName": {"text": "Noodle Shop"},
            "formattedAddress": "400 Lamar Blvd, Austin, TX 78701",
            "googleMapsUri": "https://maps.google.com/?cid=2",
        },
        {
            "displayName": {"text": "Third Place"},
            "rating": 4.4,
            "userRatingCount": 250,
            "priceLevel": "PRICE_LEVEL_EXPENSIVE",
            "formattedAddress": "500 Guadalupe St, Austin, TX 78701",
        },
        {
            "displayName": {"text": "Fourth Place"},
            "rating": 4.3,
            "userRatingCount": 120,
            "priceLevel": "PRICE_LEVEL_MODERATE",
            "formattedAddress": "600 Guadalupe St, Austin, TX 78701",
        },
    ]

    cuisine_results = rank_and_filter_places(
        sample_places, named_place=False, max_results=3
    )
    names = [p["displayName"]["text"] for p in cuisine_results]
    assert len(names) == 3
    assert "Low Rating Spot" not in names
    assert "Too Few Reviews" not in names
    assert names[0] == "Top Rated Gem"

    five_results = rank_and_filter_places(
        sample_places, named_place=False, max_results=5
    )
    assert len(five_results) == 4  # all 4 qualified spots returned when max_results=5

    # Named place lookup does not apply the cutoff
    named_results = rank_and_filter_places(sample_places[:2], named_place=True)
    assert [p["displayName"]["text"] for p in named_results] == [
        "Low Rating Spot",
        "Too Few Reviews",
    ]

    assert format_price_level("PRICE_LEVEL_MODERATE") == "moderate"
    assert format_price_level(None) == "price not listed"
    assert extract_neighborhood(sample_places[2]) == "East Cesar Chavez"

    formatted = format_places_response(
        cuisine_results,
        search="Chinese restaurants in Austin Texas 78701",
        named_place=False,
    )
    assert "Phone: (512) 555-0199" in formatted
    assert "Phone: none" in formatted  # Solid Favorite has no nationalPhoneNumber
    assert "Website: https://topgem.example.com" in formatted
    assert "Website: none" in formatted  # Solid Favorite has no websiteUri

    q1, bias1 = normalize_places_query("restaurants near me", "Austin, Texas 78701")
    assert q1 == "restaurants in Austin, Texas 78701"
    assert bias1 is True

    q2, bias2 = normalize_places_query("tacos in Dallas, Texas", "Austin, Texas 78701")
    assert q2 == "tacos in Dallas, Texas"
    assert bias2 is False

    # ZIP code and street match must outrank higher-review places in other ZIP codes
    zip_ranked = rank_and_filter_places(
        [
            {
                "displayName": {"text": "Far Away Spot"},
                "rating": 4.7,
                "userRatingCount": 2000,
                "formattedAddress": "15000 N Burnet Rd, Austin, TX 78758",
            },
            {
                "displayName": {"text": "Right On Street 78701"},
                "rating": 4.4,
                "userRatingCount": 140,
                "formattedAddress": "921 E Cesar Chavez St, Austin, TX 78701",
            },
            {
                "displayName": {"text": "Also In 78701"},
                "rating": 4.5,
                "userRatingCount": 350,
                "formattedAddress": "1019 Congress Ave, Austin, TX 78701",
            },
        ],
        named_place=False,
        search="Chinese restaurant on Cesar Chavez in 78701",
    )
    assert [p["displayName"]["text"] for p in zip_ranked][:2] == [
        "Right On Street 78701",
        "Also In 78701",
    ]


def test_email_html_draft_and_body_extraction():
    raw = build_raw_html_draft(
        to_email="user@example.com",
        subject="Local Chinese Restaurants",
        html_body="Place One<br>Address One<br><br>Place Two<br>Address Two",
        in_reply_to="<msg-123@example.com>",
    )
    decoded = message_from_bytes(base64.urlsafe_b64decode(raw))
    assert decoded["To"] == "user@example.com"
    assert decoded["Subject"] == "Local Chinese Restaurants"
    assert decoded["In-Reply-To"] == "<msg-123@example.com>"
    assert decoded.get_content_type() == "text/html"
    payload_text = decoded.get_payload(decode=True).decode("utf-8")
    assert "<br><br>" in payload_text

    encoded_plain = base64.urlsafe_b64encode(b"Hello from Austin").decode("ascii")
    body = extract_email_body(
        {
            "mimeType": "multipart/alternative",
            "parts": [{"mimeType": "text/plain", "body": {"data": encoded_plain}}],
        }
    )
    assert body == "Hello from Austin"


def test_calendar_datetime_parsing_and_formatting():
    dt = parse_local_datetime("2026-12-05T14:30:00", "America/Phoenix")
    assert dt.utcoffset().total_seconds() == -7 * 3600

    formatted = format_event_for_voice(
        {
            "id": "evt_1",
            "summary": "Dentist",
            "start": {"dateTime": "2026-12-05T14:30:00-07:00"},
            "end": {"dateTime": "2026-12-05T15:30:00-07:00"},
            "location": "Congress Ave",
        },
        "America/Phoenix",
    )
    assert "Title: Dentist" in formatted
    assert "2:30 PM to 3:30 PM" in formatted
    assert "Location: Congress Ave" in formatted


def test_google_docs_helpers():
    doc = {
        "title": "Trip Ideas",
        "body": {
            "content": [
                {"startIndex": 0, "endIndex": 1},
                {
                    "startIndex": 1,
                    "endIndex": 15,
                    "paragraph": {
                        "elements": [{"textRun": {"content": "Weekend plan\n"}}]
                    },
                },
            ]
        },
    }
    assert extract_doc_text(doc) == "Weekend plan"
    assert get_doc_append_index(doc) == 14
    assert get_doc_append_index({"body": {"content": []}}) == 1
    assert escape_drive_query("Alex's \\ notes") == "Alex\\'s \\\\ notes"


def test_gemini_agent_helpers():
    bookmark = format_deep_research_bookmark(
        interaction_id="int_abc123",
        topic="Austin commercial real estate",
        save_gmail_draft=True,
        started_at="2026-12-05 09:00 AM MST",
    )
    parsed = parse_deep_research_bookmark(bookmark)
    assert parsed == {
        "interaction_id": "int_abc123",
        "save_gmail_draft": True,
        "topic": "Austin commercial real estate",
    }
    assert parse_deep_research_bookmark("Final completed report text") is None

    assert extract_interaction_text(SimpleNamespace(output_text="Final Report")) == "Final Report"
    fallback = SimpleNamespace(
        output_text=None,
        steps=[SimpleNamespace(text="Fallback step text")],
    )
    assert extract_interaction_text(fallback) == "Fallback step text"

    html_out = plain_text_to_simple_html("Heading & Co\nLine 2\n\nParagraph 2")
    assert html_out == "Heading &amp; Co<br>Line 2<br><br>Paragraph 2"


async def test_realtime_vad_and_thinking_config():
    cfg = _build_realtime_input_config(_sample_settings(gemini_vad_start_sensitivity="LOW"))
    assert cfg is not None
    aad = cfg.automatic_activity_detection
    assert aad is not None
    assert aad.start_of_speech_sensitivity.name == "START_SENSITIVITY_LOW"
    assert aad.silence_duration_ms == 700
    assert _build_realtime_input_config(_sample_settings(gemini_vad_start_sensitivity="DEFAULT")) is None

    tc_live1 = _build_thinking_config("gemini-live-1", _sample_settings(gemini_thinking_level="LOW"))
    assert tc_live1 is not None and tc_live1.thinking_level.name == "LOW"
    tc_override = _build_thinking_config(
        "gemini-live-1",
        _sample_settings(gemini_thinking_level="LOW"),
        level_override="MINIMAL",
    )
    assert tc_override is not None and tc_override.thinking_level.name == "MINIMAL"
    # gemini-3.8-live rejects thinking_level on Gemini Developer API
    assert _build_thinking_config("gemini-3.8-live", _sample_settings()) is None

    player = _build_ack_player(_sample_settings(thinking_sound_volume=0.65))
    assert player is not None
    for category in ("places", "search", "calendar", "email", "draft", "docs", "research"):
        clip = player.clip_path(category)
        assert clip is not None and clip.exists(), f"Missing ack clip for {category}"
    await player._player._audio_mixer.aclose()
    await player._player._audio_source.aclose()
    assert _build_ack_player(_sample_settings(thinking_sound_volume=0.0)) is None


def test_agent_registers_all_expected_tools():
    base_custom_tools = {
        "find_places",
        "list_calendar_events",
        "create_calendar_event",
        "update_calendar_event",
        "list_recent_emails",
        "read_email",
        "send_email_to_self",
        "create_email_draft",
        "create_google_doc",
        "append_to_google_doc",
        "find_google_docs",
        "read_google_doc",
        "start_deep_research",
        "check_deep_research",
        "draft_deep_analysis",
        "schedule_outbound_call",
        "list_scheduled_calls",
        "cancel_scheduled_call",
        "end_voice_ai_assistant_call",
    }

    settings = _sample_settings(gemini_native_search=True)
    instructions = build_system_instructions(use_native_search=True)
    assistant = VoicePersonalAssistant(instructions=instructions, settings=settings)

    native_search_tools = [
        t for t in assistant.tools if isinstance(t, google.tools.GoogleSearch)
    ]
    assert len(native_search_tools) == 1
    tool_names = {t.info.name for t in assistant.tools if hasattr(t, "info")}
    assert tool_names == base_custom_tools

    fallback_settings = _sample_settings(gemini_native_search=False)
    fallback_assistant = VoicePersonalAssistant(
        instructions=build_system_instructions(use_native_search=False),
        settings=fallback_settings,
    )
    assert not any(
        isinstance(t, google.tools.GoogleSearch) for t in fallback_assistant.tools
    )
    fallback_names = {
        t.info.name for t in fallback_assistant.tools if hasattr(t, "info")
    }
    assert fallback_names == (base_custom_tools | {"web_search"})


def test_outbound_dtmf_and_metadata_helpers():
    assert parse_dtmf_sequence("1, 204*#") == [
        (1, "1"),
        (2, "2"),
        (0, "0"),
        (4, "4"),
        (10, "*"),
        (11, "#"),
    ]
    assert parse_dtmf_sequence("abc") == []

    assert parse_job_metadata(None) == {}
    assert parse_job_metadata("not-json") == {}
    assert parse_job_metadata('{"mode": "outbound", "task_id": "t1"}') == {
        "mode": "outbound",
        "task_id": "t1",
    }


def test_outbound_payload_prompt_and_outcome_email():
    settings = _sample_settings(
        agent_name="voice-ai-personal-assistant",
        user_full_name="Alex Rivera",
        user_callback_phone="+15555550100",
        user_vehicle_info="2024 Honda CR-V",
    )
    payload = build_outbound_task_payload(
        settings=settings,
        target_name="Metro Auto Service",
        target_phone="(555) 555-0199",
        call_at_iso="2026-12-10T07:30:00",
        objective="Schedule an oil change and tire rotation",
        constraints="Only Tuesday or Wednesday before 10 AM",
        task_id="call_test123",
    )
    assert payload["mode"] == "outbound"
    assert payload["task_id"] == "call_test123"
    assert payload["target_phone_e164"] == "+15555550199"
    assert payload["call_at_iso"].endswith("-07:00")
    assert payload["user_details"]["vehicle"] == "2024 Honda CR-V"
    assert "+15555550100" in payload["fallback_instructions"]

    fixed = datetime(2026, 12, 10, 14, 30, tzinfo=ZoneInfo("UTC"))  # 7:30 AM MST
    outbound_prompt = build_outbound_instructions(payload, settings, now=fixed)
    assert "Metro Auto Service" in outbound_prompt
    assert "AI assistant calling on behalf of Alex Rivera" in outbound_prompt
    assert "Only Tuesday or Wednesday before 10 AM" in outbound_prompt
    assert "2024 Honda CR-V" in outbound_prompt
    assert "send_dtmf" in outbound_prompt
    assert "complete_call" in outbound_prompt

    subject, html_body = build_outcome_email_html(
        task_data=payload,
        status="confirmed",
        summary="Booked for Tuesday Dec 15 at 8:30 AM.\nConfirmation #A123 & loaner reserved.",
        timezone_name="America/Phoenix",
        now=fixed,
    )
    assert subject == "Outbound Call Update (confirmed): Metro Auto Service"
    assert "Confirmation #A123 &amp; loaner reserved." in html_body
    assert "<br>" in html_body

    fake_ctx = SimpleNamespace(room=SimpleNamespace(name="outbound-call_test123"))
    outbound_agent = OutboundBookingAgent(
        instructions=outbound_prompt,
        tools=make_outbound_call_tools(ctx=fake_ctx, settings=settings, task_data=payload),
    )
    assert {t.info.name for t in outbound_agent.tools} == {"send_dtmf", "complete_call"}

    # Relative delay_minutes uses live clock instead of stale prompt clock
    delayed = build_outbound_task_payload(
        settings=settings,
        target_name="Test Shop",
        target_phone="555-555-0100",
        objective="Test delay",
        delay_minutes=2,
        now=fixed,
    )
    assert delayed["call_at_iso"] == "2026-12-10T07:32:00-07:00"

    immediate = build_outbound_task_payload(
        settings=settings,
        target_name="Test Shop",
        target_phone="555-555-0100",
        objective="Test immediate",
        call_now=True,
        now=fixed,
    )
    assert immediate["call_at_iso"] == "2026-12-10T07:30:00-07:00"


def test_format_session_transcript_extracts_messages_and_hitl_outputs():
    ctx = ChatContext(
        [
            ChatMessage(role="system", content=["Internal instructions"]),
            ChatMessage(role="user", content=["Hi, thanks for calling Metro Auto."]),
            ChatMessage(role="assistant", content=["Hi, I'm calling to book an oil change."]),
            FunctionCallOutput(
                call_id="c1",
                name="ask_owner_via_telegram",
                output="Jordan answered YES.",
                is_error=False,
            ),
            FunctionCallOutput(
                call_id="c2",
                name="send_dtmf",
                output="Sent touch-tone digits: 1.",
                is_error=False,
            ),
            ChatMessage(role="user", content=["Great, Tuesday at 9 AM is confirmed."]),
        ]
    )

    transcript = format_session_transcript(ctx, target_name="Metro Auto")
    assert "Internal instructions" not in transcript
    assert "Sent touch-tone digits" not in transcript
    assert "Metro Auto: Hi, thanks for calling Metro Auto." in transcript
    assert "Assistant: Hi, I'm calling to book an oil change." in transcript
    assert "[Owner check-in]: Jordan answered YES." in transcript
    assert "Metro Auto: Great, Tuesday at 9 AM is confirmed." in transcript


async def test_summarize_outbound_transcript_parses_json_and_falls_back(monkeypatch):
    from voice_assistant.tools import outbound_tools

    settings = _sample_settings()
    task_data = {
        "target_name": "Metro Auto",
        "objective": "Schedule an oil change",
    }

    empty_status, empty_summary = await summarize_outbound_transcript(
        "   ", task_data=task_data, settings=settings
    )
    assert empty_status == "ended_early"
    assert "Metro Auto" in empty_summary

    no_key_status, no_key_summary = await summarize_outbound_transcript(
        "Assistant: Hello\nMetro Auto: Tuesday at 9 AM works.",
        task_data=task_data,
        settings=_sample_settings(google_api_key=""),
    )
    assert no_key_status == "completed"
    assert "Tuesday at 9 AM works." in no_key_summary

    async def _fake_generate_content(**kwargs):
        return SimpleNamespace(
            text='```json\n{"status": "confirmed", "summary": "Booked for Tuesday at 9 AM."}\n```'
        )

    class _FakeClient:
        def __init__(self, api_key: str):
            self.aio = SimpleNamespace(
                models=SimpleNamespace(generate_content=_fake_generate_content)
            )

    monkeypatch.setattr(outbound_tools.genai, "Client", _FakeClient)
    status, summary = await summarize_outbound_transcript(
        "Metro Auto: Booked for Tuesday at 9 AM.",
        task_data=task_data,
        settings=settings,
    )
    assert status == "confirmed"
    assert summary == "Booked for Tuesday at 9 AM."

    async def _boom(**kwargs):
        raise RuntimeError("API error")

    class _FailingClient:
        def __init__(self, api_key: str):
            self.aio = SimpleNamespace(
                models=SimpleNamespace(generate_content=_boom)
            )

    monkeypatch.setattr(outbound_tools.genai, "Client", _FailingClient)
    fb_status, fb_summary = await summarize_outbound_transcript(
        "Metro Auto: Call back later.",
        task_data=task_data,
        settings=settings,
    )
    assert fb_status == "completed"
    assert "Call back later." in fb_summary


async def test_outbound_outcome_reporter_deduplicates_and_runs_shutdown_fallback(monkeypatch):
    import asyncio
    from voice_assistant.tools import outbound_tools

    settings = _sample_settings(user_full_name="Jordan Meyerowitz")
    task_data = {
        "task_id": "call_abc",
        "target_name": "Metro Auto",
        "target_phone_e164": "+15555550199",
        "objective": "Book oil change",
    }

    sent_emails: list[tuple[str, str]] = []
    sent_telegrams: list[tuple[str, str, str]] = []

    def _fake_email(s, subject, html_body):
        sent_emails.append((subject, html_body))
        return "Email sent"

    async def _fake_tg(s, *, target_name, status, summary):
        sent_telegrams.append((target_name, status, summary))
        return True

    async def _fake_summarize(transcript, *, task_data, settings):
        return ("confirmed", "Confirmed for Tuesday at 9 AM via fallback.")

    monkeypatch.setattr(outbound_tools, "_send_email_to_self_sync", _fake_email)
    monkeypatch.setattr(outbound_tools, "notify_owner_of_outcome", _fake_tg)
    monkeypatch.setattr(outbound_tools, "summarize_outbound_transcript", _fake_summarize)

    # 1. complete_call runs first -> shutdown fallback must NOT send a duplicate
    reporter1 = OutboundOutcomeReporter(settings=settings, task_data=task_data)
    res = await reporter1.report(status="confirmed", summary="Booked Tuesday 9 AM.")
    assert res == "Summary emailed."
    await reporter1.report_from_history(ChatContext([]))
    assert len(sent_emails) == 1
    assert len(sent_telegrams) == 1

    # 2. Callee hangs up before complete_call -> shutdown fallback sends both email & Telegram
    sent_emails.clear()
    sent_telegrams.clear()
    reporter2 = OutboundOutcomeReporter(settings=settings, task_data=task_data)
    history = ChatContext(
        [ChatMessage(role="user", content=["Tuesday at 9 AM is confirmed."])]
    )
    fb_res = await reporter2.report_from_history(history)
    assert fb_res == "Summary emailed."
    assert len(sent_emails) == 1
    assert "Confirmed for Tuesday at 9 AM via fallback." in sent_emails[0][1]
    assert sent_telegrams == [
        ("Metro Auto", "confirmed", "Confirmed for Tuesday at 9 AM via fallback.")
    ]

    # 3. Caller cancelled mid-flight -> delivery still completes once
    import threading

    sent_emails.clear()
    sent_telegrams.clear()
    loop = asyncio.get_running_loop()
    in_flight = asyncio.Event()
    release = threading.Event()

    def _slow_email(s, subject, html_body):
        loop.call_soon_threadsafe(in_flight.set)
        release.wait(timeout=5.0)
        sent_emails.append((subject, html_body))
        return "Email sent"

    monkeypatch.setattr(outbound_tools, "_send_email_to_self_sync", _slow_email)
    reporter3 = OutboundOutcomeReporter(settings=settings, task_data=task_data)
    caller_task = asyncio.create_task(
        reporter3.report(status="confirmed", summary="In-flight summary")
    )
    await in_flight.wait()
    caller_task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await caller_task
    release.set()
    await reporter3.report_from_history(history)
    assert len(sent_emails) == 1
    assert len(sent_telegrams) == 1
