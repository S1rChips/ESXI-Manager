"""Image catalog, one-click deployment, and the IP scanner."""
from __future__ import annotations

from fastapi import APIRouter, Depends, Form, Query, Request

from ..deps import api_session, current_session, flash, redirect, render
from ..esxi import deploy as deploy_api
from ..esxi import images as images_api
from ..esxi import ipam as ipam_api
from ..esxi import network as net_api
from ..esxi import storage as storage_api
from ..esxi.connection import ESXiError, HostSession
from ..jobs import Job, registry
from ..models import log_activity

router = APIRouter()


# ------------------------------------------------------------------- catalog

@router.get("/images")
def images_page(request: Request, session: HostSession = Depends(current_session)):
    return render(
        request,
        "images.html",
        {
            "images": images_api.catalog_state(session),
            "datastores": storage_api.list_datastores(session),
            "jobs": [j.to_dict() for j in registry.list("image")],
            "active": "images",
        },
    )


@router.post("/images/{image_id}/import")
def import_image(
    request: Request,
    image_id: str,
    datastore: str = Form(...),
    session: HostSession = Depends(current_session),
):
    try:
        image = images_api.get_image(image_id)
    except ESXiError as exc:
        flash(request, str(exc), "danger")
        return redirect("/images")

    if image.manual:
        flash(request, image.notes, "warning")
        return redirect("/images")

    if any(j.title.endswith(image.name) for j in registry.active("image")):
        flash(request, "%s is already being imported." % image.name, "info")
        return redirect("/images")

    def work(job: Job):
        return images_api.import_image(session, image, datastore, job)

    registry.submit("image", "Import %s" % image.name, work)
    log_activity(session.address, session.username, "image.import", image.id)
    flash(
        request,
        "Importing %s. The download runs in the background -- watch the progress below."
        % image.name,
    )
    return redirect("/images")


@router.post("/images/{image_id}/delete")
def delete_image(
    request: Request, image_id: str, session: HostSession = Depends(current_session)
):
    try:
        image = images_api.get_image(image_id)
        message = images_api.delete_image(session, image)
        log_activity(session.address, session.username, "image.delete", image_id)
        flash(request, message, "warning")
    except ESXiError as exc:
        flash(request, str(exc), "danger")
    return redirect("/images")


@router.post("/images/{image_id}/clear-cache")
def clear_cache(
    request: Request, image_id: str, session: HostSession = Depends(current_session)
):
    try:
        flash(request, images_api.clear_cache(images_api.get_image(image_id)))
    except ESXiError as exc:
        flash(request, str(exc), "danger")
    return redirect("/images")


# -------------------------------------------------------------------- deploy

@router.get("/deploy")
def deploy_page(request: Request, session: HostSession = Depends(current_session)):
    return render(
        request,
        "deploy.html",
        {
            "images": images_api.catalog_state(session),
            "datastores": storage_api.list_datastores(session),
            "portgroups": net_api.list_portgroups(session),
            "subnet": ipam_api.suggest_subnet(session),
            "jobs": [j.to_dict() for j in registry.list("deploy")],
            "active": "deploy",
        },
    )


@router.post("/deploy")
def do_deploy(
    request: Request,
    image_id: str = Form(...),
    name: str = Form(...),
    cpu: int = Form(2),
    memory_mb: int = Form(2048),
    disk_gb: int = Form(0),
    datastore: str = Form(""),
    network: str = Form(""),
    nic_type: str = Form("vmxnet3"),
    username: str = Form(""),
    password: str = Form(""),
    ssh_keys: str = Form(""),
    ip_mode: str = Form("auto"),
    subnet: str = Form(""),
    static_ip: str = Form(""),
    gateway: str = Form(""),
    nameservers: str = Form("1.1.1.1,8.8.8.8"),
    packages: str = Form(""),
    power_on: str = Form("1"),
    session: HostSession = Depends(current_session),
):
    def work(job: Job):
        return deploy_api.deploy_from_image(
            session,
            job,
            image_id=image_id,
            name=name,
            cpu=cpu,
            memory_mb=memory_mb,
            disk_gb=disk_gb,
            datastore_name=datastore,
            network_name=network,
            nic_type=nic_type,
            username=username,
            password=password,
            ssh_keys=ssh_keys,
            ip_mode=ip_mode,
            subnet=subnet,
            static_ip=static_ip,
            gateway=gateway,
            nameservers=nameservers,
            packages=packages,
            power_on=bool(power_on),
        )

    job = registry.submit("deploy", "Deploy %s" % name, work)
    log_activity(session.address, session.username, "vm.deploy", name, "ok", image_id)
    flash(request, "Deploying '%s' -- this page follows the progress." % name)
    return redirect("/deploy?job=%s" % job.id)


# ----------------------------------------------------------------------- IPAM

@router.get("/network/addresses")
def addresses_page(request: Request, session: HostSession = Depends(current_session)):
    return render(
        request,
        "network/addresses.html",
        {"subnet": ipam_api.suggest_subnet(session), "scan": None, "active": "addresses"},
    )


@router.post("/network/addresses")
def scan_addresses(
    request: Request,
    cidr: str = Form(...),
    limit: int = Form(64),
    deep: str = Form(""),
    session: HostSession = Depends(current_session),
):
    scan = None
    try:
        scan = ipam_api.scan_subnet(cidr, session=session, limit=limit, deep=bool(deep))
    except ESXiError as exc:
        flash(request, str(exc), "danger")
    return render(
        request,
        "network/addresses.html",
        {
            "subnet": ipam_api.suggest_subnet(session),
            "scan": scan,
            "cidr": cidr,
            "active": "addresses",
        },
    )


# ------------------------------------------------------------------ JSON API

@router.get("/api/jobs")
def api_jobs(kind: str = "", session: HostSession = Depends(api_session)):
    return {"jobs": [j.to_dict() for j in registry.list(kind)]}


@router.get("/api/jobs/{job_id}")
def api_job(job_id: str, session: HostSession = Depends(api_session)):
    job = registry.get(job_id)
    if job is None:
        return {"detail": "No such job."}
    return job.to_dict()


@router.post("/api/jobs/{job_id}/cancel")
def api_cancel_job(job_id: str, session: HostSession = Depends(api_session)):
    return {"cancelled": registry.cancel(job_id)}


@router.get("/api/images")
def api_images(session: HostSession = Depends(api_session)):
    return {"images": images_api.catalog_state(session)}


@router.get("/api/network/free-ip")
def api_free_ip(
    cidr: str = Query(...),
    gateway: str = Query(""),
    session: HostSession = Depends(api_session),
):
    try:
        return {"ip": ipam_api.next_free_ip(cidr, session=session, gateway=gateway)}
    except ESXiError as exc:
        return {"error": str(exc)}
