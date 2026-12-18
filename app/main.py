from contextlib import asynccontextmanager
import hmac
import os
from pathlib import Path

from app.env_loader import load_project_env

load_project_env()

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles

from app.routers.admin import router as admin_router
from app.routers.admin_agent import router as admin_agent_router
from app.routers.applications import router as applications_router
from app.routers.auth import router as auth_router
from app.routers.conversations import router as conversations_router
from app.routers.dataset_import_admin import router as dataset_import_admin_router
from app.routers.discovery_admin import router as discovery_admin_router
from app.routers.documents import router as documents_router
from app.routers.documents_admin import router as documents_admin_router
from app.routers.eligibility import router as eligibility_router
from app.routers.extraction_admin import router as extraction_admin_router
from app.routers.farmers import router as farmers_router
from app.routers.matching import router as matching_router
from app.routers.matching_admin import router as matching_admin_router
from app.routers.pages import router as pages_router
from app.routers.schemes import router as schemes_router
from app.routers.whatsapp import router as whatsapp_router
from app.services.discovery_scheduler import discovery_scheduler, get_scheduler_config
from app.services.notification_scheduler import (
    get_notification_scheduler_config,
    notification_scheduler,
)
from app.services.security import CSRF_COOKIE_NAME, CSRF_HEADER_NAME, SESSION_COOKIE_NAME

STATIC_DIR = Path(__file__).resolve().parent / "static"
CORS_ORIGINS = [
    origin.strip()
    for origin in os.getenv(
        "KRISHISETU_CORS_ORIGINS", "http://localhost:8000,http://127.0.0.1:8000"
    ).split(",")
    if origin.strip()
]


@asynccontextmanager
async def lifespan(_app: FastAPI):
    cfg = get_scheduler_config()
    if cfg["enabled"]:
        discovery_scheduler.start()
    notif_cfg = get_notification_scheduler_config()
    if notif_cfg["enabled"]:
        notification_scheduler.start()
    try:
        yield
    finally:
        discovery_scheduler.stop()
        notification_scheduler.stop()


app = FastAPI(title="KrishiSetu", lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=CORS_ORIGINS,
    allow_credentials=True,
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
    allow_headers=["Authorization", "Content-Type", CSRF_HEADER_NAME],
)

CSRF_EXEMPT_PATHS = frozenset(
    {
        "/api/auth/login",
        "/api/auth/register",
        "/api/auth/logout",
        "/api/whatsapp/webhook",
        "/api/whatsapp/twilio/webhook",
    }
)
CSRF_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})


def verify_csrf_request(request: Request) -> bool:
    if request.method not in CSRF_METHODS or request.url.path in CSRF_EXEMPT_PATHS:
        return True
    auth_header = request.headers.get("Authorization", "")
    if auth_header.startswith("Bearer "):
        return True
    session_cookie = request.cookies.get(SESSION_COOKIE_NAME)
    if not session_cookie:
        return True
    csrf_cookie = request.cookies.get(CSRF_COOKIE_NAME)
    csrf_header = request.headers.get(CSRF_HEADER_NAME)
    if not csrf_cookie or not csrf_header:
        return False
    return hmac.compare_digest(csrf_cookie, csrf_header)


@app.middleware("http")
async def csrf_protection_middleware(request: Request, call_next):
    if not verify_csrf_request(request):
        return JSONResponse(
            status_code=403,
            content={"detail": "CSRF token missing or invalid."},
        )
    return await call_next(request)


app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")
app.include_router(auth_router)
app.include_router(admin_router)
app.include_router(admin_agent_router)
app.include_router(dataset_import_admin_router)
app.include_router(discovery_admin_router)
app.include_router(extraction_admin_router)
app.include_router(eligibility_router)
app.include_router(farmers_router)
app.include_router(matching_router)
app.include_router(matching_admin_router)
app.include_router(conversations_router)
app.include_router(documents_router)
app.include_router(documents_admin_router)
app.include_router(applications_router)
app.include_router(schemes_router)
app.include_router(whatsapp_router)
app.include_router(pages_router)


@app.get("/health")
async def health():
    return {"status": "ok"}
