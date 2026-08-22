"""Host-level facts and operations: hardware, services, firewall, power state."""
from __future__ import annotations

import datetime as dt

from pyVmomi import vim

from .connection import (
    ESXiError,
    HostSession,
    get_host_system,
    get_view,
    wait_for_task,
)


def _uptime_text(seconds: int | None) -> str:
    if not seconds:
        return "unknown"
    delta = dt.timedelta(seconds=int(seconds))
    days, rem = divmod(int(delta.total_seconds()), 86400)
    hours, rem = divmod(rem, 3600)
    minutes = rem // 60
    if days:
        return "%dd %dh %dm" % (days, hours, minutes)
    if hours:
        return "%dh %dm" % (hours, minutes)
    return "%dm" % minutes


def host_summary(session: HostSession) -> dict:
    """Everything the dashboard header needs, in one pass over the host object."""
    host = get_host_system(session)
    summary = host.summary
    hw = summary.hardware
    quick = summary.quickStats
    product = summary.config.product

    cpu_cores = hw.numCpuCores or 1
    cpu_total_mhz = (hw.cpuMhz or 0) * cpu_cores
    cpu_used_mhz = quick.overallCpuUsage or 0
    mem_total = hw.memorySize or 0
    mem_used = (quick.overallMemoryUsage or 0) * 1024 * 1024

    datastores = []
    ds_capacity = ds_free = 0
    for ds in host.datastore:
        info = ds.summary
        ds_capacity += info.capacity or 0
        ds_free += info.freeSpace or 0
        datastores.append(
            {
                "name": info.name,
                "type": info.type,
                "capacity": info.capacity or 0,
                "free": info.freeSpace or 0,
                "accessible": bool(info.accessible),
            }
        )

    vms = get_view(session, vim.VirtualMachine)
    powered_on = sum(
        1 for vm in vms if vm.runtime.powerState == vim.VirtualMachinePowerState.poweredOn
    )

    return {
        "name": summary.config.name,
        "address": session.address,
        "username": session.username,
        "product": product.fullName,
        "version": product.version,
        "build": product.build,
        "vendor": hw.vendor,
        "model": hw.model,
        "cpu_model": hw.cpuModel,
        "cpu_packages": hw.numCpuPkgs,
        "cpu_cores": cpu_cores,
        "cpu_threads": hw.numCpuThreads,
        "cpu_mhz": hw.cpuMhz,
        "cpu_total_mhz": cpu_total_mhz,
        "cpu_used_mhz": cpu_used_mhz,
        "cpu_percent": round(cpu_used_mhz / cpu_total_mhz * 100, 1) if cpu_total_mhz else 0,
        "mem_total": mem_total,
        "mem_used": mem_used,
        "mem_percent": round(mem_used / mem_total * 100, 1) if mem_total else 0,
        "nics": hw.numNics,
        "hbas": hw.numHBAs,
        "uptime": _uptime_text(quick.uptime),
        "uptime_seconds": quick.uptime or 0,
        "power_state": str(summary.runtime.powerState),
        "connection_state": str(summary.runtime.connectionState),
        "in_maintenance": bool(summary.runtime.inMaintenanceMode),
        "boot_time": host.runtime.bootTime,
        "vm_total": len(vms),
        "vm_powered_on": powered_on,
        "vm_powered_off": len(vms) - powered_on,
        "datastores": datastores,
        "ds_capacity": ds_capacity,
        "ds_free": ds_free,
        "ds_percent": round((ds_capacity - ds_free) / ds_capacity * 100, 1)
        if ds_capacity
        else 0,
    }


# ----------------------------------------------------------------- services

def list_services(session: HostSession) -> list[dict]:
    host = get_host_system(session)
    service_system = host.configManager.serviceSystem
    if service_system is None:
        return []
    out = []
    for svc in service_system.serviceInfo.service:
        out.append(
            {
                "key": svc.key,
                "label": svc.label,
                "running": bool(svc.running),
                "policy": svc.policy,
                "required": bool(svc.required),
                "ruleset": list(svc.ruleset or []),
            }
        )
    return sorted(out, key=lambda s: s["label"].lower())


def control_service(session: HostSession, key: str, action: str) -> str:
    host = get_host_system(session)
    system = host.configManager.serviceSystem
    if system is None:
        raise ESXiError("This host does not expose a service manager.")

    actions = {
        "start": system.StartService,
        "stop": system.StopService,
        "restart": system.RestartService,
    }
    if action in actions:
        session.run(actions[action], id=key)
        return "Service '%s' %sed." % (key, action.rstrip("e"))
    if action in ("on", "off", "automatic"):
        policy = {"on": "on", "off": "off", "automatic": "automatic"}[action]
        session.run(system.UpdateServicePolicy, id=key, policy=policy)
        return "Startup policy for '%s' set to %s." % (key, policy)
    raise ESXiError("Unknown service action '%s'." % action)


# ----------------------------------------------------------------- firewall

def list_firewall_rules(session: HostSession) -> list[dict]:
    host = get_host_system(session)
    fw = host.configManager.firewallSystem
    if fw is None:
        return []
    out = []
    for rule in fw.firewallInfo.ruleset:
        allowed = rule.allowedHosts
        out.append(
            {
                "key": rule.key,
                "label": rule.label,
                "enabled": bool(rule.enabled),
                "required": bool(rule.required),
                "all_ip": bool(allowed.allIp) if allowed else True,
                "ip_list": list(allowed.ipAddress or []) if allowed else [],
                "networks": [
                    "%s/%s" % (n.network, n.prefixLength)
                    for n in (allowed.ipNetwork or [])
                ]
                if allowed
                else [],
                "ports": [
                    {
                        "port": r.port,
                        "end_port": r.endPort,
                        "direction": str(r.direction),
                        "protocol": r.protocol,
                    }
                    for r in (rule.rule or [])
                ],
            }
        )
    return sorted(out, key=lambda r: r["label"].lower())


def set_firewall_ruleset(session: HostSession, key: str, enabled: bool) -> str:
    host = get_host_system(session)
    fw = host.configManager.firewallSystem
    if fw is None:
        raise ESXiError("This host does not expose a firewall manager.")
    if enabled:
        session.run(fw.EnableRuleset, id=key)
    else:
        session.run(fw.DisableRuleset, id=key)
    return "Firewall ruleset '%s' %s." % (key, "enabled" if enabled else "disabled")


# ------------------------------------------------------------- power / mode

def set_maintenance_mode(session: HostSession, enable: bool) -> str:
    host = get_host_system(session)
    if enable:
        task = session.run(host.EnterMaintenanceMode, timeout=0)
    else:
        task = session.run(host.ExitMaintenanceMode, timeout=0)
    wait_for_task(session, task)
    return "Host %s maintenance mode." % ("entered" if enable else "exited")


def power_action(session: HostSession, action: str, force: bool = False) -> str:
    host = get_host_system(session)
    if action == "reboot":
        session.run(host.RebootHost_Task, force=force)
        return "Reboot command sent to the host."
    if action == "shutdown":
        session.run(host.ShutdownHost_Task, force=force)
        return "Shutdown command sent to the host."
    raise ESXiError("Unknown host power action '%s'." % action)


# ---------------------------------------------------------------- ntp / time

def get_time_config(session: HostSession) -> dict:
    host = get_host_system(session)
    date_time = host.configManager.dateTimeSystem
    if date_time is None:
        return {"servers": [], "current_time": None, "timezone": ""}
    cfg = date_time.dateTimeInfo
    return {
        "servers": list(cfg.ntpConfig.server) if cfg.ntpConfig else [],
        "current_time": session.run(session.si.CurrentTime),
        "timezone": cfg.timeZone.name if cfg.timeZone else "",
    }


def set_ntp_servers(session: HostSession, servers: list[str]) -> str:
    host = get_host_system(session)
    date_time = host.configManager.dateTimeSystem
    if date_time is None:
        raise ESXiError("This host does not expose a time manager.")
    config = vim.HostDateTimeConfig(ntpConfig=vim.HostNtpConfig(server=servers))
    session.run(date_time.UpdateDateTimeConfig, config=config)
    return "NTP servers updated to: %s" % (", ".join(servers) or "(none)")


# ------------------------------------------------------------ tasks & events

def recent_tasks(session: HostSession, limit: int = 40) -> list[dict]:
    content = session.content
    task_manager = content.taskManager
    if task_manager is None:
        return []
    out = []
    for task in (task_manager.recentTask or [])[-limit:]:
        try:
            info = task.info
        except Exception:
            continue
        out.append(
            {
                "key": info.key,
                "name": (info.descriptionId or "").split(".")[-1],
                "description": info.descriptionId,
                "entity": info.entityName,
                "state": str(info.state),
                "progress": info.progress or (100 if str(info.state) == "success" else 0),
                "queued": info.queueTime,
                "started": info.startTime,
                "completed": info.completeTime,
                "user": info.reason.userName
                if isinstance(info.reason, vim.TaskReasonUser)
                else "system",
                "error": getattr(info.error, "msg", "") if info.error else "",
            }
        )
    return list(reversed(out))


def recent_events(session: HostSession, limit: int = 60) -> list[dict]:
    content = session.content
    event_manager = content.eventManager
    if event_manager is None:
        return []
    spec = vim.event.EventFilterSpec()
    collector = session.run(event_manager.CreateCollectorForEvents, filter=spec)
    try:
        collector.SetCollectorPageSize(limit)
        events = list(collector.latestPage or [])
    finally:
        try:
            collector.DestroyCollector()
        except Exception:
            pass

    out = []
    for ev in events:
        out.append(
            {
                "key": ev.key,
                "type": type(ev).__name__,
                "time": ev.createdTime,
                "user": ev.userName or "system",
                "message": (ev.fullFormattedMessage or "").strip(),
                "severity": _event_severity(type(ev).__name__),
            }
        )
    return list(reversed(out))


def _event_severity(type_name: str) -> str:
    lowered = type_name.lower()
    if "error" in lowered or "fail" in lowered:
        return "error"
    if "warning" in lowered or "alarm" in lowered:
        return "warning"
    return "info"
