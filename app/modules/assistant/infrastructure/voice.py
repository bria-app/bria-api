"""bria's own voice, in Spanish (Google Gemini). Only used where the device has no Spanish voice."""
from __future__ import annotations

import base64
import logging

import httpx

from app.config import settings
from app.modules.assistant.infrastructure.listener import AssistantUnavailableError
from app.modules.emission.infrastructure.gemini import API_REVISION, URL, is_configured

logger = logging.getLogger(__name__)

SECONDS = 12
MAX_SPOKEN = 400
STYLE = "Friendly Peruvian woman helping in a shop, clear Latin American Spanish, natural pace"


def speak(text: str) -> bytes:
    """A WAV. It is written on the screen too, so a failure only means silence."""
    if is_configured():
        try:
            response = httpx.post(
                URL, timeout=SECONDS,
                headers={"x-goog-api-key": settings.gemini_api_key.get_secret_value().strip(), "Api-Revision": API_REVISION},
                json={
                    "model": settings.gemini_voice_model, "store": False, "response_format": {"type": "audio"},
                    "input": [{"type": "user_input", "content": [{
                        "type": "text", "text": text, "annotations": [{"type": "speech_metadata", "style": STYLE}],
                    }]}],
                    "generation_config": {"speech_config": [{"voice": "Kore"}]},
                },
            )
            response.raise_for_status()
            for step in response.json()["steps"]:
                for block in step.get("content") or []:
                    if step.get("type") == "model_output" and block.get("type") == "audio":
                        return base64.b64decode(block["data"])
        except (httpx.HTTPError, KeyError, ValueError, TypeError, AttributeError) as error:
            logger.warning("Gemini did not read an answer aloud: %s", type(error).__name__)
    raise AssistantUnavailableError(message="No pude leer la respuesta en voz alta.")
