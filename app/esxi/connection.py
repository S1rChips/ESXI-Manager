"""Live pyVmomi connections to ESXi hosts, keyed by browser session token.

A ServiceInstance is a stateful, authenticated SOAP session -- it is created
once at login and reused for every request until the user logs out or the
session goes idle. pyVmomi objects are not thread-safe, so each connection
carries a re-entrant lock that callers take while touching the SDK.
"""
from __future__ import annotations

import datetime as dt
import logging
import secrets
import ssl
import threading
from dataclasses import dataclass, field
from typing import Any, Callable, TypeVar

from pyVim.connect import Disconnect, SmartConnect
from pyVmomi import vim, vmodl

from ..config import settings

log = logging.getLogger(__name__)

T = TypeVar("T")


class ESXiError(RuntimeError):
    """A failure that is safe to render back to the user."""


@dataclass
class HostSession:
    token: str
    address: str
    port: int
    username: str
    si: Any                                   # vim.ServiceInstance
    created_at: dt.datetime
    last_seen: dt.datetime
    lock: threading.RLock = field(default_factory=threading.RLock)

    @property
    def content(self):
        return self.si.RetrieveContent()

    def touch(self) -> None:
        self.last_seen = dt.datetime.now(dt.timezone.utc)

    def run(self, fn: Callable[..., T], *args, **kwargs) -> T:
        """Execute an SDK call under this session's lock, normalising errors."""
        with self.lock:
            try:
                return fn(*args, **kwargs)
            except vim.fault.NoPermission as exc:
                raise ESXiError(
                    "The account '%s' lacks the privilege '%s' required for this "
                    "operation." % (self.username, exc.privilegeId)
                ) from exc
            except vim.fault.NotAuthenticated as exc:
                raise ESXiError("The ESXi session expired. Please sign in again.") from exc
            except (vim.fault.VimFault, vmodl.MethodFault) as exc:
                raise ESXiError(getattr(exc, "msg", None) or str(exc)) from exc


class ConnectionManager:
    """Process-wide registry of open ESXi sessions."""

    def __init__(self) -> None:
        self._sessions: dict[str, HostSession] = {}
        self._lock = threading.RLock()
        self._stop = threading.Event()
        self._keepalive = threading.Thread(
            target=self._keepalive_loop, name="esxi-keepalive", daemon=True
        )
        self._keepalive.start()

    # ---------------------------------------------------------------- connect

    def connect(
        self, address: str, username: str, password: str, port: int = 443
    ) -> HostSession:
        address = address.strip()
        if not address:
            raise ESXiError("Enter the ESXi host address.")

        if settings.verify_ssl:
            ctx = ssl.create_default_context()
        else:
            ctx = ssl._create_unverified_context()  # noqa: SLF001 - self-signed lab certs

        try:
            si = SmartConnect(
                host=address,
                user=username,
                pwd=password,
                port=int(port),
                sslContext=ctx,
            )
        except vim.fault.InvalidLogin as exc:
            raise ESXiError("Incorrect username or password for this ESXi host.") from exc
        except vim.fault.HostConnectFault as exc:
            raise ESXiError(
                "Could not negotiate a connection with %s: %s"
                % (address, getattr(exc, "msg", exc))
            ) from exc
        except ssl.SSLError as exc:
            raise ESXiError(
                "TLS handshake failed (%s). Set ESXI_MGR_VERIFY_SSL=false if the "
                "host uses a self-signed certificate." % exc
            ) from exc
        except Exception as exc:  # socket errors, DNS failures, timeouts
            raise ESXiError("Cannot reach %s:%s -- %s" % (address, port, exc)) from exc

        if si is None:
            raise ESXiError("Cannot reach %s:%s." % (address, port))

        now = dt.datetime.now(dt.timezone.utc)
        session = HostSession(
            token=secrets.token_urlsafe(32),
            address=address,
            port=int(port),
            username=username,
            si=si,
            created_at=now,
            last_seen=now,
        )
        with self._lock:
            self._sessions[session.token] = session
        log.info("Connected to ESXi %s as %s", address, username)
        return session

    # ------------------------------------------------------------- lifecycle

    def get(self, token: str | None) -> HostSession | None:
        if not token:
            return None
        with self._lock:
            session = self._sessions.get(token)
        if session:
            session.touch()
        return session

    def disconnect(self, token: str | None) -> None:
        if not token:
            return
        with self._lock:
            session = self._sessions.pop(token, None)
        if session:
            try:
                Disconnect(session.si)
            except Exception:  # already dead / network gone
                log.debug("Disconnect failed for %s", session.address, exc_info=True)

    def _keepalive_loop(self) -> None:
        """Ping every session so ESXi does not time it out, and reap idle ones."""
        while not self._stop.wait(60):
            timeout = dt.timedelta(minutes=settings.session_timeout)
            now = dt.datetime.now(dt.timezone.utc)
            with self._lock:
                sessions = list(self._sessions.values())
            for session in sessions:
                if now - session.last_seen > timeout:
                    log.info("Reaping idle session for %s", session.address)
                    self.disconnect(session.token)
                    continue
                try:
                    with session.lock:
                        session.si.CurrentTime()
                except Exception:
                    log.info("Session to %s died; dropping it", session.address)
                    with self._lock:
                        self._sessions.pop(session.token, None)

    def shutdown(self) -> None:
        self._stop.set()
        with self._lock:
            tokens = list(self._sessions)
        for token in tokens:
            self.disconnect(token)


manager = ConnectionManager()


# ----------------------------------------------------------- inventory helpers

def get_view(session: HostSession, vim_type, root=None) -> list:
    """Return every managed object of `vim_type` below `root` (default: root folder)."""
    content = session.content
    container = root or content.rootFolder
    view = content.viewManager.CreateContainerView(container, [vim_type], True)
    try:
        return list(view.view)
    finally:
        try:
            view.Destroy()
        except Exception:
            pass


def get_host_system(session: HostSession) -> vim.HostSystem:
    """The single HostSystem exposed by a standalone ESXi endpoint."""
    hosts = get_view(session, vim.HostSystem)
    if not hosts:
        raise ESXiError("No host system found on this endpoint.")
    return hosts[0]


def find_vm(session: HostSession, moid: str) -> vim.VirtualMachine:
    for vm in get_view(session, vim.VirtualMachine):
        if vm._moId == moid:
            return vm
    raise ESXiError("Virtual machine '%s' no longer exists on this host." % moid)


def find_datastore(session: HostSession, name: str) -> vim.Datastore:
    for ds in get_view(session, vim.Datastore):
        if ds.name == name or ds._moId == name:
            return ds
    raise ESXiError("Datastore '%s' not found." % name)


def wait_for_task(session: HostSession, task, timeout: int = 600):
    """Block until a vim Task finishes; raise ESXiError on failure."""
    deadline = dt.datetime.now(dt.timezone.utc) + dt.timedelta(seconds=timeout)
    while True:
        with session.lock:
            state = task.info.state
            if state == vim.TaskInfo.State.success:
                return task.info.result
            if state == vim.TaskInfo.State.error:
                error = task.info.error
                raise ESXiError(getattr(error, "msg", None) or str(error))
        if dt.datetime.now(dt.timezone.utc) > deadline:
            raise ESXiError("Timed out waiting for the host to finish the task.")
        threading.Event().wait(0.5)
