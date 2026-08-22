"""The OS image catalog: download once, then deploy from it in seconds.

Two kinds of source are handled:

* **Cloud images** (Ubuntu, Debian) -- pre-installed disks that boot in seconds
  and configure themselves from cloud-init. These give the sub-minute path.
* **Installer ISOs** (Windows) -- there is no cloud image for Windows Server, so
  it installs conventionally. That takes tens of minutes; the fast path for
  Windows is to build a template once and clone it.

Imported images live at `[datastore] _images/<id>/disk.vmdk` and are cloned per
deployment, so a download only ever happens once.
"""
from __future__ import annotations

import hashlib
import logging
import shutil
import time
from dataclasses import dataclass, field
from pathlib import Path

import requests
import urllib3

from ..config import DATA_DIR, settings
from ..jobs import Job
from . import dsio, qcow2
from .connection import ESXiError, HostSession, find_datastore, get_view, wait_for_task

from pyVmomi import vim

log = logging.getLogger(__name__)

if not settings.verify_ssl:
    urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

IMAGE_CACHE = DATA_DIR / "images"
IMAGE_CACHE.mkdir(parents=True, exist_ok=True)

IMAGE_DIR = "_images"          # folder created on the datastore


@dataclass(frozen=True)
class OSImage:
    id: str
    name: str
    family: str                 # ubuntu | debian | windows
    version: str
    url: str
    fmt: str                    # qcow2 | vmdk | ova | iso
    size_hint: int              # bytes, for the UI before a HEAD request
    guest_id: str
    cloud_init: bool            # can it self-configure from guestinfo?
    default_user: str = "root"
    disk_gb: int = 10
    notes: str = ""
    checksum_url: str = ""
    manual: bool = False        # user must supply the file themselves
    nic_name: str = "ens192"

    @property
    def cache_path(self) -> Path:
        return IMAGE_CACHE / ("%s.%s" % (self.id, self.fmt))

    @property
    def downloaded(self) -> bool:
        return self.cache_path.exists() and self.cache_path.stat().st_size > 0

    @property
    def cached_size(self) -> int:
        return self.cache_path.stat().st_size if self.downloaded else 0

    def remote_dir(self) -> str:
        return "%s/%s" % (IMAGE_DIR, self.id)

    def remote_disk(self) -> str:
        return "%s/disk.vmdk" % self.remote_dir()

    def remote_flat(self) -> str:
        return "%s/disk-flat.vmdk" % self.remote_dir()


CATALOG: list[OSImage] = [
    OSImage(
        id="ubuntu-24.04",
        name="Ubuntu Server 24.04 LTS",
        family="ubuntu",
        version="24.04",
        url="https://cloud-images.ubuntu.com/releases/24.04/release/ubuntu-24.04-server-cloudimg-amd64.vmdk",
        fmt="vmdk",
        size_hint=594_000_000,
        guest_id="ubuntu64Guest",
        cloud_init=True,
        default_user="ubuntu",
        disk_gb=10,
        checksum_url="https://cloud-images.ubuntu.com/releases/24.04/release/SHA256SUMS",
        notes="Official cloud image. Boots and self-configures in well under a minute.",
    ),
    OSImage(
        id="ubuntu-22.04",
        name="Ubuntu Server 22.04 LTS",
        family="ubuntu",
        version="22.04",
        url="https://cloud-images.ubuntu.com/releases/22.04/release/ubuntu-22.04-server-cloudimg-amd64.vmdk",
        fmt="vmdk",
        size_hint=714_000_000,
        guest_id="ubuntu64Guest",
        cloud_init=True,
        default_user="ubuntu",
        disk_gb=10,
        checksum_url="https://cloud-images.ubuntu.com/releases/22.04/release/SHA256SUMS",
        notes="Official cloud image. Boots and self-configures in well under a minute.",
    ),
    OSImage(
        id="debian-12",
        name="Debian 12 (Bookworm)",
        family="debian",
        version="12",
        url="https://cloud.debian.org/images/cloud/bookworm/latest/debian-12-genericcloud-amd64.qcow2",
        fmt="qcow2",
        size_hint=348_000_000,
        guest_id="debian12_64Guest",
        cloud_init=True,
        default_user="debian",
        disk_gb=3,
        checksum_url="https://cloud.debian.org/images/cloud/bookworm/latest/SHA512SUMS",
        notes="Official cloud image, converted from qcow2 to VMDK during import.",
    ),
    OSImage(
        id="debian-13",
        name="Debian 13 (Trixie)",
        family="debian",
        version="13",
        url="https://cloud.debian.org/images/cloud/trixie/latest/debian-13-genericcloud-amd64.qcow2",
        fmt="qcow2",
        size_hint=341_000_000,
        guest_id="debian12_64Guest",
        cloud_init=True,
        default_user="debian",
        disk_gb=3,
        checksum_url="https://cloud.debian.org/images/cloud/trixie/latest/SHA512SUMS",
        notes="Official cloud image, converted from qcow2 to VMDK during import.",
    ),
    OSImage(
        id="windows-2019",
        name="Windows Server 2019",
        family="windows",
        version="2019",
        url="",
        fmt="iso",
        size_hint=5_000_000_000,
        guest_id="windows2019srv_64Guest",
        cloud_init=False,
        default_user="Administrator",
        disk_gb=40,
        manual=True,
        notes=(
            "Microsoft has no cloud image and gates the evaluation ISO behind a "
            "sign-up form, so it cannot be fetched automatically. Upload the ISO "
            "to a datastore, then build a template once; later deployments clone "
            "it in seconds."
        ),
    ),
]

BY_ID = {image.id: image for image in CATALOG}


def get_image(image_id: str) -> OSImage:
    image = BY_ID.get(image_id)
    if image is None:
        raise ESXiError("Unknown image '%s'." % image_id)
    return image


def catalog_state(session: HostSession | None = None) -> list[dict]:
    """Catalog entries plus what is cached locally and imported on the host."""
    imported = _imported_ids(session) if session else set()
    rows = []
    for image in CATALOG:
        rows.append(
            {
                "id": image.id,
                "name": image.name,
                "family": image.family,
                "version": image.version,
                "fmt": image.fmt,
                "size_hint": image.size_hint,
                "guest_id": image.guest_id,
                "cloud_init": image.cloud_init,
                "default_user": image.default_user,
                "disk_gb": image.disk_gb,
                "notes": image.notes,
                "manual": image.manual,
                "downloaded": image.downloaded,
                "cached_size": image.cached_size,
                "imported": image.id in imported,
                "fast": image.cloud_init,
            }
        )
    return rows


def _imported_ids(session: HostSession) -> set[str]:
    """Which images already have a disk on some datastore."""
    found: set[str] = set()
    for image in CATALOG:
        for ds in get_view(session, vim.Datastore):
            try:
                if not ds.summary.accessible:
                    continue
                if dsio.file_exists(session, ds.name, image.remote_disk()):
                    found.add(image.id)
                    break
            except Exception:
                continue
    return found


# ------------------------------------------------------------------ download

MAX_ATTEMPTS = 8


def download_image(image: OSImage, job: Job, force: bool = False) -> Path:
    """Fetch the image into the local cache.

    Cloud image mirrors regularly drop long transfers, so this resumes from a
    partial file with a Range request instead of starting over.
    """
    if image.manual or not image.url:
        raise ESXiError(
            "%s cannot be downloaded automatically. %s" % (image.name, image.notes)
        )

    target = image.cache_path
    if target.exists() and not force:
        job.set(100, "already downloaded (%s)" % _mb(target.stat().st_size))
        return target

    partial = target.with_suffix(target.suffix + ".part")
    if force and partial.exists():
        partial.unlink()

    free = shutil.disk_usage(IMAGE_CACHE).free
    if free < image.size_hint * 1.2:
        raise ESXiError(
            "Not enough local disk space to cache %s (need about %s, %s free)."
            % (image.name, _mb(image.size_hint), _mb(free))
        )

    total = _remote_size(image.url) or image.size_hint
    job.set(0, "downloading %s (%s)" % (image.name, _mb(total)))

    last_error = ""
    for attempt in range(1, MAX_ATTEMPTS + 1):
        job.raise_if_cancelled()
        done = partial.stat().st_size if partial.exists() else 0

        if total and done >= total:
            break
        if attempt > 1:
            job.write(
                "resuming at %s (attempt %d of %d) -- %s"
                % (_mb(done), attempt, MAX_ATTEMPTS, last_error)
            )

        headers = {"Range": "bytes=%d-" % done} if done else {}
        try:
            response = requests.get(
                image.url, stream=True, timeout=(30, 120), headers=headers
            )
            if done and response.status_code == 200:
                # The server ignored the range, so start the file over.
                done = 0
                partial.unlink(missing_ok=True)
            elif done and response.status_code != 206:
                response.raise_for_status()
            else:
                response.raise_for_status()

            with partial.open("ab" if done else "wb") as fh:
                for chunk in response.iter_content(1024 * 512):
                    job.raise_if_cancelled()
                    if not chunk:
                        continue
                    fh.write(chunk)
                    done += len(chunk)
                    if total:
                        job.percent = min(99.0, done / total * 100)
        except requests.RequestException as exc:
            last_error = str(exc).split("\n")[0][:120]
            time.sleep(min(15, 2 ** attempt))
            continue

        if not total or partial.stat().st_size >= total:
            break
        last_error = "connection closed early"
    else:
        raise ESXiError(
            "Could not download %s after %d attempts. Last error: %s"
            % (image.name, MAX_ATTEMPTS, last_error)
        )

    got = partial.stat().st_size
    if total and got < total:
        raise ESXiError(
            "Download of %s stopped at %s of %s." % (image.name, _mb(got), _mb(total))
        )

    partial.replace(target)
    job.set(100, "downloaded %s" % _mb(got))
    log.info("cached %s (%s)", image.id, _mb(got))
    return target


def _remote_size(url: str) -> int:
    try:
        response = requests.head(url, timeout=30, allow_redirects=True)
        return int(response.headers.get("content-length") or 0)
    except (requests.RequestException, ValueError):
        return 0


def sha256_of(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _mb(value: int | float) -> str:
    value = float(value or 0)
    for unit in ("B", "KB", "MB", "GB"):
        if value < 1024 or unit == "GB":
            return "%.1f %s" % (value, unit)
        value /= 1024
    return "%.1f GB" % value


# -------------------------------------------------------------------- import

def import_image(
    session: HostSession, image: OSImage, datastore_name: str, job: Job
) -> dict:
    """Put an image on a datastore as a reusable template disk.

    qcow2 sources are expanded to raw and paired with a flat VMDK descriptor;
    VMDK sources are uploaded as-is. Either way the result is a disk ESXi can
    clone.
    """
    datastore = find_datastore(session, datastore_name)

    job.set(0, "preparing %s" % image.name)
    local = download_image(image, job)

    remote_dir = image.remote_dir()
    _ensure_directory(session, datastore.name, remote_dir)

    if image.fmt == "qcow2":
        return _import_qcow2(session, image, datastore, local, job)
    if image.fmt == "vmdk":
        return _import_vmdk(session, image, datastore, local, job)
    raise ESXiError(
        "Importing '%s' images is not supported. Upload the file to a datastore "
        "and use it directly." % image.fmt
    )


def _ensure_directory(session: HostSession, datastore: str, path: str) -> None:
    content = session.content
    file_manager = content.fileManager
    datacenter = content.rootFolder.childEntity[0]
    try:
        session.run(
            file_manager.MakeDirectory,
            name="[%s] %s" % (datastore, path),
            datacenter=datacenter,
            createParentDirectories=True,
        )
    except ESXiError as exc:
        if "already exists" not in str(exc).lower():
            raise


def _import_qcow2(session, image: OSImage, datastore, local: Path, job: Job) -> dict:
    raw_path = IMAGE_CACHE / ("%s.raw" % image.id)

    if not raw_path.exists():
        job.set(10, "expanding qcow2 to raw (no qemu-img needed)")

        def on_progress(done: int, total: int) -> None:
            job.raise_if_cancelled()
            job.percent = 10 + (done / max(1, total)) * 25

        qcow2.convert_to_raw(local, raw_path, progress=on_progress)
    else:
        job.set(35, "reusing the expanded raw image")

    size = raw_path.stat().st_size
    job.set(35, "uploading %s of disk data" % _mb(size))

    def on_upload(sent: int, total: int) -> None:
        job.raise_if_cancelled()
        job.percent = 35 + (sent / max(1, total)) * 60

    dsio.upload_file(
        session, raw_path, datastore.name, image.remote_flat(), progress=on_upload
    )

    job.set(96, "writing the VMDK descriptor")
    descriptor = qcow2.build_flat_descriptor("disk-flat.vmdk", size)
    dsio.upload_bytes(session, descriptor.encode("ascii"), datastore.name, image.remote_disk())

    job.set(100, "%s is ready to deploy" % image.name)
    return {
        "image": image.id,
        "datastore": datastore.name,
        "disk": "[%s] %s" % (datastore.name, image.remote_disk()),
        "size": size,
    }


def _import_vmdk(session, image: OSImage, datastore, local: Path, job: Job) -> dict:
    """Ubuntu ships a stream-optimised VMDK, which ESXi converts on first clone."""
    size = local.stat().st_size
    job.set(35, "uploading %s" % _mb(size))

    def on_upload(sent: int, total: int) -> None:
        job.raise_if_cancelled()
        job.percent = 35 + (sent / max(1, total)) * 62

    dsio.upload_file(
        session, local, datastore.name, image.remote_disk(), progress=on_upload
    )

    job.set(100, "%s is ready to deploy" % image.name)
    return {
        "image": image.id,
        "datastore": datastore.name,
        "disk": "[%s] %s" % (datastore.name, image.remote_disk()),
        "size": size,
    }


def find_image_disk(session: HostSession, image: OSImage) -> tuple[str, str]:
    """Locate an imported image. Returns (datastore name, datastore path)."""
    for ds in get_view(session, vim.Datastore):
        try:
            if not ds.summary.accessible:
                continue
            if dsio.file_exists(session, ds.name, image.remote_disk()):
                return ds.name, "[%s] %s" % (ds.name, image.remote_disk())
        except Exception:
            continue
    raise ESXiError(
        "%s has not been imported yet. Import it once from the Images page, then "
        "deployments take seconds." % image.name
    )


def delete_image(session: HostSession, image: OSImage) -> str:
    """Remove an imported image's files from every datastore holding them."""
    content = session.content
    file_manager = content.fileManager
    datacenter = content.rootFolder.childEntity[0]
    removed = []

    for ds in get_view(session, vim.Datastore):
        try:
            if not dsio.file_exists(session, ds.name, image.remote_disk()):
                continue
            task = session.run(
                file_manager.DeleteDatastoreFile_Task,
                name="[%s] %s" % (ds.name, image.remote_dir()),
                datacenter=datacenter,
            )
            wait_for_task(session, task, timeout=300)
            removed.append(ds.name)
        except Exception:
            continue

    if not removed:
        return "%s was not present on any datastore." % image.name
    return "%s removed from %s." % (image.name, ", ".join(removed))


def clear_cache(image: OSImage) -> str:
    """Drop the locally cached download (and any expanded raw copy)."""
    freed = 0
    for path in (image.cache_path, IMAGE_CACHE / ("%s.raw" % image.id)):
        if path.exists():
            freed += path.stat().st_size
            path.unlink()
    return "Freed %s of local cache for %s." % (_mb(freed), image.name)
