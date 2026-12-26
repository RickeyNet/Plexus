"""The built-in diagnosis runbooks: stored at start-up, read only, and each run
on the sample outputs the parsers are tested with. SSH and ping are fakes."""

from __future__ import annotations

import pytest
import routes.database as db
from netcontrol import running_checks as rc
from netcontrol.diagnosis_builtins import built_in_runbooks
from netcontrol.drivers import get_driver
from netcontrol.drivers.show_commands import ShowCommands

from test_device_state import IOS, NETGEAR_ANSWERS, REFUSED, XR
from test_device_state_aoscx import ANSWERS as AOSCX
from test_diagnosis_runner import BOOKS, SW, Lab, admin, devices, hop, path_run, pings  # noqa: F401 - fixtures

NAMES = ("Device down", "Interface errors", "BGP neighbor lost", "OSPF neighbor lost", "High CPU", "High packet loss", "Path broken")
SILENT = {"alive": False, "packets_sent": 3, "packets_received": 0, "error": ""}


@pytest.fixture
def lab(admin):  # noqa: F811
    return Lab(admin)


def stored(client) -> dict[str, dict]:
    return {r["name"]: r for r in client.get(BOOKS).json()["runbooks"] if r["built_in"]}


def run_built_in(lab, name, device_type="cisco_xe") -> dict:
    host = lab.host
    if device_type != "cisco_xe":
        host = lab.add_host("other", "192.0.2.20", device_type=device_type)
    return lab.ended(lab.start(stored(lab.admin)[name]["id"], host_id=host)["id"])


def sent_by(step: dict, device_type: str) -> list[str]:
    """Every command a step sends to a device of this type, before the allow
    list drops any."""
    params = step["params"]
    if step["kind"] == "show":
        named = get_driver(device_type).show_commands.topic_commands(params.get("topics") or [])
        return [*named, *params["commands"]]
    if step["kind"] != "check":
        return []  # ping, poll and path send the device nothing
    # A check leaves a command off the list out without a word, so let all through.
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(ShowCommands, "allows", lambda self, command: True)
        return [*rc.commands_for(params, device_type), *rc.more_commands(params, device_type, {})]


def test_every_command_of_every_built_in_is_on_each_device_types_allow_list():
    for book in built_in_runbooks():
        for device_type in book["device_types"]:
            allowed = get_driver(device_type).show_commands
            for position, step in enumerate(book["steps"], start=1):
                where = f"{book['name']}, step {position}, {device_type}"
                commands = sent_by(step, device_type)
                if step["kind"] in ("show", "check"):
                    assert commands, f"{where}: no command to send"
                refused = [command for command in commands if not allowed.allows(command)]
                assert not refused, f"{where}: not on the allow list: {refused}"


@pytest.mark.parametrize(
    ("name", "finding"),
    [
        ("Device down", "answers"),
        ("Interface errors", "review"),
        ("BGP neighbor lost", "some_up"),
        ("OSPF neighbor lost", "some_up"),
        ("High CPU", "busy"),  # not polled: the processes are read all the same
        ("High packet loss", "review"),
    ],
)
def test_each_built_in_runs_on_an_ios_xe_switch(lab, devices, name, finding):  # noqa: F811
    devices.answers.update({command: (text, "") for command, text in IOS.items()})
    run = run_built_in(lab, name)
    assert (run["status"], run["finding_code"]) == ("finished", finding), run


@pytest.mark.parametrize(
    ("device_type", "samples", "name"),
    [
        ("cisco_xr", XR, "BGP neighbor lost"),
        ("cisco_xr", XR, "OSPF neighbor lost"),
        ("aruba_aoscx", AOSCX, "BGP neighbor lost"),
        ("aruba_aoscx", AOSCX, "OSPF neighbor lost"),
        ("netgear_prosafe", NETGEAR_ANSWERS, "OSPF neighbor lost"),
    ],
)
def test_the_neighbor_runbooks_read_each_platforms_own_output(lab, devices, device_type, samples, name):  # noqa: F811
    devices.answers.update({command: (text, "") for command, text in samples.items()})
    run = run_built_in(lab, name, device_type)
    assert (run["status"], run["finding_code"]) == ("finished", "some_up"), run


def test_a_device_without_bgp_has_no_neighbor_up(lab, devices):  # noqa: F811
    devices.answers["show bgp all summary"] = (REFUSED, "")
    assert run_built_in(lab, "BGP neighbor lost")["finding_code"] == "no_neighbor_up"


def test_a_device_that_answers_nothing_is_unreachable(lab, devices, pings):  # noqa: F811
    pings.answer = SILENT
    devices.down = TimeoutError()
    run = run_built_in(lab, "Device down")
    assert (run["status"], run["finding_code"]) == ("finished", "unreachable")
    assert pings == [SW]


async def test_path_broken_reads_the_stored_path_run_and_pings_its_silent_hop(lab, pings):  # noqa: F811
    test_id = await db.create_path_test(
        {
            "name": "to app",
            "target": "198.51.100.9",
            "protocol": "icmp",
            "max_hops": 9,
            "interval_seconds": 300,
            "enabled": True,
            "failures_to_alert": 3,
        }
    )
    book_id = stored(lab.admin)["Path broken"]["id"]

    def finding() -> str:
        return lab.ended(lab.start(book_id, path_test_id=test_id)["id"])["finding_code"]

    assert finding() == "path_not_read"
    # The earlier run is where the silent hop's address comes from.
    await path_run(test_id, "reached", [hop(1, "198.51.100.1"), hop(2, "198.51.100.2")], minutes=10)
    assert finding() == "path_reached" and pings == []
    await path_run(test_id, "unreached", [hop(1, "198.51.100.1"), hop(2), hop(3)], minutes=5)
    assert finding() == "hop_answers" and pings == ["198.51.100.2"]
    pings.answer = SILENT
    assert finding() == "hop_silent"
    await path_run(test_id, "unreached", [hop(1, "198.51.100.1"), hop(2, "198.51.100.2"), hop(3)], minutes=4)
    assert finding() == "hop_not_read"  # no run has seen the address of hop 3


async def test_built_ins_are_stored_once_start_nothing_and_cannot_be_edited(admin):  # noqa: F811
    books = stored(admin)
    assert sorted(books) == sorted(NAMES)
    assert all(book["on_alerts"] == [] for book in books.values())
    assert await db.seed_built_in_diagnosis_runbooks(built_in_runbooks()) == 0
    one = books["High CPU"]
    url = f"{BOOKS}/{one['id']}"
    assert admin.delete(url).status_code >= 400
    assert admin.get(url).json() == one


async def test_a_release_updates_a_built_in_and_leaves_a_copy_alone(admin):  # noqa: F811
    one = stored(admin)["High CPU"]
    copy = {key: one[key] for key in ("description", "device_types", "findings", "default_finding", "on_alerts")}
    steps = [{key: value for key, value in step.items() if key != "position"} for step in one["steps"]]
    made = admin.post(BOOKS, json={**copy, "name": "High CPU (copy)", "steps": steps}).json()
    assert made["built_in"] is False

    newer = [{**r, "description": "Changed."} if r["name"] == "High CPU" else r for r in built_in_runbooks()]
    assert await db.seed_built_in_diagnosis_runbooks(newer) == 1
    after = stored(admin)["High CPU"]
    assert (after["id"], after["version"], after["description"]) == (one["id"], one["version"] + 1, "Changed.")
    assert admin.get(f"{BOOKS}/{made['id']}").json() == made
