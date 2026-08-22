"""Shared FastAPI dependencies, template setup and flash messaging."""
from __future__ import annotations

from fastapi import Depends, HTTPException, Request, status
from fastapi.responses import RedirectResponse
from fastapi.templating import Jinja2Templates

from .config import BASE_DIR
from .esxi.connection import HostSession, manager

SESSION_COOKIE = "esxi_token"

templates = Jinja2Templates(directory=str(BASE_DIR / "app" / "templates"))


class NotConnected(Exception):
    """Raised when a page needs a live ESXi session and there is none."""


def current_session(request: Request) -> HostSession:
    """The live ESXi connection for this browser, or bounce to the login page."""
    token = request.cookies.get(SESSION_COOKIE)
    session = manager.get(token)
    if session is None:
        raise NotConnected()
    return session


def optional_session(request: Request) -> HostSession | None:
    return manager.get(request.cookies.get(SESSION_COOKIE))


SessionDep = Depends(current_session)


# ------------------------------------------------------------------- flashes

def flash(request: Request, message: str, category: str = "success") -> None:
    """Queue a one-shot banner for the next page render."""
    request.session.setdefault("_flashes", []).append(
        {"message": str(message), "category": category}
    )


def pop_flashes(request: Request) -> list[dict]:
    return request.session.pop("_flashes", [])


# ---------------------------------------------------------------- rendering

def render(request: Request, template: str, context: dict | None = None):
    payload = {
        "request": request,
        "flashes": pop_flashes(request),
        "session_info": _session_info(request),
        "active": context.get("active", "") if context else "",
    }
    payload.update(context or {})
    return templates.TemplateResponse(request, template, payload)


def _session_info(request: Request) -> dict | None:
    session = manager.get(request.cookies.get(SESSION_COOKIE))
    if session is None:
        return None
    return {
        "address": session.address,
        "port": session.port,
        "username": session.username,
        "connected_since": session.created_at,
    }


def redirect(url: str, status_code: int = status.HTTP_303_SEE_OTHER) -> RedirectResponse:
    return RedirectResponse(url=url, status_code=status_code)


def wants_json(request: Request) -> bool:
    accept = request.headers.get("accept", "")
    return (
        request.headers.get("x-requested-with") == "XMLHttpRequest"
        or "application/json" in accept
        or request.url.path.startswith("/api/")
    )


def api_session(request: Request) -> HostSession:
    """Session dependency for JSON endpoints: 401 instead of a redirect."""
    session = manager.get(request.cookies.get(SESSION_COOKIE))
    if session is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail="Not connected to an ESXi host."
        )
    return session


ApiSessionDep = Depends(api_session)
