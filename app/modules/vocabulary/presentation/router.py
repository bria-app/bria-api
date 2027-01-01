"""Vocabulary module — the words of the shop: see them, teach them, forget them."""
from __future__ import annotations

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Response
from pydantic import AfterValidator, BaseModel, Field
from sqlalchemy.orm import Session

from app.modules.emission.application.dictation import one_line
from app.modules.vocabulary.domain.words import plain
from app.modules.vocabulary.infrastructure.models import ShopWordModel
from app.modules.vocabulary.infrastructure.repository import SqlVocabulary
from app.shared.infrastructure.database import get_db
from app.shared.presentation.deps import AuthenticatedUser, require_company_access, require_role

router = APIRouter(dependencies=[Depends(require_role("owner", "admin"))])

Text = Annotated[str, Field(max_length=250), AfterValidator(one_line)]
Word = Annotated[str, Field(max_length=80), AfterValidator(one_line)]


class WordDTO(BaseModel):
    id: UUID
    meant: str
    #: How it is heard, when it is not the same.
    heard: str

    @classmethod
    def of(cls, m: ShopWordModel) -> WordDTO:
        return cls(id=m.id, meant=m.meant, heard="" if m.heard == plain(m.meant) else m.heard)


class VocabularyDTO(BaseModel):
    words: list[WordDTO]
    #: Read from the inventory by itself.
    from_inventory: list[str]
    #: Known by every shop.
    common: list[str]


class TeachRequest(BaseModel):
    meant: Word
    heard: Word = ""


class Correction(BaseModel):
    heard: Text
    final: Text


class LearnRequest(BaseModel):
    corrections: list[Correction] = Field(max_length=100)


def get_vocabulary(db: Session = Depends(get_db, scope="function")) -> SqlVocabulary:
    return SqlVocabulary(db)


@router.get("", response_model=VocabularyDTO)
def list_words(
    company_id: UUID, _: AuthenticatedUser = Depends(require_company_access), words: SqlVocabulary = Depends(get_vocabulary)
) -> VocabularyDTO:
    return VocabularyDTO(
        words=[WordDTO.of(m) for m in words.taught(company_id)], from_inventory=words.brands_in_stock(company_id),
        common=words.words(company_id).common,
    )


@router.post("", response_model=WordDTO, status_code=201)
def teach_word(
    company_id: UUID, request: TeachRequest, _: AuthenticatedUser = Depends(require_company_access),
    words: SqlVocabulary = Depends(get_vocabulary),
) -> WordDTO:
    return WordDTO.of(words.teach(company_id, request.heard, request.meant))


@router.post("/learn", response_model=list[WordDTO])
def learn_from_corrections(
    company_id: UUID, request: LearnRequest, _: AuthenticatedUser = Depends(require_company_access),
    words: SqlVocabulary = Depends(get_vocabulary),
) -> list[WordDTO]:
    """What was heard against what she left written. Changes of mind teach nothing."""
    learned = [words.learn(company_id, c.heard, c.final) for c in request.corrections]
    return [WordDTO.of(m) for m in learned if m]


@router.delete("/{word_id}", status_code=204)
def forget_word(
    company_id: UUID, word_id: UUID, _: AuthenticatedUser = Depends(require_company_access),
    words: SqlVocabulary = Depends(get_vocabulary),
) -> Response:
    words.forget(company_id, word_id)
    return Response(status_code=204)
