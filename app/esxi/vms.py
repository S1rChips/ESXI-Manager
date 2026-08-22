"""Virtual machine lifecycle: create, inspect, reconfigure, snapshot, delete."""
from __future__ import annotations

from pyVmomi import vim

from .connection import (
    ESXiError,
    HostSession,
    find_datastore,
    find_vm,
    get_view,
    wait_for_task,
)

POWER_LABELS = {
    "poweredOn": "Powered on",
    "poweredOff": "Powered off",
    "suspended": "Suspended",
}

# Guest ids offered in the create form. ESXi accepts many more; these cover the
# common cases and each maps to a real vim guestId string.
GUEST_IDS = [
    ("otherGuest64", "Other (64-bit)"),
    ("ubuntu64Guest", "Ubuntu Linux (64-bit)"),
    ("debian11_64Guest", "Debian 11 (64-bit)"),
    ("debian12_64Guest", "Debian 12 (64-bit)"),
    ("centos8_64Guest", "CentOS 8 (64-bit)"),
    ("rhel8_64Guest", "Red Hat Enterprise Linux 8 (64-bit)"),
    ("rhel9_64Guest", "Red Hat Enterprise Linux 9 (64-bit)"),
    ("other5xLinux64Guest", "Other Linux 5.x (64-bit)"),
    ("windows9_64Guest", "Windows 10 (64-bit)"),
    ("windows11_64Guest", "Windows 11 (64-bit)"),
    ("windows2019srv_64Guest", "Windows Server 2019"),
    ("windows2019srvNext_64Guest", "Windows Server 2022"),
    ("freebsd13_64Guest", "FreeBSD 13 (64-bit)"),
    ("otherGuest", "Other (32-bit)"),
]

SCSI_CONTROLLERS = {
    "paravirtual": vim.vm.device.ParaVirtualSCSIController,
    "lsilogicsas": vim.vm.device.VirtualLsiLogicSASController,
    "lsilogic": vim.vm.device.VirtualLsiLogicController,
    "buslogic": vim.vm.device.VirtualBusLogicController,
}

NIC_TYPES = {
    "vmxnet3": vim.vm.device.VirtualVmxnet3,
    "e1000e": vim.vm.device.VirtualE1000e,
    "e1000": vim.vm.device.VirtualE1000,
    "vmxnet2": vim.vm.device.VirtualVmxnet2,
}


# ------------------------------------------------------------------ read side

def list_vms(session: HostSession) -> list[dict]:
    """Compact inventory rows for the VM table."""
    out = []
    for vm in get_view(session, vim.VirtualMachine):
        try:
            summary = vm.summary
            config = summary.config
            runtime = summary.runtime
            quick = summary.quickStats
            guest = summary.guest
        except Exception:
            continue  # VM vanished mid-enumeration

        power = str(runtime.powerState)
        out.append(
            {
                "moid": vm._moId,
                "name": config.name,
                "power_state": power,
                "power_label": POWER_LABELS.get(power, power),
                "guest_os": config.guestFullName,
                "guest_id": config.guestId,
                "cpu": config.numCpu or 0,
                "memory_mb": config.memorySizeMB or 0,
                "provisioned": summary.storage.committed + summary.storage.uncommitted
                if summary.storage
                else 0,
                "used_storage": summary.storage.committed if summary.storage else 0,
                "cpu_usage_mhz": quick.overallCpuUsage or 0,
                "mem_usage_mb": quick.guestMemoryUsage or 0,
                "host_mem_mb": quick.hostMemoryUsage or 0,
                "uptime": quick.uptimeSeconds or 0,
                "hostname": (guest.hostName if guest else "") or "",
                "ip": (guest.ipAddress if guest else "") or "",
                "tools_status": str(guest.toolsStatus) if guest and guest.toolsStatus else "",
                "tools_running": str(guest.toolsRunningStatus)
                if guest and guest.toolsRunningStatus
                else "",
                "annotation": (config.annotation or "").strip(),
                "template": bool(config.template),
                "vmpath": config.vmPathName,
                "connection_state": str(runtime.connectionState),
                "question": bool(runtime.question),
            }
        )
    return sorted(out, key=lambda v: v["name"].lower())


def vm_detail(session: HostSession, moid: str) -> dict:
    """Full device-level view for the VM detail page."""
    vm = find_vm(session, moid)
    config = vm.config
    summary = vm.summary
    guest = vm.guest
    runtime = vm.runtime

    disks, nics, controllers, cdroms, other = [], [], [], [], []
    for dev in (config.hardware.device if config else []):
        label = dev.deviceInfo.label if dev.deviceInfo else type(dev).__name__

        if isinstance(dev, vim.vm.device.VirtualDisk):
            backing = dev.backing
            disks.append(
                {
                    "key": dev.key,
                    "label": label,
                    "capacity": (dev.capacityInKB or 0) * 1024,
                    "capacity_gb": round((dev.capacityInKB or 0) / 1024 / 1024, 2),
                    "file": getattr(backing, "fileName", ""),
                    "thin": bool(getattr(backing, "thinProvisioned", False)),
                    "mode": getattr(backing, "diskMode", ""),
                    "datastore": getattr(getattr(backing, "datastore", None), "name", ""),
                    "unit": dev.unitNumber,
                    "controller_key": dev.controllerKey,
                }
            )
        elif isinstance(dev, vim.vm.device.VirtualEthernetCard):
            backing = dev.backing
            if isinstance(backing, vim.vm.device.VirtualEthernetCard.NetworkBackingInfo):
                network = backing.deviceName
            elif isinstance(
                backing,
                vim.vm.device.VirtualEthernetCard.DistributedVirtualPortBackingInfo,
            ):
                network = "dvPortgroup %s" % backing.port.portgroupKey
            else:
                network = getattr(backing, "deviceName", "")
            nics.append(
                {
                    "key": dev.key,
                    "label": label,
                    "type": type(dev).__name__.replace("Virtual", ""),
                    "mac": dev.macAddress or "",
                    "mac_type": dev.addressType or "",
                    "network": network,
                    "connected": bool(dev.connectable.connected) if dev.connectable else False,
                    "start_connected": bool(dev.connectable.startConnected)
                    if dev.connectable
                    else False,
                }
            )
        elif isinstance(dev, vim.vm.device.VirtualSCSIController):
            controllers.append(
                {
                    "key": dev.key,
                    "label": label,
                    "type": type(dev).__name__.replace("Virtual", ""),
                    "sharing": str(dev.sharedBus) if dev.sharedBus else "",
                }
            )
        elif isinstance(dev, vim.vm.device.VirtualCdrom):
            cdroms.append(
                {
                    "key": dev.key,
                    "label": label,
                    "connected": bool(dev.connectable.connected) if dev.connectable else False,
                    "iso": getattr(dev.backing, "fileName", "")
                    if isinstance(dev.backing, vim.vm.device.VirtualCdrom.IsoBackingInfo)
                    else "",
                }
            )
        elif not isinstance(dev, (vim.vm.device.VirtualIDEController,
                                  vim.vm.device.VirtualPS2Controller,
                                  vim.vm.device.VirtualPCIController,
                                  vim.vm.device.VirtualSIOController,
                                  vim.vm.device.VirtualKeyboard,
                                  vim.vm.device.VirtualPointingDevice)):
            other.append({"key": dev.key, "label": label, "type": type(dev).__name__})

    power = str(runtime.powerState)
    return {
        "moid": vm._moId,
        "name": config.name if config else summary.config.name,
        "power_state": power,
        "power_label": POWER_LABELS.get(power, power),
        "guest_os": config.guestFullName if config else "",
        "guest_id": config.guestId if config else "",
        "hardware_version": config.version if config else "",
        "uuid": config.uuid if config else "",
        "instance_uuid": config.instanceUuid if config else "",
        "cpu": config.hardware.numCPU if config else 0,
        "cores_per_socket": (config.hardware.numCoresPerSocket or 1) if config else 1,
        "memory_mb": config.hardware.memoryMB if config else 0,
        "annotation": (config.annotation or "") if config else "",
        "vmpath": config.files.vmPathName if config else "",
        "boot_delay": config.bootOptions.bootDelay if config and config.bootOptions else 0,
        "firmware": config.firmware if config else "",
        "nested_hv": bool(config.nestedHVEnabled) if config else False,
        "cpu_hotadd": bool(config.cpuHotAddEnabled) if config else False,
        "mem_hotadd": bool(config.memoryHotAddEnabled) if config else False,
        "tools_status": str(guest.toolsStatus) if guest and guest.toolsStatus else "",
        "tools_version": guest.toolsVersion if guest else "",
        "hostname": (guest.hostName if guest else "") or "",
        "ip": (guest.ipAddress if guest else "") or "",
        "ips": [
            {"ip": ip.ipAddress, "prefix": ip.prefixLength, "nic": nic.network}
            for nic in (guest.net or [])
            for ip in (nic.ipConfig.ipAddress if nic.ipConfig else [])
        ]
        if guest
        else [],
        "cpu_usage_mhz": summary.quickStats.overallCpuUsage or 0,
        "mem_usage_mb": summary.quickStats.guestMemoryUsage or 0,
        "host_mem_mb": summary.quickStats.hostMemoryUsage or 0,
        "uptime": summary.quickStats.uptimeSeconds or 0,
        "committed": summary.storage.committed if summary.storage else 0,
        "uncommitted": summary.storage.uncommitted if summary.storage else 0,
        "disks": disks,
        "nics": nics,
        "controllers": controllers,
        "cdroms": cdroms,
        "other_devices": other,
        "snapshots": list_snapshots(session, moid),
        "question": _pending_question(vm),
    }


def _pending_question(vm) -> dict | None:
    question = vm.runtime.question
    if not question:
        return None
    return {
        "id": question.id,
        "text": question.text,
        "choices": [
            {"key": c.key, "label": c.label} for c in (question.choice.choiceInfo or [])
        ]
        if question.choice
        else [],
    }


def answer_question(session: HostSession, moid: str, question_id: str, choice: str) -> str:
    vm = find_vm(session, moid)
    session.run(vm.AnswerVM, questionId=question_id, answerChoice=choice)
    return "Answer submitted to the virtual machine."


# ----------------------------------------------------------------- power ops

def power_action(session: HostSession, moid: str, action: str) -> str:
    vm = find_vm(session, moid)
    state = vm.runtime.powerState

    if action == "on":
        if state == vim.VirtualMachinePowerState.poweredOn:
            return "'%s' is already powered on." % vm.name
        wait_for_task(session, session.run(vm.PowerOnVM_Task))
        return "'%s' powered on." % vm.name

    if action == "off":
        if state == vim.VirtualMachinePowerState.poweredOff:
            return "'%s' is already powered off." % vm.name
        wait_for_task(session, session.run(vm.PowerOffVM_Task))
        return "'%s' powered off." % vm.name

    if action == "reset":
        wait_for_task(session, session.run(vm.ResetVM_Task))
        return "'%s' reset." % vm.name

    if action == "suspend":
        wait_for_task(session, session.run(vm.SuspendVM_Task))
        return "'%s' suspended." % vm.name

    if action == "shutdown":
        _require_tools(vm, "a graceful guest shutdown")
        session.run(vm.ShutdownGuest)
        return "Guest shutdown requested for '%s'." % vm.name

    if action == "restart":
        _require_tools(vm, "a graceful guest restart")
        session.run(vm.RebootGuest)
        return "Guest restart requested for '%s'." % vm.name

    if action == "standby":
        _require_tools(vm, "guest standby")
        session.run(vm.StandbyGuest)
        return "Guest standby requested for '%s'." % vm.name

    raise ESXiError("Unknown power action '%s'." % action)


def _require_tools(vm, what: str) -> None:
    running = vm.guest.toolsRunningStatus if vm.guest else None
    if running != "guestToolsRunning":
        raise ESXiError(
            "VMware Tools is not running in '%s', so %s is not possible. "
            "Use the hard power option instead." % (vm.name, what)
        )


# --------------------------------------------------------------- create / delete

def create_vm(
    session: HostSession,
    name: str,
    cpu: int,
    cores_per_socket: int,
    memory_mb: int,
    disk_gb: int,
    datastore_name: str,
    guest_id: str = "otherGuest64",
    network_name: str = "",
    nic_type: str = "vmxnet3",
    scsi_type: str = "paravirtual",
    thin: bool = True,
    firmware: str = "bios",
    iso_path: str = "",
    annotation: str = "",
    power_on: bool = False,
) -> str:
    """Build a VM from scratch on this host."""
    name = name.strip()
    if not name:
        raise ESXiError("Give the virtual machine a name.")
    if any(vm["name"].lower() == name.lower() for vm in list_vms(session)):
        raise ESXiError("A virtual machine named '%s' already exists." % name)
    if cpu < 1 or memory_mb < 4 or disk_gb < 1:
        raise ESXiError("CPU, memory and disk must all be positive.")
    if cores_per_socket < 1 or cpu % cores_per_socket:
        raise ESXiError("vCPU count must divide evenly by cores-per-socket.")

    content = session.content
    datacenter = content.rootFolder.childEntity[0]
    vm_folder = datacenter.vmFolder
    compute = datacenter.hostFolder.childEntity[0]
    resource_pool = compute.resourcePool

    datastore = find_datastore(session, datastore_name)
    if (datastore.summary.freeSpace or 0) < disk_gb * 1024**3 and not thin:
        raise ESXiError(
            "Datastore '%s' has less free space than the %d GB thick disk requested."
            % (datastore_name, disk_gb)
        )

    devices = []

    controller_cls = SCSI_CONTROLLERS.get(scsi_type)
    if controller_cls is None:
        raise ESXiError("Unknown SCSI controller type '%s'." % scsi_type)
    controller = controller_cls()
    controller.key = 1000
    controller.busNumber = 0
    controller.sharedBus = vim.vm.device.VirtualSCSIController.Sharing.noSharing
    devices.append(
        vim.vm.device.VirtualDeviceSpec(
            operation=vim.vm.device.VirtualDeviceSpec.Operation.add, device=controller
        )
    )

    disk_backing = vim.vm.device.VirtualDisk.FlatVer2BackingInfo(
        diskMode=vim.vm.device.VirtualDiskOption.DiskMode.persistent,
        thinProvisioned=bool(thin),
        eagerlyScrub=False,
        fileName="[%s]" % datastore.name,
    )
    disk = vim.vm.device.VirtualDisk(
        backing=disk_backing,
        capacityInKB=int(disk_gb) * 1024 * 1024,
        controllerKey=controller.key,
        unitNumber=0,
        key=-101,
    )
    devices.append(
        vim.vm.device.VirtualDeviceSpec(
            operation=vim.vm.device.VirtualDeviceSpec.Operation.add,
            fileOperation=vim.vm.device.VirtualDeviceSpec.FileOperation.create,
            device=disk,
        )
    )

    if network_name:
        devices.append(_build_nic_spec(session, network_name, nic_type))

    # The CD/DVD drive is deliberately *not* part of this spec: it hangs off an
    # IDE controller that ESXi only materialises once the VM exists, so adding it
    # here fails with "Invalid configuration for device". It is attached below.

    spec = vim.vm.ConfigSpec(
        name=name,
        guestId=guest_id,
        numCPUs=int(cpu),
        numCoresPerSocket=int(cores_per_socket),
        memoryMB=int(memory_mb),
        firmware=("efi" if firmware == "efi" else "bios"),
        annotation=annotation or "",
        deviceChange=devices,
        files=vim.vm.FileInfo(vmPathName="[%s]" % datastore.name),
    )

    task = session.run(vm_folder.CreateVM_Task, config=spec, pool=resource_pool)
    wait_for_task(session, task)

    vm = _find_by_name(session, name)
    notes = []

    try:
        _attach_cdrom(session, vm, iso_path)
    except ESXiError as exc:
        notes.append("the CD/DVD drive could not be attached (%s)" % exc)

    if power_on:
        try:
            wait_for_task(session, session.run(vm.PowerOnVM_Task))
            notes.insert(0, "powered on")
        except ESXiError as exc:
            notes.append("power on failed (%s)" % exc)

    if notes:
        return "Virtual machine '%s' created; %s." % (name, ", ".join(notes))
    return "Virtual machine '%s' created." % name


def _attach_cdrom(session: HostSession, vm, iso_path: str = "") -> None:
    """Add a CD/DVD drive to an existing VM, backed by `iso_path` when given."""
    controller = None
    used_units: dict[int, set[int]] = {}
    for dev in vm.config.hardware.device:
        if isinstance(dev, vim.vm.device.VirtualIDEController):
            controller = controller or dev
            used_units.setdefault(dev.key, set())
        if getattr(dev, "controllerKey", None) in used_units:
            used_units[dev.controllerKey].add(dev.unitNumber)

    if controller is None:
        raise ESXiError("the VM has no IDE controller")

    taken = used_units.get(controller.key, set())
    unit = next((u for u in (0, 1) if u not in taken), None)
    if unit is None:
        raise ESXiError("both IDE slots are already in use")

    cdrom = vim.vm.device.VirtualCdrom()
    cdrom.controllerKey = controller.key
    cdrom.unitNumber = unit
    cdrom.key = -103
    if iso_path:
        cdrom.backing = vim.vm.device.VirtualCdrom.IsoBackingInfo(fileName=iso_path)
    else:
        cdrom.backing = vim.vm.device.VirtualCdrom.RemotePassthroughBackingInfo(
            deviceName="", exclusive=False
        )
    cdrom.connectable = vim.vm.device.VirtualDevice.ConnectInfo(
        startConnected=bool(iso_path), connected=False, allowGuestControl=True
    )

    spec = vim.vm.ConfigSpec(
        deviceChange=[
            vim.vm.device.VirtualDeviceSpec(
                operation=vim.vm.device.VirtualDeviceSpec.Operation.add, device=cdrom
            )
        ]
    )
    wait_for_task(session, session.run(vm.ReconfigVM_Task, spec=spec))


def _find_by_name(session: HostSession, name: str):
    for vm in get_view(session, vim.VirtualMachine):
        if vm.name == name:
            return vm
    raise ESXiError("Could not locate the virtual machine '%s' after creation." % name)


def _build_nic_spec(session: HostSession, network_name: str, nic_type: str):
    nic_cls = NIC_TYPES.get(nic_type)
    if nic_cls is None:
        raise ESXiError("Unknown adapter type '%s'." % nic_type)

    network = None
    for net in get_view(session, vim.Network):
        if net.name == network_name:
            network = net
            break
    if network is None:
        raise ESXiError("Port group '%s' does not exist on this host." % network_name)

    nic = nic_cls()
    nic.backing = vim.vm.device.VirtualEthernetCard.NetworkBackingInfo(
        deviceName=network_name, network=network, useAutoDetect=False
    )
    nic.connectable = vim.vm.device.VirtualDevice.ConnectInfo(
        startConnected=True, allowGuestControl=True, connected=False
    )
    # "assigned" means "vCenter picks the MAC" and a standalone host rejects it;
    # "generated" makes ESXi allocate one itself.
    nic.addressType = "generated"
    nic.key = -102
    return vim.vm.device.VirtualDeviceSpec(
        operation=vim.vm.device.VirtualDeviceSpec.Operation.add, device=nic
    )


def delete_vm(session: HostSession, moid: str) -> str:
    vm = find_vm(session, moid)
    name = vm.name
    if vm.runtime.powerState == vim.VirtualMachinePowerState.poweredOn:
        wait_for_task(session, session.run(vm.PowerOffVM_Task))
    wait_for_task(session, session.run(vm.Destroy_Task))
    return "Virtual machine '%s' and its files were deleted." % name


def unregister_vm(session: HostSession, moid: str) -> str:
    vm = find_vm(session, moid)
    name = vm.name
    if vm.runtime.powerState == vim.VirtualMachinePowerState.poweredOn:
        raise ESXiError("Power off '%s' before removing it from the inventory." % name)
    session.run(vm.UnregisterVM)
    return "'%s' was removed from the inventory; its files remain on disk." % name


# ------------------------------------------------------------------ reconfigure

def reconfigure_vm(
    session: HostSession,
    moid: str,
    name: str | None = None,
    cpu: int | None = None,
    cores_per_socket: int | None = None,
    memory_mb: int | None = None,
    annotation: str | None = None,
) -> str:
    vm = find_vm(session, moid)
    spec = vim.vm.ConfigSpec()
    changes = []

    powered_on = vm.runtime.powerState == vim.VirtualMachinePowerState.poweredOn

    if name and name != vm.name:
        spec.name = name
        changes.append("name -> %s" % name)

    if cpu and cpu != vm.config.hardware.numCPU:
        if powered_on and not vm.config.cpuHotAddEnabled:
            raise ESXiError(
                "CPU hot-add is disabled on this VM, so vCPUs cannot change while "
                "it is running. Power it off first."
            )
        if powered_on and cpu < vm.config.hardware.numCPU:
            raise ESXiError("vCPUs cannot be removed from a running VM.")
        spec.numCPUs = int(cpu)
        changes.append("vCPU -> %d" % cpu)

    if cores_per_socket:
        target_cpu = cpu or vm.config.hardware.numCPU
        if target_cpu % cores_per_socket:
            raise ESXiError("vCPU count must divide evenly by cores-per-socket.")
        if cores_per_socket != (vm.config.hardware.numCoresPerSocket or 1):
            spec.numCoresPerSocket = int(cores_per_socket)
            changes.append("cores/socket -> %d" % cores_per_socket)

    if memory_mb and memory_mb != vm.config.hardware.memoryMB:
        if powered_on and not vm.config.memoryHotAddEnabled:
            raise ESXiError(
                "Memory hot-add is disabled on this VM, so RAM cannot change while "
                "it is running. Power it off first."
            )
        if powered_on and memory_mb < vm.config.hardware.memoryMB:
            raise ESXiError("Memory cannot be reduced on a running VM.")
        spec.memoryMB = int(memory_mb)
        changes.append("memory -> %d MB" % memory_mb)

    if annotation is not None and annotation != (vm.config.annotation or ""):
        spec.annotation = annotation
        changes.append("notes updated")

    if not changes:
        return "Nothing to change."

    wait_for_task(session, session.run(vm.ReconfigVM_Task, spec=spec))
    return "'%s' reconfigured (%s)." % (vm.name, "; ".join(changes))


def add_disk(
    session: HostSession, moid: str, size_gb: int, thin: bool = True, datastore_name: str = ""
) -> str:
    vm = find_vm(session, moid)
    if size_gb < 1:
        raise ESXiError("Disk size must be at least 1 GB.")

    controller = None
    used_units: set[int] = set()
    for dev in vm.config.hardware.device:
        if isinstance(dev, vim.vm.device.VirtualSCSIController):
            controller = controller or dev
        if isinstance(dev, vim.vm.device.VirtualDisk):
            used_units.add(dev.unitNumber)
    if controller is None:
        raise ESXiError("This VM has no SCSI controller to attach a disk to.")

    unit = next(u for u in range(0, 16) if u != 7 and u not in used_units)

    backing = vim.vm.device.VirtualDisk.FlatVer2BackingInfo(
        diskMode=vim.vm.device.VirtualDiskOption.DiskMode.persistent,
        thinProvisioned=bool(thin),
        fileName="[%s]" % datastore_name if datastore_name else "",
    )
    disk = vim.vm.device.VirtualDisk(
        backing=backing,
        capacityInKB=int(size_gb) * 1024 * 1024,
        controllerKey=controller.key,
        unitNumber=unit,
        key=-1,
    )
    spec = vim.vm.ConfigSpec(
        deviceChange=[
            vim.vm.device.VirtualDeviceSpec(
                operation=vim.vm.device.VirtualDeviceSpec.Operation.add,
                fileOperation=vim.vm.device.VirtualDeviceSpec.FileOperation.create,
                device=disk,
            )
        ]
    )
    wait_for_task(session, session.run(vm.ReconfigVM_Task, spec=spec))
    return "Added a %d GB %s disk to '%s'." % (
        size_gb,
        "thin" if thin else "thick",
        vm.name,
    )


def resize_disk(session: HostSession, moid: str, device_key: int, size_gb: int) -> str:
    vm = find_vm(session, moid)
    disk = _device_by_key(vm, device_key, vim.vm.device.VirtualDisk, "disk")
    new_kb = int(size_gb) * 1024 * 1024
    if new_kb <= (disk.capacityInKB or 0):
        raise ESXiError(
            "Virtual disks can only grow. Current size is %.2f GB."
            % ((disk.capacityInKB or 0) / 1024 / 1024)
        )
    disk.capacityInKB = new_kb
    spec = vim.vm.ConfigSpec(
        deviceChange=[
            vim.vm.device.VirtualDeviceSpec(
                operation=vim.vm.device.VirtualDeviceSpec.Operation.edit, device=disk
            )
        ]
    )
    wait_for_task(session, session.run(vm.ReconfigVM_Task, spec=spec))
    return "Disk expanded to %d GB on '%s'." % (size_gb, vm.name)


def remove_disk(session: HostSession, moid: str, device_key: int, delete_files: bool = True) -> str:
    vm = find_vm(session, moid)
    disk = _device_by_key(vm, device_key, vim.vm.device.VirtualDisk, "disk")
    device_spec = vim.vm.device.VirtualDeviceSpec(
        operation=vim.vm.device.VirtualDeviceSpec.Operation.remove, device=disk
    )
    if delete_files:
        device_spec.fileOperation = (
            vim.vm.device.VirtualDeviceSpec.FileOperation.destroy
        )
    wait_for_task(
        session,
        session.run(vm.ReconfigVM_Task, spec=vim.vm.ConfigSpec(deviceChange=[device_spec])),
    )
    return "Disk removed from '%s'%s." % (
        vm.name,
        " and deleted from disk" if delete_files else "",
    )


def add_nic(session: HostSession, moid: str, network_name: str, nic_type: str = "vmxnet3") -> str:
    vm = find_vm(session, moid)
    spec = vim.vm.ConfigSpec(deviceChange=[_build_nic_spec(session, network_name, nic_type)])
    wait_for_task(session, session.run(vm.ReconfigVM_Task, spec=spec))
    return "Network adapter on '%s' attached to '%s'." % (vm.name, network_name)


def edit_nic(
    session: HostSession,
    moid: str,
    device_key: int,
    network_name: str = "",
    connected: bool | None = None,
) -> str:
    vm = find_vm(session, moid)
    nic = _device_by_key(vm, device_key, vim.vm.device.VirtualEthernetCard, "network adapter")

    if network_name:
        network = None
        for net in get_view(session, vim.Network):
            if net.name == network_name:
                network = net
                break
        if network is None:
            raise ESXiError("Port group '%s' does not exist on this host." % network_name)
        nic.backing = vim.vm.device.VirtualEthernetCard.NetworkBackingInfo(
            deviceName=network_name, network=network, useAutoDetect=False
        )

    if connected is not None:
        if nic.connectable is None:
            nic.connectable = vim.vm.device.VirtualDevice.ConnectInfo()
        nic.connectable.connected = bool(connected)
        nic.connectable.startConnected = bool(connected)

    spec = vim.vm.ConfigSpec(
        deviceChange=[
            vim.vm.device.VirtualDeviceSpec(
                operation=vim.vm.device.VirtualDeviceSpec.Operation.edit, device=nic
            )
        ]
    )
    wait_for_task(session, session.run(vm.ReconfigVM_Task, spec=spec))
    return "Network adapter updated on '%s'." % vm.name


def remove_nic(session: HostSession, moid: str, device_key: int) -> str:
    vm = find_vm(session, moid)
    nic = _device_by_key(vm, device_key, vim.vm.device.VirtualEthernetCard, "network adapter")
    spec = vim.vm.ConfigSpec(
        deviceChange=[
            vim.vm.device.VirtualDeviceSpec(
                operation=vim.vm.device.VirtualDeviceSpec.Operation.remove, device=nic
            )
        ]
    )
    wait_for_task(session, session.run(vm.ReconfigVM_Task, spec=spec))
    return "Network adapter removed from '%s'." % vm.name


def mount_iso(session: HostSession, moid: str, device_key: int, iso_path: str) -> str:
    vm = find_vm(session, moid)
    cdrom = _device_by_key(vm, device_key, vim.vm.device.VirtualCdrom, "CD/DVD drive")
    if iso_path:
        cdrom.backing = vim.vm.device.VirtualCdrom.IsoBackingInfo(fileName=iso_path)
    else:
        cdrom.backing = vim.vm.device.VirtualCdrom.RemotePassthroughBackingInfo(
            deviceName="", exclusive=False
        )
    if cdrom.connectable is None:
        cdrom.connectable = vim.vm.device.VirtualDevice.ConnectInfo()
    cdrom.connectable.connected = bool(iso_path)
    cdrom.connectable.startConnected = bool(iso_path)
    cdrom.connectable.allowGuestControl = True

    spec = vim.vm.ConfigSpec(
        deviceChange=[
            vim.vm.device.VirtualDeviceSpec(
                operation=vim.vm.device.VirtualDeviceSpec.Operation.edit, device=cdrom
            )
        ]
    )
    wait_for_task(session, session.run(vm.ReconfigVM_Task, spec=spec))
    return "ISO mounted on '%s'." % vm.name if iso_path else "ISO ejected from '%s'." % vm.name


def _device_by_key(vm, key: int, expected_type, label: str):
    for dev in vm.config.hardware.device:
        if dev.key == int(key):
            if not isinstance(dev, expected_type):
                raise ESXiError("Device %s on '%s' is not a %s." % (key, vm.name, label))
            return dev
    raise ESXiError("No %s with key %s on '%s'." % (label, key, vm.name))


# ------------------------------------------------------------------ snapshots

def list_snapshots(session: HostSession, moid: str) -> list[dict]:
    vm = find_vm(session, moid)
    if not vm.snapshot:
        return []
    current = vm.snapshot.currentSnapshot

    def walk(nodes, depth=0):
        out = []
        for node in nodes:
            out.append(
                {
                    "id": node.id,
                    "name": node.name,
                    "description": node.description or "",
                    "created": node.createTime,
                    "state": str(node.state),
                    "depth": depth,
                    "is_current": bool(current and node.snapshot == current),
                }
            )
            out.extend(walk(node.childSnapshotList or [], depth + 1))
        return out

    return walk(vm.snapshot.rootSnapshotList or [])


def create_snapshot(
    session: HostSession,
    moid: str,
    name: str,
    description: str = "",
    memory: bool = False,
    quiesce: bool = False,
) -> str:
    vm = find_vm(session, moid)
    if not name.strip():
        raise ESXiError("Give the snapshot a name.")
    task = session.run(
        vm.CreateSnapshot_Task,
        name=name,
        description=description,
        memory=bool(memory),
        quiesce=bool(quiesce),
    )
    wait_for_task(session, task, timeout=1800)
    return "Snapshot '%s' created for '%s'." % (name, vm.name)


def _find_snapshot(vm, snapshot_id: int):
    def walk(nodes):
        for node in nodes:
            if node.id == int(snapshot_id):
                return node.snapshot
            found = walk(node.childSnapshotList or [])
            if found:
                return found
        return None

    if not vm.snapshot:
        return None
    return walk(vm.snapshot.rootSnapshotList or [])


def revert_snapshot(session: HostSession, moid: str, snapshot_id: int) -> str:
    vm = find_vm(session, moid)
    snapshot = _find_snapshot(vm, snapshot_id)
    if snapshot is None:
        raise ESXiError("Snapshot %s no longer exists." % snapshot_id)
    wait_for_task(session, session.run(snapshot.RevertToSnapshot_Task), timeout=1800)
    return "'%s' reverted to the selected snapshot." % vm.name


def delete_snapshot(session: HostSession, moid: str, snapshot_id: int, children: bool = False) -> str:
    vm = find_vm(session, moid)
    snapshot = _find_snapshot(vm, snapshot_id)
    if snapshot is None:
        raise ESXiError("Snapshot %s no longer exists." % snapshot_id)
    wait_for_task(
        session,
        session.run(snapshot.RemoveSnapshot_Task, removeChildren=bool(children)),
        timeout=3600,
    )
    return "Snapshot deleted from '%s'." % vm.name


def delete_all_snapshots(session: HostSession, moid: str) -> str:
    vm = find_vm(session, moid)
    if not vm.snapshot:
        return "'%s' has no snapshots." % vm.name
    wait_for_task(session, session.run(vm.RemoveAllSnapshots_Task), timeout=3600)
    return "All snapshots consolidated and removed for '%s'." % vm.name


# ---------------------------------------------------------------------- clone

def clone_vm(session: HostSession, moid: str, new_name: str, power_on: bool = False) -> str:
    """Clone within a single host.

    Standalone ESXi has no vCenter clone service, so this registers a full copy
    by re-creating the VM from the source configuration and copying its disks.
    """
    source = find_vm(session, moid)
    if source.runtime.powerState == vim.VirtualMachinePowerState.poweredOn:
        raise ESXiError(
            "Power off '%s' before cloning it. A standalone ESXi host cannot make "
            "a hot clone." % source.name
        )
    if any(vm["name"].lower() == new_name.lower() for vm in list_vms(session)):
        raise ESXiError("A virtual machine named '%s' already exists." % new_name)

    content = session.content
    datacenter = content.rootFolder.childEntity[0]
    vm_folder = datacenter.vmFolder
    resource_pool = datacenter.hostFolder.childEntity[0].resourcePool

    spec = vim.vm.CloneSpec(
        location=vim.vm.RelocateSpec(pool=resource_pool),
        powerOn=bool(power_on),
        template=False,
    )
    task = session.run(
        source.CloneVM_Task, folder=vm_folder, name=new_name, spec=spec
    )
    wait_for_task(session, task, timeout=3600)
    return "'%s' cloned to '%s'." % (source.name, new_name)


# -------------------------------------------------------------------- console

def console_ticket(session: HostSession, moid: str) -> dict:
    """A one-shot ticket the browser uses to open the ESXi remote console."""
    vm = find_vm(session, moid)
    ticket = session.run(session.si.content.sessionManager.AcquireCloneTicket)
    return {
        "host": session.address,
        "port": session.port,
        "vm_id": vm._moId,
        "ticket": ticket,
        "name": vm.name,
        "url": "https://%s/ui/webconsole.html?vmId=%s&vmName=%s&serverGuid=&host=%s&sessionTicket=%s&thumbprint="
        % (session.address, vm._moId, vm.name, session.address, ticket),
    }
