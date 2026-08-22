"""Dashboard, host configuration, tasks and events."""
from __future__ import annotations

from fastapi import APIRouter, Depends, Form, Request

from ..deps import flash, redirect, render
from ..esxi import host as host_api
from ..esxi.connection import ESXiError, HostSession
from ..deps import current_session
from ..models import SessionLocal, ActivityLog, log_activity
from sqlalchemy import select

router = APIRouter()


@router.get("/")
def dashboard(request: Request, session: HostSession = Depends(current_session)):
    summary = host_api.host_summary(session)
    return render(
        request,
        "dashboard.html",
        {
            "summary": summary,
            "tasks": host_api.recent_tasks(session, limit=10),
            "events": host_api.recent_events(session, limit=12),
            "active": "dashboard",
        },
    )


@router.get("/host")
def host_page(request: Request, session: HostSession = Depends(current_session)):
    return render(
        request,
        "host.html",
        {
            "summary": host_api.host_summary(session),
            "services": host_api.list_services(session),
            "firewall": host_api.list_firewall_rules(session),
            "time_config": host_api.get_time_config(session),
            "active": "host",
        },
    )


@router.post("/host/service")
def host_service(
    request: Request,
    key: str = Form(...),
    action: str = Form(...),
    session: HostSession = Depends(current_session),
):
    try:
        message = host_api.control_service(session, key, action)
        log_activity(session.address, session.username, "service.%s" % action, key)
        flash(request, message)
    except ESXiError as exc:
        log_activity(
            session.address, session.username, "service.%s" % action, key, "error", str(exc)
        )
        flash(request, str(exc), "danger")
    return redirect("/host")


@router.post("/host/firewall")
def host_firewall(
    request: Request,
    key: str = Form(...),
    enabled: str = Form(""),
    session: HostSession = Depends(current_session),
):
    try:
        message = host_api.set_firewall_ruleset(session, key, bool(enabled))
        log_activity(session.address, session.username, "firewall.update", key)
        flash(request, message)
    except ESXiError as exc:
        flash(request, str(exc), "danger")
    return redirect("/host")


@router.post("/host/ntp")
def host_ntp(
    request: Request,
    servers: str = Form(""),
    session: HostSession = Depends(current_session),
):
    entries = [s.strip() for s in servers.replace(",", "\n").splitlines() if s.strip()]
    try:
        message = host_api.set_ntp_servers(session, entries)
        log_activity(session.address, session.username, "ntp.update", ", ".join(entries))
        flash(request, message)
    except ESXiError as exc:
        flash(request, str(exc), "danger")
    return redirect("/host")


@router.post("/host/maintenance")
def host_maintenance(
    request: Request,
    enable: str = Form(""),
    session: HostSession = Depends(current_session),
):
    try:
        message = host_api.set_maintenance_mode(session, bool(enable))
        log_activity(session.address, session.username, "maintenance", str(bool(enable)))
        flash(request, message)
    except ESXiError as exc:
        flash(request, str(exc), "danger")
    return redirect("/host")


@router.post("/host/power")
def host_power(
    request: Request,
    action: str = Form(...),
    force: str = Form(""),
    confirm: str = Form(""),
    session: HostSession = Depends(current_session),
):
    if confirm.strip().lower() != "yes":
        flash(request, 'Type "yes" to confirm a host reboot or shutdown.', "warning")
        return redirect("/host")
    try:
        message = host_api.power_action(session, action, bool(force))
        log_activity(session.address, session.username, "host.%s" % action)
        flash(request, message, "warning")
    except ESXiError as exc:
        flash(request, str(exc), "danger")
    return redirect("/host")


@router.get("/tasks")
def tasks_page(request: Request, session: HostSession = Depends(current_session)):
    with SessionLocal() as db:
        local = list(
            db.scalars(
                select(ActivityLog)
                .where(ActivityLog.host == session.address)
                .order_by(ActivityLog.created_at.desc())
                .limit(100)
            ).all()
        )
    return render(
        request,
        "tasks.html",
        {
            "tasks": host_api.recent_tasks(session, limit=60),
            "events": host_api.recent_events(session, limit=80),
            "activity": local,
            "active": "tasks",
        },
    )
