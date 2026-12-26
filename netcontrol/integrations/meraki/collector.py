"""Meraki organization collector - gathers every payload a topology build needs.

``collect_organization`` walks one organization with a :class:`MerakiClient`
and returns the *raw* API payloads keyed by scope (org / network / device).
It does no interpretation - ``normalize.build_snapshot`` owns that - so the
two halves can be tested independently and a saved raw capture can be
re-normalised without touching the network.

Failure policy: a topology build over hundreds of networks must not abort
because one endpoint is unavailable. Org-wide inventory calls (networks,
devices) are required; everything else is best-effort:

  - HTTP 400/404 mean "feature not configured / not applicable here" (VLANs
    disabled, switch is not layer-3, ...) and are silently skipped
  - anything else (403 scope gap, 5xx after retries, timeout) is recorded in
    ``errors`` and surfaced in the map's collection report

Secrets (PSKs, IPsec shared secrets, RADIUS secrets) are scrubbed from every
payload before it is returned, so they never reach the database or an export.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import Any

from netcontrol.integrations.link_metrics import DEFAULT_LOOKBACK_SECONDS, aligned_windows
from netcontrol.integrations.meraki import (
    dhcp_subnets,
    eox as meraki_eox,
    firmware as meraki_firmware,
    vpn_stats,
    wireless as meraki_wireless,
)
from netcontrol.integrations.meraki.client import MerakiApiError, MerakiClient
from netcontrol.integrations.meraki.normalize import _device_kind
from netcontrol.integrations.meraki.payload_cache import is_reusable
from netcontrol.secret_keys import should_mask
from netcontrol.telemetry import configure_logging

LOGGER = configure_logging("plexus.meraki")

DEFAULT_OPTIONS: dict[str, Any] = {
    # Limit the build to networks carrying any of these tags / whose name
    # contains this text. Empty = whole organization.
    "network_tags": [],
    "network_name_contains": "",
    "include_lldp_cdp": True,
    "include_switch_ports": True,
    # Live per-port status (speed, errors, neighbor) costs one call per switch.
    "include_port_statuses": False,
    "include_switch_routing": True,
    "include_firewall": True,
    "include_wireless": True,
    # Clients seen in the last day (MAC, IP, VLAN, port): the MAC/ARP view.
    # One paginated call per network.
    "include_clients": True,
    # The loss and latency of every MX uplink in five-minute windows since
    # the last stored sample (``devices/uplinksLossAndLatency``): one
    # organization call per window, at most 72. See ``_uplink_loss_latency``.
    "include_uplink_metrics": True,
    # The loss, latency, jitter and usage of every AutoVPN peer pair in
    # 20-minute windows since the last stored uplink sample
    # (``appliance/vpn/stats``): one organization call per window (and per
    # 300 networks), at most 18. See ``_vpn_stats``.
    "include_vpn_stats": True,
    # The DHCP subnets of the appliances, with their used and free counts
    # (``appliance/dhcp/subnets``): one call per appliance network, see
    # ``dhcp_subnets``. Fed to the DHCP pool monitoring.
    "include_dhcp_subnets": True,
    # Attach data Plexus already collected over SNMP/SSH for inventory hosts
    # that match a Meraki device or one of its LLDP/CDP neighbors.
    "inventory_enrich": True,
    # Additionally SSH to matched inventory hosts for live show-command output.
    "ssh_enrich": False,
    "max_concurrency": 5,
    "requests_per_second": 8.0,
}

_BOOL_OPTIONS = (
    "include_lldp_cdp",
    "include_switch_ports",
    "include_port_statuses",
    "include_switch_routing",
    "include_firewall",
    "include_wireless",
    "include_clients",
    "include_uplink_metrics",
    "include_vpn_stats",
    "include_dhcp_subnets",
    "inventory_enrich",
    "ssh_enrich",
)

_NOT_APPLICABLE_STATUSES = {400, 404}
# How a beta (early-access) endpoint is refused to an organization that has
# not opted in: no failure of the collection.
_BETA_REFUSED_STATUSES = _NOT_APPLICABLE_STATUSES | {403}
_CLIENT_TIMESPAN_SECONDS = 86400
# The uplink loss and latency API answers up to 2 minutes ago at the latest.
_LOSS_LATENCY_DELAY_SECONDS = 120
_MAX_RECORDED_ERRORS = 200

# The organization calls that carry the state of the devices, uplinks and
# AutoVPN / third-party VPN tunnels: ``(raw["org"] key, path under the
# organization, per page)``. Phase 2 of every collection reads them, and so
# does a status-only read (``read_statuses``).
STATUS_READS: tuple[tuple[str, str, int], ...] = (
    ("device_statuses", "devices/statuses", 1000),
    ("uplink_statuses", "uplinks/statuses", 1000),
    ("vpn_statuses", "appliance/vpn/statuses", 300),
)

ProgressCallback = Callable[[dict[str, Any]], None]
# Receives ``(path, scrubbed payload or None)`` of a reusable read.
RememberCallback = Callable[[str, Any], None]


def sanitize_options(raw: object) -> dict[str, Any]:
    """Coerce stored/user-supplied build options onto the known schema."""
    src = raw if isinstance(raw, dict) else {}
    opts = dict(DEFAULT_OPTIONS)
    for key in _BOOL_OPTIONS:
        if key in src:
            opts[key] = bool(src[key])
    tags = src.get("network_tags", [])
    if isinstance(tags, str):
        tags = tags.split(",")
    if isinstance(tags, (list, tuple)):
        opts["network_tags"] = [str(t).strip() for t in tags if str(t).strip()][:50]
    opts["network_name_contains"] = str(src.get("network_name_contains") or "").strip()[:200]
    try:
        opts["max_concurrency"] = min(10, max(1, int(src.get("max_concurrency", opts["max_concurrency"]))))
    except TypeError, ValueError:
        pass
    try:
        opts["requests_per_second"] = min(10.0, max(1.0, float(src.get("requests_per_second", 8.0))))
    except TypeError, ValueError:
        pass
    return opts


def scrub_secrets(value: Any) -> Any:
    """Recursively drop secret-bearing keys from an API payload (the key
    names of ``netcontrol.secret_keys``, as in the log and MCP redaction)."""
    if isinstance(value, dict):
        return {k: scrub_secrets(v) for k, v in value.items() if not should_mask(k, v)}
    if isinstance(value, list):
        return [scrub_secrets(v) for v in value]
    return value


def _network_selected(network: dict, options: dict) -> bool:
    wanted_tags = {t.lower() for t in options.get("network_tags") or []}
    if wanted_tags and not wanted_tags & {str(t).lower() for t in network.get("tags") or []}:
        return False
    needle = str(options.get("network_name_contains") or "").lower()
    if needle and needle not in str(network.get("name") or "").lower():
        return False
    return True


class _Collection:
    """Mutable state shared by the concurrent collection tasks."""

    def __init__(
        self,
        client: MerakiClient,
        progress: ProgressCallback | None,
        remember: RememberCallback | None = None,
    ) -> None:
        self.client = client
        self.errors: list[dict[str, Any]] = []
        # Set when the API key was refused (HTTP 403) a read made with ``info``.
        self.info_denied = False
        self._progress = progress
        self._remember = remember
        self.done = 0
        self.total = 0
        self.phase = "starting"

    def report(self, **fields: Any) -> None:
        if self._progress is None:
            return
        payload = {"phase": self.phase, "calls_done": self.done, "calls_total": self.total}
        payload.update(fields)
        self._progress(payload)

    def _record_error(self, scope: str, path: str, exc: MerakiApiError, *, info: bool = False) -> None:
        if len(self.errors) < _MAX_RECORDED_ERRORS:
            entry: dict[str, Any] = {"scope": scope, "path": path, "status": exc.status_code, "message": str(exc)}
            if info:
                entry["info"] = True
            self.errors.append(entry)

    async def optional(
        self,
        scope: str,
        path: str,
        *,
        paginated: bool = False,
        per_page: int | None = None,
        params: dict[str, Any] | None = None,
        beta: bool = False,
        info: bool = False,
        denial_stops: bool = True,
    ) -> Any:
        """Best-effort GET: ``None`` when not applicable or failed (recorded
        in ``errors``; a refused ``beta`` endpoint is not). A read of
        a reusable path (``payload_cache.is_reusable``) that answered or was
        not applicable is passed to ``remember``; a failed one is not.
        ``info``: a failure is recorded as an informational warning that does
        not make the collection incomplete (a key without access to firmware
        status still collects the topology). ``denial_stops=False``: a
        refused ``info`` read does not set ``info_denied`` (it gates no other
        read)."""
        keep = self._remember if self._remember is not None and params is None and is_reusable(path) else None
        try:
            if paginated:
                data: Any = await self.client.get_all(path, params=params, per_page=per_page)
            else:
                data = await self.client.get(path, params=params)
        except MerakiApiError as exc:
            if exc.status_code not in (_BETA_REFUSED_STATUSES if beta else _NOT_APPLICABLE_STATUSES):
                self._record_error(scope, path, exc, info=info)
                if info and denial_stops and exc.status_code == 403:
                    self.info_denied = True
            elif keep is not None:
                keep(path, None)
            return None
        finally:
            self.done += 1
            self.report()
        if keep is not None:
            # Its own scrubbed structure: the build goes on to use the one
            # returned, and the kept one must not depend on what it does.
            keep(path, scrub_secrets(data))
        return scrub_secrets(data)

    async def run(self, jobs: list[tuple[dict, str, Awaitable[Any]]]) -> None:
        """Await ``(target_dict, key, awaitable)`` jobs, storing each result."""
        self.total += len(jobs)
        self.report()

        async def _one(target: dict, key: str, aw: Awaitable[Any]) -> None:
            result = await aw
            if result is not None:
                target[key] = result

        await asyncio.gather(*(_one(target, key, aw) for target, key, aw in jobs))


def _api_time(moment: datetime) -> str:
    return moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


async def _inventory_eox(col: _Collection, org_path: str) -> list[dict] | None:
    """The end-of-sale and end-of-support status of the organization's
    devices (see ``meraki.eox``), reduced to serial and status. A refused
    read is an informational warning and stops nothing else."""
    rows = await col.optional(
        "org",
        meraki_eox.org_path(org_path),
        paginated=True,
        per_page=1000,
        params=meraki_eox.PARAMS,
        info=True,
        denial_stops=False,
    )
    return meraki_eox.reduce(rows) if rows is not None else None


async def _uplink_loss_latency(
    col: _Collection, org_path: str, lookback_seconds: int, now: datetime
) -> list[dict[str, Any]] | None:
    """The uplink loss and latency of every MX of the organization, one call
    per five-minute window over ``lookback_seconds`` (``link_metrics``).

    ``GET /organizations/{organizationId}/devices/uplinksLossAndLatency``
    (Dashboard API v1, operation ``getOrganizationDevicesUplinksLossAndLatency``;
    OAuth scope ``dashboard:general:telemetry:read``, any key with read
    access to the organization): "the uplink loss and latency for every MX
    in the organization from at latest 2 minutes ago". ``t0`` may be up to
    60 days back, ``t1`` at most 5 minutes after ``t0`` and at latest 2
    minutes ago, so a window is the longest span one call returns. Each row
    is one MX uplink (``serial``, ``networkId``, ``uplink``: ``wan1`` /
    ``wan2`` / ``wan3`` / ``cellular``) towards one monitored destination
    (``ip``, the dashboard's default unless changed), with a ``timeSeries`` of points
    (``ts``, ``lossPercent``: packet loss in percent, ``latencyMs``:
    latency in milliseconds). The reference does not state the spacing of
    the points; ``normalize.uplink_metric_samples`` averages a window's
    points, whatever their number.

    Returns ``[{"t0", "t1", "rows"}]``, newest window first, or ``None``
    when nothing was read (refused, failed, or 400/404: no MX). The newest
    window is asked first: a refused key costs one call, not one per
    window. A failed later window is recorded and only its window is lost.
    """
    windows = aligned_windows(now, lookback_seconds, delay_seconds=_LOSS_LATENCY_DELAY_SECONDS)
    return await _windowed_reads(col, f"{org_path}/devices/uplinksLossAndLatency", windows, "uplink metrics")


async def _vpn_stats(col: _Collection, org_path: str, lookback_seconds: int, now: datetime) -> list[dict] | None:
    """The AutoVPN statistics of the organization (``vpn_stats``), one
    paginated call per ``vpn_stats.WINDOW_SECONDS`` window over
    ``lookback_seconds``, the newest ending ``vpn_stats.DELAY_SECONDS``
    before ``now``.

    ``GET /organizations/{organizationId}/appliance/vpn/stats`` (Dashboard
    API v1, ``getOrganizationApplianceVpnStats``; ``t0`` / ``t1``,
    ``perPage`` up to 300). Returns ``[{"t0", "t1", "rows"}]``, newest
    window first, or ``None`` when nothing was read (refused, failed, or
    400/404: no appliance), like ``_uplink_loss_latency``."""
    windows = aligned_windows(
        now, lookback_seconds, delay_seconds=vpn_stats.DELAY_SECONDS, window_seconds=vpn_stats.WINDOW_SECONDS
    )
    return await _windowed_reads(col, f"{org_path}/appliance/vpn/stats", windows, "vpn stats", per_page=300)


async def _windowed_reads(
    col: _Collection,
    path: str,
    windows: list[tuple[datetime, datetime]],
    scope: str,
    *,
    per_page: int | None = None,
) -> list[dict[str, Any]] | None:
    """One read of ``path`` per window (``t0`` / ``t1``; paginated when
    ``per_page`` is given): ``[{"t0", "t1", "rows"}]``, newest window first,
    or ``None`` when nothing was read. The newest window is asked first, so
    a refused key costs one call; a failed later window is recorded under
    ``scope`` and only its window is lost."""
    col.total += len(windows)
    col.report()

    async def read(start: datetime, end: datetime) -> dict[str, Any]:
        params = {"t0": _api_time(start), "t1": _api_time(end)}
        try:
            if per_page:
                rows: Any = await col.client.get_all(path, params=params, per_page=per_page)
            else:
                rows = await col.client.get(path, params=params)
        finally:
            col.done += 1
            col.report()
        return {
            "t0": params["t0"],
            "t1": params["t1"],
            "rows": scrub_secrets([r for r in rows or [] if isinstance(r, dict)] if isinstance(rows, list) else []),
        }

    try:
        first = await read(*windows[0])
    except MerakiApiError as exc:
        if exc.status_code not in _NOT_APPLICABLE_STATUSES:
            col._record_error(scope, path, exc)
        col.done += len(windows) - 1
        col.report()
        return None
    found = [first]
    results = await asyncio.gather(*(read(*w) for w in windows[1:]), return_exceptions=True)
    for result in results:
        if isinstance(result, MerakiApiError):
            if result.status_code not in _NOT_APPLICABLE_STATUSES:
                col._record_error(scope, path, result)
        elif isinstance(result, BaseException):
            raise result
        else:
            found.append(result)
    return found


async def read_statuses(client: MerakiClient, org_id: str) -> dict[str, Any]:
    """A status-only read of one organization: the ``STATUS_READS`` calls
    and nothing else (three paginated organization calls). Returns ``{"org":
    {"device_statuses", "uplink_statuses", "vpn_statuses"}, "errors"}``,
    each read the way a collection reads it. Raises ``MerakiApiError`` when
    the device statuses cannot be read (nothing to apply without them); a
    failed uplink or VPN call is recorded in ``errors`` (scope ``org``) and
    leaves its key out."""
    col = _Collection(client, None)
    org_path = f"organizations/{org_id}"
    (key, suffix, per_page), *rest = STATUS_READS
    org_data: dict[str, Any] = {key: scrub_secrets(await client.get_all(f"{org_path}/{suffix}", per_page=per_page))}
    await col.run(
        [
            (org_data, key, col.optional("org", f"{org_path}/{suffix}", paginated=True, per_page=per_page))
            for key, suffix, per_page in rest
        ]
    )
    return {"org": org_data, "errors": col.errors}


async def collect_organization(
    client: MerakiClient,
    org_id: str,
    options: dict[str, Any] | None = None,
    progress: ProgressCallback | None = None,
    *,
    metrics_lookback_seconds: int = DEFAULT_LOOKBACK_SECONDS,
    now: datetime | None = None,
    remember: RememberCallback | None = None,
    firmware_status: bool = True,
) -> dict[str, Any]:
    """Collect one organization. Raises ``MerakiApiError`` only if the core
    inventory (organization / networks / devices) cannot be read.
    ``metrics_lookback_seconds``: how far back the uplink loss and latency
    are read (the time since the newest sample stored, see
    ``topology_availability.metrics_lookback_seconds``). ``remember``
    receives ``(path, payload)`` of each reusable configuration read
    (``payload_cache.is_reusable``) for a later compliance scan; ``None``
    payload = not applicable. ``firmware_status=False`` makes no firmware
    request (the ``meraki_firmware_status_enabled`` setting)."""
    opts = sanitize_options(options)
    col = _Collection(client, progress, remember)
    org_path = f"organizations/{org_id}"

    # ── Phase 1: required org inventory ────────────────────────────────────
    col.phase = "inventory"
    col.total = 3
    col.report()
    organization = scrub_secrets(await client.get(org_path))
    col.done += 1
    col.report()
    all_networks = scrub_secrets(await client.get_all(f"{org_path}/networks", per_page=1000))
    col.done += 1
    col.report()
    all_devices = scrub_secrets(await client.get_all(f"{org_path}/devices", per_page=1000))
    col.done += 1

    networks = [n for n in all_networks if isinstance(n, dict) and _network_selected(n, opts)]
    network_ids = {n.get("id") for n in networks}
    devices = [d for d in all_devices if isinstance(d, dict) and d.get("networkId") in network_ids]
    col.report(networks=len(networks), devices=len(devices))

    raw: dict[str, Any] = {
        "organization": organization or {"id": org_id},
        "networks": networks,
        "devices": devices,
        "org": {},
        "networks_detail": {n["id"]: {} for n in networks if n.get("id")},
        "devices_detail": {d["serial"]: {} for d in devices if d.get("serial")},
        "options": opts,
    }

    # ── Phase 2: org-wide bulk endpoints (few calls, most of the status) ───
    col.phase = "organization"
    org_data = raw["org"]
    org_jobs: list[tuple[dict, str, Awaitable[Any]]] = [
        (org_data, key, col.optional("org", f"{org_path}/{suffix}", paginated=True, per_page=per_page))
        for key, suffix, per_page in STATUS_READS
    ]
    org_jobs.append(
        (org_data, "third_party_vpn_peers", col.optional("org", f"{org_path}/appliance/vpn/thirdPartyVPNPeers"))
    )
    # Hardware end of sale and end of support per device, in one call.
    org_jobs.append((org_data, meraki_eox.ORG_KEY, _inventory_eox(col, org_path)))
    # Upgrades scheduled across the networks, in one call. A key without
    # access to firmware status is an informational warning, not a failure.
    if firmware_status:
        org_jobs.append(
            (
                org_data,
                meraki_firmware.ORG_KEY,
                col.optional("org", meraki_firmware.org_path(org_path), paginated=True, info=True),
            )
        )
    if opts["include_firewall"]:
        # Organisation-wide: applied to traffic leaving over AutoVPN.
        org_jobs.append((org_data, "vpn_firewall", col.optional("org", f"{org_path}/appliance/vpn/vpnFirewallRules")))
    if opts["include_switch_ports"]:
        org_jobs.append(
            (
                org_data,
                "switch_ports",
                col.optional("org", f"{org_path}/switch/ports/bySwitch", paginated=True, per_page=50),
            )
        )
    if opts["include_wireless"] and meraki_wireless.has_wireless(devices):
        # Clients, channel utilization, radios turned off or down and RF profile
        # of every MR, organization calls (netcontrol/integrations/meraki/wireless.py).
        org_jobs.append(
            (
                org_data,
                meraki_wireless.CLIENTS_KEY,
                col.optional(
                    "org",
                    f"{org_path}/{meraki_wireless.CLIENTS_PATH}",
                    paginated=True,
                    per_page=meraki_wireless.PER_PAGE,
                ),
            )
        )
        org_jobs.append(
            (
                org_data,
                meraki_wireless.UTILIZATION_KEY,
                col.optional(
                    "org",
                    f"{org_path}/{meraki_wireless.UTILIZATION_PATH}",
                    paginated=True,
                    per_page=meraki_wireless.PER_PAGE,
                    params=meraki_wireless.UTILIZATION_PARAMS,
                ),
            )
        )
        org_jobs.append(
            (
                org_data,
                meraki_wireless.OVERRIDES_KEY,
                col.optional(
                    "org",
                    f"{org_path}/{meraki_wireless.OVERRIDES_PATH}",
                    paginated=True,
                    per_page=meraki_wireless.OVERRIDES_PER_PAGE,
                ),
            )
        )
        org_jobs.append(
            (
                org_data,
                meraki_wireless.RADIO_STATUSES_KEY,
                col.optional(
                    "org",
                    f"{org_path}/{meraki_wireless.RADIO_STATUSES_PATH}",
                    paginated=True,
                    per_page=meraki_wireless.PER_PAGE,
                    beta=True,
                ),
            )
        )
        org_jobs.append(
            (
                org_data,
                meraki_wireless.RF_ASSIGNMENTS_KEY,
                col.optional(
                    "org",
                    f"{org_path}/{meraki_wireless.RF_ASSIGNMENTS_PATH}",
                    paginated=True,
                    per_page=meraki_wireless.PER_PAGE,
                ),
            )
        )
        org_jobs.append(
            (
                org_data,
                meraki_wireless.SIGNAL_KEY,
                col.optional(
                    "org",
                    f"{org_path}/{meraki_wireless.SIGNAL_PATH}",
                    paginated=True,
                    per_page=meraki_wireless.PER_PAGE,
                    params=meraki_wireless.SIGNAL_PARAMS,
                    beta=True,
                ),
            )
        )
    await col.run(org_jobs)

    # ── Phase 2b: uplink loss and latency history ───────────────────────────
    if opts["include_uplink_metrics"]:
        col.phase = "uplink metrics"
        history = await _uplink_loss_latency(col, org_path, metrics_lookback_seconds, now or datetime.now(UTC))
        if history is not None:
            org_data["uplink_loss_latency"] = history

    # ── Phase 2c: AutoVPN peer statistics ───────────────────────────────────
    if opts["include_vpn_stats"]:
        col.phase = "vpn stats"
        stats = await _vpn_stats(col, org_path, metrics_lookback_seconds, now or datetime.now(UTC))
        if stats is not None:
            org_data["vpn_stats"] = stats

    # ── Phase 3: per-network configuration ─────────────────────────────────
    col.phase = "networks"
    rf_profile_networks = meraki_wireless.rf_profile_networks(raw)
    net_jobs: list[tuple[dict, str, Awaitable[Any]]] = []
    for net in networks:
        net_id = net.get("id")
        if not net_id:
            continue
        detail = raw["networks_detail"][net_id]
        products = set(net.get("productTypes") or [])
        base = f"networks/{net_id}"
        scope = f"network:{net.get('name') or net_id}"

        def add(key: str, suffix: str, _detail=detail, _base=base, _scope=scope) -> None:
            net_jobs.append((_detail, key, col.optional(_scope, f"{_base}/{suffix}")))

        add("link_layer", "topology/linkLayer")
        if firmware_status and products and not col.info_denied:
            # Running and available firmware per product (see ``firmware``).
            net_jobs.append(
                (
                    detail,
                    meraki_firmware.NETWORK_KEY,
                    col.optional(scope, meraki_firmware.network_path(net_id), info=True),
                )
            )
        if "appliance" in products:
            add("appliance_settings", "appliance/settings")  # deploymentMode: routed / passthrough
            add("vlans", "appliance/vlans")
            add("single_lan", "appliance/singleLan")
            add("static_routes", "appliance/staticRoutes")
            add("site_to_site_vpn", "appliance/vpn/siteToSiteVpn")
            add("bgp", "appliance/vpn/bgp")
            add("appliance_ports", "appliance/ports")
            add("warm_spare", "appliance/warmSpare")
            if opts["include_firewall"]:
                add("l3_firewall", "appliance/firewall/l3FirewallRules")
                add("port_forwarding", "appliance/firewall/portForwardingRules")
                add("one_to_one_nat", "appliance/firewall/oneToOneNatRules")
                add("one_to_many_nat", "appliance/firewall/oneToManyNatRules")
                add("inbound_firewall", "appliance/firewall/inboundFirewallRules")
        if "switch" in products:
            add("stacks", "switch/stacks")
            add("link_aggregations", "switch/linkAggregations")
            add("stp", "switch/stp")
            if opts["include_switch_routing"]:
                add("ospf", "switch/routing/ospf")
                add("switch_acl", "switch/accessControlLists")
        if "wireless" in products and opts["include_wireless"]:
            add("ssids", "wireless/ssids")
            if net_id in rf_profile_networks:
                net_jobs.append(
                    (
                        detail,
                        meraki_wireless.RF_PROFILES_KEY,
                        col.optional(
                            scope,
                            f"{base}/{meraki_wireless.RF_PROFILES_PATH}",
                            params=meraki_wireless.RF_PROFILES_PARAMS,
                        ),
                    )
                )
            if opts["include_clients"]:
                net_jobs.append(
                    (
                        detail,
                        meraki_wireless.FAILURES_KEY,
                        col.optional(
                            scope,
                            f"{base}/{meraki_wireless.FAILURES_PATH}",
                            params=meraki_wireless.FAILURES_PARAMS,
                        ),
                    )
                )
        if opts["include_clients"]:
            net_jobs.append(
                (
                    detail,
                    "clients",
                    col.optional(
                        scope,
                        f"{base}/clients",
                        paginated=True,
                        per_page=1000,
                        params={"timespan": _CLIENT_TIMESPAN_SECONDS},
                    ),
                )
            )
    await col.run(net_jobs)

    # ── Phase 4: per-device detail ─────────────────────────────────────────
    col.phase = "devices"
    dev_jobs: list[tuple[dict, str, Awaitable[Any]]] = []
    # One appliance per network (the warm spare primary), bounded.
    dhcp_serials: set[str] = set()
    if opts["include_dhcp_subnets"]:
        dhcp_serials = set(dhcp_subnets.appliance_serials(raw, devices, _device_kind))
    for dev in devices:
        serial = dev.get("serial")
        if not serial:
            continue
        detail = raw["devices_detail"][serial]
        kind = _device_kind(dev)
        scope = f"device:{dev.get('name') or serial}"
        base = f"devices/{serial}"
        if opts["include_lldp_cdp"] and kind in ("appliance", "switch", "wireless", "cellularGateway"):
            dev_jobs.append((detail, "lldp_cdp", col.optional(scope, f"{base}/lldpCdp")))
        if kind == "switch":
            if opts["include_switch_routing"]:
                dev_jobs.append(
                    (detail, "routing_interfaces", col.optional(scope, f"{base}/switch/routing/interfaces"))
                )
                dev_jobs.append(
                    (detail, "routing_static_routes", col.optional(scope, f"{base}/switch/routing/staticRoutes"))
                )
            if opts["include_port_statuses"]:
                dev_jobs.append((detail, "port_statuses", col.optional(scope, f"{base}/switch/ports/statuses")))
        if serial in dhcp_serials:
            dev_jobs.append((detail, dhcp_subnets.RAW_KEY, col.optional(scope, f"{base}/appliance/dhcp/subnets")))
    await col.run(dev_jobs)

    # Layer-3 interfaces of a switch stack live on the stack, not its members.
    if opts["include_switch_routing"]:
        col.phase = "stacks"
        stack_jobs: list[tuple[dict, str, Awaitable[Any]]] = []
        for net_id, detail in raw["networks_detail"].items():
            for stack in detail.get("stacks") or []:
                if not isinstance(stack, dict) or not stack.get("id"):
                    continue
                base = f"networks/{net_id}/switch/stacks/{stack['id']}/routing"
                scope = f"stack:{stack.get('name') or stack['id']}"
                stack_jobs.append((stack, "routing_interfaces", col.optional(scope, f"{base}/interfaces")))
                stack_jobs.append((stack, "routing_static_routes", col.optional(scope, f"{base}/staticRoutes")))
        await col.run(stack_jobs)

    col.phase = "collected"
    col.report()
    raw["errors"] = col.errors
    raw["stats"] = dict(client.stats)
    LOGGER.info(
        "meraki: collected org %s - %d networks, %d devices, %d calls, %d errors",
        org_id,
        len(networks),
        len(devices),
        client.stats["requests"],
        len(col.errors),
    )
    return raw
