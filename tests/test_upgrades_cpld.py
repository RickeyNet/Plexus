"""The upgrade campaign's Firmware (CPLD) phase on a Catalyst 9400 chassis.

Read-only until every gate passes; the standby supervisor is upgraded
before anything touches the active, and the switchover is left to the
operator; a single supervisor reloads and is re-read; a device the phase
does not apply to is skipped.  Every reply is invented.
"""

from __future__ import annotations

import pytest
from netcontrol.routes import upgrades

import test_upgrades_activate_commit as activate_tests
from test_upgrades_activate_commit import _DUPLEX_COLD, _DUPLEX_HOT, _SIMPLEX, _final_status
from test_upgrades_chassis_health import _boot, _chassis, _ChassisConn, _single_sup

_patched = activate_tests._patched

_DEV = {
    "id": 42,
    "ip_address": "192.0.2.10",
    "target_image": "cat9k_iosxe.17.15.05.SPA.bin",
    "verify_status": "completed",
}
_INSTALL_COMMITTED = "IMG   C    17.15.05.0.1\nAuto abort timer: inactive\n"
_INSTALL_OPEN = "IMG   U    17.15.05.0.1\nIMG   C    17.12.04.0.1\nAuto abort timer: active\n"
_SERVICE_INTERNAL = "show running-config | include ^service internal"
_UPGRADE_STANDBY = "upgrade hw-programmable cpld filename bootflash: rp standby"
_UPGRADE_ACTIVE = "upgrade hw-programmable cpld filename bootflash: rp active"
_OLD, _NEW = "19032905", "20062105"


def _platform(sups: dict[int, str], chassis: str = "C9407R", sup_model: str = "C9400-SUP-1") -> str:
    """A 9400 ``show platform``: a line card in slot 1 and ``sups`` (slot -> CPLD)."""
    inventory = "1         C9400-LC-48U        ok                    2w1d\n"
    inventory += "".join(f"{s}         {sup_model}         ok                    2w1d\n" for s in sups)
    cpld = "1         17101705            17.10.1r\n"
    cpld += "".join(f"{s}         {v}            17.10.1r\n" for s, v in sups.items())
    return (
        f"Chassis type: {chassis}\n\n"
        "Slot      Type                State                 Insert time (ago)\n"
        "--------- ------------------- --------------------- -----------------\n"
        f"{inventory}\n"
        "Slot      CPLD Version        Firmware Version\n"
        "--------- ------------------- ---------------------------------------\n"
        f"{cpld}"
    )


class _CpldConn(_ChassisConn):
    """``_ChassisConn`` that also records timing and configuration sends."""

    def __init__(self, *args, timing: dict[str, str] | None = None, alive: bool = True, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self._timing = timing or {}
        self._alive = alive

    def send_command_timing(self, command: str, **_: object) -> str:
        self.commands.append(command)
        return self._timing.get(command, "")

    def send_config_set(self, commands: list[str], **_: object) -> str:
        self.commands.extend(f"config: {c}" for c in commands)
        return ""

    def is_alive(self) -> bool:
        return self._alive


def _conn(
    platform: list[str],
    *,
    redundancy: list[str] | None = None,
    modules: str | None = None,
    install: str = _INSTALL_COMMITTED,
    boot: str | None = None,
    service_internal: list[str] | None = None,
    version: str = "17.15.05",
    **kwargs,
) -> _CpldConn:
    return _CpldConn(
        [version],
        redundancy or [_DUPLEX_HOT, _DUPLEX_COLD, _DUPLEX_HOT],
        scripts={
            "show platform": platform,
            "show module": [modules or _chassis(sw="17.15.05")],
            "show install summary": [install],
            "show boot": [boot or _boot()],
            _SERVICE_INTERNAL: service_internal or ["", "service internal\n"],
        },
        **kwargs,
    )


@pytest.fixture
def cpld(_patched, monkeypatch: pytest.MonkeyPatch):
    for name in ("CPLD_CHECK_INTERVAL", "CPLD_STANDBY_RELOAD_WAIT", "CPLD_STANDBY_HOT_WAIT"):
        monkeypatch.setattr(upgrades, name, 0)
    return _patched


async def _run(patched, conn, options: dict | None = None, dev: dict | None = None) -> None:
    patched["holder"]["conn"] = conn
    await upgrades._device_cpld(1, dev or _DEV, {}, {}, options or {})


def _changes(conn: _CpldConn) -> list[str]:
    """Every command that changes the switch."""
    return [c for c in conn.commands if c.startswith(("upgrade ", "config: ", "redundancy ", "y"))]


def _error(patched) -> str:
    errors = [w["error_message"] for w in patched["db"] if "error_message" in w]
    return errors[-1] if errors else ""


# ── Nothing sent ────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_refused_before_verify(cpld) -> None:
    conn = _conn([_platform({3: _OLD, 4: _OLD})])
    await _run(cpld, conn, dev={**_DEV, "verify_status": "failed"})
    assert conn.commands == []
    assert _final_status(cpld["db"], "cpld_status") == "failed"
    assert "run Verify first" in _error(cpld)


@pytest.mark.asyncio
async def test_refused_when_not_on_target(cpld) -> None:
    conn = _conn([_platform({3: _OLD, 4: _OLD})], version="17.12.04")
    await _run(cpld, conn)
    assert _changes(conn) == []
    assert "Not on the target release" in _error(cpld)


@pytest.mark.asyncio
async def test_up_to_date_sends_nothing(cpld) -> None:
    conn = _conn([_platform({3: _NEW, 4: _NEW})])
    await _run(cpld, conn)
    assert _changes(conn) == []
    assert _final_status(cpld["db"], "cpld_status") == "completed"
    assert any("up to date" in m for _, m in cpld["emits"])


@pytest.mark.asyncio
async def test_other_chassis_is_skipped(cpld) -> None:
    conn = _conn([_platform({3: _OLD}, chassis="C9606R", sup_model="C9600-SUP-1")])
    await _run(cpld, conn)
    assert _changes(conn) == []
    assert _final_status(cpld["db"], "cpld_status") == "skipped"


@pytest.mark.asyncio
async def test_unreadable_platform_refuses(cpld) -> None:
    conn = _conn(["% Invalid input detected at '^' marker.\n"])
    await _run(cpld, conn)
    assert _changes(conn) == []
    assert _final_status(cpld["db"], "cpld_status") == "failed"
    assert "Cannot read the supervisor CPLD versions" in _error(cpld)


@pytest.mark.asyncio
async def test_release_missing_from_cisco_table_refuses(cpld) -> None:
    conn = _conn([_platform({3: _OLD, 4: _OLD})], version="17.19.01")
    await _run(cpld, conn, dev={**_DEV, "target_image": "cat9k_iosxe.17.19.01.SPA.bin"})
    assert _changes(conn) == []
    assert "lists no version for C9400-SUP-1 on 17.19.01" in _error(cpld)


@pytest.mark.asyncio
async def test_svl_refuses(cpld) -> None:
    from test_cisco_xe_chassis_parsers import PLATFORM_SVL

    conn = _conn([PLATFORM_SVL])
    await _run(cpld, conn)
    assert _changes(conn) == []
    assert "StackWise Virtual" in _error(cpld)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("overrides", "fragment"),
    [
        ({"install": _INSTALL_OPEN}, "An earlier install is still open"),
        ({"boot": _boot(active="bootflash:cat9k_iosxe.17.15.05.SPA.bin")}, "Boot variables would not boot"),
        ({"redundancy": [_DUPLEX_COLD]}, "not STANDBY HOT"),
        ({"redundancy": [_DUPLEX_HOT.replace("= sso", "= rpr")]}, "not SSO"),
        ({"install": "% Invalid input\n"}, "Cannot read the install state"),
        ({"service_internal": ["% Invalid input\n"]}, "service internal"),
    ],
)
async def test_gates_block_before_any_change(cpld, overrides: dict, fragment: str) -> None:
    conn = _conn([_platform({3: _OLD, 4: _OLD})], **overrides)
    # The override that lifts module problems lifts none of these.
    await _run(cpld, conn, {"allow_degraded_chassis": True})
    assert _changes(conn) == []
    assert _final_status(cpld["db"], "cpld_status") == "failed"
    assert fragment in _error(cpld)


# ── Dual supervisor ─────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_dual_sup_upgrades_standby_only_and_leaves_switchover(cpld) -> None:
    # Slot 4 is the standby (``_chassis``); both supervisors are behind.
    conn = _conn([_platform({3: _OLD, 4: _OLD}), _platform({3: _OLD, 4: _NEW})])
    await _run(cpld, conn)
    assert _changes(conn) == ["config: service internal", _UPGRADE_STANDBY, "config: no service internal"]
    assert _UPGRADE_ACTIVE not in conn.commands
    assert not any("switchover" in c for c in conn.commands)
    assert _final_status(cpld["db"], "cpld_status") == "manual"
    assert "redundancy force-switchover" in _error(cpld)


@pytest.mark.asyncio
async def test_dual_sup_second_run_finishes_former_active(cpld) -> None:
    # After the operator's switchover the old active (now standby) is behind.
    conn = _conn(
        [_platform({3: _NEW, 4: _OLD}), _platform({3: _NEW, 4: _NEW})],
        service_internal=["service internal\n"],
    )
    await _run(cpld, conn)
    # Already configured: neither added nor removed.
    assert _changes(conn) == [_UPGRADE_STANDBY]
    assert _final_status(cpld["db"], "cpld_status") == "completed"


@pytest.mark.asyncio
async def test_dual_sup_only_active_behind_sends_nothing_but_asks_for_switchover(cpld) -> None:
    conn = _conn([_platform({3: _OLD, 4: _NEW})], service_internal=["service internal\n"])
    await _run(cpld, conn)
    assert _changes(conn) == []
    assert _final_status(cpld["db"], "cpld_status") == "manual"


@pytest.mark.asyncio
async def test_standby_unchanged_after_reload_fails(cpld) -> None:
    conn = _conn([_platform({3: _OLD, 4: _OLD})])
    await _run(cpld, conn)
    assert _UPGRADE_ACTIVE not in conn.commands
    assert _final_status(cpld["db"], "cpld_status") == "failed"
    assert "did not change" in _error(cpld)


@pytest.mark.asyncio
async def test_standby_that_never_reloads_fails(cpld) -> None:
    conn = _conn([_platform({3: _OLD, 4: _OLD})], redundancy=[_DUPLEX_HOT])
    await _run(cpld, conn)
    assert _final_status(cpld["db"], "cpld_status") == "failed"
    assert "did not reload" in _error(cpld)


@pytest.mark.asyncio
async def test_documented_confirmation_is_answered(cpld) -> None:
    conn = _conn(
        [_platform({3: _OLD, 4: _OLD}), _platform({3: _OLD, 4: _NEW})],
        timing={_UPGRADE_STANDBY: "Firmware upgrade requires the standby to reload. Do you want to proceed?(y/n)"},
    )
    await _run(cpld, conn)
    assert conn.commands.count("y") == 1
    assert conn.commands.index(_UPGRADE_STANDBY) < conn.commands.index("y")


@pytest.mark.asyncio
async def test_unknown_question_is_not_answered(cpld) -> None:
    conn = _conn(
        [_platform({3: _OLD, 4: _OLD})],
        timing={_UPGRADE_STANDBY: "Proceed with something else? [confirm]"},
    )
    await _run(cpld, conn)
    assert "y" not in conn.commands
    # The session is left at the question: no configuration is typed into it.
    assert "config: no service internal" not in conn.commands
    assert _final_status(cpld["db"], "cpld_status") == "failed"
    assert any("could not remove it" in m for lvl, m in cpld["emits"] if lvl == "warn")


@pytest.mark.asyncio
async def test_rejected_command_fails(cpld) -> None:
    conn = _conn([_platform({3: _OLD, 4: _OLD})], timing={_UPGRADE_STANDBY: "% Invalid input detected\n"})
    await _run(cpld, conn)
    assert _final_status(cpld["db"], "cpld_status") == "failed"
    assert "did not accept" in _error(cpld)
    assert "config: no service internal" in conn.commands


# ── Single supervisor ───────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_single_sup_needs_degraded_override(cpld) -> None:
    conn = _conn([_platform({3: _OLD})], redundancy=[_SIMPLEX], modules=_single_sup("17.15.05"))
    await _run(cpld, conn)
    assert _changes(conn) == []
    assert "Only one supervisor detected" in _error(cpld)


@pytest.mark.asyncio
async def test_single_sup_reloads_and_is_reread(cpld) -> None:
    conn = _conn(
        [_platform({3: _OLD}), _platform({3: _NEW})],
        redundancy=[_SIMPLEX],
        modules=_single_sup("17.15.05"),
        # After the reload the unsaved line is gone.
        service_internal=["", ""],
    )
    await _run(cpld, conn, {"allow_degraded_chassis": True})
    assert _changes(conn) == ["config: service internal", _UPGRADE_ACTIVE]
    assert _final_status(cpld["db"], "cpld_status") == "completed"
    assert any("Supervisor CPLD upgraded" in m for _, m in cpld["emits"])


@pytest.mark.asyncio
async def test_single_sup_unchanged_after_reload_fails(cpld) -> None:
    conn = _conn(
        [_platform({3: _OLD})], redundancy=[_SIMPLEX], modules=_single_sup("17.15.05"), service_internal=["", ""]
    )
    await _run(cpld, conn, {"allow_degraded_chassis": True})
    assert _final_status(cpld["db"], "cpld_status") == "failed"
    assert "did not change" in _error(cpld)


# ── Campaign status ─────────────────────────────────────────────────────────


def test_skipped_devices_count_as_done() -> None:
    devices = [{"cpld_status": "completed"}, {"cpld_status": "skipped"}]
    assert upgrades._derive_stale_phase_status("cpld", devices) == "cpld_complete"
    assert upgrades._phase_status_key("cpld") == "cpld_status"
    assert upgrades._phase_label("cpld") == "Firmware (CPLD)"
