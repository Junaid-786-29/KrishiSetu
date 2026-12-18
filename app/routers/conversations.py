from datetime import datetime
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.database import get_db
from app.dependencies.auth import require_roles
from app.models import Farmer, User
from app.services.conversation_service import (
    clear_portal_conversation,
    get_or_create_conversation_session,
    get_portal_conversation_history,
    handle_incoming_message,
    set_session_language,
)
from app.services.security import SlidingWindowRateLimiter
from app.services.speech_service import (
    SpeechConfigurationError,
    SpeechProviderError,
    get_sanitized_speech_status,
    synthesize_speech,
    transcribe_audio,
)

router = APIRouter(prefix="/api/conversations", tags=["conversations"])

LanguageLiteral = Literal["en", "kn", "hi"]

_stt_rate_limiter = SlidingWindowRateLimiter(max_attempts=20, window_seconds=60)
_tts_rate_limiter = SlidingWindowRateLimiter(max_attempts=30, window_seconds=60)


class ConversationMessageRequest(BaseModel):
    message_text: str = Field(min_length=1, max_length=1000)


class ConversationLanguageRequest(BaseModel):
    language: LanguageLiteral


class TextToSpeechRequest(BaseModel):
    text: str = Field(min_length=1, max_length=2500)
    language: LanguageLiteral | None = None


class ClearConversationResponse(BaseModel):
    session_id: int
    channel: str
    preferred_language: str | None
    language_selected: bool
    deleted_messages: int


class ConversationMessageItem(BaseModel):
    id: int
    sender_role: str
    message_text: str
    intent: str | None
    created_at: datetime


class ConversationHistoryResponse(BaseModel):
    session_id: int
    channel: str
    preferred_language: str
    language_selected: bool
    messages: list[ConversationMessageItem]


def _get_authenticated_farmer(db: Session, current_user: User) -> Farmer:
    if current_user.farmer_id is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="No farmer profile is linked to your account.",
        )
    farmer = db.get(Farmer, current_user.farmer_id)
    if farmer is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Farmer profile not found.",
        )
    return farmer


@router.post("/message")
def send_portal_message_endpoint(
    payload: ConversationMessageRequest,
    current_user: User = Depends(require_roles("farmer")),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    farmer = _get_authenticated_farmer(db, current_user)
    return handle_incoming_message(
        db=db,
        channel="portal",
        farmer=farmer,
        message_text=payload.message_text,
    )


@router.get("/history", response_model=ConversationHistoryResponse)
def get_portal_history_endpoint(
    limit: int = Query(default=50, ge=1, le=200),
    current_user: User = Depends(require_roles("farmer")),
    db: Session = Depends(get_db),
) -> ConversationHistoryResponse:
    farmer = _get_authenticated_farmer(db, current_user)
    data = get_portal_conversation_history(db=db, farmer_id=farmer.id, limit=limit)
    return ConversationHistoryResponse(**data)


@router.patch("/language")
def update_portal_language_endpoint(
    payload: ConversationLanguageRequest,
    current_user: User = Depends(require_roles("farmer")),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    farmer = _get_authenticated_farmer(db, current_user)
    session = get_or_create_conversation_session(db=db, channel="portal", farmer_id=farmer.id)
    try:
        updated = set_session_language(db, session, payload.language)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    return {
        "session_id": updated.id,
        "preferred_language": updated.preferred_language,
        "language_selected": updated.language_selected,
    }


@router.delete("/history", response_model=ClearConversationResponse)
def clear_portal_history_endpoint(
    current_user: User = Depends(require_roles("farmer")),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    farmer = _get_authenticated_farmer(db, current_user)
    return clear_portal_conversation(db, farmer.id)


@router.get("/speech-config")
def get_speech_config_endpoint(
    current_user: User = Depends(require_roles("farmer")),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    _get_authenticated_farmer(db, current_user)
    return get_sanitized_speech_status()


@router.post("/transcribe")
@router.post("/speech-to-text")
async def speech_to_text_endpoint(
    request: Request,
    language: LanguageLiteral | None = Query(default=None),
    current_user: User = Depends(require_roles("farmer")),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    farmer = _get_authenticated_farmer(db, current_user)
    if not _stt_rate_limiter.check_and_record(f"stt:{current_user.id}"):
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail={"code": "rate_limited", "message": "Too many speech recognition requests. Please wait a moment and try again."},
            headers={"Retry-After": "60"},
        )

    resolved_lang = language
    if not resolved_lang:
        session = get_or_create_conversation_session(db=db, channel="portal", farmer_id=farmer.id)
        resolved_lang = session.preferred_language or "en"

    audio_bytes = await request.body()
    content_type = request.headers.get("content-type", "audio/webm")
    try:
        return transcribe_audio(
            audio_bytes=audio_bytes,
            content_type=content_type,
            language=resolved_lang,
        )
    except SpeechConfigurationError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={"code": exc.error_code, "message": str(exc)},
        ) from exc
    except SpeechProviderError as exc:
        raise HTTPException(
            status_code=exc.status_code,
            detail={"code": exc.error_code, "message": str(exc)},
        ) from exc


@router.post("/speech")
@router.post("/text-to-speech")
def text_to_speech_endpoint(
    payload: TextToSpeechRequest,
    current_user: User = Depends(require_roles("farmer")),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    farmer = _get_authenticated_farmer(db, current_user)
    if not _tts_rate_limiter.check_and_record(f"tts:{current_user.id}"):
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail={"code": "rate_limited", "message": "Too many speech playback requests. Please wait a moment and try again."},
            headers={"Retry-After": "60"},
        )

    resolved_lang = payload.language
    if not resolved_lang:
        session = get_or_create_conversation_session(db=db, channel="portal", farmer_id=farmer.id)
        resolved_lang = session.preferred_language or "en"

    try:
        return synthesize_speech(text=payload.text, language=resolved_lang)
    except SpeechConfigurationError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={"code": exc.error_code, "message": str(exc)},
        ) from exc
    except SpeechProviderError as exc:
        raise HTTPException(
            status_code=exc.status_code,
            detail={"code": exc.error_code, "message": str(exc)},
        ) from exc
