"""Render every authenticated page against stubbed ESXi data.

The templates are the part most likely to break without a live host, so this
substitutes realistic fixtures for the pyVmomi layer and asserts each page
renders end to end.
"""
from __future__ import annotations

import datetime as dt
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.deps import api_session, current_session  # noqa: E402
from app.esxi import host as host_api  # noqa: E402
from app.esxi import images as images_api  # noqa: E402
from app.esxi import ipam as ipam_api  # noqa: E402
from app.esxi import network as net_api  # noqa: E402
from app.esxi import perf as perf_api  # noqa: E402
from app.esxi import storage as storage_api  # noqa: E402
from app.esxi import vms as vm_api  # noqa: E402
from app.main import app  # noqa: E402
from app.routers import dashboard as dashboard_router  # noqa: E402
from app.routers import network as network_router  # noqa: E402
from app.routers import storage as storage_router  # noqa: E402
from app.routers import vms as vms_router  # noqa: E402
from app.routers import deploy as deploy_router  # noqa: E402

NOW = dt.datetime(2026, 8, 22, 12, 0, 0, tzinfo=dt.timezone.utc)
MOID = "vm-101"


class FakeSession:
    address = "192.168.1.50"
    port = 443
    username = "root"
    token = "test-token"
    created_at = NOW


# ------------------------------------------------------------------ fixtures

def fake_summary(_session):
    return {
        "name": "esxi-lab.local", "address": "192.168.1.50", "username": "root",
        "product": "VMware ESXi 8.0.2", "version": "8.0.2", "build": "22380479",
        "vendor": "Dell Inc.", "model": "PowerEdge R640", "cpu_model": "Xeon Gold 6130",
        "cpu_packages": 2, "cpu_cores": 32, "cpu_threads": 64, "cpu_mhz": 2100,
        "cpu_total_mhz": 67200, "cpu_used_mhz": 8400, "cpu_percent": 12.5,
        "mem_total": 274877906944, "mem_used": 68719476736, "mem_percent": 25.0,
        "nics": 4, "hbas": 2, "uptime": "12d 4h", "uptime_seconds": 1051200,
        "power_state": "poweredOn", "connection_state": "connected",
        "in_maintenance": False, "boot_time": NOW,
        "vm_total": 2, "vm_powered_on": 1, "vm_powered_off": 1,
        "datastores": [
            {"name": "datastore1", "type": "VMFS", "capacity": 2000000000000,
             "free": 900000000000, "accessible": True}
        ],
        "ds_capacity": 2000000000000, "ds_free": 900000000000, "ds_percent": 55.0,
    }


def fake_services(_s):
    return [{"key": "TSM-SSH", "label": "SSH", "running": True, "policy": "off",
             "required": False, "ruleset": ["sshServer"]}]


def fake_firewall(_s):
    return [{"key": "sshServer", "label": "SSH Server", "enabled": True, "required": False,
             "all_ip": True, "ip_list": [], "networks": [],
             "ports": [{"port": 22, "end_port": 22, "direction": "inbound", "protocol": "tcp"}]}]


def fake_time(_s):
    return {"servers": ["pool.ntp.org"], "current_time": NOW, "timezone": "UTC"}


def fake_tasks(_s, limit=40):
    return [{"key": "task-1", "name": "PowerOnVM", "description": "VirtualMachine.powerOn",
             "entity": "web-01", "state": "success", "progress": 100, "queued": NOW,
             "started": NOW, "completed": NOW, "user": "root", "error": ""}]


def fake_events(_s, limit=60):
    return [{"key": 1, "type": "VmPoweredOnEvent", "time": NOW, "user": "root",
             "message": "web-01 was powered on", "severity": "info"}]


def fake_vm_list(_s):
    return [
        {"moid": MOID, "name": "web-01", "power_state": "poweredOn", "power_label": "Powered on",
         "guest_os": "Ubuntu Linux (64-bit)", "guest_id": "ubuntu64Guest", "cpu": 4,
         "memory_mb": 8192, "provisioned": 64424509440, "used_storage": 32212254720,
         "cpu_usage_mhz": 420, "mem_usage_mb": 3100, "host_mem_mb": 4096, "uptime": 86400,
         "hostname": "web-01", "ip": "192.168.1.101", "tools_status": "toolsOk",
         "tools_running": "guestToolsRunning", "annotation": "", "template": False,
         "vmpath": "[datastore1] web-01/web-01.vmx", "connection_state": "connected",
         "question": False},
        {"moid": "vm-102", "name": "db-01", "power_state": "poweredOff", "power_label": "Powered off",
         "guest_os": "Debian 12 (64-bit)", "guest_id": "debian12_64Guest", "cpu": 2,
         "memory_mb": 4096, "provisioned": 32212254720, "used_storage": 0, "cpu_usage_mhz": 0,
         "mem_usage_mb": 0, "host_mem_mb": 0, "uptime": 0, "hostname": "", "ip": "",
         "tools_status": "", "tools_running": "", "annotation": "", "template": False,
         "vmpath": "[datastore1] db-01/db-01.vmx", "connection_state": "connected",
         "question": False},
    ]


def fake_vm_detail(_s, moid):
    return {
        "moid": moid, "name": "web-01", "power_state": "poweredOn", "power_label": "Powered on",
        "guest_os": "Ubuntu Linux (64-bit)", "guest_id": "ubuntu64Guest",
        "hardware_version": "vmx-20", "uuid": "abc-123", "instance_uuid": "def-456",
        "cpu": 4, "cores_per_socket": 2, "memory_mb": 8192, "annotation": "Front-end web server",
        "vmpath": "[datastore1] web-01/web-01.vmx", "boot_delay": 0, "firmware": "efi",
        "nested_hv": False, "cpu_hotadd": True, "mem_hotadd": True,
        "tools_status": "toolsOk", "tools_version": "12345", "hostname": "web-01",
        "ip": "192.168.1.101",
        "ips": [{"ip": "192.168.1.101", "prefix": 24, "nic": "VM Network"}],
        "cpu_usage_mhz": 420, "mem_usage_mb": 3100, "host_mem_mb": 4096, "uptime": 86400,
        "committed": 32212254720, "uncommitted": 32212254720,
        "disks": [{"key": 2000, "label": "Hard disk 1", "capacity": 64424509440,
                   "capacity_gb": 60.0, "file": "[datastore1] web-01/web-01.vmdk",
                   "thin": True, "mode": "persistent", "datastore": "datastore1",
                   "unit": 0, "controller_key": 1000}],
        "nics": [{"key": 4000, "label": "Network adapter 1", "type": "Vmxnet3",
                  "mac": "00:0c:29:aa:bb:cc", "mac_type": "assigned", "network": "VM Network",
                  "connected": True, "start_connected": True}],
        "controllers": [{"key": 1000, "label": "SCSI controller 0",
                         "type": "ParaVirtualSCSIController", "sharing": "noSharing"}],
        "cdroms": [{"key": 3000, "label": "CD/DVD drive 1", "connected": False, "iso": ""}],
        "other_devices": [],
        "snapshots": [{"id": 1, "name": "Before upgrade", "description": "pre-patch",
                       "created": NOW, "state": "poweredOn", "depth": 0, "is_current": True}],
        "question": None,
    }


def fake_portgroups(_s):
    return [
        {"name": "VM Network", "key": "key-vim.host.PortGroup-VM Network", "vswitch": "vSwitch0",
         "vlan": 0, "vlan_label": "None (0)", "vm_count": 2,
         "shaping": {"enabled": True, "inherited": False, "average_kbps": 100000,
                     "peak_kbps": 200000, "burst_bytes": 12582912, "average_mbps": 100.0,
                     "peak_mbps": 200.0, "burst_mb": 12.0},
         "security": {"promiscuous": False, "mac_changes": True, "forged_transmits": True},
         "teaming": {"policy": "loadbalance_srcid", "active": ["vmnic0"], "standby": [],
                     "failback": True, "notify": True},
         "ports": []},
        {"name": "Management Network", "key": "key-2", "vswitch": "vSwitch0", "vlan": 10,
         "vlan_label": "10", "vm_count": 0,
         "shaping": {"enabled": False, "inherited": True, "average_kbps": 0, "peak_kbps": 0,
                     "burst_bytes": 0, "average_mbps": 0, "peak_mbps": 0, "burst_mb": 0},
         "security": {"promiscuous": False, "mac_changes": False, "forged_transmits": False},
         "teaming": {"policy": "", "active": [], "standby": [], "failback": None, "notify": None},
         "ports": []},
    ]


def fake_vswitches(_s):
    return [{"name": "vSwitch0", "key": "key-vim.host.VirtualSwitch-vSwitch0", "ports": 128,
             "ports_available": 120, "mtu": 1500, "uplinks": ["key-vim.host.PhysicalNic-vmnic0"],
             "uplink_names": ["vmnic0"], "portgroups": ["VM Network", "Management Network"],
             "shaping": {"enabled": False, "inherited": True, "average_kbps": 0, "peak_kbps": 0,
                         "burst_bytes": 0, "average_mbps": 0, "peak_mbps": 0, "burst_mb": 0},
             "security": {"promiscuous": False, "mac_changes": True, "forged_transmits": True},
             "teaming": {"policy": "loadbalance_srcid", "active": ["vmnic0"], "standby": [],
                         "failback": True, "notify": True}}]


def fake_pnics(_s):
    return [{"device": "vmnic0", "driver": "ixgben", "mac": "aa:bb:cc:dd:ee:ff",
             "pci": "0000:01:00.0", "link_up": True, "speed_mb": 10000, "duplex": "Full",
             "auto_negotiate": True, "wake_on_lan": True}]


def fake_vmkernels(_s):
    return [{"device": "vmk0", "portgroup": "Management Network", "mac": "aa:bb:cc:dd:ee:00",
             "mtu": 1500, "dhcp": False, "ip": "192.168.1.50", "netmask": "255.255.255.0",
             "ipv6": []}]


def fake_dns(_s):
    return {"hostname": "esxi-lab", "domain": "local", "dhcp_dns": False,
            "nameservers": ["192.168.1.1"], "search_domains": ["local"],
            "default_gateway": "192.168.1.1", "gateway_v6": ""}


def fake_datastores(_s):
    return [{"name": "datastore1", "moid": "datastore-11", "type": "VMFS",
             "url": "ds:///vmfs/volumes/abc/", "capacity": 2000000000000,
             "free": 900000000000, "used": 1100000000000, "percent": 55.0,
             "accessible": True, "maintenance": "normal", "vm_count": 2,
             "detail": {"version": "6.82", "block_size_mb": 1, "uuid": "abc",
                        "ssd": True, "local": True, "extents": ["naa.600"]}}]


def fake_adapters(_s):
    return [{"device": "vmhba0", "key": "key-vim.host.BlockHba-vmhba0", "model": "PERC H730",
             "driver": "lsi_mr3", "pci": "0000:18:00.0", "status": "online", "type": "Block"}]


def fake_isos(_s):
    return [{"name": "ubuntu-24.04.iso", "size": 5368709120, "datastore": "datastore1",
             "path": "[datastore1] isos/ubuntu-24.04.iso"}]


def fake_browse(_s, name, path=""):
    return {"datastore": name, "path": path, "parent": None if not path else "",
            "breadcrumbs": [], "files": [
                {"name": "isos", "size": 0, "modified": NOW, "is_folder": True, "kind": "folder",
                 "path": "isos", "datastore_path": "[%s] isos" % name},
                {"name": "web-01.vmx", "size": 3021, "modified": NOW, "is_folder": False,
                 "kind": "vmx", "path": "web-01.vmx",
                 "datastore_path": "[%s] web-01.vmx" % name}]}


def fake_catalog(_s=None):
    return [
        {"id": "ubuntu-24.04", "name": "Ubuntu Server 24.04 LTS", "family": "ubuntu",
         "version": "24.04", "fmt": "vmdk", "size_hint": 594000000,
         "guest_id": "ubuntu64Guest", "cloud_init": True, "default_user": "ubuntu",
         "disk_gb": 10, "notes": "Official cloud image.", "manual": False,
         "downloaded": True, "cached_size": 594000000, "imported": True, "fast": True},
        {"id": "debian-12", "name": "Debian 12 (Bookworm)", "family": "debian",
         "version": "12", "fmt": "qcow2", "size_hint": 348000000,
         "guest_id": "debian12_64Guest", "cloud_init": True, "default_user": "debian",
         "disk_gb": 3, "notes": "Converted during import.", "manual": False,
         "downloaded": False, "cached_size": 0, "imported": False, "fast": True},
        {"id": "windows-2019", "name": "Windows Server 2019", "family": "windows",
         "version": "2019", "fmt": "iso", "size_hint": 5000000000,
         "guest_id": "windows2019srv_64Guest", "cloud_init": False,
         "default_user": "Administrator", "disk_gb": 40,
         "notes": "Gated behind a sign-up form.", "manual": True,
         "downloaded": False, "cached_size": 0, "imported": False, "fast": False},
    ]


def fake_suggest_subnet(_s):
    return {"cidr": "192.168.1.0/24", "prefix": 24, "gateway": "192.168.1.1",
            "host_ip": "192.168.1.50"}


def fake_scan_subnet(cidr, session=None, limit=64, deep=False):
    return {"cidr": cidr, "prefix": 24, "netmask": "255.255.255.0", "scanned": 3,
            "free": ["192.168.1.60"],
            "addresses": [{"ip": "192.168.1.50", "state": "reserved"},
                          {"ip": "192.168.1.55", "state": "in-use"},
                          {"ip": "192.168.1.60", "state": "free"}]}


def _series(keys):
    stamps = [(NOW + dt.timedelta(seconds=20 * i)).isoformat() for i in range(5)]
    return {
        "timestamps": stamps,
        "series": {k: {"label": k, "unit": "kiloBytesPerSecond",
                       "values": [10, 20, 30, 40, 50], "latest": 50,
                       "peak": 50, "average": 30.0} for k in keys},
    }


def fake_host_metrics(_s, samples=30):
    data = _series(["cpu.usage.average", "mem.usage.average", "net.received.average",
                    "net.transmitted.average"])
    data.update({"entity": "esxi-lab.local", "interval": 20})
    return data


def fake_vm_metrics(_s, moid, samples=30):
    data = _series(["cpu.usage.average", "net.received.average", "net.transmitted.average"])
    data.update({"entity": "web-01", "interval": 20})
    return data


def fake_traffic(_s, samples=15):
    host = _series(["net.received.average", "net.transmitted.average"])
    return {
        "host": {"name": "esxi-lab.local", "rx_kbps": 1250, "tx_kbps": 890, "rx_peak": 4000,
                 "tx_peak": 2200, "dropped_rx": 0, "dropped_tx": 0,
                 "timestamps": host["timestamps"], "series": host["series"]},
        "vms": [{"moid": MOID, "name": "web-01", "powered_on": True, "rx_kbps": 800,
                 "tx_kbps": 400, "total_kbps": 1200, "rx_peak": 2000, "tx_peak": 900,
                 "packets_rx": 5000, "packets_tx": 3000, "dropped_rx": 0, "dropped_tx": 0,
                 "networks": ["VM Network"]},
                {"moid": "vm-102", "name": "db-01", "powered_on": False, "rx_kbps": 0,
                 "tx_kbps": 0, "total_kbps": 0, "rx_peak": 0, "tx_peak": 0, "packets_rx": 0,
                 "packets_tx": 0, "dropped_rx": 0, "dropped_tx": 0, "networks": []}],
        "interval": 20,
    }


@pytest.fixture()
def client(monkeypatch):
    """A client whose ESXi layer is entirely stubbed."""
    stubs = [
        (host_api, "host_summary", fake_summary),
        (host_api, "list_services", fake_services),
        (host_api, "list_firewall_rules", fake_firewall),
        (host_api, "get_time_config", fake_time),
        (host_api, "recent_tasks", fake_tasks),
        (host_api, "recent_events", fake_events),
        (vm_api, "list_vms", fake_vm_list),
        (vm_api, "vm_detail", fake_vm_detail),
        (net_api, "list_portgroups", fake_portgroups),
        (net_api, "list_vswitches", fake_vswitches),
        (net_api, "list_physical_nics", fake_pnics),
        (net_api, "list_vmkernel_adapters", fake_vmkernels),
        (net_api, "dns_and_routing", fake_dns),
        (storage_api, "list_datastores", fake_datastores),
        (storage_api, "storage_adapters", fake_adapters),
        (storage_api, "find_isos", fake_isos),
        (storage_api, "browse_datastore", fake_browse),
        (perf_api, "host_metrics", fake_host_metrics),
        (perf_api, "vm_metrics", fake_vm_metrics),
        (perf_api, "traffic_overview", fake_traffic),
        (images_api, "catalog_state", fake_catalog),
        (ipam_api, "suggest_subnet", fake_suggest_subnet),
        (ipam_api, "scan_subnet", fake_scan_subnet),
    ]
    for module, name, fn in stubs:
        monkeypatch.setattr(module, name, fn)

    # Routers imported the modules, not the names, so patching the module attrs
    # above is enough -- except where a router aliased a helper directly.
    for router in (dashboard_router, vms_router, network_router, storage_router,
                   deploy_router):
        for module, name, fn in stubs:
            if getattr(router, name, None) is not None:
                monkeypatch.setattr(router, name, fn, raising=False)

    app.dependency_overrides[current_session] = lambda: FakeSession()
    app.dependency_overrides[api_session] = lambda: FakeSession()
    with TestClient(app) as c:
        yield c
    app.dependency_overrides.clear()


# -------------------------------------------------------------------- tests

@pytest.mark.parametrize(
    "path",
    [
        "/",
        "/host",
        "/tasks",
        "/vms",
        "/vms/new",
        "/vms/" + MOID,
        "/vms/%s/metrics" % MOID,
        "/network",
        "/network/traffic",
        "/storage",
        "/storage/browse/datastore1",
        "/images",
        "/deploy",
        "/network/addresses",
    ],
)
def test_page_renders(client, path):
    response = client.get(path)
    assert response.status_code == 200, "%s -> %s\n%s" % (
        path, response.status_code, response.text[:800]
    )
    assert "<html" in response.text.lower()


def test_dashboard_shows_host_facts(client):
    body = client.get("/").text
    assert "esxi-lab.local" in body
    assert "PowerEdge R640" in body


def test_vm_list_shows_both_machines(client):
    body = client.get("/vms").text
    assert "web-01" in body and "db-01" in body
    assert "192.168.1.101" in body


def test_traffic_page_shows_shaping_limit(client):
    body = client.get("/network/traffic").text
    # 100 Mbit/s cap on "VM Network" must be visible and attributed to the VM.
    assert "100.00 Mbit/s" in body or "100.000 Mbit/s" in body
    assert "VM Network" in body
    assert "unlimited" in body  # db-01 has no port group


def test_traffic_page_converts_kbps_to_bitrate(client):
    body = client.get("/network/traffic").text
    # 1250 KBps == 10 Mbit/s host receive
    assert "10.00 Mbit/s" in body


def test_vm_detail_shows_devices_and_snapshot(client):
    body = client.get("/vms/" + MOID).text
    assert "Hard disk 1" in body
    assert "00:0c:29:aa:bb:cc" in body
    assert "Before upgrade" in body


def test_network_page_lists_switch_and_uplink(client):
    body = client.get("/network").text
    assert "vSwitch0" in body
    assert "vmnic0" in body


def test_api_endpoints_return_json(client):
    assert client.get("/api/summary").json()["name"] == "esxi-lab.local"
    assert len(client.get("/api/vms").json()["vms"]) == 2
    assert client.get("/api/traffic").json()["host"]["rx_kbps"] == 1250
    assert len(client.get("/api/network/portgroups").json()["portgroups"]) == 2


# ------------------------------------------------------- deploy / images / ipam

def test_images_page_separates_fast_from_manual(client):
    body = client.get("/images").text
    assert "Ubuntu Server 24.04 LTS" in body
    assert "Windows Server 2019" in body
    # Windows must be shown as the slow path, not offered as a fast deploy.
    assert "manual install" in body
    assert "sysprep" in body


def test_deploy_page_only_offers_imported_cloud_images(client):
    body = client.get("/deploy").text
    assert "Ubuntu Server 24.04 LTS" in body
    # Debian is not imported yet, so its option must be disabled.
    assert "not imported yet" in body
    # Windows has no cloud image and must not appear as a deploy option at all.
    assert "Windows Server 2019" not in body


def test_address_scanner_reports_free_addresses(client):
    response = client.post(
        "/network/addresses", data={"cidr": "192.168.1.0/24", "limit": 64}
    )
    assert response.status_code == 200
    assert "192.168.1.60" in response.text
    assert "free" in response.text


def test_free_ip_api(client, monkeypatch):
    monkeypatch.setattr(ipam_api, "next_free_ip",
                        lambda cidr, session=None, gateway="", **kw: "192.168.1.77")
    monkeypatch.setattr(deploy_router.ipam_api, "next_free_ip",
                        lambda cidr, session=None, gateway="", **kw: "192.168.1.77")
    data = client.get("/api/network/free-ip?cidr=192.168.1.0/24").json()
    assert data["ip"] == "192.168.1.77"


def test_jobs_api_is_reachable(client):
    assert "jobs" in client.get("/api/jobs").json()
    assert "images" in client.get("/api/images").json()
