"""File transfer to and from an ESXi datastore over the host's HTTPS file API.

The vSphere SOAP API cannot move file contents, so ESXi exposes a plain HTTP
endpoint at /folder for that. We authenticate with the SOAP session cookie the
existing connection already holds, so no password is re-sent.
"""
from __future__ import annotations

import logging
from pathlib import Path
from typing import Callable

import requests
import urllib3

from ..config import settings
from .connection import ESXiError, HostSession

log = logging.getLogger(__name__)

if not settings.verify_ssl:
    urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

# A standalone ESXi host always presents this single implicit datacenter.
DATACENTER = "ha-datacenter"
CHUNK = 1024 * 1024


def _session_cookie(session: HostSession) -> dict:
    """Reuse the authenticated SOAP session rather than re-sending credentials."""
    raw = session.si._stub.cookie  # noqa: SLF001 - the only way to reach it
    # Looks like: vmware_soap_session="52a1..."; Path=/; HttpOnly; Secure;
    token = raw.split(";")[0].split("=", 1)[1].strip('"')
    return {"vmware_soap_session": '"%s"' % token}


def _folder_url(session: HostSession, datastore: str, path: str) -> str:
    path = path.strip("/")
    return "https://%s:%d/folder/%s?dcPath=%s&dsName=%s" % (
        session.address, session.port, path, DATACENTER, datastore
    )


def upload_file(
    session: HostSession,
    local_path: str | Path,
    datastore: str,
    remote_path: str,
    progress: Callable[[int, int], None] | None = None,
) -> str:
    """PUT a local file into a datastore folder. Returns the datastore path."""
    local_path = Path(local_path)
    if not local_path.exists():
        raise ESXiError("Local file %s does not exist." % local_path)

    total = local_path.stat().st_size
    url = _folder_url(session, datastore, remote_path)

    def stream():
        sent = 0
        with local_path.open("rb") as fh:
            while True:
                chunk = fh.read(CHUNK)
                if not chunk:
                    break
                sent += len(chunk)
                if progress:
                    progress(sent, total)
                yield chunk

    try:
        response = requests.put(
            url,
            data=stream(),
            cookies=_session_cookie(session),
            headers={"Content-Type": "application/octet-stream", "Content-Length": str(total)},
            verify=settings.verify_ssl,
            timeout=(30, 1800),
        )
    except requests.RequestException as exc:
        raise ESXiError("Upload to %s failed: %s" % (datastore, exc)) from exc

    if response.status_code not in (200, 201):
        raise ESXiError(
            "The host rejected the upload of %s (HTTP %s). %s"
            % (remote_path, response.status_code, response.text[:200])
        )
    return "[%s] %s" % (datastore, remote_path.strip("/"))


def upload_bytes(
    session: HostSession, data: bytes, datastore: str, remote_path: str
) -> str:
    """PUT a small in-memory file, such as a VMDK descriptor."""
    url = _folder_url(session, datastore, remote_path)
    try:
        response = requests.put(
            url,
            data=data,
            cookies=_session_cookie(session),
            headers={"Content-Type": "application/octet-stream"},
            verify=settings.verify_ssl,
            timeout=(30, 300),
        )
    except requests.RequestException as exc:
        raise ESXiError("Upload to %s failed: %s" % (datastore, exc)) from exc

    if response.status_code not in (200, 201):
        raise ESXiError(
            "The host rejected the upload of %s (HTTP %s)."
            % (remote_path, response.status_code)
        )
    return "[%s] %s" % (datastore, remote_path.strip("/"))


def file_exists(session: HostSession, datastore: str, remote_path: str) -> bool:
    url = _folder_url(session, datastore, remote_path)
    try:
        response = requests.head(
            url,
            cookies=_session_cookie(session),
            verify=settings.verify_ssl,
            timeout=(15, 60),
        )
        return response.status_code == 200
    except requests.RequestException:
        return False
