"""Deploy a ready-to-use VM from an imported image.

The fast path never installs anything. It copies an already-installed cloud
image disk, points a new VM at it, writes the cloud-init payload into the VM's
guestinfo, and powers it on. The guest configures its own hostname, user,
password and static IP on first boot.

Copying the disk is the only part that scales with image size, and on a local
datastore a 2-3 GB cloud image copies in a few seconds.
"""
from __future__ import annotations

import time

from pyVmomi import vim

from ..jobs import Job
from . import cloudinit, images, ipam
from .connection import (
    ESXiError,
    HostSession,
    find_datastore,
    get_view,
    wait_for_task,
)
from .vms import SCSI_CONTROLLERS, _build_nic_spec, list_vms


def deploy_from_image(
    session: HostSession,
    job: Job,
    image_id: str,
    name: str,
    cpu: int = 2,
    memory_mb: int = 2048,
    disk_gb: int = 0,
    datastore_name: str = "",
    network_name: str = "",
    nic_type: str = "vmxnet3",
    username: str = "",
    password: str = "",
    ssh_keys: str = "",
    ip_mode: str = "auto",           # auto | static | dhcp
    subnet: str = "",
    static_ip: str = "",
    gateway: str = "",
    nameservers: str = "1.1.1.1,8.8.8.8",
    packages: str = "",
    power_on: bool = True,
) -> dict:
    """Create and start a VM from a previously imported image."""
    started = time.time()
    image = images.get_image(image_id)

    if not image.cloud_init:
        raise ESXiError(
            "%s has no cloud image, so it cannot be deployed this way. %s"
            % (image.name, image.notes)
        )

    name = name.strip()
    if not name:
        raise ESXiError("Give the server a name.")
    if any(vm["name"].lower() == name.lower() for vm in list_vms(session)):
        raise ESXiError("A virtual machine named '%s' already exists." % name)

    job.set(2, "locating the %s image" % image.name)
    source_ds, source_disk = images.find_image_disk(session, image)
    datastore = find_datastore(session, datastore_name or source_ds)

    # ------------------------------------------------------------ address
    chosen_ip = ""
    prefix = 24
    if ip_mode == "static":
        if not static_ip:
            raise ESXiError("Enter the static IP address to assign.")
        chosen_ip = static_ip.strip()
        prefix = _prefix_from(subnet, 24)
    elif ip_mode == "auto":
        if not subnet:
            suggestion = ipam.suggest_subnet(session)
            subnet = suggestion["cidr"]
            gateway = gateway or suggestion["gateway"]
        if not subnet:
            raise ESXiError(
                "No subnet could be determined for automatic addressing. Enter one "
                "in CIDR form, or switch to DHCP."
            )
        job.set(6, "searching %s for a free address" % subnet)
        chosen_ip = ipam.next_free_ip(subnet, session=session, gateway=gateway)
        prefix = _prefix_from(subnet, 24)
        job.write("selected %s/%d" % (chosen_ip, prefix))

    # ------------------------------------------------------------ copy disk
    vm_dir = "%s" % name
    target_disk = "[%s] %s/%s.vmdk" % (datastore.name, vm_dir, name)

    job.set(10, "copying the image disk")
    _make_dir(session, datastore.name, vm_dir)
    _copy_disk(session, source_disk, target_disk)

    # ------------------------------------------------------------ create VM
    job.set(55, "creating the virtual machine")
    vm = _create_vm_with_disk(
        session,
        name=name,
        datastore=datastore,
        disk_path=target_disk,
        cpu=cpu,
        memory_mb=memory_mb,
        guest_id=image.guest_id,
        network_name=network_name,
        nic_type=nic_type,
    )

    if disk_gb and disk_gb * 1024 * 1024 > 0:
        try:
            job.set(65, "expanding the disk to %d GB" % disk_gb)
            _grow_disk(session, vm, disk_gb)
        except ESXiError as exc:
            job.write("disk could not be expanded: %s" % exc)

    # ------------------------------------------------------------ cloud-init
    job.set(72, "writing the cloud-init configuration")
    metadata = cloudinit.build_metadata(
        hostname=name,
        ip=chosen_ip,
        prefix=prefix,
        gateway=gateway,
        nameservers=[n.strip() for n in nameservers.split(",") if n.strip()],
        nic=image.nic_name,
    )
    userdata = cloudinit.build_userdata(
        hostname=name,
        username=username or image.default_user,
        password=password,
        ssh_keys=[k.strip() for k in ssh_keys.splitlines() if k.strip()],
        packages=[p.strip() for p in packages.replace(",", " ").split() if p.strip()],
        allow_root_ssh=bool(password),
    )
    cloudinit.apply_to_vm(session, vm, metadata, userdata)

    # ------------------------------------------------------------ power on
    if power_on:
        job.set(85, "powering on")
        wait_for_task(session, session.run(vm.PowerOnVM_Task))

    elapsed = round(time.time() - started, 1)
    job.set(100, "%s is ready in %.1f seconds" % (name, elapsed))

    return {
        "name": name,
        "moid": vm._moId,
        "ip": chosen_ip or "(from DHCP)",
        "prefix": prefix,
        "gateway": gateway,
        "username": username or image.default_user,
        "image": image.name,
        "datastore": datastore.name,
        "seconds": elapsed,
        "url": "/vms/%s" % vm._moId,
    }


# --------------------------------------------------------------------- parts

def _prefix_from(subnet: str, default: int) -> int:
    if "/" in (subnet or ""):
        try:
            return int(subnet.split("/")[1])
        except ValueError:
            pass
    return default


def _make_dir(session: HostSession, datastore: str, path: str) -> None:
    content = session.content
    datacenter = content.rootFolder.childEntity[0]
    try:
        session.run(
            content.fileManager.MakeDirectory,
            name="[%s] %s" % (datastore, path),
            datacenter=datacenter,
            createParentDirectories=True,
        )
    except ESXiError as exc:
        if "already exists" not in str(exc).lower():
            raise


def _copy_disk(session: HostSession, source: str, target: str) -> None:
    """Copy a virtual disk on the host.

    CopyVirtualDisk is used rather than CloneVM because a standalone ESXi host
    has no clone service -- that lives in vCenter.
    """
    content = session.content
    manager = content.virtualDiskManager
    if manager is None:
        raise ESXiError("This host does not expose a virtual disk manager.")
    datacenter = content.rootFolder.childEntity[0]

    spec = vim.VirtualDiskManager.VirtualDiskSpec(
        adapterType="lsiLogic", diskType="thin"
    )
    task = session.run(
        manager.CopyVirtualDisk_Task,
        sourceName=source,
        sourceDatacenter=datacenter,
        destName=target,
        destDatacenter=datacenter,
        destSpec=spec,
        force=True,
    )
    wait_for_task(session, task, timeout=1800)


def _create_vm_with_disk(
    session: HostSession,
    name: str,
    datastore,
    disk_path: str,
    cpu: int,
    memory_mb: int,
    guest_id: str,
    network_name: str,
    nic_type: str,
):
    """Build a VM around a disk that already exists, without creating a new one."""
    content = session.content
    datacenter = content.rootFolder.childEntity[0]
    vm_folder = datacenter.vmFolder
    resource_pool = datacenter.hostFolder.childEntity[0].resourcePool

    controller = SCSI_CONTROLLERS["lsilogicsas"]()
    controller.key = 1000
    controller.busNumber = 0
    controller.sharedBus = vim.vm.device.VirtualSCSIController.Sharing.noSharing

    devices = [
        vim.vm.device.VirtualDeviceSpec(
            operation=vim.vm.device.VirtualDeviceSpec.Operation.add, device=controller
        )
    ]

    # No fileOperation: the backing file already exists, so ESXi must attach it
    # rather than create a new disk.
    disk = vim.vm.device.VirtualDisk(
        backing=vim.vm.device.VirtualDisk.FlatVer2BackingInfo(
            fileName=disk_path,
            diskMode=vim.vm.device.VirtualDiskOption.DiskMode.persistent,
            thinProvisioned=True,
        ),
        controllerKey=controller.key,
        unitNumber=0,
        key=-101,
    )
    devices.append(
        vim.vm.device.VirtualDeviceSpec(
            operation=vim.vm.device.VirtualDeviceSpec.Operation.add, device=disk
        )
    )

    if network_name:
        devices.append(_build_nic_spec(session, network_name, nic_type))

    spec = vim.vm.ConfigSpec(
        name=name,
        guestId=guest_id,
        numCPUs=int(cpu),
        memoryMB=int(memory_mb),
        firmware="bios",
        deviceChange=devices,
        files=vim.vm.FileInfo(vmPathName="[%s] %s/%s.vmx" % (datastore.name, name, name)),
    )

    task = session.run(vm_folder.CreateVM_Task, config=spec, pool=resource_pool)
    wait_for_task(session, task, timeout=600)

    for vm in get_view(session, vim.VirtualMachine):
        if vm.name == name:
            return vm
    raise ESXiError("The VM was created but could not be found again.")


def _grow_disk(session: HostSession, vm, disk_gb: int) -> None:
    """Cloud images ship small; growing the disk lets the guest use the rest."""
    disk = None
    for dev in vm.config.hardware.device:
        if isinstance(dev, vim.vm.device.VirtualDisk):
            disk = dev
            break
    if disk is None:
        raise ESXiError("no virtual disk was found")

    new_kb = int(disk_gb) * 1024 * 1024
    if new_kb <= (disk.capacityInKB or 0):
        return  # already at least this big

    disk.capacityInKB = new_kb
    spec = vim.vm.ConfigSpec(
        deviceChange=[
            vim.vm.device.VirtualDeviceSpec(
                operation=vim.vm.device.VirtualDeviceSpec.Operation.edit, device=disk
            )
        ]
    )
    wait_for_task(session, session.run(vm.ReconfigVM_Task, spec=spec))
