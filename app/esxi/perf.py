"""Real-time performance sampling -- the data behind the traffic charts.

ESXi keeps a 20-second real-time interval for roughly the last hour. We query
it directly rather than caching aggregates, so the numbers always match what
the ESXi host itself reports.
"""
from __future__ import annotations

import datetime as dt
import threading

from pyVmomi import vim

from .connection import ESXiError, HostSession, find_vm, get_host_system, get_view

REALTIME_INTERVAL = 20  # seconds; the fixed real-time interval on ESXi

# group.name.rollup -> the label the UI shows
COUNTERS = {
    "net.received.average": "Network received (KBps)",
    "net.transmitted.average": "Network transmitted (KBps)",
    "net.usage.average": "Network usage (KBps)",
    "net.packetsRx.summation": "Packets received",
    "net.packetsTx.summation": "Packets transmitted",
    "net.droppedRx.summation": "Packets dropped (rx)",
    "net.droppedTx.summation": "Packets dropped (tx)",
    "cpu.usage.average": "CPU usage (%)",
    "cpu.usagemhz.average": "CPU usage (MHz)",
    "mem.usage.average": "Memory usage (%)",
    "mem.consumed.average": "Memory consumed (KB)",
    "disk.usage.average": "Disk usage (KBps)",
    "disk.read.average": "Disk read (KBps)",
    "disk.write.average": "Disk write (KBps)",
}

NETWORK_COUNTERS = [
    "net.received.average",
    "net.transmitted.average",
    "net.packetsRx.summation",
    "net.packetsTx.summation",
    "net.droppedRx.summation",
    "net.droppedTx.summation",
]

_counter_cache: dict[str, dict] = {}
_cache_lock = threading.Lock()


def _counter_map(session: HostSession) -> dict:
    """counterKey -> counterId, cached per host (the table never changes at runtime)."""
    with _cache_lock:
        cached = _counter_cache.get(session.address)
    if cached:
        return cached

    perf_manager = session.content.perfManager
    if perf_manager is None:
        raise ESXiError("This host does not expose a performance manager.")

    mapping = {}
    for counter in perf_manager.perfCounter:
        key = "%s.%s.%s" % (
            counter.groupInfo.key,
            counter.nameInfo.key,
            counter.rollupType,
        )
        mapping[key] = {
            "id": counter.key,
            "unit": counter.unitInfo.key,
            "label": counter.nameInfo.label,
            "summary": counter.nameInfo.summary,
        }

    with _cache_lock:
        _counter_cache[session.address] = mapping
    return mapping


def _query(session: HostSession, entity, counter_keys: list[str], samples: int) -> dict:
    """Fetch `samples` real-time points for each counter on one entity."""
    mapping = _counter_map(session)
    perf_manager = session.content.perfManager

    metrics, wanted = [], {}
    for key in counter_keys:
        info = mapping.get(key)
        if not info:
            continue  # counter not collected at this host's stats level
        wanted[info["id"]] = key
        metrics.append(vim.PerformanceManager.MetricId(counterId=info["id"], instance=""))

    if not metrics:
        return {"timestamps": [], "series": {}}

    spec = vim.PerformanceManager.QuerySpec(
        entity=entity,
        metricId=metrics,
        intervalId=REALTIME_INTERVAL,
        maxSample=max(1, int(samples)),
    )

    try:
        results = session.run(perf_manager.QueryPerf, querySpec=[spec])
    except ESXiError:
        return {"timestamps": [], "series": {}}

    if not results:
        return {"timestamps": [], "series": {}}

    result = results[0]
    timestamps = [
        s.timestamp.astimezone(dt.timezone.utc).isoformat()
        for s in (result.sampleInfo or [])
    ]

    series = {}
    for metric in (result.value or []):
        key = wanted.get(metric.id.counterId)
        if not key:
            continue
        values = [v if v is not None and v >= 0 else 0 for v in (metric.value or [])]
        series[key] = {
            "label": COUNTERS.get(key, mapping[key]["label"]),
            "unit": mapping[key]["unit"],
            "values": values,
            "latest": values[-1] if values else 0,
            "peak": max(values) if values else 0,
            "average": round(sum(values) / len(values), 1) if values else 0,
        }

    return {"timestamps": timestamps, "series": series}


# ------------------------------------------------------------------- host side

def host_metrics(session: HostSession, samples: int = 30) -> dict:
    host = get_host_system(session)
    keys = [
        "cpu.usage.average",
        "cpu.usagemhz.average",
        "mem.usage.average",
        "mem.consumed.average",
        "net.received.average",
        "net.transmitted.average",
        "net.packetsRx.summation",
        "net.packetsTx.summation",
        "net.droppedRx.summation",
        "net.droppedTx.summation",
        "disk.usage.average",
        "disk.read.average",
        "disk.write.average",
    ]
    data = _query(session, host, keys, samples)
    data["entity"] = host.name
    data["interval"] = REALTIME_INTERVAL
    return data


def vm_metrics(session: HostSession, moid: str, samples: int = 30) -> dict:
    vm = find_vm(session, moid)
    if vm.runtime.powerState != vim.VirtualMachinePowerState.poweredOn:
        return {
            "timestamps": [],
            "series": {},
            "entity": vm.name,
            "interval": REALTIME_INTERVAL,
            "note": "Performance counters are only collected while the VM is running.",
        }
    keys = [
        "cpu.usage.average",
        "cpu.usagemhz.average",
        "mem.usage.average",
        "mem.consumed.average",
        "net.received.average",
        "net.transmitted.average",
        "net.packetsRx.summation",
        "net.packetsTx.summation",
        "net.droppedRx.summation",
        "net.droppedTx.summation",
        "disk.usage.average",
        "disk.read.average",
        "disk.write.average",
    ]
    data = _query(session, vm, keys, samples)
    data["entity"] = vm.name
    data["interval"] = REALTIME_INTERVAL
    return data


# ---------------------------------------------------------------- traffic view

def traffic_overview(session: HostSession, samples: int = 15) -> dict:
    """Per-VM network throughput plus the host total, for the traffic dashboard."""
    host = get_host_system(session)
    host_data = _query(session, host, NETWORK_COUNTERS, samples)

    rows = []
    for vm in get_view(session, vim.VirtualMachine):
        try:
            if vm.runtime.powerState != vim.VirtualMachinePowerState.poweredOn:
                rows.append(
                    {
                        "moid": vm._moId,
                        "name": vm.name,
                        "powered_on": False,
                        "rx_kbps": 0,
                        "tx_kbps": 0,
                        "total_kbps": 0,
                        "rx_peak": 0,
                        "tx_peak": 0,
                        "packets_rx": 0,
                        "packets_tx": 0,
                        "dropped_rx": 0,
                        "dropped_tx": 0,
                        "networks": [],
                    }
                )
                continue

            data = _query(session, vm, NETWORK_COUNTERS, samples)
            series = data["series"]

            def latest(key):
                return series.get(key, {}).get("latest", 0)

            def peak(key):
                return series.get(key, {}).get("peak", 0)

            networks = []
            for dev in vm.config.hardware.device:
                if isinstance(dev, vim.vm.device.VirtualEthernetCard):
                    name = getattr(dev.backing, "deviceName", "")
                    if name:
                        networks.append(name)

            rx = latest("net.received.average")
            tx = latest("net.transmitted.average")
            rows.append(
                {
                    "moid": vm._moId,
                    "name": vm.name,
                    "powered_on": True,
                    "rx_kbps": rx,
                    "tx_kbps": tx,
                    "total_kbps": rx + tx,
                    "rx_peak": peak("net.received.average"),
                    "tx_peak": peak("net.transmitted.average"),
                    "packets_rx": latest("net.packetsRx.summation"),
                    "packets_tx": latest("net.packetsTx.summation"),
                    "dropped_rx": latest("net.droppedRx.summation"),
                    "dropped_tx": latest("net.droppedTx.summation"),
                    "networks": networks,
                }
            )
        except Exception:
            continue

    rows.sort(key=lambda r: r["total_kbps"], reverse=True)

    host_series = host_data.get("series", {})
    return {
        "host": {
            "name": host.name,
            "rx_kbps": host_series.get("net.received.average", {}).get("latest", 0),
            "tx_kbps": host_series.get("net.transmitted.average", {}).get("latest", 0),
            "rx_peak": host_series.get("net.received.average", {}).get("peak", 0),
            "tx_peak": host_series.get("net.transmitted.average", {}).get("peak", 0),
            "dropped_rx": host_series.get("net.droppedRx.summation", {}).get("latest", 0),
            "dropped_tx": host_series.get("net.droppedTx.summation", {}).get("latest", 0),
            "timestamps": host_data.get("timestamps", []),
            "series": host_series,
        },
        "vms": rows,
        "interval": REALTIME_INTERVAL,
    }


def available_counters(session: HostSession) -> list[dict]:
    """Every counter this host actually collects -- useful for troubleshooting."""
    mapping = _counter_map(session)
    return sorted(
        (
            {"key": key, "label": info["label"], "unit": info["unit"], "id": info["id"]}
            for key, info in mapping.items()
        ),
        key=lambda c: c["key"],
    )
