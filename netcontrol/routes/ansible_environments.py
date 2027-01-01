"""Admin-only Settings catalogue: version, check and remove shared Ansible environments."""

from contextlib import contextmanager

import routes.database as db
from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field

from netcontrol import ansible_environments as environments
from netcontrol.routes.shared import _audit, _corr_id, request_session

router = APIRouter(prefix="/api/ansible-environments")


class Environment(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    name: str = Field(min_length=1, max_length=100, pattern=r"^[^\x00-\x1f]+$")
    description: str = Field(default="", max_length=1000)
    pins: environments.EnvironmentPins


class EditEnvironment(Environment):
    revision: int = Field(ge=1)


@contextmanager
def _conflicts():
    try:
        yield
    except db.AnsibleEnvironmentConflict as exc:
        if exc.tasks:
            raise HTTPException(409, "Environment in use by tasks: " + ", ".join(exc.tasks)) from exc
        raise HTTPException(409, "This environment changed or another check started. Reload and try again.") from exc
    except LookupError as exc:
        raise HTTPException(404, "Ansible environment not found") from exc


async def _record(request: Request, action: str, env_id: int, detail: str = "") -> None:
    session = request_session(request)
    await _audit(
        "config",
        f"ansible_environment.{action}",
        user=session["user"] if session else "",
        detail=f"Environment {env_id} {detail}".strip(),
        correlation_id=_corr_id(request),
    )


@router.get("")
async def list_environments():
    rows = await db.list_ansible_environments()
    for row in rows:
        row["digest"] = environments.spec_digest(row["pins"])
    return {"environments": rows}


@router.post("", status_code=201)
async def create_environment(request: Request, body: Environment):
    env_id, version = await db.save_ansible_environment(body.name, body.description, body.pins.model_dump())
    await _record(request, "create", env_id, f"version {version}")
    return {"id": env_id, "version": version}


@router.put("/{env_id}")
async def edit_environment(request: Request, env_id: int, body: EditEnvironment):
    if env_id == 0:
        raise HTTPException(409, "Built-in is read-only. Make a copy to change the pins.")
    with _conflicts():
        _, version = await db.save_ansible_environment(
            body.name, body.description, body.pins.model_dump(), env_id, body.revision
        )
    await _record(request, "edit", env_id, f"version {version}")
    return {"id": env_id, "version": version}


@router.post("/{env_id}/check")
async def check_environment(request: Request, env_id: int, revision: int = Query(ge=1)):
    with _conflicts():
        version, pins, token = await db.start_ansible_check(env_id, revision)
    result = await environments.check_environment(env_id, pins)
    with _conflicts():
        await db.finish_ansible_check(env_id, version, token, result)
    outcome = "passed" if result["ok"] else "failed"
    await _record(request, "check", env_id, f"version {version}: {outcome}")
    return result


@router.delete("/{env_id}")
async def delete_environment(request: Request, env_id: int, revision: int = Query(ge=1)):
    with _conflicts():
        try:
            await db.delete_ansible_environment(env_id, revision)
        except db.AnsibleEnvironmentConflict as exc:
            if env_id == 0 and not exc.tasks:
                raise HTTPException(409, "Built-in cannot be deleted.") from exc
            raise
    await _record(request, "delete", env_id)
    return {"ok": True}
