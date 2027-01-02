"""Canonical Ansible environment pins and checks against an isolated runner image."""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
from functools import lru_cache
from pathlib import Path

from packaging.utils import canonicalize_name
from packaging.version import Version
from pydantic import BaseModel, ConfigDict, Field, field_validator

from netcontrol import ansible_isolation as runner
from netcontrol.ansible_stream import FRAME_OUTPUT, StreamError, decode_broker_message

_COLLECTION = re.compile(r"[a-z][a-z0-9_]*\.[a-z][a-z0-9_]*==[0-9]+\.[0-9]+\.[0-9]+")
_PACKAGE = re.compile(r"([a-zA-Z0-9](?:[a-zA-Z0-9._-]*[a-zA-Z0-9])?)==([0-9][a-zA-Z0-9.!+_-]*)")


def _pins(values: list[str], *, packages: bool) -> list[str]:
    pins: dict[str, str] = {}
    for entry in values:
        if len(entry) > 200 or not (_PACKAGE if packages else _COLLECTION).fullmatch(entry):
            raise ValueError("Use name==version for packages and namespace.name==1.2.3 for collections.")
        name, version = entry.split("==")
        if packages:
            name = canonicalize_name(name)
            Version(version)  # Reject malformed releases even when all characters are safe.
        if name in pins:
            raise ValueError(f"List {name} only once.")
        pins[name] = version
    return sorted(f"{name}=={version}" for name, version in pins.items())


class EnvironmentPins(BaseModel):
    model_config = ConfigDict(extra="forbid")
    ansible_core: str = Field(max_length=32, pattern=r"^2\.[0-9]+\.[0-9]+$")
    collections: list[str] = Field(default_factory=list, max_length=256)
    packages: list[str] = Field(default_factory=list, max_length=256)

    @field_validator("ansible_core")
    @classmethod
    def supported_core(cls, value: str) -> str:
        if not (Version("2.20") <= Version(value) < Version("2.23")) or str(Version(value)) != value:
            raise ValueError("Pin a supported ansible-core release (2.20.x through 2.22.x).")
        return value

    @field_validator("collections")
    @classmethod
    def collection_pins(cls, values: list[str]) -> list[str]:
        return _pins(values, packages=False)

    @field_validator("packages")
    @classmethod
    def package_pins(cls, values: list[str]) -> list[str]:
        pins = _pins(values, packages=True)
        if any(pin.startswith(("ansible==", "ansible-core==", "ansible-runner==")) for pin in pins):
            raise ValueError("Use the Ansible version field. The runner is supplied by the host.")
        return pins


@lru_cache(maxsize=1)
def builtin_pins() -> dict:
    """Read the same release inputs as the runner Dockerfile, not the server's installed packages."""
    # Only app startup needs the build inputs. Schema upgrades also import
    # this module from a checkout containing just routes/ and netcontrol/.
    from tools.check_ansible_collections import read_pins
    from tools.runner_requirements import ROOTS, parse_lock

    root = Path(__file__).resolve().parents[1]
    errors: list[str] = []
    collections = read_pins(root, errors)
    if errors:
        raise ValueError("Invalid release collection pins")
    lock = parse_lock((root / "requirements-lock.txt").read_text(encoding="utf-8"))
    versions = {name: lock[name][0].split("==", 1)[1].split()[0] for name in ROOTS if name in lock}
    core = versions.pop("ansible-core")
    versions.pop("ansible-runner")
    return EnvironmentPins(
        ansible_core=core,
        collections=[f"{name}=={version}" for name, version in collections.items()],
        packages=[f"{name}=={version}" for name, version in versions.items()],
    ).model_dump()


def encode_pins(pins: dict) -> str:
    return json.dumps(pins, sort_keys=True, separators=(",", ":"))


def spec_digest(pins: dict) -> str:
    return hashlib.sha256(encode_pins(pins).encode()).hexdigest()


def _dependency_problems(report: object) -> list[str]:
    """Never count an older runner's pin-only report as a dependency check."""
    labels = {
        "missing": "Missing dependencies",
        "incompatible": "Incompatible dependencies",
        "unreadable": "Could not read dependency requirements for",
    }
    invalid = ["Dependency check unavailable. Check the runner service version and image metadata."]
    if not isinstance(report, dict) or report.keys() != labels.keys():
        return invalid
    problems = []
    for kind, label in labels.items():
        names = report[kind]
        if not isinstance(names, list) or not all(
            isinstance(name, str) and re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._-]{0,199}", name) for name in names
        ):
            return invalid
        if names:
            problems.append(f"{label}: {', '.join(names)}.")
    return problems


def _compare(pins: dict, output: bytes, *, include_lock: bool = False) -> dict:
    observed = json.loads(output)
    if not isinstance(observed, dict):
        raise ValueError
    core = observed.get("ansible_core")
    collections = observed.get("collections")
    packages = observed.get("packages")
    if not isinstance(core, str) or not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", core):
        raise ValueError
    if not isinstance(collections, list) or not isinstance(packages, list):
        raise ValueError
    if not all(isinstance(pin, str) for pin in collections + packages):
        raise ValueError
    installed = _pins(collections, packages=False)
    libraries = set(_pins(packages, packages=True))
    problems = _dependency_problems(observed.get("dependencies"))
    if core != pins["ansible_core"] or f"ansible-core=={core}" not in libraries:
        problems.append("Ansible does not match the pinned version.")
    if not any(pin.startswith("ansible-runner==2.4.") for pin in libraries):
        problems.append("The image requires ansible-runner 2.4.")
    if installed != pins["collections"]:
        problems.append("Installed collections differ from the pins.")
    missing = sorted(set(pins["packages"]) - libraries)
    if missing:
        problems.append("Missing packages: " + ", ".join(missing))
    result = {"ok": not problems, "error": " ".join(problems), "ansible_core": core, "collections": installed}
    if include_lock and not problems:
        result["lock"] = {"collections": installed, "packages": sorted(libraries)}
    return result


async def check_environment(env_id: int, pins: dict, *, include_lock: bool = False, for_run: bool = False) -> dict:
    """Publish only validated readings. No fallback to packages in the web server."""
    result: dict = {"ok": False, "error": "The runner could not check this image. Check Docker and the Ansible tools."}
    try:
        async with asyncio.timeout(45):
            # An exact copy can be checked using the shipped image.
            image_id = 0 if pins == builtin_pins() else env_id
            probe = runner.RunConnection.check_run if for_run else runner.RunConnection.check
            conn = await probe(image_id, spec_digest(pins))
            try:
                output = bytearray()
                async for kind, payload in conn.frames():
                    if kind == FRAME_OUTPUT:
                        if len(output) + len(payload) > 1024 * 1024:
                            raise ValueError
                        output.extend(payload)
                        continue
                    message = decode_broker_message(payload)
                    if message.get("type") == "refused":
                        if for_run and message.get("reason") in ("unknown_environment", "not_built"):
                            result["missing"] = True
                        result["error"] = {
                            "unknown_environment": "No image is registered for these pins on this server.",
                            "busy": "The runner is busy. Try again.",
                            "not_built": "The Built-in image is unavailable. Check Docker and the runner image.",
                        }.get(message.get("reason", ""), "The runner refused the check. Check the runner service version.")
                    elif message.get("type") == "started":
                        environment = message.get("environment")
                        if not isinstance(environment, dict) or environment.get("network") != "none":
                            raise ValueError
                        if for_run:
                            if environment.get("site_isolation") is not True:
                                raise ValueError
                            result["device_relay"] = environment.get("device_relay") is True
                        server, image = environment["server"], environment["image"]
                        if not isinstance(server, str) or not isinstance(image, str) or len(server) > 255:
                            raise ValueError
                        if not re.fullmatch("sha256:[0-9a-f]{64}", image):
                            raise ValueError
                        result.update(server=server, image=image)
                    elif message.get("type") == "ended" and "image" in result:
                        if message.get("reason") == "exited" and message.get("exit_code") == 0:
                            result.update(_compare(pins, bytes(output), include_lock=include_lock))
            finally:
                await conn.close()
    except runner.BrokerUnavailable:
        result["error"] = "The runner service does not answer on this server."
    except (runner.BrokerClosed, runner.BrokerSilent, TimeoutError, OSError):
        result["error"] = "The runner check was interrupted or timed out. Try again."
    except (StreamError, ValueError, KeyError, TypeError, RecursionError):
        result["error"] = "The runner returned invalid version or collection data."
    return result
