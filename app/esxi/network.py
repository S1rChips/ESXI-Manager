"""Host networking: vSwitches, port groups, VMkernel/physical adapters, and
the traffic-shaping policies that actually cap bandwidth per port group.

ESXi expresses shaping in kilobits per second. The UI works in megabits and
converts here, because Kbps values in the thousands are easy to fat-finger.
"""
from __future__ import annotations

from pyVmomi import vim

from .connection import ESXiError, HostSession, get_host_system, get_view


def _network_system(session: HostSession):
    host = get_host_system(session)
    system = host.configManager.networkSystem
    if system is None:
        raise ESXiError("This host does not expose a network manager.")
    return host, system


def _shaping_dict(policy) -> dict:
    """Normalise a HostNetworkTrafficShapingPolicy into template-friendly values."""
    if policy is None or policy.enabled is None:
        return {
            "enabled": False,
            "inherited": True,
            "average_kbps": 0,
            "peak_kbps": 0,
            "burst_bytes": 0,
            "average_mbps": 0,
            "peak_mbps": 0,
            "burst_mb": 0,
        }
    average = policy.averageBandwidth or 0
    peak = policy.peakBandwidth or 0
    burst = policy.burstSize or 0
    return {
        "enabled": bool(policy.enabled),
        "inherited": False,
        "average_kbps": average,
        "peak_kbps": peak,
        "burst_bytes": burst,
        "average_mbps": round(average / 1000, 3),
        "peak_mbps": round(peak / 1000, 3),
        "burst_mb": round(burst / 1024 / 1024, 3),
    }


def _security_dict(policy) -> dict:
    if policy is None:
        return {"promiscuous": None, "mac_changes": None, "forged_transmits": None}
    return {
        "promiscuous": policy.allowPromiscuous,
        "mac_changes": policy.macChanges,
        "forged_transmits": policy.forgedTransmits,
    }


def _teaming_dict(policy) -> dict:
    if policy is None:
        return {"policy": "", "active": [], "standby": [], "failback": None, "notify": None}
    order = policy.nicOrder
    return {
        "policy": policy.policy or "",
        "active": list(order.activeNic or []) if order else [],
        "standby": list(order.standbyNic or []) if order else [],
        "failback": policy.rollingOrder is False if policy.rollingOrder is not None else None,
        "notify": policy.notifySwitches,
    }


# ------------------------------------------------------------------ read side

def list_vswitches(session: HostSession) -> list[dict]:
    host, _ = _network_system(session)
    network_info = host.config.network
    out = []
    for sw in (network_info.vswitch or []):
        spec = sw.spec
        policy = spec.policy if spec else None
        out.append(
            {
                "name": sw.name,
                "key": sw.key,
                "ports": spec.numPorts if spec else 0,
                "ports_available": sw.numPortsAvailable,
                "mtu": spec.mtu if spec else 1500,
                "uplinks": list(sw.pnic or []),
                "uplink_names": [p.split("-")[-1] for p in (sw.pnic or [])],
                "portgroups": [p.split("-", 2)[-1] for p in (sw.portgroup or [])],
                "shaping": _shaping_dict(policy.shapingPolicy if policy else None),
                "security": _security_dict(policy.security if policy else None),
                "teaming": _teaming_dict(policy.nicTeaming if policy else None),
            }
        )
    return sorted(out, key=lambda s: s["name"])


def list_portgroups(session: HostSession) -> list[dict]:
    host, _ = _network_system(session)
    network_info = host.config.network

    # Count how many powered-on VMs sit on each port group, for the traffic view.
    usage: dict[str, int] = {}
    for vm in get_view(session, vim.VirtualMachine):
        try:
            for dev in vm.config.hardware.device:
                if isinstance(dev, vim.vm.device.VirtualEthernetCard):
                    name = getattr(dev.backing, "deviceName", "")
                    if name:
                        usage[name] = usage.get(name, 0) + 1
        except Exception:
            continue

    out = []
    for pg in (network_info.portgroup or []):
        spec = pg.spec
        policy = spec.policy if spec else None
        out.append(
            {
                "name": spec.name,
                "key": pg.key,
                "vswitch": spec.vswitchName,
                "vlan": spec.vlanId if spec.vlanId is not None else 0,
                "vlan_label": _vlan_label(spec.vlanId),
                "vm_count": usage.get(spec.name, 0),
                "shaping": _shaping_dict(policy.shapingPolicy if policy else None),
                "security": _security_dict(policy.security if policy else None),
                "teaming": _teaming_dict(policy.nicTeaming if policy else None),
                "ports": [p.key for p in (pg.port or [])],
            }
        )
    return sorted(out, key=lambda p: (p["vswitch"], p["name"]))


def _vlan_label(vlan_id) -> str:
    if vlan_id in (None, 0):
        return "None (0)"
    if vlan_id == 4095:
        return "All (4095, trunk)"
    return str(vlan_id)


def list_physical_nics(session: HostSession) -> list[dict]:
    host, _ = _network_system(session)
    out = []
    for pnic in (host.config.network.pnic or []):
        spec = pnic.linkSpeed
        out.append(
            {
                "device": pnic.device,
                "driver": pnic.driver,
                "mac": pnic.mac,
                "pci": pnic.pci,
                "link_up": spec is not None,
                "speed_mb": spec.speedMb if spec else 0,
                "duplex": ("Full" if spec and spec.duplex else "Half") if spec else "",
                "auto_negotiate": bool(pnic.autoNegotiateSupported),
                "wake_on_lan": bool(pnic.wakeOnLanSupported),
            }
        )
    return sorted(out, key=lambda n: n["device"])


def list_vmkernel_adapters(session: HostSession) -> list[dict]:
    host, _ = _network_system(session)
    out = []
    for vnic in (host.config.network.vnic or []):
        ip = vnic.spec.ip
        out.append(
            {
                "device": vnic.device,
                "portgroup": vnic.portgroup,
                "mac": vnic.spec.mac,
                "mtu": vnic.spec.mtu,
                "dhcp": bool(ip.dhcp) if ip else False,
                "ip": (ip.ipAddress if ip else "") or "",
                "netmask": (ip.subnetMask if ip else "") or "",
                "ipv6": [a.ipAddress for a in (ip.ipV6Config.ipV6Address or [])]
                if ip and ip.ipV6Config
                else [],
            }
        )
    return sorted(out, key=lambda v: v["device"])


def dns_and_routing(session: HostSession) -> dict:
    host, _ = _network_system(session)
    network_info = host.config.network
    dns = network_info.dnsConfig
    route = network_info.ipRouteConfig
    return {
        "hostname": dns.hostName if dns else "",
        "domain": dns.domainName if dns else "",
        "dhcp_dns": bool(dns.dhcp) if dns else False,
        "nameservers": list(dns.address or []) if dns else [],
        "search_domains": list(dns.searchDomain or []) if dns else [],
        "default_gateway": route.defaultGateway if route else "",
        "gateway_v6": route.ipV6DefaultGateway if route else "",
    }


# --------------------------------------------------------------- vSwitch CRUD

def create_vswitch(
    session: HostSession, name: str, num_ports: int = 128, mtu: int = 1500, uplinks: list[str] | None = None
) -> str:
    _, system = _network_system(session)
    name = name.strip()
    if not name:
        raise ESXiError("Give the virtual switch a name.")

    spec = vim.host.VirtualSwitch.Specification(numPorts=int(num_ports), mtu=int(mtu))
    if uplinks:
        spec.bridge = vim.host.VirtualSwitch.BondBridge(nicDevice=list(uplinks))
    session.run(system.AddVirtualSwitch, vswitchName=name, spec=spec)
    return "Virtual switch '%s' created." % name


def update_vswitch(
    session: HostSession,
    name: str,
    num_ports: int | None = None,
    mtu: int | None = None,
    uplinks: list[str] | None = None,
) -> str:
    host, system = _network_system(session)
    current = None
    for sw in (host.config.network.vswitch or []):
        if sw.name == name:
            current = sw
            break
    if current is None:
        raise ESXiError("Virtual switch '%s' not found." % name)

    spec = current.spec
    if num_ports:
        spec.numPorts = int(num_ports)
    if mtu:
        spec.mtu = int(mtu)
    if uplinks is not None:
        spec.bridge = (
            vim.host.VirtualSwitch.BondBridge(nicDevice=list(uplinks)) if uplinks else None
        )
    session.run(system.UpdateVirtualSwitch, vswitchName=name, spec=spec)
    return "Virtual switch '%s' updated." % name


def delete_vswitch(session: HostSession, name: str) -> str:
    _, system = _network_system(session)
    session.run(system.RemoveVirtualSwitch, vswitchName=name)
    return "Virtual switch '%s' removed." % name


# ------------------------------------------------------------- port group CRUD

def create_portgroup(session: HostSession, name: str, vswitch: str, vlan_id: int = 0) -> str:
    _, system = _network_system(session)
    name = name.strip()
    if not name:
        raise ESXiError("Give the port group a name.")
    if not 0 <= int(vlan_id) <= 4095:
        raise ESXiError("VLAN id must be between 0 and 4095.")

    spec = vim.host.PortGroup.Specification(
        name=name,
        vlanId=int(vlan_id),
        vswitchName=vswitch,
        policy=vim.host.NetworkPolicy(),
    )
    session.run(system.AddPortGroup, portgrp=spec)
    return "Port group '%s' created on %s (VLAN %s)." % (name, vswitch, vlan_id)


def delete_portgroup(session: HostSession, name: str) -> str:
    _, system = _network_system(session)
    session.run(system.RemovePortGroup, pgName=name)
    return "Port group '%s' removed." % name


def _find_portgroup_spec(host, name: str):
    for pg in (host.config.network.portgroup or []):
        if pg.spec.name == name:
            return pg.spec
    raise ESXiError("Port group '%s' not found." % name)


def update_portgroup(
    session: HostSession, name: str, new_name: str = "", vlan_id: int | None = None
) -> str:
    host, system = _network_system(session)
    spec = _find_portgroup_spec(host, name)
    if new_name:
        spec.name = new_name
    if vlan_id is not None:
        if not 0 <= int(vlan_id) <= 4095:
            raise ESXiError("VLAN id must be between 0 and 4095.")
        spec.vlanId = int(vlan_id)
    session.run(system.UpdatePortGroup, pgName=name, portgrp=spec)
    return "Port group '%s' updated." % name


# ----------------------------------------------------------- traffic shaping

def set_portgroup_shaping(
    session: HostSession,
    name: str,
    enabled: bool,
    average_mbps: float = 0,
    peak_mbps: float = 0,
    burst_mb: float = 0,
    inherit: bool = False,
) -> str:
    """Cap the bandwidth of every port in a port group.

    ESXi shapes *outbound* traffic only (guest -> switch) on a standard switch.
    `inherit` clears the override so the port group follows its vSwitch again.
    """
    host, system = _network_system(session)
    spec = _find_portgroup_spec(host, name)

    if spec.policy is None:
        spec.policy = vim.host.NetworkPolicy()

    if inherit:
        spec.policy.shapingPolicy = None
        session.run(system.UpdatePortGroup, pgName=name, portgrp=spec)
        return "Port group '%s' now inherits shaping from its virtual switch." % name

    policy = _build_shaping_policy(enabled, average_mbps, peak_mbps, burst_mb)
    spec.policy.shapingPolicy = policy
    session.run(system.UpdatePortGroup, pgName=name, portgrp=spec)

    if not enabled:
        return "Traffic shaping disabled on port group '%s'." % name
    return (
        "Traffic shaping on '%s': average %.3f Mbit/s, peak %.3f Mbit/s, burst %.3f MB."
        % (name, average_mbps, peak_mbps, burst_mb)
    )


def set_vswitch_shaping(
    session: HostSession,
    name: str,
    enabled: bool,
    average_mbps: float = 0,
    peak_mbps: float = 0,
    burst_mb: float = 0,
) -> str:
    """Set the default shaping policy inherited by every port group on a switch."""
    host, system = _network_system(session)
    current = None
    for sw in (host.config.network.vswitch or []):
        if sw.name == name:
            current = sw
            break
    if current is None:
        raise ESXiError("Virtual switch '%s' not found." % name)

    spec = current.spec
    if spec.policy is None:
        spec.policy = vim.host.NetworkPolicy()
    spec.policy.shapingPolicy = _build_shaping_policy(
        enabled, average_mbps, peak_mbps, burst_mb
    )
    session.run(system.UpdateVirtualSwitch, vswitchName=name, spec=spec)

    if not enabled:
        return "Traffic shaping disabled on virtual switch '%s'." % name
    return (
        "Traffic shaping on '%s': average %.3f Mbit/s, peak %.3f Mbit/s, burst %.3f MB."
        % (name, average_mbps, peak_mbps, burst_mb)
    )


def _build_shaping_policy(
    enabled: bool, average_mbps: float, peak_mbps: float, burst_mb: float
):
    policy = vim.host.NetworkPolicy.TrafficShapingPolicy(enabled=bool(enabled))
    if not enabled:
        return policy

    average_kbps = int(round(float(average_mbps) * 1000))
    peak_kbps = int(round(float(peak_mbps) * 1000))
    burst_bytes = int(round(float(burst_mb) * 1024 * 1024))

    if average_kbps <= 0:
        raise ESXiError("Average bandwidth must be greater than zero to shape traffic.")
    if peak_kbps <= 0:
        peak_kbps = average_kbps
    if peak_kbps < average_kbps:
        raise ESXiError("Peak bandwidth cannot be lower than average bandwidth.")
    if burst_bytes <= 0:
        # ESXi rejects a zero burst; one second of average traffic is the
        # convention the vSphere client uses as a starting point.
        burst_bytes = int(average_kbps * 1000 / 8)

    policy.averageBandwidth = average_kbps
    policy.peakBandwidth = peak_kbps
    policy.burstSize = burst_bytes
    return policy


# ------------------------------------------------------- security & teaming

def set_portgroup_security(
    session: HostSession,
    name: str,
    promiscuous: bool | None,
    mac_changes: bool | None,
    forged_transmits: bool | None,
) -> str:
    host, system = _network_system(session)
    spec = _find_portgroup_spec(host, name)
    if spec.policy is None:
        spec.policy = vim.host.NetworkPolicy()
    spec.policy.security = vim.host.NetworkPolicy.SecurityPolicy(
        allowPromiscuous=promiscuous,
        macChanges=mac_changes,
        forgedTransmits=forged_transmits,
    )
    session.run(system.UpdatePortGroup, pgName=name, portgrp=spec)
    return "Security policy updated on port group '%s'." % name


def set_portgroup_teaming(
    session: HostSession,
    name: str,
    policy: str = "",
    active: list[str] | None = None,
    standby: list[str] | None = None,
    notify: bool | None = None,
    failback: bool | None = None,
) -> str:
    host, system = _network_system(session)
    spec = _find_portgroup_spec(host, name)
    if spec.policy is None:
        spec.policy = vim.host.NetworkPolicy()

    teaming = vim.host.NetworkPolicy.NicTeamingPolicy()
    if policy:
        teaming.policy = policy
    if notify is not None:
        teaming.notifySwitches = bool(notify)
    if failback is not None:
        teaming.rollingOrder = not bool(failback)
    if active is not None or standby is not None:
        teaming.nicOrder = vim.host.NetworkPolicy.NicOrderPolicy(
            activeNic=list(active or []), standbyNic=list(standby or [])
        )
    spec.policy.nicTeaming = teaming
    session.run(system.UpdatePortGroup, pgName=name, portgrp=spec)
    return "Failover and teaming updated on port group '%s'." % name
