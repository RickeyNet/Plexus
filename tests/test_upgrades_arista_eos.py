"""Prestage and Transfer of an upgrade campaign on Arista EOS, over a fake
connection (docs/superpowers/specs/2026-12-21-upgrade-arista-eos-design.md).
All switch output is invented."""

from __future__ import annotations

import hashlib

import pytest
import routes.database as db
from netcontrol.drivers import get_driver
from netcontrol.routes import upgrades

EOS = get_driver("arista_eos")
IMAGE = "EOS-4.33.1F.swi"
RUNNING_IMAGE = "EOS-4.32.4M.swi"
CONTENT = b"invented image " * 1000
SHA512 = hashlib.sha512(CONTENT).hexdigest()
MB = 1024**2


class _Switch:
    """A switch with a flash, a boot-config and one SSH session."""

    def __init__(self, *, free: int = 4000 * MB, boot: str = RUNNING_IMAGE, files: dict | None = None) -> None:
        self.free = free
        self.boot = boot
        self.files = {RUNNING_IMAGE: (500, "0" * 128), **(files or {})}  # name: (size, sha512)
        self.commands: list[str] = []
        self.dropped = False
        self.config = "hostname leaf-a1\n"
        self.mlag = "MLAG Configuration:\ndomain-id :\n"

    def send_command(self, command: str, **_: object) -> str:
        if self.dropped:
            raise OSError("Socket is closed")
        self.commands.append(command)
        if command == "show version":
            return "Arista DCS-7050TX-64-F\nSoftware image version: 4.32.4M\nSerial number: TEST0001\n"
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
            return "Module    Ports Card Type\n1         52    48x10GBASE-T\n"
        if command == "show running-config":
            return self.config
        if command == "copy running-config startup-config":
            return "Copy completed successfully.\n"
        return ""

    def disconnect(self) -> None:
        return None


@pytest.fixture
def run(monkeypatch: pytest.MonkeyPatch, tmp_path):
    """Run a phase against a ``_Switch``; returns what was recorded."""
    image = tmp_path / IMAGE
    image.write_bytes(CONTENT)
    monkeypatch.setattr(upgrades, "BACKUPS_DIR", str(tmp_path / "backups"))
    rec: dict = {"updates": {}, "log": [], "progress": [], "copies": [], "stored": [], "image": {"id": 3}}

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

    monkeypatch.setattr(db, "update_upgrade_device", update_upgrade_device)
    monkeypatch.setattr(db, "get_host", get_host)
    monkeypatch.setattr(db, "get_upgrade_image_by_filename", get_image)
    monkeypatch.setattr(db, "update_upgrade_image", update_image)
    monkeypatch.setattr(upgrades, "store_device_config", store_config)
    monkeypatch.setattr(upgrades, "_broadcast_upgrade_event", broadcast)
    monkeypatch.setattr(upgrades, "_emit", emit)
    monkeypatch.setattr(upgrades, "_emit_device_status", noop)
    monkeypatch.setattr(upgrades, "_local_image_path", lambda name: str(image))

    async def go(phase, switch, *, copy=None, options=None, reconnect=True):
        connections = []

        async def connect(*args, **kwargs):
            if connections and not reconnect:
                raise OSError("Connection refused")
            connections.append(switch)
            return switch

        def scp(conn, **kwargs):
            rec["copies"].append(kwargs)
            if copy == "drop":
                switch.dropped = True
                raise OSError("Socket is closed")
            if copy == "refused":
                raise OSError("Pattern not detected: bash")
            kwargs["progress4"](IMAGE, len(CONTENT), len(CONTENT))
            switch.files[IMAGE] = (len(CONTENT), copy or SHA512)

        monkeypatch.setattr(upgrades, "_connect_device", connect)
        monkeypatch.setattr(upgrades, "file_transfer", scp)
        dev = {"id": 5, "host_id": 7, "hostname": "leaf-a1", "ip_address": "192.0.2.10", "target_image": IMAGE}
        image_map = [("DCS-7050TX", IMAGE)]
        await getattr(upgrades, f"_device_{phase}")(1, dev, {}, image_map, options or {})
        return rec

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
