"""A voice note sent by a phone or a browser."""
from __future__ import annotations

from fastapi import UploadFile

from app.shared.domain.errors import ValidationError

#: What phones and browsers record, and the name Gemini knows each one by. A minute of voice is
#: well under 1 MB; the limit only stops something that is not a voice note.
AUDIO_TYPES = {
    "audio/webm": "audio/webm", "audio/ogg": "audio/ogg", "audio/mp4": "audio/m4a", "audio/m4a": "audio/m4a",
    "audio/x-m4a": "audio/m4a", "audio/aac": "audio/aac", "audio/mpeg": "audio/mp3", "audio/wav": "audio/wav",
}
MAX_AUDIO_BYTES = 4 * 1024 * 1024


def read_voice(audio: UploadFile) -> tuple[bytes, str]:
    """(content, type as Gemini names it)."""
    mime_type = AUDIO_TYPES.get((audio.content_type or "").split(";")[0].strip().lower())
    if mime_type is None:
        raise ValidationError(message="Este celular grabó en un formato que no podemos leer. Escríbelo.")
    content = audio.file.read(MAX_AUDIO_BYTES + 1)
    if len(content) > MAX_AUDIO_BYTES:
        raise ValidationError(message="El audio es muy largo. Graba menos de un minuto.")
    if not content:
        raise ValidationError(message="El audio llegó vacío. Grábalo otra vez.")
    return content, mime_type
