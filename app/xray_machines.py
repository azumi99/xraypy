"""Warehouse machine profiles and the capture host's local selection."""

import asyncio
import sqlite3
from contextlib import closing
from pathlib import Path

from .config import XrayMachineConfig


LEGACY_MACHINE = "DEFAULT"


def next_machine_name(warehouse: str, taken_names) -> str:
    prefix = f"{warehouse.upper()}-XRAY-"
    highest = 1
    for name in taken_names:
        parsed_prefix, separator, number = name.strip().upper().rpartition("-")
        if separator and f"{parsed_prefix}-" == prefix and number.isascii() and number.isdigit():
            highest = max(highest, int(number))
    return f"{prefix}{highest + 1:02d}"


class HostMachineDefaults:
    def __init__(self, path: str):
        self.path = Path(path)

    def _access(self, warehouse, machine_id=None):
        # This file belongs to the backend host even when the catalog uses PostgreSQL.
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.path, timeout=5)) as conn, conn:
            conn.execute("""CREATE TABLE IF NOT EXISTS host_xray_machine_default (
                warehouse TEXT PRIMARY KEY CHECK (warehouse IN ('cas', 'bgd')),
                machine_id TEXT NOT NULL
            )""")
            if machine_id is not None:
                conn.execute(
                    """INSERT INTO host_xray_machine_default (warehouse, machine_id) VALUES (?, ?)
                       ON CONFLICT (warehouse) DO UPDATE SET machine_id=excluded.machine_id""",
                    (warehouse, machine_id),
                )
                return machine_id
            row = conn.execute(
                "SELECT machine_id FROM host_xray_machine_default WHERE warehouse=?", (warehouse,),
            ).fetchone()
            return row[0] if row else LEGACY_MACHINE

    async def get(self, warehouse):
        return await asyncio.to_thread(self._access, warehouse)

    async def set(self, warehouse, machine_id):
        await asyncio.to_thread(self._access, warehouse, machine_id)


def _unused_builtin_name(warehouse, catalog) -> str:
    taken = {machine["name"].strip().upper() for machine in catalog}
    number = 1
    while (name := f"{warehouse.upper()}-XRAY-{number:02d}") in taken:
        number += 1
    return name


async def warehouse_machines(store, warehouse) -> list[dict]:
    """Every machine of a warehouse: the built-in one first, then the catalog."""
    legacy = await store.get_xray_machine(warehouse, LEGACY_MACHINE)
    rows = await store.list_xray_machines(warehouse)
    name = (legacy["name"] or "Mesin bawaan") if legacy is not None else _unused_builtin_name(warehouse, rows)
    return [{"machine_id": LEGACY_MACHINE, "name": name},
            *({"machine_id": row["machine_id"], "name": row["name"]} for row in rows)]


class MachineChoiceError(ValueError):
    pass


async def queue_machine(store, warehouse, machine_id: str | None) -> str:
    """The AWB queue a new entry joins. A single-machine warehouse needs no choice."""
    machines = await warehouse_machines(store, warehouse)
    if machine_id is None:
        if len(machines) == 1:
            return machines[0]["machine_id"]
        raise MachineChoiceError(
            "Pilih mesin X-ray sebelum memindai. Perbarui aplikasi bila pilihan mesin belum tersedia.")
    if all(machine["machine_id"] != machine_id for machine in machines):
        raise MachineChoiceError("Mesin X-ray tidak ditemukan di gudang ini.")
    return machine_id


async def machine_profile(store, settings, warehouse, machine_id):
    row = await store.get_xray_machine(warehouse, machine_id)
    if row is not None:
        return {**row, "name": row["name"] or "Mesin bawaan",
                "config": XrayMachineConfig.model_validate_json(row["config"])}
    if machine_id == LEGACY_MACHINE:
        name = _unused_builtin_name(warehouse, await store.list_xray_machines(warehouse))
        return {"machine_id": machine_id, "name": name, "config": settings.xray_machine.model_copy()}
    return None
