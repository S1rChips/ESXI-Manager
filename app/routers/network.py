"""Networking pages: switches, port groups, adapters, and traffic shaping."""
from __future__ import annotations

from fastapi import APIRouter, Depends, Form, Request

from ..deps import current_session, flash, redirect, render
from ..esxi import network as net_api
from ..esxi import perf as perf_api
from ..esxi.connection import ESXiError, HostSession
from ..models import log_activity

router = APIRouter(prefix="/network")


def _handle(request: Request, session: HostSession, action: str, target: str, fn, *args, **kwargs):
    try:
        message = fn(*args, **kwargs)
        log_activity(session.address, session.username, action, target, "ok", message)
        flash(request, message)
    except ESXiError as exc:
        log_activity(session.address, session.username, action, target, "error", str(exc))
        flash(request, str(exc), "danger")
    except Exception as exc:
        log_activity(session.address, session.username, action, target, "error", repr(exc))
        flash(request, "Unexpected failure: %s" % exc, "danger")


def _checkbox(value: str) -> bool:
    return value.lower() in ("1", "true", "on", "yes")


def _tristate(value: str) -> bool | None:
    """Radio groups that offer accept / reject / inherit."""
    if value == "inherit" or value == "":
        return None
    return value in ("accept", "true", "1", "on")


@router.get("")
def network_page(request: Request, session: HostSession = Depends(current_session)):
    return render(
        request,
        "network/index.html",
        {
            "vswitches": net_api.list_vswitches(session),
            "portgroups": net_api.list_portgroups(session),
            "pnics": net_api.list_physical_nics(session),
            "vmkernels": net_api.list_vmkernel_adapters(session),
            "dns": net_api.dns_and_routing(session),
            "active": "network",
        },
    )


@router.get("/traffic")
def traffic_page(request: Request, session: HostSession = Depends(current_session)):
    return render(
        request,
        "network/traffic.html",
        {
            "portgroups": net_api.list_portgroups(session),
            "vswitches": net_api.list_vswitches(session),
            "overview": perf_api.traffic_overview(session, samples=15),
            "active": "traffic",
        },
    )


# --------------------------------------------------------------------- vSwitch

@router.post("/vswitch/create")
def vswitch_create(
    request: Request,
    name: str = Form(...),
    num_ports: int = Form(128),
    mtu: int = Form(1500),
    uplinks: list[str] = Form([]),
    session: HostSession = Depends(current_session),
):
    _handle(
        request,
        session,
        "vswitch.create",
        name,
        net_api.create_vswitch,
        session,
        name,
        num_ports,
        mtu,
        [u for u in uplinks if u],
    )
    return redirect("/network")


@router.post("/vswitch/update")
def vswitch_update(
    request: Request,
    name: str = Form(...),
    num_ports: int = Form(0),
    mtu: int = Form(0),
    uplinks: list[str] = Form([]),
    session: HostSession = Depends(current_session),
):
    _handle(
        request,
        session,
        "vswitch.update",
        name,
        net_api.update_vswitch,
        session,
        name,
        num_ports or None,
        mtu or None,
        [u for u in uplinks if u],
    )
    return redirect("/network")


@router.post("/vswitch/delete")
def vswitch_delete(
    request: Request, name: str = Form(...), session: HostSession = Depends(current_session)
):
    _handle(request, session, "vswitch.delete", name, net_api.delete_vswitch, session, name)
    return redirect("/network")


@router.post("/vswitch/shaping")
def vswitch_shaping(
    request: Request,
    name: str = Form(...),
    enabled: str = Form(""),
    average_mbps: float = Form(0),
    peak_mbps: float = Form(0),
    burst_mb: float = Form(0),
    next_url: str = Form("/network"),
    session: HostSession = Depends(current_session),
):
    _handle(
        request,
        session,
        "vswitch.shaping",
        name,
        net_api.set_vswitch_shaping,
        session,
        name,
        _checkbox(enabled),
        average_mbps,
        peak_mbps,
        burst_mb,
    )
    return redirect(next_url)


# ------------------------------------------------------------------ port group

@router.post("/portgroup/create")
def portgroup_create(
    request: Request,
    name: str = Form(...),
    vswitch: str = Form(...),
    vlan_id: int = Form(0),
    session: HostSession = Depends(current_session),
):
    _handle(
        request,
        session,
        "portgroup.create",
        name,
        net_api.create_portgroup,
        session,
        name,
        vswitch,
        vlan_id,
    )
    return redirect("/network")


@router.post("/portgroup/update")
def portgroup_update(
    request: Request,
    name: str = Form(...),
    new_name: str = Form(""),
    vlan_id: int = Form(None),
    session: HostSession = Depends(current_session),
):
    _handle(
        request,
        session,
        "portgroup.update",
        name,
        net_api.update_portgroup,
        session,
        name,
        new_name,
        vlan_id,
    )
    return redirect("/network")


@router.post("/portgroup/delete")
def portgroup_delete(
    request: Request, name: str = Form(...), session: HostSession = Depends(current_session)
):
    _handle(request, session, "portgroup.delete", name, net_api.delete_portgroup, session, name)
    return redirect("/network")


@router.post("/portgroup/shaping")
def portgroup_shaping(
    request: Request,
    name: str = Form(...),
    enabled: str = Form(""),
    average_mbps: float = Form(0),
    peak_mbps: float = Form(0),
    burst_mb: float = Form(0),
    inherit: str = Form(""),
    next_url: str = Form("/network/traffic"),
    session: HostSession = Depends(current_session),
):
    _handle(
        request,
        session,
        "portgroup.shaping",
        name,
        net_api.set_portgroup_shaping,
        session,
        name,
        _checkbox(enabled),
        average_mbps,
        peak_mbps,
        burst_mb,
        _checkbox(inherit),
    )
    return redirect(next_url)


@router.post("/portgroup/security")
def portgroup_security(
    request: Request,
    name: str = Form(...),
    promiscuous: str = Form("inherit"),
    mac_changes: str = Form("inherit"),
    forged_transmits: str = Form("inherit"),
    session: HostSession = Depends(current_session),
):
    _handle(
        request,
        session,
        "portgroup.security",
        name,
        net_api.set_portgroup_security,
        session,
        name,
        _tristate(promiscuous),
        _tristate(mac_changes),
        _tristate(forged_transmits),
    )
    return redirect("/network")


@router.post("/portgroup/teaming")
def portgroup_teaming(
    request: Request,
    name: str = Form(...),
    policy: str = Form(""),
    active: list[str] = Form([]),
    standby: list[str] = Form([]),
    notify: str = Form(""),
    failback: str = Form(""),
    session: HostSession = Depends(current_session),
):
    _handle(
        request,
        session,
        "portgroup.teaming",
        name,
        net_api.set_portgroup_teaming,
        session,
        name,
        policy,
        [a for a in active if a],
        [s for s in standby if s],
        _checkbox(notify),
        _checkbox(failback),
    )
    return redirect("/network")
