"""The steps of an upgrade campaign on Arista EOS, over a fake
connection (docs/superpowers/specs/2026-12-21-upgrade-arista-eos-design.md).
All switch output is invented."""

from __future__ import annotations

import asyncio
import hashlib

import pytest
import routes.database as db
from fastapi import HTTPException
from netcontrol.device_state import _area
from netcontrol.drivers import get_driver
from netcontrol.routes import upgrades

EOS = get_driver("arista_eos")
IMAGE = "EOS-4.33.1F.swi"
RUNNING_IMAGE = "EOS-4.32.4M.swi"
CONTENT = b"invented image " * 1000
SHA512 = hashlib.sha512(CONTENT).hexdigest()
MB = 1024**2
PATH = f"flash:{IMAGE}"
OLD_PATH = f"flash:{RUNNING_IMAGE}"
STATE_OK = {"interfaces": _area("ok", items={"Et1": "up", "Et2": "up"})}
STATE_LOSS = {"interfaces": _area("ok", items={"Et1": "up", "Et2": "down"})}
MLAG_OK = (
    "MLAG Configuration:\ndomain-id : pair1\nstate : Active\nnegotiation status : Connected\n"
    "peer-link status : Up\nlocal-int status : Up\n"
)


class _Switch:
    """A switch with a flash, a boot-config and one SSH session."""

    def __init__(self, *, free: int = 4000 * MB, boot: str = RUNNING_IMAGE, files: dict | None = None) -> None:
        self.free = free
        self.boot = boot
        self.files = {RUNNING_IMAGE: (500, "0" * 128), **(files or {})}  # name: (size, sha512)
        self.commands: list[str] = []
        self.dropped = False
        self.alive = True
        self.config = "hostname leaf-a1\n"
        self.mlag = "MLAG Configuration:\ndomain-id :\n"
        self.modules = "Module    Ports Card Type\n1         52    48x10GBASE-T\n"
        self.release = "4.32.4M"
        # What a reload does: the release it comes back on, None for never.
        self.boots: str | None = "4.33.1F"
        self.goes_down = True
        self.replies: dict[str, str | Exception] = {}  # command: what it answers instead
        self.on: dict = {}  # command: called when it is sent

    def send_command(self, command: str, **_: object) -> str:
        if self.dropped:
            raise OSError("Socket is closed")
        self.commands.append(command)
        if command in self.on:
            self.on[command]()
        if command in self.replies:
            reply = self.replies[command]
            if isinstance(reply, Exception):
                raise reply
            return reply
        if command.startswith("boot system flash:"):
            self.boot = command.removeprefix("boot system flash:")
        if command == "reload now":
            self.release = (self.boots or self.release) if self.goes_down else self.release
            raise OSError("Socket is closed")
        if command == "show version":
            return f"Arista DCS-7050TX-64-F\nSoftware image version: {self.release}\nSerial number: TEST0001\n"
        if command == "show boot-config":
            return f"Software image: flash:/{self.boot}\n" if self.boot else "% Invalid input\n"
        if command.startswith("dir flash:"):
            wanted = command.removeprefix("dir flash:")
            if wanted and wanted not in self.files:
                return f"% Error listing directory flash:/{wanted} (No such file or directory)\n"
            listed = "".join(
                f"       -rwx   {size}           Jan 1 00:00  {name}\n"
                for name, (size, _digest) in self.files.items()
                if wanted in ("", name)
            )
            return f"Directory of flash:/\n\n{listed}\n8000000000 bytes total ({self.free} bytes free)\n"
        if command.startswith("verify /sha512 flash:"):
            name = command.rsplit(":", 1)[1]
            return f"verify /sha512 (flash:{name}) = {self.files[name][1]}\n"
        if command == "show processes top once":
            return "%Cpu(s):  4.0 us,  1.0 sy,  0.0 ni, 95.0 id\nKiB Mem :  8000000 total, 1 free\nKiB Swap: 0 total.  6000000 avail Mem\n"
        if command == "show mlag":
            return self.mlag
        if command == "show module":
            return self.modules
        if command == "show running-config":
            return self.config
        if command == "copy running-config startup-config":
            return "Copy completed successfully.\n"
        return ""

    def is_alive(self) -> bool:
        return self.alive

    def disconnect(self) -> None:
        return None


@pytest.fixture
def run(monkeypatch: pytest.MonkeyPatch, tmp_path):
    """Run a phase against a ``_Switch``; returns what was recorded."""
    image = tmp_path / IMAGE
    image.write_bytes(CONTENT)
    monkeypatch.setattr(upgrades, "BACKUPS_DIR", str(tmp_path / "backups"))
    rec: dict = {"updates": {}, "log": [], "progress": [], "copies": [], "stored": [], "image": {"id": 3}}
    # ``row``: what an earlier run stored on the device. ``states``: what each
    # snapshot reads; ``taken`` is the snapshots stored.
    rec.update(row={}, states={"before": STATE_OK, "after": STATE_OK}, taken={}, order=[], recorded=set())

    async def update_upgrade_device(dev_id, **fields):
        rec["updates"].update(fields)

    async def emit(campaign_id, device_id, level, message, host=""):
        rec["log"].append((level, message))

    async def noop(*args, **kwargs):
        return None

    async def get_host(host_id):
        return {"id": host_id, "device_type": "arista_eos"}

    async def get_image(filename):
        return dict(rec["image"])

    async def update_image(image_id, **fields):
        rec["image"].update(fields)

    async def store_config(host_id, config, full, capture_method):
        rec["stored"].append((host_id, config, capture_method))

    async def broadcast(campaign_id, event):
        rec["progress"].append(event)

    async def get_device(dev_id):
        return {**rec["row"], **rec["updates"]}

    async def before_state(dev_id):
        return rec["taken"].get("before")

    async def snapshot(campaign_id, dev, conn, device_type, ip, phase, backup_id=None):
        state = rec["states"][phase]
        rec["order"].append((phase, list(conn.commands)))
        if state is None:
            return {"status": "failed", "error": "no answer", "state": {}}, None
        rec["taken"][phase] = state
        return {"status": "success", "error": "", "state": state}, None

    async def recorded(dev_id, path):
        return rec["recorded"] if path == PATH else set()

    monkeypatch.setattr(db, "get_upgrade_device", get_device)
    monkeypatch.setattr(db, "get_upgrade_before_state", before_state)
    monkeypatch.setattr(db, "get_recorded_boot_checksums", recorded)
    monkeypatch.setattr(upgrades, "_take_state_snapshot", snapshot)
    monkeypatch.setattr(upgrades, "_share_running_version", noop)
    monkeypatch.setattr(db, "update_upgrade_device", update_upgrade_device)
    monkeypatch.setattr(db, "get_host", get_host)
    monkeypatch.setattr(db, "get_upgrade_image_by_filename", get_image)
    monkeypatch.setattr(db, "update_upgrade_image", update_image)
    monkeypatch.setattr(upgrades, "store_device_config", store_config)
    monkeypatch.setattr(upgrades, "_broadcast_upgrade_event", broadcast)
    monkeypatch.setattr(upgrades, "_emit", emit)
    monkeypatch.setattr(upgrades, "_emit_device_status", noop)
    monkeypatch.setattr(upgrades, "_local_image_path", lambda name: str(image))

    async def go(phase, switch, *, copy=None, options=None, reconnect=True, dev=None):
        connections = []

        async def connect(*args, **kwargs):
            if connections and not reconnect:
                raise OSError("Connection refused")
            if connections:
                switch.dropped = False  # a new session answers
            connections.append(switch)
            return switch

        def scp(conn, **kwargs):
            rec["copies"].append(kwargs)
            if copy in ("drop", "cut"):
                if copy == "cut":  # part of the image got to flash
                    switch.files[IMAGE] = (10, "c" * 128)
                switch.dropped = True
                raise OSError("Socket is closed")
            if copy == "refused":
                raise OSError("Pattern not detected: bash")
            kwargs["progress4"](IMAGE, len(CONTENT), len(CONTENT))
            switch.files[IMAGE] = (len(CONTENT), copy or SHA512)

        async def down(*args, **kwargs):
            return switch.goes_down

        async def back(*args, **kwargs):
            return switch if switch.boots else None

        monkeypatch.setattr(upgrades, "_wait_for_down", down)
        monkeypatch.setattr(upgrades, "_wait_for_reboot", back)
        monkeypatch.setattr(upgrades, "_connect_device", connect)
        monkeypatch.setattr(upgrades, "file_transfer", scp)
        dev = {
            "id": 5,
            "host_id": 7,
            "hostname": "leaf-a1",
            "ip_address": "192.0.2.10",
            "target_image": IMAGE,
            **(dev or {}),
        }
        image_map = [("DCS-7050TX", IMAGE)]
        rec["row"] = {**dev, **rec["row"]}
        await getattr(upgrades, f"_device_{phase}")(1, dev, {}, image_map, options or {"state_settle_wait": 0})
        return rec

    go.rec = rec
    return go


def _said(rec: dict, level: str, text: str) -> bool:
    return any(lvl == level and text in message for lvl, message in rec["log"])


@pytest.mark.asyncio
async def test_prestage_checks_health_backs_up_and_saves(run) -> None:
    switch = _Switch()
    rec = await run("prestage", switch)
    assert rec["updates"]["prestage_status"] == "completed"
    assert rec["updates"]["health_status"] == "passed"
    assert rec["stored"] == [(7, switch.config, "upgrade")]
    assert "copy running-config startup-config" in switch.commands
    assert not any(c.startswith(("boot system", "install", "show platform", "show switch")) for c in switch.commands)
    assert not [message for level, message in rec["log"] if level in ("warn", "error")]


@pytest.mark.asyncio
@pytest.mark.parametrize(("boot", "reason"), [("gone.swi", "does not list"), ("", "could not be read")])
async def test_prestage_needs_the_boot_image(run, boot: str, reason: str) -> None:
    switch = _Switch(boot=boot)
    rec = await run("prestage", switch)
    assert rec["updates"]["prestage_status"] == "failed"
    assert reason in rec["updates"]["error_message"]
    assert "copy running-config startup-config" not in switch.commands


@pytest.mark.asyncio
async def test_prestage_warns_about_an_mlag_pair(run) -> None:
    switch = _Switch()
    switch.mlag = "MLAG Configuration:\ndomain-id : pair1\nstate : Active\nnegotiation status : Connecting\n"
    rec = await run("prestage", switch)
    assert rec["updates"]["prestage_status"] == "completed"
    assert _said(rec, "warn", "MLAG pair pair1 (not healthy: negotiation status is Connecting")


@pytest.mark.asyncio
@pytest.mark.parametrize("phase", ["prestage", "transfer"])
@pytest.mark.parametrize(
    ("reply", "warns"),
    [("% Unavailable command (not supported on this hardware platform)\n", False), ("% Invalid input\n", True)],
)
async def test_a_switch_without_show_module_gets_no_warning(run, phase: str, reply: str, warns: bool) -> None:
    switch = _Switch()
    switch.modules = reply
    rec = await run(phase, switch)
    assert rec["updates"][f"{phase}_status"] == "completed", rec["log"]
    assert "show module" in switch.commands
    assert _said(rec, "warn", "modules could not be read") is warns


@pytest.mark.asyncio
async def test_transfer_passes(run) -> None:
    switch = _Switch()
    rec = await run("transfer", switch)
    assert rec["updates"]["transfer_status"] == "completed", rec["log"]
    assert rec["copies"][0]["file_system"] == "/mnt/flash"
    assert rec["progress"][-1]["percent"] == 100.0
    assert _said(rec, "success", "SHA-512 verified")
    # An image uploaded before the hash was kept gets it recorded.
    assert rec["image"]["sha512_hash"] == SHA512


@pytest.mark.asyncio
async def test_transfer_compares_with_the_hash_recorded_at_upload(run) -> None:
    switch = _Switch(files={IMAGE: (len(CONTENT), "a" * 128)})

    async def recorded(filename):
        return {"id": 3, "sha512_hash": "a" * 128}

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(db, "get_upgrade_image_by_filename", recorded)
        rec = await run("transfer", switch)
    assert rec["updates"]["transfer_status"] == "completed"
    assert rec["copies"] == []


@pytest.mark.asyncio
async def test_transfer_refuses_a_full_flash(run) -> None:
    switch = _Switch(free=100 * MB)
    rec = await run("transfer", switch)
    assert rec["updates"]["transfer_status"] == "failed"
    assert "Not enough free space" in rec["updates"]["error_message"]
    assert RUNNING_IMAGE in rec["updates"]["error_message"]
    assert rec["copies"] == []


@pytest.mark.asyncio
async def test_transfer_fails_on_a_hash_mismatch(run) -> None:
    rec = await run("transfer", _Switch(), copy="b" * 128)
    assert rec["updates"]["transfer_status"] == "failed"
    assert rec["updates"]["error_message"] == "SHA-512 mismatch after transfer"


@pytest.mark.asyncio
async def test_a_partial_file_is_copied_again(run) -> None:
    """What a restart in the middle of a copy leaves behind."""
    rec = await run("transfer", _Switch(files={IMAGE: (10, "c" * 128)}))
    assert rec["updates"]["transfer_status"] == "completed", rec["log"]
    assert len(rec["copies"]) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("boot", [IMAGE, ""])
@pytest.mark.parametrize("options", [{}, {"skip_md5": True}])
async def test_transfer_never_copies_over_the_boot_image(run, boot: str, options: dict) -> None:
    rec = await run("transfer", _Switch(boot=boot, files={IMAGE: (10, "c" * 128)}), options=options)
    assert rec["updates"]["transfer_status"] == "failed"
    assert "boot-config" in rec["updates"]["error_message"]
    assert rec["copies"] == []


@pytest.mark.asyncio
@pytest.mark.parametrize("reconnect", [True, False])
async def test_transfer_fails_on_a_dropped_session(run, reconnect: bool) -> None:
    rec = await run("transfer", _Switch(), copy="drop", reconnect=reconnect)
    assert rec["updates"]["transfer_status"] == "failed"
    assert "Socket is closed" in rec["updates"]["error_message"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("options", "why"), [({}, "SHA-512 mismatch after"), ({"skip_md5": True}, "size mismatch: 10 bytes")]
)
async def test_transfer_fails_a_cut_short_image_after_reconnecting(run, options: dict, why: str) -> None:
    rec = await run("transfer", _Switch(), copy="cut", options=options)
    assert _said(rec, "success", "Image found on flash despite SCP error")
    assert rec["updates"]["transfer_status"] == "failed"
    assert why in rec["updates"]["error_message"]


@pytest.mark.asyncio
async def test_a_refused_copy_names_scp_and_the_shell(run) -> None:
    """The library's Linux commands need bash, which the account may not enter."""
    rec = await run("transfer", _Switch(), copy="refused")
    assert rec["updates"]["transfer_status"] == "failed"
    assert "SCP" in rec["updates"]["error_message"] and "bash" in rec["updates"]["error_message"]


@pytest.mark.parametrize(
    ("output", "expected"),
    [
        ("%Cpu(s): 90.0 us, 0.0 sy, 0.0 ni, 10.0 id\n", (90.0, None)),
        ("Cpu(s):  5.0%us,  0.0%sy, 95.0%id\nMem: 4000000k total, 3900000k used\n", (5.0, None)),
        ("MiB Mem : 4000.0 total, 100.0 free\nMiB Swap: 0.0 total. 200.0 avail Mem\n", (None, 95.0)),
        ("% Invalid input\n", (None, None)),
    ],
)
def test_resources_are_read_or_left_unknown(output: str, expected: tuple) -> None:
    assert tuple(EOS.parse_resources(output).values()) == expected


@pytest.mark.asyncio
async def test_an_image_stored_without_a_hash_gets_one(tmp_path) -> None:
    """An image uploaded before the column existed, on the real database."""
    image = tmp_path / IMAGE
    image.write_bytes(CONTENT)
    await db.create_upgrade_image(IMAGE, IMAGE, len(CONTENT), "", "", "4.33.1F", "iosxe", "", "tester")
    assert await upgrades._server_checksum(str(image), "sha512") == SHA512
    assert (await db.get_upgrade_image_by_filename(IMAGE))["sha512_hash"] == SHA512


# ── Activate, Verify, Commit and Rollback ────────────────────────────────────


def _ready(**kwargs) -> _Switch:
    """A switch Transfer has finished with."""
    return _Switch(files={IMAGE: (len(CONTENT), SHA512)}, **kwargs)


def _changed(switch: _Switch) -> list[str]:
    """What was sent that changes something, in order."""
    return [c for c in switch.commands if c.startswith(("boot ", "copy ", "reload", "install", "configure"))]


def _failed(rec: dict, *texts: str) -> None:
    assert rec["updates"]["activate_status"] == "failed", rec["log"]
    assert rec["updates"].get("verify_status") != "completed"
    for text in texts:
        assert text in rec["updates"]["error_message"], rec["updates"]["error_message"]


POINT = ["configure terminal", f"boot system {PATH}"]
SAVE = "copy running-config startup-config"
PUT_BACK = ["configure terminal", f"boot system {OLD_PATH}"]


@pytest.mark.asyncio
async def test_activate_upgrades_and_verifies(run) -> None:
    switch = _ready()
    at_reload = []
    switch.on["reload now"] = lambda: at_reload.append(run.rec["updates"].get("restart_note"))
    rec = await run("activate", switch)
    assert at_reload == ["reload_sent"]  # stored before it goes: a restart mid-send
    assert _changed(switch) == [*POINT, SAVE, "reload now"]
    # Read back between the change and the save.
    sent = switch.commands
    assert "show boot-config" in sent[sent.index(POINT[1]) : sent.index(SAVE)]
    # The state is stored before anything is changed, and compared after.
    assert [phase for phase, _ in rec["order"]] == ["before", "after"]
    assert POINT[1] not in rec["order"][0][1] and "reload now" in rec["order"][1][1]
    row = rec["updates"]
    assert (row["activate_status"], row["verify_status"], row["state_verdict"]) == ("completed", "completed", "passed")
    assert (row["previous_image"], row["previous_boot_sha512"]) == (OLD_PATH, "0" * 128)
    assert row["current_version"] == "4.33.1F"


@pytest.mark.asyncio
async def test_the_switch_does_not_come_back(run) -> None:
    switch = _ready()
    switch.boots = None
    rec = await run("activate", switch)
    _failed(rec, "Switch unreachable after reboot", "console", "run Verify")
    assert rec["updates"]["verify_status"] == "failed"
    assert _said(rec, "warn", f"boot system {OLD_PATH}")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("boots", "goes_down", "why"),
    [
        ("4.33.1.1F", True, "Check the switch"),
        ("4.32.4M", True, "came back on the release it ran before"),
        ("4.33.1F", False, "did not reload"),
    ],
)
async def test_a_wrong_version_after_the_reload(run, boots: str, goes_down: bool, why: str) -> None:
    switch = _ready()
    switch.boots, switch.goes_down = boots, goes_down
    rec = await run("activate", switch)
    _failed(rec, "Version mismatch", why, OLD_PATH)
    assert switch.boot == IMAGE  # left pointing at the new image, as the message says
    assert [phase for phase, _ in rec["order"]] == ["before"]


@pytest.mark.asyncio
async def test_a_failed_comparison_never_finishes_by_itself(run) -> None:
    """Not by Activate, Verify, Check status or Commit: only by a state that matches."""
    switch = _ready()
    run.rec["states"]["after"] = STATE_LOSS
    rec = await run("activate", switch)
    _failed(rec, "differs from the state before Activate", OLD_PATH)
    assert rec["updates"]["state_verdict"] == "failed"
    assert _said(rec, "warn", "Plexus does not roll back by itself")
    for phase in ("activate", "verify", "verify_prestage"):
        await run(phase, switch)
        assert rec["updates"]["verify_status"] == "failed", phase
        assert rec["updates"]["state_verdict"] == "failed", phase
    assert _changed(switch).count("reload now") == 1
    rec["states"]["after"] = STATE_OK
    await run("verify", switch)
    assert rec["updates"]["verify_status"] == "completed"


@pytest.mark.asyncio
@pytest.mark.parametrize(("after", "kept"), [(STATE_OK, "verified"), (STATE_LOSS, "failed")])
async def test_a_later_step_keeps_the_result(run, after: dict, kept: str) -> None:
    """Transfer and Check status on the upgraded switch copy nothing, and
    leave its phase and the reason it failed as they were."""
    switch = _ready()
    run.rec["states"]["after"] = after
    rec = await run("activate", switch)
    error = rec["updates"].get("error_message", "")
    assert bool(error) == (kept == "failed")
    for phase in ("transfer", "verify_prestage", "transfer"):
        # What the next run reads from the database.
        row = {**rec["row"], **rec["updates"]}
        dev = {k: row[k] for k in ("phase", "verify_status", "error_message") if k in row}
        dev["phase"] = dev.get("phase") or "completed"
        rec["row"] = row
        await run(phase, switch, dev=dev)
        assert rec["updates"]["phase"] == kept, phase
        assert rec["updates"]["error_message"] == error, phase
    assert rec["copies"] == []
    assert _said(rec, "warn", "the first boot on a new release takes longer")
    assert not _said(rec, "warn", "ROMMON")


def _next_run(run) -> dict:
    """The device as the next run reads it from the database."""
    row = run.rec["row"] = {**run.rec["row"], **run.rec["updates"]}
    return {k: row[k] for k in ("phase", "verify_status", "error_message") if k in row}


@pytest.mark.asyncio
async def test_prestage_keeps_a_failed_comparison(run) -> None:
    switch = _ready()
    run.rec["states"]["after"] = STATE_LOSS
    rec = await run("activate", switch)
    reason = rec["updates"]["error_message"]
    assert "differs from the state before Activate" in reason
    for phase in ("prestage", "transfer"):
        await run(phase, switch, dev=_next_run(run))
        row = rec["updates"]
        assert row[f"{phase}_status"] == "completed", rec["log"]
        assert (row["phase"], row["verify_status"], row["error_message"]) == ("failed", "failed", reason), phase


@pytest.mark.asyncio
async def test_a_prestage_that_fails_or_stops_keeps_the_reason(run, monkeypatch) -> None:
    switch = _ready()
    run.rec["states"]["after"] = STATE_LOSS
    rec = await run("activate", switch)
    reason = rec["updates"]["error_message"]

    # A restart partway: what was stored when Prestage began is all there is.
    async def stop(*args, **kwargs):
        raise asyncio.CancelledError

    with monkeypatch.context() as patch:
        patch.setattr(upgrades, "_emit_upgrade_advisories", stop)
        with pytest.raises(asyncio.CancelledError):
            await run("prestage", switch, dev=_next_run(run))
    assert rec["updates"]["error_message"] == reason

    boot, switch.boot = switch.boot, "missing.swi"
    for _ in range(2):  # its own error each time, never stacked
        await run("prestage", switch, dev=_next_run(run))
        error = rec["updates"]["error_message"]
        assert rec["updates"]["prestage_status"] == "failed"
        assert "missing.swi" in error and error.endswith(reason) and error.count(reason) == 1
    switch.boot = boot
    for phase in ("prestage", "transfer"):
        await run(phase, switch, dev=_next_run(run))
        assert (rec["updates"]["phase"], rec["updates"]["error_message"]) == ("failed", reason), phase


@pytest.mark.asyncio
async def test_an_unreadable_state_before_stops_activate(run) -> None:
    switch = _ready()
    run.rec["states"]["before"] = None
    rec = await run("activate", switch)
    _failed(rec, "The state before Activate could not be read")
    assert _changed(switch) == []


@pytest.mark.asyncio
async def test_hold_before_commit_has_nothing_to_hold(run, monkeypatch) -> None:
    """EOS keeps the release it boots: the hold only warns, and Commit refuses."""
    rec = await run("activate", _ready(), options={"hold_before_commit": True, "state_settle_wait": 0})
    assert _said(rec, "warn", "commits during the activate; there is nothing to hold")
    assert (rec["updates"]["phase"], rec["updates"]["verify_status"]) == ("completed", "completed")

    async def campaign(request, campaign_id, write=False):
        return {"id": 1, "options": "{}", "image_map": "{}"}

    async def devices(campaign_id):
        return [{**rec["row"], **rec["updates"]}]

    monkeypatch.setattr(upgrades, "_require_campaign", campaign)
    monkeypatch.setattr(upgrades, "_get_session", lambda request: {"user": "tester"})
    monkeypatch.setattr(upgrades, "NETMIKO_AVAILABLE", True)
    monkeypatch.setattr(db, "get_upgrade_devices", devices)
    with pytest.raises(HTTPException) as refused:
        await upgrades.commit_devices(1, upgrades.CampaignCommitRequest(device_ids=[5]), None)
    assert refused.value.status_code == 409 and "not waiting for Commit" in refused.value.detail


@pytest.mark.asyncio
async def test_a_rollback_campaign_boots_the_recorded_image(run) -> None:
    """The way back is a campaign to the old image. The switch changed that
    file when it reloaded, and the recorded checksum accepts it."""
    switch = _Switch(boot="EOS-4.34.0F.swi", files={"EOS-4.34.0F.swi": (500, "1" * 128), IMAGE: (500, "f" * 128)})
    switch.release = "4.34.0F"
    run.rec["recorded"] = {"f" * 128}
    rec = await run("transfer", switch)
    assert rec["updates"]["transfer_status"] == "completed" and rec["copies"] == []
    assert _said(rec, "info", "recorded while this switch ran the image")
    await run("activate", switch)
    assert rec["updates"]["verify_status"] == "completed", rec["log"]
    assert rec["updates"]["previous_image"] == "flash:EOS-4.34.0F.swi"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("command", "reply", "why"),
    [
        (POINT[1], "% Invalid image", "% Invalid image"),
        (SAVE, "% Error copying", "was not saved: % Error copying"),
        ("reload now", "% Reload refused", "did not accept the reload: % Reload refused"),
        ("reload now", "Save? [yes/no/cancel/diff]:", "did not accept the reload"),
        (POINT[1], OSError("Socket is closed"), "Socket is closed"),
    ],
)
async def test_a_stop_before_the_reload_puts_the_previous_image_back(run, command, reply, why) -> None:
    switch = _ready()
    switch.replies[command] = reply
    rec = await run("activate", switch)
    _failed(rec, why, "Nothing was reloaded", f"Boot image put back to {OLD_PATH}")
    assert switch.boot == RUNNING_IMAGE
    assert _changed(switch)[-2:] == PUT_BACK
    assert switch.release == "4.32.4M"
    assert rec["updates"]["restart_note"] == ""


@pytest.mark.asyncio
async def test_a_boot_setting_that_did_not_take_stops_before_the_reload(run) -> None:
    switch = _ready()
    switch.replies[POINT[1]] = ""  # accepted, but boot-config stays as it was
    rec = await run("activate", switch)
    _failed(rec, f"boot-config names flash:/{RUNNING_IMAGE}, not {IMAGE}", "put back")
    assert "reload now" not in switch.commands


@pytest.mark.asyncio
async def test_a_session_lost_after_the_save_is_not_a_reload(run) -> None:
    switch = _ready()
    switch.on[SAVE] = lambda: setattr(switch, "alive", False)
    rec = await run("activate", switch)
    _failed(rec, "The session was lost before the reload was sent", f"Boot image put back to {OLD_PATH}")
    assert "reload now" not in switch.commands


@pytest.mark.asyncio
async def test_a_put_back_that_fails_says_so(run) -> None:
    switch = _ready()
    switch.replies.update({SAVE: "% Error copying", PUT_BACK[1]: "% Invalid image"})
    rec = await run("activate", switch)
    _failed(rec, f"boot-config may still name {PATH}: a reload would boot the new release", PUT_BACK[1])


@pytest.mark.asyncio
async def test_cancel_puts_the_previous_image_back(run) -> None:
    """Both ways to cancel: the whole phase (its task) and one device (its row)."""
    switch = _ready()
    loop = asyncio.get_running_loop()
    task = asyncio.create_task(run("activate", switch))
    switch.on[SAVE] = lambda: loop.call_soon_threadsafe(task.cancel)
    with pytest.raises(asyncio.CancelledError):
        await task
    assert switch.boot == RUNNING_IMAGE and "reload now" not in switch.commands
    assert "put back" in run.rec["updates"]["error_message"]

    switch.on[SAVE] = lambda: run.rec["updates"].update(activate_status="cancelled")
    rec = await run("activate", switch)
    assert switch.boot == RUNNING_IMAGE and "reload now" not in switch.commands
    assert rec["updates"]["activate_status"] == "cancelled"

    switch.on.clear()  # and the device can be started again
    await run("activate", switch)
    assert rec["updates"]["verify_status"] == "completed", rec["log"]


@pytest.mark.asyncio
async def test_cancel_during_the_read_after_the_save_puts_the_previous_image_back(run, monkeypatch) -> None:
    """The phase is cancelled while the device row is read, between the save and the reload."""
    switch = _ready()
    saved = []
    switch.on[SAVE] = lambda: saved.append(True)
    read = db.get_upgrade_device

    async def get_device(dev_id):
        if saved:
            saved.clear()
            task.cancel()
            await asyncio.sleep(0)  # the cancel arrives inside this read
        return await read(dev_id)

    monkeypatch.setattr(db, "get_upgrade_device", get_device)
    task = asyncio.create_task(run("activate", switch))
    with pytest.raises(asyncio.CancelledError):
        await task
    assert switch.boot == RUNNING_IMAGE and "reload now" not in switch.commands
    message = run.rec["updates"]["error_message"]
    assert "Cancelled before the reload" in message and f"Boot image put back to {OLD_PATH}" in message


@pytest.mark.asyncio
async def test_a_second_activate_after_a_restart_before_the_reload(run) -> None:
    """boot-config names the target already: the recorded image stays the way back."""
    switch = _ready(boot=IMAGE)
    run.rec["row"] = {"previous_image": OLD_PATH, "previous_boot_sha512": "0" * 128}
    switch.replies[SAVE] = "% Error copying"
    rec = await run("activate", switch)
    _failed(rec, f"Boot image put back to {OLD_PATH}")
    switch.replies.clear()
    await run("activate", switch)
    assert rec["updates"]["verify_status"] == "completed", rec["log"]
    assert rec["updates"]["previous_image"] == OLD_PATH


@pytest.mark.asyncio
async def test_a_restart_during_the_reload_still_compares(run) -> None:
    switch = _ready(boot=IMAGE)
    switch.release = "4.33.1F"
    run.rec["row"] = {"previous_image": OLD_PATH, "activate_status": "running"}
    run.rec["taken"]["before"] = STATE_OK
    run.rec["states"]["after"] = STATE_LOSS
    rec = await run("activate", switch)
    _failed(rec, "differs from the state before Activate", OLD_PATH)
    assert _changed(switch) == []


@pytest.mark.asyncio
@pytest.mark.parametrize("record", ["", "flash:EOS-4.30.1F.swi"])
async def test_no_usable_record_is_never_guessed(run, record: str) -> None:
    """None, or one of an upgrade before the campaign was given another image."""
    switch = _ready(boot=IMAGE)
    run.rec["row"] = {"previous_image": record}
    switch.replies[SAVE] = "% Error copying"
    rec = await run("activate", switch)
    _failed(rec, "No previous image is recorded")
    assert not any("4.30.1F" in c for c in switch.commands)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("change", "why"),
    [
        ({"mlag": MLAG_OK}, "MLAG pair pair1. The MLAG reload delay could not be read"),
        ({"mlag": "% Invalid input"}, "MLAG pair could not be read"),
        ({"modules": "Module Ports Card Type\n1 3 Supervisor 7500\n"}, "only one supervisor"),
        ({"modules": "% Invalid input"}, "modular chassis could not be read"),
        ({"boot": ""}, "boot-config could not be read"),
        ({"boot": "../old.swi"}, "cannot point back at"),
        ({"free": 100 * MB}, "Not enough free space"),
    ],
)
async def test_activate_refuses_before_any_change(run, change: dict, why: str) -> None:
    switch = _ready()
    for name, value in change.items():
        setattr(switch, name, value)
    rec = await run("activate", switch, options={"allow_degraded_chassis": True, "state_settle_wait": 0})
    _failed(rec, why)
    assert _changed(switch) == [] and rec["order"] == []


@pytest.mark.asyncio
@pytest.mark.parametrize(("digest", "why"), [("a" * 128, "run Transfer again"), ("not shown", "could not be read")])
async def test_activate_refuses_an_image_that_is_not_the_servers(run, digest: str, why: str) -> None:
    switch = _Switch(files={IMAGE: (len(CONTENT), digest)})
    rec = await run("activate", switch)
    _failed(rec, "SHA-512", why)
    assert _changed(switch) == []


@pytest.mark.asyncio
async def test_verify_reads_boot_config_and_mlag(run) -> None:
    switch = _ready()  # boot-config still names the old image
    switch.release = "4.33.1F"
    run.rec["taken"]["before"] = STATE_OK
    rec = await run("verify", switch)
    assert rec["updates"]["verify_status"] == "failed"
    assert "boot-config names" in rec["updates"]["error_message"]
    switch.boot = IMAGE
    switch.mlag = MLAG_OK.replace("Connected", "Connecting")
    await run("verify", switch)
    assert "has not formed again" in rec["updates"]["error_message"]
    switch.mlag = MLAG_OK
    await run("verify", switch)
    assert rec["updates"]["verify_status"] == "completed", rec["log"]


@pytest.mark.asyncio
async def test_a_switch_upgraded_outside_plexus_is_not_verified(run) -> None:
    switch = _ready(boot=IMAGE)
    switch.release = "4.33.1F"
    rec = await run("activate", switch)
    assert (rec["updates"]["phase"], rec["updates"]["verify_status"]) == ("not_compared", "pending")
    assert _changed(switch) == []


@pytest.mark.asyncio
async def test_a_move_back_clears_the_old_verdict(run) -> None:
    run.rec["row"] = {"previous_image": OLD_PATH, "state_verdict": "passed"}
    rec = await run("verify", _ready())
    assert (rec["updates"]["verify_status"], rec["updates"]["state_verdict"]) == ("failed", "")


@pytest.mark.asyncio
async def test_check_status_reads_a_changed_checksum(run) -> None:
    switch = _Switch(boot=IMAGE, files={IMAGE: (500, "e" * 128)})
    switch.release = "4.33.1F"
    rec = await run("verify_prestage", switch)
    assert rec["updates"]["transfer_status"] == "completed"
    assert _said(rec, "info", "this alone is not a fault")
    switch.release = "4.32.4M"
    await run("verify_prestage", switch)
    assert rec["updates"]["transfer_status"] == "failed"
    assert "optimized by the switch. Run Transfer" in rec["updates"]["error_message"]
    assert "point it at the running image first" in rec["updates"]["error_message"]


@pytest.mark.asyncio
async def test_records_on_the_real_database(monkeypatch) -> None:
    """The recorded checksum is found by a later campaign for that switch only,
    and a start of Plexus names the devices whose Activate was cut off."""
    ids = []
    for name in ("up", "back"):
        campaign = await db.create_upgrade_campaign(name, "", {}, {}, "tester")
        for ip in ("192.0.2.10", "192.0.2.11"):
            ids.append(await db.add_upgrade_device(campaign, None, ip, ""))
    first, _, back, other = ids
    await db.update_upgrade_device(
        first, previous_image=OLD_PATH, previous_boot_sha512="f" * 128, activate_status="running", target_image=IMAGE
    )
    assert await db.get_recorded_boot_checksums(back, OLD_PATH) == {"f" * 128}
    assert await db.get_recorded_boot_checksums(back, PATH) == set()
    assert await db.get_recorded_boot_checksums(other, OLD_PATH) == set()

    said = []

    async def emit(campaign_id, device_id, level, message, host=""):
        said.append((device_id, level, message))

    async def device_type(dev):
        return "arista_eos"

    monkeypatch.setattr(upgrades, "_emit", emit)
    monkeypatch.setattr(upgrades, "_resolve_device_type", device_type)
    await upgrades._warn_interrupted_boot_changes()
    assert [(device, level) for device, level, _ in said] == [(first, "warn")]
    assert IMAGE in said[0][2] and f"boot system {OLD_PATH}" in said[0][2]

    await upgrades._warn_interrupted_boot_changes()
    assert len(said) == 1

    # A later Activate that got as far as the reload is told of, to Verify.
    await db.update_upgrade_device(first, restart_note="reload_sent")
    await upgrades._warn_interrupted_boot_changes()
    await upgrades._warn_interrupted_boot_changes()
    assert len(said) == 2
    assert "Run Verify" in said[1][2] and "point back" not in said[1][2] and "boot system" not in said[1][2]
