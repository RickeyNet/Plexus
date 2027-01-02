"""
meraki_topology.py -- Meraki support for the Topology feature.

The newest snapshot of every Meraki organization is merged into the graph
served by ``/api/topology`` (see ``netcontrol.routes.topology``), so Meraki
devices live on the same map as SNMP-discovered ones. This module provides
what feeds and surrounds that merge:

  - Meraki organization CRUD (Dashboard API key is write-only, stored encrypted)
  - Cato Networks accounts, which are stored and collected like an
    organization (``provider`` "cato") and produce the same snapshot format
  - Cisco FMCs and the FTDs they manage, stored and collected the same way
    (``provider`` "fmc"; entries stored as "anyconnect" by earlier releases
    are read as "fmc")
  - Palo Alto Panoramas and the firewalls they manage, stored and collected
    the same way (``provider`` "panorama")
  - Appgate SDP collectives (Controllers, Gateways, connected users), stored
    and collected the same way (``provider`` "appgate")
  - OPNsense firewalls (interfaces, gateways, tunnels, firmware), stored and
    collected the same way (``provider`` "opnsense"); a collection also stores
    the firewall's config.xml as a configuration backup and its security
    audit as software advisories (``netcontrol.routes.opnsense_collection``)
  - VMware vCenters and single ESXi hosts, stored and collected the same way
    (``provider`` "vsphere"): the password is the write-only secret, the
    certificate is always checked, and a collection stores the inventory as
    read without drawing it (``netcontrol.integrations.vsphere.source``)
  - AWS, Azure and GCP: the accounts Cloud Visibility discovers are turned
    into one more snapshot per cloud (``provider`` "aws" / "azure" / "gcp")
    whenever their discovery changes
  - On-demand collection builds as background jobs with pollable progress,
    and scheduled collection of every source that is due
    (``run_scheduled_collections``, run by a background loop of the app)
  - Stored snapshots: list / fetch JSON / delete, and an in-memory cache of
    the latest one per organization
  - Per-node Meraki detail sections and whole-map deep search
  - Path Mode's trace of a flow hop by hop across every device on the map
    (``/api/topology/path``, ``netcontrol.integrations.pathtrace``)
  - The reachability sweep: one destination traced from every source
    network the filters keep, as JSON or CSV (``/api/topology/reachability``)
  - The failure simulation of one flow (``/api/topology/path/failure``), what
    a failure affects (``/api/topology/failure/impact``) and the single
    points of failure as a background run
    (``/api/topology/failure/single-points``, ``netcontrol.routes.single_points``)
  - The list of everything that feeds the map (``/api/topology/sources``):
    neighbor discovery, the inventory route/configuration collection
    (``netcontrol.routes.inventory_collection``), organizations and accounts,
    with their last collection
  - Self-contained interactive HTML export of the whole topology

Registered under the ``topology`` feature: reads need ``topology``, builds
and deletes need ``topology.write``, organization (credential) management
needs admin.

Object scope: the organizations, accounts and snapshots are no inventory
hosts, so a caller limited to selected inventory groups does not see them
(lists are empty, an id answers 404, builds and demo data are refused). Its
map, path traces, reachability sweeps, summaries, searches and exports cover
the hosts of its inventory groups and the neighbors they report
(``netcontrol.routes.topology.LinkScope``).

The routes live under ``/api/sources`` (``/api/sources/{id}/validate``,
``/api/sources/snapshots``...), since an entry can be any of the providers
above; nothing here is named after Meraki.
"""

from __future__ import annotations

import asyncio
import copy
import csv
import io
import json
import re
import socket
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from functools import partial
from typing import Any, Literal

import routes.database as db
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, JSONResponse, Response
from pydantic import BaseModel, Field, field_validator

from netcontrol import endpoint_watch, interface_rules, port_links, xlsx
from netcontrol.bounded_map import BoundedDict
from netcontrol.integrations import fabric_source
from netcontrol.integrations.appgate.client import (
    AppgateApiError,
    AppgateClient,
    validate_base_url as validate_appgate_base_url,
)
from netcontrol.integrations.appgate.collector import (
    DEFAULT_OPTIONS as APPGATE_DEFAULT_OPTIONS,
    collect_appgate,
    sanitize_options as sanitize_appgate_options,
)
from netcontrol.integrations.appgate.normalize import build_snapshot as build_appgate_snapshot
from netcontrol.integrations.appgate.sample import build_sample_raw as build_appgate_sample_raw
from netcontrol.integrations.aws.normalize import build_snapshot as build_aws_snapshot
from netcontrol.integrations.aws.reachability import Reachability
from netcontrol.integrations.aws.sample import build_sample as build_aws_sample
from netcontrol.integrations.azure.normalize import build_snapshot as build_azure_snapshot
from netcontrol.integrations.azure.reachability import Reachability as AzureReachability
from netcontrol.integrations.azure.sample import build_sample as build_azure_sample
from netcontrol.integrations.bigip import sample as bigip_sample, source as bigip_source
from netcontrol.integrations.bigip.client import (
    BigIpApiError,
    BigIpClient,
    validate_base_url as validate_bigip_base_url,
)
from netcontrol.integrations.bigip.collector import collect_bigip, collect_extras
from netcontrol.integrations.bigip.normalize import build_snapshot as build_bigip_snapshot
from netcontrol.integrations.cato.client import (
    DEFAULT_BASE_URL as CATO_BASE_URL,
    CatoApiError,
    CatoClient,
    validate_base_url as validate_cato_base_url,
)
from netcontrol.integrations.cato.collector import (
    DEFAULT_OPTIONS as CATO_DEFAULT_OPTIONS,
    VALIDATE_QUERY as CATO_VALIDATE_QUERY,
    collect_account,
    sanitize_options as sanitize_cato_options,
    user_ranges as cato_user_ranges,
)
from netcontrol.integrations.cato.normalize import build_snapshot as build_cato_snapshot
from netcontrol.integrations.cato.sample import build_sample_raw as build_cato_sample_raw
from netcontrol.integrations.cisco_aci import (
    PROVIDER as PROVIDER_ACI,
    collector as aci_collector,
    config as aci_config,
    sample as aci_sample,
    source as aci_source,
)
from netcontrol.integrations.cisco_aci.client import (
    CiscoAciApiError,
    CiscoAciClient,
    validate_base_url as validate_aci_url,
)
from netcontrol.integrations.cisco_aci.normalize import build_snapshot as build_aci_snapshot
from netcontrol.integrations.cisco_sdwan import (
    collector as sdwan_collector,
    sample as sdwan_sample,
    source as sdwan_source,
)
from netcontrol.integrations.cisco_sdwan.client import (
    CiscoSdwanApiError,
    CiscoSdwanClient,
    validate_base_url as validate_sdwan_url,
)
from netcontrol.integrations.cisco_sdwan.normalize import build_snapshot as build_sdwan_snapshot
from netcontrol.integrations.fmc.client import (
    FmcApiError,
    FmcClient,
    validate_base_url as validate_fmc_base_url,
)
from netcontrol.integrations.fmc.collector import (
    DEFAULT_OPTIONS as FMC_DEFAULT_OPTIONS,
    collect_fmc,
    sanitize_options as sanitize_fmc_options,
)
from netcontrol.integrations.fmc.normalize import build_snapshot as build_fmc_snapshot
from netcontrol.integrations.fmc.sample import build_sample_raw as build_fmc_sample_raw
from netcontrol.integrations.gcp.normalize import build_snapshot as build_gcp_snapshot
from netcontrol.integrations.gcp.reachability import Reachability as GcpReachability
from netcontrol.integrations.gcp.sample import build_sample as build_gcp_sample
from netcontrol.integrations.http_common import CA_PEM_INVALID, guard_api_host
from netcontrol.integrations.meraki import payload_cache, switch_diagnostics
from netcontrol.integrations.meraki.client import (
    DEFAULT_BASE_URL,
    MerakiApiError,
    MerakiClient,
    pacer_for_org,
    validate_base_url,
)
from netcontrol.integrations.meraki.clients import client_records
from netcontrol.integrations.meraki.collector import DEFAULT_OPTIONS, collect_organization, sanitize_options
from netcontrol.integrations.meraki.enrich import (
    collected_sections,
    config_sections,
    enrich_snapshot,
    load_inventory_index,
)
from netcontrol.integrations.meraki.forwarding import canonical
from netcontrol.integrations.meraki.html_export import (
    export_csp,
    export_filename,
    pyodide_runtime,
    render_topology_html,
    tracer_payload,
)
from netcontrol.integrations.meraki.normalize import build_snapshot
from netcontrol.integrations.meraki.sample import build_sample_raw
from netcontrol.integrations.meraki.subnets import (
    REMOTE_USER_FIELDS,
    hosts_named,
    subnet_index,
    subnets_containing,
)
from netcontrol.integrations.meraki.unified import (
    build_search_index,
    graph_to_snapshot,
    node_details,
    search_index,
    virtual_appliance_pairs,
)
from netcontrol.integrations.meraki.vpn_reach import VpnCarrier
from netcontrol.integrations.opnsense.client import (
    OpnsenseApiError,
    OpnsenseClient,
    split_credentials as split_opnsense_credentials,
    validate_base_url as validate_opnsense_base_url,
)
from netcontrol.integrations.opnsense.collector import (
    DEFAULT_OPTIONS as OPNSENSE_DEFAULT_OPTIONS,
    PATH_SYSTEM as OPNSENSE_PATH_SYSTEM,
    collect_opnsense,
    sanitize_options as sanitize_opnsense_options,
)
from netcontrol.integrations.opnsense.normalize import build_snapshot as build_opnsense_snapshot
from netcontrol.integrations.opnsense.sample import (
    SAMPLE_URL as SAMPLE_OPNSENSE_URL,
    build_sample_raw as build_opnsense_sample_raw,
)
from netcontrol.integrations.panorama.client import (
    PanoramaApiError,
    PanoramaClient,
    validate_base_url as validate_panorama_base_url,
)
from netcontrol.integrations.panorama.collector import (
    COMMAND_DEVICE_GROUPS as PANORAMA_DEVICE_GROUPS,
    COMMAND_SYSTEM_INFO as PANORAMA_SYSTEM_INFO,
    DEFAULT_OPTIONS as PANORAMA_DEFAULT_OPTIONS,
    collect_panorama,
    sanitize_options as sanitize_panorama_options,
)
from netcontrol.integrations.panorama.normalize import build_snapshot as build_panorama_snapshot
from netcontrol.integrations.panorama.sample import build_sample_raw as build_panorama_sample_raw
from netcontrol.integrations.pathtrace import (
    apps as trace_apps,
    name_owner,
    placement as trace_placement,
    summarize as reach_summarize,
    sweep as reach_sweep,
)
from netcontrol.integrations.pathtrace.engine import PROTOCOLS as PATH_PROTOCOLS, Tracer
from netcontrol.integrations.pathtrace.failure import PickError
from netcontrol.integrations.pathtrace.inventory import forwarding_for_host, subnets_for_host
from netcontrol.integrations.pathtrace.model import INVENTORY_ORG_REF, net
from netcontrol.integrations.pathtrace.offline import (
    dumps as offline_dumps,
    export_ids,
    graph_node_id as _graph_node_id,
    inputs as offline_inputs,
    trace as offline_trace,
)
from netcontrol.integrations.pathtrace.source_user import MAX_SOURCE_USER_CHARS, clean_source_user
from netcontrol.integrations.provider_keys import FABRIC_PROVIDERS, LEGACY_PROVIDERS, provider_key
from netcontrol.integrations.remote_users import apply_user_directory, find_users
from netcontrol.integrations.vsphere import source as vsphere_source
from netcontrol.integrations.vsphere.availability import INVENTORY_HOST_KEY as VSPHERE_INVENTORY_HOST_KEY
from netcontrol.integrations.vsphere.client import (
    VsphereApiError,
    VsphereClient,
    validate_base_url as validate_vsphere_base_url,
)
from netcontrol.integrations.vsphere.collector import check_access as check_vsphere_access, collect_vsphere
from netcontrol.integrations.vsphere.perf import collect_performance as collect_vsphere_performance
from netcontrol.integrations.vsphere.records import match_inventory_host as match_vsphere_inventory_host
from netcontrol.integrations.vsphere.sample import (
    SAMPLE_USERNAME as SAMPLE_VSPHERE_USERNAME,
    VCENTER_URL as SAMPLE_VSPHERE_URL,
    build_sample_raw as build_vsphere_sample_raw,
)
from netcontrol.ipam_model import IPAM_SUBNET_KINDS
from netcontrol.object_scope import (
    ObjectScope,
    group_filter,
    refuse_scoped,
    request_scope,
    require_group,
    scoped,
)
from netcontrol.routes import background_jobs, bigip_backup, opnsense_reach, state
from netcontrol.routes.cloud_collectors import skipped_note
from netcontrol.routes.cloud_visibility import discovery_progress
from netcontrol.routes.failure_simulation import impact as failure_impact_report, resolve_picks, simulate_flow
from netcontrol.routes.opnsense_filterlog import attach_trace_evidence
from netcontrol.routes.past_paths import forget_clouds, parse_as_of, past_tracer
from netcontrol.routes.path_details import attach_path_details
from netcontrol.routes.shared import _audit, _corr_id, _session_user, admin_session, supervise_task
from netcontrol.routes.single_point_watch import (
    REASON_MAX as SINGLE_POINT_REASON_MAX,
    accept as accept_single_point,
    unaccept as unaccept_single_point,
)
from netcontrol.routes.single_points import (
    cancel as cancel_single_points,
    start as start_single_points,
    status as single_points_status,
    wake_schedule as wake_single_points_schedule,
)
from netcontrol.routes.topology_availability import metrics_lookback_seconds
from netcontrol.routes.topology_traffic import record_collection_traffic
from netcontrol.routes.virtual_topology import (
    attach_machines as attach_virtual_machines,
    resolve_ends as resolve_virtual_ends,
)
from netcontrol.secret_fields import compared_tls_verify, refuse_secret_reuse, url_origin
from netcontrol.telemetry import configure_logging, redact_value

router = APIRouter()
LOGGER = configure_logging("plexus.meraki")

_JOB_KIND = "meraki-topology-build"
# The user a scheduled collection is built and audited as.
SCHEDULER_USER = "scheduler"
# Snapshots are multi-megabyte JSON blobs; keep a short history per org.
_SNAPSHOTS_KEPT_PER_ORG = 10
SAMPLE_ORG_NAME = "Sample Organization (demo data)"
SAMPLE_CATO_NAME = "Sample Cato Account (demo data)"
SAMPLE_FMC_NAME = "Sample Cisco FMC (demo data)"
# The demo FMC's name before the provider became "fmc": an existing demo
# entry under it is still flagged as demo data (and renamed when rebuilt).
SAMPLE_FMC_LEGACY_NAME = "Sample AnyConnect FMC (demo data)"
SAMPLE_PANORAMA_NAME = "Sample Palo Alto Panorama (demo data)"
SAMPLE_APPGATE_NAME = "Sample Appgate SDP (demo data)"
SAMPLE_OPNSENSE_NAME = "Sample OPNsense firewall (demo data)"
SAMPLE_VSPHERE_NAME = "Sample VMware vCenter (demo data)"
SAMPLE_BIGIP_NAME = "Sample F5 BIG-IP (demo data)"
SAMPLE_SDWAN_NAME = "Sample Cisco Catalyst SD-WAN (demo data)"
SAMPLE_ACI_NAME = "Sample Cisco ACI (demo data)"
SAMPLE_AWS_NAME = "Sample AWS Account (demo data)"
SAMPLE_AZURE_NAME = "Sample Azure Subscription (demo data)"
SAMPLE_GCP_NAME = "Sample GCP Project (demo data)"
# Marks the demo AWS, Azure and GCP accounts, which scheduled discovery leaves alone.
SAMPLE_AWS_AUTH_TYPE = "sample"
# The demo manager addresses are never contacted. They are private on purpose:
# they belong to the invented internal addressing of the demo data set (the
# FMC is a VM in the sample AWS VPC, ``aws/sample.py``, at this address; the
# Panorama and Appgate samples and their tests use the same addresses).
# The demo FMC address.
SAMPLE_FMC_URL = "https://10.210.2.25"
# The demo Panorama address.
SAMPLE_PANORAMA_URL = "https://10.210.2.30"
# The demo Appgate Controller's admin address (its own interface).
SAMPLE_APPGATE_URL = "https://10.160.1.10:8443"

PROVIDER_MERAKI = "meraki"
PROVIDER_CATO = "cato"
# A Cisco FMC and the FTDs it manages.
PROVIDER_FMC = "fmc"
# A Palo Alto Panorama and the firewalls it manages.
PROVIDER_PANORAMA = "panorama"
# An Appgate SDP collective: its Controllers, Gateways and connected users.
PROVIDER_APPGATE = "appgate"
# An OPNsense firewall: its interfaces, gateways, tunnels and firmware.
PROVIDER_OPNSENSE = "opnsense"
# A VMware vCenter or one ESXi host: its inventory, read and stored, not drawn.
PROVIDER_VSPHERE = vsphere_source.PROVIDER
PROVIDER_BIGIP = bigip_source.PROVIDER
PROVIDER_SDWAN = sdwan_source.PROVIDER
_CERTIFICATE_LOGINS = (PROVIDER_BIGIP, *FABRIC_PROVIDERS)
PROVIDERS = (
    PROVIDER_MERAKI,
    PROVIDER_CATO,
    PROVIDER_FMC,
    PROVIDER_PANORAMA,
    PROVIDER_APPGATE,
    PROVIDER_OPNSENSE,
    PROVIDER_VSPHERE,
    PROVIDER_BIGIP,
    *FABRIC_PROVIDERS,
)
PROVIDERS_TEXT = f"{', '.join(PROVIDERS[:-1])} or {PROVIDERS[-1]}"
SAMPLE_ORG_NAMES = (
    SAMPLE_ORG_NAME,
    SAMPLE_CATO_NAME,
    SAMPLE_FMC_NAME,
    SAMPLE_FMC_LEGACY_NAME,
    SAMPLE_PANORAMA_NAME,
    SAMPLE_APPGATE_NAME,
    SAMPLE_OPNSENSE_NAME,
    SAMPLE_VSPHERE_NAME,
    SAMPLE_BIGIP_NAME,
    SAMPLE_SDWAN_NAME,
    SAMPLE_ACI_NAME,
)
# Not organization providers: AWS, Azure and GCP accounts are Cloud Visibility accounts.
PROVIDER_AWS = "aws"
PROVIDER_AZURE = "azure"
PROVIDER_GCP = "gcp"

# (request, feature key) -> whether the caller has that feature.
_has_feature: Callable[[Request, str], Awaitable[bool]] | None = None
# Who may read configuration backups, and so find them in the HTML export.
_CONFIG_FEATURE = "config-backups"

# org_ref -> job_id of the build currently running for that organization.
_running_builds: dict[int, str] = {}

# snapshot_id -> {"snapshot": dict, "index": search index | None}. Only the
# latest snapshot of each organization is held: it is parsed once from its
# multi-megabyte JSON row and then reused by every topology build, node-detail
# click and search. Snapshots are immutable, so entries never go stale; they
# are dropped when a newer build replaces them.
_SNAPSHOT_CACHE: dict[int, dict[str, Any]] = {}

# AWS, Azure and GCP accounts belong to Cloud Visibility, not to ``meraki_orgs``.
# What the accounts of one cloud discovered is built into one snapshot for all
# of them and referenced by an ``org_ref`` (and cache key) no organization or
# stored snapshot can have.
AWS_ORG_REF = -1
AZURE_ORG_REF = -2
GCP_ORG_REF = -3
_AWS_ACCOUNT_FIELDS = (
    "id",
    "name",
    "account_identifier",
    "region_scope",
    "last_sync_at",
    "last_sync_status",
    "last_sync_message",
)


class _Cloud:
    """How the accounts of one cloud of Cloud Visibility reach the map."""

    def __init__(
        self, provider: str, org_ref: int, label: str, build, reachability, sample, sample_name: str, sample_scope: str
    ):
        self.provider = provider
        self.org_ref = org_ref
        self.label = label
        self.build = build
        self.reachability = reachability
        self.sample = sample
        self.sample_name = sample_name
        self.sample_scope = sample_scope


# Merged in this order, after every organization: their gateways and
# appliances are matched against what the other snapshots already put on the map.
CLOUDS = (
    _Cloud(
        PROVIDER_AWS,
        AWS_ORG_REF,
        "AWS",
        build_aws_snapshot,
        Reachability,
        build_aws_sample,
        SAMPLE_AWS_NAME,
        "us-east-1,us-west-2",
    ),
    _Cloud(
        PROVIDER_AZURE,
        AZURE_ORG_REF,
        "Azure",
        build_azure_snapshot,
        AzureReachability,
        build_azure_sample,
        SAMPLE_AZURE_NAME,
        "",
    ),
    _Cloud(
        PROVIDER_GCP,
        GCP_ORG_REF,
        "GCP",
        build_gcp_snapshot,
        GcpReachability,
        build_gcp_sample,
        SAMPLE_GCP_NAME,
        "",
    ),
)
_CLOUD_BY_PROVIDER = {cloud.provider: cloud for cloud in CLOUDS}
_CLOUD_ORG_REFS = {cloud.org_ref for cloud in CLOUDS}


async def _discovered_accounts(cloud: _Cloud) -> list[dict[str, Any]]:
    """The enabled accounts of ``cloud`` that discovery has found resources in."""
    return [
        {key: account.get(key) for key in (*_AWS_ACCOUNT_FIELDS, "resource_count", "connection_count")}
        for account in await db.list_cloud_accounts(provider=cloud.provider, enabled_only=True)
        if account.get("resource_count")
    ]


async def _cloud_rows(cloud: _Cloud, wanted: set[Any]) -> tuple[list[dict], list[dict]]:
    """The discovered resources and connections of the accounts in ``wanted``."""
    resources = [r for r in await db.get_cloud_resources(provider=cloud.provider) if r.get("account_id") in wanted]
    connections = [c for c in await db.get_cloud_connections(provider=cloud.provider) if c.get("account_id") in wanted]
    return resources, connections


async def _cloud_entry(cloud: _Cloud) -> dict[str, Any] | None:
    """The snapshot of every enabled account of ``cloud`` that has been
    discovered, rebuilt when a discovery, or the set of accounts, changes."""
    accounts = await _discovered_accounts(cloud)
    if not accounts:
        return None
    signature = tuple(tuple(account.values()) for account in accounts)
    entry = _SNAPSHOT_CACHE.get(cloud.org_ref)
    if entry is None or entry.get("signature") != signature:
        resources, connections = await _cloud_rows(cloud, {account["id"] for account in accounts})
        inventory = await load_inventory_index()
        # Layout of a large account is CPU-bound; keep it off the event loop.
        snapshot = await asyncio.to_thread(cloud.build, accounts, resources, connections, inventory)
        entry = _SNAPSHOT_CACHE[cloud.org_ref] = {
            "snapshot": snapshot,
            "index": None,
            "signature": signature,
            # Routes and filtering rules, for the Path Mode check.
            "reachability": cloud.reachability(resources, connections),
        }
    return entry


async def _current_access(org_ref: int, snapshot: dict) -> bool:
    """An APIC account change can narrow visibility, including for cached maps."""
    if snapshot.get("provider") != PROVIDER_ACI:
        return True
    org = await db.get_meraki_org(org_ref)
    revision = (snapshot.get("collection") or {}).get("access_revision", 0)
    return org is not None and revision == org["options"].get("_access_revision", 0)


async def read_snapshot(snapshot_id: int) -> dict[str, Any] | None:
    """A stored snapshot, parsed. One stored under a provider key of an
    earlier release is served under the current key (it is the same format)."""
    row = await db.get_meraki_snapshot(snapshot_id)
    if not row:
        return None
    snapshot = row["snapshot"]
    if not await _current_access(row["org_ref"], snapshot):
        return None
    legacy = LEGACY_PROVIDERS.get(str(snapshot.get("provider") or ""))
    if legacy:
        snapshot["provider"] = legacy
    return snapshot


async def _latest_entries() -> list[tuple[int, dict[str, Any]]]:
    latest = await db.get_latest_meraki_snapshot_ids()
    wanted = {snapshot_id for _org_ref, snapshot_id in latest} | _CLOUD_ORG_REFS
    for stale in set(_SNAPSHOT_CACHE) - wanted:
        _SNAPSHOT_CACHE.pop(stale, None)
    entries: list[tuple[int, dict[str, Any]]] = []
    for org_ref, snapshot_id in latest:
        entry = _SNAPSHOT_CACHE.get(snapshot_id)
        if entry is None:
            snapshot = await read_snapshot(snapshot_id)
            if snapshot is None:
                continue
            entry = _SNAPSHOT_CACHE[snapshot_id] = {"snapshot": snapshot, "index": None}
        elif not await _current_access(org_ref, entry["snapshot"]):
            _SNAPSHOT_CACHE.pop(snapshot_id, None)
            continue
        entries.append((org_ref, entry))
    # The clouds go last: their VPN peers and appliances are matched against
    # what the other snapshots already put on the map. Best-effort, like the
    # merge itself: a problem with cloud data must not hide the rest.
    for cloud in CLOUDS:
        try:
            found = await _cloud_entry(cloud)
        except Exception as exc:  # noqa: BLE001
            found = None
            LOGGER.warning("%s: topology snapshot skipped: %s", cloud.provider, type(exc).__name__, exc_info=True)
        if found is None:
            _SNAPSHOT_CACHE.pop(cloud.org_ref, None)
        else:
            entries.append((cloud.org_ref, found))
    return entries


async def latest_snapshot_of(org_ref: int) -> tuple[dict, dict] | None:
    """``(metadata, snapshot)`` of the newest collection of one source, or
    ``None`` when it has none. Reuses the parsed snapshot when cached."""
    rows = await db.list_meraki_snapshots(org_ref, 1)
    if not rows:
        return None
    meta = rows[0]
    entry = _SNAPSHOT_CACHE.get(meta["id"])
    if entry is not None:
        return (meta, entry["snapshot"]) if await _current_access(org_ref, entry["snapshot"]) else None
    snapshot = await read_snapshot(meta["id"])
    return (meta, snapshot) if snapshot is not None else None


async def switch_port_verdicts(host_id: int, critical: interface_rules.CriticalSet) -> dict[str, port_links.Verdict]:
    """Whether each port of the Meraki switch an inventory host is counts
    when it is down, by port id: the ports of the last collection. Empty for
    a host that is no Meraki switch."""
    host = await db.get_host(host_id)
    index = await port_links.load()
    device = index.host_device.get(host_id) or port_links.meraki_device_of(host or {})
    latest = await latest_snapshot_of(device[0]) if device else None
    if device is None or latest is None:
        return {}
    org_ref, serial = device
    node = next((n for n in latest[1].get("nodes") or [] if str(n.get("id") or "").upper() == f"D:{serial}"), None)
    table = switch_diagnostics.parse_ports(node)
    return {port: index.device_verdict(org_ref, serial, port, critical) for port in (table or {}).get("ports") or {}}


async def latest_snapshots() -> list[tuple[int, dict]]:
    """``(org_ref, snapshot)`` for the newest snapshot of every organization."""
    return [(org_ref, entry["snapshot"]) for org_ref, entry in await _latest_entries()]


async def cloud_engines() -> tuple[list[tuple[str, Any]], set[str]]:
    """``(provider, reachability engine)`` of every cloud with a discovered
    account, and the providers whose data could not be read."""
    engines: list[tuple[str, Any]] = []
    failed: set[str] = set()
    for cloud in CLOUDS:
        try:
            entry = await _cloud_entry(cloud)
        except Exception as exc:  # noqa: BLE001 - reported as a provider not read
            LOGGER.warning("%s: reachability not built: %s", cloud.provider, type(exc).__name__)
            failed.add(cloud.provider)
            continue
        if entry is not None:
            engines.append((cloud.provider, entry["reachability"]))
    return engines, failed


async def _subnets_of(entry: dict[str, Any]) -> list[dict[str, Any]]:
    """The subnet index of a cached snapshot, built once per snapshot."""
    if entry.get("subnets") is None:
        entry["subnets"] = await asyncio.to_thread(subnet_index, entry["snapshot"])
    return entry["subnets"]


def _vpn_nat_row(row: dict[str, Any]) -> dict[str, Any] | None:
    """The translated range of a VLAN advertised into the VPN under VPN
    subnet translation (its ``vpn_nat_subnet``), as an IPAM row of the same
    site: the address space the VPN carries for it. ``None`` for any other
    row. ``nat_of`` is the VLAN's own range, which stays local."""
    translated = str(row.get("vpn_nat_subnet") or "")
    if row.get("kind") != "vlan" or not translated or row.get("in_vpn") is not True:
        return None
    return {
        **{k: v for k, v in row.items() if k != "vpn_nat_subnet"},
        "cidr": translated,
        "kind": "vpn_nat",
        "name": f"VPN NAT of {row.get('name') or 'VLAN'} ({row.get('cidr')})",
        "in_vpn": True,
        "nat_of": row.get("cidr"),
    }


async def ipam_subnets() -> list[dict[str, Any]]:
    """The subnets of the latest snapshot of every organization and account,
    for the IPAM overview: the ``subnet_index`` rows of the
    ``IPAM_SUBNET_KINDS``, with their organization and provider, and for a
    VLAN advertised into the VPN under VPN subnet translation a ``vpn_nat``
    row of its translated range (address space in use, held by the site).

    The other kinds only refer to addresses and are left out: a static
    route and the subnets behind a VPN peer are routes to someone else's
    space, a local network that is only advertised into a VPN has no VLAN
    or interface behind it, and a remote user or a cloud host is one
    address. They stay in the index for Path Mode and the search. AWS,
    Azure and GCP are left out too: their networks and subnets reach IPAM
    as Cloud Visibility resources already."""
    rows: list[dict[str, Any]] = []
    for org_ref, entry in await _latest_entries():
        if org_ref in _CLOUD_ORG_REFS:
            continue
        snapshot = entry["snapshot"]
        org = snapshot.get("org") or {}
        provider = str(snapshot.get("provider") or PROVIDER_MERAKI)
        org_name = str(org.get("name") or "")
        for subnet in await _subnets_of(entry):
            # A Cato range the site's configuration does not list is a
            # network the site only presents (``configured`` False).
            if subnet.get("kind") not in IPAM_SUBNET_KINDS or not subnet.get("configured", True):
                continue
            row = {"org_ref": org_ref, "org_name": org_name, "provider": provider, **subnet}
            rows.append(row)
            translated = _vpn_nat_row(row)
            if translated is not None:
                rows.append(translated)
    return rows


def _topology_changed() -> None:
    """Meraki data feeding the merged graph changed; drop the graph cache."""
    from netcontrol.routes.topology import invalidate_topology_cache

    invalidate_topology_cache()


async def _software_changed() -> None:
    """A collection was stored: bring the software version tracker up to
    date with it. Best-effort; the snapshot is already saved."""
    from netcontrol.routes.software import refresh_after_collection

    await refresh_after_collection()


def _floor_plans_changed(org: dict) -> None:
    """A Meraki collection was stored: the AP planner imports again the
    networks of the source set to auto-sync (``ap_planner.start_auto_sync``,
    a supervised task started here; never raises, never waits)."""
    try:
        from netcontrol.ap_planner import start_auto_sync

        start_auto_sync(org)
    except Exception as exc:  # noqa: BLE001 - the collection never depends on the AP planner
        LOGGER.warning("AP planner auto-sync not started: %s", type(exc).__name__)


async def _availability_changed(provider: str, org_ref: int, snapshot: dict, snapshot_ref: str) -> None:
    """A collection was stored: record the availability of what it reports
    (``netcontrol.routes.topology_availability``). Best-effort; never raises."""
    from netcontrol.routes.topology_availability import record_snapshot_states

    await record_snapshot_states(provider, org_ref, snapshot, snapshot_ref=snapshot_ref)
    # The DHCP pools the snapshot carries (a Meraki collection's appliances).
    from netcontrol.dhcp_pools import record_snapshot_pools

    await record_snapshot_pools(provider, org_ref, snapshot)
    if provider == PROVIDER_MERAKI:
        # MR access points: clients and channel use (netcontrol/wireless_health.py).
        from netcontrol.wireless_health import record_meraki_snapshot

        await record_meraki_snapshot(org_ref, snapshot)
    if provider in (PROVIDER_CATO, *_CLOUD_BY_PROVIDER):
        await _egress_check_changed(f"{provider} collection")
    if provider in (PROVIDER_CATO, PROVIDER_AZURE):
        await _shared_host_check_changed(f"{provider} collection")


async def _egress_check_changed(trigger: str) -> None:
    """A Cato or cloud collection was stored: run the Cato egress vs cloud
    allow-list check (``netcontrol.routes.cato_egress_check``). Best-effort;
    never raises."""
    from netcontrol.routes.cato_egress_check import run_egress_check

    await run_egress_check(trigger)


async def _shared_host_check_changed(trigger: str) -> None:
    """A Cato collection or Azure discovery was stored: run the Cato shared
    hosts vs Azure check (``netcontrol.routes.cato_shared_host_check``).
    Best-effort; never raises."""
    from netcontrol.routes.cato_shared_host_check import run_shared_host_check

    await run_shared_host_check(trigger)


async def cloud_availability_changed(provider: str) -> None:
    """A discovery of an AWS, Azure or GCP account was stored: rebuild that
    cloud's snapshot and record the availability of what it reports.
    Best-effort; never raises."""
    cloud = _CLOUD_BY_PROVIDER.get(str(provider or "").lower())
    if cloud is None:
        return
    try:
        entry = await _cloud_entry(cloud)
    except Exception as exc:  # noqa: BLE001 - the discovery is already stored
        LOGGER.warning("%s: availability not recorded: %s", cloud.provider, type(exc).__name__)
        return
    if entry is not None:
        snapshot = entry["snapshot"]
        ref = f"discovery:{snapshot.get('generated_at') or ''}"
        await _availability_changed(cloud.provider, cloud.org_ref, snapshot, ref)


def init_meraki_topology(has_feature):
    global _has_feature
    _has_feature = has_feature


class MerakiOrgCreate(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    # "meraki" (organization), "cato" (account), "fmc" (FMC; the legacy
    # "anyconnect" is accepted and stored as "fmc"), "panorama" (Palo Alto
    # Panorama), "appgate" (Appgate SDP collective) or "opnsense" (OPNsense
    # firewall; its api_key is "<API key>:<API secret>") or "vsphere" (a
    # vCenter or one ESXi host; its api_key is the password). Fixed once created.
    provider: str = Field(default=PROVIDER_MERAKI, max_length=20)
    org_id: str = Field(default="", max_length=64)
    base_url: str = Field(default="", max_length=200)
    api_key: str = Field(default="", max_length=400)
    options: dict = Field(default_factory=dict)
    # Collected by the scheduler; its own interval (0: the global one).
    auto_collect: bool = True
    collect_interval_seconds: int = Field(default=0, ge=0)
    # Seconds between its status-only reads (netcontrol.routes.source_status);
    # None: the global source_status_interval_seconds, 0: none.
    status_interval_seconds: int | None = Field(default=None, ge=0)


class SourceScheduleUpdate(BaseModel):
    enabled: bool | None = None
    interval_seconds: int | None = None


class SinglePointScheduleUpdate(BaseModel):
    """A change of the schedule of the single point of failure check (auth
    setting ``single_point_schedule``). A value out of its bounds is a 422."""

    enabled: bool | None = None
    interval_hours: int | None = Field(
        default=None, ge=state.SINGLE_POINT_SCHEDULE_MIN_HOURS, le=state.SINGLE_POINT_SCHEDULE_MAX_HOURS
    )


class SinglePointAccept(BaseModel):
    """A single point of failure accepted as known: the ``kind`` and ``id``
    of its row in the list, and why."""

    kind: Literal["device", "link", "circuit"]
    id: int | str
    reason: str = Field(min_length=1, max_length=SINGLE_POINT_REASON_MAX)

    @field_validator("reason")
    @classmethod
    def _given(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("a reason is required")
        return " ".join(value.split())


class SummarizeRequest(BaseModel):
    # One IP address or network per entry, split on newlines, commas, semicolons or spaces.
    addresses: str = Field(min_length=1, max_length=200000)
    # Roll every address up to this prefix length first (none: exact).
    prefix: int | None = None
    # Merge neighbours until at most this many routes of each IP version are left.
    max_routes: int | None = None
    # The sweep's source filters: which collected networks each route is checked against.
    sources: str | None = Field(default=None, max_length=2000)
    providers: str | None = Field(default=None, max_length=200)
    kinds: str | None = Field(default=None, max_length=200)
    vlans: str | None = Field(default=None, max_length=1000)
    name: str | None = Field(default=None, max_length=1000)
    exclude: str | None = Field(default=None, max_length=1000)
    sites: str | None = Field(default=None, max_length=1000)
    within: str | None = Field(default=None, max_length=2000)
    overlaps: str | None = Field(default=None, max_length=2000)
    in_vpn: str | None = Field(default=None, max_length=8)


class MerakiOrgUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    org_id: str | None = Field(default=None, max_length=64)
    base_url: str | None = Field(default=None, max_length=200)
    # Write-only: an empty/omitted key means "keep the stored one".
    api_key: str | None = Field(default=None, max_length=400)
    options: dict | None = None
    auto_collect: bool | None = None
    collect_interval_seconds: int | None = Field(default=None, ge=0)
    # Sent as null: back to the global status interval; left out: unchanged.
    status_interval_seconds: int | None = Field(default=None, ge=0)


def _provider_of(org: dict) -> str:
    provider = provider_key(org.get("provider")) or PROVIDER_MERAKI
    return provider if provider in PROVIDERS else PROVIDER_MERAKI


def _clean_base_url(raw: str | None, provider: str = PROVIDER_MERAKI) -> str:
    if provider == PROVIDER_ACI:
        try:
            return validate_aci_url(raw or "")
        except ValueError:
            raise HTTPException(400, "Enter the APIC HTTPS address (host and optional port only)") from None
    if provider == PROVIDER_SDWAN:
        try:
            return validate_sdwan_url(raw or "")
        except ValueError:
            raise HTTPException(400, "Enter the Manager HTTPS address (host and optional port only)") from None
    if provider == PROVIDER_BIGIP:
        try:
            return validate_bigip_base_url(raw or "")
        except ValueError:
            raise HTTPException(
                status_code=400, detail="Enter the BIG-IP HTTPS management URL (host and port only)"
            ) from None
    if provider == PROVIDER_VSPHERE:
        try:
            return validate_vsphere_base_url(raw or "")
        except ValueError:
            raise HTTPException(
                status_code=400,
                detail=(
                    "vSphere address must be an https URL of the vCenter or ESXi host only "
                    "(for example https://vcenter.example.com)"
                ),
            ) from None
    if provider == PROVIDER_OPNSENSE:
        try:
            return validate_opnsense_base_url(raw or "")
        except ValueError:
            raise HTTPException(
                status_code=400,
                detail=(
                    "OPNsense address must be an https URL of the firewall's web GUI, host and port only "
                    "(for example https://fw1.example.com or https://192.0.2.1:8443)"
                ),
            ) from None
    if provider == PROVIDER_APPGATE:
        try:
            return validate_appgate_base_url(raw or "")
        except ValueError:
            raise HTTPException(
                status_code=400,
                detail=(
                    "Appgate address must be an https URL of a Controller's admin interface "
                    "(for example https://appgate.example.com:8443)"
                ),
            ) from None
    if provider == PROVIDER_PANORAMA:
        try:
            return validate_panorama_base_url(raw or "")
        except ValueError:
            raise HTTPException(
                status_code=400,
                detail=(
                    "Panorama address must be an https URL of the Panorama host only "
                    "(for example https://panorama.example.com)"
                ),
            ) from None
    if provider == PROVIDER_FMC:
        try:
            return validate_fmc_base_url(raw or "")
        except ValueError:
            raise HTTPException(
                status_code=400,
                detail="FMC address must be an https URL of the FMC host only (for example https://fmc.example.com)",
            ) from None
    if provider == PROVIDER_CATO:
        try:
            return validate_cato_base_url(raw or CATO_BASE_URL)
        except ValueError:
            raise HTTPException(
                status_code=400,
                detail=f"API URL must be an https Cato API URL (for example {CATO_BASE_URL})",
            ) from None
    try:
        return validate_base_url(raw or DEFAULT_BASE_URL)
    except ValueError:
        raise HTTPException(
            status_code=400,
            detail="API base URL must be an https Meraki Dashboard API URL (for example https://api.meraki.com/api/v1)",
        ) from None


async def _checked_base_url(raw: str | None, provider: str) -> str:
    """``_clean_base_url``, then the outbound address guard, so an address
    the clients would refuse is a 400 at save time (``guard_api_host``)."""
    base_url = _clean_base_url(raw, provider)
    await guard_api_host(base_url, "Source", lambda message: HTTPException(status_code=400, detail=message))
    return base_url


def _options_for(provider: str, raw: object) -> dict[str, Any]:
    if provider in FABRIC_PROVIDERS:
        return fabric_source.sanitize_options(raw)
    if provider == PROVIDER_BIGIP:
        return bigip_source.sanitize_options(raw)
    if provider == PROVIDER_CATO:
        return sanitize_cato_options(raw)
    if provider == PROVIDER_FMC:
        return sanitize_fmc_options(raw)
    if provider == PROVIDER_PANORAMA:
        return sanitize_panorama_options(raw)
    if provider == PROVIDER_APPGATE:
        return sanitize_appgate_options(raw)
    if provider == PROVIDER_OPNSENSE:
        return sanitize_opnsense_options(raw)
    if provider == PROVIDER_VSPHERE:
        return vsphere_source.sanitize_options(raw)
    return sanitize_options(raw)


VSPHERE_INSTANCE_ID_INVALID = (
    "vCenter instance ID: leave it empty (Plexus fills it in when the vCenter first answers) "
    "or give the instance UUID of the vCenter"
)


def _vsphere_instance_id(raw: str) -> str:
    """The ``org_id`` of a vSphere entry: empty, or the instance ID the
    entry is pinned to. Anything else is a 400."""
    text = raw.strip().lower()
    if text and not vsphere_source.pinned_instance_uuid(text):
        raise HTTPException(status_code=400, detail=VSPHERE_INSTANCE_ID_INVALID)
    return text


def _check_secret(provider: str, secret: str) -> None:
    """Refuse a secret the provider cannot use: an OPNsense entry's must be
    ``<API key>:<API secret>`` with both halves set."""
    if provider == PROVIDER_BIGIP and not secret.strip():
        raise HTTPException(status_code=400, detail=bigip_source.NO_PASSWORD)
    if provider == PROVIDER_SDWAN and not secret.strip():
        raise HTTPException(400, "Enter the Manager password")
    if provider == PROVIDER_ACI and not secret.strip():
        raise HTTPException(400, "Enter the APIC password")
    if provider == PROVIDER_OPNSENSE:
        try:
            split_opnsense_credentials(secret)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from None


CATO_USER_RANGE_INVALID = "Default remote user range: enter IPv4 networks such as 10.41.0.0/16, separated by commas"


def _check_options(provider: str, options: Any) -> None:
    """Refuse an option the provider cannot use: a Cato default remote user
    range whose text names no IPv4 network (``sanitize_options`` would
    store it empty, which means Cato's default range), or a vSphere CA
    certificate that is not one (it would be stored empty, which means the
    system trust store)."""
    if provider in _CERTIFICATE_LOGINS:
        try:
            cleaned = _options_for(provider, options)
        except ValueError:
            raise HTTPException(status_code=400, detail=CA_PEM_INVALID) from None
        if provider == PROVIDER_SDWAN and not 1 <= len(cleaned["username"]) <= 120:
            raise HTTPException(400, "Enter the Manager user name (up to 120 characters)")
        if provider == PROVIDER_ACI and not 1 <= len(cleaned["username"]) <= 120:
            raise HTTPException(400, "Enter the APIC user name (up to 120 characters)")
        if not cleaned["username"]:
            raise HTTPException(status_code=400, detail=bigip_source.NO_USERNAME)
        return
    if provider == PROVIDER_VSPHERE:
        try:
            vsphere_source.check_options(options)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from None
        return
    if provider != PROVIDER_CATO or not isinstance(options, dict):
        return
    text = str(options.get("default_user_range") or "").strip()
    if text and not cato_user_ranges(text):
        raise HTTPException(status_code=400, detail=CATO_USER_RANGE_INVALID)


def _source_destination(provider: str, base_url: Any, options: Any) -> dict[str, Any]:
    """Where a source's stored key is sent: the address (scheme, host, port)
    and whether the certificate is verified; for password sources also the CA
    certificate that decides which server is trusted with it."""
    default = {PROVIDER_MERAKI: DEFAULT_BASE_URL, PROVIDER_CATO: CATO_BASE_URL}.get(provider, "")
    cleaned = _options_for(provider, options)
    destination = {
        "address": url_origin(base_url or default),
        "verify_tls": bool(cleaned.get("verify_tls", True)),
    }
    if provider == PROVIDER_VSPHERE or provider in _CERTIFICATE_LOGINS:
        destination["CA certificate"] = str(cleaned.get("ca_pem") or "")
    return destination


def _refuse_key_reuse(current: dict, provider: str, updates: dict[str, Any]) -> None:
    """400 when an update moves the stored key to another address or turns
    certificate checks off without sending the key again
    (``secret_fields.refuse_secret_reuse``)."""
    old = _source_destination(provider, current.get("base_url"), current.get("options"))
    new = _source_destination(
        provider, updates.get("base_url", current.get("base_url")), updates.get("options", current.get("options"))
    )
    new["verify_tls"] = compared_tls_verify(old["verify_tls"], new["verify_tls"])
    # What the person typed as the entry's secret.
    secret = "password" if provider == PROVIDER_VSPHERE or provider in _CERTIFICATE_LOGINS else "API key"
    try:
        refuse_secret_reuse(
            old,
            new,
            ("address", "verify_tls", "CA certificate"),
            stored=[secret] if current.get("has_api_key") else [],
            resent=[secret] if "api_key" in updates else [],
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None


def _serialize_org(org: dict) -> dict:
    item = dict(org)
    item["provider"] = _provider_of(org)
    item["options"] = _options_for(item["provider"], item.get("options"))
    item["building"] = org["id"] in _running_builds
    item.update(_schedule_fields(org))
    return item


# ── Scheduled collection ─────────────────────────────────────────────────────


def _is_demo(org: dict) -> bool:
    """A demo entry: bundled sample data, never collected from an API."""
    return org["name"] in SAMPLE_ORG_NAMES and not org.get("has_api_key")


def _clean_collect_interval(seconds: int) -> int:
    """A source's own interval: 0 (use the global one) or clamped to the
    bounds of the global schedule."""
    if seconds <= 0:
        return 0
    return state.clamp_interval(
        seconds,
        state.SOURCE_COLLECTION_SYNC_MIN_INTERVAL,
        state.SOURCE_COLLECTION_SYNC_MAX_INTERVAL,
        state.SOURCE_COLLECTION_SYNC_DEFAULTS["interval_seconds"],
    )


def _clean_status_interval(seconds: int) -> int:
    """A source's own status read interval: 0 (no status reads) or clamped
    to the monitoring bounds (``state.clean_source_status_interval``)."""
    return state.clean_source_status_interval(seconds)


def collection_interval(org: dict) -> int:
    """Seconds between scheduled collections of a source: its own interval,
    or the global one when it has none."""
    own = int(org.get("collect_interval_seconds") or 0)
    if own > 0:
        return _clean_collect_interval(own)
    return int(state.SOURCE_COLLECTION_SYNC_CONFIG.get("interval_seconds") or 3600)


def _parse_stamp(stamp: object) -> datetime | None:
    text = _utc_iso(stamp)
    if not text:
        return None
    try:
        return datetime.fromisoformat(text)
    except ValueError:
        return None


def next_collection_at(org: dict, now: datetime | None = None) -> datetime | None:
    """When the scheduler collects a source next, or ``None`` when it never
    will: scheduling is off, the source opted out, has no API key or is a
    demo entry. A source never collected is due now. The clock runs from the
    last collection, manual or scheduled, successful or failed."""
    if not state.SOURCE_COLLECTION_SYNC_CONFIG.get("enabled"):
        return None
    if not org.get("has_api_key") or not org.get("auto_collect", True) or _is_demo(org):
        return None
    last = _parse_stamp(org.get("last_build_at"))
    if last is None:
        return now or datetime.now(UTC)
    return last + timedelta(seconds=collection_interval(org))


def _iso_or_none(moment: datetime | None) -> str | None:
    return moment.isoformat() if moment else None


def _schedule_fields(org: dict) -> dict[str, Any]:
    """The scheduled-collection settings of a source, as the API hands them out."""
    return {
        "auto_collect": bool(org.get("auto_collect", True)),
        "collect_interval_seconds": int(org.get("collect_interval_seconds") or 0),
        "next_collection_at": _iso_or_none(next_collection_at(org)),
    }


def collection_due(org: dict, now: datetime | None = None) -> bool:
    """Whether a scheduler pass at ``now`` collects the source."""
    if org["id"] in _running_builds:
        return False
    now = now or datetime.now(UTC)
    due_at = next_collection_at(org, now)
    return due_at is not None and due_at <= now


def _start_build_job(org: dict) -> str:
    """Register a running collection job of a source and return its id; the
    caller runs ``_run_build`` with it. No await: check ``_running_builds``
    right before calling it and the check-then-set is atomic under asyncio."""
    job = background_jobs.create_job(_JOB_KIND, {"phase": "starting", "org_ref": org["id"], "org_name": org["name"]})
    _running_builds[org["id"]] = job["job_id"]
    return str(job["job_id"])


def _release_build(org_ref: int, job_id: str) -> None:
    """Let the source be collected again, unless a later job already holds it."""
    if _running_builds.get(org_ref) == job_id:
        _running_builds.pop(org_ref, None)


async def collect_source_now(org: dict, user: str) -> str | None:
    """Collect one source now, through the path the schedule and "Collect
    now" use (snapshot stored, the provider's after-collection steps,
    availability tracking, software refresh), and wait for it. Returns the
    job's final status (``completed``, ``partial``, ``failed``), or ``None``
    without starting anything when a collection of the source is already
    running."""
    # Check-then-set with no await in between: atomic under asyncio.
    if org["id"] in _running_builds:
        return None
    job_id = _start_build_job(org)
    # Held from the start: a finished record is dropped after its TTL, which
    # may pass while ``_run_build`` is still writing its audit entry.
    job = background_jobs.get_job(job_id) or {}
    await _run_build(job_id, org, user)
    return str(job.get("status") or "")


async def run_scheduled_collections(now: datetime | None = None) -> dict[str, int]:
    """One scheduler pass: collect every source that is due, one after the
    other, so a pass never puts the API load of several sources on at once.
    A failing source is counted and the pass goes on.

    ``now`` fixes the clock the sources are judged by (tests); by default
    each source is judged at the moment its turn comes."""
    counts = {"sources": 0, "due": 0, "started": 0, "skipped": 0, "errors": 0}
    orgs = await db.list_meraki_orgs()
    counts["sources"] = len(orgs)
    due = [org for org in orgs if collection_due(org, now)]
    counts["due"] = len(due)
    counts["skipped"] = len(orgs) - len(due)
    for listed in due:
        try:
            # Re-read: an earlier collection of this pass may have taken a
            # while, and the source may have been changed, collected by hand
            # or deleted since.
            org = await db.get_meraki_org(listed["id"])
            if not org or not collection_due(org, now):
                counts["skipped"] += 1
                continue
            job_id = _start_build_job(org)
            counts["started"] += 1
            await _run_build(job_id, org, SCHEDULER_USER)
            if (background_jobs.get_job(job_id) or {}).get("status") == "failed":
                counts["errors"] += 1
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - one source must not stop the pass
            counts["errors"] += 1
            LOGGER.warning("Scheduled collection of source %s failed: %s", listed["name"], type(exc).__name__)
    return counts


async def _get_org_or_404(org_ref: int) -> dict:
    org = await db.get_meraki_org(org_ref)
    if not org:
        raise HTTPException(status_code=404, detail="Source not found")
    return org


def _cato_error_message(exc: CatoApiError) -> str:
    if exc.status_code in (401, 403):
        return f"Cato rejected the API key (HTTP {exc.status_code})"
    if exc.graphql:
        # ``detail`` is the message the Cato API answered with.
        return f"Cato refused the request: {exc.detail}" if exc.detail else "Cato refused the request"
    if exc.status_code is None:
        return "Could not reach the Cato API"
    return f"Cato API error (HTTP {exc.status_code})"


def _fmc_error_message(exc: FmcApiError) -> str:
    # ``detail`` is the description the FMC answered with.
    detail = f": {exc.detail}" if exc.detail else ""
    if exc.status_code in (401, 403):
        return f"The FMC rejected the credentials (HTTP {exc.status_code}){detail}"
    if exc.status_code is None:
        # Transport failures and client-side checks (unknown domain).
        return f"{exc}{detail}"
    return f"FMC API error (HTTP {exc.status_code}){detail}"


def _panorama_error_message(exc: PanoramaApiError) -> str:
    # ``detail`` is the message Panorama answered with.
    detail = f": {exc.detail}" if exc.detail else ""
    if exc.status_code in (401, 403):
        return f"Panorama rejected the credentials (HTTP {exc.status_code}){detail}"
    if exc.status_code is None and exc.code:
        return f"Panorama refused the request (error {exc.code}){detail}"
    if exc.status_code is None:
        # Transport failures and client-side checks (unknown device group).
        return f"{exc}{detail}"
    return f"Panorama API error (HTTP {exc.status_code}){detail}"


def _appgate_error_message(exc: AppgateApiError) -> str:
    # ``detail`` is the message the Controller answered with.
    if exc.status_code in (401, 403):
        return f"Appgate rejected the login (HTTP {exc.status_code})"
    if exc.status_code == 406:
        return "Appgate refused the API version"
    if exc.status_code is None:
        # Transport failures and checks Plexus makes itself: an unsupported peer version, an admin
        # user that needs a second factor.
        return str(exc)
    return f"Appgate API error (HTTP {exc.status_code}): {exc.detail or exc}"


def _opnsense_error_message(exc: OpnsenseApiError) -> str:
    # ``detail`` is the message the firewall answered with.
    detail = f": {exc.detail}" if exc.detail else ""
    if exc.status_code == 401:
        return "OPNsense rejected the API key and secret (HTTP 401)"
    if exc.status_code == 403:
        return f"The OPNsense API user lacks the privilege for {exc.path or 'this call'} (HTTP 403){detail}"
    if exc.status_code is None:
        return str(exc)
    return f"OPNsense API error (HTTP {exc.status_code}){detail}"


def _vsphere_error_message(exc: VsphereApiError) -> str:
    # A refused password, an untrusted certificate and a missing right each
    # read differently (``vsphere.source.error_message``).
    return vsphere_source.error_message(exc)


def _api_error_message(exc: MerakiApiError) -> str:
    if exc.status_code == 401:
        return "Meraki rejected the API key (HTTP 401)"
    if exc.status_code in (403, 404):
        return f"The API key has no access to this organization (HTTP {exc.status_code})"
    if exc.status_code is None:
        return "Could not reach the Meraki Dashboard API"
    return f"Meraki Dashboard API error (HTTP {exc.status_code})"


# ── Organizations ────────────────────────────────────────────────────────────


@router.get("/api/sources")
@scoped("list")
async def list_meraki_orgs_api(request: Request):
    # Organizations and accounts are no inventory hosts: a scoped caller sees none.
    orgs = await db.list_meraki_orgs() if (await request_scope(request)).unrestricted else []
    return {
        "orgs": [_serialize_org(o) for o in orgs],
        "default_options": dict(DEFAULT_OPTIONS),
        "cato_default_options": dict(CATO_DEFAULT_OPTIONS),
        "fmc_default_options": dict(FMC_DEFAULT_OPTIONS),
        "panorama_default_options": dict(PANORAMA_DEFAULT_OPTIONS),
        "appgate_default_options": dict(APPGATE_DEFAULT_OPTIONS),
        "opnsense_default_options": dict(OPNSENSE_DEFAULT_OPTIONS),
        "vsphere_default_options": dict(vsphere_source.DEFAULT_OPTIONS),
        "bigip_default_options": dict(bigip_source.DEFAULT_OPTIONS),
        "cisco_sdwan_default_options": dict(sdwan_source.DEFAULT_OPTIONS),
        "cisco_aci_default_options": dict(fabric_source.DEFAULT_OPTIONS),
    }


@router.post("/api/sources", status_code=201, dependencies=[Depends(admin_session)])
@scoped("admin")
async def create_meraki_org_api(body: MerakiOrgCreate, request: Request):
    user = _session_user(request)
    provider = provider_key(body.provider) or PROVIDER_MERAKI
    if provider not in PROVIDERS:
        raise HTTPException(status_code=400, detail=f"Provider must be {PROVIDERS_TEXT}")
    _check_secret(provider, body.api_key)
    _check_options(provider, body.options)
    org_id = body.org_id.strip()
    if provider == PROVIDER_OPNSENSE:
        # One firewall: there is no organization to pick.
        org_id = org_id or "local"
    if provider == PROVIDER_VSPHERE:
        org_id = _vsphere_instance_id(org_id)
    if provider in FABRIC_PROVIDERS:
        org_id = ""
    org = await db.create_meraki_org(
        body.name.strip(),
        provider=provider,
        org_id=org_id,
        base_url=await _checked_base_url(body.base_url, provider),
        api_key=body.api_key if provider in _CERTIFICATE_LOGINS else body.api_key.strip(),
        options=_options_for(provider, body.options),
        auto_collect=body.auto_collect,
        collect_interval_seconds=_clean_collect_interval(body.collect_interval_seconds),
        created_by=user,
    )
    if not org:
        raise HTTPException(status_code=409, detail="An organization or account with this name already exists")
    if body.status_interval_seconds is not None:
        org = (
            await db.update_meraki_org(
                org["id"], status_interval_seconds=_clean_status_interval(body.status_interval_seconds)
            )
            or org
        )
    await _audit(
        "meraki_topology",
        "create_org",
        user=user,
        detail=f"{org['name']} ({provider})",
        correlation_id=_corr_id(request),
    )
    return {"ok": True, "org": _serialize_org(org)}


def _schedule_payload() -> dict[str, Any]:
    return {
        "config": dict(state.SOURCE_COLLECTION_SYNC_CONFIG),
        "min_interval_seconds": state.SOURCE_COLLECTION_SYNC_MIN_INTERVAL,
        "max_interval_seconds": state.SOURCE_COLLECTION_SYNC_MAX_INTERVAL,
    }


# Registered before ``/api/sources/{org_ref}``, which would otherwise match.
@router.get("/api/sources/schedule", dependencies=[Depends(admin_session)])
@scoped("admin")
async def get_source_schedule_api():
    """The schedule of source collection: on or off, and the default interval."""
    return _schedule_payload()


@router.put("/api/sources/schedule", dependencies=[Depends(admin_session)])
@scoped("admin")
async def update_source_schedule_api(body: SourceScheduleUpdate, request: Request):
    current = dict(state.SOURCE_COLLECTION_SYNC_CONFIG)
    if body.enabled is not None:
        current["enabled"] = body.enabled
    if body.interval_seconds is not None:
        current["interval_seconds"] = body.interval_seconds
    sanitized = state._sanitize_source_collection_sync_config(current)
    state.SOURCE_COLLECTION_SYNC_CONFIG = sanitized
    await db.set_auth_setting("source_collection_sync", sanitized)
    await _audit(
        "meraki_topology",
        "update_collection_schedule",
        user=_session_user(request),
        detail=f"enabled={sanitized['enabled']} interval={sanitized['interval_seconds']}s",
        correlation_id=_corr_id(request),
    )
    return _schedule_payload()


@router.put("/api/sources/{org_ref}", dependencies=[Depends(admin_session)])
@scoped("admin")
async def update_meraki_org_api(org_ref: int, body: MerakiOrgUpdate, request: Request):
    current = await _get_org_or_404(org_ref)
    provider = _provider_of(current)
    updates: dict[str, Any] = {}
    if body.name is not None:
        updates["name"] = body.name.strip()
    if body.org_id is not None:
        updates["org_id"] = body.org_id.strip()
    if body.base_url is not None:
        updates["base_url"] = await _checked_base_url(body.base_url, provider)
    if provider == PROVIDER_BIGIP:
        # Checking the address can yield to a scheduled build or another edit.
        current = await _get_org_or_404(org_ref)
        if org_ref in _running_builds or bigip_backup.source_lock(org_ref).locked():
            raise HTTPException(status_code=409, detail="Wait for the BIG-IP collection to finish before editing")
    if body.api_key and body.api_key.strip():
        _check_secret(provider, body.api_key)
        updates["api_key"] = body.api_key if provider in _CERTIFICATE_LOGINS else body.api_key.strip()
    if body.options is not None:
        options = body.options
        if provider in _CERTIFICATE_LOGINS:
            options = {**(current.get("options") or {}), **options}
        _check_options(provider, options)
        updates["options"] = _options_for(provider, options)
    _refuse_key_reuse(current, provider, updates)
    if provider in FABRIC_PROVIDERS:
        await _prepare_fabric_edit(current, updates)
    if provider == PROVIDER_VSPHERE:
        if "org_id" in updates:
            updates["org_id"] = _vsphere_instance_id(updates["org_id"])
        moved = "base_url" in updates and url_origin(updates["base_url"]) != url_origin(current.get("base_url"))
        if moved and updates.get("org_id", current.get("org_id")) == current.get("org_id"):
            # Another address is another server: the entry is pinned again
            # by the vCenter that answers there first.
            updates["org_id"] = ""
    if body.auto_collect is not None:
        updates["auto_collect"] = body.auto_collect
    if body.collect_interval_seconds is not None:
        updates["collect_interval_seconds"] = _clean_collect_interval(body.collect_interval_seconds)
    if "status_interval_seconds" in body.model_fields_set:
        # Negative: NULL, the global interval.
        own = body.status_interval_seconds
        updates["status_interval_seconds"] = -1 if own is None else _clean_status_interval(own)
    changing_access = provider == PROVIDER_ACI and "options" in updates
    async with db.aci_monitoring_lock({org_ref} if changing_access else set(), editing=True):
        try:
            org = await db.update_meraki_org(
                org_ref, expected=current if provider in _CERTIFICATE_LOGINS else None, **updates
            )
        except db.MerakiOrgChanged:
            raise HTTPException(
                status_code=409, detail="The source changed while you were saving. Reopen Edit and try again."
            ) from None
        if not org:
            raise HTTPException(status_code=409, detail="An organization or account with this name already exists")
        if changing_access:
            _topology_changed()
            if org["options"].get("_access_revision", 0) != current["options"].get("_access_revision", 0):
                await _values_source_deleted(org_ref, provider)
    await _audit(
        "meraki_topology",
        "update_org",
        user=_session_user(request),
        detail=f"org_ref={org_ref} fields={','.join(sorted(updates))}",
        correlation_id=_corr_id(request),
    )
    return {"ok": True, "org": _serialize_org(org)}


@router.delete("/api/sources/{org_ref}", dependencies=[Depends(admin_session)])
@scoped("admin")
async def delete_meraki_org_api(org_ref: int, request: Request):
    org = await _get_org_or_404(org_ref)
    if _provider_of(org) == PROVIDER_BIGIP and bigip_backup.source_lock(org_ref).locked():
        raise HTTPException(status_code=409, detail="Wait for the BIG-IP collection to finish before deleting")
    if org_ref in _running_builds:
        raise HTTPException(status_code=409, detail="A topology build is running for this organization")
    provider = _provider_of(org)
    async with db.aci_monitoring_lock({org_ref} if provider == PROVIDER_ACI else set(), editing=True):
        await db.delete_meraki_org(org_ref)
        await db.delete_source_status_read(provider, org_ref)
        if provider == PROVIDER_VSPHERE:
            await _virtualization_source_deleted()
        if provider in (PROVIDER_VSPHERE, PROVIDER_BIGIP, PROVIDER_ACI):
            await _values_source_deleted(org_ref, provider)
    payload_cache.forget(org_ref)
    _topology_changed()
    await _audit(
        "meraki_topology",
        "delete_org",
        user=_session_user(request),
        detail=org["name"],
        correlation_id=_corr_id(request),
    )
    return {"ok": True}


@router.post("/api/sources/{org_ref}/validate", dependencies=[Depends(admin_session)])
@scoped("admin")
async def validate_meraki_org_api(org_ref: int):
    """Check the stored credentials of a source: the organizations a Meraki
    key can see, or a sign-in to a Cato, FMC, Panorama, Appgate, OPNsense,
    vSphere, BIG-IP, Cisco Catalyst SD-WAN or Cisco ACI entry."""
    org = await _get_org_or_404(org_ref)
    api_key = await db.get_meraki_org_api_key(org_ref)
    if not api_key:
        message = await db.missing_source_api_key_reason(org_ref, "No API key is stored for this organization")
        return {"ok": False, "message": message, "organizations": []}
    if _provider_of(org) == PROVIDER_CATO:
        return await _validate_cato(org, api_key)
    if _provider_of(org) == PROVIDER_FMC:
        return await _validate_fmc(org, api_key)
    if _provider_of(org) == PROVIDER_PANORAMA:
        return await _validate_panorama(org, api_key)
    if _provider_of(org) == PROVIDER_APPGATE:
        return await _validate_appgate(org, api_key)
    if _provider_of(org) == PROVIDER_OPNSENSE:
        return await _validate_opnsense(org, api_key)
    if _provider_of(org) == PROVIDER_VSPHERE:
        return await _validate_vsphere(org, api_key)
    if _provider_of(org) == PROVIDER_BIGIP:
        return await _validate_bigip(org, api_key)
    if _provider_of(org) == PROVIDER_SDWAN:
        return await _validate_sdwan(org, api_key)
    if _provider_of(org) == PROVIDER_ACI:
        return await _validate_aci(org, api_key)
    try:
        async with MerakiClient(api_key, base_url=org["base_url"] or DEFAULT_BASE_URL, max_retries=1) as client:
            visible = await client.get_all("organizations")
    except MerakiApiError as exc:
        return {"ok": False, "message": _api_error_message(exc), "organizations": []}
    organizations = [
        {"id": str(o.get("id") or ""), "name": str(o.get("name") or "")} for o in visible if isinstance(o, dict)
    ]
    configured = str(org.get("org_id") or "")
    if configured and configured not in {o["id"] for o in organizations}:
        return {
            "ok": False,
            "message": f"The API key is valid but cannot see organization ID {configured}",
            "organizations": organizations,
        }
    if not configured and len(organizations) != 1:
        return {
            "ok": False,
            "message": "The API key can see several organizations; set the Organization ID to pick one",
            "organizations": organizations,
        }
    return {"ok": True, "message": "API key is valid", "organizations": organizations}


async def _validate_cato(org: dict, api_key: str) -> dict:
    account = str(org.get("org_id") or "").strip()
    if not account:
        return {"ok": False, "message": "Set the Cato account ID on this entry", "organizations": []}
    try:
        async with CatoClient(api_key, base_url=org["base_url"] or CATO_BASE_URL, max_retries=1) as client:
            await client.query("plexusValidate", CATO_VALIDATE_QUERY, {"accountID": account})
    except CatoApiError as exc:
        return {"ok": False, "message": _cato_error_message(exc), "organizations": []}
    return {
        "ok": True,
        "message": "API key is valid for this account",
        "organizations": [{"id": account, "name": org["name"]}],
    }


def _fmc_client(org: dict, password: str, options: dict, **kwargs: Any) -> FmcClient:
    """An FMC client for an entry. The username lives in the options, the
    password is the entry's write-only secret."""
    username = str(options.get("username") or "").strip()
    if not username:
        raise ValueError("Set the FMC username on this entry")
    return FmcClient(
        org.get("base_url") or "",
        username,
        password,
        verify_tls=bool(options.get("verify_tls", True)),
        **kwargs,
    )


async def _validate_fmc(org: dict, password: str) -> dict:
    options = sanitize_fmc_options(org.get("options"))
    try:
        async with _fmc_client(org, password, options, max_retries=1) as client:
            await client.login()
            domain = client.resolve_domain(str(org.get("org_id") or ""))
            domains = [{"id": d["uuid"], "name": d["name"]} for d in client.domains]
    except FmcApiError as exc:
        return {"ok": False, "message": _fmc_error_message(exc), "organizations": []}
    except ValueError as exc:
        return {"ok": False, "message": str(exc), "organizations": []}
    return {
        "ok": True,
        "message": f"Signed in to the FMC; collecting domain {domain['name']}",
        "organizations": domains,
    }


def _panorama_client(org: dict, secret: str, options: dict, **kwargs: Any) -> PanoramaClient:
    """A Panorama client for an entry. With a username in the options the
    entry's write-only secret is that admin's password (an API key is
    generated for each collection and never stored); without one it is the
    API key itself."""
    username = str(options.get("username") or "").strip()
    credentials: dict[str, Any] = {"username": username, "password": secret} if username else {"api_key": secret}
    return PanoramaClient(
        org.get("base_url") or "",
        verify_tls=bool(options.get("verify_tls", True)),
        **credentials,
        **kwargs,
    )


async def _validate_panorama(org: dict, secret: str) -> dict:
    options = sanitize_panorama_options(org.get("options"))
    wanted = str(org.get("org_id") or "").strip()
    try:
        async with _panorama_client(org, secret, options, max_retries=1) as client:
            info = await client.version()
            system = await client.op(PANORAMA_SYSTEM_INFO)
            groups = await client.op(PANORAMA_DEVICE_GROUPS)
    except PanoramaApiError as exc:
        return {"ok": False, "message": _panorama_error_message(exc), "organizations": []}
    system = system.get("system", system) if isinstance(system, dict) else {}
    hostname = str(system.get("hostname") or "") if isinstance(system, dict) else ""
    names = sorted(
        str(g.get("@name") or "")
        for g in (groups if isinstance(groups, list) else [])
        if isinstance(g, dict) and g.get("@name")
    )
    organizations = [{"id": name, "name": name} for name in names]
    if wanted and wanted.lower() not in {n.lower() for n in names}:
        return {
            "ok": False,
            "message": f"Signed in to Panorama, but it has no device group {wanted}",
            "organizations": organizations,
        }
    version = str(info.get("sw-version") or "")
    where = f"device group {wanted}" if wanted else "every device group"
    name = hostname or str(org.get("base_url") or "")
    return {
        "ok": True,
        "message": f"Signed in to Panorama {name}" + (f" ({version})" if version else "") + f"; collecting {where}",
        "organizations": organizations,
    }


def _appgate_client(org: dict, password: str, options: dict, **kwargs: Any) -> AppgateClient:
    """An Appgate client for an entry. The admin user name lives in the
    options, the identity provider it signs in with in ``org_id``, and its
    password is the entry's write-only secret (the token the login answers
    with is never stored)."""
    username = str(options.get("username") or "").strip()
    if not username:
        raise ValueError("Set the admin user name on this entry")
    return AppgateClient(
        org.get("base_url") or "",
        username,
        password,
        provider_name=str(org.get("org_id") or "").strip() or "local",
        verify_tls=bool(options.get("verify_tls", True)),
        **kwargs,
    )


async def _validate_appgate(org: dict, password: str) -> dict:
    options = sanitize_appgate_options(org.get("options"))
    try:
        async with _appgate_client(org, password, options, max_retries=1) as client:
            await client.login()
            sites = await client.get("/sites", {"range": "0-0"})
            appliances = await client.get("/appliances", {"range": "0-0"})
    except AppgateApiError as exc:
        return {"ok": False, "message": _appgate_error_message(exc), "organizations": []}
    except ValueError as exc:
        return {"ok": False, "message": str(exc), "organizations": []}

    def count(body: Any) -> int:
        if isinstance(body, dict):
            total = body.get("totalCount")
            try:
                return int(total if total is not None else len(body.get("data") or []))
            except TypeError, ValueError:
                return 0
        return len(body) if isinstance(body, list) else 0

    provider = str(org.get("org_id") or "").strip() or "local"
    return {
        "ok": True,
        "message": f"Login OK: Appgate SDP peer v{client.peer_version}, {count(sites)} sites, "
        f"{count(appliances)} appliances",
        "organizations": [{"id": provider, "name": org["name"]}],
    }


def _opnsense_client(org: dict, secret: str, options: dict, **kwargs: Any) -> OpnsenseClient:
    """An OPNsense client for an entry. Its write-only secret is
    ``<API key>:<API secret>``."""
    key, value = split_opnsense_credentials(secret)
    return OpnsenseClient(
        org.get("base_url") or "",
        key,
        value,
        verify_tls=bool(options.get("verify_tls", True)),
        **kwargs,
    )


async def _validate_opnsense(org: dict, secret: str) -> dict:
    options = sanitize_opnsense_options(org.get("options"))
    try:
        async with _opnsense_client(org, secret, options, max_retries=1) as client:
            _path, info = await client.get_first(OPNSENSE_PATH_SYSTEM)
    except OpnsenseApiError as exc:
        return {"ok": False, "message": _opnsense_error_message(exc), "organizations": []}
    except ValueError as exc:
        return {"ok": False, "message": str(exc), "organizations": []}
    info = info if isinstance(info, dict) else {}
    name = str(info.get("name") or "").strip() or str(org.get("base_url") or "")
    versions = [str(v) for v in info.get("versions") or [] if v]
    version = f" ({versions[0]})" if versions else ""
    return {
        "ok": True,
        "message": f"API key OK: {name}{version}",
        "organizations": [{"id": str(org.get("org_id") or "local"), "name": org["name"]}],
    }


async def _sdwan_client(org: dict, password: str) -> CiscoSdwanClient:
    # Source settings and the decrypted password are separate reads.
    current = await db.get_meraki_org(org["id"])
    if not current or any(current[k] != org[k] for k in ("base_url", "options", "updated_at")):
        raise CiscoSdwanApiError("Source changed", "changed")
    return CiscoSdwanClient(org["base_url"], password=password, **sdwan_source.sanitize_options(org["options"]))


async def _prepare_fabric_edit(current: dict, updates: dict) -> None:
    """Don't replace working credentials until the same fabric accepts the new ones."""
    aci = _provider_of(current) == PROVIDER_ACI
    label = "APIC" if aci else "Manager"
    updates.pop("org_id", None)
    if _is_demo(current):
        raise HTTPException(400, f"Add a separate live {label} source instead of editing the sample")
    if current["id"] in _running_builds:
        raise HTTPException(409, f"Wait for the {label} collection to finish before editing")
    old = fabric_source.sanitize_options(current["options"])
    options = updates.pop("options", old)
    address = updates.get("base_url", current["base_url"])
    if options == old and address == current["base_url"] and "api_key" not in updates:
        return
    password = updates.get("api_key") or await db.get_meraki_org_api_key(current["id"])
    if not password:
        raise HTTPException(400, f"Enter the {label} password again")
    if await db.get_meraki_org(current["id"]) != current:
        raise HTTPException(409, f"The {label} source changed. Reopen it and try again.")
    try:
        source = aci_source if aci else sdwan_source
        expected = source.binding(current["options"])
        if expected:
            # A new origin requires a fresh password and the same fabric.
            expected["address"] = address
        if aci:
            checked = await aci_collector.check_access(CiscoAciClient(address, password=password, **options), binding=expected)
        else:
            checked = await sdwan_collector.check_access(CiscoSdwanClient(address, password=password, **options), binding=expected)
        source.require_inventory(checked)
        updates["options"] = fabric_source.bound_options(options, expected or checked["binding"])
        # Commit the revision with the credentials so an old device list
        # cannot authorize an import under the new account.
        updates["options"]["_access_revision"] = current["options"].get("_access_revision", 0) + 1
    except CiscoAciApiError as exc:
        raise HTTPException(400, aci_source.failure(exc.kind, exc.read)[1]) from None
    except CiscoSdwanApiError as exc:
        raise HTTPException(400, sdwan_source.failure(exc)[1]) from None
    if current["id"] in _running_builds:
        raise HTTPException(409, f"Wait for the {label} collection to finish before editing")


def _adopt_first_aci_pin(org: dict, current: dict | None, confirmed: dict | None = None) -> bool:
    """Another first read may have pinned this exact login while we waited for APIC."""
    if not current or "_binding" in org["options"] or "_binding" not in current["options"]:
        return False
    # A real login edit advances _access_revision, even when the user name
    # and fabric stay the same. Only the pin and write time may differ.
    expected = {
        **org,
        "updated_at": current["updated_at"],
        "options": {**fabric_source.DEFAULT_OPTIONS, **org["options"], "_binding": current["options"]["_binding"]},
    }
    if current != expected:
        return False
    binding = aci_source.binding(current["options"])
    if confirmed is not None and binding != confirmed:
        return False
    org.update(current)
    return True


async def _pin_fabric(org: dict, confirmed: dict) -> None:
    """Pin the first successful test or scheduled read, even after a restart."""
    if "_binding" in org["options"]:
        return
    options = fabric_source.bound_options(org["options"], confirmed)
    try:
        pinned = await db.update_meraki_org(org["id"], expected=org, options=options)
    except db.MerakiOrgChanged:
        pinned = None
    if not pinned or pinned["options"] != options:
        if _provider_of(org) == PROVIDER_ACI:
            if _adopt_first_aci_pin(org, await db.get_meraki_org(org["id"]), confirmed):
                return
            raise CiscoAciApiError("changed")
        raise CiscoSdwanApiError("Source changed", "changed")
    org.update(pinned)


async def _read_aci(org: dict, password: str, progress=None) -> dict:
    # Do not mix the password from one revision with a different origin or CA.
    current = await db.get_meraki_org(org["id"])
    if current != org and not _adopt_first_aci_pin(org, current):
        raise CiscoAciApiError("changed")
    client = CiscoAciClient(org["base_url"], password=password, **fabric_source.sanitize_options(org["options"]))
    expected = aci_source.binding(org["options"])
    if progress is None:
        result = await aci_collector.check_access(client, binding=expected)
    else:
        result = await aci_collector.collect_cisco_aci(
            client, lambda label: progress({"phase": label}), binding=expected,
            capture_config=True, previous_config=await db.latest_aci_config(org["id"]),
        )
        result["name"] = org["name"]
    aci_source.require_inventory(result)
    await _pin_fabric(org, result["binding"])
    return result


async def _validate_aci(org: dict, password: str) -> dict:
    try:
        checked = await _read_aci(org, password)
    except CiscoAciApiError as exc:
        reason, message = aci_source.failure(exc.kind, exc.read)
        return {"ok": False, "reason": reason, "message": message, "organizations": []}
    notes = dict.fromkeys(aci_source.failure(e["reason"], e["class"])[1] for e in checked["errors"])
    return {
        "ok": True, "message": " ".join(["APIC inventory access confirmed.", *notes]), "organizations": [],
    }


async def _validate_sdwan(org: dict, password: str) -> dict:
    try:
        client = await _sdwan_client(org, password)
        checked = await sdwan_collector.check_access(client, binding=sdwan_source.binding(org["options"]))
        sdwan_source.require_inventory(checked)
        await _pin_fabric(org, checked["binding"])
    except CiscoSdwanApiError as exc:
        reason, message = sdwan_source.failure(exc)
        return {"ok": False, "reason": reason, "message": message, "organizations": []}
    notes = [
        sdwan_source.read_message(name, part["reason"]) if part["reason"] not in ("empty", "partial")
        else f"{name}: {part['reason']}."
        for name, part in checked["parts"].items() if part["reason"] != "verified"
    ]
    return {
        "ok": True, "message": " ".join(["Manager inventory access confirmed.", *notes]), "organizations": [],
    }


async def _collect_sdwan(org: dict, password: str, progress) -> dict:
    client = await _sdwan_client(org, password)
    raw = await sdwan_collector.collect_cisco_sdwan(
        client, lambda label: progress({"phase": label}), binding=sdwan_source.binding(org["options"])
    )
    sdwan_source.require_inventory(raw)
    await _pin_fabric(org, {key: raw[key] for key in ("address", "server", "managers")})
    raw["name"] = org["name"]
    return raw


async def _bigip_client(org: dict, password: str) -> BigIpClient:
    # The password and public settings are read separately. Never send a
    # newly saved password to the previous address or trust a previous CA.
    current = await db.get_meraki_org(org["id"])
    if not current or any(current.get(k) != org.get(k) for k in ("base_url", "options", "org_id")):
        raise BigIpApiError("BIG-IP source changed", kind="changed")
    return BigIpClient(org["base_url"], password=password, **bigip_source.sanitize_options(org.get("options")))


async def _validate_bigip(org: dict, password: str) -> dict:
    try:
        async with await _bigip_client(org, password) as client:
            device = await bigip_source.check_access(client, org.get("org_id") or "")
    except BigIpApiError as exc:
        reason, message = bigip_source.failure(exc.kind)
        return {"ok": False, "reason": reason, "message": message, "organizations": []}
    return {
        "ok": True,
        "message": f"Signed in to F5 BIG-IP {device.get('hostname') or org['name']}. Read access confirmed.",
        "organizations": [],
    }


async def _collect_bigip(org: dict, password: str, progress) -> dict:
    progress({"phase": "signing in"})
    async with await _bigip_client(org, password) as client:
        raw = await collect_bigip(client, lambda label: progress({"phase": label}))
        # Optional network, appliance health and certificate reads.
        if raw["parts"]["devices"]["complete"] and not raw["stopped"]:
            raw.update(await collect_extras(client, lambda label: progress({"phase": label})))
            raw["stats"] = dict(client.stats)
    # The collector keeps optional failures as warnings. Without the device
    # list there is no usable inventory: keep the last good snapshot instead.
    devices = raw["parts"]["devices"]
    if not devices["complete"]:
        raise BigIpApiError("Could not read BIG-IP devices", kind=devices["reason"])
    chassis = bigip_source.check_device(raw["source"], org.get("org_id") or "")
    if chassis and not org.get("org_id"):
        await db.update_meraki_org(org["id"], org_id=chassis)
    raw["name"] = org["name"]
    return raw


VSPHERE_NO_USERNAME = "Set the vSphere user name on this entry"


def _vsphere_client(org: dict, password: str, options: dict, **kwargs: Any) -> VsphereClient:
    """A vSphere client for an entry. Its write-only secret is the password;
    its ``org_id`` is the vCenter instance it is pinned to, once known."""
    if not options.get("username"):
        raise ValueError(VSPHERE_NO_USERNAME)
    return VsphereClient(
        org.get("base_url") or "",
        username=options["username"],
        password=password,
        ca_pem=str(options.get("ca_pem") or ""),
        expected_instance_uuid=vsphere_source.pinned_instance_uuid(org.get("org_id")),
        **kwargs,
    )


async def _pin_vsphere(org: dict, about: dict[str, str]) -> None:
    """Remember which vCenter answered, the first time one does: from then
    on another server behind the same address is refused before it is sent
    the password. An ESXi host gives no instance ID and is never pinned."""
    answered = vsphere_source.pinned_instance_uuid(about.get("instanceUuid"))
    if not answered or vsphere_source.pinned_instance_uuid(org.get("org_id")):
        return
    # Read again: the entry may have been edited or deleted since the test
    # or collection began, and an ID read at the old address must not pin
    # the new one.
    stored = await db.get_meraki_org(org["id"])
    if (
        stored
        and url_origin(stored.get("base_url")) == url_origin(org.get("base_url"))
        and not vsphere_source.pinned_instance_uuid(stored.get("org_id"))
    ):
        await db.update_meraki_org(org["id"], org_id=answered)


async def _validate_vsphere(org: dict, password: str) -> dict:
    """Sign in, then read the names of the hosts and virtual machines: a
    sign-in alone does not show that the account may read the inventory."""
    options = vsphere_source.sanitize_options(org.get("options"))
    try:
        async with _vsphere_client(org, password, options, max_retries=1) as client:
            about = await client.connect()
            seen = await check_vsphere_access(client)
    except VsphereApiError as exc:
        return {
            "ok": False,
            "message": _vsphere_error_message(exc),
            "organizations": [],
            # "password", "certificate", "permission" or "": the dialog heads each differently.
            "reason": vsphere_source.failure_reason(exc),
        }
    except ValueError as exc:
        return {"ok": False, "message": str(exc), "organizations": []}
    await _pin_vsphere(org, about)
    if not seen.get("hosts") and not seen.get("virtual_machines"):
        return {
            "ok": False,
            "message": vsphere_source.nothing_visible_message(),
            "organizations": [],
            "reason": vsphere_source.REASON_PERMISSION,
        }
    return {
        "ok": True,
        "message": vsphere_source.access_message(about, seen),
        "organizations": [{"id": str(about.get("instanceUuid") or ""), "name": org["name"]}],
    }


# ── Builds ───────────────────────────────────────────────────────────────────


async def _collect_vsphere(org: dict, password: str, options: dict, progress) -> dict:
    async with _vsphere_client(org, password, options) as client:
        progress({"phase": "signing in"})
        about = await client.connect()
        await _pin_vsphere(org, about)
        progress({"phase": "reading the inventory"})
        raw = await collect_vsphere(client)
        # Disk latency and network traffic, on the same session; what it
        # cannot read stays unset and never fails the collection.
        progress({"phase": "reading disk latency and network traffic"})
        await collect_vsphere_performance(client, raw)
    # The snapshot is named after the entry.
    raw["name"] = org["name"]
    raw["url"] = str(org.get("base_url") or "")
    return raw


async def _collect_opnsense(org: dict, secret: str, options: dict, progress) -> dict:
    ids_state = None
    if options.get("include_ids_alerts"):
        # Imported here: opnsense_ids imports this module's client helper.
        from netcontrol.routes.opnsense_ids import read_state

        # Only the IDS alerts newer than the newest one stored are read.
        ids_state = await read_state(org["id"])
    async with _opnsense_client(org, secret, options) as client:
        raw = await collect_opnsense(client, options, progress, ids_state=ids_state)
    # What the IDS read started from (``opnsense_collection`` drops it).
    raw["ids_state"] = ids_state
    # The snapshot is named after the entry.
    raw["firewall"]["name"] = org["name"]
    return raw


async def _collect_appgate(org: dict, password: str, options: dict, progress) -> dict:
    async with _appgate_client(org, password, options) as client:
        raw = await collect_appgate(client, options, progress)
    # The snapshot is named after the entry; the collective's own name is
    # kept as ``collective_name``.
    raw["collective"]["name"] = org["name"]
    return raw


async def _collect_panorama(org: dict, secret: str, options: dict, progress) -> dict:
    async with _panorama_client(org, secret, options) as client:
        raw = await collect_panorama(client, str(org.get("org_id") or ""), options, progress)
    raw["panorama"]["name"] = org["name"]
    return raw


async def _collect_fmc(org: dict, password: str, options: dict, progress) -> dict:
    async with _fmc_client(org, password, options) as client:
        raw = await collect_fmc(client, str(org.get("org_id") or ""), options, progress)
    raw["fmc"]["name"] = org["name"]
    return raw


async def _collect_cato(org: dict, api_key: str, options: dict, progress) -> dict:
    account = str(org.get("org_id") or "").strip()
    if not account:
        raise ValueError("Set the Cato account ID on this entry")
    # The WAN links' RTT, jitter and loss since the newest sample stored.
    lookback = await metrics_lookback_seconds(PROVIDER_CATO, org["id"])
    async with CatoClient(api_key, base_url=org.get("base_url") or CATO_BASE_URL) as client:
        raw = await collect_account(client, account, options, progress, metrics_lookback_seconds=lookback)
    raw["account"]["name"] = org["name"]
    return raw


async def _resolve_org_id(client: MerakiClient, org: dict) -> str:
    configured = str(org.get("org_id") or "").strip()
    if configured:
        return configured
    visible = [o for o in await client.get_all("organizations") if isinstance(o, dict) and o.get("id")]
    if len(visible) != 1:
        raise ValueError(
            f"The API key can see {len(visible)} organizations; set the Organization ID on this entry to pick one"
        )
    resolved = str(visible[0]["id"])
    await db.update_meraki_org(org["id"], org_id=resolved)
    return resolved


async def _virtualization_changed(org: dict, snapshot: dict) -> None:
    """A vSphere collection was stored: mirror its clusters, hosts and
    virtual machines as virtualization records (docs/virtualization.md).
    Best-effort; never raises."""
    inventory = snapshot.get(vsphere_source.INVENTORY_KEY)
    if not isinstance(inventory, dict):
        return
    try:
        from netcontrol.routes.virtualization import sync_vsphere_virtual_machines

        await sync_vsphere_virtual_machines(org, inventory)
    except Exception:  # noqa: BLE001 - the collection is already stored
        LOGGER.warning("vsphere: virtual machine sync failed for source %s", org.get("id"), exc_info=True)


async def _values_changed(org: dict, snapshot: dict) -> None:
    """Judge measured values after the availability tracker knows the entities."""
    provider = _provider_of(org)
    try:
        from netcontrol.routes.entity_values import record_bigip_values, record_vsphere_values

        record = record_bigip_values if provider == PROVIDER_BIGIP else record_vsphere_values
        await record(int(org["id"]), snapshot)
    except Exception:  # noqa: BLE001 - the collection is already stored
        LOGGER.warning("%s: measured values not recorded for source %s", provider, org.get("id"), exc_info=True)


async def _values_source_deleted(org_ref: int, provider: str) -> None:
    """A measured source was deleted or its access changed: close
    the alerts on its measured values, which no collection would judge
    again. Best-effort; never raises."""
    if provider == PROVIDER_ACI:
        # The access edit retired current software and resolved its alerts.
        from netcontrol.routes.software import invalidate_software_overview

        invalidate_software_overview()
    try:
        from netcontrol.routes.entity_values import close_source_alerts

        await close_source_alerts(org_ref, provider)
        if provider == PROVIDER_BIGIP:
            from netcontrol.routes.topology_availability import finish_removal

            # A deleted source will never report the virtual servers again.
            result = await db.apply_topology_entity_states(
                provider, org_ref, [], clean_types=("device", "link", "service", "certificate")
            )
            await finish_removal(result["removed"])
    except Exception:  # noqa: BLE001 - the source is already deleted
        LOGGER.warning("%s: alerts of deleted source %s not closed", provider, org_ref, exc_info=True)


async def _note_vsphere_inventory_hosts(snapshot: dict) -> None:
    """Before a vSphere collection is stored: note on each collected host
    the inventory host it is (``records.match_inventory_host``: exactly one
    by name or address), so that its availability alerts are raised on that
    host (``vsphere.availability.INVENTORY_HOST_KEY``). Best-effort; never
    raises."""
    inventory = snapshot.get(vsphere_source.INVENTORY_KEY)
    collected = inventory.get("hosts") if isinstance(inventory, dict) else None
    if not isinstance(collected, list) or not collected:
        return
    try:
        inventory_hosts = await db.get_all_hosts(thin=True)
        for host in collected:
            if not isinstance(host, dict):
                continue
            host.pop(VSPHERE_INVENTORY_HOST_KEY, None)
            host_id = match_vsphere_inventory_host(host.get("name"), inventory_hosts)
            if host_id is not None:
                host[VSPHERE_INVENTORY_HOST_KEY] = host_id
    except Exception:  # noqa: BLE001 - the collection is stored without the matches
        LOGGER.warning("vsphere: hosts not matched to the inventory", exc_info=True)


async def _virtualization_source_deleted() -> None:
    """A vSphere source was deleted: its virtual machines are kept and set
    offline. Best-effort; never raises."""
    try:
        from netcontrol.routes.virtualization import retire_deleted_source_machines

        await retire_deleted_source_machines()
    except Exception:  # noqa: BLE001 - the source is already deleted
        LOGGER.warning("vsphere: could not set the machines of a deleted source offline", exc_info=True)


async def _store_snapshot(
    org: dict, snapshot: dict, *, user: str, started: float, config_version: aci_config.Capture | None = None,
) -> dict:
    duration = round(time.monotonic() - started, 1)
    if _provider_of(org) == PROVIDER_SDWAN:
        from netcontrol.routes.topology_availability import check_sdwan_quality

        snapshot = await check_sdwan_quality(org["id"], snapshot)
    if _provider_of(org) in FABRIC_PROVIDERS:
        snapshot["collection"]["access_revision"] = org["options"].get("_access_revision", 0)
    # What each port connects to is remembered on its own, not in the snapshot.
    links = snapshot.pop("port_links", None)
    if links:
        await port_links.record_meraki(org["id"], links)
    # Every remote user the source knows, connected now or not: the users
    # earlier collections saw are carried forward (``remote_users``).
    previous = await latest_snapshot_of(org["id"])
    apply_user_directory(snapshot, previous[1] if previous else None, now=datetime.now(UTC))
    if _provider_of(org) == PROVIDER_BIGIP:
        from netcontrol.routes.topology_availability import check_bigip_attachments

        await check_bigip_attachments(org["id"], snapshot)
    if _provider_of(org) == PROVIDER_VSPHERE:
        await _note_vsphere_inventory_hosts(snapshot)
    # Tunnel traffic rates since the last reading of each tunnel's counters.
    await record_collection_traffic(_provider_of(org), org["id"], snapshot)
    try:
        snapshot_id = await db.create_meraki_snapshot(
            org["id"], snapshot, built_by=user, duration_seconds=duration,
            expected=org if _provider_of(org) == PROVIDER_ACI else None,
            aci_config=config_version,
        )
    except db.MerakiOrgChanged:
        raise CiscoAciApiError("changed") from None
    await db.prune_meraki_snapshots(org["id"], _SNAPSHOTS_KEPT_PER_ORG)
    warnings = len((snapshot.get("collection") or {}).get("errors") or [])
    await db.update_meraki_org(
        org["id"],
        last_build_at=datetime.now(UTC).isoformat(),
        last_build_status="partial" if warnings else "success",
        last_build_message=f"{warnings} collection warning(s)" if warnings else "",
    )
    _topology_changed()
    await _software_changed()
    await _availability_changed(_provider_of(org), org["id"], snapshot, f"snapshot:{snapshot_id}")
    if _provider_of(org) == PROVIDER_MERAKI:
        _floor_plans_changed(org)
    if _provider_of(org) in (PROVIDER_VSPHERE, PROVIDER_BIGIP):
        await _values_changed(org, snapshot)
    if _provider_of(org) == PROVIDER_VSPHERE:
        await _virtualization_changed(org, snapshot)
    return {
        "snapshot_id": snapshot_id,
        "summary": snapshot.get("summary") or {},
        "warning_count": warnings,
        "duration_seconds": duration,
    }


async def _track_clients(org: dict, raw: dict) -> int:
    """Feed the clients of a collection to MAC tracking. Never fails a build."""
    try:
        stored = await db.upsert_meraki_clients(org["id"], client_records(raw))
    except Exception as exc:  # noqa: BLE001 - the map is already stored
        LOGGER.warning("meraki: could not store clients of org %s: %s", org["name"], type(exc).__name__)
        return 0
    if stored:
        await endpoint_watch.after_collection()
    return stored


_SNAPSHOT_BUILDERS = {
    PROVIDER_MERAKI: build_snapshot,
    PROVIDER_CATO: build_cato_snapshot,
    PROVIDER_FMC: build_fmc_snapshot,
    PROVIDER_PANORAMA: build_panorama_snapshot,
    PROVIDER_APPGATE: build_appgate_snapshot,
    PROVIDER_OPNSENSE: build_opnsense_snapshot,
    PROVIDER_VSPHERE: vsphere_source.build_snapshot,
    PROVIDER_BIGIP: build_bigip_snapshot,
    PROVIDER_SDWAN: build_sdwan_snapshot,
    PROVIDER_ACI: build_aci_snapshot,
    # A capture stored under the legacy key builds the same way.
    "anyconnect": build_fmc_snapshot,
}


async def _compliance_payload_sink(org_ref: int) -> Callable[[str, Any], None] | None:
    """Where a Meraki collection keeps the payloads a scheduled compliance
    scan may reuse (``payload_cache``): only an organization with an enabled
    Meraki compliance assignment, so the others hold nothing in memory."""
    try:
        assignments = await db.list_meraki_compliance_assignments(org_ref=org_ref)
    except Exception as exc:  # noqa: BLE001 - the collection does not depend on it
        LOGGER.warning("meraki: could not list compliance assignments of org %s: %s", org_ref, type(exc).__name__)
        return None
    if not any(a.get("enabled") for a in assignments):
        return None
    return partial(payload_cache.remember, org_ref)


async def _run_build(job_id: str, org: dict, user: str) -> None:
    """Background task: collect -> normalise -> enrich -> store."""
    org_ref = org["id"]
    started = time.monotonic()
    provider = _provider_of(org)
    options = _options_for(provider, org.get("options"))

    def progress(fields: dict) -> None:
        background_jobs.update_progress(job_id, **fields)

    error: str | None = None
    try:
        api_key = await db.get_meraki_org_api_key(org_ref)
        if not api_key:
            raise ValueError(
                await db.missing_source_api_key_reason(org_ref, "No API key is stored for this organization")
            )
        if provider == PROVIDER_CATO:
            raw = await _collect_cato(org, api_key, options, progress)
        elif provider == PROVIDER_FMC:
            raw = await _collect_fmc(org, api_key, options, progress)
        elif provider == PROVIDER_PANORAMA:
            raw = await _collect_panorama(org, api_key, options, progress)
        elif provider == PROVIDER_APPGATE:
            raw = await _collect_appgate(org, api_key, options, progress)
        elif provider == PROVIDER_OPNSENSE:
            raw = await _collect_opnsense(org, api_key, options, progress)
        elif provider == PROVIDER_VSPHERE:
            raw = await _collect_vsphere(org, api_key, options, progress)
        elif provider == PROVIDER_SDWAN:
            raw = await _collect_sdwan(org, api_key, progress)
        elif provider == PROVIDER_ACI:
            raw = await _read_aci(org, api_key, progress)
        elif provider == PROVIDER_BIGIP:
            async with bigip_backup.source_lock(org_ref):
                raw = await _collect_bigip(org, api_key, progress)
                await bigip_backup.after_collection(org_ref, raw)
        else:
            async with MerakiClient(
                api_key,
                base_url=org.get("base_url") or DEFAULT_BASE_URL,
                max_concurrency=options["max_concurrency"],
                requests_per_second=options["requests_per_second"],
                pacer=pacer_for_org(org),
            ) as client:
                org_id = await _resolve_org_id(client, org)
                # The uplinks' loss and latency since the newest sample stored.
                lookback = await metrics_lookback_seconds(PROVIDER_MERAKI, org_ref)
                raw = await collect_organization(
                    client,
                    org_id,
                    options,
                    progress,
                    metrics_lookback_seconds=lookback,
                    remember=await _compliance_payload_sink(org_ref),
                    firmware_status=(await db.get_software_settings()).get("meraki_firmware_status_enabled", "true")
                    .strip()
                    .lower()
                    not in ("0", "false", "no", "off"),
                )

        progress({"phase": "building map"})
        # A vSphere source has no such option: nothing of it is drawn.
        inventory_enrich = provider == PROVIDER_BIGIP or bool(options.get("inventory_enrich"))
        inventory = await load_inventory_index() if inventory_enrich else None
        # Layout of a large organization is CPU-bound; keep it off the event loop.
        builder = _SNAPSHOT_BUILDERS.get(provider, build_snapshot)
        snapshot = await asyncio.to_thread(builder, raw, inventory)
        if inventory_enrich:
            await enrich_snapshot(snapshot, ssh=bool(options.get("ssh_enrich")), progress=progress)
        if provider == PROVIDER_OPNSENSE:
            # config.xml becomes a config backup (never part of the snapshot)
            # and the audit findings advisories, before the software refresh.
            from netcontrol.routes.opnsense_collection import after_collection

            await after_collection(raw, snapshot, org_ref)
            # Before the states are recorded, so a recovery is not held up.
            await opnsense_reach.answered(org_ref)
        else:
            # The lease feed: the addresses in use (Cato's remote users and
            # site hosts; Appgate, FMC and GlobalProtect users' tunnel
            # addresses; Meraki client VPN clients) and the pools they fill
            # become the IPAM DHCP server's leases and scopes of the source;
            # its section is added before the snapshot is saved.
            from netcontrol.routes.lease_feed import after_collection as feed_leases

            await feed_leases(provider, raw, snapshot, org)

        progress({"phase": "saving"})
        if provider == PROVIDER_SDWAN and await db.get_meraki_org(org_ref) != org:
            raise CiscoSdwanApiError("Source changed", "changed")
        result = await _store_snapshot(
            org, snapshot, user=user, started=started,
            config_version=raw.get("config_version") if provider == PROVIDER_ACI else None,
        )
        if provider == PROVIDER_MERAKI:
            result["clients_tracked"] = await _track_clients(org, raw)
        # Released with no await before the job reads as finished: a caller
        # that saw it finish may start the next collection at once.
        _release_build(org_ref, job_id)
        background_jobs.finish_job(job_id, "partial" if result["warning_count"] else "completed", result=result)
        await _audit(
            "meraki_topology",
            "build",
            user=user,
            detail=f"org={org['name']} snapshot_id={result['snapshot_id']} warnings={result['warning_count']}",
        )
        return
    except MerakiApiError as exc:
        error = _api_error_message(exc)
        LOGGER.warning("meraki: build failed for org %s: %s", org["name"], redact_value(str(exc)))
    except CatoApiError as exc:
        error = _cato_error_message(exc)
        LOGGER.warning("cato: build failed for account %s: %s", org["name"], redact_value(f"{exc} {exc.detail}"))
    except FmcApiError as exc:
        error = _fmc_error_message(exc)
        LOGGER.warning("fmc: build failed for FMC %s: %s", org["name"], redact_value(f"{exc} {exc.detail}"))
    except PanoramaApiError as exc:
        error = _panorama_error_message(exc)
        LOGGER.warning("panorama: build failed for %s: %s", org["name"], redact_value(f"{exc} {exc.detail}"))
    except AppgateApiError as exc:
        error = _appgate_error_message(exc)
        # The message and detail never hold the password or the token.
        LOGGER.warning("appgate: build failed for %s: %s", org["name"], redact_value(f"{exc} {exc.detail}"))
    except OpnsenseApiError as exc:
        error = _opnsense_error_message(exc)
        # The message and detail never hold the key or the secret.
        LOGGER.warning("opnsense: build failed for %s: %s", org["name"], redact_value(f"{exc} {exc.detail}"))
        # While the build is still held, so no other collection runs meanwhile.
        await opnsense_reach.failed(org_ref, unreachable=exc.unreachable)
    except CiscoAciApiError as exc:
        _, error = aci_source.failure(exc.kind, exc.read)
        LOGGER.warning("cisco_aci: build failed for source %s: %s", org_ref, exc.kind)
        if exc.kind == "changed":
            background_jobs.finish_job(job_id, "failed", error=error)
            return
        if exc.kind not in ("busy", "lease_lost"):
            # A failed collection ends known time without closing incidents
            # or replacing the last good snapshot. Test Login never gets here.
            try:
                await db.apply_topology_entity_states(
                    PROVIDER_ACI, org_ref, [], access_revision=org["options"].get("_access_revision", 0),
                )
            except db.MerakiOrgChanged:
                background_jobs.finish_job(job_id, "failed", error=error)
                return
            except Exception as failure:
                LOGGER.warning("cisco_aci: could not mark source %s unknown: %s", org_ref, type(failure).__name__)
    except CiscoSdwanApiError as exc:
        _, error = sdwan_source.failure(exc)
        LOGGER.warning("cisco_sdwan: build failed for source %s: %s", org_ref, exc.kind)
        if exc.kind not in ("busy", "changed"):
            # Stop counting uptime (or downtime) until Manager can be read.
            # No clean types: keep history, open alerts and the last good
            # snapshot. An access probe never enters this collection path.
            try:
                if await db.get_meraki_org(org_ref) == org:
                    await db.apply_topology_entity_states(PROVIDER_SDWAN, org_ref, [])
            except Exception as failure:
                LOGGER.warning("cisco_sdwan: could not mark source %s unknown: %s", org_ref, type(failure).__name__)
    except BigIpApiError as exc:
        _, error = bigip_source.failure(exc.kind)
        LOGGER.warning("bigip: build failed for source %s: %s", org_ref, exc.kind)
    except VsphereApiError as exc:
        error = _vsphere_error_message(exc)
        # The message and detail never hold the password or the session.
        LOGGER.warning("vsphere: build failed for %s: %s", org["name"], redact_value(f"{exc} {exc.detail}"))
    except ValueError as exc:
        error = str(exc)
    except Exception as exc:  # noqa: BLE001 - job must always reach a terminal state
        error = "Topology build failed; see the server log for details"
        LOGGER.exception("meraki: build crashed for org %s: %s", org["name"], type(exc).__name__)
    finally:
        _release_build(org_ref, job_id)

    await db.update_meraki_org(
        org_ref,
        last_build_at=datetime.now(UTC).isoformat(),
        last_build_status="failed",
        last_build_message=error or "",
    )
    background_jobs.finish_job(job_id, "failed", error=error)


@router.post("/api/sources/{org_ref}/build", status_code=202)
@scoped("refused")
async def build_meraki_topology_api(org_ref: int, request: Request):
    """Start a collection of the source. Poll ``/api/sources/builds/{job_id}`` for progress."""
    await refuse_scoped(request)
    org = await _get_org_or_404(org_ref)
    if not org.get("has_api_key"):
        raise HTTPException(status_code=400, detail="No API key is stored for this organization")
    # Check-then-set with no await in between: atomic under asyncio.
    if org_ref in _running_builds:
        if _provider_of(org) == PROVIDER_ACI:
            # Setup can race the scheduler. Follow this exact job, including
            # a stale-read failure that must not change the new login's status.
            return {"job_id": _running_builds[org_ref], "status": "running"}
        raise HTTPException(status_code=409, detail="A topology build is already running for this organization")
    job_id = _start_build_job(org)
    supervise_task(asyncio.create_task(_run_build(job_id, org, _session_user(request))), "meraki-topology-build")
    return {"job_id": job_id, "status": "running"}


@router.get("/api/sources/builds/{job_id}")
@scoped("job")
async def get_meraki_build_api(job_id: str, request: Request):
    """A collection job: a source's build or the inventory collection (a
    scoped caller: the inventory collection only)."""
    # Imported here: inventory_collection imports this module.
    from netcontrol.routes.inventory_collection import JOB_KIND as INVENTORY_JOB_KIND

    job = background_jobs.get_job(job_id)
    kinds = (_JOB_KIND, INVENTORY_JOB_KIND) if (await request_scope(request)).unrestricted else (INVENTORY_JOB_KIND,)
    if job is None or job["kind"] not in kinds:
        raise HTTPException(status_code=404, detail="Build job not found (it may have expired)")
    return job


async def _build_cato_sample(user: str) -> dict:
    started = time.monotonic()
    org = await db.get_meraki_org_by_name(SAMPLE_CATO_NAME)
    if not org:
        org = await db.create_meraki_org(
            SAMPLE_CATO_NAME, provider=PROVIDER_CATO, org_id="sample", base_url=CATO_BASE_URL, created_by=user
        )
    if not org:
        raise HTTPException(status_code=500, detail="Could not create the sample account")
    raw = build_cato_sample_raw()
    raw["account"]["name"] = org["name"]
    result = await _store_snapshot(org, build_cato_snapshot(raw), user=user, started=started)
    return {"ok": True, "org_ref": org["id"], **result}


async def _build_fmc_sample(user: str) -> dict:
    started = time.monotonic()
    org = await db.get_meraki_org_by_name(SAMPLE_FMC_NAME)
    if not org:
        # The demo entry of an earlier release takes the current name
        # rather than leaving two demo FMCs on the map.
        legacy = await db.get_meraki_org_by_name(SAMPLE_FMC_LEGACY_NAME)
        if legacy and not legacy.get("has_api_key"):
            org = await db.update_meraki_org(legacy["id"], name=SAMPLE_FMC_NAME) or legacy
    if not org:
        org = await db.create_meraki_org(
            SAMPLE_FMC_NAME,
            provider=PROVIDER_FMC,
            org_id="Global",
            base_url=SAMPLE_FMC_URL,
            options=sanitize_fmc_options({"username": "plexus-readonly"}),
            created_by=user,
        )
    if not org:
        raise HTTPException(status_code=500, detail="Could not create the sample FMC")
    raw = build_fmc_sample_raw()
    raw["fmc"]["name"] = org["name"]
    result = await _store_snapshot(org, build_fmc_snapshot(raw), user=user, started=started)
    return {"ok": True, "org_ref": org["id"], **result}


async def _build_panorama_sample(user: str) -> dict:
    started = time.monotonic()
    org = await db.get_meraki_org_by_name(SAMPLE_PANORAMA_NAME)
    if not org:
        org = await db.create_meraki_org(
            SAMPLE_PANORAMA_NAME,
            provider=PROVIDER_PANORAMA,
            org_id="",
            base_url=SAMPLE_PANORAMA_URL,
            options=sanitize_panorama_options({"username": "plexus-readonly"}),
            created_by=user,
        )
    if not org:
        raise HTTPException(status_code=500, detail="Could not create the sample Panorama")
    raw = build_panorama_sample_raw()
    raw["panorama"]["name"] = org["name"]
    result = await _store_snapshot(org, build_panorama_snapshot(raw), user=user, started=started)
    return {"ok": True, "org_ref": org["id"], **result}


async def _build_appgate_sample(user: str) -> dict:
    started = time.monotonic()
    org = await db.get_meraki_org_by_name(SAMPLE_APPGATE_NAME)
    if not org:
        org = await db.create_meraki_org(
            SAMPLE_APPGATE_NAME,
            provider=PROVIDER_APPGATE,
            org_id="local",
            base_url=SAMPLE_APPGATE_URL,
            options=sanitize_appgate_options({"username": "plexus-readonly"}),
            created_by=user,
        )
    if not org:
        raise HTTPException(status_code=500, detail="Could not create the sample Appgate collective")
    raw = build_appgate_sample_raw()
    raw["collective"]["name"] = org["name"]
    result = await _store_snapshot(org, build_appgate_snapshot(raw), user=user, started=started)
    return {"ok": True, "org_ref": org["id"], **result}


async def _build_opnsense_sample(user: str) -> dict:
    started = time.monotonic()
    org = await db.get_meraki_org_by_name(SAMPLE_OPNSENSE_NAME)
    if not org:
        org = await db.create_meraki_org(
            SAMPLE_OPNSENSE_NAME,
            provider=PROVIDER_OPNSENSE,
            org_id="local",
            base_url=SAMPLE_OPNSENSE_URL,
            options=sanitize_opnsense_options({}),
            created_by=user,
        )
    if not org:
        raise HTTPException(status_code=500, detail="Could not create the sample OPNsense firewall")
    raw = build_opnsense_sample_raw()
    raw["firewall"]["name"] = org["name"]
    result = await _store_snapshot(org, build_opnsense_snapshot(raw), user=user, started=started)
    return {"ok": True, "org_ref": org["id"], **result}


async def _build_fabric_sample(provider: str, user: str) -> dict:
    started = time.monotonic()
    if provider == PROVIDER_ACI:
        name, address = SAMPLE_ACI_NAME, aci_sample.APIC_URL
    else:
        name, address = SAMPLE_SDWAN_NAME, sdwan_sample.MANAGER_URL
    org = await db.get_meraki_org_by_name(name)
    if not org:
        org = await db.create_meraki_org(
            name, provider=provider, base_url=address,
            options=fabric_source.sanitize_options({"username": "observer"}), auto_collect=False, created_by=user,
        )
    if not org or _provider_of(org) != provider or not _is_demo(org):
        raise HTTPException(409, f"A source named {name} already exists")
    scan: aci_config.Scan = {}
    raw = aci_sample.build_sample_raw(scan=scan) if provider == PROVIDER_ACI else sdwan_sample.build_sample_raw()
    raw["name"] = org["name"]
    try:
        version = None
        if provider == PROVIDER_ACI:
            version = aci_config.prepare(raw, await db.latest_aci_config(org["id"]), scan)
        result = await _store_snapshot(
            org, _SNAPSHOT_BUILDERS[provider](raw), user=user, started=started, config_version=version,
        )
    except CiscoAciApiError:
        raise HTTPException(409, "The Cisco ACI sample changed. Reload Sources and try again.") from None
    return {"ok": True, "org_ref": org["id"], **result}


async def _build_bigip_sample(user: str) -> dict:
    started = time.monotonic()
    org = await db.get_meraki_org_by_name(SAMPLE_BIGIP_NAME)
    if not org:
        org = await db.create_meraki_org(
            SAMPLE_BIGIP_NAME,
            provider=PROVIDER_BIGIP,
            base_url=bigip_sample.BIGIP_URL,
            options=bigip_source.sanitize_options({"username": bigip_sample.SAMPLE_USERNAME}),
            auto_collect=False,
            created_by=user,
        )
    if not org or _provider_of(org) != PROVIDER_BIGIP or org.get("has_api_key"):
        raise HTTPException(status_code=409, detail="A source with the sample BIG-IP name already exists")
    raw = bigip_sample.build_sample_raw()
    raw["name"] = org["name"]
    async with bigip_backup.source_lock(org["id"]):
        await bigip_backup.after_collection(org["id"], raw)
    result = await _store_snapshot(org, build_bigip_snapshot(raw), user=user, started=started)
    return {"ok": True, "org_ref": org["id"], **result}


async def _build_vsphere_sample(user: str) -> dict:
    started = time.monotonic()
    org = await db.get_meraki_org_by_name(SAMPLE_VSPHERE_NAME)
    if not org:
        org = await db.create_meraki_org(
            SAMPLE_VSPHERE_NAME,
            provider=PROVIDER_VSPHERE,
            org_id="",
            base_url=SAMPLE_VSPHERE_URL,
            options=vsphere_source.sanitize_options({"username": SAMPLE_VSPHERE_USERNAME}),
            created_by=user,
        )
    if not org:
        raise HTTPException(status_code=500, detail="Could not create the sample vCenter")
    if _provider_of(org) != PROVIDER_VSPHERE or org.get("has_api_key"):
        # A real source that happens to carry the demo name keeps its data.
        raise HTTPException(status_code=409, detail="A source with the sample vCenter's name already exists")
    raw = build_vsphere_sample_raw()
    raw["name"] = org["name"]
    raw["url"] = str(org.get("base_url") or "")
    result = await _store_snapshot(org, vsphere_source.build_snapshot(raw), user=user, started=started)
    return {"ok": True, "org_ref": org["id"], **result}


async def _build_cloud_sample(cloud: _Cloud, user: str) -> dict:
    """Discover the demo account of an AWS, Azure or GCP cloud. It is a Cloud
    Visibility account like any other (and is deleted there); only its data
    is bundled."""
    started = time.monotonic()
    accounts = await db.list_cloud_accounts(provider=cloud.provider)
    # Only ever the demo account: a real account that happens to share the
    # name keeps its discovery.
    account = next(
        (a for a in accounts if a.get("name") == cloud.sample_name and a.get("auth_type") == SAMPLE_AWS_AUTH_TYPE),
        None,
    )
    if not account:
        account = await db.create_cloud_account(
            provider=cloud.provider,
            name=cloud.sample_name,
            account_identifier="sample",
            region_scope=cloud.sample_scope,
            auth_type=SAMPLE_AWS_AUTH_TYPE,
            notes="Demo data for the Topology map. Delete this account when you are done.",
            created_by=user,
        )
    if not account:
        raise HTTPException(status_code=500, detail="Could not create the sample account")
    resources, connections = cloud.sample()
    await db.replace_cloud_discovery_snapshot(
        account["id"],
        resources=resources,
        connections=connections,
        sync_status="success",
        sync_message="Sample discovery snapshot refreshed",
    )
    _topology_changed()
    await cloud_availability_changed(cloud.provider)
    entry = await _cloud_entry(cloud)
    return {
        "ok": True,
        "org_ref": cloud.org_ref,
        "snapshot_id": None,
        "summary": (entry["snapshot"].get("summary") if entry else None) or {},
        "warning_count": 0,
        "duration_seconds": round(time.monotonic() - started, 1),
    }


@router.post("/api/sources/sample", status_code=201)
@scoped("refused")
async def build_sample_topology_api(request: Request, provider: str = Query(default=PROVIDER_MERAKI)):
    """Build a snapshot from bundled demo data (no API key needed).
    ``provider=cato`` builds the demo Cato account instead of the Meraki one,
    ``provider=fmc`` (or the legacy ``anyconnect``) the demo Cisco FMC and
    its FTDs, ``provider=panorama`` the demo Palo Alto Panorama and its
    firewalls, ``provider=appgate`` the demo Appgate SDP collective,
    ``provider=opnsense`` the demo OPNsense firewall,
    ``provider=vsphere`` the demo VMware vCenter,
    ``provider=bigip`` the demo F5 BIG-IP pair,
    ``provider=cisco_sdwan`` the demo Manager and WAN edges,
    ``provider=cisco_aci`` the demo APIC, leaf and spine,
    ``provider=aws`` / ``provider=azure`` / ``provider=gcp`` the demo AWS
    account in Cloud Visibility."""
    await refuse_scoped(request)
    user = _session_user(request)
    provider = provider_key(provider) or PROVIDER_MERAKI
    if provider == PROVIDER_CATO:
        return await _build_cato_sample(user)
    if provider == PROVIDER_FMC:
        return await _build_fmc_sample(user)
    if provider == PROVIDER_PANORAMA:
        return await _build_panorama_sample(user)
    if provider == PROVIDER_APPGATE:
        return await _build_appgate_sample(user)
    if provider == PROVIDER_OPNSENSE:
        return await _build_opnsense_sample(user)
    if provider == PROVIDER_VSPHERE:
        return await _build_vsphere_sample(user)
    if provider == PROVIDER_BIGIP:
        return await _build_bigip_sample(user)
    if provider in FABRIC_PROVIDERS:
        return await _build_fabric_sample(provider, user)
    if provider in _CLOUD_BY_PROVIDER:
        return await _build_cloud_sample(_CLOUD_BY_PROVIDER[provider], user)
    started = time.monotonic()
    org = await db.get_meraki_org_by_name(SAMPLE_ORG_NAME)
    if not org:
        org = await db.create_meraki_org(SAMPLE_ORG_NAME, org_id="sample", base_url=DEFAULT_BASE_URL, created_by=user)
    if not org:
        raise HTTPException(status_code=500, detail="Could not create the sample organization")
    # Clients last seen at the time of the build: fresh in MAC tracking and
    # seen in IPAM, as a live collection's are.
    raw = build_sample_raw(now=datetime.now(UTC))
    snapshot = build_snapshot(raw)
    result = await _store_snapshot(org, snapshot, user=user, started=started)
    result["clients_tracked"] = await _track_clients(org, raw)
    return {"ok": True, "org_ref": org["id"], **result}


# ── Snapshots ────────────────────────────────────────────────────────────────


async def _require_aci_config(request: Request, org_ref: int) -> None:
    if _has_feature is None or not await _has_feature(request, _CONFIG_FEATURE):
        raise HTTPException(403, "Configuration backup access required")
    # Fabric configuration spans inventory groups, even for a single tenant.
    if (await request_scope(request)).restricted or not 0 < org_ref <= 2147483647:
        raise HTTPException(404, "Cisco ACI source not found")
    org = await db.get_meraki_org(org_ref)
    if not org or _provider_of(org) != PROVIDER_ACI:
        raise HTTPException(404, "Cisco ACI source not found")


@router.get("/api/sources/{org_ref}/config-versions")
@scoped("source")
async def list_aci_config_versions_api(org_ref: int, request: Request, q: str = Query("", max_length=256)):
    await _require_aci_config(request, org_ref)
    return {"versions": await db.list_aci_config_versions(org_ref, q.strip())}


@router.get("/api/sources/{org_ref}/config-versions/{version_id}")
@scoped("source")
async def get_aci_config_version_api(
    org_ref: int, version_id: int, request: Request, compare_to: int | None = None,
    q: str = Query("", max_length=256), offset: int = Query(0, ge=0), limit: int = Query(100, ge=1, le=500),
):
    await _require_aci_config(request, org_ref)
    first = version_id if compare_to is None else compare_to
    if not 0 < first <= version_id <= 2147483647:
        raise HTTPException(404, "Configuration version not found")
    versions = await db.aci_config_range(org_ref, first, version_id)
    if not versions:
        raise HTTPException(404, "Configuration version not found")
    return await asyncio.to_thread(aci_config.review, versions, compare_to is not None, q, offset, limit)


@router.get("/api/sources/snapshots")
@scoped("list")
async def list_meraki_snapshots_api(
    request: Request,
    org_ref: int | None = Query(default=None),
    limit: int = Query(default=100, ge=1, le=500),
):
    if (await request_scope(request)).restricted:
        return {"snapshots": []}
    return {"snapshots": await db.list_meraki_snapshots(org_ref, limit)}


_SNAPSHOT_NOT_FOUND = "Topology snapshot not found"


async def _get_snapshot_or_404(snapshot_id: int, *, include_body: bool, request: Request | None = None) -> dict:
    """The snapshot; 404 when unknown, and for a scoped caller (a source's
    snapshot is no inventory host's)."""
    if request is not None and (await request_scope(request)).restricted:
        raise HTTPException(status_code=404, detail=_SNAPSHOT_NOT_FOUND)
    row = await db.get_meraki_snapshot(snapshot_id, include_body=include_body)
    if not row or (include_body and not await _current_access(row["org_ref"], row["snapshot"])):
        raise HTTPException(status_code=404, detail=_SNAPSHOT_NOT_FOUND)
    return row


@router.get("/api/sources/snapshots/{snapshot_id}")
@scoped("snapshot")
async def get_meraki_snapshot_api(snapshot_id: int, request: Request):
    return await _get_snapshot_or_404(snapshot_id, include_body=False, request=request)


@router.get("/api/sources/snapshots/{snapshot_id}/data")
@scoped("snapshot")
async def get_meraki_snapshot_data_api(snapshot_id: int, request: Request):
    """The full node/edge snapshot as JSON (for scripting / other tools)."""
    return (await _get_snapshot_or_404(snapshot_id, include_body=True, request=request))["snapshot"]


@router.get("/api/sources/snapshots/{snapshot_id}/warnings")
@scoped("snapshot")
async def get_meraki_snapshot_warnings_api(snapshot_id: int, request: Request):
    """The collection warnings of a snapshot (API calls that failed or were
    refused), for the Map Sources dialog."""
    row = await _get_snapshot_or_404(snapshot_id, include_body=True, request=request)
    errors = ((row["snapshot"] or {}).get("collection") or {}).get("errors") or []
    return {
        "snapshot_id": snapshot_id,
        "warnings": [
            {
                "scope": str(e.get("scope") or ""),
                "path": str(e.get("path") or ""),
                "status": e.get("status"),
                "message": str(e.get("message") or ""),
            }
            for e in errors
            if isinstance(e, dict)
        ],
    }


@router.delete("/api/sources/snapshots/{snapshot_id}")
@scoped("snapshot")
async def delete_meraki_snapshot_api(snapshot_id: int, request: Request):
    await _get_snapshot_or_404(snapshot_id, include_body=False, request=request)
    await db.delete_meraki_snapshot(snapshot_id)
    _topology_changed()
    await _audit(
        "meraki_topology",
        "delete_snapshot",
        user=_session_user(request),
        detail=f"snapshot_id={snapshot_id}",
        correlation_id=_corr_id(request),
    )
    return {"ok": True}


# ── Map sources ──────────────────────────────────────────────────────────────

SOURCE_NEIGHBORS = "neighbors"


def _count_text(count: int | str | None, noun: str) -> str:
    number = int(count or 0)
    return f"{number} {noun}" if number == 1 else f"{number} {noun}s"


def _utc_iso(stamp: object) -> str | None:
    """A stored timestamp as ISO 8601 with a full ``+HH:MM`` offset.

    SQLite's default has no zone (``2026-10-09 12:00:00``, UTC); Postgres
    ``NOW()::text`` ends in an hour-only offset (``...12:00:00.123+00``) that
    browsers' ``Date`` does not parse, so both are normalised."""
    text = str(stamp or "").strip()
    if not text:
        return None
    try:
        moment = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return text
    return (moment if moment.tzinfo else moment.replace(tzinfo=UTC)).isoformat()


def _source(key: str, kind: str, name: str, **fields: Any) -> dict[str, Any]:
    return {
        "key": key,
        "type": kind,
        "id": None,
        "name": name,
        "status": "never",
        "last_collected_at": None,
        "message": "",
        "detail": "",
        "warning_count": 0,
        "snapshot_id": None,
        "collecting": False,
        # The running collection's progress fields; None while idle.
        "progress": None,
        "can_collect": True,
        "enabled": True,
        "demo": False,
        **fields,
    }


def _neighbor_source(stats: dict) -> dict[str, Any]:
    links, hosts = stats["links"], stats["hosts"]
    return _source(
        SOURCE_NEIGHBORS,
        SOURCE_NEIGHBORS,
        "Inventory devices (CDP / LLDP neighbors)",
        status="success" if links else "never",
        last_collected_at=_utc_iso(stats["last_discovered_at"]),
        detail=(
            f"{_count_text(links, 'link')} from {stats['hosts_with_links']} of {_count_text(hosts, 'device')}"
            if links
            else f"{_count_text(hosts, 'device')} in inventory"
        ),
        can_collect=hosts > 0,
    )


def _org_source(org: dict, newest: dict | None) -> dict[str, Any]:
    provider = _provider_of(org)
    summary = (newest or {}).get("summary") or {}
    return _source(
        f"org:{org['id']}",
        provider,
        org["name"],
        id=org["id"],
        status=str(org.get("last_build_status") or "never"),
        last_collected_at=org.get("last_build_at"),
        message=str(org.get("last_build_message") or ""),
        detail=(
            ""
            if not newest
            else vsphere_source.source_detail(summary)
            if provider == PROVIDER_VSPHERE
            else f"{_count_text(summary.get('sites'), 'site')}, {_count_text(summary.get('devices'), 'device')}"
        ),
        warning_count=int((newest or {}).get("warning_count") or 0),
        # The snapshot on the map, whose warnings the dialog can list.
        snapshot_id=(newest or {}).get("id"),
        collecting=org["id"] in _running_builds,
        progress=background_jobs.job_progress(_running_builds.get(org["id"])),
        can_collect=bool(org.get("has_api_key")),
        demo=_is_demo(org),
        **_schedule_fields(org),
    )


def _cloud_source(account: dict) -> dict[str, Any]:
    """A Cloud Visibility account (AWS, Azure or GCP) as a source of the map."""
    provider = str(account.get("provider") or PROVIDER_AWS)
    status = str(account.get("last_sync_status") or "never")
    demo = account.get("auth_type") == SAMPLE_AWS_AUTH_TYPE
    resources = int(account.get("resource_count") or 0)
    progress = discovery_progress(int(account["id"]))
    return _source(
        f"{provider}:{account['id']}",
        provider,
        str(account.get("name") or ""),
        id=account["id"],
        status="failed" if status == "error" else status,
        last_collected_at=_utc_iso(account.get("last_sync_at")),
        # A failure says why; a success only which sections it skipped (missing permissions...).
        message=str(account.get("last_sync_message") or "")
        if status == "error"
        else skipped_note(str(account.get("last_sync_message") or "")),
        detail=_count_text(resources, "resource") if resources else "",
        collecting=progress is not None,
        progress=progress,
        # The demo account has nothing to discover; its data is reloaded as a sample.
        can_collect=not demo,
        enabled=bool(account.get("enabled")),
        demo=demo,
    )


@router.get("/api/topology/sources")
@scoped("list")
async def list_topology_sources_api(request: Request = None):  # type: ignore[assignment]
    """Everything that feeds the topology map, with its last collection:
    neighbor discovery of the inventory, the SSH collection of its route tables
    and configurations, Meraki organizations, Cato accounts, Cisco FMCs, Palo
    Alto Panoramas, Appgate SDP collectives, OPNsense firewalls, VMware vCenters and ESXi hosts and the AWS, Azure and GCP accounts
    of Cloud Visibility. Credentials are never included. A scoped caller gets
    the two inventory sources, counted over its inventory groups."""
    # Imported here: inventory_collection imports this module.
    from netcontrol.routes.inventory_collection import inventory_source

    scope = await request_scope(request)
    if scope.restricted:
        stats = await db.get_topology_link_stats(**await group_filter(request))
        return {"sources": [_neighbor_source(stats), await inventory_source(scope)]}
    newest: dict[int, dict] = {}
    for snapshot in await db.list_meraki_snapshots(limit=500):
        newest.setdefault(snapshot["org_ref"], snapshot)  # newest first
    sources = [_neighbor_source(await db.get_topology_link_stats()), await inventory_source()]
    sources.extend(_org_source(org, newest.get(org["id"])) for org in await db.list_meraki_orgs())
    for cloud in CLOUDS:
        sources.extend(
            _cloud_source({"provider": cloud.provider, **account})
            for account in await db.list_cloud_accounts(provider=cloud.provider)
        )
    return {"sources": sources}


# ── Node details and whole-map search ────────────────────────────────────────


@router.get("/api/sources/nodes")
@scoped("snapshot")
async def get_meraki_node_api(
    request: Request, org_ref: int = Query(), node_id: str = Query(min_length=1, max_length=300)
):
    """Detail sections for one Meraki node on the topology map (none for a
    scoped caller, whose map has no source nodes)."""
    snapshots = await latest_snapshots() if (await request_scope(request)).unrestricted else []
    for ref, snapshot in snapshots:
        if ref == org_ref:
            details = node_details(snapshot, node_id)
            if details:
                return details
    raise HTTPException(status_code=404, detail="Meraki node not found in the latest snapshot")


@router.get("/api/sources/subnets")
@scoped("list")
async def list_meraki_subnets_api(request: Request):
    """Subnets of the latest snapshots with the device that owns each one, for
    picking path endpoints by subnet, then the networks of inventory hosts
    (``org_ref`` ``INVENTORY_ORG_REF``, ``node_id`` the host id).
    ``(org_ref, node_id)`` references are resolved to nodes on the merged
    graph by the Topology page. A scoped caller gets those of the inventory
    hosts it can read."""
    scope = await request_scope(request)
    subnets: list[dict] = []
    for org_ref, entry in await _latest_entries() if scope.unrestricted else []:
        provider = str(entry["snapshot"].get("provider") or PROVIDER_MERAKI)
        subnets.extend({"org_ref": org_ref, "provider": provider, **subnet} for subnet in await _subnets_of(entry))
    subnets.extend(await _inventory_subnets(scope=scope))
    return {"subnets": subnets}


async def _cloud_reachability(
    cloud: _Cloud,
    source: str,
    destination: str,
    source_network: str,
    destination_network: str,
    protocol: str,
    port: int | None,
) -> dict:
    entries = dict(await _latest_entries())
    entry = entries.get(cloud.org_ref)
    if entry is None:
        return {
            "applies": False,
            "verdict": "unknown",
            "summary": f"No {cloud.label} account has been discovered.",
            "steps": [],
        }
    # Instances that are an appliance of a Meraki organization on the map.
    carriers: dict[str, VpnCarrier] = {}
    pairs = virtual_appliance_pairs([(ref, item["snapshot"]) for ref, item in entries.items()])
    for (cloud_ref, instance), (org_ref, node_id) in pairs.items():
        device = entries[org_ref]
        if cloud_ref != cloud.org_ref or str(device["snapshot"].get("provider") or PROVIDER_MERAKI) != PROVIDER_MERAKI:
            continue
        if device.get("subnets") is None:
            device["subnets"] = await asyncio.to_thread(subnet_index, device["snapshot"])
        # An AWS or GCP instance node is ``i:<instance id>``, an Azure VM ``vm:<id>``.
        key = instance.split(":", 1)[1] if ":" in instance else instance
        carriers[key] = VpnCarrier(device["snapshot"], node_id, device["subnets"])
    try:
        return entry["reachability"].check(
            source,
            destination,
            source_vpc=source_network,
            destination_vpc=destination_network,
            protocol=protocol,
            port=port,
            carriers=carriers,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/api/sources/aws/reachability")
@scoped("refused")
async def aws_reachability_api(
    request: Request,
    source: str = Query(min_length=1, max_length=64),
    destination: str = Query(min_length=1, max_length=64),
    source_vpc: str = Query(default="", max_length=64),
    destination_vpc: str = Query(default="", max_length=64),
    protocol: str = Query(default="", max_length=8),
    port: int | None = Query(default=None, ge=0, le=65535),
):
    """Whether AWS carries and permits traffic from ``source`` to
    ``destination`` (IP addresses or networks) and its replies: VPC and
    transit gateway route tables, VPC peerings, network ACLs and security
    groups of the latest discovery. ``*_vpc`` names the VPC of an address
    whose range exists in several. A route to an instance that is a Meraki
    vMX is followed on through that appliance's VPN."""
    await refuse_scoped(request)
    return await _cloud_reachability(
        _CLOUD_BY_PROVIDER[PROVIDER_AWS], source, destination, source_vpc, destination_vpc, protocol, port
    )


@router.get("/api/sources/azure/reachability")
@scoped("refused")
async def azure_reachability_api(
    request: Request,
    source: str = Query(min_length=1, max_length=64),
    destination: str = Query(min_length=1, max_length=64),
    source_vnet: str = Query(default="", max_length=300),
    destination_vnet: str = Query(default="", max_length=300),
    protocol: str = Query(default="", max_length=8),
    port: int | None = Query(default=None, ge=0, le=65535),
):
    """Whether Azure carries and permits traffic from ``source`` to
    ``destination`` (IP addresses or networks) and its replies: the effective
    routes of the subnets (VNet, peerings, gateways, route tables) and the
    network security groups of subnets and network interfaces of the latest
    discovery. ``*_vnet`` names the VNet (``subscription:group:name``) of an
    address whose range exists in several. A route to a virtual machine that
    is a Meraki vMX is followed on through that appliance's VPN."""
    await refuse_scoped(request)
    return await _cloud_reachability(
        _CLOUD_BY_PROVIDER[PROVIDER_AZURE], source, destination, source_vnet, destination_vnet, protocol, port
    )


@router.get("/api/sources/gcp/reachability")
@scoped("refused")
async def gcp_reachability_api(
    request: Request,
    source: str = Query(min_length=1, max_length=64),
    destination: str = Query(min_length=1, max_length=64),
    source_network: str = Query(default="", max_length=300),
    destination_network: str = Query(default="", max_length=300),
    protocol: str = Query(default="", max_length=8),
    port: int | None = Query(default=None, ge=0, le=65535),
):
    """Whether GCP carries and permits traffic from ``source`` to
    ``destination`` (IP addresses or networks) and its replies: the routes
    of the VPC networks (subnet routes, peerings, static routes, the dynamic
    routes Cloud Routers learn) and the VPC firewall rules of the latest
    discovery. ``*_network`` names the VPC network (``project:network``) of
    an address whose range exists in several. A route to an instance that
    is a Meraki vMX is followed on through that appliance's VPN."""
    await refuse_scoped(request)
    return await _cloud_reachability(
        _CLOUD_BY_PROVIDER[PROVIDER_GCP], source, destination, source_network, destination_network, protocol, port
    )


# ── Path trace ───────────────────────────────────────────────────────────────

# host id -> (key, {"block": forwarding block, "subnets": its subnet index
# rows}) of an inventory host; the key is (route snapshot id, config backup
# id, inventory group, group name, alias tables read at). A new route
# capture or backup gets a new id and new OPNsense alias tables a new read
# time, so a changed key rebuilds the host's entry and replaces the old one.
# Past the limit the hosts written longest ago are dropped. Every entry is
# the same for every caller; scope filtering happens on the graph before.
_HOST_FORWARDING_LIMIT = 5000
_HOST_FORWARDING: BoundedDict = BoundedDict(_HOST_FORWARDING_LIMIT)


def _parse_host_forwarding(jobs: list[tuple[int, dict, dict[str, Any]]]) -> dict[int, dict[str, Any]]:
    """``host id -> {"block", "subnets"}`` of each ``(host id, graph node,
    forwarding_for_host inputs)``: the CPU-bound config and route parsing,
    run off the event loop."""
    built: dict[int, dict[str, Any]] = {}
    for host_id, node, inputs in jobs:
        host = {"ip_address": node.get("ip") or "", "device_type": node.get("device_type") or ""}
        block = forwarding_for_host(
            host,
            inputs["aliases"],
            inputs["capture"],
            inputs["interfaces"],
            config_backup=inputs["backup"],
            alias_tables=inputs["alias_tables"],
        )
        built[host_id] = {
            "block": block,
            "subnets": subnets_for_host(node, block),
            "capture": str(inputs["capture"].get("captured_at") or "") if inputs["capture"] else None,
        }
    return built


async def _inventory_forwarding(nodes: list[dict]) -> dict[int, dict[str, Any]]:
    """``host id -> {"block", "subnets"}`` for every inventory host on the
    graph: its forwarding block, from its interfaces, addresses, latest SSH
    route capture, latest successful configuration backup and, for an
    OPNsense firewall, its collected alias tables (bulk queries), and the
    subnet index rows of its networks. Only the ids of the captures and
    backups are read for every host; their text only for the hosts whose
    cached entry is missing or out of date."""
    hosts = {n["id"]: n for n in nodes if isinstance(n.get("id"), int) and n.get("in_inventory", True)}
    if not hosts:
        return {}
    capture_ids = await db.get_latest_route_snapshot_ids_for_hosts(list(hosts))
    backup_ids = await db.get_latest_config_backup_ids_for_hosts(list(hosts))
    table_versions = await db.get_opnsense_alias_table_versions(list(hosts))

    def key_of(host_id: int, capture_id: Any, backup_id: Any) -> tuple:
        node = hosts[host_id]
        return (
            capture_id,
            backup_id,
            node.get("group_id"),
            str(node.get("group_name") or ""),
            table_versions.get(host_id, ""),
        )

    entries: dict[int, dict[str, Any]] = {}
    missing: list[int] = []
    for host_id in hosts:
        cached = _HOST_FORWARDING.get(host_id)
        if cached is not None and cached[0] == key_of(host_id, capture_ids.get(host_id), backup_ids.get(host_id)):
            entries[host_id] = cached[1]
        else:
            missing.append(host_id)
    if missing:
        captures = await db.get_latest_route_snapshots_for_hosts(missing)
        backups = await db.get_latest_config_texts_for_hosts(missing)
        aliases: dict[int, list[str]] = {}
        for row in await db.get_ip_aliases_for_hosts(missing):
            aliases.setdefault(int(row["host_id"]), []).append(str(row.get("ip_address") or ""))
        interfaces = await db.get_interface_inventory_for_hosts(missing)
        # The OPNsense alias tables, only of the hosts that have them.
        tables = await db.get_opnsense_alias_tables([h for h in missing if h in table_versions])
        jobs = [
            (
                host_id,
                hosts[host_id],
                {
                    "aliases": aliases.get(host_id, []),
                    "capture": captures.get(host_id),
                    "interfaces": interfaces.get(host_id, []),
                    "backup": backups.get(host_id),
                    "alias_tables": (tables.get(host_id) or {}).get("tables"),
                },
            )
            for host_id in missing
        ]
        built = await asyncio.to_thread(_parse_host_forwarding, jobs)
        for host_id, entry in built.items():
            # Keyed by the rows actually parsed: a capture or backup written
            # after the id read gets its own key on the next call.
            key = key_of(
                host_id,
                (captures.get(host_id) or {}).get("id"),
                (backups.get(host_id) or {}).get("id"),
            )
            _HOST_FORWARDING[host_id] = (key, entry)
            entries[host_id] = entry
    return {host_id: entries[host_id] for host_id in hosts if host_id in entries}


async def _inventory_subnets(nodes: list[dict] | None = None, scope: ObjectScope | None = None) -> list[dict[str, Any]]:
    """The subnet index rows of every inventory host on ``nodes`` (the whole
    map ``scope`` sees when not given): its VLAN interfaces, connected
    networks and static routes, under ``INVENTORY_ORG_REF``."""
    if nodes is None:
        from netcontrol.routes.topology import topology_graph

        nodes = (await topology_graph(None, scope)).get("nodes") or []
    return [row for entry in (await _inventory_forwarding(nodes)).values() for row in entry["subnets"]]


async def _trace_sources(scope: ObjectScope | None = None) -> dict[str, Any]:
    """What a path trace reads over the whole map (every group): the graph,
    the latest snapshot and cloud engine of every source, their subnets and
    the forwarding block of every inventory host. A scoped ``scope`` confines
    it to the map that caller sees: the hosts of its inventory groups and
    their neighbors, no source snapshots or cloud engines, so a trace stops
    where it leaves those hosts."""
    from netcontrol.routes.topology import topology_graph

    graph = await topology_graph(None, scope)
    entries = await _latest_entries() if scope is None or scope.unrestricted else []
    subnets: list[dict] = []
    for org_ref, entry in entries:
        provider = str(entry["snapshot"].get("provider") or PROVIDER_MERAKI)
        subnets.extend({"org_ref": org_ref, "provider": provider, **subnet} for subnet in await _subnets_of(entry))
    hosts = await _inventory_forwarding(graph.get("nodes") or [])
    # The inventory hosts' networks, from the same blocks the tracer reads.
    subnets.extend(row for entry in hosts.values() for row in entry["subnets"])
    snapshots = {org_ref: entry["snapshot"] for org_ref, entry in entries}
    return {
        "graph": graph,
        "snapshots": snapshots,
        "clouds": {
            org_ref: entry["reachability"] for org_ref, entry in entries if entry.get("reachability") is not None
        },
        "host_forwarding": {host_id: entry["block"] for host_id, entry in hosts.items()},
        "route_captures": {
            host_id: entry["capture"] for host_id, entry in hosts.items() if entry.get("capture") is not None
        },
        "subnets": subnets,
        "placements": await _placements(graph, snapshots),
    }


async def _placements(graph: dict, snapshots: dict[int, dict]) -> dict[Any, dict]:
    """Where the Meraki client tables place the devices whose own network
    sits behind a public address a Meraki device answers on
    (``pathtrace.placement``)."""
    networks = trace_placement.networks_to_read(snapshots)
    if not networks:
        return {}
    rows = await db.list_described_meraki_clients(networks)
    return trace_placement.placements(graph, snapshots, rows)


def _tracer_of(sources: dict[str, Any]) -> Callable[[], Tracer]:
    return lambda: Tracer(
        sources["graph"],
        sources["snapshots"],
        sources["clouds"],
        sources["host_forwarding"],
        sources["subnets"],
        placements=sources.get("placements"),
    )


async def _path_tracer(scope: ObjectScope | None = None) -> Callable[[], Tracer]:
    """Gather what a path trace needs over the whole map (every group; what a
    scoped ``scope`` sees) and return a builder of the ``Tracer``. Building
    it indexes the whole map, so callers run the builder off the event loop."""
    return _tracer_of(await _trace_sources(scope))


async def _offline_clouds(clouds: dict[int, Any]) -> dict[int, dict[str, Any]]:
    """The discovered rows behind each cloud engine in ``clouds``, which an
    export carries to rebuild the engine (``pathtrace.offline.build``)."""
    rows: dict[int, dict[str, Any]] = {}
    for cloud in CLOUDS:
        if cloud.org_ref not in clouds:
            continue
        wanted = {account["id"] for account in await _discovered_accounts(cloud)}
        resources, connections = await _cloud_rows(cloud, wanted)
        rows[cloud.org_ref] = {"provider": cloud.provider, "resources": resources, "connections": connections}
    return rows


# How long the address of an application's domain is looked up for.
_APP_LOOKUP_TIMEOUT = 3.0


@dataclass(frozen=True)
class _Lookup:
    """What DNS answered for a name: every address, the one to trace first,
    and the canonical name when it is another name (``""``: none)."""

    addresses: tuple[str, ...] = ()
    canonical: str = ""

    @property
    def address(self) -> str:
        return self.addresses[0] if self.addresses else ""


async def _app_address(domain: str, version: int) -> _Lookup:
    """The addresses ``domain`` resolves to, those of IP ``version`` first
    when it has one (else IPv4 ones), none when it cannot be looked up in
    ``_APP_LOOKUP_TIMEOUT`` seconds. Only a DNS query: nothing connects."""
    loop = asyncio.get_running_loop()
    try:
        infos = await asyncio.wait_for(
            loop.getaddrinfo(domain, None, type=socket.SOCK_STREAM, flags=socket.AI_CANONNAME),
            timeout=_APP_LOOKUP_TIMEOUT,
        )
    except (OSError, TimeoutError, UnicodeError) as exc:
        LOGGER.debug("path trace: %s could not be looked up: %s", domain, type(exc).__name__)
        return _Lookup()
    found = list(dict.fromkeys(str(info[4][0]) for info in infos if info and info[4]))
    v4 = [a for a in found if ":" not in a]
    v6 = [a for a in found if ":" in a]
    ordered = (v6 + v4) if version == 6 else (v4 + v6)
    canonical = next((str(info[3]).rstrip(".") for info in infos if info and info[3]), "")
    if canonical.lower() == domain.rstrip(".").lower():
        canonical = ""
    return _Lookup(tuple(ordered), canonical)


def _lookup_result(tracer: Tracer, domain: str, found: _Lookup, result: dict[str, Any]) -> dict[str, Any]:
    """The ``lookup`` of a trace result: what ``domain`` resolved to and the
    collected cloud resources that own the traced address, and the Azure DNS
    records that set the name."""
    owners, note = [], f"{domain} could not be looked up."
    reached = (result.get("destination") or {}).get("node")

    def ended_at(adapter: Any, row: dict) -> bool:
        """Whether the trace ended at ``row`` or in its VPC or VNet."""
        network = name_owner.network_of(row["meta"])
        nodes = (adapter.node_of(network), adapter.instance_node(row["rid"]))
        return reached is not None and any(tracer.graph_of.get((adapter.org_ref, n)) == reached for n in nodes)

    if found.address:
        owners = name_owner.owners(
            tracer.clouds.values(),
            found.address,
            (found.canonical, domain),
            ended_at,
        )
        note = "" if owners else name_owner.not_owned(found.address)
    return {
        "name": domain,
        "addresses": list(found.addresses),
        "canonical_name": found.canonical or None,
        "address": found.address or None,
        "owners": owners,
        "note": note,
        "dns": name_owner.dns_records(tracer.clouds.values(), domain, found.addresses),
    }


async def trace_flow(
    tracer: Tracer,
    source: str,
    destination: str | None,
    *,
    source_node: str | None = None,
    destination_node: str | None = None,
    protocol: str = "",
    port: int | None = None,
    destination_app: str | None = None,
    source_user: str | None = None,
) -> tuple[dict[str, Any], str]:
    """Trace one flow with ``tracer``, the domain of ``destination_app``
    looked up when no ``destination`` is given: the result and the address
    traced to. A looked-up name adds ``lookup`` to the result
    (``_lookup_result``). Raises ``ValueError`` as ``Tracer.trace`` does."""
    address = destination or ""
    domain, found = "", _Lookup()
    if destination_app is not None and not address:
        target = tracer.app_target(destination_app)
        source_net = net(source)
        if target.domain and source_net is not None:
            domain = target.domain
            found = await _app_address(domain, source_net.version)
            address = found.address
    result = await asyncio.to_thread(
        tracer.trace,
        source,
        address,
        source_node=_graph_node_id(source_node),
        destination_node=_graph_node_id(destination_node),
        protocol=protocol,
        port=port,
        destination_app=destination_app,
        source_user=source_user or None,
    )
    if domain:
        result["lookup"] = await asyncio.to_thread(_lookup_result, tracer, domain, found, result)
    return result, address


@router.get("/api/topology/path")
@scoped("trace")
async def topology_path_api(
    request: Request,
    source: str = Query(min_length=1, max_length=253),
    destination: str | None = Query(default=None, min_length=1, max_length=253),
    source_node: str | None = Query(default=None, max_length=300),
    destination_node: str | None = Query(default=None, max_length=300),
    protocol: str = Query(default="", max_length=8),
    port: int | None = Query(default=None, ge=0, le=65535),
    destination_app: str | None = Query(default=None, min_length=1, max_length=trace_apps.MAX_LENGTH),
    source_user: str | None = Query(default=None, max_length=256),
    as_of: str | None = Query(default=None, max_length=40),
):
    """Trace a flow from ``source`` to ``destination`` (IP addresses or
    networks, or the DNS name a cloud collector reported for a managed
    service with its addresses) hop by hop across every device on the map, and its replies:
    at each device the NAT rules, rule sets, route lookup and link it meets,
    in the order the device applies them, and whether routing is asymmetric.
    ``source_node`` / ``destination_node`` name the graph nodes that own the
    ends when the page knows them. ``protocol`` is ``tcp``, ``udp``, ``icmp``
    or empty (any traffic).

    ``destination_app`` asks about an internet application or domain
    (``pathtrace.apps``): rules that name applications, categories or
    domains are decided against it, and the result carries what it was
    taken for (``destination_app``). ``destination`` is then optional: the
    domain is looked up (``_app_address``), and when no address is found
    the flow goes to an internet address that is not known. A looked-up
    name adds ``lookup``: every address it resolved to, its canonical name,
    the collected cloud resources that own the traced address, or why
    none may, and the collected Azure DNS records that set the name (none of
    these for a scoped caller or an ``as_of`` trace, which read no cloud
    collection).

    ``source_user`` names the user the flow is from, a name or an e-mail
    (``pathtrace.source_user``: trimmed, at most 128 characters, no control
    characters, else HTTP 400): rules that name users or users groups are
    decided for that user in the request, and the result carries it
    (``source_user``). Empty or absent, a flow from the address of a user
    connected to Cato is that user's to Cato's rules: ``source_user`` names
    them, and ``source_user_from`` is ``connection``.

    Equal-cost routes are each followed (``paths`` of a direction), and
    ``routes.path_details`` adds the switch port of each end (``access``)
    and the interface state of each hop (``interfaces``).

    A cloud service's DNS name takes precedence when its address was also
    collected. Otherwise ``source`` or ``destination`` may name a virtual machine
    of a vSphere source or a Hyper-V server: the trace runs from or to the
    address its guest reports (HTTP 400 when it reports none, or when several
    machines carry the name). An end that is a virtual machine, by name or by
    address, carries ``virtual_machine``: its name, state, addresses, the
    host it runs on (``host``, and ``host_node``: that host's map node) and
    ``text``, the same in a sentence. Not for a scoped caller or an ``as_of``
    trace.

    ``as_of`` (ISO 8601, in the past) traces with the route tables,
    configuration backups and collections kept from then
    (``routes.past_paths``); the result carries it, and no ``access``,
    ``interfaces`` or firewall log evidence, which are today's.

    A scoped caller traces over the map it sees (``_trace_sources``)."""
    if protocol.strip().lower() not in ("", "any", "all", *PATH_PROTOCOLS):
        raise HTTPException(status_code=400, detail=f"protocol must be one of {', '.join(PATH_PROTOCOLS)}")
    if destination is None and destination_app is None:
        raise HTTPException(status_code=400, detail="destination or destination_app is required")
    try:
        user = clean_source_user(source_user)
        moment = parse_as_of(as_of)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    scope = await request_scope(request)
    past = await past_tracer(moment, scope) if moment is not None else None
    make_tracer = past.make_tracer if past is not None else await _path_tracer(scope)
    machines: dict[str, dict[str, Any]] = {}
    try:
        # Building the indexes and walking a large map is CPU-bound.
        tracer = await asyncio.to_thread(make_tracer)
        if past is None and scope.unrestricted:
            # Leave service names intact so the tracer can select their network.
            def is_service_name(name: str) -> bool:
                return any(cloud.services.named(name) for cloud in tracer.clouds.values())

            source, destination, machines = await resolve_virtual_ends(
                source, destination, is_service_name=is_service_name
            )
        result, address = await trace_flow(
            tracer,
            source,
            destination,
            source_node=source_node,
            destination_node=destination_node,
            protocol=protocol,
            port=port,
            destination_app=destination_app,
            source_user=user,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if past is not None:
        return past.describe(result)
    if not scope.unrestricted and result.get("lookup"):
        forget_clouds(result["lookup"])
    # The access port of each end and the state of each hop's interfaces,
    # then the live pass / block evidence of the OPNsense firewalls it
    # passes (server-side only: never part of an offline export).
    result = await attach_path_details(attach_virtual_machines(result, machines), tracer, request)
    return await attach_trace_evidence(result, source, address, protocol, port)


@router.get("/api/topology/path/failure")
@scoped("refused")
async def topology_path_failure_api(
    request: Request,
    source: str = Query(min_length=1, max_length=253),
    destination: str = Query(min_length=1, max_length=253),
    source_node: str | None = Query(default=None, max_length=300),
    destination_node: str | None = Query(default=None, max_length=300),
    protocol: str = Query(default="", max_length=8),
    port: int | None = Query(default=None, ge=0, le=65535),
    device: list[str] = Query(default=[]),
    link: list[str] = Query(default=[]),
    interface: list[str] = Query(default=[]),
    member: list[str] = Query(default=[]),
    site: list[int] = Query(default=[]),
    circuit: list[int] = Query(default=[]),
):
    """Trace a flow as if devices, links, interfaces or stack members were
    down (``pathtrace.failure``): ``device`` (graph node ids), ``link`` (link
    ids of the map), ``interface`` (``<node id>|<interface name>``) and
    ``member`` (``<node id>|<stack member number>``: the ports of that
    member, not the whole stack), up to four in all, failed together. A
    ``site`` (its id) is every device placed at it and the interface of each
    circuit termination there; a ``circuit`` (its id) is the interface each
    of its terminations names. Each counts as one of the four, and one tied
    to nothing on the map answers 400. The flow is given as for
    ``/api/topology/path`` (addresses or networks; no application, user or
    past date).

    Answers ``result``: ``not_affected``, ``survives``, ``survives_in_part``,
    ``blocked`` (another path is shown and a rule on it blocks the flow),
    ``lost`` or ``unknown``, with ``label``, ``summary``, the result of the
    ``request`` and of the ``reply``, the ``rules`` the new path rests on,
    the trace now (``present``) and the trace after the failure
    (``simulated``; ``null`` when the flow is not affected). ``outcomes``
    lists the alternatives if tracking or the far end of a link could
    change the answer. Takeovers inside a site are followed from the stored
    routing state: a port channel that keeps a member, a VLAN that spanning
    tree still joins, an HSRP or VRRP address that moves to a member that is
    healthy now, a stack that keeps a member and a firewall pair whose
    standby is ready and in sync. ``oldest_capture`` dates the oldest route,
    configuration or routing state used when a date is available.

    It reads what is stored: route tables, configuration backups and routing
    state captures. Nothing is sent to a device and nothing is saved. A pick
    that is not on the map, none, or more than four answer 400. Refused
    (403) to a caller limited to some inventory groups: the simulation reads
    the whole map."""
    if protocol.strip().lower() not in ("", "any", "all", *PATH_PROTOCOLS):
        raise HTTPException(status_code=400, detail=f"protocol must be one of {', '.join(PATH_PROTOCOLS)}")
    await refuse_scoped(request)
    ends = (net(source), net(destination))
    if any(address is None or address.version != 4 for address in ends):
        raise HTTPException(status_code=400, detail="Give an IPv4 address or network for each end of the flow.")
    try:
        sources = await _trace_sources()
        picks = await resolve_picks(request, sources, device, link, interface, member, site, circuit)
        return await simulate_flow(
            sources,
            picks.failures,
            source,
            destination,
            source_node=_graph_node_id(source_node),
            destination_node=_graph_node_id(destination_node),
            protocol=protocol,
            port=port,
        )
    except PickError as exc:
        raise HTTPException(status_code=400, detail=exc.args[0]) from exc


@router.get("/api/topology/failure/impact")
@scoped("list")
async def topology_failure_impact_api(
    request: Request,
    device: list[str] = Query(default=[]),
    link: list[str] = Query(default=[]),
    interface: list[str] = Query(default=[]),
    member: list[str] = Query(default=[]),
    site: list[int] = Query(default=[]),
    circuit: list[int] = Query(default=[]),
):
    """What a simulated failure affects. The picks are those of
    ``/api/topology/path/failure`` (``device``, ``link``, ``interface``,
    ``member``, ``site``, ``circuit``; up to four, failed together).

    Answers ``failed`` (a site or a circuit once, with its ``parts``) and
    four lists, each row with its state now (``before``) and with the
    failure (``after``):

    - ``saved_paths``: how many were ``checked`` and are ``not_affected``,
      and the ``affected`` ones with the result of the simulation
      (``survives``, ``survives_in_part``, ``blocked``, ``lost``,
      ``unknown``, or ``ends_at_failed`` for a path whose own end is failed)
      and, as ``map``, the devices and links it passes now (``present``) and
      with the failure (``simulated``)
    - ``services``: those with a member that goes down, with their status by
      the service rule, their ``sla`` targets, whether time down counts
      against one (``sla_at_risk``) and whether a backup takes over
      (``summary``)
    - ``sites``: those with a device that goes down or is cut off
    - ``devices``: those that are ``down`` (failed) or ``unreachable`` (no
      link of the map joins them to the rest any longer)

    ``left_out`` says what is not listed. A caller limited to some inventory
    groups is answered over the map it sees: no saved paths
    (``saved_paths.available`` false), only devices, sites and services it
    may read, ``unknown`` where a device loses every link it can see, and a
    site or circuit only when it may read all of it (else 404). Services
    need the ``monitoring`` feature, a circuit pick ``circuits``.

    It reads what is stored; nothing is sent to a device and nothing is
    saved. A pick that is not on the map, none, or more than four answer
    400."""
    scope = await request_scope(request)
    try:
        sources = await _trace_sources(scope)
        picks = await resolve_picks(request, sources, device, link, interface, member, site, circuit)
        return await failure_impact_report(request, sources, picks)
    except PickError as exc:
        raise HTTPException(status_code=400, detail=exc.args[0]) from exc


@router.get("/api/topology/failure/single-points")
@scoped("list")
async def topology_single_points_api(request: Request):
    """The single points of failure: each device, link and circuit of the
    map whose loss alone cuts off a saved path, a service or devices
    (``netcontrol.single_points``). The check runs in the background
    (``POST`` starts it); this answers where it stands and the newest list.

    - ``running``: the run in progress with ``done``, ``total`` and
      ``phase``, who started it and whether it was asked to stop; ``null``
      when none runs
    - ``last``: the newest run, whatever its end (``done``, ``cancelled``,
      ``incomplete`` at the time limit, ``interrupted`` by a server stop,
      ``failed``)
    - ``report``: the newest list, with the run it is from. ``single_points``
      is worst first: by the services that would go down, then the saved
      paths that would be cut, then the devices that would be cut off. Each
      row has its ``pick`` for ``/api/topology/failure/impact``, which gives
      the full detail, and ``watch``: ``lost_backup`` (it was redundant in
      an earlier run), ``since``, whether its alert is open (``alerted``)
      and who ``accepted`` it as known, when and why (``null``: nobody).
      ``undecided`` lists what cuts nothing off for certain
      while a saved path or a service could not be decided, and
      ``not_checked`` what a run that was cancelled or met the time limit
      had not looked at in full: ``counts.redundant`` holds neither.
      ``left_out`` says what else was not checked

    A caller limited to some inventory groups has none (``available``
    false): the check reads the whole map. Service names need the
    ``monitoring`` feature and circuits ``circuits``."""
    if (await request_scope(request)).restricted:
        return {"available": False, "running": None, "last": None, "report": None}
    return await single_points_status(request)


@router.post("/api/topology/failure/single-points", status_code=202)
@scoped("refused")
async def start_topology_single_points_api(request: Request):
    """Start the single point of failure check in the background and answer
    its ``run``. It fails every device, every link that is up and every
    circuit tied to a device of the map, one at a time, over what is stored:
    nothing is sent to a device. One run at a time: 409 while one is in
    progress. It ends by itself at the time limit, with what it had not
    reached listed as not checked. Needs ``topology.write``; refused (403)
    to a caller limited to some inventory groups."""
    await refuse_scoped(request)
    return await start_single_points(request, _trace_sources)


@router.post("/api/topology/failure/single-points/cancel")
@scoped("refused")
async def cancel_topology_single_points_api(request: Request):
    """Ask the check in progress to stop: it does within a few seconds and
    keeps what it has finished, with the rest listed as not checked. For the
    user who started it or an administrator (else 403); 409 when none runs."""
    await refuse_scoped(request)
    return await cancel_single_points(request)


@router.put("/api/topology/failure/single-points/schedule", dependencies=[Depends(admin_session)])
@scoped("admin")
async def update_topology_single_points_schedule_api(body: SinglePointScheduleUpdate, request: Request):
    """Set whether the single point of failure check runs by itself and how
    often (``enabled``, ``interval_hours`` from 1 to 168; default off, 24).
    Administrators only. The setting is read back in ``schedule`` of the
    ``GET``. A scheduled run checks services and circuits, is listed as
    started by ``schedule``, and alerts like any other run."""
    # Saved as auth setting "single_point_schedule" and loaded at start
    # (``_load_persisted_security_settings``); the loop wakes to apply it.
    cfg = state._sanitize_single_point_schedule_config(
        {**state.SINGLE_POINT_SCHEDULE_CONFIG, **body.model_dump(exclude_none=True)}
    )
    state.SINGLE_POINT_SCHEDULE_CONFIG = cfg
    await db.set_auth_setting("single_point_schedule", cfg)
    wake_single_points_schedule()
    await _audit(
        "topology",
        "single_points.schedule_updated",
        user=_session_user(request),
        detail=f"enabled={cfg['enabled']},interval_hours={cfg['interval_hours']}",
        correlation_id=_corr_id(request),
    )
    return {"ok": True, "schedule": cfg}


@router.post("/api/topology/failure/single-points/accepted")
@scoped("refused")
async def accept_topology_single_point_api(body: SinglePointAccept, request: Request):
    """Accept a single point of failure as known, with the reason: its open
    alert is closed with no notice, and none is raised while it stays a
    single point. The acceptance ends by itself when the check finds it has
    a backup again. ``kind`` and ``id`` are those of its row in the list;
    404 when the check does not hold it as a single point. Needs
    ``topology.write``; refused (403) to a caller limited to some inventory
    groups."""
    await refuse_scoped(request)
    return await accept_single_point(request, body.kind, str(body.id), body.reason)


@router.delete("/api/topology/failure/single-points/accepted")
@scoped("refused")
async def unaccept_topology_single_point_api(
    request: Request,
    kind: Literal["device", "link", "circuit"] = Query(...),
    ref: str = Query(..., alias="id", min_length=1, max_length=400),
):
    """Take the acceptance of a single point of failure back. One that had
    lost its backup raises its alert again at the next run. 404 when it is
    not accepted. Needs ``topology.write``; refused (403) to a caller
    limited to some inventory groups."""
    await refuse_scoped(request)
    return await unaccept_single_point(request, kind, ref)


@router.get("/api/topology/path/apps")
@scoped("list")
async def topology_path_apps_api(
    request: Request,
    q: str = Query(default="", max_length=trace_apps.MAX_LENGTH),
    limit: int = Query(default=20, ge=1, le=50),
):
    """Applications, categories and domains a path trace can be asked about
    by name (``destination_app``) whose name holds ``q``, those it starts
    with first: from the collected catalogs (Cato's application catalog and
    custom applications) and every one the rules of the latest snapshots
    name. A scoped caller, whose traces read no source snapshot, gets none."""
    if (await request_scope(request)).restricted:
        return {"items": []}
    snapshots = [snapshot for _org_ref, snapshot in await latest_snapshots()]
    return {"items": trace_apps.suggest(trace_apps.names(snapshots), q, limit)}


@router.get("/api/topology/path/users")
@scoped("list")
async def topology_path_users_api(
    request: Request,
    q: str = Query(default="", max_length=MAX_SOURCE_USER_CHARS),
    limit: int = Query(default=20, ge=1, le=50),
):
    """Remote access users a path trace can be asked about by name
    (``source_user``) whose name, e-mail address or device holds ``q``,
    those it starts with first: every user the sources know, connected now
    or not (``connected``). Only a connected one has an address of its own to
    trace from. A scoped caller, whose traces read no source snapshot, gets
    none."""
    if (await request_scope(request)).restricted:
        return {"items": []}
    return {"items": find_users(await latest_snapshots(), q, limit)}


def _reachability_file(
    report: dict[str, Any], fmt: str, verdict: str | None, source: str = "", source_user: str = ""
) -> Response:
    """The rows of a sweep report as a CSV or, for ``xlsx``, a workbook whose
    columns fit their text, with a **Summary** tab of the counts by verdict, a
    tab of every row and one per verdict; the CSV has the same summary after
    its rows, under an empty line. ``verdict`` names the file after the rows
    kept (and makes them one tab); the summary still counts the whole sweep.
    A typed ``source`` names the file ``reachability-from-<source>-to-...``,
    and a ``source_user`` adds ``-as-<user>`` after the traffic.

    A list of networks (``mode`` ``list``) has the ``LIST_COLUMNS`` only, on
    one **Networks** tab and with no summary, in ``networks-<count>``."""
    listed = report.get("mode") == "list"
    columns = reach_sweep.LIST_COLUMNS if listed else reach_sweep.CSV_COLUMNS
    summary: list[list[Any]] = [] if listed else reach_sweep.summary_rows(report["counts"], report["notes"])
    if fmt == "xlsx":
        sheets: list[xlsx.Sheet] = [] if listed else [xlsx.Sheet("Summary", reach_sweep.SUMMARY_COLUMNS, summary)]
        groups = [("Networks", report["rows"])] if listed else reach_sweep.sheet_groups(report["rows"], verdict)
        sheets.extend(
            xlsx.Sheet(title, columns, [reach_sweep.sheet_row(row, columns) for row in rows]) for title, rows in groups
        )
        payload = xlsx.workbook_of(sheets)
        media_type = xlsx.XLSX_MEDIA_TYPE
    else:
        output = io.StringIO()
        writer = csv.writer(output)
        writer.writerow(columns)
        writer.writerows(reach_sweep.csv_row(row, columns) for row in report["rows"])
        if summary:
            writer.writerow([])
            writer.writerow(reach_sweep.SUMMARY_COLUMNS)
            writer.writerows(summary)
        payload = output.getvalue().encode("utf-8")
        media_type = "text/csv; charset=utf-8"
    if listed:
        name = f"networks-{len(report['rows'])}"
    else:
        target = "matrix" if report["destination"] is None else report["destination"]["address"]
        route = f"from-{source}-to-{target}" if source else target
        name = (
            f"reachability-{route}-{report['traffic']}"
            + (f"-as-{source_user}" if source_user else "")
            + (f"-{verdict}" if verdict else "")
        )
    stem = re.sub(r"[^A-Za-z0-9._-]+", "_", name).strip("_")
    return Response(
        content=payload,
        media_type=media_type,
        headers={
            "Content-Disposition": f'attachment; filename="{stem}.{fmt}"',
            "Cache-Control": "private, no-store",
        },
    )


def _named_subnets(found: dict[str, Any]) -> list[dict[str, Any]]:
    """The subnet index rows of ``_trace_sources`` with their source's name
    (``org_name``; the inventory's is **Inventory**)."""
    org_names = {
        org_ref: str((snapshot.get("org") or {}).get("name") or "") for org_ref, snapshot in found["snapshots"].items()
    }
    org_names[INVENTORY_ORG_REF] = "Inventory"
    return [{**row, "org_name": org_names.get(row["org_ref"], "")} for row in found["subnets"]]


@router.get("/api/topology/reachability")
@scoped("trace")
async def topology_reachability_api(
    request: Request,
    destination: str = Query(default="", max_length=64),
    destination_node: str | None = Query(default=None, max_length=300),
    destination_org_ref: int | None = Query(default=None),
    destination_node_id: str | None = Query(default=None, max_length=300),
    source: str = Query(default="", max_length=64),
    source_node: str | None = Query(default=None, max_length=300),
    source_org_ref: int | None = Query(default=None),
    source_node_id: str | None = Query(default=None, max_length=300),
    list_only: str = Query(default="", max_length=8, alias="list"),
    protocol: str = Query(default="", max_length=8),
    port: int | None = Query(default=None, ge=0, le=65535),
    sources: str | None = Query(default=None, max_length=2000),
    providers: str | None = Query(default=None, max_length=200),
    kinds: str | None = Query(default=None, max_length=200),
    vlans: str | None = Query(default=None, max_length=1000),
    name: str | None = Query(default=None, max_length=1000),
    exclude: str | None = Query(default=None, max_length=1000),
    sites: str | None = Query(default=None, max_length=1000),
    within: str | None = Query(default=None, max_length=2000),
    overlaps: str | None = Query(default=None, max_length=2000),
    in_vpn: str | None = Query(default=None, max_length=8),
    to_sources: str | None = Query(default=None, max_length=2000),
    to_providers: str | None = Query(default=None, max_length=200),
    to_kinds: str | None = Query(default=None, max_length=200),
    to_vlans: str | None = Query(default=None, max_length=1000),
    to_name: str | None = Query(default=None, max_length=1000),
    to_exclude: str | None = Query(default=None, max_length=1000),
    to_sites: str | None = Query(default=None, max_length=1000),
    to_within: str | None = Query(default=None, max_length=2000),
    to_overlaps: str | None = Query(default=None, max_length=2000),
    to_in_vpn: str | None = Query(default=None, max_length=8),
    format: str = Query(default="json", pattern="^(json|csv|xlsx)$"),
    verdict: str | None = Query(default=None, max_length=16),
    source_user: str | None = Query(default=None, max_length=256),
):
    """Trace one flow to ``destination`` from every source network of the
    whole map the filters keep (``netcontrol.integrations.pathtrace.sweep``),
    and report each one's verdict and what decided it, as JSON or, with
    ``format=csv`` or ``format=xlsx``, as a CSV or spreadsheet attachment
    (the spreadsheet's columns fit their text). A file download with
    ``verdict`` keeps only the rows of that verdict, as the page shows them.

    ``destination_node`` is the graph node that owns the destination, as for
    ``/api/topology/path``; ``destination_org_ref`` + ``destination_node_id``
    name it by the snapshot node of a picked subnet instead.

    With ``destination`` empty the sweep is a matrix: the ``to_*`` filters
    (the same as the source ones) pick the destination networks from the
    same index, and every source network is traced to every destination
    network of the same IP family that it does not overlap. More than
    ``MAX_ROWS`` traces is refused with their ``count``: narrow the
    filters.

    A typed ``source`` (an IP address or network) replaces the source
    filters: it is traced to ``destination``, or to every destination
    network of a matrix. ``source_node`` / ``source_org_ref`` +
    ``source_node_id`` name its owner, as the destination's do.

    ``source_user`` is the user every request is traced as, as for
    ``/api/topology/path`` (``pathtrace.source_user``: trimmed, at most 128
    characters, no control characters, else HTTP 400); the JSON then
    carries it (``source_user``) and a download's name ends ``-as-<user>``.
    Empty or absent, each request from a connected Cato user's address is
    that user's, as there.

    ``list=1`` lists the networks the source filters keep without tracing
    them (``mode`` ``list``): ``source``, its owner, the ``to_*`` filters,
    ``protocol``, ``port``, ``source_user`` and ``verdict`` are ignored, and
    so is the limit."""
    try:
        listing = reach_sweep.parse_flag(list_only, "list") is True
        # Nothing is traced in a list, so no user is asked about.
        user = "" if listing else clean_source_user(source_user)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if listing:
        # Nothing is traced: what picks a source or a destination is ignored.
        source, source_node, source_org_ref, source_node_id, protocol, port, verdict = (
            "",
            None,
            None,
            None,
            "",
            None,
            None,
        )
        destination_node, destination_org_ref, destination_node_id = None, None, None
        to_sources = to_providers = to_kinds = to_vlans = to_name = to_exclude = None
        to_sites = to_within = to_overlaps = to_in_vpn = None
    if protocol.strip().lower() not in ("", "any", "all", *PATH_PROTOCOLS):
        raise HTTPException(status_code=400, detail=f"protocol must be one of {', '.join(PATH_PROTOCOLS)}")
    verdict = (verdict or "").strip().lower() or None
    if verdict is not None and verdict not in reach_sweep.VERDICTS:
        raise HTTPException(status_code=400, detail=f"verdict must be one of {', '.join(reach_sweep.VERDICTS)}")
    destination = destination.strip()
    source = source.strip()
    source_values = {
        "sources": sources,
        "providers": providers,
        "kinds": kinds,
        "vlans": vlans,
        "name": name,
        "exclude": exclude,
        "sites": sites,
        "within": within,
        "overlaps": overlaps,
        "in_vpn": in_vpn,
    }
    if source and any(str(value or "").strip() for value in source_values.values()):
        raise HTTPException(
            status_code=400,
            detail="the source filters pick the source networks; leave source empty to trace one source",
        )
    if not source and (
        str(source_node or "").strip() or source_org_ref is not None or str(source_node_id or "").strip()
    ):
        raise HTTPException(
            status_code=400,
            detail=(
                "source_node, source_org_ref and source_node_id name the owner of one source; "
                "leave them empty when the source filters pick the source networks"
            ),
        )
    to_values = {
        "sources": to_sources,
        "providers": to_providers,
        "kinds": to_kinds,
        "vlans": to_vlans,
        "name": to_name,
        "exclude": to_exclude,
        "sites": to_sites,
        "within": to_within,
        "overlaps": to_overlaps,
        "in_vpn": to_in_vpn,
    }
    matrix = not destination and not listing
    if not matrix and any(str(value or "").strip() for value in to_values.values()):
        raise HTTPException(
            status_code=400, detail="to_* filters pick the destination networks; leave destination empty to use them"
        )
    if matrix and (
        str(destination_node or "").strip() or destination_org_ref is not None or str(destination_node_id or "").strip()
    ):
        raise HTTPException(
            status_code=400,
            detail=(
                "destination_node, destination_org_ref and destination_node_id name the owner of one destination; "
                "leave them empty when the to_* filters pick the destination networks"
            ),
        )
    try:
        filters = reach_sweep.parse_filters(**source_values)
        to_filters = reach_sweep.parse_filters(**to_values) if matrix else None
        # A typed source, and the destination it is traced to, are addresses or networks.
        typed = reach_sweep.typed_row(source) if source else None
        if typed is not None and not matrix:
            reach_sweep.address_of(destination)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    found = await _trace_sources(await request_scope(request))
    rows = _named_subnets(found)
    try:
        if typed is not None:
            selected = [typed]
        else:
            selected = reach_sweep.select_rows(rows, filters, None if matrix else destination or None)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    make_tracer = _tracer_of(found)
    if listing:
        listed = await asyncio.to_thread(lambda: reach_sweep.list_rows(make_tracer(), selected))
        if format in ("csv", "xlsx"):
            await _audit(
                "topology",
                f"export_networks_{format}",
                user=_session_user(request),
                detail=f"rows={len(listed)}",
                correlation_id=_corr_id(request),
            )
            return _reachability_file({"mode": "list", "rows": listed}, format, None)
        return {
            "mode": "list",
            "destination": None,
            "source": None,
            "traffic": "",
            "generated_at": datetime.now(UTC).isoformat(),
            "filters": filters.to_json(),
            "to_filters": None,
            "source_count": len(listed),
            "destination_count": 0,
            "candidates": len(listed),
            "limit": reach_sweep.MAX_ROWS,
            "rows": listed,
            "counts": {each: 0 for each in reach_sweep.VERDICTS},
        }
    targets = reach_sweep.select_rows(rows, to_filters, None) if to_filters is not None else []
    count = len(selected)
    if matrix:
        # Pairing thousands of networks with thousands is CPU-bound too.
        count = await asyncio.to_thread(lambda: sum(1 for _ in reach_sweep.iter_pairs(selected, targets)))
    if count > reach_sweep.MAX_ROWS:
        message = (
            f"{count} source→destination pairs match; at most {reach_sweep.MAX_ROWS} are traced at once. "
            if matrix
            else f"{count} source networks match; at most {reach_sweep.MAX_ROWS} are swept at once. "
        )
        return JSONResponse(
            status_code=400,
            content={
                "ok": False,
                "error": {"code": "too_many_sources", "message": message + "Narrow the filters."},
                "count": count,
                "limit": reach_sweep.MAX_ROWS,
            },
        )

    def owner(tracer: Tracer, node_text: str | None, org_ref: int | None, node_id: str | None) -> Any:
        """The graph node a page named, or the one of a picked subnet's owner."""
        node = _graph_node_id(node_text)
        if node is None and org_ref is not None and node_id:
            node = tracer.graph_of.get((org_ref, node_id.strip()))
        return node

    def run() -> dict[str, Any]:
        tracer = make_tracer()
        chosen = selected
        if typed is not None:
            graph_node = owner(tracer, source_node, source_org_ref, source_node_id)
            chosen = [reach_sweep.typed_row(source, graph_node=graph_node)]
        if matrix:
            return reach_sweep.run_matrix(
                tracer, reach_sweep.iter_pairs(chosen, targets), protocol=protocol, port=port, source_user=user
            )
        node = owner(tracer, destination_node, destination_org_ref, destination_node_id)
        return reach_sweep.run(
            tracer, chosen, destination, destination_node=node, protocol=protocol, port=port, source_user=user
        )

    try:
        # Building the indexes and walking the map once per trace is CPU-bound.
        report = await asyncio.to_thread(run)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if not matrix:
        report["destination"] = report["destination"] or {"address": destination}
    report["source"] = (report["source"] or {"address": source}) if typed is not None else None
    if format in ("csv", "xlsx"):
        if verdict:
            report["rows"] = [row for row in report["rows"] if row["verdict"] == verdict]
        await _audit(
            "topology",
            f"export_reachability_{format}",
            user=_session_user(request),
            detail=(f"source={source} " if typed is not None else "")
            + f"destination={destination or 'matrix'} traffic={report['traffic']}"
            + (f" source_user={user}" if user else "")
            + f" rows={len(report['rows'])}"
            + (f" verdict={verdict}" if verdict else ""),
            correlation_id=_corr_id(request),
        )
        return _reachability_file(report, format, verdict, source, user)
    return {
        "mode": "matrix" if matrix else "one",
        "source": report["source"],
        "destination": report["destination"],
        "traffic": report["traffic"],
        # As /api/topology/path reports it: only when a user was asked about.
        **({"source_user": user} if user else {}),
        "generated_at": datetime.now(UTC).isoformat(),
        "filters": filters.to_json(),
        "to_filters": to_filters.to_json() if to_filters is not None else None,
        "source_count": len(selected),
        "destination_count": len(targets) if matrix else 1,
        "candidates": count,
        "limit": reach_sweep.MAX_ROWS,
        "rows": report["rows"],
        "counts": report["counts"],
        "notes": report["notes"],
    }


@router.post("/api/topology/summarize")
@scoped("trace")
async def topology_summarize_api(body: SummarizeRequest, request: Request):
    """The fewest routes that cover ``addresses`` (``prefix`` rolls each up
    first, ``max_routes`` caps the routes of each IP version), each with the
    inputs it covers and the collected networks of the whole map it overlaps
    (``netcontrol.integrations.pathtrace.summarize``). The source filters
    (as the reachability sweep's) pick the networks checked; ``kinds``
    defaults to the sweep's. A JSON body, since an address list can be
    long; at most ``MAX_ADDRESSES`` entries."""
    try:
        networks = reach_summarize.parse_addresses(body.addresses)
        if len(networks) > reach_summarize.MAX_ADDRESSES:
            raise ValueError(
                f"{len(networks)} addresses given; at most {reach_summarize.MAX_ADDRESSES} are summarized at once"
            )
        filters = reach_sweep.parse_filters(
            sources=body.sources,
            providers=body.providers,
            kinds=body.kinds,
            vlans=body.vlans,
            name=body.name,
            exclude=body.exclude,
            sites=body.sites,
            within=body.within,
            overlaps=body.overlaps,
            in_vpn=body.in_vpn,
        )
        summary = reach_summarize.summarize(networks, prefix=body.prefix, max_routes=body.max_routes)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    found = await _trace_sources(await request_scope(request))
    selected = reach_sweep.select_rows(_named_subnets(found), filters, None)
    make_tracer = _tracer_of(found)

    def run() -> list[dict[str, Any]]:
        # Only the routes' overlaps need listing: the tracer names their owners.
        hits = reach_summarize.overlapping_rows(summary, selected)
        listed = reach_sweep.list_rows(make_tracer(), hits) if hits else []
        return reach_summarize.routes(networks, summary, listed)

    entries = await asyncio.to_thread(run)
    return {
        "generated_at": datetime.now(UTC).isoformat(),
        "input_count": len(networks),
        "unique_count": len(set(networks)),
        "prefix": body.prefix,
        "max_routes": body.max_routes,
        "filters": filters.to_json(),
        "route_count": len(entries),
        "routes": entries,
        "text": reach_summarize.routes_text(entries),
        # Every input is covered by construction; kept so the page can rely on it.
        "uncovered": [],
    }


def _named_hosts_snippet(hosts: list[dict], wanted: str) -> str:
    """What a deep search hit says of the hosts of one network found by DNS
    name (``hosts_named`` rows): each resource with the name that matched and
    every address behind it, ``FSx files · files.example.com: 192.0.2.10,
    192.0.2.11``."""
    by_resource: dict[tuple[str, str], list[str]] = {}
    for host in hosts:
        name = next(n for n in host["dns_names"] if wanted in n)
        by_resource.setdefault((host["name"], name), []).append(host["cidr"].rsplit("/", 1)[0])
    parts = [f"{resource} · {name}: {', '.join(addresses)}" for (resource, name), addresses in by_resource.items()]
    return "; ".join(parts)[:240]


@router.get("/api/topology/search/deep")
@scoped("list")
async def topology_deep_search_api(
    request: Request,
    # Room for a DNS name (up to 253 characters) among the other terms.
    q: str = Query(min_length=2, max_length=500),
    limit: int = Query(default=200, ge=1, le=1000),
):
    """Search everything collected for Meraki nodes - VLANs, subnets, routes,
    VPN peers, firewall rules, ports, neighbors, serials - not just names.

    Hits are returned as ``(org_ref, node_id)`` references, which the
    Topology page resolves to nodes on the merged graph. An IP address or a
    network finds the devices whose collected subnets hold it first, the
    most specific first over every source (an inventory host's VLAN, a cloud
    VM's own address or its subnet, then a site range or a VPN local network
    that covers it, then a firewall's summary route): an address inside a
    subnet is no substring of it. A DNS name finds the hosts that answer to
    it first (an FSx file system, a service endpoint), each named with its
    addresses.

    A scoped caller searches the inventory hosts it can read.
    """
    tokens = q.lower().split()[:8]
    results: list[dict] = []
    seen: set[tuple[int, str]] = set()
    scope = await request_scope(request)
    entries = await _latest_entries() if scope.unrestricted else []
    # An address or network finds the inventory hosts and the snapshot nodes
    # whose networks hold it: the subnets of every source in one list, so the
    # most specific wins whatever source collected it.
    if canonical(q):
        from netcontrol.routes.topology import topology_graph

        nodes = (await topology_graph(None, scope)).get("nodes") or []
        labels: dict[int, dict[Any, str]] = {INVENTORY_ORG_REF: {n.get("id"): n.get("label") or "" for n in nodes}}
        tagged = [{**subnet, "org_ref": INVENTORY_ORG_REF} for subnet in await _inventory_subnets(nodes)]
        for org_ref, entry in entries:
            tagged.extend({**subnet, "org_ref": org_ref} for subnet in await _subnets_of(entry))
        for subnet in subnets_containing(tagged, q):
            org_ref = int(subnet["org_ref"])
            if (org_ref, subnet["node_id"]) in seen or len(results) >= limit:
                continue
            seen.add((org_ref, subnet["node_id"]))
            if org_ref not in labels:
                snapshot = next(entry["snapshot"] for ref, entry in entries if ref == org_ref)
                labels[org_ref] = {n.get("id"): n.get("label") or "" for n in snapshot.get("nodes") or []}
            inventory = org_ref == INVENTORY_ORG_REF
            place = subnet["site_name"] or ("Inventory" if inventory else "VPN peer")
            results.append(
                {
                    "org_ref": org_ref,
                    "node_id": subnet["node_id"],
                    "label": labels[org_ref].get(int(subnet["node_id"]) if inventory else subnet["node_id"], ""),
                    "snippet": f"{place} · Subnets: {subnet['cidr']} {subnet['name']}".strip(),
                }
            )
    elif len(tokens) == 1:
        # A DNS name (or part of one) finds the hosts that answer to it: the
        # resource and its addresses are named, not just the network's row.
        wanted = tokens[0].rstrip(".")
        for org_ref, entry in entries:
            named: dict[str, list[dict]] = {}
            for host in hosts_named(await _subnets_of(entry), wanted):
                named.setdefault(host["node_id"], []).append(host)
            for node_id, hosts in named.items():
                if len(results) >= limit:
                    break
                seen.add((org_ref, node_id))
                results.append(
                    {
                        "org_ref": org_ref,
                        "node_id": node_id,
                        "label": next(
                            (
                                n.get("label") or ""
                                for n in entry["snapshot"].get("nodes") or []
                                if n.get("id") == node_id
                            ),
                            "",
                        ),
                        "snippet": _named_hosts_snippet(hosts, wanted),
                    }
                )
    for org_ref, entry in entries:
        if entry["index"] is None:
            entry["index"] = await asyncio.to_thread(build_search_index, entry["snapshot"])
        for hit in search_index(entry["index"], tokens, limit - len(results)):
            if (org_ref, hit["node_id"]) not in seen:
                seen.add((org_ref, hit["node_id"]))
                results.append({"org_ref": org_ref, **hit})
        if len(results) >= limit:
            break
    return {"results": results, "truncated": len(results) >= limit}


# ── Whole-topology HTML export ───────────────────────────────────────────────

_EXPORT_PATH_MAX_PICKS = 6


def _bad_path(detail: str) -> HTTPException:
    return HTTPException(status_code=400, detail=f"path: {detail}")


def _parse_export_path(raw: str | None) -> dict[str, Any] | None:
    """The Path Mode state the page sends with an export (``?path=``): the
    traffic asked about, the user the flow is from (``source_user``,
    optional) and the picks, validated. ``None`` when absent."""
    if raw is None or not raw.strip():
        return None
    try:
        body = json.loads(raw)
    except ValueError as exc:
        raise _bad_path("not valid JSON") from exc
    if not isinstance(body, dict):
        raise _bad_path("must be a JSON object")

    traffic = body.get("traffic")
    if traffic is None:
        traffic = {}
    if not isinstance(traffic, dict):
        raise _bad_path("traffic must be an object")
    protocol = traffic.get("protocol")
    if protocol is None:
        protocol = ""
    if not isinstance(protocol, str):
        raise _bad_path("traffic.protocol must be a string")
    protocol = protocol.strip().lower()
    protocol = "" if protocol in ("any", "all") else protocol
    if protocol and protocol not in PATH_PROTOCOLS:
        raise _bad_path(f"traffic.protocol must be one of {', '.join(PATH_PROTOCOLS)}")
    port = traffic.get("port")
    if port is not None and (isinstance(port, bool) or not isinstance(port, int) or not 0 <= port <= 65535):
        raise _bad_path("traffic.port must be an integer from 0 to 65535")
    if protocol not in ("tcp", "udp"):
        port = None  # only a TCP or UDP flow has ports
    source_user = body.get("source_user")
    if source_user is not None and not isinstance(source_user, str):
        raise _bad_path("source_user must be a string")
    try:
        source_user = clean_source_user(source_user)
    except ValueError as exc:
        raise _bad_path(str(exc)) from exc

    picks = body.get("picks")
    if not isinstance(picks, list) or not 1 <= len(picks) <= _EXPORT_PATH_MAX_PICKS:
        raise _bad_path(f"picks must be a list of 1 to {_EXPORT_PATH_MAX_PICKS} entries")
    parsed: list[dict[str, Any]] = []
    for number, pick in enumerate(picks, start=1):
        if not isinstance(pick, dict):
            raise _bad_path(f"pick {number} must be an object")
        node = pick.get("node")
        if node is not None and (isinstance(node, bool) or not (
            isinstance(node, int) or (isinstance(node, str) and node.strip())
        )):
            raise _bad_path(f"pick {number} has an invalid node")
        label = pick.get("label")
        if not isinstance(label, str) or not label.strip():
            raise _bad_path(f"pick {number} has no label")
        subnet = pick.get("subnet")
        if subnet is not None and (not isinstance(subnet, dict) or not isinstance(subnet.get("cidr"), str)):
            raise _bad_path(f"pick {number} has a subnet without a cidr")
        address = pick.get("address")
        if address is not None and not isinstance(address, str):
            raise _bad_path(f"pick {number} has an address that is not a string")
        address = (address or "").strip() or None
        if node is None and (subnet is not None or not address):
            raise _bad_path(f"pick {number} has no node or standalone address")
        if address and subnet is None and net(address) is None:
            raise _bad_path(f"pick {number} needs an IP address or network")
        parsed.append(
            {
                "node": _graph_node_id(str(node)) if node is not None else None,
                "label": label.strip(),
                "subnet": subnet if subnet and str(subnet["cidr"]).strip() else None,
                "address": address,
            }
        )
    return {"protocol": protocol, "port": port, "source_user": source_user, "picks": parsed}


def _export_path_picks(path: dict[str, Any], node_ids: set[str]) -> list[dict[str, Any]]:
    """The picks on the exported map, in order, keyed the way the viewer
    keys its own picks; a pick whose key repeats an earlier one is dropped."""
    picks: list[dict[str, Any]] = []
    seen: set[str] = set()
    for pick in path["picks"]:
        node = str(pick["node"]) if pick["node"] is not None else None
        if node is not None and node not in node_ids:
            continue
        subnet = pick["subnet"]
        address = pick["address"]
        if subnet:
            key = f"s:{address or str(subnet['cidr']).strip()}:{node}"
        else:
            key = f"i:{address}" if address else f"n:{node}"
        if key in seen:
            continue
        seen.add(key)
        picks.append({**pick, "key": key, "export_node": node, "address": address})
    return picks


def _export_path_data(
    path: dict[str, Any],
    picks: list[dict[str, Any]],
    snapshot: dict[str, Any],
    make_tracer: Callable[[], Tracer] | None,
) -> dict[str, Any]:
    """The ``path`` block the export embeds: traffic, the user asked about,
    picks and, for every pair of picks that are both subnets or addresses,
    the trace each way. The user is the first pick's (``forward``): the
    other way is a new connection from the second, traced with no user."""
    node_ids, edge_ids = export_ids(snapshot)
    legs: list[dict[str, Any]] = []
    tracer = make_tracer() if make_tracer is not None else None
    user = path.get("source_user") or None
    if tracer is not None:
        for i, first in enumerate(picks):
            for second in picks[i + 1 :]:
                if not (first["subnet"] or first["address"]) or not (second["subnet"] or second["address"]):
                    continue
                directions = [
                    offline_trace(
                        tracer,
                        a["address"] or str(a["subnet"]["cidr"]).strip(),
                        b["address"] or str(b["subnet"]["cidr"]).strip(),
                        source_node=a["node"],
                        destination_node=b["node"],
                        protocol=path["protocol"],
                        port=path["port"],
                        source_user=asked,
                        node_ids=node_ids,
                        edge_ids=edge_ids,
                    )
                    for a, b, asked in ((first, second, user), (second, first, None))
                ]
                legs.append(
                    {"from": first["key"], "to": second["key"], "forward": directions[0], "backward": directions[1]}
                )

    def subnet_of(pick: dict[str, Any]) -> dict[str, Any] | None:
        subnet = pick["subnet"]
        if not subnet:
            return None
        in_vpn, user = subnet.get("in_vpn"), subnet.get("user")
        return {
            "cidr": str(subnet["cidr"]).strip(),
            "name": str(subnet.get("name") or ""),
            "kind": str(subnet.get("kind") or ""),
            "site_name": str(subnet.get("site_name") or ""),
            "node_id": pick["export_node"],
            "in_vpn": in_vpn if isinstance(in_vpn, bool) else None,
            # Who a remote user's address is (``subnet_index``): the viewer names the user.
            **({"user": {k: str(user.get(k) or "") for k in REMOTE_USER_FIELDS}} if isinstance(user, dict) else {}),
        }

    return {
        "traffic": {"protocol": path["protocol"], "port": path["port"]},
        "source_user": path.get("source_user") or "",
        "picks": [
            {
                "key": pick["key"],
                "node": pick["export_node"],
                "label": pick["label"],
                "subnet": subnet_of(pick),
                "address": pick["address"],
            }
            for pick in picks
        ],
        "legs": legs,
    }


async def _export_config_sections(request: Request, nodes: list[dict]) -> dict[int, dict]:
    """``host id -> configuration section`` for the export: each inventory
    host's newest backup, secrets masked. Only for a caller who may read
    configuration backups, and only hosts in the inventory groups they see."""
    if _has_feature is None or not await _has_feature(request, _CONFIG_FEATURE):
        return {}
    scope = await request_scope(request)
    host_ids = [
        node["id"]
        for node in nodes
        if node.get("in_inventory") and isinstance(node["id"], int) and scope.can_read_group(node.get("group_id"))
    ]
    return await config_sections(host_ids)


@router.get("/api/topology/export.html")
@scoped("list")
async def export_topology_html_api(
    request: Request,
    group_id: int | None = Query(default=None),
    download: bool = Query(default=False),
    path: str | None = Query(default=None, max_length=16000),
    engine: bool = Query(default=True),
):
    """Self-contained interactive HTML map of the topology.

    Covers what the Topology page shows - inventory devices and their
    discovered links plus (for the all-groups view) every Meraki organization
    - with each device's collected detail embedded. ``download=1`` sends it as
    an attachment; otherwise it renders inline for a new browser tab.

    ``path`` is the Path Mode state open on the page (JSON: ``traffic`` and
    ``picks``). The export then carries the picks and, since a file cannot
    ask the server, the trace each way of every leg between two subnets or
    addresses, run over the whole map whatever ``group_id`` is.

    ``engine`` (on by default) also embeds the path tracer when the Pyodide
    runtime is vendored: the runtime, the engine's source and the trace
    inputs of the whole map, so the file traces any two subnets or addresses
    itself, offline. ``engine=0``, or no runtime, gives the smaller file
    without it.

    A scoped caller exports the map it sees, and the tracer over it.
    """
    from netcontrol.routes.topology import topology_graph

    asked_path = _parse_export_path(path)
    scope = await request_scope(request)
    # 404 for a scoped caller's unreadable group; the graph it sees.
    if scope.restricted and group_id is not None:
        await require_group(request, group_id)
    graph = await topology_graph(group_id, scope)
    picks: list[dict[str, Any]] = []
    if asked_path is not None:
        picks = _export_path_picks(asked_path, {str(n["id"]) for n in graph.get("nodes") or []})
    # Packing the runtime the first time reads and compresses megabytes.
    with_engine = engine and await asyncio.to_thread(pyodide_runtime) is not None
    traced_legs = sum(1 for pick in picks if pick["subnet"] or pick["address"]) >= 2
    sources = await _trace_sources(scope) if with_engine or traced_legs else None
    make_tracer = _tracer_of(sources) if sources is not None and traced_legs else None
    # The viewer picks the networks of inventory hosts too.
    inventory_subnets = (
        [row for row in sources["subnets"] if row.get("org_ref") == INVENTORY_ORG_REF]
        if sources is not None
        else await _inventory_subnets(graph.get("nodes") or [])
    )
    cloud_rows = await _offline_clouds(sources["clouds"]) if with_engine and sources is not None else {}
    snapshots = dict(await latest_snapshots()) if scope.unrestricted else {}
    host_sections = {
        node["id"]: await collected_sections(node["id"])
        for node in graph["nodes"]
        if node.get("in_inventory") and isinstance(node["id"], int)
    }
    for host_id, section in (await _export_config_sections(request, graph["nodes"])).items():
        host_sections.setdefault(host_id, []).append(section)
    title = "Plexus"
    if group_id is not None:
        group = next((g for g in await db.get_all_groups() if g["id"] == group_id), None)
        title = f"Plexus - {group['name']}" if group else title

    def build() -> tuple[dict[str, Any], dict[str, Any] | None, bool, str]:
        snapshot = graph_to_snapshot(graph, snapshots, host_sections, title=title)
        embedded = _export_path_data(asked_path, picks, snapshot, make_tracer) if asked_path and picks else None
        tracer = None
        if with_engine and sources is not None:
            inputs = offline_inputs(
                sources["graph"],
                sources["snapshots"],
                cloud_rows,
                sources["host_forwarding"],
                sources["subnets"],
                snapshot,
                placements=sources.get("placements"),
            )
            tracer = tracer_payload(offline_dumps(inputs))
        page = render_topology_html(snapshot, path=embedded, tracer=tracer, subnets=inventory_subnets)
        return snapshot, embedded, tracer is not None, page

    # Layout of a large topology, the traces and packing the tracer are
    # CPU-bound; keep them off the event loop.
    snapshot, embedded_path, traces_itself, html = await asyncio.to_thread(build)

    # The export has its own CSP (the middleware only fills in a default): the
    # viewer needs an inline script, and ``sandbox`` isolates it from the
    # Plexus origin so it can never use the session it was served under.
    headers = {"Content-Security-Policy": export_csp(traces_itself), "Cache-Control": "private, no-store"}
    if download:
        headers["Content-Disposition"] = f'attachment; filename="{export_filename(snapshot)}"'
        await _audit(
            "topology",
            "export_html",
            user=_session_user(request),
            detail=f"group_id={group_id} nodes={len(snapshot['nodes'])}"
            + (f" path_legs={len(embedded_path['legs'])}" if embedded_path else "")
            + f" engine={int(traces_itself)}",
            correlation_id=_corr_id(request),
        )
    return HTMLResponse(html, headers=headers)
