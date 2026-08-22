# ESXi Manager

A Python web console for standalone **VMware ESXi** hosts. You sign in with the host's
IP address and credentials, and manage it from the browser: create and delete virtual
machines, reconfigure hardware, take snapshots, edit switches and port groups, and set
and watch bandwidth limits.

It talks to the host over the real vSphere API (`pyVmomi`), so every change lands on
ESXi itself and shows up in the host's own UI. **No vCenter is required.**

---

## What it does

**Connect**
- Sign-in screen takes the ESXi IP/hostname, username, password and port.
- Optionally remembers hosts; passwords are encrypted with a local key before storage.
- Live SOAP sessions are kept warm with a keepalive and reaped when idle.

**Dashboard**
- CPU, memory, storage and VM counts at a glance.
- Live CPU/memory and network throughput charts on 20-second real-time samples.
- Recent host tasks and events.

**Virtual machines**
- Create from scratch: name, guest OS, vCPU/cores-per-socket, memory, disk size and
  provisioning, datastore, SCSI controller, port group, adapter type, BIOS/UEFI, and an
  installation ISO picked from the datastores.
- Power: on, off, reset, suspend, plus graceful guest shutdown/restart/standby via
  VMware Tools.
- Reconfigure CPU, memory, name and notes — with hot-add rules enforced up front so you
  get a clear message instead of an SDK fault.
- Disks: add, expand, remove. Adapters: add, move between port groups, connect/disconnect,
  remove. CD/DVD: mount and eject ISOs.
- Snapshots: create (with optional memory state and quiescing), revert, delete, delete all.
- Clone, unregister, or delete with its files.
- Per-VM performance page: network, packets, CPU, memory and disk charts.
- Answers pending VM questions (the prompts that block a boot).

**Quick deploy — a running server in seconds**
- Built-in catalog of official cloud images: Ubuntu Server 24.04 and 22.04, Debian 12
  and 13. Downloaded once (with resume across dropped connections), converted if needed,
  and stored on a datastore as a reusable template disk.
- Deploying copies that disk, builds a VM around it and powers it on. **Nothing is
  installed at deploy time**, which is what keeps it under a minute.
- The guest configures itself on first boot from cloud-init delivered through VMware
  `guestinfo`: hostname, login user, password, SSH keys, extra packages, and a static IP.
- **Automatic IP selection** — scans the subnet, skips anything ESXi already knows about
  or that answers ping/TCP, and assigns the first genuinely free address.
- Live progress for both the import and the deployment, with a log.

**IP address scanner**
- Sweep any subnet and see every address as free, in use, or reserved.

**Networking and traffic**
- Virtual switches: create, edit ports/MTU/uplinks, delete.
- Port groups: create, rename, re-VLAN, delete.
- Security policy (promiscuous mode, MAC changes, forged transmits) and NIC teaming.
- VMkernel adapters, physical NICs with link state and speed, DNS and routing.
- **Traffic shaping**: set average / peak / burst limits on a port group or as a switch
  default, in Mbit/s and MB — the app converts to the Kbit/s the API expects and rejects
  invalid combinations before sending them.
- **Traffic dashboard**: live per-VM receive/transmit rates, peaks, dropped packets, and
  which shaping limit is actually in effect for each VM.

**Storage**
- Datastore capacity, type, VMFS/NAS detail and storage adapters.
- Datastore file browser with folder creation and file deletion.

**Activity**
- Host tasks and events, plus a local audit log of every change this console made.

---

## Requirements

- Python 3.10 or newer
- Network access to the ESXi host on its management port (443 by default)
- An ESXi account with enough privileges (`root` works; a dedicated role is better)

## Install

```bash
pip install -r requirements.txt
```

## Run

```bash
python run.py
```

Then open <http://localhost:8000> and sign in with your ESXi IP and credentials.

Useful flags:

```bash
python run.py --port 9000 --reload
```

## Configuration

Copy `.env.example` to `.env` and edit as needed. Every value can also be set as an
environment variable.

| Variable | Default | Meaning |
| --- | --- | --- |
| `ESXI_MGR_HOST` | `0.0.0.0` | Bind address for the web UI |
| `ESXI_MGR_PORT` | `8000` | Bind port |
| `ESXI_MGR_SECRET_KEY` | auto | Cookie signing key; generated into `data/secret.key` if unset |
| `ESXI_MGR_SESSION_TIMEOUT` | `60` | Minutes of inactivity before a host session is dropped |
| `ESXI_MGR_VERIFY_SSL` | `false` | Verify the ESXi TLS certificate |

`ESXI_MGR_VERIFY_SSL` defaults to `false` because ESXi ships with a self-signed
certificate. Set it to `true` once you have installed a trusted certificate on the host.

## Tests

```bash
python -m pytest tests/ -q
```

The suite runs without an ESXi host: it covers routing and auth redirects, the
bandwidth-unit conversions, and renders every authenticated page against stubbed
inventory data.

---

## How it fits together

```
run.py                  launcher
app/
  main.py               FastAPI app, error handlers, template filters
  config.py             settings and the persisted secret key
  deps.py               session dependency, flash messages, rendering
  models.py             SQLite: saved hosts + audit log
  crypto.py             Fernet encryption for stored passwords
  esxi/
    connection.py       SmartConnect sessions, keepalive, task waiting
    host.py             host summary, services, firewall, NTP, power, events
    vms.py              VM lifecycle, devices, snapshots, clone, console
    network.py          switches, port groups, adapters, traffic shaping
    storage.py          datastores, file browser, ISO discovery
    perf.py             real-time performance counters
  routers/              one module per section of the UI + /api for the charts
  templates/            Jinja2 pages
  static/               CSS and a dependency-free canvas chart library
```

There are no CDN assets — the charts are drawn by a small canvas module in
`app/static/js/app.js` — so the console works on an isolated management network.

## JSON API

The pages poll these; they are equally usable directly. All require an active session
cookie and return `401` otherwise.

| Endpoint | Returns |
| --- | --- |
| `GET /api/summary` | Host summary |
| `GET /api/vms` | VM inventory |
| `GET /api/vms/{moid}` | Full VM detail |
| `GET /api/vms/{moid}/metrics?samples=N` | Per-VM performance series |
| `GET /api/metrics/host?samples=N` | Host performance series |
| `GET /api/traffic?samples=N` | Host + per-VM network throughput |
| `GET /api/network/portgroups` · `/vswitches` · `/pnics` | Network inventory |
| `GET /api/storage/datastores` · `/isos` | Storage inventory |
| `GET /api/tasks` | Recent tasks and events |
| `GET /api/counters` | Every performance counter the host collects |

Interactive docs are at `/docs`.

---

## How fast is "quick deploy", really

| Step | Time |
| --- | --- |
| Copy the image disk | a few seconds on a local datastore |
| Create the VM | ~1 second |
| Power on | ~1 second |
| Guest boots and applies cloud-init | ~15–30 seconds to SSH |

So **Ubuntu and Debian are genuinely ready in well under a minute.**

### Windows Server 2019 is different, and it is worth being clear about it

Windows cannot hit that target on a first install, for two reasons that are outside this
app's control:

1. **There is no Windows cloud image.** Microsoft publishes none, so there is nothing
   pre-installed to copy.
2. **The evaluation ISO cannot be downloaded automatically.** It sits behind a sign-up
   form on the Microsoft Evaluation Center, and the direct links are session-bound and
   rotate. There is no stable URL to fetch.

A Windows install from ISO takes roughly **20–40 minutes**, whatever drives it. The way
to get fast Windows deployments is to pay that cost once:

1. Download the evaluation ISO from Microsoft yourself.
2. Upload it to a datastore using the built-in file browser.
3. Create a VM with the ISO attached and install Windows.
4. Run `sysprep /generalize /oobe /shutdown` inside the guest.
5. Keep that VM as a template — cloning it produces a new Windows server in seconds.

The **OS images** page spells these steps out in the UI as well.

## Notes and limits

- **Traffic shaping is per port group, not per VM.** That is how a standard vSwitch
  works: the limit applies to every port in the group, so each attached VM gets its own
  allowance rather than sharing one. The traffic page shows which limit governs each VM.
- **Shaping is outbound only** on a standard virtual switch. Inbound shaping requires a
  distributed switch, which needs vCenter.
- **Cloning requires the VM to be powered off** — a standalone host cannot make a hot clone.
- **The VM console** is served by the host's own web UI. The console page mints a
  single-use ticket and links straight into it, so you are not asked to log in twice.
  Your browser must trust or bypass the host certificate.
- Credentials are only stored if you tick "save the password", and are encrypted with the
  key in `data/secret.key`. Keep that file out of version control (`.gitignore` already
  excludes it) and treat the machine running this app as trusted.
- This console has no user accounts of its own: anyone who can reach the port can attempt
  to sign in to your ESXi host through it. Bind it to a management network, or put it
  behind a reverse proxy with authentication.
