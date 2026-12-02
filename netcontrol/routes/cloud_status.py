"""Status-only reads of the AWS and Azure accounts of Cloud Visibility.

A discovery (``netcontrol.routes.cloud_collectors``) reads dozens of
sections per region or subscription and runs on the cloud discovery
schedule (hourly by default). A status read asks only the calls that carry
the state of the tracked cloud connections and instances, with the record
builders the discovery uses, so a fresh value replaces exactly the field the
discovery stored:

- AWS, per region of the account's scope: ``ec2:DescribeInstanceStatus``
  (``IncludeAllInstances``: the state of every instance),
  ``ec2:DescribeVpnConnections`` (with each tunnel's telemetry),
  ``ec2:DescribeTransitGatewayAttachments``,
  ``ec2:DescribeVpcPeeringConnections``, ``directconnect:DescribeConnections``
  and ``directconnect:DescribeVirtualInterfaces``.
- Azure, per subscription: ``expressRouteCircuits`` (list all), the
  ``connections`` of each resource group that has a stored gateway
  connection, and the ``virtualNetworkPeerings`` of each stored VNet that
  has a peering.

``status_snapshot`` lays the fresh values over the stored resources and
connections (``overlay``) and builds the cloud's snapshot with the builder
the map uses: everything the status read did not refresh keeps the value
of the last discovery, which is the state the tracker already holds for
it. A call refused for lack of permission is a warning (what it covers
keeps its state); throttling raises ``CloudStatusThrottled`` so the read is
retried later with a back-off; any other error fails the read (nothing is
applied). Everything here blocks: call it in a worker thread.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from typing import Any

from netcontrol.cloud_sdk import aws_account, aws_error_code, aws_sdk_errors, cached_sdk_client, region_client
from netcontrol.integrations.aws.normalize import _meta as _row_meta
from netcontrol.integrations.azure import collect as azure_detail
from netcontrol.routes.cloud_collectors import (
    _aws_list_all,
    _parse_auth_config,
    aws_direct_connect_records,
    aws_peering_records,
    aws_tgw_attachment_records,
    aws_virtual_interface_records,
    aws_vpn_records,
    build_azure_credential,
    provider_error_detail,
)

# The cached SDK sessions and clients of the status reads
# (``cloud_sdk``: one per purpose and account).
SDK_PURPOSE = "source-status"
_AWS_THROTTLE_CODES = frozenset(
    {"Throttling", "ThrottlingException", "RequestLimitExceeded", "TooManyRequestsException"}
)
# AWS error codes of a call the credentials may not make: a warning, the
# rest of the read goes on (what the call covers keeps its state).
_AWS_ACCESS_CODES = frozenset(
    {"AccessDenied", "AccessDeniedException", "UnauthorizedOperation", "AuthFailure", "OptInRequired"}
)


class CloudStatusThrottled(RuntimeError):
    """The cloud throttled a status read: back off and retry later."""


def _resource_key(row: dict) -> str:
    return str(row.get("resource_uid") or "").strip()


def _connection_key(row: dict) -> str:
    return "|".join(
        str(row.get(k) or "").strip() for k in ("source_resource_uid", "target_resource_uid", "connection_type")
    )


class StatusRows:
    """The fresh rows of one status read: resources (``resource_uid``,
    ``status``, ``metadata``) and connections (the ends and type, ``state``,
    ``metadata``), and the warnings of the calls that were refused."""

    def __init__(self) -> None:
        self.resources: list[dict] = []
        self.connections: list[dict] = []
        self.warnings: list[str] = []

    def extend(self, other: StatusRows) -> None:
        self.resources += other.resources
        self.connections += other.connections
        self.warnings += other.warnings


def overlay(resources: list[dict], connections: list[dict], fresh: StatusRows) -> tuple[list[dict], list[dict]]:
    """Copies of the stored ``resources`` and ``connections`` with the
    ``status`` / ``state`` (and metadata keys) of their fresh rows. A fresh
    row no stored row matches is left out (adding is the discovery's job)."""
    by_uid = {_resource_key(r): r for r in fresh.resources if _resource_key(r)}
    by_key = {_connection_key(c): c for c in fresh.connections}

    def merged(row: dict, new: dict | None, field: str) -> dict:
        if new is None:
            return row
        state = str(new.get(field) or "")
        found = new.get("metadata")
        extra: dict = found if isinstance(found, dict) else {}
        return {**row, field: state, "metadata": {**_row_meta(row), **extra}}

    return (
        [merged(r, by_uid.get(_resource_key(r)), "status") for r in resources],
        [merged(c, by_key.get(_connection_key(c)), "state") for c in connections],
    )


def status_snapshot(
    build: Callable[..., dict],
    accounts: list[dict],
    resources: list[dict],
    connections: list[dict],
    fresh: StatusRows,
) -> dict:
    """The cloud's snapshot built with ``build`` (the map's builder) from
    the stored rows with the fresh values laid over them (``overlay``).
    Blocks (one snapshot build)."""
    return build(accounts, *overlay(resources, connections, fresh))


# ── AWS ──────────────────────────────────────────────────────────────────────


def _aws_session(auth: dict) -> Any:
    from netcontrol.cloud_sdk import build_boto3_session

    return build_boto3_session(auth, role_session_name="plexus-status-read")


def _aws_regions(account: dict, session: Any) -> list[str]:
    from netcontrol.routes.cloud_metric_pullers import _resolve_regions

    return _resolve_regions(account, session)


def read_aws_status(account: dict) -> StatusRows:
    """The status read of one AWS account (blocking). Raises
    ``CloudStatusThrottled`` when AWS throttles a call, and the SDK error
    when the account cannot be signed in to or its regions listed."""
    _boto_error, client_error = aws_sdk_errors()
    auth = _parse_auth_config(account)
    session = aws_account(SDK_PURPOSE, int(account["id"]), auth, _aws_session)
    found = StatusRows()
    for region in _aws_regions(account, session):
        ec2 = region_client(session, "ec2", region)

        def instances(client: Any = ec2) -> None:
            for row in _aws_list_all(client, "describe_instance_status", "InstanceStatuses", IncludeAllInstances=True):
                instance_id = str(row.get("InstanceId") or "").strip()
                if instance_id:
                    state = str((row.get("InstanceState") or {}).get("Name") or "")
                    found.resources.append({"resource_uid": f"aws:instance:{instance_id}", "status": state})

        def vpns(client: Any = ec2, region: str = region) -> None:
            records, links = aws_vpn_records(
                _aws_list_all(client, "describe_vpn_connections", "VpnConnections"), region
            )
            found.resources.extend(records)
            found.connections.extend(links)

        def attachments(client: Any = ec2) -> None:
            listed = _aws_list_all(client, "describe_transit_gateway_attachments", "TransitGatewayAttachments")
            found.connections.extend(aws_tgw_attachment_records(listed))

        def peerings(client: Any = ec2) -> None:
            listed = _aws_list_all(client, "describe_vpc_peering_connections", "VpcPeeringConnections")
            found.connections.extend(aws_peering_records(listed))

        def direct_connect(region: str = region) -> None:
            listed = _aws_list_all(
                region_client(session, "directconnect", region), "describe_connections", "connections"
            )
            found.resources.extend(aws_direct_connect_records(listed, region))

        def virtual_interfaces(region: str = region) -> None:
            dx = region_client(session, "directconnect", region)
            found.connections.extend(
                aws_virtual_interface_records(_aws_list_all(dx, "describe_virtual_interfaces", "virtualInterfaces"))
            )

        for call, read in (
            ("ec2:DescribeInstanceStatus", instances),
            ("ec2:DescribeVpnConnections", vpns),
            ("ec2:DescribeTransitGatewayAttachments", attachments),
            ("ec2:DescribeVpcPeeringConnections", peerings),
            ("directconnect:DescribeConnections", direct_connect),
            ("directconnect:DescribeVirtualInterfaces", virtual_interfaces),
        ):
            try:
                read()
            except client_error as exc:
                code = aws_error_code(exc)
                if code in _AWS_THROTTLE_CODES:
                    raise CloudStatusThrottled(f"{call} in {region}: {provider_error_detail(exc)}") from exc
                if code not in _AWS_ACCESS_CODES:
                    raise
                found.warnings.append(f"{call} in {region}: {provider_error_detail(exc)}")
    return found


# ── Azure ────────────────────────────────────────────────────────────────────


def _azure_network_client(account: dict, auth: dict, subscription_id: str) -> Any:
    from azure.mgmt.network import NetworkManagementClient

    def build() -> Any:
        return NetworkManagementClient(build_azure_credential(auth), subscription_id)

    return cached_sdk_client(SDK_PURPOSE, int(account["id"]), auth, build, builder=build_azure_credential)


def _groups_of(connections: Iterable[dict]) -> list[str]:
    """The resource groups of the stored gateway connections (the rows
    ``collect.gateway_connection`` builds: they carry ``connection_status``)."""
    groups = set()
    for row in connections:
        meta = _row_meta(row)
        if "connection_status" in meta:
            groups.add(azure_detail.resource_parts(str(meta.get("resource_id") or "")).get("resourcegroups", ""))
    return sorted(g for g in groups if g)


def read_azure_status(account: dict, resources: list[dict], connections: list[dict]) -> StatusRows:
    """The status read of one Azure subscription (blocking): its
    ExpressRoute circuits, the gateway connections of the resource groups
    the stored ones are in, and the peerings of the stored VNets that have
    one (``resources`` / ``connections``: the account's stored rows).
    Raises ``CloudStatusThrottled`` on HTTP 429."""
    auth = _parse_auth_config(account)
    subscription_id = str(auth.get("subscription_id") or account.get("account_identifier") or "").strip()
    if not subscription_id:
        raise ValueError("Azure subscription_id is required")
    network = _azure_network_client(account, auth, subscription_id)
    found = StatusRows()
    peered = {
        str(c.get("source_resource_uid") or "") for c in connections if c.get("connection_type") == "vnet_peering"
    }
    vnets = [
        (
            str(r.get("resource_uid")),
            str(_row_meta(r).get("resource_group") or ""),
            str(r.get("name") or ""),
        )
        for r in resources
        if r.get("resource_type") == "vnet" and str(r.get("resource_uid") or "") in peered
    ]

    def circuits() -> None:
        for circuit in network.express_route_circuits.list_all():
            record = azure_detail.express_route_resource(circuit, subscription_id)
            if record:
                found.resources.append(record)

    def gateways() -> None:
        for group in _groups_of(connections):
            for conn in network.virtual_network_gateway_connections.list(group):
                record = azure_detail.gateway_connection(conn, subscription_id)
                if record:
                    found.connections.append(record)

    def peerings() -> None:
        for uid, group, name in vnets:
            if not group or not name:
                continue
            for peering in network.virtual_network_peerings.list(group, name):
                record = azure_detail.peering_connection(uid, peering, subscription_id)
                if record:
                    found.connections.append(record)

    for call, read in (
        ("Microsoft.Network/expressRouteCircuits/read", circuits),
        ("Microsoft.Network/connections/read", gateways),
        ("Microsoft.Network/virtualNetworks/virtualNetworkPeerings/read", peerings),
    ):
        try:
            read()
        except Exception as exc:
            status = getattr(exc, "status_code", None)
            if status == 429:
                raise CloudStatusThrottled(f"{call}: {provider_error_detail(exc)}") from exc
            if status not in (401, 403):
                raise
            found.warnings.append(f"{call}: {provider_error_detail(exc)}")
    return found
