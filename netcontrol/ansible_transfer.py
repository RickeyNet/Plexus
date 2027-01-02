"""Catalogue side of the root-only environment transfer command, inside the app container."""

import asyncio
import json
import sys

import routes.database as db

from netcontrol.ansible_environments import builtin_pins, check_environment, spec_digest
from netcontrol.routes.ansible_environments import Environment


async def transfer(operation: str, data: dict) -> dict:
    rows = await db.list_ansible_environments()
    if operation == "export":
        for row in rows:
            if row["name"] == data["name"] and row["version"] == data["version"]:
                pins = row["pins"]
                if pins == builtin_pins():
                    raise ValueError("Built-in and exact copies use the release bundle.")
                result = await check_environment(row["id"], pins, include_lock=True)
                if not result["ok"]:
                    raise ValueError(result["error"])
                return {
                    "name": row["name"],
                    "version": row["version"],
                    "pins": pins,
                    "digest": spec_digest(pins),
                    "image": result["image"],
                    "lock": result["lock"],
                }
        raise ValueError("No current environment with that name and version.")

    environment = Environment(name=data["name"], pins=data["pins"])
    pins = environment.pins.model_dump()
    if pins == builtin_pins() or spec_digest(pins) != data["digest"]:
        raise ValueError("Built-in or inconsistent environment pins.")
    lock = data["lock"]
    required = {*pins["packages"], f"ansible-core=={pins['ansible_core']}"}
    if lock["collections"] != pins["collections"] or not required.issubset(lock["packages"]):
        raise ValueError("The environment lock does not match its pins.")
    # Never repoint an existing task by editing its environment. A standby
    # can already see the source's catalogue through the shared database.
    match = next((row for row in rows if row["pins"] == pins), None)
    if not match and any(row["name"] == environment.name for row in rows):
        raise ValueError("That name has different pins. Rename the environment first.")
    if operation == "validate":
        return {}
    if operation != "import":
        raise ValueError("Unknown operation.")
    if match:
        env_id, version = match["id"], match["version"]
    else:
        env_id, version = await db.save_ansible_environment(environment.name, "", pins)
    await db.add_audit_event(
        "config",
        "ansible_environment.import",
        user="host administrator",
        detail=f"Environment {env_id} version {version}, source version {data['version']}, image {data['image']}",
    )
    return {"id": env_id, "version": version}


async def main() -> None:
    try:
        print(json.dumps(await transfer(sys.argv[1], json.load(sys.stdin))))
    except ValueError as exc:
        raise SystemExit(str(exc)) from exc
    finally:
        await db.close_db_pool()


if __name__ == "__main__":
    asyncio.run(main())
