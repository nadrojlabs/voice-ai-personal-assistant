"""Generate short spoken acknowledgment WAV clips in the configured Gemini voice.

Run once (or whenever you switch GEMINI_VOICE) to regenerate the bundled WAV files
under src/driving_assistant/assets/acks/.
"""

from __future__ import annotations

import base64
from pathlib import Path

from google import genai

from driving_assistant.config import Settings

ACK_PHRASES: dict[str, str] = {
    "places": "One second, looking up places now.",
    "search": "Let me look that up for you.",
    "calendar": "Checking your calendar now.",
    "email": "Checking your email now.",
    "draft": "Saving that draft now.",
    "docs": "Working on that doc now.",
    "research": "On it, starting that now.",
}


def main() -> int:
    settings = Settings.from_env()
    if not settings.google_api_key:
        raise SystemExit("GOOGLE_API_KEY must be set in .env.local")

    out_dir = (
        Path(__file__).resolve().parents[1]
        / "src"
        / "driving_assistant"
        / "assets"
        / "acks"
    )
    out_dir.mkdir(parents=True, exist_ok=True)

    client = genai.Client(
        api_key=settings.google_api_key,
        http_options={"api_version": "v1beta"},
    )

    for name, phrase in ACK_PHRASES.items():
        interaction = client.interactions.create(
            model="gemini-3.8-flash-tts",
            input=[
                {
                    "type": "user_input",
                    "content": [
                        {
                            "type": "text",
                            "text": phrase,
                            "annotations": [
                                {
                                    "type": "speech_metadata",
                                    "style": "natural, concise, warm, conversational phone assistant",
                                }
                            ],
                        }
                    ],
                }
            ],
            response_format={"type": "audio"},
            generation_config={
                "speech_config": [{"voice": settings.gemini_voice}],
            },
        )
        audio = getattr(interaction, "output_audio", None)
        if not audio or not getattr(audio, "data", None):
            raise RuntimeError(f"No audio returned for {name!r}")
        raw = base64.b64decode(audio.data)
        target = out_dir / f"{name}.wav"
        target.write_bytes(raw)
        print(f"Generated {target.name} ({len(raw):,} bytes) [{settings.gemini_voice}]")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
