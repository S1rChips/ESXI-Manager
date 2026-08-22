"""Smoke tests that run without a real ESXi host.

They cover the parts that do not need a live connection: routing, redirects,
template rendering, unit conversion and the shaping-policy builder.
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.esxi.connection import ESXiError  # noqa: E402
from app.esxi.network import _build_shaping_policy, _shaping_dict, _vlan_label  # noqa: E402
from app.main import (  # noqa: E402
    _human_bytes,
    _human_duration,
    _human_kbps,
    _percent_class,
    app,
)


@pytest.fixture()
def client():
    with TestClient(app) as c:
        yield c


# ----------------------------------------------------------------- routing

def test_login_page_renders(client):
    response = client.get("/login")
    assert response.status_code == 200
    assert "ESXi Manager" in response.text
    assert 'name="address"' in response.text


def test_protected_pages_redirect_to_login(client):
    for path in ["/", "/host", "/vms", "/network", "/network/traffic", "/storage", "/tasks"]:
        response = client.get(path, follow_redirects=False)
        assert response.status_code == 303, path
        assert response.headers["location"] == "/login", path


def test_api_returns_401_when_not_connected(client):
    for path in ["/api/summary", "/api/vms", "/api/traffic", "/api/metrics/host"]:
        response = client.get(path)
        assert response.status_code == 401, path
        assert "detail" in response.json()


def test_login_without_password_is_rejected(client):
    response = client.post(
        "/login",
        data={"address": "10.0.0.1", "username": "root", "password": "", "port": 443},
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert response.headers["location"] == "/login"


def test_openapi_schema_builds(client):
    response = client.get("/openapi.json")
    assert response.status_code == 200
    paths = response.json()["paths"]
    for expected in ["/vms/new", "/network/portgroup/shaping", "/api/traffic"]:
        assert expected in paths


# -------------------------------------------------------------- shaping math

def test_shaping_policy_converts_mbits_to_kbits():
    policy = _build_shaping_policy(True, average_mbps=100, peak_mbps=200, burst_mb=12)
    assert policy.enabled is True
    assert policy.averageBandwidth == 100_000       # 100 Mbit/s -> Kbit/s
    assert policy.peakBandwidth == 200_000
    assert policy.burstSize == 12 * 1024 * 1024


def test_shaping_defaults_peak_to_average():
    policy = _build_shaping_policy(True, average_mbps=50, peak_mbps=0, burst_mb=0)
    assert policy.peakBandwidth == policy.averageBandwidth == 50_000
    # One second of average traffic, in bytes.
    assert policy.burstSize == int(50_000 * 1000 / 8)


def test_shaping_rejects_peak_below_average():
    with pytest.raises(ESXiError):
        _build_shaping_policy(True, average_mbps=100, peak_mbps=10, burst_mb=1)


def test_shaping_rejects_zero_average_when_enabled():
    with pytest.raises(ESXiError):
        _build_shaping_policy(True, average_mbps=0, peak_mbps=0, burst_mb=0)


def test_disabled_shaping_carries_no_bandwidth():
    policy = _build_shaping_policy(False, 100, 200, 12)
    assert policy.enabled is False
    assert policy.averageBandwidth is None


def test_shaping_dict_handles_missing_policy():
    result = _shaping_dict(None)
    assert result["inherited"] is True
    assert result["enabled"] is False


# ------------------------------------------------------------------ filters

@pytest.mark.parametrize(
    "value,expected",
    [(0, "0 B"), (1024, "1.0 KB"), (1024**3, "1.0 GB"), (None, "0 B")],
)
def test_human_bytes(value, expected):
    assert _human_bytes(value) == expected


def test_human_kbps_converts_kilobytes_to_bits():
    # ESXi reports KBps; 125 KBps == 1 Mbit/s
    assert _human_kbps(125) == "1.00 Mbit/s"
    assert _human_kbps(125_000) == "1.00 Gbit/s"
    assert _human_kbps(0) == "0 kbit/s"


def test_human_duration():
    assert _human_duration(0) == "-"
    assert _human_duration(90) == "1m"
    assert _human_duration(3660) == "1h 1m"
    assert _human_duration(90000) == "1d 1h"


def test_percent_class_thresholds():
    assert _percent_class(10) == "ok"
    assert _percent_class(80) == "warn"
    assert _percent_class(95) == "critical"


def test_vlan_labels():
    assert _vlan_label(0) == "None (0)"
    assert _vlan_label(None) == "None (0)"
    assert _vlan_label(4095) == "All (4095, trunk)"
    assert _vlan_label(100) == "100"
