"""Pick a free IP address on a subnet.

Two sources are combined: addresses ESXi already knows about (VM guest data and
the host's own VMkernel adapters), and a live probe of the subnet. The probe is
what catches physical machines and VMs whose tools are not reporting.
"""
from __future__ import annotations

import ipaddress
import socket
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor

from pyVmomi import vim

from .connection import ESXiError, HostSession, get_host_system, get_view

PROBE_PORTS = (22, 80, 443, 445, 3389)


def known_addresses(session: HostSession) -> set[str]:
    """Every address the host can already account for."""
    used: set[str] = set()

    for vm in get_view(session, vim.VirtualMachine):
        try:
            guest = vm.guest
            if not guest:
                continue
            if guest.ipAddress:
                used.add(guest.ipAddress)
            for nic in (guest.net or []):
                if not nic.ipConfig:
                    continue
                for addr in (nic.ipConfig.ipAddress or []):
                    used.add(addr.ipAddress)
        except Exception:
            continue

    try:
        host = get_host_system(session)
        for vnic in (host.config.network.vnic or []):
            if vnic.spec.ip and vnic.spec.ip.ipAddress:
                used.add(vnic.spec.ip.ipAddress)
        route = host.config.network.ipRouteConfig
        if route and route.defaultGateway:
            used.add(route.defaultGateway)
    except Exception:
        pass

    return {ip for ip in used if ip and ":" not in ip}


def _ping(ip: str, timeout_ms: int = 400) -> bool:
    """True if something answers ICMP at this address."""
    if sys.platform == "win32":
        cmd = ["ping", "-n", "1", "-w", str(timeout_ms), ip]
    else:
        cmd = ["ping", "-c", "1", "-W", str(max(1, timeout_ms // 1000)), ip]
    try:
        result = subprocess.run(
            cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            timeout=(timeout_ms / 1000) + 2,
        )
        return result.returncode == 0
    except (subprocess.TimeoutExpired, OSError):
        return False


def _tcp_probe(ip: str, timeout: float = 0.35) -> bool:
    """Some hosts drop ICMP but still answer on a common port."""
    for port in PROBE_PORTS:
        try:
            with socket.create_connection((ip, port), timeout=timeout):
                return True
        except OSError:
            continue
    return False


def is_in_use(ip: str, deep: bool = False) -> bool:
    if _ping(ip):
        return True
    return _tcp_probe(ip) if deep else False


def scan_subnet(
    cidr: str,
    session: HostSession | None = None,
    limit: int = 256,
    deep: bool = False,
) -> dict:
    """Report which addresses in `cidr` are free, in use, or reserved."""
    try:
        network = ipaddress.ip_network(cidr, strict=False)
    except ValueError as exc:
        raise ESXiError("'%s' is not a valid subnet in CIDR form." % cidr) from exc
    if network.version != 4:
        raise ESXiError("Only IPv4 subnets are supported.")
    if network.num_addresses > 65536:
        raise ESXiError("That subnet is too large to scan. Use /16 or smaller.")

    reserved = known_addresses(session) if session else set()
    candidates = [str(ip) for ip in network.hosts()][:limit]

    with ThreadPoolExecutor(max_workers=64) as pool:
        alive = list(pool.map(lambda ip: is_in_use(ip, deep), candidates))

    rows = []
    for ip, in_use in zip(candidates, alive):
        if ip in reserved:
            state = "reserved"
        elif in_use:
            state = "in-use"
        else:
            state = "free"
        rows.append({"ip": ip, "state": state})

    return {
        "cidr": str(network),
        "prefix": network.prefixlen,
        "netmask": str(network.netmask),
        "scanned": len(rows),
        "free": [r["ip"] for r in rows if r["state"] == "free"],
        "addresses": rows,
    }


def next_free_ip(
    cidr: str,
    session: HostSession | None = None,
    skip: list[str] | None = None,
    gateway: str = "",
    deep: bool = True,
) -> str:
    """The first address in `cidr` that nothing responds on and nothing claims."""
    try:
        network = ipaddress.ip_network(cidr, strict=False)
    except ValueError as exc:
        raise ESXiError("'%s' is not a valid subnet in CIDR form." % cidr) from exc

    reserved = known_addresses(session) if session else set()
    reserved.update(skip or [])
    if gateway:
        reserved.add(gateway)

    for candidate in network.hosts():
        ip = str(candidate)
        if ip in reserved:
            continue
        if not is_in_use(ip, deep=deep):
            return ip

    raise ESXiError(
        "No free address was found in %s. Every host in the range answered or is "
        "already assigned." % cidr
    )


def suggest_subnet(session: HostSession) -> dict:
    """Default the form to the network the host's management interface is on."""
    try:
        host = get_host_system(session)
        route = host.config.network.ipRouteConfig
        gateway = route.defaultGateway if route else ""
        for vnic in (host.config.network.vnic or []):
            ip_cfg = vnic.spec.ip
            if not ip_cfg or not ip_cfg.ipAddress or ip_cfg.ipAddress.startswith("169.254"):
                continue
            interface = ipaddress.ip_interface(
                "%s/%s" % (ip_cfg.ipAddress, ip_cfg.subnetMask or "255.255.255.0")
            )
            return {
                "cidr": str(interface.network),
                "prefix": interface.network.prefixlen,
                "gateway": gateway,
                "host_ip": ip_cfg.ipAddress,
            }
    except Exception:
        pass
    return {"cidr": "", "prefix": 24, "gateway": "", "host_ip": ""}
