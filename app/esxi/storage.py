"""Datastores: capacity, file browsing, and ISO discovery."""
from __future__ import annotations

from pyVmomi import vim

from .connection import (
    ESXiError,
    HostSession,
    find_datastore,
    get_host_system,
    get_view,
    wait_for_task,
)

ISO_EXTENSIONS = ("*.iso", "*.ISO")


def list_datastores(session: HostSession) -> list[dict]:
    out = []
    for ds in get_view(session, vim.Datastore):
        try:
            summary = ds.summary
        except Exception:
            continue
        capacity = summary.capacity or 0
        free = summary.freeSpace or 0
        used = capacity - free

        info = ds.info
        detail = {}
        if isinstance(info, vim.host.VmfsDatastoreInfo) and info.vmfs:
            detail = {
                "version": info.vmfs.version,
                "block_size_mb": info.vmfs.blockSizeMb,
                "uuid": info.vmfs.uuid,
                "ssd": bool(info.vmfs.ssd) if info.vmfs.ssd is not None else False,
                "local": bool(info.vmfs.local) if info.vmfs.local is not None else False,
                "extents": [e.diskName for e in (info.vmfs.extent or [])],
            }
        elif isinstance(info, vim.host.NasDatastoreInfo) and info.nas:
            detail = {
                "remote_host": info.nas.remoteHost,
                "remote_path": info.nas.remotePath,
                "nas_type": info.nas.type,
            }

        out.append(
            {
                "name": summary.name,
                "moid": ds._moId,
                "type": summary.type,
                "url": summary.url,
                "capacity": capacity,
                "free": free,
                "used": used,
                "percent": round(used / capacity * 100, 1) if capacity else 0,
                "accessible": bool(summary.accessible),
                "maintenance": str(summary.maintenanceMode or ""),
                "vm_count": len(ds.vm or []),
                "detail": detail,
            }
        )
    return sorted(out, key=lambda d: d["name"])


def browse_datastore(session: HostSession, name: str, path: str = "") -> dict:
    """List one folder of a datastore, sorted folders-first."""
    datastore = find_datastore(session, name)
    browser = datastore.browser
    if browser is None:
        raise ESXiError("Datastore '%s' cannot be browsed." % name)

    path = (path or "").strip("/")
    target = "[%s] %s" % (datastore.name, path) if path else "[%s]" % datastore.name

    spec = vim.host.DatastoreBrowser.SearchSpec(
        details=vim.host.DatastoreBrowser.FileInfo.Details(
            fileType=True, fileSize=True, modification=True, fileOwner=False
        ),
        sortFoldersFirst=True,
    )
    task = session.run(browser.SearchDatastore_Task, datastorePath=target, searchSpec=spec)
    result = wait_for_task(session, task, timeout=120)

    files = []
    for entry in (result.file or []):
        is_folder = isinstance(entry, vim.host.DatastoreBrowser.FolderInfo)
        files.append(
            {
                "name": entry.path,
                "size": entry.fileSize or 0,
                "modified": entry.modification,
                "is_folder": is_folder,
                "kind": _file_kind(entry, is_folder),
                "path": "%s/%s" % (path, entry.path) if path else entry.path,
                "datastore_path": "[%s] %s%s"
                % (datastore.name, ("%s/" % path) if path else "", entry.path),
            }
        )

    parent = "/".join(path.split("/")[:-1]) if path else None
    return {
        "datastore": datastore.name,
        "path": path,
        "parent": parent,
        "files": files,
        "breadcrumbs": _breadcrumbs(path),
    }


def _breadcrumbs(path: str) -> list[dict]:
    crumbs, accumulated = [], []
    for part in [p for p in path.split("/") if p]:
        accumulated.append(part)
        crumbs.append({"name": part, "path": "/".join(accumulated)})
    return crumbs


def _file_kind(entry, is_folder: bool) -> str:
    if is_folder:
        return "folder"
    if isinstance(entry, vim.host.DatastoreBrowser.VmDiskInfo):
        return "disk"
    if isinstance(entry, vim.host.DatastoreBrowser.VmConfigInfo):
        return "vmx"
    if isinstance(entry, vim.host.DatastoreBrowser.IsoImageInfo):
        return "iso"
    if isinstance(entry, vim.host.DatastoreBrowser.VmSnapshotInfo):
        return "snapshot"
    if isinstance(entry, vim.host.DatastoreBrowser.VmLogFileInfo):
        return "log"
    name = (entry.path or "").lower()
    for ext, kind in ((".iso", "iso"), (".vmdk", "disk"), (".vmx", "vmx"), (".log", "log")):
        if name.endswith(ext):
            return kind
    return "file"


def find_isos(session: HostSession) -> list[dict]:
    """Every ISO on every accessible datastore -- feeds the CD-drive pickers."""
    out = []
    for ds in get_view(session, vim.Datastore):
        if not ds.summary.accessible or ds.browser is None:
            continue
        spec = vim.host.DatastoreBrowser.SearchSpec(
            matchPattern=list(ISO_EXTENSIONS),
            details=vim.host.DatastoreBrowser.FileInfo.Details(
                fileType=True, fileSize=True, modification=True
            ),
        )
        try:
            task = session.run(
                ds.browser.SearchDatastoreSubFolders_Task,
                datastorePath="[%s]" % ds.name,
                searchSpec=spec,
            )
            results = wait_for_task(session, task, timeout=180)
        except Exception:
            continue  # a busy or offline datastore should not break the picker

        for result in (results or []):
            for entry in (result.file or []):
                out.append(
                    {
                        "name": entry.path,
                        "size": entry.fileSize or 0,
                        "datastore": ds.name,
                        "path": "%s/%s" % (result.folderPath.rstrip("/"), entry.path),
                    }
                )
    return sorted(out, key=lambda i: (i["datastore"], i["name"].lower()))


def delete_file(session: HostSession, datastore_path: str) -> str:
    content = session.content
    file_manager = content.fileManager
    if file_manager is None:
        raise ESXiError("This host does not expose a file manager.")
    datacenter = content.rootFolder.childEntity[0]
    task = session.run(
        file_manager.DeleteDatastoreFile_Task, name=datastore_path, datacenter=datacenter
    )
    wait_for_task(session, task, timeout=300)
    return "Deleted %s." % datastore_path


def make_directory(session: HostSession, datastore_path: str) -> str:
    content = session.content
    file_manager = content.fileManager
    if file_manager is None:
        raise ESXiError("This host does not expose a file manager.")
    datacenter = content.rootFolder.childEntity[0]
    session.run(
        file_manager.MakeDirectory,
        name=datastore_path,
        datacenter=datacenter,
        createParentDirectories=True,
    )
    return "Created %s." % datastore_path


def storage_adapters(session: HostSession) -> list[dict]:
    host = get_host_system(session)
    storage = host.config.storageDevice
    if storage is None:
        return []
    out = []
    for hba in (storage.hostBusAdapter or []):
        out.append(
            {
                "device": hba.device,
                "key": hba.key,
                "model": hba.model,
                "driver": hba.driver,
                "pci": hba.pci,
                "status": hba.status,
                "type": type(hba).__name__.replace("Host", "").replace("Hba", ""),
            }
        )
    return sorted(out, key=lambda a: a["device"])
