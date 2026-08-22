"""Build cloud-init payloads and hand them to a VM through VMware guestinfo.

Cloud images ship a `DataSourceVMware` that reads its configuration out of the
VM's own `guestinfo.*` variables. That means we can set the hostname, password,
SSH keys and a static IP with no ISO, no DHCP and no network callback -- the
guest configures itself on first boot, which is what keeps deployment under a
minute.
"""
from __future__ import annotations

import base64
import json
import uuid

from pyVmomi import vim

from .connection import HostSession, wait_for_task


def _b64(text: str) -> str:
    return base64.b64encode(text.encode("utf-8")).decode("ascii")


def build_metadata(
    hostname: str,
    ip: str = "",
    prefix: int = 24,
    gateway: str = "",
    nameservers: list[str] | None = None,
    nic: str = "ens192",
) -> str:
    """netplan-style network config, which cloud-init applies verbatim."""
    meta: dict = {
        "instance-id": "iid-%s" % uuid.uuid4(),
        "local-hostname": hostname,
    }

    if ip:
        ethernet: dict = {
            "match": {"name": "e*"},          # ens192/eth0 naming varies by image
            "set-name": nic,
            "dhcp4": False,
            "addresses": ["%s/%d" % (ip, prefix)],
        }
        if gateway:
            # `gateway4` is deprecated in netplan; a default route is the
            # supported spelling and works on both old and new releases.
            ethernet["routes"] = [{"to": "default", "via": gateway}]
        if nameservers:
            ethernet["nameservers"] = {"addresses": list(nameservers)}
        meta["network"] = {
            "version": 2,
            "ethernets": {nic: ethernet},
        }
    else:
        meta["network"] = {
            "version": 2,
            "ethernets": {nic: {"match": {"name": "e*"}, "set-name": nic, "dhcp4": True}},
        }

    # cloud-init accepts JSON for metadata, which avoids hand-rolling YAML.
    return json.dumps(meta, indent=2)


def build_userdata(
    hostname: str,
    username: str = "",
    password: str = "",
    ssh_keys: list[str] | None = None,
    packages: list[str] | None = None,
    run_commands: list[str] | None = None,
    allow_root_ssh: bool = False,
) -> str:
    """A #cloud-config document. Written as text so the output stays readable."""
    lines = ["#cloud-config", "hostname: %s" % hostname, "manage_etc_hosts: true"]

    if username:
        lines += [
            "users:",
            "  - name: %s" % username,
            "    sudo: ALL=(ALL) NOPASSWD:ALL",
            "    groups: [adm, sudo]",
            "    shell: /bin/bash",
            "    lock_passwd: false",
        ]
        if ssh_keys:
            lines.append("    ssh_authorized_keys:")
            for key in ssh_keys:
                lines.append("      - %s" % key.strip())

    if password:
        lines += [
            "chpasswd:",
            "  expire: false",
            "  list: |",
        ]
        if username:
            lines.append("    %s:%s" % (username, password))
        lines.append("    root:%s" % password)
        lines.append("ssh_pwauth: true")

    if allow_root_ssh:
        lines.append("disable_root: false")

    if packages:
        lines.append("package_update: true")
        lines.append("packages:")
        for pkg in packages:
            lines.append("  - %s" % pkg)

    commands = list(run_commands or [])
    if allow_root_ssh:
        commands = [
            "sed -i 's/^#*PermitRootLogin.*/PermitRootLogin yes/' /etc/ssh/sshd_config",
            "sed -i 's/^#*PasswordAuthentication.*/PasswordAuthentication yes/' /etc/ssh/sshd_config",
            "systemctl restart ssh || systemctl restart sshd || true",
        ] + commands

    if commands:
        lines.append("runcmd:")
        for cmd in commands:
            lines.append("  - %s" % cmd)

    return "\n".join(lines) + "\n"


def guestinfo_options(metadata: str, userdata: str) -> list:
    """The extraConfig entries DataSourceVMware looks for."""
    return [
        vim.option.OptionValue(key="guestinfo.metadata", value=_b64(metadata)),
        vim.option.OptionValue(key="guestinfo.metadata.encoding", value="base64"),
        vim.option.OptionValue(key="guestinfo.userdata", value=_b64(userdata)),
        vim.option.OptionValue(key="guestinfo.userdata.encoding", value="base64"),
    ]


def apply_to_vm(session: HostSession, vm, metadata: str, userdata: str) -> None:
    """Write the cloud-init payload into an existing VM's configuration."""
    spec = vim.vm.ConfigSpec(extraConfig=guestinfo_options(metadata, userdata))
    wait_for_task(session, session.run(vm.ReconfigVM_Task, spec=spec))
