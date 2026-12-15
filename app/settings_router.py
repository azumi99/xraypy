"""Application settings and warehouse-scoped monitoring."""

import asyncio
import sqlite3

import asyncpg
from typing import Annotated, Literal
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, StringConstraints

from .config import XrayMachineConfig
from .security import require_operator
from .live import site_control_lock
from .tunnel_manager import manager
from .warehouse import current_warehouse
from .xray_machines import LEGACY_MACHINE, machine_profile, next_machine_name

router = APIRouter(prefix="/settings", tags=["settings"])


async def load_xray_machine(request: Request) -> XrayMachineConfig:
    stored = await request.app.state.store.get_xray_device(current_warehouse())
    if stored is None:
        return request.app.state.settings.xray_machine.model_copy()
    return XrayMachineConfig.model_validate_json(stored)


@router.get("/xray-machine")
async def xray_machine(request: Request, _: None = Depends(require_operator)):
    config = await load_xray_machine(request)
    return JSONResponse(config.model_dump(by_alias=True), headers={"Cache-Control": "no-store"})


@router.put("/xray-machine")
async def save_xray_machine(config: XrayMachineConfig, request: Request, _: None = Depends(require_operator)):
    if set(XrayMachineConfig.model_fields) - {"capture_direction"} - config.model_fields_set:
        raise HTTPException(422, "Lengkapi semua field data mesin X-ray.")
    async with site_control_lock(request.app):
        profile = await selected_machine(request, LEGACY_MACHINE)
        config.capture_direction = profile["config"].capture_direction
        await save_unique_machine(request.app.state.store.save_xray_device(
            current_warehouse(), config.model_dump_json(by_alias=True), device_name=profile["name"],
        ))
    return JSONResponse(config.model_dump(by_alias=True), headers={"Cache-Control": "no-store"})


MachineId = Annotated[str, StringConstraints(pattern=r"^[A-Z0-9][A-Z0-9_-]{0,31}$")]


class MachineData(BaseModel):
    config: XrayMachineConfig


class HostDefault(BaseModel):
    machine_id: MachineId


async def selected_machine(request, machine_id=None):
    state = request.app.state
    site = current_warehouse()
    if machine_id is None:
        machine_id = await state.host_machine_defaults.get(site)
    profile = await machine_profile(state.store, state.settings, site, machine_id)
    if profile is None:
        raise HTTPException(404, "Mesin X-ray tidak ditemukan di warehouse ini. Pilih mesin default di Setting.")
    return profile


@router.get("/xray-machines")
async def list_machines(request: Request, _: None = Depends(require_operator)):
    state = request.app.state
    site = current_warehouse()
    legacy = await selected_machine(request, LEGACY_MACHINE)
    rows = await state.store.list_xray_machines(site)
    items = [legacy, *[{**item, "config": XrayMachineConfig.model_validate_json(item["config"])} for item in rows]]
    return JSONResponse({
        "default_id": await state.host_machine_defaults.get(site),
        "next_name": next_machine_name(site, (item["name"] for item in items)),
        "can_set_default": state.settings.live_mirror.mode != "monitor",
        "items": [{**item, "config": item["config"].model_dump(by_alias=True)} for item in items],
    }, headers={"Cache-Control": "no-store"})


async def save_unique_machine(operation):
    try:
        return await operation
    except (asyncpg.UniqueViolationError, sqlite3.IntegrityError) as exc:
        constraint = getattr(exc, "constraint_name", None)
        if constraint in ("unique_xray_device_normalized_name", "xray_device_pkey") or (
            isinstance(exc, sqlite3.IntegrityError)
            and ("unique_xray_device_normalized_name" in str(exc) or str(exc) == "UNIQUE constraint failed: xray_device.device_name")
        ):
            raise HTTPException(409, "Nama profil bawaan sudah dipakai.") from exc
        if constraint == "unique_xray_device_name" or str(exc) == "duplicate xray device name":
            raise HTTPException(409, "Nama perangkat sudah dipakai di warehouse ini.") from exc
        raise


@router.post("/xray-machines", status_code=201)
async def create_machine(body: MachineData, request: Request, _: None = Depends(require_operator)):
    site = current_warehouse()
    store = request.app.state.store
    config = body.config.model_dump_json(by_alias=True)
    machine_id = uuid4().hex.upper()
    # The database arbitrates if two hosts choose the same available name.
    for attempt in range(4):
        machines = await store.list_xray_machines(site)
        legacy = await selected_machine(request, LEGACY_MACHINE)
        name = next_machine_name(site, (item["name"] for item in [legacy, *machines]))
        try:
            created = await save_unique_machine(store.write_xray_machine(site, machine_id, name, config, create=True))
        except HTTPException as exc:
            if exc.status_code != 409 or attempt == 3:
                raise
        else:
            if created:
                return {"machine_id": machine_id, "name": name}
            break
    raise HTTPException(409, "Mesin belum tersimpan. Coba lagi.")


@router.put("/xray-machines/host-default")
async def set_host_default(body: HostDefault, request: Request, _: None = Depends(require_operator)):
    state = request.app.state
    if state.settings.live_mirror.mode == "monitor":
        raise HTTPException(409, "Atur mesin default dari aplikasi lokal di PC capture.")
    async with site_control_lock(request.app):
        runtime = getattr(state, "warehouse_runtimes", {}).get(current_warehouse())
        pipeline = runtime.pipeline if runtime else None
        if pipeline is not None and pipeline.session.running:
            raise HTTPException(409, "Hentikan sesi X-ray sebelum mengganti mesin default.")
        await selected_machine(request, body.machine_id)
        await state.host_machine_defaults.set(current_warehouse(), body.machine_id)
    return {"default_id": body.machine_id}


@router.put("/xray-machines/{machine_id}")
async def edit_machine(machine_id: MachineId, body: MachineData, request: Request, _: None = Depends(require_operator)):
    async with site_control_lock(request.app):
        profile = await selected_machine(request, machine_id)
        body.config.capture_direction = profile["config"].capture_direction
        store = request.app.state.store
        config = body.config.model_dump_json(by_alias=True)
        if machine_id == LEGACY_MACHINE:
            await save_unique_machine(store.save_xray_device(current_warehouse(), config, device_name=profile["name"]))
        elif not await save_unique_machine(store.write_xray_machine(current_warehouse(), machine_id, profile["name"], config)):
            raise HTTPException(404, "Mesin X-ray tidak ditemukan.")
    return {"machine_id": machine_id}


@router.get("/capture-direction")
async def capture_direction(request: Request, _: None = Depends(require_operator)):
    profile = await selected_machine(request)
    return JSONResponse({"direction": profile["config"].capture_direction, "machine_id": profile["machine_id"],
                         "machine_name": profile["name"]}, headers={"Cache-Control": "no-store"})


@router.put("/capture-direction")
async def save_capture_direction(direction: Literal["left_to_right", "right_to_left"], request: Request,
                                 machine_id: MachineId | None = None, _: None = Depends(require_operator)):
    async with site_control_lock(request.app):
        profile = await selected_machine(request)
        active_id = profile["machine_id"]
        if machine_id is not None and machine_id != active_id:
            raise HTTPException(409, "Mesin default berubah. Muat ulang halaman X-ray.")
        config = profile["config"]
        config.capture_direction = direction
        store = request.app.state.store
        data = config.model_dump_json(by_alias=True)
        if active_id == LEGACY_MACHINE:
            await save_unique_machine(store.save_xray_device(current_warehouse(), data, device_name=profile["name"]))
        elif not await store.write_xray_machine(current_warehouse(), active_id, profile["name"], data):
            raise HTTPException(404, "Mesin X-ray tidak ditemukan.")
    return {"direction": direction}


@router.get("/tunnels")
async def tunnel_status(_: None = Depends(require_operator)):
    site = current_warehouse()
    return JSONResponse({"warehouse": site, "manifest": manager.status(site), "database": manager.status("db")},
                        headers={"Cache-Control": "no-store"})


@router.post("/tunnels/manifest/{action}")
async def control_manifest(action: Literal["start", "stop", "restart"], request: Request,
                           _: None = Depends(require_operator)):
    site = current_warehouse()
    async with site_control_lock(request.app):
        status = manager.status(site)
        if not status["enabled"]:
            raise HTTPException(409, "Tunnel manifest belum dikonfigurasi")
        runtimes = getattr(request.app.state, "warehouse_runtimes", {})
        runtime = runtimes.get(site)
        pipeline = runtime.pipeline if runtime else getattr(request.app.state, "pipeline", None) if site == "bgd" else None
        if action in ("stop", "restart") and pipeline is not None and pipeline.session.running:
            raise HTTPException(409, "Hentikan sesi scan sebelum menghentikan atau me-restart tunnel")
        getattr(manager, action)(site)
    return {"warehouse": site, "manifest": manager.status(site)}


@router.get("/sync")
async def sync_monitoring(request: Request, _: None = Depends(require_operator)):
    sync = getattr(request.app.state, "photo_sync", None)
    result = {"enabled": bool(sync and sync.enabled), "items": {}}
    if not result["enabled"]:
        return JSONResponse(result, headers={"Cache-Control": "no-store"})
    site = current_warehouse()
    refs = await request.app.state.store.list_photo_references()
    statuses = await asyncio.to_thread(sync.status, site, refs)
    summary = {"synced": 0, "pending": 0, "failed": 0, "unknown": 0, "total": len(refs)}
    for value in statuses.values():
        summary[value] = summary.get(value, 0) + 1
    result["items"][site] = summary
    return JSONResponse(result, headers={"Cache-Control": "no-store"})
