"""The ``virtualization`` report of a Windows server agent, as it is accepted.

Strict and bounded like the health and posture reports: an unknown field, a
wrong type or a list past its limit refuses the whole report. The agent names
no Plexus record and no time: the host is the one its credential is bound to
and the time is the arrival.

``hyperv.status`` is ``absent`` on a server without the Hyper-V role (the
agent found no Hyper-V provider) and ``failed`` when the provider could not
be read. ``machines.status`` is ``partial`` when the list is cut at the limit
or the server runs more machines than the agent was shown: the rows are true,
but a machine that is not among them is not known to be gone.

A machine's ``health`` is what Hyper-V itself says of it (``unknown`` when it
says nothing usable); ``cpu_percent`` and ``memory_assigned_mb`` are what a
running machine uses right now. Agents before these readings omit all three:
then nothing is known, which is never a failure and never a zero.
"""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from netcontrol import server_agent_protocol as protocol

_STRICT = ConfigDict(extra="forbid", strict=True)
Label = Annotated[str, Field(min_length=1, max_length=200)]
Loose = Annotated[str, Field(max_length=200)]
Guid = Annotated[str, Field(pattern=r"^[0-9A-Fa-f]{8}(-[0-9A-Fa-f]{4}){3}-[0-9A-Fa-f]{12}$")]
Whole = Annotated[int, Field(ge=0, le=2**62)]
AddressText = Annotated[str, Field(max_length=64)]
AddressList = Annotated[list[AddressText], Field(max_length=protocol.MAX_VM_ADDRESSES)]


class Adapter(BaseModel):
    model_config = _STRICT
    id: Label  # the adapter's own identity on the server; kept while the adapter exists
    name: Loose = ""
    mac: Annotated[str, Field(max_length=17)] = ""
    # What the guest reports, in the order it reports it; null when it reports nothing.
    ip_addresses: AddressList | None = None
    subnets: AddressList | None = None


class Machine(BaseModel):
    model_config = _STRICT
    id: Guid
    name: Loose = ""
    state: Literal["running", "off", "paused", "saved", "other"]
    health: Literal["ok", "degraded", "failed", "unknown"] | None = None  # null: an agent that does not read it
    migrating: bool = False  # a hint only: it names no destination
    vcpus: Whole | None = None
    memory_mb: Whole | None = None  # the startup memory when dynamic_memory is true
    dynamic_memory: bool | None = None
    # A running machine only: the mean load of its virtual processors, and the memory assigned to it now.
    cpu_percent: Annotated[int, Field(ge=0, le=100)] | None = None
    memory_assigned_mb: Whole | None = None
    disks: Annotated[int, Field(ge=0, le=1024)] | None = None
    disk_bytes: Whole | None = None  # the capacity of the virtual disks; null when one is unknown
    adapters: Annotated[list[Adapter], Field(max_length=protocol.MAX_VM_ADAPTERS)] | None = None


class Machines(BaseModel):
    model_config = _STRICT
    status: Literal["ok", "partial", "failed"]
    rows: Annotated[list[Machine], Field(max_length=protocol.MAX_VIRTUAL_MACHINES)] = []

    @model_validator(mode="after")
    def _a_failed_read_lists_nothing(self) -> Machines:
        if self.status == "failed" and self.rows:
            raise ValueError("a failed read lists no machine")
        return self


class Switch(BaseModel):
    model_config = _STRICT
    id: Label
    name: Loose = ""
    health: Literal["ok", "degraded", "failed", "unknown"]


class Switches(BaseModel):
    model_config = _STRICT
    status: Literal["ok", "failed"]
    rows: Annotated[list[Switch], Field(max_length=protocol.MAX_VIRTUAL_SWITCHES)] = []


class Node(BaseModel):
    model_config = _STRICT
    name: Label
    state: Literal["up", "down", "paused", "joining", "unknown"]


class Cluster(BaseModel):
    model_config = _STRICT
    # absent: the server has no failover cluster provider; failed: it could not be read.
    status: Literal["ok", "absent", "failed"]
    name: Label | None = None
    nodes: Annotated[list[Node], Field(max_length=protocol.MAX_CLUSTER_NODES)] = []

    @model_validator(mode="after")
    def _only_a_read_cluster_has_a_name(self) -> Cluster:
        if (self.status == "ok") != (self.name is not None) or (self.status != "ok" and self.nodes):
            raise ValueError("a cluster that was read has a name; one that was not has neither name nor nodes")
        return self


class Volume(BaseModel):
    model_config = _STRICT
    id: Label  # Windows volume identity, scoped on the server side to the cluster or host
    name: Label
    state: Literal["online", "redirected", "no_access", "maintenance", "degraded", "failed", "unknown"]
    capacity_bytes: Whole | None = None
    free_bytes: Whole | None = None


class Storage(BaseModel):
    model_config = _STRICT
    status: Literal["ok", "partial", "failed"]
    rows: Annotated[list[Volume], Field(max_length=protocol.MAX_HYPERV_VOLUMES)] = []

    @model_validator(mode="after")
    def _check_rows(self) -> Storage:
        if self.status == "failed" and self.rows:
            raise ValueError("a failed read lists no volume")
        ids = {row.id.strip().casefold().rstrip("\\") for row in self.rows}
        if "" in ids or len(ids) != len(self.rows):
            raise ValueError("a volume needs a unique identity")
        return self


class HyperV(BaseModel):
    model_config = _STRICT
    status: Literal["ok", "absent", "failed"]
    machines: Machines | None = None
    switches: Switches | None = None
    cluster: Cluster | None = None
    storage: Storage | None = None  # absent on earlier agents

    @model_validator(mode="after")
    def _sections_only_with_the_role(self) -> HyperV:
        sections = (self.machines, self.switches, self.cluster)
        if self.status == "ok" and None in sections:
            raise ValueError("a server with the role reports every section")
        if self.status != "ok" and any(section is not None for section in (*sections, self.storage)):
            raise ValueError("a server without a readable role reports no section")
        if self.storage and self.storage.rows and (not self.cluster or self.cluster.status == "failed"):
            raise ValueError("cannot place storage without reading cluster membership")
        return self


class VirtualizationReport(BaseModel):
    model_config = _STRICT
    schema_version: Literal[1]
    kind: Literal["virtualization"]
    distro: Literal["windows"]
    hyperv: HyperV
