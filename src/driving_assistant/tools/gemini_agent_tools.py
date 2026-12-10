"""Gemini Deep Research and flagship Gemini 4 heavy writing/analysis tools."""

from __future__ import annotations

import asyncio
import html
import logging
import re
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

from google import genai
from google.genai import types
from livekit.agents import function_tool

from driving_assistant.audio_acks import ToolAckPlayer, maybe_track_tool
from driving_assistant.config import Settings
from driving_assistant.tools.docs_tools import (
    escape_drive_query,
    extract_doc_text,
    replace_google_doc_content_sync,
)
from driving_assistant.tools.email_tools import _create_draft_sync
from driving_assistant.tools.google_auth import build_docs_service, build_drive_service

logger = logging.getLogger(__name__)

DEEP_RESEARCH_PREFIX = "Deep Research: "
_INTERACTION_ID_RE = re.compile(r"^Interaction ID:\s*(\S+)\s*$", re.MULTILINE)
_SAVE_DRAFT_RE = re.compile(r"^Save Gmail Draft:\s*(yes|no)\s*$", re.MULTILINE | re.IGNORECASE)
_TOPIC_RE = re.compile(r"^Topic:\s*(.+)$", re.MULTILINE)

# Track active in-call pollers so they aren't garbage-collected while the call runs
_ACTIVE_POLL_TASKS: set[asyncio.Task[Any]] = set()


def plain_text_to_simple_html(text: str) -> str:
    """Convert plain/markdown text into clean HTML paragraphs with <br> line breaks."""
    escaped = html.escape(text.strip())
    escaped = escaped.replace("\r\n", "\n")
    return escaped.replace("\n\n", "<br><br>").replace("\n", "<br>")


def format_deep_research_bookmark(
    *,
    interaction_id: str,
    topic: str,
    save_gmail_draft: bool,
    started_at: str,
) -> str:
    """Build the durable placeholder body written to Google Docs while Deep Research runs."""
    return (
        "Status: IN_PROGRESS\n"
        f"Interaction ID: {interaction_id}\n"
        f"Save Gmail Draft: {'yes' if save_gmail_draft else 'no'}\n"
        f"Started: {started_at}\n"
        f"Topic: {topic}\n\n"
        "Gemini Deep Research is currently running on Google's servers. "
        "Ask your driving assistant to check deep research status in a few minutes "
        "to populate this document with the finished report."
    )


def parse_deep_research_bookmark(doc_text: str) -> dict[str, Any] | None:
    """Parse an in-progress Deep Research bookmark from a Google Doc's plain text."""
    if "Status: IN_PROGRESS" not in doc_text:
        return None
    id_match = _INTERACTION_ID_RE.search(doc_text)
    if not id_match:
        return None
    draft_match = _SAVE_DRAFT_RE.search(doc_text)
    topic_match = _TOPIC_RE.search(doc_text)
    return {
        "interaction_id": id_match.group(1).strip(),
        "save_gmail_draft": bool(draft_match and draft_match.group(1).lower() == "yes"),
        "topic": topic_match.group(1).strip() if topic_match else "",
    }


def extract_interaction_text(interaction: Any) -> str:
    """Extract the final report text from a completed Gemini Interactions API response."""
    direct = getattr(interaction, "output_text", None)
    if isinstance(direct, str) and direct.strip():
        return direct.strip()

    steps = getattr(interaction, "steps", None) or []
    parts: list[str] = []
    for step in reversed(steps):
        # ModelOutputStep carries text in content/outputs/text depending on SDK revision
        for attr in ("text", "output_text"):
            val = getattr(step, attr, None)
            if isinstance(val, str) and val.strip():
                parts.append(val.strip())
                break
        if parts:
            break
        content = getattr(step, "content", None)
        if isinstance(content, str) and content.strip():
            parts.append(content.strip())
            break
        if isinstance(content, list):
            chunk_texts = [
                getattr(item, "text", "")
                for item in content
                if isinstance(getattr(item, "text", None), str)
            ]
            joined = "\n".join(t.strip() for t in chunk_texts if t.strip())
            if joined:
                parts.append(joined)
                break
    return "\n\n".join(parts).strip()


def _create_placeholder_doc_sync(
    settings: Settings, doc_title: str, bookmark_body: str
) -> str:
    docs = build_docs_service(settings)
    created = docs.documents().create(body={"title": doc_title}).execute()
    doc_id = created.get("documentId", "")
    if doc_id:
        docs.documents().batchUpdate(
            documentId=doc_id,
            body={
                "requests": [
                    {
                        "insertText": {
                            "location": {"index": 1},
                            "text": bookmark_body + "\n",
                        }
                    }
                ]
            },
        ).execute()
    return doc_id


def _find_in_progress_research_docs_sync(
    settings: Settings, query: str = "", max_docs: int = 5
) -> list[dict[str, Any]]:
    drive = build_drive_service(settings)
    docs = build_docs_service(settings)

    clauses = [
        "mimeType = 'application/vnd.google-apps.document'",
        "trashed = false",
        f"name contains '{escape_drive_query(DEEP_RESEARCH_PREFIX.strip())}'",
    ]
    cleaned = query.strip()
    if cleaned:
        clauses.append(f"name contains '{escape_drive_query(cleaned)}'")

    resp = (
        drive.files()
        .list(
            q=" and ".join(clauses),
            pageSize=max(1, min(max_docs, 10)),
            orderBy="modifiedTime desc",
            fields="files(id, name, modifiedTime)",
        )
        .execute()
    )
    results: list[dict[str, Any]] = []
    for item in resp.get("files") or []:
        doc_id = item.get("id", "")
        if not doc_id:
            continue
        doc = docs.documents().get(documentId=doc_id).execute()
        text = extract_doc_text(doc)
        bookmark = parse_deep_research_bookmark(text)
        if bookmark:
            results.append(
                {
                    "document_id": doc_id,
                    "title": doc.get("title") or item.get("name") or doc_id,
                    **bookmark,
                }
            )
    return results


async def _summarize_for_voice(text: str, settings: Settings) -> str:
    """Create a brief 2-sentence spoken summary of a long document or report."""
    excerpt = text[:12000]
    try:
        client = genai.Client(api_key=settings.google_api_key)
        resp = await client.aio.models.generate_content(
            model=settings.gemini_search_model,
            contents=(
                "Summarize the key takeaway of this document in two short, plain spoken "
                "sentences suitable while driving. No markdown, lists, or URLs.\n\n"
                + excerpt
            ),
            config=types.GenerateContentConfig(temperature=0.2),
        )
        summary = (resp.text or "").strip()
        if summary:
            return summary
    except Exception:
        logger.warning("Spoken summary fallback used", exc_info=True)
    first_para = text.split("\n\n", 1)[0].replace("\n", " ").strip()
    return first_para[:280]


async def _finalize_research_into_doc(
    *,
    settings: Settings,
    document_id: str,
    title: str,
    report_text: str,
    save_gmail_draft: bool,
) -> None:
    """Write a completed Deep Research report into its Google Doc (and optional Gmail draft)."""
    await asyncio.to_thread(
        replace_google_doc_content_sync, settings, document_id, report_text
    )
    if save_gmail_draft:
        html_body = plain_text_to_simple_html(report_text)
        await asyncio.to_thread(
            _create_draft_sync, settings, title, html_body, None, None
        )


async def _poll_deep_research_in_background(
    *,
    settings: Settings,
    interaction_id: str,
    document_id: str,
    title: str,
    save_gmail_draft: bool,
) -> None:
    """Poll while the current call stays open so completed reports populate automatically."""
    client = genai.Client(api_key=settings.google_api_key)
    # Poll up to 15 minutes (45 * 20s) while the call process remains alive
    for _ in range(45):
        await asyncio.sleep(20)
        try:
            interaction = await client.aio.interactions.get(
                id=interaction_id, api_version="v1beta"
            )
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.warning("Background poll error for interaction=%s", interaction_id, exc_info=True)
            continue

        status = str(getattr(interaction, "status", "")).lower()
        if status == "completed":
            report = extract_interaction_text(interaction) or "(Deep Research returned empty output.)"
            await _finalize_research_into_doc(
                settings=settings,
                document_id=document_id,
                title=title,
                report_text=report,
                save_gmail_draft=save_gmail_draft,
            )
            logger.info(
                "Populated Deep Research report into Google Doc id=%s (interaction=%s)",
                document_id,
                interaction_id,
            )
            return
        if status in {"failed", "cancelled", "budget_exceeded"}:
            errors = getattr(interaction, "errors", None) or []
            err_msg = f"Status: {status.upper()}\nInteraction ID: {interaction_id}\nErrors: {errors}"
            await asyncio.to_thread(
                replace_google_doc_content_sync, settings, document_id, err_msg
            )
            return


def make_gemini_agent_tools(
    settings: Settings, ack_player: ToolAckPlayer | None = None
) -> list[Any]:
    """Create LiveKit tools for Gemini Deep Research and flagship Gemini 4 writing/analysis."""

    @function_tool(
        name="start_deep_research",
        description=(
            "Start a Gemini Deep Research background investigation on Google's servers "
            "(deep-research-preview-04-2026) and create a Google Doc placeholder that will "
            "hold the full cited report. Use for in-depth research topics that take several minutes. "
            "Survives hanging up the call; check_deep_research can fetch and save results later."
        ),
    )
    async def start_deep_research(
        topic: str,
        title: str = "",
        save_to_gmail_draft: bool = False,
    ) -> str:
        """Kick off a background Gemini Deep Research report.

        Args:
            topic: Detailed research question or topic to investigate.
            title: Short title for the Google Doc (without 'Deep Research:' prefix).
            save_to_gmail_draft: If true, also save the completed report as a Gmail draft to the owner.
        """
        async with maybe_track_tool(ack_player, "research", "start_deep_research"):
            if not settings.google_api_key:
                return "Failed to start deep research because GOOGLE_API_KEY is not configured."

            cleaned_topic = topic.strip()
            if not cleaned_topic:
                return "Failed to start deep research because no topic was provided."

            short_title = title.strip() or cleaned_topic[:60].rstrip(" .?!")
            doc_title = (
                short_title
                if short_title.lower().startswith(DEEP_RESEARCH_PREFIX.lower())
                else f"{DEEP_RESEARCH_PREFIX}{short_title}"
            )

            tz = ZoneInfo(settings.timezone)
            started_at = datetime.now(tz).strftime("%Y-%m-%d %I:%M %p %Z")

            try:
                client = genai.Client(api_key=settings.google_api_key)
                interaction = await client.aio.interactions.create(
                    agent=settings.gemini_deep_research_agent,
                    input=cleaned_topic,
                    background=True,
                    agent_config={
                        "type": "deep-research",
                        "thinking_summaries": "auto",
                        "collaborative_planning": False,
                    },
                    api_version="v1beta",
                )
                interaction_id = getattr(interaction, "id", None) or ""
                if not interaction_id:
                    return "Deep research did not return an interaction ID."

                bookmark = format_deep_research_bookmark(
                    interaction_id=interaction_id,
                    topic=cleaned_topic,
                    save_gmail_draft=save_to_gmail_draft,
                    started_at=started_at,
                )
                doc_id = await asyncio.to_thread(
                    _create_placeholder_doc_sync, settings, doc_title, bookmark
                )

                task = asyncio.create_task(
                    _poll_deep_research_in_background(
                        settings=settings,
                        interaction_id=interaction_id,
                        document_id=doc_id,
                        title=doc_title,
                        save_gmail_draft=save_to_gmail_draft,
                    )
                )
                _ACTIVE_POLL_TASKS.add(task)
                task.add_done_callback(_ACTIVE_POLL_TASKS.discard)

                return (
                    f"Deep research started on Google's servers. "
                    f"Placeholder Google Doc created with title '{doc_title}' (Document ID: {doc_id}, "
                    f"Interaction ID: {interaction_id}). It usually takes a few minutes. "
                    "If you hang up before it finishes, ask me on your next call to check deep research "
                    "and I will save the completed report into that Google Doc."
                )
            except Exception as exc:
                logger.exception("start_deep_research failed")
                return f"Failed to start deep research: {exc}"

    @function_tool(
        name="check_deep_research",
        description=(
            "Check status of any in-progress Gemini Deep Research tasks bookmarked in Google Docs. "
            "If completed on Google's servers, automatically writes the full cited report into the "
            "Google Doc (and Gmail draft if requested) and returns a brief spoken summary."
        ),
    )
    async def check_deep_research(query: str = "") -> str:
        """Check and finalize in-progress Deep Research reports.

        Args:
            query: Optional keyword from the research doc title to check a specific report.
        """
        async with maybe_track_tool(ack_player, "research", "check_deep_research"):
            if not settings.google_api_key:
                return "Failed to check deep research because GOOGLE_API_KEY is not configured."

            try:
                pending = await asyncio.to_thread(
                    _find_in_progress_research_docs_sync, settings, query, 5
                )
            except Exception as exc:
                logger.exception("check_deep_research Drive lookup failed")
                return f"Failed to look up deep research documents: {exc}"

            if not pending:
                return (
                    "No in-progress deep research docs were found. Any finished reports may "
                    "already be saved in your Google Docs."
                )

            client = genai.Client(api_key=settings.google_api_key)
            updates: list[str] = []

            for item in pending[:3]:
                interaction_id = item["interaction_id"]
                doc_id = item["document_id"]
                title = item["title"]
                save_draft = item["save_gmail_draft"]

                try:
                    interaction = await client.aio.interactions.get(
                        id=interaction_id, api_version="v1beta"
                    )
                except Exception as exc:
                    updates.append(f"'{title}': could not check status ({exc}).")
                    continue

                status = str(getattr(interaction, "status", "")).lower()
                if status == "completed":
                    report = extract_interaction_text(interaction) or "(Deep Research returned empty output.)"
                    await _finalize_research_into_doc(
                        settings=settings,
                        document_id=doc_id,
                        title=title,
                        report_text=report,
                        save_gmail_draft=save_draft,
                    )
                    summary = await _summarize_for_voice(report, settings)
                    saved_where = (
                        "Google Doc and Gmail draft" if save_draft else "Google Doc"
                    )
                    updates.append(
                        f"Completed '{title}' and saved the full report to your {saved_where}. "
                        f"Key takeaway: {summary}"
                    )
                elif status in {"in_progress", "queued"}:
                    updates.append(f"'{title}' is still running on Google's servers.")
                else:
                    errors = getattr(interaction, "errors", None) or []
                    err_body = f"Status: {status.upper()}\nInteraction ID: {interaction_id}\nErrors: {errors}"
                    await asyncio.to_thread(
                        replace_google_doc_content_sync, settings, doc_id, err_body
                    )
                    updates.append(f"'{title}' ended with status {status}.")

            return "\n".join(updates)

    @function_tool(
        name="draft_deep_analysis",
        description=(
            "Delegate heavy writing, memos, PRDs, strategy briefs, or deep analysis to the "
            "flagship Gemini 4 model (gemini-4-hydrogen / gemini-4-neon), save the complete "
            "document straight to a Google Doc and/or Gmail draft, and return a brief spoken summary."
        ),
    )
    async def draft_deep_analysis(
        title: str,
        prompt: str,
        destination: str = "doc",
        use_web_search: bool = True,
    ) -> str:
        """Generate a thorough memo, spec, or analysis with Gemini 4 and save it.

        Args:
            title: Title for the Google Doc and/or Gmail draft subject.
            prompt: Full instructions describing what to analyze, plan, or write.
            destination: Where to save: 'doc' (Google Doc, default), 'draft' (Gmail draft), or 'both'.
            use_web_search: Whether to ground the analysis with live Google Search (default true).
        """
        async with maybe_track_tool(ack_player, "research", "draft_deep_analysis"):
            if not settings.google_api_key:
                return "Failed to run deep analysis because GOOGLE_API_KEY is not configured."

            cleaned_title = title.strip()
            cleaned_prompt = prompt.strip()
            if not cleaned_title or not cleaned_prompt:
                return "Both a title and a prompt are required for deep analysis."

            dest = destination.strip().lower()
            if dest not in {"doc", "draft", "both"}:
                dest = "doc"

            tz = ZoneInfo(settings.timezone)
            now_str = datetime.now(tz).strftime("%A, %B %d, %Y at %I:%M %p %Z")

            full_prompt = (
                f"Current date and time in Arizona: {now_str}.\n"
                f"Document title: {cleaned_title}\n\n"
                "Write a clear, thorough, executive-ready document using clean plain text "
                "section headings and concise paragraphs (avoid noisy raw markdown symbols "
                "like ### or ** so it reads cleanly inside Google Docs and Gmail).\n\n"
                f"Request:\n{cleaned_prompt}"
            )

            config_kwargs: dict[str, Any] = {"temperature": 0.4}
            if use_web_search:
                config_kwargs["tools"] = [types.Tool(google_search=types.GoogleSearch())]

            try:
                client = genai.Client(api_key=settings.google_api_key)
                response = await client.aio.models.generate_content(
                    model=settings.gemini_analysis_model,
                    contents=full_prompt,
                    config=types.GenerateContentConfig(**config_kwargs),
                )
                output = (response.text or "").strip()
                if not output:
                    return "Gemini 4 returned an empty response."

                saved_targets: list[str] = []
                if dest in {"doc", "both"}:
                    doc_id = await asyncio.to_thread(
                        _create_placeholder_doc_sync, settings, cleaned_title, output
                    )
                    saved_targets.append(f"Google Doc '{cleaned_title}' (ID: {doc_id})")
                if dest in {"draft", "both"}:
                    html_body = plain_text_to_simple_html(output)
                    await asyncio.to_thread(
                        _create_draft_sync, settings, cleaned_title, html_body, None, None
                    )
                    saved_targets.append(
                        f"Gmail draft to {settings.owner_email} with subject '{cleaned_title}'"
                    )

                summary = await _summarize_for_voice(output, settings)
                return (
                    f"Saved ({settings.gemini_analysis_model}) to {' and '.join(saved_targets)}. "
                    f"Summary: {summary}"
                )
            except Exception as exc:
                logger.exception("draft_deep_analysis failed")
                return f"Failed to run deep analysis: {exc}"

    return [start_deep_research, check_deep_research, draft_deep_analysis]
