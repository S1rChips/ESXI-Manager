"""The connect screen: ESXi address + credentials, plus saved-host shortcuts."""
from __future__ import annotations

import datetime as dt

from fastapi import APIRouter, Form, Request
from sqlalchemy import select

from ..crypto import decrypt, encrypt
from ..deps import SESSION_COOKIE, flash, redirect, render
from ..esxi.connection import ESXiError, manager
from ..models import SavedHost, SessionLocal, log_activity

router = APIRouter()


def _saved_hosts() -> list[SavedHost]:
    with SessionLocal() as db:
        return list(
            db.scalars(select(SavedHost).order_by(SavedHost.last_used.desc())).all()
        )


@router.get("/login")
def login_page(request: Request):
    if manager.get(request.cookies.get(SESSION_COOKIE)):
        return redirect("/")
    return render(
        request,
        "login.html",
        {"saved_hosts": _saved_hosts(), "active": "login"},
    )


@router.post("/login")
def do_login(
    request: Request,
    address: str = Form(...),
    username: str = Form(...),
    password: str = Form(""),
    port: int = Form(443),
    remember: str = Form(""),
    save_password: str = Form(""),
    label: str = Form(""),
):
    address = address.strip()
    username = username.strip()

    # A saved host with a stored password submits an empty password field.
    if not password:
        with SessionLocal() as db:
            saved = db.scalar(
                select(SavedHost).where(
                    SavedHost.address == address, SavedHost.username == username
                )
            )
        if saved and saved.save_password and saved.password_enc:
            password = decrypt(saved.password_enc)

    if not password:
        flash(request, "Enter the password for this ESXi host.", "danger")
        return redirect("/login")

    try:
        session = manager.connect(address, username, password, port)
    except ESXiError as exc:
        log_activity(address, username, "login", status="error", detail=str(exc))
        flash(request, str(exc), "danger")
        return redirect("/login")

    if remember:
        _remember_host(address, username, password, port, label, bool(save_password))

    log_activity(address, username, "login", detail="connected")
    flash(request, "Connected to %s." % address)

    response = redirect("/")
    response.set_cookie(
        SESSION_COOKIE,
        session.token,
        httponly=True,
        samesite="lax",
        max_age=60 * 60 * 12,
    )
    return response


def _remember_host(
    address: str, username: str, password: str, port: int, label: str, save_password: bool
) -> None:
    with SessionLocal() as db:
        saved = db.scalar(
            select(SavedHost).where(
                SavedHost.address == address, SavedHost.username == username
            )
        )
        if saved is None:
            saved = SavedHost(address=address, username=username)
            db.add(saved)
        saved.port = port
        saved.label = label.strip()
        saved.save_password = 1 if save_password else 0
        saved.password_enc = encrypt(password) if save_password else ""
        saved.last_used = dt.datetime.now(dt.timezone.utc)
        db.commit()


@router.post("/saved-hosts/{host_id}/delete")
def delete_saved_host(request: Request, host_id: int):
    with SessionLocal() as db:
        saved = db.get(SavedHost, host_id)
        if saved:
            db.delete(saved)
            db.commit()
            flash(request, "Removed the saved host.")
    return redirect("/login")


@router.get("/logout")
@router.post("/logout")
def logout(request: Request):
    token = request.cookies.get(SESSION_COOKIE)
    session = manager.get(token)
    if session:
        log_activity(session.address, session.username, "logout")
    manager.disconnect(token)
    request.session.clear()
    response = redirect("/login")
    response.delete_cookie(SESSION_COOKIE)
    return response
