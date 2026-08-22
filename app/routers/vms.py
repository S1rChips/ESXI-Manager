"""Virtual machine pages and actions."""
from __future__ import annotations

from fastapi import APIRouter, Depends, Form, Request

from ..deps import current_session, flash, redirect, render
from ..esxi import network as net_api
from ..esxi import perf as perf_api
from ..esxi import storage as storage_api
from ..esxi import vms as vm_api
from ..esxi.connection import ESXiError, HostSession
from ..models import log_activity

router = APIRouter(prefix="/vms")


def _audit(session: HostSession, action: str, target: str, status: str = "ok", detail: str = ""):
    log_activity(session.address, session.username, action, target, status, detail)


def _handle(request: Request, session: HostSession, action: str, target: str, fn, *args, **kwargs):
    """Run a mutating VM operation, flashing the result either way."""
    try:
        message = fn(*args, **kwargs)
        _audit(session, action, target, "ok", message)
        flash(request, message)
    except ESXiError as exc:
        _audit(session, action, target, "error", str(exc))
        flash(request, str(exc), "danger")
    except Exception as exc:  # unexpected SDK/runtime failure
        _audit(session, action, target, "error", repr(exc))
        flash(request, "Unexpected failure: %s" % exc, "danger")


@router.get("")
def list_page(request: Request, session: HostSession = Depends(current_session)):
    return render(
        request,
        "vms/list.html",
        {"vms": vm_api.list_vms(session), "active": "vms"},
    )


@router.get("/new")
def new_page(request: Request, session: HostSession = Depends(current_session)):
    return render(
        request,
        "vms/new.html",
        {
            "datastores": storage_api.list_datastores(session),
            "portgroups": net_api.list_portgroups(session),
            "isos": storage_api.find_isos(session),
            "guest_ids": vm_api.GUEST_IDS,
            "nic_types": list(vm_api.NIC_TYPES),
            "scsi_types": list(vm_api.SCSI_CONTROLLERS),
            "active": "vms",
        },
    )


@router.post("/new")
def create(
    request: Request,
    name: str = Form(...),
    cpu: int = Form(1),
    cores_per_socket: int = Form(1),
    memory_mb: int = Form(1024),
    disk_gb: int = Form(16),
    datastore: str = Form(...),
    guest_id: str = Form("otherGuest64"),
    network: str = Form(""),
    nic_type: str = Form("vmxnet3"),
    scsi_type: str = Form("paravirtual"),
    provisioning: str = Form("thin"),
    firmware: str = Form("bios"),
    iso_path: str = Form(""),
    annotation: str = Form(""),
    power_on: str = Form(""),
    session: HostSession = Depends(current_session),
):
    try:
        message = vm_api.create_vm(
            session,
            name=name,
            cpu=cpu,
            cores_per_socket=cores_per_socket,
            memory_mb=memory_mb,
            disk_gb=disk_gb,
            datastore_name=datastore,
            guest_id=guest_id,
            network_name=network,
            nic_type=nic_type,
            scsi_type=scsi_type,
            thin=(provisioning == "thin"),
            firmware=firmware,
            iso_path=iso_path,
            annotation=annotation,
            power_on=bool(power_on),
        )
        _audit(session, "vm.create", name, "ok", message)
        flash(request, message)
        return redirect("/vms")
    except ESXiError as exc:
        _audit(session, "vm.create", name, "error", str(exc))
        flash(request, str(exc), "danger")
        return redirect("/vms/new")


@router.get("/{moid}")
def detail_page(request: Request, moid: str, session: HostSession = Depends(current_session)):
    try:
        detail = vm_api.vm_detail(session, moid)
    except ESXiError as exc:
        flash(request, str(exc), "danger")
        return redirect("/vms")
    return render(
        request,
        "vms/detail.html",
        {
            "vm": detail,
            "portgroups": net_api.list_portgroups(session),
            "datastores": storage_api.list_datastores(session),
            "isos": storage_api.find_isos(session),
            "nic_types": list(vm_api.NIC_TYPES),
            "active": "vms",
        },
    )


@router.post("/{moid}/power")
def power(
    request: Request,
    moid: str,
    action: str = Form(...),
    next_url: str = Form(""),
    session: HostSession = Depends(current_session),
):
    _handle(request, session, "vm.power.%s" % action, moid, vm_api.power_action, session, moid, action)
    return redirect(next_url or "/vms/%s" % moid)


@router.post("/{moid}/edit")
def edit(
    request: Request,
    moid: str,
    name: str = Form(""),
    cpu: int = Form(0),
    cores_per_socket: int = Form(0),
    memory_mb: int = Form(0),
    annotation: str = Form(""),
    session: HostSession = Depends(current_session),
):
    _handle(
        request,
        session,
        "vm.reconfigure",
        moid,
        vm_api.reconfigure_vm,
        session,
        moid,
        name=name or None,
        cpu=cpu or None,
        cores_per_socket=cores_per_socket or None,
        memory_mb=memory_mb or None,
        annotation=annotation,
    )
    return redirect("/vms/%s" % moid)


@router.post("/{moid}/delete")
def delete(
    request: Request,
    moid: str,
    confirm: str = Form(""),
    mode: str = Form("delete"),
    session: HostSession = Depends(current_session),
):
    if confirm.strip().lower() != "delete":
        flash(request, 'Type "delete" to confirm removing this virtual machine.', "warning")
        return redirect("/vms/%s" % moid)

    if mode == "unregister":
        _handle(request, session, "vm.unregister", moid, vm_api.unregister_vm, session, moid)
    else:
        _handle(request, session, "vm.delete", moid, vm_api.delete_vm, session, moid)
    return redirect("/vms")


@router.post("/{moid}/clone")
def clone(
    request: Request,
    moid: str,
    new_name: str = Form(...),
    power_on: str = Form(""),
    session: HostSession = Depends(current_session),
):
    _handle(
        request, session, "vm.clone", moid, vm_api.clone_vm, session, moid, new_name, bool(power_on)
    )
    return redirect("/vms")


# ------------------------------------------------------------------- hardware

@router.post("/{moid}/disk/add")
def disk_add(
    request: Request,
    moid: str,
    size_gb: int = Form(...),
    provisioning: str = Form("thin"),
    datastore: str = Form(""),
    session: HostSession = Depends(current_session),
):
    _handle(
        request,
        session,
        "vm.disk.add",
        moid,
        vm_api.add_disk,
        session,
        moid,
        size_gb,
        provisioning == "thin",
        datastore,
    )
    return redirect("/vms/%s" % moid)


@router.post("/{moid}/disk/resize")
def disk_resize(
    request: Request,
    moid: str,
    device_key: int = Form(...),
    size_gb: int = Form(...),
    session: HostSession = Depends(current_session),
):
    _handle(
        request, session, "vm.disk.resize", moid, vm_api.resize_disk, session, moid, device_key, size_gb
    )
    return redirect("/vms/%s" % moid)


@router.post("/{moid}/disk/remove")
def disk_remove(
    request: Request,
    moid: str,
    device_key: int = Form(...),
    delete_files: str = Form(""),
    session: HostSession = Depends(current_session),
):
    _handle(
        request,
        session,
        "vm.disk.remove",
        moid,
        vm_api.remove_disk,
        session,
        moid,
        device_key,
        bool(delete_files),
    )
    return redirect("/vms/%s" % moid)


@router.post("/{moid}/nic/add")
def nic_add(
    request: Request,
    moid: str,
    network: str = Form(...),
    nic_type: str = Form("vmxnet3"),
    session: HostSession = Depends(current_session),
):
    _handle(request, session, "vm.nic.add", moid, vm_api.add_nic, session, moid, network, nic_type)
    return redirect("/vms/%s" % moid)


@router.post("/{moid}/nic/edit")
def nic_edit(
    request: Request,
    moid: str,
    device_key: int = Form(...),
    network: str = Form(""),
    connected: str = Form(""),
    session: HostSession = Depends(current_session),
):
    _handle(
        request,
        session,
        "vm.nic.edit",
        moid,
        vm_api.edit_nic,
        session,
        moid,
        device_key,
        network,
        bool(connected),
    )
    return redirect("/vms/%s" % moid)


@router.post("/{moid}/nic/remove")
def nic_remove(
    request: Request,
    moid: str,
    device_key: int = Form(...),
    session: HostSession = Depends(current_session),
):
    _handle(request, session, "vm.nic.remove", moid, vm_api.remove_nic, session, moid, device_key)
    return redirect("/vms/%s" % moid)


@router.post("/{moid}/cdrom")
def cdrom(
    request: Request,
    moid: str,
    device_key: int = Form(...),
    iso_path: str = Form(""),
    session: HostSession = Depends(current_session),
):
    _handle(
        request, session, "vm.cdrom", moid, vm_api.mount_iso, session, moid, device_key, iso_path
    )
    return redirect("/vms/%s" % moid)


# ------------------------------------------------------------------ snapshots

@router.post("/{moid}/snapshot/create")
def snapshot_create(
    request: Request,
    moid: str,
    name: str = Form(...),
    description: str = Form(""),
    memory: str = Form(""),
    quiesce: str = Form(""),
    session: HostSession = Depends(current_session),
):
    _handle(
        request,
        session,
        "vm.snapshot.create",
        moid,
        vm_api.create_snapshot,
        session,
        moid,
        name,
        description,
        bool(memory),
        bool(quiesce),
    )
    return redirect("/vms/%s" % moid)


@router.post("/{moid}/snapshot/revert")
def snapshot_revert(
    request: Request,
    moid: str,
    snapshot_id: int = Form(...),
    session: HostSession = Depends(current_session),
):
    _handle(
        request, session, "vm.snapshot.revert", moid, vm_api.revert_snapshot, session, moid, snapshot_id
    )
    return redirect("/vms/%s" % moid)


@router.post("/{moid}/snapshot/delete")
def snapshot_delete(
    request: Request,
    moid: str,
    snapshot_id: int = Form(...),
    children: str = Form(""),
    session: HostSession = Depends(current_session),
):
    _handle(
        request,
        session,
        "vm.snapshot.delete",
        moid,
        vm_api.delete_snapshot,
        session,
        moid,
        snapshot_id,
        bool(children),
    )
    return redirect("/vms/%s" % moid)


@router.post("/{moid}/snapshot/delete-all")
def snapshot_delete_all(
    request: Request, moid: str, session: HostSession = Depends(current_session)
):
    _handle(
        request, session, "vm.snapshot.delete_all", moid, vm_api.delete_all_snapshots, session, moid
    )
    return redirect("/vms/%s" % moid)


@router.post("/{moid}/answer")
def answer(
    request: Request,
    moid: str,
    question_id: str = Form(...),
    choice: str = Form(...),
    session: HostSession = Depends(current_session),
):
    _handle(
        request, session, "vm.answer", moid, vm_api.answer_question, session, moid, question_id, choice
    )
    return redirect("/vms/%s" % moid)


@router.get("/{moid}/console")
def console(request: Request, moid: str, session: HostSession = Depends(current_session)):
    try:
        ticket = vm_api.console_ticket(session, moid)
    except ESXiError as exc:
        flash(request, str(exc), "danger")
        return redirect("/vms/%s" % moid)
    return render(request, "vms/console.html", {"console": ticket, "active": "vms"})


@router.get("/{moid}/metrics")
def metrics_page(request: Request, moid: str, session: HostSession = Depends(current_session)):
    try:
        detail = vm_api.vm_detail(session, moid)
    except ESXiError as exc:
        flash(request, str(exc), "danger")
        return redirect("/vms")
    return render(
        request,
        "vms/metrics.html",
        {
            "vm": detail,
            "metrics": perf_api.vm_metrics(session, moid, samples=30),
            "active": "vms",
        },
    )
