from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.database import get_db
from app.dependencies.auth import _extract_token, get_current_user
from app.models import RevokedToken, User
from app.services.auth_service import authenticate_user, register_farmer_account
from app.services.security import (
    COOKIE_SECURE,
    CSRF_COOKIE_NAME,
    SESSION_COOKIE_NAME,
    TOKEN_TTL_SECONDS,
    create_access_token,
    decode_access_token,
    generate_csrf_token,
    login_rate_limiter,
    register_rate_limiter,
)

router = APIRouter(prefix="/api/auth", tags=["auth"])


class FarmerRegisterRequest(BaseModel):
    username: str = Field(min_length=3, max_length=80, pattern=r"^[A-Za-z0-9_.-]+$")
    password: str = Field(min_length=8, max_length=128)
    full_name: str = Field(min_length=2, max_length=120)
    state: str = Field(default="Karnataka", min_length=2, max_length=64)
    district: str = Field(min_length=2, max_length=64)


class LoginRequest(BaseModel):
    username: str = Field(min_length=3, max_length=80)
    password: str = Field(min_length=1, max_length=128)


class UserPublicResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    username: str
    full_name: str
    role: str
    farmer_id: int | None
    is_active: bool
    created_at: datetime


class AuthTokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    user: UserPublicResponse


def _client_ip(request: Request | None) -> str:
    if request is None or request.client is None:
        return "local"
    return request.client.host or "local"


def _set_session_cookies(response: Response, token: str) -> None:
    response.set_cookie(
        key=SESSION_COOKIE_NAME,
        value=token,
        httponly=True,
        samesite="lax",
        secure=COOKIE_SECURE,
        max_age=TOKEN_TTL_SECONDS,
        path="/",
    )
    response.set_cookie(
        key=CSRF_COOKIE_NAME,
        value=generate_csrf_token(),
        httponly=False,
        samesite="lax",
        secure=COOKIE_SECURE,
        max_age=TOKEN_TTL_SECONDS,
        path="/",
    )


@router.post("/register", response_model=AuthTokenResponse, status_code=status.HTTP_201_CREATED)
def register_endpoint(
    payload: FarmerRegisterRequest,
    response: Response,
    request: Request,
    db: Session = Depends(get_db),
) -> AuthTokenResponse:
    rate_key = f"register:{_client_ip(request)}"
    if not register_rate_limiter.check_and_record(rate_key):
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Too many registration attempts. Please try again later.",
        )

    try:
        user = register_farmer_account(
            db=db,
            username=payload.username,
            password=payload.password,
            full_name=payload.full_name,
            district=payload.district,
            state=payload.state,
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc

    token = create_access_token(user_id=user.id, role=user.role, farmer_id=user.farmer_id)
    _set_session_cookies(response, token)
    return AuthTokenResponse(access_token=token, user=UserPublicResponse.model_validate(user))


@router.post("/login", response_model=AuthTokenResponse)
def login_endpoint(
    payload: LoginRequest,
    response: Response,
    request: Request,
    db: Session = Depends(get_db),
) -> AuthTokenResponse:
    rate_key = f"login:{_client_ip(request)}:{payload.username.strip().lower()}"
    if not login_rate_limiter.check_and_record(rate_key):
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Too many failed login attempts. Please try again later.",
        )

    try:
        user = authenticate_user(db=db, username=payload.username, password=payload.password)
    except PermissionError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=str(exc),
            headers={"WWW-Authenticate": "Bearer"},
        ) from exc

    login_rate_limiter.reset(rate_key)
    token = create_access_token(user_id=user.id, role=user.role, farmer_id=user.farmer_id)
    _set_session_cookies(response, token)
    return AuthTokenResponse(access_token=token, user=UserPublicResponse.model_validate(user))


@router.post("/logout")
def logout_endpoint(
    response: Response,
    request: Request,
    db: Session = Depends(get_db),
) -> dict[str, bool]:
    if request is not None:
        token = _extract_token(request)
        if token:
            payload = decode_access_token(token)
            jti = payload.get("jti") if payload else None
            exp = payload.get("exp") if payload else None
            if isinstance(jti, str) and isinstance(exp, int):
                if db.scalar(select(RevokedToken.id).where(RevokedToken.jti == jti)) is None:
                    db.add(
                        RevokedToken(
                            jti=jti,
                            expires_at=datetime.fromtimestamp(exp, tz=timezone.utc),
                        )
                    )
                    db.commit()

    response.delete_cookie(key=SESSION_COOKIE_NAME, path="/")
    response.delete_cookie(key=CSRF_COOKIE_NAME, path="/")
    return {"logged_out": True}


@router.get("/me", response_model=UserPublicResponse)
def get_me_endpoint(current_user: User = Depends(get_current_user)) -> UserPublicResponse:
    return UserPublicResponse.model_validate(current_user)
