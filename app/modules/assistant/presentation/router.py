"""Assistant — one question in, one answer out. Nothing is stored or changed."""
from __future__ import annotations

from datetime import datetime
from uuid import UUID

from fastapi import APIRouter, Depends, File, Form, Response, UploadFile
from pydantic import BaseModel, Field
from pydantic import ValidationError as InvalidBody
from sqlalchemy.orm import Session

from app.modules.assistant.application.answers import AnswerDTO, AskBria, Listener, Maybe, Period, Question, Topic
from app.modules.assistant.infrastructure.listener import GeminiListener
from app.modules.assistant.infrastructure.reader import SqlShopReader
from app.modules.assistant.infrastructure.voice import MAX_SPOKEN, speak
from app.modules.emission.application.use_cases import current_environment
from app.modules.emission.infrastructure.persistence.repositories import SqlCredentialRepository
from app.modules.emission.infrastructure.sunat.ubl import LIMA
from app.modules.vocabulary.domain.words import Words
from app.modules.vocabulary.infrastructure.repository import SqlVocabulary
from app.shared.domain.errors import ValidationError
from app.shared.infrastructure.database import get_db
from app.shared.presentation.audio import read_voice
from app.shared.presentation.deps import AuthenticatedUser, require_company_access, require_role

router = APIRouter(dependencies=[Depends(require_role("owner", "admin", "analyst"))])

#: The questions on the buttons: known beforehand, so they are answered at once and without the AI.
READY: dict[str, Question] = {
    "sales_today": Question(transcript="¿Cuánto vendí hoy?", topic=Topic.SALES, period=Period.TODAY),
    "sales_month": Question(transcript="¿Cuánto vendí este mes?", topic=Topic.SALES, period=Period.THIS_MONTH),
    "top_month": Question(transcript="¿Qué se vende más?", topic=Topic.TOP_PRODUCTS, period=Period.THIS_MONTH),
    "low_stock": Question(transcript="¿Qué me falta pedir?", topic=Topic.LOW_STOCK),
}


def get_listener() -> Listener:
    return GeminiListener()


@router.post("/ask", response_model=AnswerDTO)
def ask_bria(
    company_id: UUID,
    audio: UploadFile | None = File(None),
    text: str = Form("", max_length=500),
    ready: str = Form("", max_length=40),
    previous: str = Form("", max_length=4000),
    _: AuthenticatedUser = Depends(require_company_access),
    db: Session = Depends(get_db, scope="function"),
    listener: Listener = Depends(get_listener),
) -> AnswerDTO:
    """By voice (`audio`), written (`text`) or one of the buttons (`ready`)."""
    today = datetime.now(LIMA).date()
    reader = SqlShopReader(db, current_environment(SqlCredentialRepository(db).activation(company_id)))
    question = READY.get(ready)
    words = Words([], {})
    if question is None:
        if not audio and not text.strip():
            raise ValidationError(message="Dime o escribe tu pregunta.")
        voice = read_voice(audio) if audio else None
        try:
            before = Question.model_validate_json(previous) if previous else None
        except InvalidBody:
            before = None
        words = SqlVocabulary(db).words(company_id)
        question = listener.understand(
            voice, "" if voice else text.strip(), today, before, reader.known_names(company_id), words.to_recognize
        )
        if question.topic != Topic.CUSTOMER:  # there the subject is a person
            question.subject = words.fix(question.subject)
        for came in question.arrived:
            came.subject = words.fix(came.subject)
    answer = AskBria(reader).execute(company_id, question, today)
    for arrival in answer.arrivals:
        doubt = None if arrival.options else words.doubt(arrival.said)
        arrival.maybe = Maybe(heard=doubt.heard, meant=doubt.meant) if doubt else None
    return answer


class VoiceRequest(BaseModel):
    text: str = Field(min_length=1, max_length=MAX_SPOKEN)


@router.post("/voice")
def read_aloud(
    company_id: UUID, request: VoiceRequest, _: AuthenticatedUser = Depends(require_company_access)
) -> Response:
    """An answer in Spanish, for devices whose own voices only speak another language."""
    return Response(speak(request.text), media_type="audio/wav", headers={"Cache-Control": "no-store"})
