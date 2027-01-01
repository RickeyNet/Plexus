"""VMware vSphere collection: the SOAP client and the inventory collector.

No network and no vendor SDK: a fake server (``_FakeVsphere``) answers the
SOAP calls over ``httpx.MockTransport`` from the invented inventory in
``netcontrol.integrations.vsphere.sample``, the way the vendor's property
collector does (typed top-level values, untyped nested members, pages with
a continuation token, a session cookie, SOAP faults).

Covered:
  * the full inventory of a vCenter and of one ESXi host
  * paging: every page is read until no token is left, also short pages,
    and no token is sent twice
  * an expired session: one new login, a new view, the part read again
  * a refused right: for one property (kept apart, the rest of the object
    stays) and for a whole part
  * a partial failure: a failed part or page does not lose the others
  * the certificate check, redirects, the pinned identity, refused
    credentials, and that only read operations can be sent
"""

from __future__ import annotations

import copy
import inspect
import ssl
import time
import xml.etree.ElementTree as ElementTree
from collections import Counter
from typing import Any
from xml.sax.saxutils import escape

import httpx
import netcontrol.routes.meraki_topology as topology
import pytest
import routes.database as db
from netcontrol.integrations.vsphere import (
    client as client_module,
    collector as collector_module,
    perf as perf_module,
    sample,
    source,
)
from netcontrol.integrations.vsphere.client import (
    READ_METHODS,
    Ref,
    VsphereApiError,
    VsphereClient,
    as_list,
    render,
    to_data,
    validate_base_url,
)
from netcontrol.integrations.vsphere.collector import SECTIONS, collect_vsphere

_ENVELOPE = (
    '<?xml version="1.0" encoding="UTF-8"?>'
    '<soapenv:Envelope xmlns:soapenv="http://schemas.xmlsoap.org/soap/envelope/"'
    ' xmlns:xsd="http://www.w3.org/2001/XMLSchema"'
    ' xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance"><soapenv:Body>{}</soapenv:Body></soapenv:Envelope>'
)
# A property type also selects its subtypes.
_SUBTYPES = {
    "ComputeResource": ("ComputeResource", "ClusterComputeResource"),
    "DistributedVirtualSwitch": ("DistributedVirtualSwitch", "VmwareDistributedVirtualSwitch"),
}
_ROOT_FOLDERS = {"vcenter": sample.ROOT_FOLDER, "esxi": sample.ESXI_ROOT_FOLDER}


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _children(element: ElementTree.Element, name: str) -> list[ElementTree.Element]:
    return [child for child in element if _local(child.tag) == name]


def _child(element: ElementTree.Element, name: str) -> ElementTree.Element:
    return _children(element, name)[0]


def _child_text(element: ElementTree.Element, name: str) -> str:
    return _child(element, name).text or ""


def _member_xml(tag: str, value: Any) -> str:
    """A member nested in a structure: no declared type, an array as a
    repeated element."""
    if isinstance(value, list):
        return "".join(_member_xml(tag, item) for item in value)
    if isinstance(value, Ref):
        return f'<{tag} type="{value.type}">{escape(value.value)}</{tag}>'
    if isinstance(value, dict):
        return _struct_xml(tag, value)
    if isinstance(value, bool):
        return f"<{tag}>{'true' if value else 'false'}</{tag}>"
    return f"<{tag}>{escape(str(value))}</{tag}>"


def _struct_xml(tag: str, value: dict[str, Any]) -> str:
    kind = f' xsi:type="{value["_type"]}"' if value.get("_type") else ""
    members = "".join(_member_xml(name, item) for name, item in value.items() if name != "_type")
    return f"<{tag}{kind}>{members}</{tag}>"


def _value_xml(value: Any) -> str:
    """The ``<val>`` of a property: its type is declared."""
    if isinstance(value, Ref):
        return f'<val type="{value.type}" xsi:type="ManagedObjectReference">{escape(value.value)}</val>'
    if isinstance(value, bool):
        return f'<val xsi:type="xsd:boolean">{"true" if value else "false"}</val>'
    if isinstance(value, int):
        return f'<val xsi:type="xsd:long">{value}</val>'
    if isinstance(value, list):
        if all(isinstance(item, Ref) for item in value):
            items = "".join(_member_xml("ManagedObjectReference", item) for item in value)
            return f'<val xsi:type="ArrayOfManagedObjectReference">{items}</val>'
        items = "".join(_struct_xml(item["_type"], item) for item in value)
        return f'<val xsi:type="ArrayOf{value[0]["_type"]}">{items}</val>'
    if isinstance(value, dict):
        return _struct_xml("val", value)
    return f'<val xsi:type="xsd:string">{escape(str(value))}</val>'


class _FakeVsphere:
    """A vCenter or an ESXi host, as far as the collection talks to it."""

    def __init__(self, kind: str = "vcenter", *, password: str = sample.SAMPLE_PASSWORD) -> None:
        self.about = sample.sample_about(kind)
        self.objects = sample.build_sample_objects(kind)
        self.root = _ROOT_FOLDERS[kind]
        self.password = password
        self.session: str | None = None
        self.logins = 0
        self.views: set[str] = set()
        self.view_count = 0
        self.tokens: dict[str, tuple[list[dict[str, Any]], list[str], int, str]] = {}
        self.token_count = 0
        self.calls: list[str] = []
        self.counts: Counter[str] = Counter()
        self.page_sizes: list[int] = []
        # Tokens sent that the server does not (or no longer) know.
        self.replayed = 0
        self.continued: list[str] = []
        self.cancelled: list[str] = []
        # Knobs.
        self.fault_types: dict[str, str] = {}  # property type -> fault of its first page
        self.refused: set[tuple[str, str]] = set()  # (object id, property path)
        self.break_continue_for = ""  # property type whose next page fails
        self.expire_on: tuple[str, int] | None = None  # (method, nth call): the session ends there
        self.short_pages = False  # one object a page, whatever was asked
        # The performance manager: its counters, what it reads now (by
        # object and counter number) and how it answers.
        self.perf_counters = copy.deepcopy(sample.PERF_COUNTERS)
        self.perf_readings = sample.sample_perf_readings(kind)
        self.perf_times: dict[str, str] = {}  # object -> sample time, when not the default
        self.perf_supported = True  # whether it keeps current values
        self.perf_refused: set[str] = set()  # objects a query that names them fails for
        self.perf_fault = ""  # the fault of every query
        self.perf_error_on: int | None = None  # query that raises outside the SOAP fault path
        self.perf_batches: list[list[str]] = []  # the objects of each query

    # ── answers ────────────────────────────────────────────────────────────

    @staticmethod
    def _ok(method: str, inner: str = "", headers: dict[str, str] | None = None) -> httpx.Response:
        body = f'<{method}Response xmlns="urn:vim25">{inner}</{method}Response>'
        return httpx.Response(200, content=_ENVELOPE.format(body).encode(), headers=headers or {})

    @staticmethod
    def _fault(name: str, text: str, privilege: str = "") -> httpx.Response:
        inner = f"<privilegeId>{privilege}</privilegeId>" if privilege else ""
        body = (
            "<soapenv:Fault><faultcode>ServerFaultCode</faultcode>"
            f"<faultstring>{text}</faultstring>"
            f'<detail><{name}Fault xmlns="urn:vim25" xsi:type="{name}">{inner}</{name}Fault></detail>'
            "</soapenv:Fault>"
        )
        return httpx.Response(500, content=_ENVELOPE.format(body).encode())

    def _object_xml(self, item: dict[str, Any], paths: list[str]) -> str:
        ref: Ref = item["ref"]
        parts = [f'<obj type="{ref.type}">{escape(ref.value)}</obj>']
        missing = []
        for path in paths:
            if path not in item["props"]:
                continue  # an unset property is simply not returned
            if (ref.value, path) in self.refused:
                missing.append(
                    f"<missingSet><path>{path}</path><fault>"
                    '<fault xsi:type="NoPermission"><privilegeId>System.Read</privilegeId></fault>'
                    "<localizedMessage>Permission to perform this operation was denied.</localizedMessage>"
                    "</fault></missingSet>"
                )
            else:
                parts.append(f"<propSet><name>{path}</name>{_value_xml(item['props'][path])}</propSet>")
        return f"<objects>{''.join(parts + missing)}</objects>"

    def _page(self, method: str, items: list[dict[str, Any]], paths: list[str], size: int, wanted: str) -> httpx.Response:
        head, rest = items[:size], items[size:]
        if not head:
            return self._ok(method)  # nothing matched: no return value at all
        token = ""
        if rest:
            self.token_count += 1
            name = f"token-{self.token_count}"
            self.tokens[name] = (rest, paths, size, wanted)
            token = f"<token>{name}</token>"
        objects = "".join(self._object_xml(item, paths) for item in head)
        return self._ok(method, f"<returnval>{token}{objects}</returnval>")

    # ── the service ────────────────────────────────────────────────────────

    def handler(self, request: httpx.Request) -> httpx.Response:
        assert request.method == "POST" and request.url.path == "/sdk"
        assert request.url.query == b""
        call = ElementTree.fromstring(request.content)[0][0]
        method = _local(call.tag)
        self.calls.append(method)
        self.counts[method] += 1

        if method == "RetrieveServiceContent":
            about = "".join(f"<{name}>{escape(value)}</{name}>" for name, value in self.about.items())
            return self._ok(
                method,
                "<returnval>"
                f'<rootFolder type="Folder">{self.root.value}</rootFolder>'
                '<propertyCollector type="PropertyCollector">propertyCollector</propertyCollector>'
                '<viewManager type="ViewManager">ViewManager</viewManager>'
                f"<about>{about}</about>"
                '<sessionManager type="SessionManager">SessionManager</sessionManager>'
                '<perfManager type="PerformanceManager">PerfMgr</perfManager>'
                "</returnval>",
            )
        if method == "Login":
            if (
                _child_text(call, "userName") != sample.SAMPLE_USERNAME
                or _child_text(call, "password") != self.password
            ):
                return self._fault("InvalidLogin", "Cannot complete login due to an incorrect user name or password.")
            self.logins += 1
            self.session = f"session-{self.logins}"
            return self._ok(
                method,
                f"<returnval><key>key-{self.logins}</key></returnval>",
                {"Set-Cookie": f"vmware_soap_session={self.session}; Path=/; HttpOnly; Secure"},
            )

        if self.expire_on == (method, self.counts[method]):
            # The session ends, and its views and tokens with it.
            self.expire_on = None
            self.session = None
            self.views.clear()
            self.tokens.clear()
        if self.session is None or f"vmware_soap_session={self.session}" not in request.headers.get("cookie", ""):
            return self._fault("NotAuthenticated", "The session is not authenticated.", "System.View")

        if method == "Logout":
            self.session = None
            return self._ok(method)
        if method == "CreateContainerView":
            assert _child_text(call, "container") == self.root.value
            assert _child_text(call, "recursive") == "true"
            self.view_count += 1
            view = f"view-{self.view_count}"
            self.views.add(view)
            return self._ok(method, f'<returnval type="ContainerView">{view}</returnval>')
        if method == "DestroyView":
            self.views.discard(_child_text(call, "_this"))
            return self._ok(method)
        if method == "RetrievePropertiesEx":
            spec = _child(call, "specSet")
            prop = _child(spec, "propSet")
            wanted = _child_text(prop, "type")
            paths = [element.text or "" for element in _children(prop, "pathSet")]
            assert _child_text(prop, "all") == "false"
            if wanted == "PerformanceManager":
                assert paths == ["perfCounter"] and _child_text(_child(spec, "objectSet"), "obj") == "PerfMgr"
                return self._ok(
                    method,
                    '<returnval><objects><obj type="PerformanceManager">PerfMgr</obj>'
                    f"<propSet><name>perfCounter</name>{_value_xml(self.perf_counters)}</propSet>"
                    "</objects></returnval>"
                    if self.perf_counters
                    else "",
                )
            if _child_text(_child(spec, "objectSet"), "obj") not in self.views:
                return self._fault("ManagedObjectNotFound", "The object has already been deleted.")
            size = int(_child_text(_child(call, "options"), "maxObjects"))
            self.page_sizes.append(size)
            if wanted in self.fault_types:
                return self._fault(self.fault_types[wanted], "The operation could not be completed.", "System.Read")
            matching = [item for item in self.objects if item["ref"].type in _SUBTYPES.get(wanted, (wanted,))]
            return self._page(method, matching, paths, 1 if self.short_pages else size, wanted)
        if method == "ContinueRetrievePropertiesEx":
            token = _child_text(call, "token")
            if token not in self.tokens:
                self.replayed += 1
                return self._fault("InvalidProperty", "The token is not valid.")
            rest, paths, size, wanted = self.tokens.pop(token)
            self.continued.append(wanted)
            if wanted == self.break_continue_for:
                return self._fault("SystemError", "A general system error occurred.")
            return self._page(method, rest, paths, 1 if self.short_pages else size, wanted)
        if method == "CancelRetrievePropertiesEx":
            token = _child_text(call, "token")
            if token not in self.tokens:
                self.replayed += 1
                return self._fault("InvalidProperty", "The token is not valid.")
            del self.tokens[token]
            self.cancelled.append(token)
            return self._ok(method)
        if method == "QueryPerfProviderSummary":
            entity = _child(call, "entity")
            return self._ok(
                method,
                f'<returnval><entity type="{entity.get("type")}">{entity.text}</entity>'
                f"<currentSupported>{'true' if self.perf_supported else 'false'}</currentSupported>"
                "<summarySupported>true</summarySupported>"
                f"<refreshRate>{sample.PERF_REFRESH_SECONDS if self.perf_supported else -1}</refreshRate></returnval>",
            )
        if method == "QueryPerf":
            specs = _children(call, "querySpec")
            keys = [f"{_child(spec, 'entity').get('type')}:{_child_text(spec, 'entity')}" for spec in specs]
            self.perf_batches.append(keys)
            if len(self.perf_batches) == self.perf_error_on:
                raise TypeError("unexpected sample structure")
            if self.perf_fault:
                return self._fault(self.perf_fault, "The operation could not be completed.")
            if self.perf_refused & set(keys):
                return self._fault("InvalidArgument", "A specified parameter was not correct.")
            answers = []
            for spec, key in zip(specs, keys, strict=True):
                assert _child_text(spec, "maxSample") == "1"
                assert _child_text(spec, "intervalId") == str(sample.PERF_REFRESH_SECONDS)
                wanted_ids = [int(_child_text(metric, "counterId")) for metric in _children(spec, "metricId")]
                assert all(_child_text(metric, "instance") == "" for metric in _children(spec, "metricId"))
                readings = self.perf_readings.get(key)
                if not readings:
                    continue  # nothing is kept for it: no entry at all
                kind_, _, value = key.partition(":")
                series = "".join(
                    '<value xsi:type="PerfMetricIntSeries">'
                    f"<id><counterId>{number}</counterId><instance></instance></id>"
                    f"<value>{readings[number]}</value></value>"
                    for number in wanted_ids
                    if number in readings
                )
                answers.append(
                    f'<returnval xsi:type="PerfEntityMetric"><entity type="{kind_}">{value}</entity>'
                    f"<sampleInfo><timestamp>{self.perf_times.get(key, sample.PERF_SAMPLE_TIME)}</timestamp>"
                    f"<interval>{sample.PERF_REFRESH_SECONDS}</interval></sampleInfo>{series}</returnval>"
                )
            return self._ok(method, "".join(answers))
        raise AssertionError(f"the collection sent an operation it must never send: {method}")


def _client(fake: _FakeVsphere, url: str = sample.VCENTER_URL, **kwargs: Any) -> VsphereClient:
    kwargs.setdefault("username", sample.SAMPLE_USERNAME)
    kwargs.setdefault("password", sample.SAMPLE_PASSWORD)
    kwargs.setdefault("requests_per_second", 1000.0)
    return VsphereClient(url, transport=httpx.MockTransport(fake.handler), **kwargs)


async def _collect(fake: _FakeVsphere, url: str = sample.VCENTER_URL, *, page_size: int = 100) -> dict[str, Any]:
    async with _client(fake, url) as client:
        return await collect_vsphere(client, page_size=page_size)


def _by_name(records: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    return {str(record["name"]): record for record in records}


async def _no_sleep(_delay: float) -> None:
    return None


# ── The full inventory ───────────────────────────────────────────────────────


async def test_collects_the_inventory_of_a_vcenter():
    fake = _FakeVsphere()
    result = await _collect(fake)

    assert result["schema"] == collector_module.SCHEMA
    assert result["source"] == {
        "kind": "vcenter",
        "api_type": "VirtualCenter",
        "instance_uuid": sample.VCENTER_INSTANCE_UUID,
        "name": "VMware vCenter Server",
        "version": "8.0.3",
        "build": "24022515",
        "api_version": "8.0.3.0",
    }
    assert result["complete"] is True and result["errors"] == []
    assert all(result["complete_lists"].values())
    assert set(result["sections"]) == {section.key for section in SECTIONS}

    datacenter = sample.DATACENTER.key
    assert result["datacenters"] == [{"ref": datacenter, "name": "dc-east", "status": "green"}]

    clusters = _by_name(result["clusters"])
    assert clusters["prod-cluster"] == {
        "ref": sample.CLUSTER.key,
        "name": "prod-cluster",
        "standalone": False,
        "status": "yellow",
        "datacenter": datacenter,
        "hosts": [sample.HOST_A.key, sample.HOST_B.key],
    }
    assert clusters["esx-lab-01.example.com"]["standalone"] is True
    assert clusters["esx-lab-01.example.com"]["hosts"] == [sample.HOST_LAB.key]

    hosts = _by_name(result["hosts"])
    assert set(hosts) == {"esx-prod-01.example.com", "esx-prod-02.example.com", "esx-lab-01.example.com"}
    first = hosts["esx-prod-01.example.com"]
    assert first["cluster"] == sample.CLUSTER.key and first["datacenter"] == datacenter
    assert (first["connection_state"], first["power_state"], first["maintenance"]) == ("connected", "poweredOn", False)
    assert first["product"] == {"name": "VMware ESXi", "version": "8.0.3", "build": "24022510"}
    assert first["hardware_uuid"] == "4c4c4544-0031-4a10-8052-b4c04f4d3101"
    assert (first["cpu_usage_mhz"], first["memory_usage_mb"]) == (4200, 98304)
    # A link speed only while the link is up.
    assert [(nic["device"], nic["link_speed_mb"]) for nic in first["nics"]] == [("vmnic0", 10000), ("vmnic1", None)]
    assert first["nics"][0]["mac"] == "02:00:5e:10:00:01"
    assert first["datastores"] == [sample.DATASTORE_A.key, sample.DATASTORE_B.key]
    assert hosts["esx-prod-02.example.com"]["maintenance"] is True
    assert hosts["esx-lab-01.example.com"]["cluster"] == sample.STANDALONE.key

    # The template is left out and counted.
    vms = _by_name(result["virtual_machines"])
    assert set(vms) == {"web-01", "db-01", "batch-01", "lab-01"}
    assert result["sections"]["virtual_machines"]["objects"] == 5
    assert result["sections"]["virtual_machines"]["skipped"] == 1
    web = vms["web-01"]
    assert web["instance_uuid"] == "50210a11-1111-4aaa-8aaa-000000000101"
    assert (web["host"], web["cluster"], web["datacenter"]) == (sample.HOST_A.key, sample.CLUSTER.key, datacenter)
    assert web["placement_conflict"] is False
    assert (web["vcpus"], web["memory_mb"], web["disk_bytes"]) == (4, 8192, 140 * 2**30)
    assert web["guest_os"] == "Ubuntu Linux (64-bit)"
    assert web["tools_running"] is True and web["ip_address"] == "192.0.2.21"
    assert web["nics"] == [
        {
            "key": 4000,
            "mac": "02:00:5e:20:01:01",
            "connected": True,
            "addresses": ["192.0.2.21/24", "2001:db8:10::21/64"],
        },
        {"key": 4001, "mac": "02:00:5e:20:01:02", "connected": False, "addresses": []},
    ]
    assert (web["cpu_usage_mhz"], web["guest_memory_mb"], web["host_memory_mb"]) == (350, 2048, 6144)
    assert vms["db-01"]["nics"][0]["addresses"] == ["192.0.2.22/24"]
    # Powered off and on no host: placed by its resource pool, nothing observed.
    off = vms["batch-01"]
    assert (off["host"], off["cluster"], off["power_state"]) == (None, sample.CLUSTER.key, "poweredOff")
    assert off["nics"][0]["connected"] is None and off["cpu_usage_mhz"] is None and off["ip_address"] is None
    # Running without its tools: the addresses it last reported do not count.
    lab = vms["lab-01"]
    assert lab["cluster"] == sample.STANDALONE.key and lab["tools_running"] is False
    assert lab["ip_address"] is None and lab["nics"][0]["addresses"] == [] and lab["nics"][0]["connected"] is True

    datastores = _by_name(result["datastores"])
    assert datastores["ds-prod-ssd"] == {
        "ref": sample.DATASTORE_A.key,
        "name": "ds-prod-ssd",
        "status": "green",
        "datacenter": datacenter,
        "type": "VMFS",
        "capacity_bytes": 4 * 2**40,
        "free_bytes": 3 * 2**39,
        "accessible": True,
    }
    assert datastores["ds-shared-nfs"]["type"] == "NFS"

    switches = result["virtual_switches"]
    assert [(switch["kind"], switch.get("host"), switch["name"]) for switch in switches] == [
        ("standard", sample.HOST_A.key, "vSwitch0"),
        ("standard", sample.HOST_B.key, "vSwitch0"),
        ("standard", sample.HOST_LAB.key, "vSwitch0"),
        ("distributed", None, "dvs-prod"),
    ]
    assert switches[0]["uplinks"] == ["key-vim.host.PhysicalNic-vmnic0"]
    assert (switches[0]["ports"], switches[0]["mtu"]) == (128, 1500)
    assert switches[1]["uplinks"] == ["key-vim.host.PhysicalNic-vmnic0", "key-vim.host.PhysicalNic-vmnic1"]
    assert switches[3] == {
        "kind": "distributed",
        "ref": sample.DVS.key,
        "name": "dvs-prod",
        "uuid": "50 21 0a 11 22 33 44 55-66 77 88 99 aa bb cc dd",
        "status": "green",
        "datacenter": datacenter,
        "ports": 256,
        "hosts": [sample.HOST_A.key, sample.HOST_B.key],
    }

    # One login, one view, the design's page size, and a tidy end.
    assert fake.logins == 1 and fake.counts["CreateContainerView"] == 1
    assert set(fake.page_sizes) == {100}
    assert fake.calls[:2] == ["RetrieveServiceContent", "Login"]
    assert fake.calls[-2:] == ["DestroyView", "Logout"]
    assert fake.views == set() and fake.session is None
    assert set(fake.calls) <= READ_METHODS


async def test_collects_one_esxi_host_on_its_own():
    fake = _FakeVsphere("esxi")
    result = await _collect(fake, sample.ESXI_URL)

    assert result["source"]["kind"] == "esxi" and result["source"]["api_type"] == "HostAgent"
    assert result["source"]["instance_uuid"] == ""
    assert result["complete"] is True
    datacenter = sample.ESXI_DATACENTER.key
    assert [dc["ref"] for dc in result["datacenters"]] == [datacenter]
    assert [(c["name"], c["standalone"], c["hosts"]) for c in result["clusters"]] == [
        ("esx-solo.example.com", True, [sample.ESXI_HOST.key])
    ]
    (host,) = result["hosts"]
    assert (host["name"], host["cluster"], host["datacenter"]) == (
        "esx-solo.example.com",
        sample.ESXI_COMPUTE.key,
        datacenter,
    )
    vms = _by_name(result["virtual_machines"])
    assert set(vms) == {"backup-01", "test-01"}
    assert vms["backup-01"]["nics"][0]["addresses"] == ["198.51.100.31/24"]
    assert vms["backup-01"]["disk_bytes"] == 500 * 2**30
    assert vms["test-01"]["power_state"] == "poweredOff" and vms["test-01"]["cluster"] == sample.ESXI_COMPUTE.key
    assert [d["name"] for d in result["datastores"]] == ["datastore1"]
    # A host on its own has no distributed switch: an empty part, read in full.
    assert [(s["kind"], s["name"]) for s in result["virtual_switches"]] == [("standard", "vSwitch0")]
    assert result["sections"]["distributed_switches"] == {
        "complete": True,
        "objects": 0,
        "pages": 1,
        "skipped": 0,
        "error": "",
        "refused": [],
    }


# ── Paging ───────────────────────────────────────────────────────────────────


async def test_every_page_is_read_until_no_token_is_left():
    fake = _FakeVsphere()
    result = await _collect(fake, page_size=2)

    assert set(fake.page_sizes) == {2}
    sections = result["sections"]
    # 5 virtual machines and 5 folders: 2 + 2 + 1; 3 hosts: 2 + 1.
    assert (sections["virtual_machines"]["objects"], sections["virtual_machines"]["pages"]) == (5, 3)
    assert (sections["folders"]["objects"], sections["folders"]["pages"]) == (5, 3)
    assert (sections["hosts"]["objects"], sections["hosts"]["pages"]) == (3, 2)
    assert (sections["clusters"]["objects"], sections["clusters"]["pages"]) == (2, 1)
    assert fake.continued == ["Folder", "Folder", "HostSystem", "VirtualMachine", "VirtualMachine"]
    # Every token was used exactly once and none is left open.
    assert fake.replayed == 0 and fake.tokens == {} and fake.cancelled == []
    assert result["complete"] is True
    assert set(_by_name(result["virtual_machines"])) == {"web-01", "db-01", "batch-01", "lab-01"}
    # The same inventory as in one page.
    whole = await _collect(_FakeVsphere())
    for name in ("datacenters", "clusters", "hosts", "virtual_machines", "datastores", "virtual_switches"):
        assert result[name] == whole[name]


async def test_a_short_page_with_a_token_is_not_the_end():
    fake = _FakeVsphere()
    fake.short_pages = True  # one object a page although 100 were asked for
    result = await _collect(fake)

    assert set(fake.page_sizes) == {100}
    assert result["sections"]["virtual_machines"]["pages"] == 5
    assert len(result["hosts"]) == 3 and len(result["virtual_machines"]) == 4
    assert fake.replayed == 0 and fake.tokens == {}


async def test_a_part_that_never_ends_is_abandoned_and_its_token_released(monkeypatch):
    monkeypatch.setattr(collector_module, "MAX_OBJECTS_PER_SECTION", 1)
    fake = _FakeVsphere()
    result = await _collect(fake, page_size=2)

    # Folders, hosts and virtual machines have a second page; the token of
    # each is cancelled unused, never continued.
    assert fake.continued == [] and len(fake.cancelled) == 3 and fake.replayed == 0
    assert fake.tokens == {}
    for key in ("folders", "hosts", "virtual_machines"):
        assert result["sections"][key]["complete"] is False
        assert "More than 1 objects" in result["sections"][key]["error"]
    assert result["sections"]["datacenters"]["complete"] is True
    assert len(result["clusters"]) == 2 and result["hosts"] == []


# ── An expired session ───────────────────────────────────────────────────────


async def test_an_expired_session_is_renewed_and_the_part_read_again():
    fake = _FakeVsphere()
    # The session ends on the second continuation: in the middle of the folders.
    fake.expire_on = ("ContinueRetrievePropertiesEx", 2)
    result = await _collect(fake, page_size=2)

    assert fake.logins == 2
    # The old view ended with the session: a new one is opened.
    assert fake.counts["CreateContainerView"] == 2
    assert result["stats"]["relogins"] == 1 and result["stats"]["logins"] == 2
    # The interrupted token is not sent again; the part starts over.
    assert fake.replayed == 0
    assert result["complete"] is True and result["errors"] == []
    assert (result["sections"]["folders"]["objects"], result["sections"]["folders"]["pages"]) == (5, 3)
    whole = await _collect(_FakeVsphere())
    for name in ("datacenters", "clusters", "hosts", "virtual_machines", "datastores", "virtual_switches"):
        assert result[name] == whole[name]
    assert fake.calls[-2:] == ["DestroyView", "Logout"]


async def test_a_session_that_keeps_expiring_fails_the_part_not_the_pass():
    fake = _FakeVsphere()
    original = fake.handler

    def handler(request: httpx.Request) -> httpx.Response:
        # Every read of the hosts finds the session gone.
        if b"<propSet><type>HostSystem</type>" in request.content:
            fake.session = None
            fake.views.clear()
        return original(request)

    async with VsphereClient(
        sample.VCENTER_URL,
        username=sample.SAMPLE_USERNAME,
        password=sample.SAMPLE_PASSWORD,
        requests_per_second=1000.0,
        transport=httpx.MockTransport(handler),
    ) as client:
        result = await collect_vsphere(client)

    hosts = result["sections"]["hosts"]
    assert hosts["complete"] is False and "no longer valid" in hosts["error"]
    assert result["hosts"] == [] and result["complete_lists"]["hosts"] is False
    # The parts after it log in again and are read.
    assert result["sections"]["virtual_machines"]["complete"] is True
    assert len(result["virtual_machines"]) == 4 and len(result["datastores"]) == 2
    assert result["stats"]["relogins"] == collector_module.MAX_RELOGINS


# ── A refused right ──────────────────────────────────────────────────────────


async def test_a_refused_property_is_kept_apart_from_an_unset_one():
    fake = _FakeVsphere()
    host_id = sample.HOST_A.value
    fake.refused = {(host_id, "config.network.pnic"), (host_id, "config.network.vswitch")}
    result = await _collect(fake)

    section = result["sections"]["hosts"]
    assert section["complete"] is True and section["objects"] == 3
    assert section["refused"] == [
        {"object": sample.HOST_A.key, "property": "config.network.pnic", "fault": "NoPermission"},
        {"object": sample.HOST_A.key, "property": "config.network.vswitch", "fault": "NoPermission"},
    ]
    hosts = _by_name(result["hosts"])
    refused = hosts["esx-prod-01.example.com"]
    # Unknown, not "no adapters"; everything else about the host is kept.
    assert refused["nics"] is None
    assert refused["power_state"] == "poweredOn" and refused["product"]["build"] == "24022510"
    assert len(hosts["esx-prod-02.example.com"]["nics"]) == 1
    assert result["complete_lists"]["virtual_switches"] is False
    assert [s["host"] for s in result["virtual_switches"] if s["kind"] == "standard"] == [
        sample.HOST_B.key,
        sample.HOST_LAB.key,
    ]
    # Nothing was refused elsewhere.
    assert result["sections"]["virtual_machines"]["refused"] == []


@pytest.mark.parametrize(
    ("path", "complete", "standard_hosts"),
    [
        ("config.network.vswitch", False, [sample.HOST_B.key, sample.HOST_LAB.key]),
        ("config.network.pnic", True, [sample.HOST_A.key, sample.HOST_B.key, sample.HOST_LAB.key]),
    ],
)
async def test_switch_list_completeness_when_one_host_refuses_a_property(path, complete, standard_hosts):
    fake = _FakeVsphere()
    fake.refused = {(sample.HOST_A.value, path)}
    result = await _collect(fake)

    assert result["complete_lists"]["hosts"] is True
    assert result["complete_lists"]["virtual_switches"] is complete
    switches = result["virtual_switches"]
    assert [s["host"] for s in switches if s["kind"] == "standard"] == standard_hosts
    assert [s["ref"] for s in switches if s["kind"] == "distributed"] == [sample.DVS.key]


async def test_a_right_refused_for_a_whole_part_fails_only_that_part():
    fake = _FakeVsphere()
    fake.fault_types = {"Datastore": "NoPermission"}
    result = await _collect(fake)

    section = result["sections"]["datastores"]
    assert section["complete"] is False and section["objects"] == 0
    assert "lacks a right" in section["error"] and "System.Read" in section["error"]
    assert result["datastores"] == []
    assert result["complete"] is False
    assert result["complete_lists"] == {
        "datacenters": True,
        "clusters": True,
        "hosts": True,
        "virtual_machines": True,
        "datastores": False,
        "virtual_switches": True,
    }
    assert result["errors"] == [f"datastores: {section['error']}"]
    # The parts before and after it are whole.
    assert len(result["hosts"]) == 3 and len(result["virtual_machines"]) == 4
    assert [s["name"] for s in result["virtual_switches"] if s["kind"] == "distributed"] == ["dvs-prod"]
    # A refused right is not a reason to log in again.
    assert fake.logins == 1


# ── A partial failure ────────────────────────────────────────────────────────


async def test_a_failed_page_loses_only_its_own_part():
    fake = _FakeVsphere()
    fake.break_continue_for = "HostSystem"
    result = await _collect(fake, page_size=2)

    hosts = result["sections"]["hosts"]
    assert hosts["complete"] is False and "SystemError" in hosts["error"]
    # The two hosts of the first page are not passed off as the whole list.
    assert result["hosts"] == [] and hosts["objects"] == 0
    assert result["complete_lists"]["hosts"] is False
    # The standard switches come from the hosts: that list is incomplete too,
    # and still holds the distributed switch that was read.
    assert result["complete_lists"]["virtual_switches"] is False
    assert [(s["kind"], s["name"]) for s in result["virtual_switches"]] == [("distributed", "dvs-prod")]
    # The failed token was sent once and never again.
    assert fake.continued.count("HostSystem") == 1 and fake.replayed == 0
    # Everything else is read, and the virtual machines keep their place:
    # the clusters name their hosts.
    for key in ("datacenters", "folders", "clusters", "resource_pools", "virtual_machines", "datastores"):
        assert result["sections"][key]["complete"] is True
    vms = _by_name(result["virtual_machines"])
    assert len(vms) == 4
    assert (vms["web-01"]["host"], vms["web-01"]["cluster"]) == (sample.HOST_A.key, sample.CLUSTER.key)
    assert len(result["datastores"]) == 2 and len(result["clusters"]) == 2
    assert result["complete"] is False and len(result["errors"]) == 1
    assert fake.calls[-2:] == ["DestroyView", "Logout"]


async def test_several_failed_parts_are_each_reported():
    fake = _FakeVsphere()
    fake.fault_types = {"VirtualMachine": "SystemError", "Folder": "SystemError"}
    result = await _collect(fake)

    assert [error.split(":", 1)[0] for error in result["errors"]] == ["folders", "virtual_machines"]
    assert result["virtual_machines"] == [] and result["complete_lists"]["virtual_machines"] is False
    # Without the folders nothing can be placed in a data center, and the
    # lists themselves are still whole.
    assert result["complete_lists"]["hosts"] is True and len(result["hosts"]) == 3
    assert {host["datacenter"] for host in result["hosts"]} == {None}
    assert {host["cluster"] for host in result["hosts"]} == {sample.CLUSTER.key, sample.STANDALONE.key}


async def test_a_server_that_stops_answering_ends_the_pass_and_keeps_what_was_read():
    fake = _FakeVsphere()
    original = fake.handler

    def handler(request: httpx.Request) -> httpx.Response:
        if b"<propSet><type>HostSystem</type>" in request.content or fake.counts["down"]:
            fake.counts["down"] += 1
            raise httpx.ConnectError("connection refused")
        return original(request)

    async with VsphereClient(
        sample.VCENTER_URL,
        username=sample.SAMPLE_USERNAME,
        password=sample.SAMPLE_PASSWORD,
        requests_per_second=1000.0,
        max_retries=0,
        transport=httpx.MockTransport(handler),
    ) as client:
        result = await collect_vsphere(client)

    assert len(result["clusters"]) == 2 and len(result["datacenters"]) == 1
    assert result["sections"]["hosts"]["error"].startswith("Could not reach the vSphere server")
    # The parts after it are not tried one by one.
    for key in ("virtual_machines", "datastores", "distributed_switches"):
        assert result["sections"][key]["error"].startswith("not read: ")
    # One failed read, then only the clean-up attempts (view, logout).
    assert fake.counts["down"] == 3
    assert len(result["errors"]) == 1


# ── Trust, identity and read-only ────────────────────────────────────────────


async def test_an_untrusted_certificate_stops_before_the_credentials_are_sent(monkeypatch):
    monkeypatch.setattr(client_module.asyncio, "sleep", _no_sleep)
    attempts = []

    def handler(request: httpx.Request) -> httpx.Response:
        attempts.append(request)
        raise httpx.ConnectError("TLS handshake failed") from ssl.SSLCertVerificationError(
            1, "certificate verify failed: self-signed certificate"
        )

    client = VsphereClient(
        sample.VCENTER_URL,
        username=sample.SAMPLE_USERNAME,
        password=sample.SAMPLE_PASSWORD,
        transport=httpx.MockTransport(handler),
    )
    with pytest.raises(VsphereApiError) as excinfo:
        await collect_vsphere(client)
    await client.close()

    assert "does not trust its TLS certificate" in str(excinfo.value) and excinfo.value.stop is True
    # Not retried, and nothing after it: no login was attempted.
    assert len(attempts) == 1 and b"Login" not in attempts[0].content
    assert sample.SAMPLE_PASSWORD not in str(excinfo.value)


def test_the_certificate_check_cannot_be_turned_off():
    parameters = inspect.signature(VsphereClient).parameters
    assert not any(name.startswith("verify") or "insecure" in name for name in parameters)
    assert "ca_pem" in parameters


async def test_a_redirect_is_refused():
    requests = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(302, headers={"Location": "https://elsewhere.example.com/sdk"})

    client = VsphereClient(
        sample.VCENTER_URL,
        username=sample.SAMPLE_USERNAME,
        password=sample.SAMPLE_PASSWORD,
        transport=httpx.MockTransport(handler),
    )
    with pytest.raises(VsphereApiError, match="redirect"):
        await client.connect()
    await client.close()
    assert len(requests) == 1 and requests[0].url.host == "vcenter.example.com"


async def test_a_different_vcenter_behind_the_address_is_refused_before_login():
    fake = _FakeVsphere()
    client = _client(fake, expected_instance_uuid="00000000-0000-4000-8000-000000000000")
    with pytest.raises(VsphereApiError, match="different server") as excinfo:
        await collect_vsphere(client)
    await client.close()
    assert excinfo.value.stop is True
    assert fake.calls == ["RetrieveServiceContent"]

    # The pinned identity itself is accepted, whatever its letter case.
    same = _FakeVsphere()
    async with _client(same, expected_instance_uuid=sample.VCENTER_INSTANCE_UUID.upper()) as accepted:
        about = await accepted.connect()
    assert about["instanceUuid"] == sample.VCENTER_INSTANCE_UUID and same.logins == 1


async def test_something_that_is_not_vsphere_is_refused_before_login():
    fake = _FakeVsphere()
    fake.about["apiType"] = "SomethingElse"
    client = _client(fake)
    with pytest.raises(VsphereApiError, match="neither a vCenter nor an ESXi host"):
        await client.connect()
    await client.close()
    assert fake.calls == ["RetrieveServiceContent"]


async def test_refused_credentials_are_not_tried_again():
    fake = _FakeVsphere()
    client = _client(fake, password="not-the-password")
    with pytest.raises(VsphereApiError) as excinfo:
        await collect_vsphere(client)
    await client.close()

    assert excinfo.value.fault == "InvalidLogin" and excinfo.value.stop is True
    assert "rejected the user name or password" in str(excinfo.value)
    assert "not-the-password" not in str(excinfo.value) and "not-the-password" not in excinfo.value.detail
    assert fake.counts["Login"] == 1 and fake.logins == 0
    # Nothing was opened, so there is nothing to log out of.
    assert fake.calls == ["RetrieveServiceContent", "Login"]


async def test_only_read_operations_are_ever_sent():
    assert READ_METHODS == {
        "RetrieveServiceContent",
        "Login",
        "Logout",
        "CreateContainerView",
        "DestroyView",
        "RetrievePropertiesEx",
        "ContinueRetrievePropertiesEx",
        "CancelRetrievePropertiesEx",
        "QueryPerfProviderSummary",
        "QueryPerf",
    }
    fake = _FakeVsphere()
    async with _client(fake) as client:
        await client.connect()
        sent = len(fake.calls)
        for method in ("PowerOffVM_Task", "Destroy_Task", "ReconfigVM_Task", "CreateSnapshot_Task", "RelocateVM_Task"):
            with pytest.raises(VsphereApiError, match="never sent"):
                await client.call(method, sample.VM_WEB)
        # Refused before a request is built.
        assert len(fake.calls) == sent


async def test_a_busy_server_is_tried_again(monkeypatch):
    monkeypatch.setattr(client_module.asyncio, "sleep", _no_sleep)
    fake = _FakeVsphere()
    answers = {"busy": 1}

    def handler(request: httpx.Request) -> httpx.Response:
        if answers["busy"]:
            answers["busy"] -= 1
            return httpx.Response(503, headers={"Retry-After": "1"})
        return fake.handler(request)

    async with VsphereClient(
        sample.VCENTER_URL,
        username=sample.SAMPLE_USERNAME,
        password=sample.SAMPLE_PASSWORD,
        transport=httpx.MockTransport(handler),
    ) as client:
        about = await client.connect()
        assert about["apiType"] == "VirtualCenter"
        assert client.stats["retries"] == 1 and client.is_vcenter


# ── The address and the XML ──────────────────────────────────────────────────


def test_the_address_must_be_the_https_host():
    assert validate_base_url("vcenter.example.com") == "https://vcenter.example.com"
    assert validate_base_url("https://vcenter.example.com/sdk") == "https://vcenter.example.com"
    assert validate_base_url("https://vcenter.example.com:8443/ui/") == "https://vcenter.example.com:8443"
    for bad in (
        "",
        "http://vcenter.example.com",
        "https://vcenter.example.com/rest",
        "https://user:secret@vcenter.example.com",
        "https://vcenter.example.com/sdk?x=1",
    ):
        with pytest.raises(ValueError):
            validate_base_url(bad)


def test_request_arguments_are_escaped():
    assert render("password", 'a<b&"c') == '<password>a&lt;b&amp;"c</password>'
    assert render("_this", Ref("Folder", "group-d1")) == '<_this type="Folder">group-d1</_this>'
    assert render("type", ["HostSystem", "VirtualMachine"]) == "<type>HostSystem</type><type>VirtualMachine</type>"
    assert render("recursive", True) == "<recursive>true</recursive>"
    assert render("locale", None) == ""
    assert render("selectSet", {"@xsi:type": "TraversalSpec", "path": "view", "skip": False}) == (
        '<selectSet xsi:type="TraversalSpec"><path>view</path><skip>false</skip></selectSet>'
    )


def test_answers_become_plain_data():
    xsi = 'xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance" xmlns:xsd="http://www.w3.org/2001/XMLSchema"'
    assert to_data(ElementTree.fromstring(f'<val {xsi} xsi:type="xsd:boolean">true</val>')) is True
    assert to_data(ElementTree.fromstring(f'<val {xsi} xsi:type="xsd:long">4398046511104</val>')) == 4398046511104
    assert to_data(ElementTree.fromstring(f'<val {xsi} xsi:type="VirtualMachinePowerState">poweredOn</val>')) == (
        "poweredOn"
    )
    assert to_data(ElementTree.fromstring(f'<val {xsi} type="HostSystem" xsi:type="ManagedObjectReference">h-1</val>')) == (
        Ref("HostSystem", "h-1")
    )
    assert to_data(ElementTree.fromstring(f'<val {xsi} xsi:type="ArrayOfPhysicalNic"/>')) == []
    assert to_data(ElementTree.fromstring(f'<fault {xsi} xsi:type="NoPermission"/>')) == {"_type": "NoPermission"}
    nested = to_data(
        ElementTree.fromstring(
            f'<val {xsi} xsi:type="HostVirtualSwitch"><name>vSwitch0</name><mtu>1500</mtu>'
            "<pnic>a</pnic><pnic>b</pnic><bridge><active>true</active></bridge></val>"
        )
    )
    # Nested members carry no type: they stay text, and a repeated one is a list.
    assert nested == {
        "_type": "HostVirtualSwitch",
        "name": "vSwitch0",
        "mtu": "1500",
        "pnic": ["a", "b"],
        "bridge": {"active": "true"},
    }
    assert as_list(None) == [] and as_list("a") == ["a"] and as_list(["a", "b"]) == ["a", "b"]


async def test_a_document_type_declaration_is_refused():
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=b'<!DOCTYPE x [<!ENTITY a "b">]><x>&a;</x>')

    client = VsphereClient(
        sample.VCENTER_URL,
        username=sample.SAMPLE_USERNAME,
        password=sample.SAMPLE_PASSWORD,
        transport=httpx.MockTransport(handler),
    )
    with pytest.raises(VsphereApiError, match="document type declaration"):
        await client.connect()
    await client.close()


# ── Capacity, storage and snapshots ──────────────────────────────────────────


def _object_of(fake: _FakeVsphere, ref: Ref) -> dict[str, Any]:
    return next(item for item in fake.objects if item["ref"] == ref)


async def test_capacity_storage_and_snapshots_are_collected():
    fake = _FakeVsphere()
    _object_of(fake, sample.VM_WEB)["props"]["snapshot"] = {
        "_type": "VirtualMachineSnapshotInfo",
        "rootSnapshotList": [
            sample.snapshot_tree(
                "before upgrade",
                "2026-01-02T08:00:00Z",
                [sample.snapshot_tree("after upgrade", "2026-01-05T09:30:00Z")],
            ),
            sample.snapshot_tree("second root", "2026-01-03T10:00:00Z"),
        ],
    }
    result = await _collect(fake)
    host = _by_name(result["hosts"])["esx-prod-01.example.com"]
    # 16 cores of 2400 MHz; 256 GiB.
    assert (host["cpu_capacity_mhz"], host["memory_capacity_mb"]) == (38400, 262144)
    vms = _by_name(result["virtual_machines"])
    assert vms["web-01"]["storage_committed_bytes"] == 30 * 2**30
    assert vms["web-01"]["storage_uncommitted_bytes"] == 10 * 2**30
    # Parents before children, every root.
    assert vms["web-01"]["snapshots"] == [
        {"name": "before upgrade", "created": "2026-01-02T08:00:00Z"},
        {"name": "second root", "created": "2026-01-03T10:00:00Z"},
        {"name": "after upgrade", "created": "2026-01-05T09:30:00Z"},
    ]
    # No snapshot: the property is not returned at all, which is "none".
    assert vms["db-01"]["snapshots"] == []
    # Switched off: its files still take their space.
    assert vms["batch-01"]["storage_committed_bytes"] == 30 * 2**30 and vms["batch-01"]["snapshots"] == []


async def test_snapshots_the_account_may_not_read_are_unknown_not_none():
    fake = _FakeVsphere()
    _object_of(fake, sample.VM_WEB)["props"]["snapshot"] = {
        "_type": "VirtualMachineSnapshotInfo",
        "rootSnapshotList": [sample.snapshot_tree("kept", "2026-01-02T08:00:00Z")],
    }
    fake.refused.add((sample.VM_WEB.value, "snapshot"))
    result = await _collect(fake)
    assert _by_name(result["virtual_machines"])["web-01"]["snapshots"] is None


async def test_a_host_whose_hardware_was_not_read_has_no_capacity():
    fake = _FakeVsphere()
    props = _object_of(fake, sample.HOST_A)["props"]
    del props["summary.hardware.numCpuCores"], props["summary.hardware.memorySize"]
    host = _by_name((await _collect(fake))["hosts"])["esx-prod-01.example.com"]
    assert host["cpu_capacity_mhz"] is None and host["memory_capacity_mb"] is None
    assert host["cpu_usage_mhz"] == 4200


# ── Disk latency and network traffic ─────────────────────────────────────────

_HOST_A, _WEB, _DB, _LAB, _OFF = (
    f"{ref.type}:{ref.value}" for ref in (sample.HOST_A, sample.VM_WEB, sample.VM_DB, sample.VM_LAB, sample.VM_OFF)
)


async def _collect_with_performance(fake: _FakeVsphere, url: str = sample.VCENTER_URL) -> tuple[dict, dict]:
    async with _client(fake, url) as client:
        raw = await collect_vsphere(client)
        status = await perf_module.collect_performance(client, raw)
    return raw, status


def test_the_wanted_counters_are_found_by_what_they_measure_not_by_number():
    found = perf_module.resolve_counters(sample.PERF_COUNTERS)
    assert {number: counter.value_key for number, counter in found.items()} == {
        sample.LATENCY_COUNTER: "disk_latency_ms",
        sample.NET_IN_COUNTER: "net_in_bps",
        sample.NET_OUT_COUNTER: "net_out_bps",
    }
    # Renumbered on another server: still found; one it lacks is left out.
    moved = copy.deepcopy(sample.PERF_COUNTERS)
    for info in moved:
        info["key"] += 1000
    assert sorted(perf_module.resolve_counters(moved)) == [1133, 1148, 1149]
    only_net = [info for info in sample.PERF_COUNTERS if info["groupInfo"]["key"] == "net"]
    assert {c.value_key for c in perf_module.resolve_counters(only_net).values()} == {"net_in_bps", "net_out_bps"}
    assert perf_module.resolve_counters(None) == {} and perf_module.resolve_counters([{"key": "x"}]) == {}


async def test_disk_latency_and_traffic_are_read_for_what_is_running():
    fake = _FakeVsphere()
    raw, status = await _collect_with_performance(fake)
    assert status == {"available": True, "complete": True, "asked": 6, "read": 6, "not_read": [], "error": ""}
    assert raw["performance"] == status
    hosts, vms = _by_name(raw["hosts"]), _by_name(raw["virtual_machines"])
    first = hosts["esx-prod-01.example.com"]
    # Milliseconds as read; kilobytes a second as bits a second.
    assert first["disk_latency_ms"] == 4.0
    assert (first["net_in_bps"], first["net_out_bps"]) == (2000 * 8192.0, 1500 * 8192.0)
    assert vms["db-01"]["disk_latency_ms"] == 3.0 and vms["db-01"]["net_in_bps"] == 310 * 8192.0
    # Switched off: asked nothing, and no value rather than 0.
    off = vms["batch-01"]
    assert (off["disk_latency_ms"], off["net_in_bps"], off["net_out_bps"]) == (None, None, None)
    assert _OFF not in [name for batch in fake.perf_batches for name in batch]
    # Hosts, then machines: three counters an object fit one request each.
    assert [len(batch) for batch in fake.perf_batches] == [3, 3]
    assert fake.counts["QueryPerfProviderSummary"] == 2
    # The same values as the sample data carries without a server.
    assert sample.build_sample_raw()["hosts"][0]["disk_latency_ms"] == raw["hosts"][0]["disk_latency_ms"]


async def test_an_esxi_host_on_its_own_is_read_too():
    raw, status = await _collect_with_performance(_FakeVsphere("esxi"), sample.ESXI_URL)
    assert status["complete"] and status["read"] == 2
    assert raw["hosts"][0]["disk_latency_ms"] == 4.0


async def test_an_object_the_server_refuses_is_a_gap_and_the_others_are_read():
    fake = _FakeVsphere()
    fake.perf_refused = {_DB}
    raw, status = await _collect_with_performance(fake)
    vms = _by_name(raw["virtual_machines"])
    assert vms["db-01"]["disk_latency_ms"] is None and vms["db-01"]["net_in_bps"] is None
    assert vms["web-01"]["disk_latency_ms"] == 2.0 and vms["lab-01"]["disk_latency_ms"] == 4.0
    assert status["not_read"] == [_DB] and status["read"] == 5 and status["asked"] == 6
    assert status["complete"] is False and status["error"] == ""
    # The request that named it was halved until it stood alone.
    assert [_DB] in fake.perf_batches


async def test_a_counter_the_server_did_not_fill_is_a_gap():
    fake = _FakeVsphere()
    # -1 is the server's "no value"; a counter it has no series for is absent.
    fake.perf_readings[_HOST_A][sample.LATENCY_COUNTER] = -1
    del fake.perf_readings[_WEB][sample.NET_OUT_COUNTER]
    raw, _status = await _collect_with_performance(fake)
    host = _by_name(raw["hosts"])["esx-prod-01.example.com"]
    assert host["disk_latency_ms"] is None and host["net_in_bps"] == 2000 * 8192.0
    web = _by_name(raw["virtual_machines"])["web-01"]
    assert web["net_out_bps"] is None and web["net_in_bps"] == 300 * 8192.0


async def test_a_reading_that_stopped_being_refreshed_is_a_gap():
    fake = _FakeVsphere()
    fake.perf_times[_LAB] = "2026-01-10T09:00:00Z"  # three hours behind the others
    raw, status = await _collect_with_performance(fake)
    assert _by_name(raw["virtual_machines"])["lab-01"]["disk_latency_ms"] is None
    assert _by_name(raw["virtual_machines"])["web-01"]["disk_latency_ms"] == 2.0
    assert status["read"] == 5 and status["complete"] is False


@pytest.mark.parametrize("knob", ["no_counters", "no_current_values"])
async def test_a_server_without_these_values_gives_gaps_and_no_error(knob):
    fake = _FakeVsphere()
    if knob == "no_counters":
        fake.perf_counters = [info for info in fake.perf_counters if info["groupInfo"]["key"] == "cpu"]
    else:
        fake.perf_supported = False
    raw, status = await _collect_with_performance(fake)
    assert status["error"] == "" and status["read"] == 0 and status["complete"] is False
    assert status["available"] is (knob == "no_current_values")
    assert fake.perf_batches == []
    assert all(host["disk_latency_ms"] is None and host["net_in_bps"] is None for host in raw["hosts"])
    # The inventory itself is whole.
    assert raw["complete"] is True and raw["errors"] == []


async def test_a_performance_manager_that_refuses_every_query_fails_nothing():
    fake = _FakeVsphere()
    fake.perf_fault = "NoPermission"
    raw, status = await _collect_with_performance(fake)
    # Refused one object at a time: every object is a gap, the inventory stands.
    assert status["read"] == 0 and len(status["not_read"]) == 6 and status["complete"] is False
    assert all(vm["disk_latency_ms"] is None for vm in raw["virtual_machines"])
    assert raw["complete"] is True and len(raw["hosts"]) == 3


@pytest.mark.parametrize("failed_query", [1, 2])
async def test_unexpected_performance_error_stores_inventory_with_a_warning(monkeypatch, failed_query):
    fake = _FakeVsphere()
    fake.perf_error_on = failed_query
    monkeypatch.setattr(topology, "_vsphere_client", lambda *_: _client(fake))
    org = await db.create_meraki_org("Lab vCenter", provider="vsphere", base_url=sample.VCENTER_URL)
    assert org is not None
    started = time.monotonic()
    raw = await topology._collect_vsphere(org, sample.SAMPLE_PASSWORD, {}, lambda _: None)
    result = await topology._store_snapshot(org, source.build_snapshot(raw), user="reader", started=started)

    stored = await db.get_meraki_org(org["id"])
    assert stored is not None and stored["last_build_status"] == "partial"
    assert result["warning_count"] == 1 and len(fake.perf_batches) == failed_query
    snapshot = await topology.read_snapshot(result["snapshot_id"])
    assert snapshot is not None
    (warning,) = snapshot["collection"]["errors"]
    assert warning["scope"] == org["name"] and warning["path"] == "disk latency and network traffic"
    assert warning["measurement"] is True
    assert warning["message"] and "unexpected sample structure" not in warning["message"]

    inventory = snapshot["inventory"]
    assert inventory["complete"] is True and inventory["performance"]["complete"] is False
    hosts, machines = inventory["hosts"], inventory["virtual_machines"]
    assert len(hosts) == 3 and len(machines) == 4
    # Hosts are queried first. A failure on the second query leaves their readings intact.
    if failed_query == 2:
        assert _by_name(hosts)["esx-prod-01.example.com"]["disk_latency_ms"] == 4.0
    unread = hosts + machines if failed_query == 1 else machines
    for row in unread:
        assert (row["disk_latency_ms"], row["net_in_bps"], row["net_out_bps"]) == (None, None, None)


async def test_a_session_that_expires_while_reading_values_logs_in_again():
    fake = _FakeVsphere()
    fake.expire_on = ("QueryPerf", 1)
    raw, status = await _collect_with_performance(fake)
    assert status["complete"] is True and status["read"] == 6 and fake.logins == 2
    assert _by_name(raw["hosts"])["esx-prod-01.example.com"]["disk_latency_ms"] == 4.0


async def test_a_series_that_does_not_line_up_with_its_sample_times_is_left_out():
    counters = perf_module.resolve_counters(sample.PERF_COUNTERS)
    answer = {
        "entity": sample.HOST_A,
        "sampleInfo": {"timestamp": sample.PERF_SAMPLE_TIME, "interval": "20"},
        "value": [
            {"id": {"counterId": str(sample.LATENCY_COUNTER), "instance": ""}, "value": ["3", "9"]},
            # One adapter only, not the object's sum.
            {"id": {"counterId": str(sample.NET_IN_COUNTER), "instance": "vmnic0"}, "value": "700"},
            {"id": {"counterId": str(sample.NET_OUT_COUNTER), "instance": ""}, "value": "50"},
        ],
    }
    parsed = perf_module.parse_answer([answer], counters)
    assert set(parsed[_HOST_A]) == {"net_out_bps", "at"} and parsed[_HOST_A]["net_out_bps"] == 50 * 8192.0
    # No sample time: nothing to date the readings by.
    assert perf_module.parse_answer([{**answer, "sampleInfo": {"interval": "20"}}], counters) == {}
