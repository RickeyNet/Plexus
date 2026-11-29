"""
cloud_visibility.py -- Cloud network visibility APIs (AWS/Azure/GCP).

Provides:
  - Cloud account CRUD (provider metadata + auth references)
  - Discovery snapshot ingestion (sample/live/auto modes)
    - Cloud traffic-metric ingestion + analytics APIs
  - Cloud resource + connection + hybrid-link APIs for UI topology rendering

Object scope: cloud accounts and what they discover are no inventory hosts,
so a caller limited to selected inventory groups sees none of them (the
lists and summaries are empty) and no sync status; account management is
for administrators, who are unrestricted.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from typing import Any, overload

import routes.database as db
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from netcontrol.integrations.aws.sample import build_sample as build_aws_sample
from netcontrol.integrations.azure.sample import build_sample as build_azure_sample
from netcontrol.integrations.gcp.sample import build_sample as build_gcp_sample
from netcontrol.object_scope import request_scope, scope_exempt, scoped
from netcontrol.payload_cache import JsonPayload, PayloadCache, json_response
from netcontrol.routes.cloud_collectors import (
    CloudCollectorAuthError,
    CloudCollectorError,
    CloudCollectorExecutionError,
    CloudCollectorUnavailable,
    ProgressCallback,
    collect_provider_snapshot,
    get_provider_capabilities,
    with_skipped_note,
)
from netcontrol.routes.shared import _audit, _corr_id, _get_session, admin_session
from netcontrol.telemetry import configure_logging

router = APIRouter()
LOGGER = configure_logging("plexus.cloud_visibility")

# Strong references to fire-and-forget manual pull tasks (background=true) so
# the event loop can't garbage-collect them mid-run.
_BACKGROUND_PULL_TASKS: set[asyncio.Task] = set()

# An account id no account has (ids start at 1): what a caller limited to
# selected inventory groups reads its cloud summaries and timelines for.
_NO_ACCOUNT = 0

# Progress of the discoveries running in this process, by account id, for the
# map's progress bar. The collector writes it from a worker thread; each write
# replaces the whole entry, so a reader never sees a half-updated one.
_DISCOVERY_PROGRESS: dict[int, dict[str, Any]] = {}


def discovery_progress(account_id: int) -> dict[str, Any] | None:
    """A copy of the progress of this account's running discovery; ``None`` when none runs."""
    progress = _DISCOVERY_PROGRESS.get(account_id)
    return None if progress is None else dict(progress)


@contextmanager
def _tracked_discovery(account_id: int) -> Iterator[ProgressCallback]:
    """Publish the progress of one discovery in ``_DISCOVERY_PROGRESS`` while it runs."""
    _DISCOVERY_PROGRESS[account_id] = {"phase": "starting"}

    def _progress(fields: dict[str, Any]) -> None:
        _DISCOVERY_PROGRESS[account_id] = dict(fields)

    try:
        yield _progress
    finally:
        _DISCOVERY_PROGRESS.pop(account_id, None)


_VALID_PROVIDERS = {"aws", "azure", "gcp"}
_VALID_FLOW_INGEST_FORMATS = {"normalized", "aws", "azure", "gcp"}
_VALID_TRAFFIC_INGEST_FORMATS = {"normalized", "aws", "azure", "gcp"}

_FLOW_TYPE_BY_PROVIDER = {
    "aws": "cloud_aws_flow",
    "azure": "cloud_azure_flow",
    "gcp": "cloud_gcp_flow",
}

_PROTOCOL_NUM_BY_NAME = {
    "icmp": 1,
    "tcp": 6,
    "udp": 17,
    "gre": 47,
    "esp": 50,
    "ah": 51,
    "ospf": 89,
    "sctp": 132,
}

_PROVIDER_INFO = {
    "aws": {
        "name": "Amazon Web Services",
        "focus_constructs": ["VPC", "Transit Gateway", "Direct Connect", "Security Groups"],
    },
    "azure": {
        "name": "Microsoft Azure",
        "focus_constructs": ["VNet", "VNet Peering", "ExpressRoute", "NSG"],
    },
    "gcp": {
        "name": "Google Cloud Platform",
        "focus_constructs": ["VPC", "Cloud Router", "HA VPN", "Firewall Policies"],
    },
}


def _topology_changed() -> None:
    """AWS and Azure discovery feed the Topology map; drop its cached graph
    and the cached cloud topology payloads."""
    from netcontrol.routes.topology import invalidate_topology_cache

    invalidate_topology_cache()
    _snapshot_cache.clear()


# The /api/cloud/topology payload per (account_id, provider) query, with its
# JSON body and ETag. The UI re-reads it on every view and refresh, and each
# read is four table scans that decode every row's metadata. Entries hold
# unscoped data only: the endpoint decides a scoped caller sees nothing
# (_hidden) before the cache is asked, so no caller can be served a view meant
# for another. Writes here clear it (_topology_changed), and a read that
# started before a write does not store what it read (``PayloadCache``); the
# TTL bounds what another process wrote.
_SNAPSHOT_CACHE_TTL_SECONDS = 20.0
_snapshot_cache: PayloadCache[JsonPayload] = PayloadCache(
    "cloud-topology", ttl=_SNAPSHOT_CACHE_TTL_SECONDS, max_entries=64
)


async def _availability_changed(provider: str | None) -> None:
    """A discovery was stored: record the availability of what it found
    (Monitoring > Availability). Best-effort; never raises."""
    from netcontrol.routes.meraki_topology import cloud_availability_changed

    await cloud_availability_changed(str(provider or ""))


async def _virtualization_changed(account_id: int) -> None:
    """A discovery was stored: mirror its compute instances as virtual
    machines (docs/virtualization.md). Best-effort; never raises."""
    try:
        from netcontrol.routes.virtualization import sync_cloud_virtual_machines

        await sync_cloud_virtual_machines(account_id)
    except Exception:
        LOGGER.warning("virtual machine sync failed after discovery account_id=%s", account_id, exc_info=True)


def _normalize_provider(raw: str | None) -> str:
    provider = str(raw or "").strip().lower()
    if provider not in _VALID_PROVIDERS:
        raise ValueError("invalid_provider")
    return provider


def _json_loads_safe(raw: str | None, fallback):
    if not raw:
        return fallback
    try:
        return json.loads(raw)
    except TypeError, json.JSONDecodeError:
        return fallback


def _collect_sync_errors(result: dict) -> list[str]:
    errors: list[str] = []
    direct_errors = result.get("errors")
    if isinstance(direct_errors, list):
        errors.extend(str(item).strip() for item in direct_errors if str(item).strip())

    nested = result.get("results")
    if isinstance(nested, dict):
        for item in nested.values():
            if not isinstance(item, dict):
                continue
            nested_errors = item.get("errors")
            if isinstance(nested_errors, list):
                errors.extend(str(err).strip() for err in nested_errors if str(err).strip())
            nested_error = str(item.get("error") or "").strip()
            if nested_error:
                errors.append(nested_error)

    return errors[:50]


def build_cloud_sync_status(
    result: dict,
    *,
    source: str,
    scope: str,
    account_id: int | None = None,
    account_name: str = "",
) -> dict:
    import netcontrol.routes.state as state

    ingested = int(result.get("ingested", result.get("total_ingested", 0)) or 0)
    accounts_processed = int(result.get("accounts_processed", 1 if scope == "account" else 0) or 0)
    errors = _collect_sync_errors(result)
    ok_value = result.get("ok")
    if isinstance(ok_value, bool):
        ok = ok_value
    else:
        ok = len(errors) == 0

    return state._sanitize_cloud_sync_status(
        {
            "last_run_at": datetime.now(UTC).isoformat(),
            "source": source,
            "scope": scope,
            "account_id": account_id,
            "account_name": account_name,
            "ok": ok,
            "ingested": ingested,
            "accounts_processed": accounts_processed,
            "error_count": len(errors),
            "errors": errors,
        }
    )


async def persist_cloud_flow_sync_status(status: dict) -> dict:
    import netcontrol.routes.state as state

    sanitized = state._sanitize_cloud_sync_status(status)
    state.CLOUD_FLOW_SYNC_STATUS = sanitized
    await db.set_auth_setting("cloud_flow_sync_status", sanitized)
    return sanitized


async def persist_cloud_traffic_sync_status(status: dict) -> dict:
    import netcontrol.routes.state as state

    sanitized = state._sanitize_cloud_sync_status(status)
    state.CLOUD_TRAFFIC_METRIC_SYNC_STATUS = sanitized
    await db.set_auth_setting("cloud_traffic_metric_sync_status", sanitized)
    return sanitized


def _has_non_empty_list(value) -> bool:
    if isinstance(value, list):
        return any(str(item or "").strip() for item in value)
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return False
        if text.startswith("["):
            parsed = _json_loads_safe(text, None)
            return isinstance(parsed, list) and any(str(item or "").strip() for item in parsed)
        return any(part.strip() for part in text.split(","))
    return False


def _compute_sync_readiness(provider: str, auth: dict) -> dict:
    """Which flow/traffic sync auth_config keys are configured for an account.

    Computed server-side because the credential blob is write-only: the
    frontend never sees auth_config and cannot derive readiness itself.
    """
    provider = str(provider or "").strip().lower()
    flow_missing: list[str] = []
    traffic_missing: list[str] = []
    if provider == "aws":
        if not str(auth.get("log_group_name") or "").strip():
            flow_missing.append("log_group_name")
        if not _has_non_empty_list(auth.get("resource_ids")):
            traffic_missing.append("resource_ids")
    elif provider == "azure":
        if not str(auth.get("storage_account_name") or "").strip():
            flow_missing.append("storage_account_name")
        if not str(auth.get("container_name") or "").strip():
            flow_missing.append("container_name")
        if not _has_non_empty_list(auth.get("resource_ids")):
            traffic_missing.append("resource_ids")
    elif provider == "gcp":
        if not str(auth.get("project_id") or "").strip():
            flow_missing.append("project_id")
            traffic_missing.append("project_id")
    return {
        "flow_ready": not flow_missing,
        "traffic_ready": not traffic_missing,
        "flow_missing": flow_missing,
        "traffic_missing": traffic_missing,
    }


def _serialize_account(account: dict) -> dict:
    item = dict(account)
    # Never expose stored cloud credentials (AWS secret keys, Azure client
    # secrets, GCP key material) in API responses — surface only whether one is
    # configured, matching the IPAM/DHCP source pattern. The full blob is
    # available internally to collectors via the account dict / DB accessor.
    raw = item.pop("auth_config_json", None)
    item.pop("auth_config", None)
    auth = _json_loads_safe(raw, {})
    if not isinstance(auth, dict):
        auth = {}
    item["has_auth_config"] = bool(auth)
    item["sync_readiness"] = _compute_sync_readiness(str(item.get("provider") or ""), auth)
    return item


def _with_metadata(row: dict) -> dict:
    """A cloud resource, connection, hybrid link or policy rule row with its
    ``metadata_json`` decoded into ``metadata``. The raw string is dropped:
    no client reads it, and it doubled every row's metadata on the wire."""
    item = dict(row)
    item["metadata"] = _json_loads_safe(item.pop("metadata_json", None), {})
    return item


class CloudAccountCreate(BaseModel):
    provider: str
    name: str = Field(min_length=1)
    account_identifier: str = ""
    region_scope: str = ""
    auth_type: str = "manual"
    auth_config: dict = Field(default_factory=dict)
    notes: str = ""
    enabled: bool = True


class CloudAccountUpdate(BaseModel):
    provider: str | None = None
    name: str | None = None
    account_identifier: str | None = None
    region_scope: str | None = None
    auth_type: str | None = None
    auth_config: dict | None = None
    notes: str | None = None
    enabled: bool | None = None
    # Credentials are write-only (never echoed by the API), so an empty
    # auth_config on update means "keep the stored one". Set this flag to
    # explicitly wipe stored credentials.
    clear_auth_config: bool = False


class CloudDiscoveryRequest(BaseModel):
    mode: str = "auto"  # sample | live | auto
    connect_host_ids: list[int] = Field(default_factory=list)
    include_hybrid_links: bool = True


class CloudValidationRequest(BaseModel):
    mode: str = "live"  # live | sample


class CloudFlowIngestRequest(BaseModel):
    format: str = "normalized"  # normalized | aws | azure | gcp
    records: list[dict] = Field(default_factory=list)
    source: str = "api"
    emit_event: bool = True


class CloudTrafficMetricIngestRequest(BaseModel):
    format: str = "normalized"  # normalized | aws | azure | gcp
    records: list[dict] = Field(default_factory=list)
    source: str = "api"
    emit_event: bool = True


@overload
def _safe_float(value: object, default: float = 0.0) -> float: ...


@overload
def _safe_float(value: object, default: None) -> float | None: ...


def _safe_float(value: object, default: float | None = 0.0) -> float | None:
    try:
        if value is None:
            return default
        if isinstance(value, bool):
            return float(int(value))
        if isinstance(value, (int, float)):
            return float(value)
        text = str(value).strip()
        if not text:
            return default
        return float(text)
    except Exception:
        return default


def _safe_int(value, default: int = 0) -> int:
    try:
        if value is None:
            return default
        if isinstance(value, bool):
            return int(value)
        if isinstance(value, (int, float)):
            return int(value)
        text = str(value).strip()
        if not text:
            return default
        if text.isdigit():
            return int(text)
        return int(float(text))
    except Exception:
        return default


def _normalize_protocol(value) -> int:
    parsed = _safe_int(value, -1)
    if parsed >= 0:
        return parsed
    lowered = str(value or "").strip().lower()
    return _PROTOCOL_NUM_BY_NAME.get(lowered, 0)


def _normalize_timestamp_iso(value) -> str:
    if value is None:
        return datetime.now(UTC).isoformat()
    if isinstance(value, (int, float)):
        ts = float(value)
        if ts > 1_000_000_000_000:
            ts = ts / 1000.0
        try:
            return datetime.fromtimestamp(ts, tz=UTC).isoformat()
        except Exception:
            return datetime.now(UTC).isoformat()
    raw = str(value).strip()
    if not raw:
        return datetime.now(UTC).isoformat()
    if raw.isdigit():
        return _normalize_timestamp_iso(int(raw))
    normalized = raw.replace("Z", "+00:00")
    try:
        parsed = datetime.fromisoformat(normalized)
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=UTC)
        return parsed.astimezone(UTC).isoformat()
    except Exception:
        return datetime.now(UTC).isoformat()


def _normalize_generic_flow_records(records: list[dict]) -> list[dict]:
    normalized: list[dict] = []
    for item in records:
        if not isinstance(item, dict):
            continue
        src_ip = str(
            item.get("src_ip") or item.get("srcaddr") or item.get("source_ip") or item.get("srcIp") or ""
        ).strip()
        dst_ip = str(
            item.get("dst_ip")
            or item.get("dstaddr")
            or item.get("destination_ip")
            or item.get("dstIp")
            or item.get("dest_ip")
            or ""
        ).strip()
        if not src_ip or not dst_ip:
            continue
        start_time = _normalize_timestamp_iso(item.get("start_time") or item.get("start") or item.get("timestamp"))
        end_time = _normalize_timestamp_iso(item.get("end_time") or item.get("end") or start_time)
        normalized.append(
            {
                "src_ip": src_ip,
                "dst_ip": dst_ip,
                "src_port": _safe_int(item.get("src_port") or item.get("srcport")),
                "dst_port": _safe_int(item.get("dst_port") or item.get("dstport")),
                "protocol": _normalize_protocol(item.get("protocol")),
                "bytes": _safe_int(item.get("bytes") or item.get("octets")),
                "packets": _safe_int(item.get("packets") or item.get("in_pkts")),
                "start_time": start_time,
                "end_time": end_time,
                "action": str(item.get("action") or "").strip().lower(),
                "direction": str(item.get("direction") or "").strip().lower(),
                "region": str(item.get("region") or "").strip(),
                "vpc_id": str(item.get("vpc_id") or item.get("vpc-id") or "").strip(),
                "subnet_id": str(item.get("subnet_id") or item.get("subnet-id") or "").strip(),
                "metadata": item.get("metadata") if isinstance(item.get("metadata"), dict) else {},
            }
        )
    return normalized


def _normalize_aws_flow_records(records: list[dict]) -> list[dict]:
    normalized: list[dict] = []
    for item in records:
        if not isinstance(item, dict):
            continue
        src_ip = str(item.get("srcaddr") or item.get("srcAddr") or "").strip()
        dst_ip = str(item.get("dstaddr") or item.get("dstAddr") or "").strip()
        if not src_ip or not dst_ip:
            normalized.extend(_normalize_generic_flow_records([item]))
            continue
        start_time = _normalize_timestamp_iso(item.get("start"))
        end_time = _normalize_timestamp_iso(item.get("end") or start_time)
        normalized.append(
            {
                "src_ip": src_ip,
                "dst_ip": dst_ip,
                "src_port": _safe_int(item.get("srcport")),
                "dst_port": _safe_int(item.get("dstport")),
                "protocol": _normalize_protocol(item.get("protocol")),
                "bytes": _safe_int(item.get("bytes")),
                "packets": _safe_int(item.get("packets")),
                "start_time": start_time,
                "end_time": end_time,
                "action": str(item.get("action") or "").strip().lower(),
                "direction": str(item.get("flow-direction") or item.get("direction") or "").strip().lower(),
                "region": str(item.get("region") or "").strip(),
                "vpc_id": str(item.get("vpc-id") or item.get("vpc_id") or "").strip(),
                "subnet_id": str(item.get("subnet-id") or item.get("subnet_id") or "").strip(),
                "metadata": {
                    "interface_id": str(item.get("interface-id") or item.get("interface_id") or "").strip(),
                    "log_status": str(item.get("log-status") or item.get("log_status") or "").strip(),
                },
            }
        )
    return normalized


# Flow states of a VNet flow log tuple (field 8); "D" is a denied flow.
_AZURE_FLOW_STATES = {"B", "C", "E", "D"}
# NSG flow logs write the protocol as a letter; VNet flow logs as a number.
_AZURE_PROTOCOL_LETTERS = {"T": "tcp", "U": "udp"}


def _azure_flow_tuple_fields(parts: list[str]) -> dict:
    """Action, direction and counters of one Azure flow tuple.

    Three layouts share the first seven fields (time, src, dst, sport, dport,
    protocol, direction):

    - NSG flow log v1: ``…,decision``                     (8 fields)
    - NSG flow log v2: ``…,decision,state,p→,b→,p←,b←``  (13 fields)
    - VNet flow log:   ``…,state,encryption,p→,b→,p←,b←`` (13 fields; epoch
      in milliseconds, numeric protocol, state ``D`` for a denied flow)

    Counters are summed over both directions, like the AWS and GCP records.
    """
    decision = parts[7].upper() if len(parts) > 7 else ""
    vnet = decision in _AZURE_FLOW_STATES and len(parts) > 8 and parts[8].upper() not in _AZURE_FLOW_STATES
    if vnet:
        action = "deny" if decision == "D" else "allow"
        state, encryption = decision, parts[8]
    else:
        action = {"A": "allow", "D": "deny"}.get(decision, decision.lower())
        state, encryption = (parts[8] if len(parts) > 8 else ""), ""
    direction = {"I": "inbound", "O": "outbound"}.get(parts[6].upper(), parts[6].lower()) if len(parts) > 6 else ""
    counters = [_safe_int(parts[i]) if len(parts) > i else 0 for i in (9, 10, 11, 12)]
    return {
        "action": action,
        "direction": direction,
        "packets": counters[0] + counters[2],
        "bytes": counters[1] + counters[3],
        "state": state.upper(),
        "encryption": encryption,
        "format": "vnet" if vnet else ("nsg_v2" if len(parts) > 8 else "nsg_v1"),
    }


def _normalize_azure_flow_records(records: list[dict]) -> list[dict]:
    """Azure NSG (v1 / v2) and VNet flow log tuples into flow records."""
    normalized: list[dict] = []
    for item in records:
        if not isinstance(item, dict):
            continue
        flow_tuples = item.get("flow_tuples") or item.get("flowTuples") or []
        if isinstance(flow_tuples, list) and flow_tuples:
            for tuple_item in flow_tuples:
                parts = [str(p).strip() for p in str(tuple_item or "").split(",")]
                if len(parts) < 6:
                    continue
                src_ip, dst_ip = parts[1], parts[2]
                if not src_ip or not dst_ip:
                    continue
                fields = _azure_flow_tuple_fields(parts)
                timestamp = _normalize_timestamp_iso(parts[0] or item.get("start_time"))
                metadata = {
                    "resource_id": str(item.get("resource_id") or item.get("resourceId") or "").strip(),
                    "rule_name": str(item.get("rule_name") or item.get("ruleName") or "").strip(),
                    "flow_log_format": fields["format"],
                }
                for key in ("acl_id", "target_resource_id"):
                    if item.get(key):
                        metadata[key] = str(item[key]).strip()
                if fields["state"]:
                    metadata["flow_state"] = fields["state"]
                if fields["encryption"]:
                    metadata["encryption"] = fields["encryption"]
                normalized.append(
                    {
                        "src_ip": src_ip,
                        "dst_ip": dst_ip,
                        "src_port": _safe_int(parts[3]),
                        "dst_port": _safe_int(parts[4]),
                        "protocol": _normalize_protocol(_AZURE_PROTOCOL_LETTERS.get(parts[5].upper(), parts[5])),
                        "bytes": fields["bytes"] or _safe_int(item.get("bytes")),
                        "packets": fields["packets"] or _safe_int(item.get("packets")),
                        "start_time": timestamp,
                        "end_time": _normalize_timestamp_iso(item.get("end_time"))
                        if item.get("end_time")
                        else timestamp,
                        "action": fields["action"] or str(item.get("action") or "").strip().lower(),
                        "direction": fields["direction"] or str(item.get("direction") or "").strip().lower(),
                        "region": str(item.get("region") or item.get("location") or "").strip(),
                        "vpc_id": str(item.get("vnet_id") or item.get("vnetId") or "").strip(),
                        "subnet_id": str(item.get("subnet_id") or item.get("subnetId") or "").strip(),
                        "metadata": metadata,
                    }
                )
            continue
        normalized.extend(_normalize_generic_flow_records([item]))
    return normalized


def _normalize_gcp_flow_records(records: list[dict]) -> list[dict]:
    normalized: list[dict] = []
    for item in records:
        if not isinstance(item, dict):
            continue
        raw_conn = item.get("connection")
        conn = raw_conn if isinstance(raw_conn, dict) else {}
        src_ip = str(item.get("src_ip") or item.get("srcIp") or conn.get("src_ip") or conn.get("srcIp") or "").strip()
        dst_ip = str(
            item.get("dst_ip")
            or item.get("dest_ip")
            or item.get("destIp")
            or conn.get("dest_ip")
            or conn.get("destIp")
            or ""
        ).strip()
        if not src_ip or not dst_ip:
            continue
        bytes_total = _safe_int(item.get("bytes"))
        if bytes_total <= 0:
            bytes_total = _safe_int(item.get("bytes_sent")) + _safe_int(item.get("bytes_received"))
        packets_total = _safe_int(item.get("packets"))
        if packets_total <= 0:
            packets_total = _safe_int(item.get("packets_sent")) + _safe_int(item.get("packets_received"))
        start_time = _normalize_timestamp_iso(item.get("start_time") or item.get("start"))
        end_time = _normalize_timestamp_iso(item.get("end_time") or item.get("end") or start_time)
        normalized.append(
            {
                "src_ip": src_ip,
                "dst_ip": dst_ip,
                "src_port": _safe_int(item.get("src_port") or conn.get("src_port")),
                "dst_port": _safe_int(item.get("dst_port") or item.get("dest_port") or conn.get("dest_port")),
                "protocol": _normalize_protocol(item.get("protocol") or conn.get("protocol")),
                "bytes": bytes_total,
                "packets": packets_total,
                "start_time": start_time,
                "end_time": end_time,
                "action": str(item.get("disposition") or item.get("action") or "").strip().lower(),
                "direction": str(item.get("direction") or item.get("reporter") or "").strip().lower(),
                "region": str(item.get("region") or item.get("location") or "").strip(),
                "vpc_id": str(item.get("vpc_id") or item.get("network") or "").strip(),
                "subnet_id": str(item.get("subnetwork") or item.get("subnet_id") or "").strip(),
                "metadata": {
                    "instance": str(item.get("instance") or "").strip(),
                    "project_id": str(item.get("project_id") or item.get("projectId") or "").strip(),
                },
            }
        )
    return normalized


def _prepare_flow_ingest_records(provider: str, flow_format: str, records: list[dict]) -> list[dict]:
    normalized_provider = _normalize_provider(provider)
    mode = str(flow_format or "normalized").strip().lower()
    if mode not in _VALID_FLOW_INGEST_FORMATS:
        raise ValueError("unsupported_flow_format")
    if mode != "normalized" and mode != normalized_provider:
        raise ValueError("mismatched_flow_format_provider")
    if mode == "normalized":
        return _normalize_generic_flow_records(records)
    if mode == "aws":
        return _normalize_aws_flow_records(records)
    if mode == "azure":
        return _normalize_azure_flow_records(records)
    return _normalize_gcp_flow_records(records)


def _build_flow_rows_for_ingest(account_id: int, provider: str, records: list[dict]) -> list[tuple]:
    exporter_ip = f"cloud-account-{int(account_id)}"
    flow_type = _FLOW_TYPE_BY_PROVIDER[provider]
    rows: list[tuple] = []
    for record in records:
        rows.append(
            (
                exporter_ip,
                None,
                flow_type,
                str(record.get("src_ip") or ""),
                str(record.get("dst_ip") or ""),
                _safe_int(record.get("src_port")),
                _safe_int(record.get("dst_port")),
                _safe_int(record.get("protocol")),
                _safe_int(record.get("bytes")),
                _safe_int(record.get("packets")),
                0,
                0,
                0,
                0,
                0,
                0,
                _normalize_timestamp_iso(record.get("start_time")),
                _normalize_timestamp_iso(record.get("end_time")),
            )
        )
    return rows


def _summarize_flow_records(records: list[dict]) -> dict:
    unique_sources = set()
    unique_destinations = set()
    actions: dict[str, int] = {}
    directions: dict[str, int] = {}
    total_bytes = 0
    total_packets = 0
    timestamps: list[str] = []

    for record in records:
        src_ip = str(record.get("src_ip") or "").strip()
        dst_ip = str(record.get("dst_ip") or "").strip()
        if src_ip:
            unique_sources.add(src_ip)
        if dst_ip:
            unique_destinations.add(dst_ip)
        total_bytes += _safe_int(record.get("bytes"))
        total_packets += _safe_int(record.get("packets"))
        action = str(record.get("action") or "").strip().lower()
        if action:
            actions[action] = actions.get(action, 0) + 1
        direction = str(record.get("direction") or "").strip().lower()
        if direction:
            directions[direction] = directions.get(direction, 0) + 1
        start_time = str(record.get("start_time") or "").strip()
        end_time = str(record.get("end_time") or "").strip()
        if start_time:
            timestamps.append(start_time)
        if end_time:
            timestamps.append(end_time)

    return {
        "flow_count": len(records),
        "total_bytes": total_bytes,
        "total_packets": total_packets,
        "unique_sources": len(unique_sources),
        "unique_destinations": len(unique_destinations),
        "first_ts": min(timestamps) if timestamps else None,
        "last_ts": max(timestamps) if timestamps else None,
        "action_breakdown": actions,
        "direction_breakdown": directions,
    }


def _extract_resource_uid_from_dimensions(dimensions) -> str:
    if not isinstance(dimensions, list):
        return ""
    preferred_keys = {
        "vpcid",
        "subnetid",
        "instanceid",
        "transitgatewayid",
        "networkinterfaceid",
        "loadbalancer",
        "natgatewayid",
        "resourceid",
    }
    first_fallback = ""
    for item in dimensions:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or item.get("Name") or "").strip()
        value = str(item.get("value") or item.get("Value") or "").strip()
        if not value:
            continue
        if not first_fallback:
            first_fallback = value
        if name.lower() in preferred_keys:
            return value
    return first_fallback


def _normalize_generic_traffic_metric_records(records: list[dict]) -> list[dict]:
    normalized: list[dict] = []
    for item in records:
        if not isinstance(item, dict):
            continue
        metric_name = str(item.get("metric_name") or item.get("metricName") or item.get("name") or "").strip()
        if not metric_name:
            continue
        interval_start = _normalize_timestamp_iso(
            item.get("interval_start")
            or item.get("start_time")
            or item.get("start")
            or item.get("timestamp")
            or item.get("time")
        )
        interval_end = _normalize_timestamp_iso(
            item.get("interval_end")
            or item.get("end_time")
            or item.get("end")
            or item.get("timestamp")
            or item.get("time")
            or interval_start
        )
        value = _safe_float(item.get("value"), None)
        if value is None:
            for alt in ("sum", "total", "average", "avg", "maximum", "max", "minimum", "min"):
                value = _safe_float(item.get(alt), None)
                if value is not None:
                    break
        if value is None:
            continue

        metadata = item.get("metadata") if isinstance(item.get("metadata"), dict) else {}
        normalized.append(
            {
                "metric_name": metric_name,
                "metric_namespace": str(item.get("metric_namespace") or item.get("namespace") or "").strip(),
                "resource_uid": str(
                    item.get("resource_uid")
                    or item.get("resource_id")
                    or item.get("resourceId")
                    or item.get("resource")
                    or ""
                ).strip(),
                "direction": str(item.get("direction") or "").strip().lower(),
                "statistic": str(item.get("statistic") or item.get("aggregation") or "").strip().lower(),
                "unit": str(item.get("unit") or "").strip(),
                "value": value,
                "interval_start": interval_start,
                "interval_end": interval_end,
                "metadata": metadata,
            }
        )
    return normalized


def _normalize_aws_traffic_metric_records(records: list[dict]) -> list[dict]:
    normalized: list[dict] = []
    for item in records:
        if not isinstance(item, dict):
            continue
        metric_name = str(item.get("MetricName") or item.get("metric_name") or "").strip()
        if not metric_name:
            normalized.extend(_normalize_generic_traffic_metric_records([item]))
            continue
        timestamp = _normalize_timestamp_iso(item.get("Timestamp") or item.get("timestamp"))
        value = _safe_float(item.get("Value"), None)
        statistic = str(item.get("Statistic") or item.get("statistic") or "").strip().lower()
        if value is None:
            for alt in ("Sum", "Average", "Maximum", "Minimum", "SampleCount"):
                value = _safe_float(item.get(alt), None)
                if value is not None:
                    statistic = statistic or alt.lower()
                    break
        if value is None:
            continue
        # A CloudWatch timestamp marks the start of the aggregation period;
        # keep the period width so downstream rate math can normalize.
        interval_end = timestamp
        period_seconds = _safe_int(item.get("PeriodSeconds"))
        if period_seconds and timestamp:
            try:
                start_dt = datetime.fromisoformat(str(timestamp).replace("Z", "+00:00"))
                interval_end = (start_dt + timedelta(seconds=period_seconds)).isoformat()
            except ValueError:
                interval_end = timestamp
        dimensions = item.get("Dimensions")
        metadata = {
            "dimensions": dimensions if isinstance(dimensions, list) else [],
        }
        normalized.append(
            {
                "metric_name": metric_name,
                "metric_namespace": str(item.get("Namespace") or item.get("namespace") or "").strip(),
                "resource_uid": _extract_resource_uid_from_dimensions(dimensions),
                "direction": str(item.get("direction") or "").strip().lower(),
                "statistic": statistic,
                "unit": str(item.get("Unit") or item.get("unit") or "").strip(),
                "value": value,
                "interval_start": timestamp,
                "interval_end": interval_end,
                "metadata": metadata,
            }
        )
    return normalized


def _normalize_azure_traffic_metric_records(records: list[dict]) -> list[dict]:
    normalized: list[dict] = []
    for item in records:
        if not isinstance(item, dict):
            continue
        metric_name_raw = item.get("metricName")
        if isinstance(metric_name_raw, dict):
            metric_name = str(metric_name_raw.get("value") or metric_name_raw.get("localizedValue") or "").strip()
        else:
            metric_name = str(metric_name_raw or item.get("metric_name") or "").strip()
        if not metric_name:
            normalized.extend(_normalize_generic_traffic_metric_records([item]))
            continue
        value = None
        statistic = ""
        for alt_name, alt_stat in (("total", "total"), ("average", "avg"), ("maximum", "max"), ("minimum", "min")):
            alt = _safe_float(item.get(alt_name), None)
            if alt is not None:
                value = alt
                statistic = alt_stat
                break
        if value is None:
            value = _safe_float(item.get("value"), None)
        if value is None:
            continue
        timestamp = _normalize_timestamp_iso(item.get("timeStamp") or item.get("timestamp"))
        normalized.append(
            {
                "metric_name": metric_name,
                "metric_namespace": str(item.get("namespace") or "azure.monitor").strip(),
                "resource_uid": str(item.get("resourceId") or item.get("resource_id") or "").strip(),
                "direction": str(item.get("direction") or "").strip().lower(),
                "statistic": str(item.get("statistic") or statistic).strip().lower(),
                "unit": str(item.get("unit") or "").strip(),
                "value": value,
                "interval_start": timestamp,
                "interval_end": timestamp,
                "metadata": item.get("metadata") if isinstance(item.get("metadata"), dict) else {},
            }
        )
    return normalized


def _normalize_gcp_traffic_metric_records(records: list[dict]) -> list[dict]:
    normalized: list[dict] = []
    for item in records:
        if not isinstance(item, dict):
            continue
        raw_metric = item.get("metric")
        metric = raw_metric if isinstance(raw_metric, dict) else {}
        raw_resource = item.get("resource")
        resource = raw_resource if isinstance(raw_resource, dict) else {}
        points = item.get("points") if isinstance(item.get("points"), list) else []
        metric_name = str(item.get("metric_name") or item.get("metricType") or metric.get("type") or "").strip()
        if not metric_name:
            normalized.extend(_normalize_generic_traffic_metric_records([item]))
            continue
        raw_resource_labels = resource.get("labels")
        resource_labels = raw_resource_labels if isinstance(raw_resource_labels, dict) else {}
        resource_uid = str(
            resource_labels.get("instance_id")
            or resource_labels.get("subnetwork_name")
            or resource_labels.get("network_name")
            or item.get("resource_id")
            or ""
        ).strip()
        if not points:
            value = _safe_float(item.get("value"), None)
            if value is None:
                continue
            ts = _normalize_timestamp_iso(item.get("timestamp") or item.get("time"))
            normalized.append(
                {
                    "metric_name": metric_name,
                    "metric_namespace": str(item.get("metric_namespace") or "gcp.monitoring").strip(),
                    "resource_uid": resource_uid,
                    "direction": str(item.get("direction") or "").strip().lower(),
                    "statistic": str(item.get("statistic") or "").strip().lower(),
                    "unit": str(item.get("unit") or "").strip(),
                    "value": value,
                    "interval_start": ts,
                    "interval_end": ts,
                    "metadata": item.get("metadata") if isinstance(item.get("metadata"), dict) else {},
                }
            )
            continue
        for point in points:
            if not isinstance(point, dict):
                continue
            raw_interval = point.get("interval")
            interval = raw_interval if isinstance(raw_interval, dict) else {}
            raw_value_obj = point.get("value")
            value_obj = raw_value_obj if isinstance(raw_value_obj, dict) else {}
            value = None
            for key in ("doubleValue", "int64Value", "distributionValue"):
                if key == "distributionValue":
                    dist = value_obj.get(key)
                    if isinstance(dist, dict):
                        value = _safe_float(dist.get("mean"), None)
                else:
                    value = _safe_float(value_obj.get(key), None)
                if value is not None:
                    break
            if value is None:
                continue
            normalized.append(
                {
                    "metric_name": metric_name,
                    "metric_namespace": str(item.get("metric_namespace") or "gcp.monitoring").strip(),
                    "resource_uid": resource_uid,
                    "direction": str(item.get("direction") or "").strip().lower(),
                    "statistic": str(item.get("statistic") or "").strip().lower(),
                    "unit": str(item.get("unit") or "").strip(),
                    "value": value,
                    "interval_start": _normalize_timestamp_iso(interval.get("startTime") or point.get("startTime")),
                    "interval_end": _normalize_timestamp_iso(interval.get("endTime") or point.get("endTime")),
                    "metadata": {
                        "metric_labels": metric.get("labels") if isinstance(metric.get("labels"), dict) else {},
                        "resource_labels": resource_labels,
                    },
                }
            )
    return normalized


def _prepare_traffic_metric_ingest_records(provider: str, ingest_format: str, records: list[dict]) -> list[dict]:
    normalized_provider = _normalize_provider(provider)
    mode = str(ingest_format or "normalized").strip().lower()
    if mode not in _VALID_TRAFFIC_INGEST_FORMATS:
        raise ValueError("unsupported_traffic_format")
    if mode != "normalized" and mode != normalized_provider:
        raise ValueError("mismatched_traffic_format_provider")
    if mode == "normalized":
        return _normalize_generic_traffic_metric_records(records)
    if mode == "aws":
        return _normalize_aws_traffic_metric_records(records)
    if mode == "azure":
        return _normalize_azure_traffic_metric_records(records)
    return _normalize_gcp_traffic_metric_records(records)


def _build_traffic_metric_rows_for_ingest(
    account_id: int,
    provider: str,
    records: list[dict],
    *,
    source: str,
) -> list[tuple]:
    rows: list[tuple] = []
    for record in records:
        rows.append(
            (
                int(account_id),
                provider,
                str(record.get("metric_name") or "").strip(),
                str(record.get("metric_namespace") or "").strip(),
                str(record.get("resource_uid") or "").strip(),
                str(record.get("direction") or "").strip().lower(),
                str(record.get("statistic") or "").strip().lower(),
                str(record.get("unit") or "").strip(),
                _safe_float(record.get("value")),
                _normalize_timestamp_iso(record.get("interval_start")),
                _normalize_timestamp_iso(record.get("interval_end")),
                json.dumps(record.get("metadata") or {})[:2000],
                source,
            )
        )
    return rows


def _summarize_traffic_metric_records(records: list[dict]) -> dict:
    metric_names = set()
    resource_uids = set()
    values: list[float] = []
    timestamps: list[str] = []
    for record in records:
        metric_name = str(record.get("metric_name") or "").strip()
        resource_uid = str(record.get("resource_uid") or "").strip()
        if metric_name:
            metric_names.add(metric_name)
        if resource_uid:
            resource_uids.add(resource_uid)
        value = _safe_float(record.get("value"), None)
        if value is not None:
            values.append(value)
        start_time = str(record.get("interval_start") or "").strip()
        end_time = str(record.get("interval_end") or "").strip()
        if start_time:
            timestamps.append(start_time)
        if end_time:
            timestamps.append(end_time)

    total = sum(values) if values else 0.0
    return {
        "sample_count": len(records),
        "metric_count": len(metric_names),
        "resource_count": len(resource_uids),
        "total_value": total,
        "avg_value": (total / len(values)) if values else 0.0,
        "min_value": min(values) if values else 0.0,
        "max_value": max(values) if values else 0.0,
        "first_ts": min(timestamps) if timestamps else None,
        "last_ts": max(timestamps) if timestamps else None,
    }


def _sample_snapshot_for_provider(provider: str) -> tuple[list[dict], list[dict]]:
    # Shared with the Topology map, which draws these discoveries too.
    if provider == "aws":
        return build_aws_sample()
    if provider == "azure":
        return build_azure_sample()
    return build_gcp_sample()


async def _resolve_hybrid_hosts(connect_host_ids: list[int]) -> list[dict]:
    hosts = []
    if connect_host_ids:
        valid_ids: list[int] = []
        for host_id in connect_host_ids:
            try:
                parsed = int(host_id)
            except Exception:
                continue
            if parsed > 0:
                valid_ids.append(parsed)
        if valid_ids:
            hosts = await db.get_hosts_by_ids(valid_ids)
    if not hosts:
        hosts = (await db.get_all_hosts())[:2]
    return hosts


def _pick_hybrid_entry(provider: str, resources: list[dict]) -> tuple[str, str]:
    preferred_types = {
        "aws": ["direct_connect", "vpn_connection", "transit_gateway", "vpc"],
        "azure": ["expressroute", "virtual_network_gateway", "vnet"],
        "gcp": ["ha_vpn_gateway", "cloud_router", "vpc"],
    }.get(provider, ["vpc", "vnet"])

    type_to_conn = {
        "direct_connect": "direct_connect",
        "vpn_connection": "vpn",
        "transit_gateway": "transit_gateway_attachment",
        "expressroute": "expressroute",
        "virtual_network_gateway": "vpn",
        "ha_vpn_gateway": "vpn",
        "cloud_router": "router_attachment",
        "vpc": "vpn",
        "vnet": "vpn",
    }

    by_type: dict[str, list[dict]] = {}
    for resource in resources:
        resource_type = str(resource.get("resource_type") or "").strip().lower()
        by_type.setdefault(resource_type, []).append(resource)

    for wanted_type in preferred_types:
        candidates = by_type.get(wanted_type, [])
        if candidates:
            chosen = candidates[0]
            uid = str(chosen.get("resource_uid") or "").strip()
            if uid:
                return uid, type_to_conn.get(wanted_type, "vpn")
    return "", "vpn"


async def _build_hybrid_links(
    account: dict,
    resources: list[dict],
    connect_host_ids: list[int],
    *,
    source: str,
) -> list[dict]:
    provider = str(account.get("provider") or "").strip().lower()
    entry_uid, entry_link_type = _pick_hybrid_entry(provider, resources)
    if not entry_uid:
        return []

    hosts = await _resolve_hybrid_hosts(connect_host_ids)
    links: list[dict] = []
    for host in hosts:
        links.append(
            {
                "provider": provider,
                "host_id": host.get("id"),
                "host_label": host.get("hostname") or host.get("ip_address") or f"host-{host.get('id')}",
                "cloud_resource_uid": entry_uid,
                "connection_type": entry_link_type,
                # These edges are inferred from inventory pairing, not measured
                # tunnel state — never claim "up" for a link nothing verified.
                "state": "unverified",
                "metadata": {
                    "source": source,
                    "synthetic": True,
                    "host_ip": host.get("ip_address"),
                },
            }
        )
    return links


async def _build_sample_discovery_snapshot(
    account: dict,
    connect_host_ids: list[int],
    include_hybrid_links: bool,
) -> tuple[list[dict], list[dict], list[dict]]:
    provider = str(account.get("provider") or "").strip().lower()
    resources, connections = _sample_snapshot_for_provider(provider)
    if not include_hybrid_links:
        return resources, connections, []
    hybrid_links = await _build_hybrid_links(account, resources, connect_host_ids, source="sample")
    return resources, connections, hybrid_links


async def _build_live_discovery_snapshot(
    account: dict,
    connect_host_ids: list[int],
    include_hybrid_links: bool,
    progress: ProgressCallback | None = None,
) -> tuple[list[dict], list[dict], list[dict]]:
    resources, connections = await asyncio.to_thread(collect_provider_snapshot, account, progress)
    if not include_hybrid_links:
        return resources, connections, []
    if progress is not None:
        progress({"phase": "hybrid links"})
    hybrid_links = await _build_hybrid_links(account, resources, connect_host_ids, source="live")
    return resources, connections, hybrid_links


async def run_scheduled_discovery() -> dict:
    """Refresh live topology snapshots for all enabled cloud accounts.

    Called from the scheduled discovery loop. Failures keep the last
    known-good snapshot and mark the account's sync status instead.
    """
    accounts = await db.list_cloud_accounts(enabled_only=True)
    refreshed = 0
    errors: list[str] = []
    for account in accounts:
        account_id = int(account["id"])
        if account.get("auth_type") == "sample":
            continue  # bundled demo data; there is nothing to discover live
        try:
            existing_links = await db.get_cloud_hybrid_links(account_id=account_id)
            host_ids = sorted({int(link["host_id"]) for link in existing_links if link.get("host_id")})
            # Tracked like a manual discovery, so the map's sources show its progress.
            with _tracked_discovery(account_id) as progress:
                resources, connections, hybrid_links = await _build_live_discovery_snapshot(
                    account,
                    host_ids,
                    bool(host_ids),
                    progress,
                )
            await db.replace_cloud_discovery_snapshot(
                account_id,
                resources=resources,
                connections=connections,
                hybrid_links=hybrid_links,
                sync_status="success",
                sync_message=with_skipped_note("Scheduled live discovery refresh", resources),
            )
            refreshed += 1
            _topology_changed()
            await _availability_changed(account.get("provider"))
            await _virtualization_changed(account_id)
        except CloudCollectorError as exc:
            message = getattr(exc, "user_message", "") or str(exc) or type(exc).__name__
            LOGGER.warning(
                "scheduled cloud discovery failed account_id=%s: %s",
                account_id,
                message,
            )
            await db.set_cloud_account_sync_status(account_id, status="error", message=message)
            errors.append(f"account {account_id}: {message}")
        except Exception:
            LOGGER.error(
                "scheduled cloud discovery unexpected failure account_id=%s",
                account_id,
                exc_info=True,
            )
            await db.set_cloud_account_sync_status(
                account_id,
                status="error",
                message="Scheduled discovery failed",
            )
            errors.append(f"account {account_id}: unexpected error")
    return {"accounts": len(accounts), "refreshed": refreshed, "errors": errors}


async def _hidden(request: Request | None) -> bool:
    """Whether the caller is limited to selected inventory groups: cloud
    accounts and their data are hidden from it."""
    return (await request_scope(request)).restricted


@router.get("/api/cloud/providers")
@scope_exempt("the provider catalogue and collector capabilities: no account or host data")
async def cloud_providers_api():
    capabilities = get_provider_capabilities()
    providers = []
    for provider_id in sorted(_VALID_PROVIDERS):
        info = _PROVIDER_INFO[provider_id]
        caps = capabilities.get(provider_id, {"live_supported": False, "missing_dependencies": []})
        providers.append(
            {
                "id": provider_id,
                "name": info["name"],
                "focus_constructs": list(info["focus_constructs"]),
                "live_supported": bool(caps.get("live_supported")),
                "missing_dependencies": list(caps.get("missing_dependencies") or []),
            }
        )
    return {"providers": providers, "count": len(providers)}


@router.get("/api/cloud/accounts")
@scoped("hidden")
async def cloud_accounts_api(
    provider: str | None = Query(default=None),
    enabled_only: bool = Query(default=False),
    request: Request = None,  # type: ignore[assignment]
):
    if await _hidden(request):
        return {"accounts": [], "count": 0}
    try:
        normalized_provider = _normalize_provider(provider) if provider else None
    except ValueError:
        raise HTTPException(status_code=400, detail="Unsupported cloud provider") from None

    accounts = await db.list_cloud_accounts(provider=normalized_provider, enabled_only=enabled_only)
    return {"accounts": [_serialize_account(a) for a in accounts], "count": len(accounts)}


@router.post("/api/cloud/accounts", status_code=201, dependencies=[Depends(admin_session)])
@scoped("admin")
async def create_cloud_account_api(body: CloudAccountCreate, request: Request):
    try:
        provider = _normalize_provider(body.provider)
    except ValueError:
        raise HTTPException(status_code=400, detail="Unsupported cloud provider") from None

    session = _get_session(request) or {}
    user = session.get("user", "")
    account = await db.create_cloud_account(
        provider=provider,
        name=body.name.strip(),
        account_identifier=body.account_identifier.strip(),
        region_scope=body.region_scope.strip(),
        auth_type=body.auth_type.strip() or "manual",
        auth_config_json=body.auth_config,
        notes=body.notes.strip(),
        enabled=1 if body.enabled else 0,
        created_by=user,
    )
    if not account:
        raise HTTPException(status_code=500, detail="Failed to create cloud account")
    _topology_changed()

    await _audit(
        "cloud_visibility",
        "create_account",
        user=user,
        detail=f"{provider}:{body.name.strip()}",
        correlation_id=_corr_id(request),
    )
    return {"ok": True, "account": _serialize_account(account)}


@router.put("/api/cloud/accounts/{account_id}", dependencies=[Depends(admin_session)])
@scoped("admin")
async def update_cloud_account_api(account_id: int, body: CloudAccountUpdate, request: Request):
    existing = await db.get_cloud_account(account_id)
    if not existing:
        raise HTTPException(status_code=404, detail="Cloud account not found")

    updates = body.model_dump(exclude_none=True)
    clear_auth_config = bool(updates.pop("clear_auth_config", False))
    if "provider" in updates:
        try:
            updates["provider"] = _normalize_provider(updates.get("provider"))
        except ValueError:
            raise HTTPException(status_code=400, detail="Unsupported cloud provider") from None
    if "auth_config" in updates:
        auth_config = updates.pop("auth_config")
        # Stored credentials are write-only, so the edit form can't re-submit
        # them: an empty dict here means "unchanged", not "erase".
        if auth_config:
            updates["auth_config_json"] = auth_config
    if clear_auth_config:
        updates["auth_config_json"] = {}

    updated = await db.update_cloud_account(account_id, **updates)
    if not updated:
        raise HTTPException(status_code=404, detail="Cloud account not found")
    _topology_changed()

    session = _get_session(request) or {}
    await _audit(
        "cloud_visibility",
        "update_account",
        user=session.get("user", ""),
        detail=f"account_id={account_id}",
        correlation_id=_corr_id(request),
    )
    return {"ok": True, "account": _serialize_account(updated)}


@router.delete("/api/cloud/accounts/{account_id}", dependencies=[Depends(admin_session)])
@scoped("admin")
async def delete_cloud_account_api(account_id: int, request: Request):
    existing = await db.get_cloud_account(account_id)
    if not existing:
        raise HTTPException(status_code=404, detail="Cloud account not found")
    deleted = await db.delete_cloud_account(account_id)
    if not deleted:
        raise HTTPException(status_code=404, detail="Cloud account not found")
    _topology_changed()

    session = _get_session(request) or {}
    await _audit(
        "cloud_visibility",
        "delete_account",
        user=session.get("user", ""),
        detail=f"account_id={account_id}",
        correlation_id=_corr_id(request),
    )
    return {"ok": True}


@router.post("/api/cloud/accounts/{account_id}/validate", dependencies=[Depends(admin_session)])
@scoped("admin")
async def validate_cloud_account_api(account_id: int, request: Request, body: CloudValidationRequest | None = None):
    account = await db.get_cloud_account(account_id)
    if not account:
        raise HTTPException(status_code=404, detail="Cloud account not found")

    payload = body or CloudValidationRequest()
    mode = (payload.mode or "live").strip().lower()
    if mode not in {"live", "sample"}:
        raise HTTPException(status_code=400, detail="Unsupported validation mode")

    provider = str(account.get("provider") or "").strip().lower()
    capabilities = get_provider_capabilities().get(provider, {})
    missing_dependencies = list(capabilities.get("missing_dependencies") or [])

    valid = True
    status = "ready"
    message = "Cloud validation succeeded"
    resources: list[dict] = []
    connections: list[dict] = []

    if mode == "sample":
        status = "sample"
        message = "Sample-mode validation succeeded"
    else:
        try:
            resources, connections = await asyncio.to_thread(collect_provider_snapshot, account)
            message = with_skipped_note("Live provider validation succeeded", resources)
        except CloudCollectorUnavailable:
            valid = False
            status = "unavailable"
            message = "Live collector dependencies are not installed"
        except CloudCollectorAuthError as exc:
            valid = False
            status = "auth_error"
            message = exc.user_message or "Live provider authentication/configuration failed"
        except CloudCollectorExecutionError as exc:
            valid = False
            status = "execution_error"
            message = exc.user_message or "Live provider validation failed"
        except Exception:
            valid = False
            status = "error"
            message = "Cloud validation failed. Check server logs for details."
            LOGGER.error("cloud validation failed for account_id=%s", account_id, exc_info=True)

    session = _get_session(request) or {}
    await _audit(
        "cloud_visibility",
        "validate_account",
        user=session.get("user", ""),
        detail=f"account_id={account_id} mode={mode} status={status}",
        correlation_id=_corr_id(request),
    )
    return {
        "ok": True,
        "account_id": account_id,
        "provider": provider,
        "mode": mode,
        "valid": valid,
        "status": status,
        "message": message,
        "missing_dependencies": missing_dependencies,
        "resource_sample_count": len(resources),
        "connection_sample_count": len(connections),
    }


@router.post("/api/cloud/accounts/{account_id}/flow-logs/ingest", dependencies=[Depends(admin_session)])
@scoped("admin")
async def ingest_cloud_flow_logs_api(account_id: int, request: Request, body: CloudFlowIngestRequest):
    account = await db.get_cloud_account(account_id)
    if not account:
        raise HTTPException(status_code=404, detail="Cloud account not found")

    flow_format = str(body.format or "normalized").strip().lower()
    if flow_format not in _VALID_FLOW_INGEST_FORMATS:
        raise HTTPException(status_code=400, detail="Unsupported cloud flow ingestion format")
    if not isinstance(body.records, list) or not body.records:
        raise HTTPException(status_code=400, detail="Flow ingestion requires at least one record")
    if len(body.records) > 10000:
        raise HTTPException(status_code=400, detail="Flow ingestion payload exceeds 10,000 records")

    provider = str(account.get("provider") or "").strip().lower()
    try:
        normalized_records = _prepare_flow_ingest_records(provider, flow_format, body.records)
    except ValueError as exc:
        if str(exc) == "mismatched_flow_format_provider":
            raise HTTPException(status_code=400, detail="Flow format must match cloud account provider") from None
        raise HTTPException(status_code=400, detail="Unsupported cloud flow ingestion format") from None

    if not normalized_records:
        raise HTTPException(status_code=400, detail="No valid flow records found in payload")

    flow_rows = _build_flow_rows_for_ingest(account_id, provider, normalized_records)
    inserted = await db.create_flow_records_batch(flow_rows)
    summary = _summarize_flow_records(normalized_records)
    skipped = max(0, len(body.records) - len(normalized_records))

    if body.emit_event:
        message = f"Cloud flow ingest account_id={account_id} provider={provider} ingested={inserted} skipped={skipped}"
        raw_data = json.dumps(
            {
                "account_id": account_id,
                "provider": provider,
                "format": flow_format,
                "source": str(body.source or "api"),
                "summary": summary,
            }
        )[:2000]
        await db.create_trap_syslog_event(
            source_ip=f"cloud:{provider}:{account_id}",
            event_type="cloud_flow",
            facility="cloud",
            severity="info",
            message=message,
            raw_data=raw_data,
        )

    session = _get_session(request) or {}
    await _audit(
        "cloud_visibility",
        "ingest_flow_logs",
        user=session.get("user", ""),
        detail=(
            f"account_id={account_id} provider={provider} format={flow_format} ingested={inserted} skipped={skipped}"
        ),
        correlation_id=_corr_id(request),
    )
    return {
        "ok": True,
        "account_id": account_id,
        "provider": provider,
        "format": flow_format,
        "source": str(body.source or "api"),
        "ingested": inserted,
        "skipped": skipped,
        "summary": summary,
    }


@router.post("/api/cloud/accounts/{account_id}/traffic-metrics/ingest", dependencies=[Depends(admin_session)])
@scoped("admin")
async def ingest_cloud_traffic_metrics_api(account_id: int, request: Request, body: CloudTrafficMetricIngestRequest):
    account = await db.get_cloud_account(account_id)
    if not account:
        raise HTTPException(status_code=404, detail="Cloud account not found")

    ingest_format = str(body.format or "normalized").strip().lower()
    if ingest_format not in _VALID_TRAFFIC_INGEST_FORMATS:
        raise HTTPException(status_code=400, detail="Unsupported cloud traffic metric ingestion format")
    if not isinstance(body.records, list) or not body.records:
        raise HTTPException(status_code=400, detail="Traffic metric ingestion requires at least one record")
    if len(body.records) > 20000:
        raise HTTPException(status_code=400, detail="Traffic metric ingestion payload exceeds 20,000 records")

    provider = str(account.get("provider") or "").strip().lower()
    try:
        normalized_records = _prepare_traffic_metric_ingest_records(provider, ingest_format, body.records)
    except ValueError as exc:
        if str(exc) == "mismatched_traffic_format_provider":
            raise HTTPException(
                status_code=400, detail="Traffic metric format must match cloud account provider"
            ) from None
        raise HTTPException(status_code=400, detail="Unsupported cloud traffic metric ingestion format") from None

    if not normalized_records:
        raise HTTPException(status_code=400, detail="No valid traffic metric records found in payload")

    metric_rows = _build_traffic_metric_rows_for_ingest(
        account_id,
        provider,
        normalized_records,
        source=str(body.source or "api"),
    )
    inserted = await db.create_cloud_traffic_metrics_batch(metric_rows)
    skipped = max(0, len(body.records) - len(normalized_records))
    summary = _summarize_traffic_metric_records(normalized_records)

    if body.emit_event:
        message = (
            f"Cloud traffic metric ingest account_id={account_id} provider={provider} "
            f"ingested={inserted} skipped={skipped}"
        )
        raw_data = json.dumps(
            {
                "account_id": account_id,
                "provider": provider,
                "format": ingest_format,
                "source": str(body.source or "api"),
                "summary": summary,
            }
        )[:2000]
        await db.create_trap_syslog_event(
            source_ip=f"cloud:{provider}:{account_id}",
            event_type="cloud_traffic_metric",
            facility="cloud",
            severity="info",
            message=message,
            raw_data=raw_data,
        )

    session = _get_session(request) or {}
    await _audit(
        "cloud_visibility",
        "ingest_traffic_metrics",
        user=session.get("user", ""),
        detail=(
            f"account_id={account_id} provider={provider} format={ingest_format} ingested={inserted} skipped={skipped}"
        ),
        correlation_id=_corr_id(request),
    )
    return {
        "ok": True,
        "account_id": account_id,
        "provider": provider,
        "format": ingest_format,
        "source": str(body.source or "api"),
        "ingested": inserted,
        "skipped": skipped,
        "summary": summary,
    }


@router.get("/api/cloud/accounts/{account_id}/discover/progress", dependencies=[Depends(admin_session)])
@scoped("admin")
async def cloud_discovery_progress_api(account_id: int):
    """How far the running discovery of this account is, polled while the discover request is in flight."""
    progress = discovery_progress(account_id)
    return {"running": progress is not None, "progress": progress or {}}


@router.post("/api/cloud/accounts/{account_id}/discover", dependencies=[Depends(admin_session)])
@scoped("admin")
async def discover_cloud_account_api(account_id: int, request: Request, body: CloudDiscoveryRequest | None = None):
    with _tracked_discovery(account_id) as progress:
        return await _discover_cloud_account(account_id, request, body, progress)


async def _discover_cloud_account(
    account_id: int,
    request: Request,
    body: CloudDiscoveryRequest | None,
    progress: ProgressCallback,
) -> dict[str, Any]:
    account = await db.get_cloud_account(account_id)
    if not account:
        raise HTTPException(status_code=404, detail="Cloud account not found")

    payload = body or CloudDiscoveryRequest()
    requested_mode = (payload.mode or "auto").strip().lower()
    if requested_mode not in {"sample", "live", "auto"}:
        raise HTTPException(status_code=400, detail="Unsupported discovery mode")

    effective_mode = requested_mode
    fallback_used = False
    sync_status = "success"
    sync_message = ""

    failure_status_code = 502

    try:
        if requested_mode == "sample":
            resources, connections, hybrid_links = await _build_sample_discovery_snapshot(
                account,
                payload.connect_host_ids,
                payload.include_hybrid_links,
            )
            sync_message = "Sample discovery snapshot refreshed"
        else:
            try:
                resources, connections, hybrid_links = await _build_live_discovery_snapshot(
                    account,
                    payload.connect_host_ids,
                    payload.include_hybrid_links,
                    progress,
                )
                effective_mode = "live"
                # Sections skipped for missing permissions do not fail the
                # discovery; the message says which IAM actions to add.
                sync_message = with_skipped_note("Live provider discovery snapshot refreshed", resources)
            except CloudCollectorUnavailable:
                sync_status = "error"
                sync_message = "Live discovery dependencies are not installed"
                failure_status_code = 503
            except CloudCollectorAuthError as exc:
                sync_status = "error"
                sync_message = exc.user_message or "Live discovery authentication/configuration failed"
                failure_status_code = 400
            except CloudCollectorExecutionError as exc:
                sync_status = "error"
                sync_message = exc.user_message or "Live provider discovery failed"
                failure_status_code = 502

        if sync_status == "error":
            # Live discovery failed: keep the last-known-good snapshot and
            # report the failure. Replacing real discovered topology with
            # fabricated sample data would make the dashboard show fiction;
            # sample data is only ever written when explicitly requested
            # (mode="sample").
            LOGGER.warning(
                "cloud live discovery failed account_id=%s mode=%s: %s",
                account_id,
                requested_mode,
                sync_message,
            )
            await db.set_cloud_account_sync_status(
                account_id,
                status="error",
                message=sync_message,
            )
            if requested_mode == "live":
                raise HTTPException(status_code=failure_status_code, detail=sync_message) from None
            session = _get_session(request) or {}
            await _audit(
                "cloud_visibility",
                "discover_snapshot",
                user=session.get("user", ""),
                detail=f"account_id={account_id} requested_mode={requested_mode} effective_mode=live status=error",
                correlation_id=_corr_id(request),
            )
            return {
                "ok": False,
                "account_id": account_id,
                "requested_mode": requested_mode,
                "effective_mode": "live",
                "fallback_used": False,
                "message": f"{sync_message}; existing snapshot kept",
                "summary": None,
            }

        progress({"phase": "saving"})
        summary = await db.replace_cloud_discovery_snapshot(
            account_id,
            resources=resources,
            connections=connections,
            hybrid_links=hybrid_links,
            sync_status=sync_status,
            sync_message=sync_message,
        )
        _topology_changed()
        await _availability_changed(account.get("provider"))
        await _virtualization_changed(account_id)
    except HTTPException:
        raise
    except Exception:
        LOGGER.error("cloud visibility discovery failed for account_id=%s", account_id, exc_info=True)
        await db.set_cloud_account_sync_status(
            account_id,
            status="error",
            message="Discovery failed. Check server logs for details.",
        )
        raise HTTPException(status_code=500, detail="Cloud discovery failed") from None

    session = _get_session(request) or {}
    await _audit(
        "cloud_visibility",
        "discover_snapshot",
        user=session.get("user", ""),
        detail=f"account_id={account_id} requested_mode={requested_mode} effective_mode={effective_mode}",
        correlation_id=_corr_id(request),
    )
    return {
        "ok": True,
        "account_id": account_id,
        "requested_mode": requested_mode,
        "effective_mode": effective_mode,
        "fallback_used": fallback_used,
        "message": sync_message,
        "summary": summary,
    }


@router.get("/api/cloud/flow-logs/summary")
@scoped("hidden")
async def cloud_flow_summary_api(
    account_id: int | None = Query(default=None),
    provider: str | None = Query(default=None),
    hours: int = Query(default=24, ge=1, le=720),
    request: Request = None,  # type: ignore[assignment]
):
    try:
        normalized_provider = _normalize_provider(provider) if provider else None
    except ValueError:
        raise HTTPException(status_code=400, detail="Unsupported cloud provider") from None

    if await _hidden(request):
        # The summary of no flows: an account that does not exist.
        account_id = _NO_ACCOUNT
    summary = await db.get_cloud_flow_summary(
        account_id=account_id,
        provider=normalized_provider,
        hours=hours,
    )
    return {
        "summary": summary,
        "hours": hours,
        "account_id": account_id,
        "provider": normalized_provider,
    }


@router.get("/api/cloud/flow-logs/top-talkers")
@scoped("hidden")
async def cloud_flow_top_talkers_api(
    account_id: int | None = Query(default=None),
    provider: str | None = Query(default=None),
    hours: int = Query(default=24, ge=1, le=720),
    direction: str = Query(default="src"),
    limit: int = Query(default=20, ge=1, le=200),
    request: Request = None,  # type: ignore[assignment]
):
    try:
        normalized_provider = _normalize_provider(provider) if provider else None
    except ValueError:
        raise HTTPException(status_code=400, detail="Unsupported cloud provider") from None
    direction_mode = str(direction or "src").strip().lower()
    if direction_mode not in {"src", "dst"}:
        raise HTTPException(status_code=400, detail="direction must be 'src' or 'dst'")

    rows = await db.get_cloud_flow_top_talkers(
        account_id=_NO_ACCOUNT if await _hidden(request) else account_id,
        provider=normalized_provider,
        hours=hours,
        direction=direction_mode,
        limit=limit,
    )
    return {
        "talkers": rows,
        "hours": hours,
        "direction": direction_mode,
        "account_id": account_id,
        "provider": normalized_provider,
        "count": len(rows),
    }


@router.get("/api/cloud/flow-logs/timeline")
@scoped("hidden")
async def cloud_flow_timeline_api(
    account_id: int | None = Query(default=None),
    provider: str | None = Query(default=None),
    hours: int = Query(default=24, ge=1, le=720),
    bucket_minutes: int = Query(default=5, ge=1, le=60),
    request: Request = None,  # type: ignore[assignment]
):
    try:
        normalized_provider = _normalize_provider(provider) if provider else None
    except ValueError:
        raise HTTPException(status_code=400, detail="Unsupported cloud provider") from None

    rows = await db.get_cloud_flow_timeline(
        account_id=_NO_ACCOUNT if await _hidden(request) else account_id,
        provider=normalized_provider,
        hours=hours,
        bucket_minutes=bucket_minutes,
    )
    return {
        "timeline": rows,
        "hours": hours,
        "bucket_minutes": bucket_minutes,
        "account_id": account_id,
        "provider": normalized_provider,
        "count": len(rows),
    }


@router.get("/api/cloud/flow-logs/overview")
@scoped("hidden")
async def cloud_flow_overview_api(
    account_id: int | None = Query(default=None),
    provider: str | None = Query(default=None),
    hours: int = Query(default=24, ge=1, le=720),
    limit: int = Query(default=20, ge=1, le=200),
    bucket_minutes: int = Query(default=5, ge=1, le=60),
    request: Request = None,  # type: ignore[assignment]
) -> dict:
    """The cloud flow view from one scan of the records: ``summary``,
    ``top_src`` and ``top_dst`` (the talkers of each direction) and
    ``timeline``, as the summary, top-talkers and timeline endpoints return
    them for the same arguments."""
    try:
        normalized_provider = _normalize_provider(provider) if provider else None
    except ValueError:
        raise HTTPException(status_code=400, detail="Unsupported cloud provider") from None

    found = await db.get_cloud_flow_overview(
        account_id=_NO_ACCOUNT if await _hidden(request) else account_id,
        provider=normalized_provider,
        hours=hours,
        limit=limit,
        bucket_minutes=bucket_minutes,
    )
    return {
        **found,
        "hours": hours,
        "bucket_minutes": bucket_minutes,
        "account_id": account_id,
        "provider": normalized_provider,
    }


@router.get("/api/cloud/traffic-metrics/summary")
@scoped("hidden")
async def cloud_traffic_metric_summary_api(
    account_id: int | None = Query(default=None),
    provider: str | None = Query(default=None),
    hours: int = Query(default=24, ge=1, le=720),
    request: Request = None,  # type: ignore[assignment]
):
    try:
        normalized_provider = _normalize_provider(provider) if provider else None
    except ValueError:
        raise HTTPException(status_code=400, detail="Unsupported cloud provider") from None

    summary = await db.get_cloud_traffic_metric_summary(
        account_id=_NO_ACCOUNT if await _hidden(request) else account_id,
        provider=normalized_provider,
        hours=hours,
    )
    return {
        "summary": summary,
        "hours": hours,
        "account_id": account_id,
        "provider": normalized_provider,
    }


@router.get("/api/cloud/traffic-metrics/timeline")
@scoped("hidden")
async def cloud_traffic_metric_timeline_api(
    account_id: int | None = Query(default=None),
    provider: str | None = Query(default=None),
    metric_name: str | None = Query(default=None),
    hours: int = Query(default=24, ge=1, le=720),
    bucket_minutes: int = Query(default=5, ge=1, le=60),
    request: Request = None,  # type: ignore[assignment]
):
    try:
        normalized_provider = _normalize_provider(provider) if provider else None
    except ValueError:
        raise HTTPException(status_code=400, detail="Unsupported cloud provider") from None

    rows = await db.get_cloud_traffic_metric_timeline(
        account_id=_NO_ACCOUNT if await _hidden(request) else account_id,
        provider=normalized_provider,
        metric_name=metric_name.strip() if metric_name else None,
        hours=hours,
        bucket_minutes=bucket_minutes,
    )
    return {
        "timeline": rows,
        "hours": hours,
        "bucket_minutes": bucket_minutes,
        "account_id": account_id,
        "provider": normalized_provider,
        "metric_name": metric_name,
        "count": len(rows),
    }


@router.get("/api/cloud/traffic-metrics/top-resources")
@scoped("hidden")
async def cloud_traffic_metric_top_resources_api(
    account_id: int | None = Query(default=None),
    provider: str | None = Query(default=None),
    metric_name: str | None = Query(default=None),
    hours: int = Query(default=24, ge=1, le=720),
    limit: int = Query(default=20, ge=1, le=200),
    request: Request = None,  # type: ignore[assignment]
):
    try:
        normalized_provider = _normalize_provider(provider) if provider else None
    except ValueError:
        raise HTTPException(status_code=400, detail="Unsupported cloud provider") from None

    rows = await db.get_cloud_traffic_metric_top_resources(
        account_id=_NO_ACCOUNT if await _hidden(request) else account_id,
        provider=normalized_provider,
        metric_name=metric_name.strip() if metric_name else None,
        hours=hours,
        limit=limit,
    )
    return {
        "resources": rows,
        "hours": hours,
        "account_id": account_id,
        "provider": normalized_provider,
        "metric_name": metric_name,
        "count": len(rows),
    }


@router.get("/api/cloud/resources")
@scoped("hidden")
async def cloud_resources_api(
    account_id: int | None = Query(default=None),
    provider: str | None = Query(default=None),
    resource_type: str | None = Query(default=None),
    request: Request = None,  # type: ignore[assignment]
) -> dict:
    try:
        normalized_provider = _normalize_provider(provider) if provider else None
    except ValueError:
        raise HTTPException(status_code=400, detail="Unsupported cloud provider") from None

    if await _hidden(request):
        return {"resources": [], "count": 0}
    resources = await db.get_cloud_resources(
        account_id=account_id,
        provider=normalized_provider,
        resource_type=(resource_type.strip() if resource_type else None),
    )
    return {"resources": [_with_metadata(r) for r in resources], "count": len(resources)}


@router.get("/api/cloud/connections")
@scoped("hidden")
async def cloud_connections_api(
    account_id: int | None = Query(default=None),
    provider: str | None = Query(default=None),
    request: Request = None,  # type: ignore[assignment]
) -> dict:
    try:
        normalized_provider = _normalize_provider(provider) if provider else None
    except ValueError:
        raise HTTPException(status_code=400, detail="Unsupported cloud provider") from None

    if await _hidden(request):
        return {"connections": [], "count": 0}
    connections = await db.get_cloud_connections(account_id=account_id, provider=normalized_provider)
    return {"connections": [_with_metadata(c) for c in connections], "count": len(connections)}


@router.get("/api/cloud/hybrid-links")
@scoped("hidden")
async def cloud_hybrid_links_api(
    account_id: int | None = Query(default=None),
    provider: str | None = Query(default=None),
    request: Request = None,  # type: ignore[assignment]
) -> dict:
    try:
        normalized_provider = _normalize_provider(provider) if provider else None
    except ValueError:
        raise HTTPException(status_code=400, detail="Unsupported cloud provider") from None

    if await _hidden(request):
        return {"links": [], "count": 0}
    links = await db.get_cloud_hybrid_links(account_id=account_id, provider=normalized_provider)
    return {"links": [_with_metadata(link) for link in links], "count": len(links)}


@router.get("/api/cloud/policies/rules")
@scoped("hidden")
async def cloud_policy_rules_api(
    account_id: int | None = Query(default=None),
    provider: str | None = Query(default=None),
    resource_uid: str | None = Query(default=None),
    direction: str | None = Query(default=None),
    action: str | None = Query(default=None),
    limit: int = Query(default=200, ge=1, le=2000),
    request: Request = None,  # type: ignore[assignment]
) -> dict:
    try:
        provider_value = provider if isinstance(provider, str) else None
        normalized_provider = _normalize_provider(provider_value) if provider_value else None
    except ValueError:
        raise HTTPException(status_code=400, detail="Unsupported cloud provider") from None

    direction_value = direction if isinstance(direction, str) else None
    normalized_direction = str(direction_value or "").strip().lower() or None
    if normalized_direction and normalized_direction not in {"inbound", "outbound", "ingress", "egress"}:
        raise HTTPException(status_code=400, detail="Unsupported policy direction")
    if normalized_direction == "ingress":
        normalized_direction = "inbound"
    elif normalized_direction == "egress":
        normalized_direction = "outbound"

    action_value = action if isinstance(action, str) else None
    normalized_action = str(action_value or "").strip().lower() or None
    if normalized_action and normalized_action not in {"allow", "deny"}:
        raise HTTPException(status_code=400, detail="Unsupported policy action")

    resource_uid_value = resource_uid if isinstance(resource_uid, str) else None

    limit_value = limit if isinstance(limit, int) else 200

    if await _hidden(request):
        return {"rules": [], "count": 0}
    rules = await db.get_cloud_policy_rules(
        account_id=account_id,
        provider=normalized_provider,
        resource_uid=resource_uid_value.strip() if resource_uid_value else None,
        direction=normalized_direction,
        action=normalized_action,
        limit=limit_value,
    )
    return {"rules": [_with_metadata(rule) for rule in rules], "count": len(rules)}


@router.get("/api/cloud/policies/effective")
@scoped("hidden")
async def cloud_policy_effective_views_api(
    account_id: int | None = Query(default=None),
    provider: str | None = Query(default=None),
    request: Request = None,  # type: ignore[assignment]
):
    try:
        provider_value = provider if isinstance(provider, str) else None
        normalized_provider = _normalize_provider(provider_value) if provider_value else None
    except ValueError:
        raise HTTPException(status_code=400, detail="Unsupported cloud provider") from None

    if await _hidden(request):
        return {"resources": [], "count": 0}
    rows = await db.get_cloud_policy_effective_views(account_id=account_id, provider=normalized_provider)
    return {"resources": rows, "count": len(rows)}


@router.get("/api/cloud/topology")
@scoped("hidden")
async def cloud_topology_api(
    account_id: int | None = Query(default=None),
    provider: str | None = Query(default=None),
    request: Request = None,  # type: ignore[assignment]
) -> dict:
    try:
        normalized_provider = _normalize_provider(provider) if provider else None
    except ValueError:
        raise HTTPException(status_code=400, detail="Unsupported cloud provider") from None

    if await _hidden(request):
        # The snapshot of an account that does not exist: empty, same shape.
        account_id = _NO_ACCOUNT
    # Keyed by the query alone: the scope decision is made above, and a
    # scoped caller only ever reaches the _NO_ACCOUNT entry, which is empty.
    key = (account_id, normalized_provider)

    async def build() -> JsonPayload:
        snapshot = await db.get_cloud_topology_snapshot(account_id=account_id, provider=normalized_provider)
        return JsonPayload(
            {
                "accounts": [_serialize_account(a) for a in snapshot.get("accounts", []) if a],
                "resources": [_with_metadata(r) for r in snapshot.get("resources", [])],
                "connections": [_with_metadata(c) for c in snapshot.get("connections", [])],
                "hybrid_links": [_with_metadata(link) for link in snapshot.get("hybrid_links", [])],
                "summary": snapshot.get("summary", {}),
            }
        )

    return json_response(request, await _snapshot_cache.get_or_build(key, build))  # type: ignore[return-value]


# ═══════════════════════════════════════════════════════════════════════════
# Cloud Flow Sync Configuration & Manual Pull
# ═══════════════════════════════════════════════════════════════════════════


class CloudFlowSyncConfigUpdate(BaseModel):
    enabled: bool | None = None
    interval_seconds: int | None = None
    lookback_minutes: int | None = None


class CloudTrafficSyncConfigUpdate(BaseModel):
    enabled: bool | None = None
    interval_seconds: int | None = None
    lookback_minutes: int | None = None


class CloudDiscoverySyncConfigUpdate(BaseModel):
    enabled: bool | None = None
    interval_seconds: int | None = None


@router.get("/api/cloud/discovery-sync/config")
@scope_exempt("the global discovery schedule: no account or host data")
async def get_cloud_discovery_sync_config_api():
    import netcontrol.routes.state as state

    return {"config": dict(state.CLOUD_DISCOVERY_SYNC_CONFIG)}


@router.put("/api/cloud/discovery-sync/config", dependencies=[Depends(admin_session)])
@scoped("admin")
async def update_cloud_discovery_sync_config_api(request: Request, body: CloudDiscoverySyncConfigUpdate):
    import netcontrol.routes.state as state

    current = dict(state.CLOUD_DISCOVERY_SYNC_CONFIG)
    if body.enabled is not None:
        current["enabled"] = body.enabled
    if body.interval_seconds is not None:
        current["interval_seconds"] = body.interval_seconds

    sanitized = state._sanitize_cloud_discovery_sync_config(current)
    state.CLOUD_DISCOVERY_SYNC_CONFIG = sanitized
    await db.set_auth_setting("cloud_discovery_sync", sanitized)

    session = _get_session(request) or {}
    await _audit(
        "cloud_visibility",
        "update_discovery_sync_config",
        user=session.get("user", ""),
        detail=f"enabled={sanitized['enabled']} interval={sanitized['interval_seconds']}s",
        correlation_id=_corr_id(request),
    )
    return {"ok": True, "config": sanitized}


@router.get("/api/cloud/flow-sync/config")
@scoped("hidden")
async def get_cloud_flow_sync_config_api(request: Request = None):  # type: ignore[assignment]
    import netcontrol.routes.state as state

    # The run status reports on the accounts, which a scoped caller does not see.
    status = {} if await _hidden(request) else dict(state.CLOUD_FLOW_SYNC_STATUS)
    return {"config": dict(state.CLOUD_FLOW_SYNC_CONFIG), "status": status}


@router.put("/api/cloud/flow-sync/config", dependencies=[Depends(admin_session)])
@scoped("admin")
async def update_cloud_flow_sync_config_api(request: Request, body: CloudFlowSyncConfigUpdate):
    import netcontrol.routes.state as state

    current = dict(state.CLOUD_FLOW_SYNC_CONFIG)
    if body.enabled is not None:
        current["enabled"] = body.enabled
    if body.interval_seconds is not None:
        current["interval_seconds"] = body.interval_seconds
    if body.lookback_minutes is not None:
        current["lookback_minutes"] = body.lookback_minutes

    sanitized = state._sanitize_cloud_flow_sync_config(current)
    state.CLOUD_FLOW_SYNC_CONFIG = sanitized
    await db.set_auth_setting("cloud_flow_sync", sanitized)

    session = _get_session(request) or {}
    await _audit(
        "cloud_visibility",
        "update_flow_sync_config",
        user=session.get("user", ""),
        detail=f"enabled={sanitized['enabled']} interval={sanitized['interval_seconds']}s",
        correlation_id=_corr_id(request),
    )
    return {"ok": True, "config": sanitized}


@router.post("/api/cloud/flow-sync/pull", dependencies=[Depends(admin_session)])
@scoped("admin")
async def trigger_cloud_flow_sync_api(
    request: Request,
    account_id: int | None = Query(default=None),
    background: bool = Query(default=False),
):
    """Manually trigger cloud flow-log pull for one or all accounts.

    With ``background=true`` the pull runs as a fire-and-forget task and the
    endpoint returns 202 immediately; poll the sync status for the outcome.
    A provider pull can poll for minutes, which would otherwise hold the HTTP
    request past typical reverse-proxy timeouts.
    """
    import netcontrol.routes.state as state
    from netcontrol.routes.cloud_flow_pullers import (
        pull_flow_logs_all_accounts,
        pull_flow_logs_for_account,
    )

    lookback = int(state.CLOUD_FLOW_SYNC_CONFIG.get("lookback_minutes", 15))

    account = None
    if account_id is not None:
        account = await db.get_cloud_account(account_id)
        if not account:
            raise HTTPException(status_code=404, detail="Cloud account not found")

    async def _run() -> tuple[dict, dict]:
        if account is not None:
            result = await pull_flow_logs_for_account(account, lookback_minutes=lookback)
            result["account_id"] = account_id
            status = await persist_cloud_flow_sync_status(
                build_cloud_sync_status(
                    result,
                    source="manual",
                    scope="account",
                    account_id=account_id,
                    account_name=str(account.get("name") or "").strip(),
                )
            )
        else:
            result = await pull_flow_logs_all_accounts(lookback_minutes=lookback)
            status = await persist_cloud_flow_sync_status(build_cloud_sync_status(result, source="manual", scope="all"))
        return result, status

    session = _get_session(request) or {}
    correlation_id = _corr_id(request)

    # `is True` so direct (non-HTTP) invocation with the Query default object
    # stays on the synchronous path.
    if background is True:

        async def _run_logged() -> None:
            try:
                await _run()
            except Exception:
                LOGGER.error("background cloud flow pull failed", exc_info=True)

        task = asyncio.create_task(_run_logged())
        _BACKGROUND_PULL_TASKS.add(task)
        task.add_done_callback(_BACKGROUND_PULL_TASKS.discard)
        await _audit(
            "cloud_visibility",
            "manual_flow_sync_pull",
            user=session.get("user", ""),
            detail=f"account_id={account_id} background=true",
            correlation_id=correlation_id,
        )
        return JSONResponse(
            status_code=202,
            content={"ok": True, "started": True, "account_id": account_id},
        )

    result, status = await _run()
    await _audit(
        "cloud_visibility",
        "manual_flow_sync_pull",
        user=session.get("user", ""),
        detail=f"account_id={account_id} ingested={result.get('ingested', result.get('total_ingested', 0))}",
        correlation_id=correlation_id,
    )
    return {"ok": True, **result, "status": status}


@router.get("/api/cloud/flow-sync/cursors", dependencies=[Depends(admin_session)])
@scoped("admin")
async def get_cloud_flow_sync_cursors_api():
    """Return per-account flow-log sync watermarks (operational internals; admin only)."""
    cursors = await db.list_cloud_flow_sync_cursors()
    for c in cursors:
        c["extra"] = _json_loads_safe(c.get("extra_json"), {})
    return {"cursors": cursors, "count": len(cursors)}


# ═══════════════════════════════════════════════════════════════════════════
# Cloud Traffic Metric Sync Configuration & Manual Pull
# ═══════════════════════════════════════════════════════════════════════════


@router.get("/api/cloud/traffic-sync/config")
@scoped("hidden")
async def get_cloud_traffic_sync_config_api(request: Request = None):  # type: ignore[assignment]
    import netcontrol.routes.state as state

    # The run status reports on the accounts, which a scoped caller does not see.
    status = {} if await _hidden(request) else dict(state.CLOUD_TRAFFIC_METRIC_SYNC_STATUS)
    return {
        "config": dict(state.CLOUD_TRAFFIC_METRIC_SYNC_CONFIG),
        "status": status,
    }


@router.put("/api/cloud/traffic-sync/config", dependencies=[Depends(admin_session)])
@scoped("admin")
async def update_cloud_traffic_sync_config_api(request: Request, body: CloudTrafficSyncConfigUpdate):
    import netcontrol.routes.state as state

    current = dict(state.CLOUD_TRAFFIC_METRIC_SYNC_CONFIG)
    if body.enabled is not None:
        current["enabled"] = body.enabled
    if body.interval_seconds is not None:
        current["interval_seconds"] = body.interval_seconds
    if body.lookback_minutes is not None:
        current["lookback_minutes"] = body.lookback_minutes

    sanitized = state._sanitize_cloud_traffic_metric_sync_config(current)
    state.CLOUD_TRAFFIC_METRIC_SYNC_CONFIG = sanitized
    await db.set_auth_setting("cloud_traffic_metric_sync", sanitized)

    session = _get_session(request) or {}
    await _audit(
        "cloud_visibility",
        "update_traffic_sync_config",
        user=session.get("user", ""),
        detail=f"enabled={sanitized['enabled']} interval={sanitized['interval_seconds']}s",
        correlation_id=_corr_id(request),
    )
    return {"ok": True, "config": sanitized}


@router.post("/api/cloud/traffic-sync/pull", dependencies=[Depends(admin_session)])
@scoped("admin")
async def trigger_cloud_traffic_sync_api(
    request: Request,
    account_id: int | None = Query(default=None),
    background: bool = Query(default=False),
):
    """Manually trigger cloud traffic-metric pull for one or all accounts.

    With ``background=true`` the pull runs as a fire-and-forget task and the
    endpoint returns 202 immediately; poll the sync status for the outcome.
    """
    import netcontrol.routes.state as state
    from netcontrol.routes.cloud_metric_pullers import (
        pull_traffic_metrics_all_accounts,
        pull_traffic_metrics_for_account,
    )

    lookback = int(state.CLOUD_TRAFFIC_METRIC_SYNC_CONFIG.get("lookback_minutes", 15))

    account = None
    if account_id is not None:
        account = await db.get_cloud_account(account_id)
        if not account:
            raise HTTPException(status_code=404, detail="Cloud account not found")

    async def _run() -> tuple[dict, dict]:
        if account is not None:
            result = await pull_traffic_metrics_for_account(account, lookback_minutes=lookback)
            result["account_id"] = account_id
            status = await persist_cloud_traffic_sync_status(
                build_cloud_sync_status(
                    result,
                    source="manual",
                    scope="account",
                    account_id=account_id,
                    account_name=str(account.get("name") or "").strip(),
                )
            )
        else:
            result = await pull_traffic_metrics_all_accounts(lookback_minutes=lookback)
            status = await persist_cloud_traffic_sync_status(
                build_cloud_sync_status(result, source="manual", scope="all")
            )
        return result, status

    session = _get_session(request) or {}
    correlation_id = _corr_id(request)

    # `is True` so direct (non-HTTP) invocation with the Query default object
    # stays on the synchronous path.
    if background is True:

        async def _run_logged() -> None:
            try:
                await _run()
            except Exception:
                LOGGER.error("background cloud traffic pull failed", exc_info=True)

        task = asyncio.create_task(_run_logged())
        _BACKGROUND_PULL_TASKS.add(task)
        task.add_done_callback(_BACKGROUND_PULL_TASKS.discard)
        await _audit(
            "cloud_visibility",
            "manual_traffic_sync_pull",
            user=session.get("user", ""),
            detail=f"account_id={account_id} background=true",
            correlation_id=correlation_id,
        )
        return JSONResponse(
            status_code=202,
            content={"ok": True, "started": True, "account_id": account_id},
        )

    result, status = await _run()
    await _audit(
        "cloud_visibility",
        "manual_traffic_sync_pull",
        user=session.get("user", ""),
        detail=f"account_id={account_id} ingested={result.get('ingested', result.get('total_ingested', 0))}",
        correlation_id=correlation_id,
    )
    return {"ok": True, **result, "status": status}


@router.get("/api/cloud/traffic-sync/cursors", dependencies=[Depends(admin_session)])
@scoped("admin")
async def get_cloud_traffic_sync_cursors_api():
    """Return per-account traffic-metric sync watermarks (operational internals; admin only)."""
    cursors = await db.list_cloud_traffic_metric_sync_cursors()
    for c in cursors:
        c["extra"] = _json_loads_safe(c.get("extra_json"), {})
    return {"cursors": cursors, "count": len(cursors)}
