"""Datastore listing and file browser."""
from __future__ import annotations

from fastapi import APIRouter, Depends, Form, Request

from ..deps import current_session, flash, redirect, render
from ..esxi import storage as storage_api
from ..esxi.connection import ESXiError, HostSession
from ..models import log_activity

router = APIRouter(prefix="/storage")


@router.get("")
def storage_page(request: Request, session: HostSession = Depends(current_session)):
    return render(
        request,
        "storage/index.html",
        {
            "datastores": storage_api.list_datastores(session),
            "adapters": storage_api.storage_adapters(session),
            "active": "storage",
        },
    )


@router.get("/browse/{name}")
def browse(
    request: Request,
    name: str,
    path: str = "",
    session: HostSession = Depends(current_session),
):
    try:
        listing = storage_api.browse_datastore(session, name, path)
    except ESXiError as exc:
        flash(request, str(exc), "danger")
        return redirect("/storage")
    return render(
        request,
        "storage/browse.html",
        {
            "listing": listing,
            "datastores": storage_api.list_datastores(session),
            "active": "storage",
        },
    )


@router.post("/browse/{name}/mkdir")
def mkdir(
    request: Request,
    name: str,
    path: str = Form(""),
    folder: str = Form(...),
    session: HostSession = Depends(current_session),
):
    target = "[%s] %s%s" % (name, ("%s/" % path.strip("/")) if path.strip("/") else "", folder)
    try:
        message = storage_api.make_directory(session, target)
        log_activity(session.address, session.username, "datastore.mkdir", target)
        flash(request, message)
    except ESXiError as exc:
        flash(request, str(exc), "danger")
    return redirect("/storage/browse/%s?path=%s" % (name, path))


@router.post("/browse/{name}/delete")
def delete(
    request: Request,
    name: str,
    path: str = Form(""),
    datastore_path: str = Form(...),
    confirm: str = Form(""),
    session: HostSession = Depends(current_session),
):
    if confirm.strip().lower() != "delete":
        flash(request, 'Type "delete" to confirm removing this file.', "warning")
        return redirect("/storage/browse/%s?path=%s" % (name, path))
    try:
        message = storage_api.delete_file(session, datastore_path)
        log_activity(session.address, session.username, "datastore.delete", datastore_path)
        flash(request, message, "warning")
    except ESXiError as exc:
        flash(request, str(exc), "danger")
    return redirect("/storage/browse/%s?path=%s" % (name, path))
