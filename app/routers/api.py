"""JSON endpoints that the live charts and auto-refreshing tables poll."""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query

from ..deps import api_session
from ..esxi import host as host_api
from ..esxi import network as net_api
from ..esxi import perf as perf_api
from ..esxi import storage as storage_api
from ..esxi import vms as vm_api
from ..esxi.connection import ESXiError, HostSession

router = APIRouter(prefix="/api")


def _guard(fn, *args, **kwargs):
    try:
        return fn(*args, **kwargs)
    except ESXiError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/summary")
def api_summary(session: HostSession = Depends(api_session)):
    return _guard(host_api.host_summary, session)


@router.get("/vms")
def api_vms(session: HostSession = Depends(api_session)):
    return {"vms": _guard(vm_api.list_vms, session)}


@router.get("/vms/{moid}")
def api_vm(moid: str, session: HostSession = Depends(api_session)):
    return _guard(vm_api.vm_detail, session, moid)


@router.get("/vms/{moid}/metrics")
def api_vm_metrics(
    moid: str,
    samples: int = Query(30, ge=1, le=180),
    session: HostSession = Depends(api_session),
):
    return _guard(perf_api.vm_metrics, session, moid, samples)


@router.get("/metrics/host")
def api_host_metrics(
    samples: int = Query(30, ge=1, le=180), session: HostSession = Depends(api_session)
):
    return _guard(perf_api.host_metrics, session, samples)


@router.get("/traffic")
def api_traffic(
    samples: int = Query(15, ge=1, le=90), session: HostSession = Depends(api_session)
):
    return _guard(perf_api.traffic_overview, session, samples)


@router.get("/network/portgroups")
def api_portgroups(session: HostSession = Depends(api_session)):
    return {"portgroups": _guard(net_api.list_portgroups, session)}


@router.get("/network/vswitches")
def api_vswitches(session: HostSession = Depends(api_session)):
    return {"vswitches": _guard(net_api.list_vswitches, session)}


@router.get("/network/pnics")
def api_pnics(session: HostSession = Depends(api_session)):
    return {"pnics": _guard(net_api.list_physical_nics, session)}


@router.get("/storage/datastores")
def api_datastores(session: HostSession = Depends(api_session)):
    return {"datastores": _guard(storage_api.list_datastores, session)}


@router.get("/storage/isos")
def api_isos(session: HostSession = Depends(api_session)):
    return {"isos": _guard(storage_api.find_isos, session)}


@router.get("/tasks")
def api_tasks(session: HostSession = Depends(api_session)):
    return {
        "tasks": _guard(host_api.recent_tasks, session, 40),
        "events": _guard(host_api.recent_events, session, 40),
    }


@router.get("/counters")
def api_counters(session: HostSession = Depends(api_session)):
    return {"counters": _guard(perf_api.available_counters, session)}
