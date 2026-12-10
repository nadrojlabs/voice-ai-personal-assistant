"""Google Docs tools for creating, appending to, finding, and reading documents."""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from livekit.agents import function_tool

from driving_assistant.audio_acks import ToolAckPlayer, maybe_track_tool
from driving_assistant.config import Settings
from driving_assistant.tools.google_auth import build_docs_service, build_drive_service

logger = logging.getLogger(__name__)

MAX_DOC_CHARS = 3500


def extract_doc_text(document: dict[str, Any]) -> str:
    """Extract readable plain text from a Google Docs v1 document payload."""
    body = document.get("body") or {}
    content = body.get("content") or []
    chunks: list[str] = []

    def _walk_elements(elements: list[dict[str, Any]]) -> None:
        for element in elements:
            paragraph = element.get("paragraph")
            if paragraph:
                for p_elem in paragraph.get("elements") or []:
                    text_run = p_elem.get("textRun")
                    if text_run and text_run.get("content"):
                        chunks.append(text_run["content"])
                continue

            table = element.get("table")
            if table:
                for row in table.get("tableRows") or []:
                    for cell in row.get("tableCells") or []:
                        _walk_elements(cell.get("content") or [])

    _walk_elements(content)
    return "".join(chunks).strip()


def get_doc_append_index(document: dict[str, Any]) -> int:
    """Return the valid insertion index right before the document's final newline."""
    body = document.get("body") or {}
    content = body.get("content") or []
    if not content:
        return 1
    end_index = int(content[-1].get("endIndex", 1))
    return max(1, end_index - 1)


def escape_drive_query(value: str) -> str:
    """Escape backslashes and single quotes for Google Drive query strings."""
    return value.replace("\\", "\\\\").replace("'", "\\'")


def _create_google_doc_sync(settings: Settings, title: str, content: str) -> str:
    cleaned_title = title.strip()
    if not cleaned_title:
        return "Failed to create Google Doc: a document title is required."

    docs = build_docs_service(settings)
    created = docs.documents().create(body={"title": cleaned_title}).execute()
    doc_id = created.get("documentId", "")

    cleaned_content = content.strip()
    if cleaned_content and doc_id:
        docs.documents().batchUpdate(
            documentId=doc_id,
            body={
                "requests": [
                    {
                        "insertText": {
                            "location": {"index": 1},
                            "text": cleaned_content + "\n",
                        }
                    }
                ]
            },
        ).execute()

    url = f"https://docs.google.com/document/d/{doc_id}/edit"
    return f"Google Doc created. Title: {cleaned_title} | Document ID: {doc_id} | URL: {url}"


def _append_to_google_doc_sync(settings: Settings, document_id: str, content: str) -> str:
    cleaned_id = document_id.strip()
    cleaned_content = content.strip()
    if not cleaned_id or not cleaned_content:
        return "Failed to update Google Doc: both document_id and content are required."

    docs = build_docs_service(settings)
    doc = docs.documents().get(documentId=cleaned_id).execute()
    title = doc.get("title") or cleaned_id
    insert_index = get_doc_append_index(doc)
    prefix = "\n" if insert_index > 1 else ""

    docs.documents().batchUpdate(
        documentId=cleaned_id,
        body={
            "requests": [
                {
                    "insertText": {
                        "location": {"index": insert_index},
                        "text": f"{prefix}{cleaned_content}\n",
                    }
                }
            ]
        },
    ).execute()
    return f"Google Doc updated. Title: {title} | Document ID: {cleaned_id}"


def replace_google_doc_content_sync(
    settings: Settings, document_id: str, new_content: str
) -> str:
    """Replace the full body text of an existing Google Doc."""
    cleaned_id = document_id.strip()
    docs = build_docs_service(settings)
    doc = docs.documents().get(documentId=cleaned_id).execute()
    title = doc.get("title") or cleaned_id
    end_index = get_doc_append_index(doc)

    requests: list[dict[str, Any]] = []
    if end_index > 1:
        requests.append(
            {
                "deleteContentRange": {
                    "range": {"startIndex": 1, "endIndex": end_index}
                }
            }
        )
    requests.append(
        {
            "insertText": {
                "location": {"index": 1},
                "text": new_content.strip() + "\n",
            }
        }
    )

    docs.documents().batchUpdate(
        documentId=cleaned_id,
        body={"requests": requests},
    ).execute()
    return title


def _find_google_docs_sync(settings: Settings, query: str, max_results: int) -> str:
    drive = build_drive_service(settings)
    limit = max(1, min(max_results, 10))
    clauses = [
        "mimeType = 'application/vnd.google-apps.document'",
        "trashed = false",
    ]
    cleaned_query = query.strip()
    if cleaned_query:
        escaped = escape_drive_query(cleaned_query)
        clauses.append(f"name contains '{escaped}'")

    resp = (
        drive.files()
        .list(
            q=" and ".join(clauses),
            pageSize=limit,
            orderBy="modifiedTime desc",
            fields="files(id, name, modifiedTime, webViewLink)",
        )
        .execute()
    )
    files = resp.get("files") or []
    if not files:
        return "No matching Google Docs found."

    lines = [f"Found {len(files)} Google Doc(s):"]
    for idx, f in enumerate(files, start=1):
        lines.append(
            f"{idx}. Title: {f.get('name', '(Untitled)')} | Document ID: {f.get('id', '')} | "
            f"Modified: {f.get('modifiedTime', '')}"
        )
    return "\n".join(lines)


def _read_google_doc_sync(settings: Settings, document_id: str) -> str:
    cleaned_id = document_id.strip()
    if not cleaned_id:
        return "Failed to read Google Doc: document_id is required."

    docs = build_docs_service(settings)
    doc = docs.documents().get(documentId=cleaned_id).execute()
    title = doc.get("title") or "(Untitled)"
    text = extract_doc_text(doc)
    if not text:
        return f"Title: {title}\nDocument ID: {cleaned_id}\nContent: (empty document)"
    if len(text) > MAX_DOC_CHARS:
        text = text[:MAX_DOC_CHARS] + "... [truncated]"
    return f"Title: {title}\nDocument ID: {cleaned_id}\nContent:\n{text}"


def make_docs_tools(
    settings: Settings, ack_player: ToolAckPlayer | None = None
) -> list[Any]:
    """Create the LiveKit function tools for Google Docs."""

    @function_tool(
        name="create_google_doc",
        description=(
            "Create a new Google Doc in the user's Google Drive with a title and optional body text."
        ),
    )
    async def create_google_doc(title: str, content: str = "") -> str:
        """Create a new Google Doc.

        Args:
            title: Title for the new Google Doc.
            content: Optional initial body text to write into the document.
        """
        async with maybe_track_tool(ack_player, "docs", "create_google_doc"):
            try:
                return await asyncio.to_thread(
                    _create_google_doc_sync, settings, title, content
                )
            except Exception as exc:
                logger.exception("create_google_doc failed")
                return f"Failed to create Google Doc: {exc}"

    @function_tool(
        name="append_to_google_doc",
        description=(
            "Append text or notes to the end of an existing Google Doc using its document_id "
            "(from find_google_docs or create_google_doc)."
        ),
    )
    async def append_to_google_doc(document_id: str, content: str) -> str:
        """Append content to an existing Google Doc.

        Args:
            document_id: The Google Doc ID.
            content: Text to append to the end of the document.
        """
        async with maybe_track_tool(ack_player, "docs", "append_to_google_doc"):
            try:
                return await asyncio.to_thread(
                    _append_to_google_doc_sync, settings, document_id, content
                )
            except Exception as exc:
                logger.exception("append_to_google_doc failed")
                return f"Failed to update Google Doc: {exc}"

    @function_tool(
        name="find_google_docs",
        description=(
            "Search the user's Google Drive for Google Docs by title (or list recent docs if query is empty)."
        ),
    )
    async def find_google_docs(query: str = "", max_results: int = 5) -> str:
        """Find Google Docs by title.

        Args:
            query: Optional partial title to search for. Leave empty to list the most recently modified docs.
            max_results: Maximum number of docs to return (default 5).
        """
        async with maybe_track_tool(ack_player, "docs", "find_google_docs"):
            try:
                return await asyncio.to_thread(
                    _find_google_docs_sync, settings, query, max_results
                )
            except Exception as exc:
                logger.exception("find_google_docs failed")
                return f"Failed to search Google Docs: {exc}"

    @function_tool(
        name="read_google_doc",
        description="Read the text content of a Google Doc by its document_id.",
    )
    async def read_google_doc(document_id: str) -> str:
        """Read a Google Doc's contents.

        Args:
            document_id: The Google Doc ID returned by find_google_docs or create_google_doc.
        """
        async with maybe_track_tool(ack_player, "docs", "read_google_doc"):
            try:
                return await asyncio.to_thread(_read_google_doc_sync, settings, document_id)
            except Exception as exc:
                logger.exception("read_google_doc failed")
                return f"Failed to read Google Doc: {exc}"

    return [create_google_doc, append_to_google_doc, find_google_docs, read_google_doc]
