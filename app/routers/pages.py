from pathlib import Path

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse
from fastapi.templating import Jinja2Templates

from app.dependencies.auth import require_roles
from app.models import User

TEMPLATES_DIR = Path(__file__).resolve().parent.parent / "templates"
templates = Jinja2Templates(directory=str(TEMPLATES_DIR))

router = APIRouter(tags=["pages"], include_in_schema=False)


@router.get("/", response_class=HTMLResponse)
def welcome_page(request: Request) -> HTMLResponse:
    return templates.TemplateResponse(request, "welcome.html", {"active_page": "welcome"})


@router.get("/login", response_class=HTMLResponse)
def login_page(request: Request) -> HTMLResponse:
    return templates.TemplateResponse(request, "login.html", {"active_page": "login"})


@router.get("/register", response_class=HTMLResponse)
def register_page(request: Request) -> HTMLResponse:
    return templates.TemplateResponse(request, "register.html", {"active_page": "register"})


@router.get("/onboarding", response_class=HTMLResponse)
def onboarding_page(request: Request) -> HTMLResponse:
    return templates.TemplateResponse(request, "onboarding.html", {"active_page": "profile"})


@router.get("/profile/confirm", response_class=HTMLResponse)
def profile_confirm_page(request: Request) -> HTMLResponse:
    return templates.TemplateResponse(request, "profile_confirm.html", {"active_page": "profile"})


@router.get("/dashboard", response_class=HTMLResponse)
def dashboard_page(request: Request) -> HTMLResponse:
    return templates.TemplateResponse(request, "dashboard.html", {"active_page": "dashboard"})


@router.get("/schemes", response_class=HTMLResponse)
def schemes_page(request: Request) -> HTMLResponse:
    return templates.TemplateResponse(request, "schemes.html", {"active_page": "schemes"})


@router.get("/schemes/{scheme_id}", response_class=HTMLResponse)
def scheme_detail_page(request: Request, scheme_id: int) -> HTMLResponse:
    return templates.TemplateResponse(
        request,
        "scheme_detail.html",
        {"active_page": "schemes", "scheme_id": scheme_id},
    )


@router.get("/schemes/{scheme_id}/readiness", response_class=HTMLResponse)
def document_readiness_page(request: Request, scheme_id: int) -> HTMLResponse:
    return templates.TemplateResponse(
        request,
        "document_readiness.html",
        {"active_page": "schemes", "scheme_id": scheme_id},
    )


@router.get("/schemes/{scheme_id}/action-plan", response_class=HTMLResponse)
def action_plan_page(request: Request, scheme_id: int) -> HTMLResponse:
    return templates.TemplateResponse(
        request,
        "action_plan.html",
        {"active_page": "schemes", "scheme_id": scheme_id},
    )


@router.get("/applications", response_class=HTMLResponse)
def applications_page(request: Request) -> HTMLResponse:
    return templates.TemplateResponse(
        request,
        "applications.html",
        {"active_page": "applications"},
    )


@router.get("/department/dashboard", response_class=HTMLResponse)
def department_dashboard_page(
    request: Request,
    _user: User = Depends(require_roles("department_officer", "admin")),
) -> HTMLResponse:
    return templates.TemplateResponse(
        request,
        "department_dashboard.html",
        {"active_page": "department"},
    )


@router.get("/admin/agent-dashboard", response_class=HTMLResponse)
def admin_agent_dashboard_page(
    request: Request,
    _user: User = Depends(require_roles("admin")),
) -> HTMLResponse:
    return templates.TemplateResponse(
        request,
        "admin_agent_dashboard.html",
        {"active_page": "admin_agent"},
    )


@router.get("/assistant", response_class=HTMLResponse)
def assistant_page(request: Request) -> HTMLResponse:
    return templates.TemplateResponse(
        request,
        "assistant.html",
        {"active_page": "assistant"},
    )
