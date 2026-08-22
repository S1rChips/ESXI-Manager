"""FastAPI application wiring."""
from __future__ import annotations

import datetime as dt
import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.sessions import SessionMiddleware

from .config import BASE_DIR, SECRET_KEY, settings
from .deps import NotConnected, redirect, templates
from .esxi.connection import ESXiError, manager
from .models import init_db
from .routers import api, auth, dashboard, deploy, network, storage, vms

logging.basicConfig(
    level=logging.INFO, format="%(asctime)s %(levelname)-7s %(name)s | %(message)s"
)
log = logging.getLogger("esxi_manager")


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    log.info("ESXi Manager listening on http://%s:%s", settings.host, settings.port)
    yield
    manager.shutdown()


app = FastAPI(
    title="ESXi Manager",
    description="A web console for standalone VMware ESXi hosts.",
    version="1.0.0",
    lifespan=lifespan,
)

app.add_middleware(SessionMiddleware, secret_key=SECRET_KEY, same_site="lax")
app.mount("/static", StaticFiles(directory=str(BASE_DIR / "app" / "static")), name="static")

app.include_router(auth.router)
app.include_router(dashboard.router)
app.include_router(vms.router)
app.include_router(network.router)
app.include_router(storage.router)
app.include_router(deploy.router)
app.include_router(api.router)


# ------------------------------------------------------------- error handling

@app.exception_handler(NotConnected)
async def not_connected_handler(request: Request, exc: NotConnected):
    """Any page needing a host session bounces to the connect screen."""
    if request.url.path.startswith("/api/"):
        return JSONResponse(
            {"detail": "Not connected to an ESXi host."}, status_code=401
        )
    return redirect("/login")


@app.exception_handler(ESXiError)
async def esxi_error_handler(request: Request, exc: ESXiError):
    if request.url.path.startswith("/api/"):
        return JSONResponse({"detail": str(exc)}, status_code=400)
    return templates.TemplateResponse(
        request,
        "error.html",
        {
            "request": request,
            "flashes": [],
            "session_info": None,
            "active": "",
            "title": "ESXi returned an error",
            "message": str(exc),
        },
        status_code=502,
    )


# ------------------------------------------------------------ jinja filters

def _human_bytes(value) -> str:
    try:
        value = float(value or 0)
    except (TypeError, ValueError):
        return "-"
    for unit in ("B", "KB", "MB", "GB", "TB", "PB"):
        if abs(value) < 1024 or unit == "PB":
            return "%.1f %s" % (value, unit) if unit != "B" else "%d B" % value
        value /= 1024
    return "%.1f PB" % value


def _human_kbps(value) -> str:
    """Perf counters arrive in KBps; show the unit a network admin expects."""
    try:
        kbps = float(value or 0)
    except (TypeError, ValueError):
        return "-"
    mbits = kbps * 8 / 1000
    if mbits >= 1000:
        return "%.2f Gbit/s" % (mbits / 1000)
    if mbits >= 1:
        return "%.2f Mbit/s" % mbits
    return "%.0f kbit/s" % (kbps * 8)


def _human_duration(seconds) -> str:
    try:
        seconds = int(seconds or 0)
    except (TypeError, ValueError):
        return "-"
    if seconds <= 0:
        return "-"
    days, rem = divmod(seconds, 86400)
    hours, rem = divmod(rem, 3600)
    minutes = rem // 60
    if days:
        return "%dd %dh" % (days, hours)
    if hours:
        return "%dh %dm" % (hours, minutes)
    return "%dm" % minutes


def _datetime(value, fmt: str = "%Y-%m-%d %H:%M:%S") -> str:
    if not value:
        return "-"
    if isinstance(value, str):
        return value
    if isinstance(value, dt.datetime):
        return value.astimezone().strftime(fmt)
    return str(value)


def _percent_class(value) -> str:
    try:
        value = float(value or 0)
    except (TypeError, ValueError):
        return "ok"
    if value >= 90:
        return "critical"
    if value >= 75:
        return "warn"
    return "ok"


templates.env.filters["bytes"] = _human_bytes
templates.env.filters["kbps"] = _human_kbps
templates.env.filters["duration"] = _human_duration
templates.env.filters["dt"] = _datetime
templates.env.filters["pct_class"] = _percent_class
templates.env.globals["now"] = lambda: dt.datetime.now()
