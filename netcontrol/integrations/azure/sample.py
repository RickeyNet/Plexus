"""Demo Azure discovery (no credentials needed).

The records have the shape the Cloud Visibility Azure collector returns, so
sample discovery exercises the same path to the Topology map as a live one:
a hub VNet with a VPN gateway, an ExpressRoute gateway and an Azure
Firewall, a production VNet with two address spaces, peered to it, that
uses the hub's gateways and sends its internet traffic through the
firewall, a VNet in another region,
a site-to-site VPN with one connection down, an ExpressRoute circuit, a NAT
gateway, a virtual appliance that forwards traffic, the network security
groups that decide what the database subnet accepts, and the services with
endpoints: an internal load balancer, an application gateway with a web
application firewall, a private endpoint to a storage account, and a DNAT
rule of the firewall. The services are built by the collector's own
functions from stand-ins for the Network API models.
Addresses are from the documentation ranges.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

from netcontrol.integrations.azure import collect, link_metrics

SUBSCRIPTION = "sample"
_EAST = "eastus"
_WEST = "westus2"

HUB, PROD, WEST = (
    f"{SUBSCRIPTION}:rg-hub:hub-vnet",
    f"{SUBSCRIPTION}:rg-prod:prod-vnet",
    f"{SUBSCRIPTION}:rg-west:apps-west-vnet",
)
# A VNet of another subscription the hub is peered with; not collected.
SHARED = "11111111-2222-3333-4444-555555555555:rg-shared:shared-services-vnet"


def _res(
    uid: str, kind: str, name: str, region: str, *, cidr: str = "", status: str = "Succeeded", **meta: Any
) -> dict:
    return {
        "resource_uid": f"azure:{uid}",
        "resource_type": kind,
        "name": name,
        "region": region,
        "cidr": cidr,
        "status": status,
        "metadata": meta,
    }


def _conn(source: str, target: str, kind: str, state: str = "Succeeded", **meta: Any) -> dict:
    return {
        "source_resource_uid": f"azure:{source}",
        "target_resource_uid": f"azure:{target}",
        "connection_type": kind,
        "state": state,
        "metadata": meta,
    }


def _subnet(vnet: str, name: str, cidr: str, region: str = _EAST, **meta: Any) -> dict:
    return _res(
        f"subnet:{vnet}/{name}",
        "subnet",
        name,
        region,
        cidr=cidr,
        subnet_name=name,
        vnet_id=vnet,
        vnet_name=vnet.rsplit(":", 1)[-1],
        # Every prefix of the subnet, its ``cidr`` first (``also``: the others).
        address_prefixes=[cidr, *meta.pop("also", [])],
        # References are resource uids, as the collector stores them.
        route_table=f"azure:route_table:{meta.pop('route_table')}" if meta.get("route_table") else "",
        network_security_group=f"azure:nsg:{meta.pop('nsg')}" if meta.get("nsg") else "",
        nat_gateway=f"azure:nat_gateway:{meta.pop('nat')}" if meta.get("nat") else "",
        delegations=meta.pop("delegations", []),
        service_endpoints=[],
        ip_configuration_count=meta.pop("used", 0),
    )


def _vm(
    rid: str,
    vnet: str,
    interfaces: list[tuple[str, str, str]],
    *,
    forwards: bool = False,
    nsg: str = "",
    region: str = _EAST,
) -> dict:
    """``interfaces`` are ``(subnet name, private IP, public IP)`` with the primary first."""
    name = rid.rsplit(":", 1)[-1]
    nics: list[dict[str, Any]] = [
        {
            "id": f"{rid}-nic{index}",
            "name": f"{name}-nic{index}",
            "subnet_id": f"{vnet}/{subnet}",
            "vnet_id": vnet,
            "primary": index == 0,
            "mac": "",
            "private_ips": [private],
            "public_ips": [public] if public else [],
            "ip_forwarding": forwards,
            "accelerated_networking": False,
            "network_security_group": nsg,
        }
        for index, (subnet, private, public) in enumerate(interfaces)
    ]
    return _res(
        f"vm:{rid}",
        "vm",
        name,
        region,
        status="",
        vm_id=rid,
        resource_group=rid.split(":")[1],
        vnet_id=vnet,
        subnet_id=nics[0]["subnet_id"],
        private_ip=nics[0]["private_ips"][0],
        public_ip=next((public for _s, _p, public in interfaces if public), ""),
        ip_forwarding=forwards,
        network_security_group_ids=[nsg] if nsg else [],
        interfaces=nics,
    )


def _arm(group: str, kind: str, name: str) -> str:
    """The Azure resource ID of a Microsoft.Network resource of the sample subscription."""
    return f"/subscriptions/{SUBSCRIPTION}/resourceGroups/{group}/providers/Microsoft.Network/{kind}/{name}"


def _subnet_ref(vnet: str, subnet: str) -> dict:
    _sub, group, name = vnet.split(":")
    return {"id": f"{_arm(group, 'virtualNetworks', name)}/subnets/{subnet}"}


def _services() -> list[dict]:
    """An internal load balancer in front of the application subnet, an
    application gateway in the hub and a private endpoint to a storage
    account in the database subnet, as the Network API returns them."""
    lb_id = _arm("rg-prod", "loadBalancers", "lb-app")
    frontend = {"id": f"{lb_id}/frontendIPConfigurations/fe-app"}
    lb = {
        "id": lb_id,
        "name": "lb-app",
        "location": _EAST,
        "provisioning_state": "Succeeded",
        "sku": {"name": "Standard", "tier": "Regional"},
        "frontend_ip_configurations": [
            {**frontend, "name": "fe-app", "private_ip_address": "10.231.10.100", "subnet": _subnet_ref(PROD, "app")}
        ],
        "backend_address_pools": [{"id": f"{lb_id}/backendAddressPools/app-pool", "name": "app-pool"}],
        "load_balancing_rules": [
            {
                "name": "https",
                "protocol": "Tcp",
                "frontend_port": 443,
                "backend_port": 443,
                "frontend_ip_configuration": frontend,
            }
        ],
        "inbound_nat_rules": [
            {
                "name": "ssh-app",
                "protocol": "Tcp",
                "frontend_port_range_start": 50000,
                "frontend_port_range_end": 50009,
                "backend_port": 22,
                "frontend_ip_configuration": frontend,
            }
        ],
    }
    agw_id = _arm("rg-hub", "applicationGateways", "agw-hub")
    agw_pip = _arm("rg-hub", "publicIPAddresses", "agw-hub-pip")
    agw = {
        "id": agw_id,
        "name": "agw-hub",
        "location": _EAST,
        "provisioning_state": "Succeeded",
        "operational_state": "Running",
        "sku": {"name": "WAF_v2", "tier": "WAF_v2", "capacity": 2},
        "gateway_ip_configurations": [{"name": "agw-ipcfg", "subnet": _subnet_ref(HUB, "appgw")}],
        "frontend_ip_configurations": [
            {
                "id": f"{agw_id}/frontendIPConfigurations/fe-private",
                "name": "fe-private",
                "private_ip_address": "10.230.4.10",
                "subnet": _subnet_ref(HUB, "appgw"),
            },
            {
                "id": f"{agw_id}/frontendIPConfigurations/fe-public",
                "name": "fe-public",
                "public_ip_address": {"id": agw_pip},
            },
        ],
        "frontend_ports": [{"id": f"{agw_id}/frontendPorts/https", "port": 443}],
        "http_listeners": [
            {
                "name": "app-https",
                "protocol": "Https",
                "host_names": ["app.example.com"],
                "frontend_port": {"id": f"{agw_id}/frontendPorts/https"},
                "frontend_ip_configuration": {"id": f"{agw_id}/frontendIPConfigurations/fe-public"},
            }
        ],
        "web_application_firewall_configuration": {"enabled": True, "firewall_mode": "Prevention"},
    }
    storage = f"/subscriptions/{SUBSCRIPTION}/resourceGroups/rg-data/providers/Microsoft.Storage/storageAccounts"
    pe = {
        "id": _arm("rg-prod", "privateEndpoints", "pe-sampledata-blob"),
        "name": "pe-sampledata-blob",
        "location": _EAST,
        "provisioning_state": "Succeeded",
        "subnet": _subnet_ref(PROD, "db"),
        "private_link_service_connections": [
            {
                "name": "sampledata-blob",
                "private_link_service_id": f"{storage}/stsampledata",
                "group_ids": ["blob"],
                "private_link_service_connection_state": {"status": "Approved"},
            }
        ],
        "custom_dns_configs": [{"fqdn": "stsampledata.blob.example.com", "ip_addresses": ["10.231.20.40"]}],
    }
    found = [
        collect.load_balancer_resource(lb, SUBSCRIPTION, {}),
        collect.application_gateway_resource(agw, SUBSCRIPTION, {agw_pip.lower(): "203.0.113.75"}),
        collect.private_endpoint_resource(pe, SUBSCRIPTION),
    ]
    return [r for r in found if r]


def _policy_dnat(policy: str, collection: str, name: str, port: str, translated: str, translated_port: str) -> dict:
    """One DNAT rule of a firewall policy, read the way the collector reads its rule collection groups."""
    group = {
        "name": "DefaultDnatRuleCollectionGroup",
        "priority": 100,
        "rule_collections": [
            {
                "rule_collection_type": "FirewallPolicyNatRuleCollection",
                "name": collection,
                "priority": 100,
                "action": {"type": "DNAT"},
                "rules": [
                    {
                        "rule_type": "NatRule",
                        "name": name,
                        "ip_protocols": ["TCP"],
                        "source_addresses": ["198.51.100.0/24"],
                        "destination_addresses": ["203.0.113.95"],
                        "destination_ports": [port],
                        "translated_address": translated,
                        "translated_port": translated_port,
                    }
                ],
            }
        ],
    }
    return collect.firewall_policy_dnat_rules([group], policy)[0]


def _rule(
    name: str, priority: int, direction: str, action: str, protocol: str, ports: str, source: str, destination: str
) -> dict:
    return {
        "rule_uid": f"{name}",
        "rule_name": name,
        "direction": direction,
        "action": action,
        "protocol": protocol,
        "source_selector": source,
        "destination_selector": destination,
        "port_expression": ports,
        "priority": priority,
        "metadata": {"is_default": priority >= 65000, "description": ""},
    }


# The rules Azure ends every network security group with.
_DEFAULT_RULES = [
    _rule("AllowVnetInBound", 65000, "inbound", "allow", "all", "all", "VirtualNetwork", "VirtualNetwork"),
    _rule("AllowAzureLoadBalancerInBound", 65001, "inbound", "allow", "all", "all", "AzureLoadBalancer", "*"),
    _rule("DenyAllInBound", 65500, "inbound", "deny", "all", "all", "*", "*"),
    _rule("AllowVnetOutBound", 65000, "outbound", "allow", "all", "all", "VirtualNetwork", "VirtualNetwork"),
    _rule("AllowInternetOutBound", 65001, "outbound", "allow", "all", "all", "*", "Internet"),
    _rule("DenyAllOutBound", 65500, "outbound", "deny", "all", "all", "*", "*"),
]


def _nsg(rid: str, rules: list[dict], subnets: list[str], nics: list[str] | None = None, region: str = _EAST) -> dict:
    return _res(
        f"nsg:{rid}",
        "network_security_group",
        rid.rsplit(":", 1)[-1],
        region,
        resource_group=rid.split(":")[1],
        policy_rules=[*rules, *_DEFAULT_RULES],
        subnet_ids=subnets,
        nic_ids=nics or [],
    )


def _route(name: str, prefix: str, next_hop_type: str, next_hop_ip: str = "") -> dict:
    return {"name": name, "prefix": prefix, "next_hop_type": next_hop_type, "next_hop_ip": next_hop_ip}


def _peering(source: str, target: str, name: str, *remote: str, **flags: bool) -> dict:
    return _conn(
        f"vnet:{source}",
        f"vnet:{target}",
        "vnet_peering",
        "Connected",
        name=name,
        allow_virtual_network_access=True,
        allow_forwarded_traffic=flags.get("forwarded", True),
        allow_gateway_transit=flags.get("transit", False),
        use_remote_gateways=flags.get("remote_gateways", False),
        remote_address_space=list(remote),
        peering_sync_level="FullyInSync",
    )


def build_sample() -> tuple[list[dict], list[dict]]:
    """``(resources, connections)`` of the demo Azure subscription."""
    vgw, ergw = f"{SUBSCRIPTION}:rg-hub:vgw-hub", f"{SUBSCRIPTION}:rg-hub:ergw-hub"
    firewall = f"{SUBSCRIPTION}:rg-hub:azfw-hub"
    lng_hq, lng_dr = f"{SUBSCRIPTION}:rg-hub:lng-hq", f"{SUBSCRIPTION}:rg-hub:lng-dr"
    circuit = f"{SUBSCRIPTION}:rg-hub:er-primary"
    rt_prod, nat_prod = f"{SUBSCRIPTION}:rg-prod:rt-prod", f"{SUBSCRIPTION}:rg-prod:nat-prod"
    nsg_app, nsg_db, nsg_mgmt = (
        f"{SUBSCRIPTION}:rg-prod:nsg-app",
        f"{SUBSCRIPTION}:rg-prod:nsg-db",
        f"{SUBSCRIPTION}:rg-hub:nsg-mgmt",
    )
    resources = [
        _res(
            f"vnet:{HUB}",
            "vnet",
            "hub-vnet",
            _EAST,
            cidr="10.230.0.0/16",
            resource_group="rg-hub",
            address_prefixes=["10.230.0.0/16"],
            dns_servers=[],
            subnet_count=5,
        ),
        _res(
            f"vnet:{PROD}",
            "vnet",
            "prod-vnet",
            _EAST,
            cidr="10.231.0.0/16",
            resource_group="rg-prod",
            # Two address spaces, the batch subnet in the second, and an
            # IPv6 one: batch is dual-stack.
            address_prefixes=["10.231.0.0/16", "10.233.0.0/16", "2001:db8:231::/48"],
            dns_servers=["10.230.2.5"],
            subnet_count=3,
        ),
        _res(
            f"vnet:{WEST}",
            "vnet",
            "apps-west-vnet",
            _WEST,
            cidr="10.232.0.0/16",
            resource_group="rg-west",
            address_prefixes=["10.232.0.0/16"],
            dns_servers=[],
            subnet_count=2,
        ),
        _subnet(HUB, "GatewaySubnet", "10.230.0.0/26", used=2),
        _subnet(HUB, "AzureFirewallSubnet", "10.230.1.0/26", used=1),
        _subnet(HUB, "hub-mgmt", "10.230.2.0/24", nsg=nsg_mgmt, used=1),
        _subnet(HUB, "hub-nva", "10.230.3.0/24", used=1),
        _subnet(HUB, "appgw", "10.230.4.0/24", used=2),
        _subnet(PROD, "app", "10.231.10.0/24", route_table=rt_prod, nsg=nsg_app, nat=nat_prod, used=1),
        _subnet(PROD, "db", "10.231.20.0/24", route_table=rt_prod, nsg=nsg_db, used=1),
        _subnet(PROD, "batch", "10.233.0.0/24", nsg=nsg_app, also=["2001:db8:231:10::/64"]),
        _subnet(WEST, "AzureFirewallSubnet", "10.232.0.0/26", _WEST, used=1),
        _subnet(WEST, "web", "10.232.1.0/24", _WEST, used=1),
        _res(
            f"virtual_network_gateway:{vgw}",
            "virtual_network_gateway",
            "vgw-hub",
            _EAST,
            resource_group="rg-hub",
            gateway_type="Vpn",
            vpn_type="RouteBased",
            sku="VpnGw1",
            active_active=False,
            enable_bgp=True,
            public_ips=["203.0.113.201"],
            vnet_id=HUB,
            subnet_id=f"{HUB}/GatewaySubnet",
            bgp_asn="65515",
            bgp_peering_addresses=["10.230.0.62"],
        ),
        _res(
            f"virtual_network_gateway:{ergw}",
            "virtual_network_gateway",
            "ergw-hub",
            _EAST,
            resource_group="rg-hub",
            gateway_type="ExpressRoute",
            vpn_type="",
            sku="ErGw1AZ",
            active_active=False,
            enable_bgp=False,
            public_ips=[],
            vnet_id=HUB,
            subnet_id=f"{HUB}/GatewaySubnet",
            bgp_asn="",
            bgp_peering_addresses=[],
        ),
        _res(
            f"local_network_gateway:{lng_hq}",
            "local_network_gateway",
            "lng-hq",
            _EAST,
            resource_group="rg-hub",
            gateway_ip_address="198.51.100.20",
            fqdn="",
            address_prefixes=["10.10.0.0/16"],
            bgp_asn="65010",
            bgp_peering_addresses=["10.10.0.1"],
        ),
        _res(
            f"local_network_gateway:{lng_dr}",
            "local_network_gateway",
            "lng-dr",
            _EAST,
            resource_group="rg-hub",
            gateway_ip_address="198.51.100.30",
            fqdn="",
            address_prefixes=["10.20.0.0/16"],
            bgp_asn="",
            bgp_peering_addresses=[],
        ),
        _res(
            f"expressroute:{circuit}",
            "expressroute",
            "er-primary",
            _EAST,
            status="Provisioned",
            resource_group="rg-hub",
            service_provider="Equinix",
            peering_location="Washington DC",
            bandwidth_mbps=1000,
            circuit_provisioning_state="Enabled",
            service_provider_provisioning_state="Provisioned",
            sku_tier="Standard",
            sku_family="MeteredData",
            service_key="",
            peerings=[
                {
                    "type": "AzurePrivatePeering",
                    "state": "Enabled",
                    "azure_asn": "12076",
                    "peer_asn": "65010",
                    "primary_peer_prefix": "192.0.2.0/30",
                    "secondary_peer_prefix": "192.0.2.4/30",
                    "vlan": 310,
                }
            ],
        ),
        _res(
            f"route_table:{rt_prod}",
            "route_table",
            "rt-prod",
            _EAST,
            status="Succeeded",
            resource_group="rg-prod",
            disable_bgp_route_propagation=False,
            route_count=3,
            routes=[
                _route("to-internet-via-firewall", "0.0.0.0/0", "VirtualAppliance", "10.230.1.4"),
                _route("local", "10.231.0.0/16", "VnetLocal"),
                _route("drop-legacy", "10.99.0.0/16", "None"),
            ],
            route_summaries=[],
            subnet_ids=[f"{PROD}/app", f"{PROD}/db"],
        ),
        _res(
            f"nat_gateway:{nat_prod}",
            "nat_gateway",
            "nat-prod",
            _EAST,
            resource_group="rg-prod",
            sku="Standard",
            idle_timeout_minutes=4,
            public_ips=["203.0.113.80"],
            subnet_ids=[f"{PROD}/app"],
            vnet_ids=[PROD],
        ),
        _res(
            f"firewall:{firewall}",
            "azure_firewall",
            "azfw-hub",
            _EAST,
            resource_group="rg-hub",
            sku="AZFW_VNet",
            tier="Standard",
            threat_intel_mode="Alert",
            # Classic rule collections, not a firewall policy: its DNAT rules are read.
            firewall_policy="",
            private_ip="10.230.1.4",
            private_ips=["10.230.1.4"],
            public_ips=["203.0.113.70"],
            subnet_id=f"{HUB}/AzureFirewallSubnet",
            vnet_id=HUB,
            dnat_rules=[
                {
                    "source": "classic",
                    "collection": "inbound-dnat",
                    "priority": 100,
                    "action": "Dnat",
                    "name": "https-to-app",
                    "protocols": ["TCP"],
                    "source_addresses": ["*"],
                    "destination_addresses": ["203.0.113.70"],
                    "destination_ports": ["443"],
                    "translated_address": "10.231.10.100",
                    "translated_port": "443",
                }
            ],
        ),
        _res(
            f"firewall:{SUBSCRIPTION}:rg-west:azfw-west",
            "azure_firewall",
            "azfw-west",
            _WEST,
            resource_group="rg-west",
            sku="AZFW_VNet",
            tier="Premium",
            threat_intel_mode="Deny",
            # Managed by a firewall policy with a parent: the parent's DNAT rules come first.
            firewall_policy="fwpol-west",
            firewall_policy_id=(
                f"/subscriptions/{SUBSCRIPTION}/resourceGroups/rg-west/providers"
                "/Microsoft.Network/firewallPolicies/fwpol-west"
            ),
            policy_dnat_rules_read=True,
            private_ip="10.232.0.4",
            private_ips=["10.232.0.4"],
            public_ips=["203.0.113.95"],
            subnet_id=f"{WEST}/AzureFirewallSubnet",
            vnet_id=WEST,
            dnat_rules=[
                _policy_dnat("fwpol-base", "base-dnat", "ssh-to-jump", "22", "10.232.1.11", "22"),
                _policy_dnat("fwpol-west", "west-dnat", "https-to-web", "443", "10.232.1.11", "8443"),
            ],
        ),
        _vm(f"{SUBSCRIPTION}:rg-hub:vmx-hub-1", HUB, [("hub-nva", "10.230.3.10", "203.0.113.61")], forwards=True),
        _vm(f"{SUBSCRIPTION}:rg-hub:mgmt-jump", HUB, [("hub-mgmt", "10.230.2.5", "")]),
        _vm(f"{SUBSCRIPTION}:rg-prod:app-vm-1", PROD, [("app", "10.231.10.21", "")]),
        _vm(f"{SUBSCRIPTION}:rg-prod:db-vm-1", PROD, [("db", "10.231.20.31", "")]),
        _vm(f"{SUBSCRIPTION}:rg-west:web-vm-1", WEST, [("web", "10.232.1.11", "203.0.113.91")], region=_WEST),
        _nsg(
            nsg_app,
            [
                _rule("AllowHttpsFromCorp", 100, "inbound", "allow", "tcp", "443", "10.0.0.0/8", "*"),
                _rule("AllowSshFromMgmt", 110, "inbound", "allow", "tcp", "22", "10.230.2.0/24", "*"),
                _rule("DenyVnetInBound", 200, "inbound", "deny", "all", "all", "VirtualNetwork", "*"),
            ],
            [f"{PROD}/app", f"{PROD}/batch"],
        ),
        _nsg(
            nsg_db,
            [
                # Only the application subnet reaches the database.
                _rule("AllowPostgresFromApp", 100, "inbound", "allow", "tcp", "5432", "10.231.10.0/24", "*"),
                _rule("AllowSshFromMgmt", 110, "inbound", "allow", "tcp", "22", "10.230.2.0/24", "*"),
                _rule("DenyVnetInBound", 200, "inbound", "deny", "all", "all", "VirtualNetwork", "*"),
                _rule("DenyInternetOutBound", 100, "outbound", "deny", "all", "all", "*", "Internet"),
            ],
            [f"{PROD}/db"],
        ),
        _nsg(
            nsg_mgmt,
            [_rule("AllowSshFromCorp", 100, "inbound", "allow", "tcp", "22", "10.0.0.0/8", "*")],
            [f"{HUB}/hub-mgmt"],
        ),
        *_services(),
    ]
    connections = [
        _peering(HUB, PROD, "hub-to-prod", "10.231.0.0/16", "10.233.0.0/16", transit=True),
        _peering(PROD, HUB, "prod-to-hub", "10.230.0.0/16", remote_gateways=True),
        _peering(PROD, WEST, "prod-to-west", "10.232.0.0/16"),
        _peering(WEST, PROD, "west-to-prod", "10.231.0.0/16", "10.233.0.0/16"),
        _peering(HUB, SHARED, "hub-to-shared", "10.250.0.0/16", transit=True),
        _conn(
            f"vnet:{HUB}",
            f"virtual_network_gateway:{vgw}",
            "virtual_network_gateway_attachment",
            subnet_name="GatewaySubnet",
        ),
        _conn(
            f"vnet:{HUB}",
            f"virtual_network_gateway:{ergw}",
            "virtual_network_gateway_attachment",
            subnet_name="GatewaySubnet",
        ),
        _conn(f"vnet:{PROD}", f"nat_gateway:{nat_prod}", "nat_gateway_attachment"),
        _conn(f"vnet:{PROD}", f"route_table:{rt_prod}", "route_table_association", "attached", subnet_name="app"),
        _conn(
            f"virtual_network_gateway:{vgw}",
            f"local_network_gateway:{lng_hq}",
            "ipsec",
            name="hq-s2s",
            connection_type="IPsec",
            connection_status="Connected",
            connection_protocol="IKEv2",
            routing_weight=10,
            enable_bgp=True,
            use_policy_based_traffic_selectors=False,
            ingress_bytes_transferred=48213991,
            egress_bytes_transferred=39120044,
            express_route_gateway_bypass=False,
        ),
        _conn(
            f"virtual_network_gateway:{vgw}",
            f"local_network_gateway:{lng_dr}",
            "ipsec",
            name="dr-s2s",
            connection_type="IPsec",
            connection_status="NotConnected",
            connection_protocol="IKEv2",
            routing_weight=0,
            enable_bgp=False,
            use_policy_based_traffic_selectors=False,
            ingress_bytes_transferred=0,
            egress_bytes_transferred=0,
            express_route_gateway_bypass=False,
        ),
        _conn(
            f"virtual_network_gateway:{ergw}",
            f"expressroute:{circuit}",
            "expressroute",
            name="er-primary-connection",
            connection_type="ExpressRoute",
            connection_status="Connected",
            connection_protocol="",
            routing_weight=0,
            enable_bgp=False,
            use_policy_based_traffic_selectors=False,
            ingress_bytes_transferred=902113344,
            egress_bytes_transferred=771002911,
            express_route_gateway_bypass=False,
        ),
    ]
    # The Azure IDs and regions the Azure Monitor traffic is read by, and the
    # traffic a discovery puts on the records (``azure.link_metrics``), read
    # from the stand-in below.
    for record in connections:
        name = record["metadata"].get("name")
        if record["connection_type"] in ("ipsec", "expressroute") and name:
            record["metadata"].update(resource_id=_arm("rg-hub", "connections", name), location=_EAST)
    for record in resources:
        if record["resource_type"] == "expressroute":
            record["metadata"]["resource_id"] = _arm("rg-hub", "expressRouteCircuits", record["name"])
    records = {
        str(r["metadata"].get("resource_id")).lower(): r
        for r in [*resources, *connections]
        if r["metadata"].get("resource_id")
    }
    client = SampleMetricsClient()
    for kind, _location, ids in link_metrics.batches(
        [
            (
                link_metrics.CIRCUIT_TYPE if r.get("resource_type") == "expressroute" else link_metrics.CONNECTION_TYPE,
                _EAST,
                r["metadata"]["resource_id"],
            )
            for r in records.values()
        ]
    ):
        answer = client.query_resources(resource_ids=ids, metric_namespace=kind, metric_names=[])
        for resource_id, samples in link_metrics.result_samples(answer, client.aggregation(kind)).items():
            records[resource_id]["metadata"][link_metrics.SAMPLES_KEY] = samples
    return resources, connections


# ── Azure Monitor traffic (``azure.link_metrics``) ──────────────────────────
# Metrics batch answers in the shape azure-monitor-query returns them
# (``MetricsQueryResult`` -> ``Metric`` -> ``TimeSeriesElement`` ->
# ``MetricValue``), as plain dicts: ten one-minute values per metric.

SAMPLE_METRICS_START = datetime(2026, 9, 30, 11, 0, tzinfo=UTC)
# Bits per second of each minute, by connection or circuit name; the DR
# connection is down: no data points at all.
_SAMPLE_BPS: dict[str, tuple[float, float]] = {
    "hq-s2s": (4_000_000.0, 1_500_000.0),
    "er-primary-connection": (120_000_000.0, 80_000_000.0),
    "er-primary": (60_000_000.0, 40_000_000.0),
}


class SampleMetricsClient:
    """A stand-in for ``azure.monitor.query.MetricsClient``: answers
    ``query_resources`` from ``_SAMPLE_BPS`` (per minute, the value of each
    direction), ten minutes from ``SAMPLE_METRICS_START``."""

    def __init__(self) -> None:
        self.calls: list[dict] = []

    @staticmethod
    def aggregation(kind: str) -> str:
        return "Total" if kind == link_metrics.CIRCUIT_TYPE else "Average"

    def query_resources(self, **kwargs: Any) -> list[dict]:
        self.calls.append(kwargs)
        field = self.aggregation(kwargs["metric_namespace"]).lower()
        results = []
        for resource_id in kwargs["resource_ids"]:
            values = _SAMPLE_BPS.get(resource_id.rsplit("/", 1)[-1])
            metrics = [
                {
                    "id": f"{resource_id}/providers/Microsoft.Insights/metrics/{name}",
                    "name": name,
                    "unit": "BitsPerSecond",
                    "timeseries": [
                        {
                            "metadata_values": {},
                            "data": [
                                {"timestamp": SAMPLE_METRICS_START + timedelta(minutes=n), field: value}
                                for n in range(10)
                            ],
                        }
                    ],
                }
                for name, value in zip(link_metrics.METRIC_NAMES, values or (), strict=False)
            ]
            results.append({"timespan": "", "metrics": metrics, "namespace": kwargs["metric_namespace"]})
        return results


# ── Alert feed answers (``azure.alerts``, ``routes.azure_alerts``) ──────────
# Invented ARM answers for the Azure alert feed tests: the all-zero
# subscription GUID and made-up resource names.

ALERT_SUBSCRIPTION = "00000000-0000-0000-0000-000000000000"
ALERT_VM_ID = (
    f"/subscriptions/{ALERT_SUBSCRIPTION}/resourceGroups/rg-app/providers/Microsoft.Compute/virtualMachines/app-vm-01"
)
ALERT_GATEWAY_ID = (
    f"/subscriptions/{ALERT_SUBSCRIPTION}/resourceGroups/rg-hub/providers/Microsoft.Network/"
    "virtualNetworkGateways/hub-vpn-gw"
)


def monitor_alert(
    alert_id: str = "11111111-0000-0000-0000-000000000001",
    *,
    rule: str = "app-vm-cpu",
    severity: str = "Sev1",
    condition: str = "Fired",
    state: str = "New",
    target: str = ALERT_VM_ID,
    service: str = "Platform",
) -> dict:
    """A ``value`` entry of Alerts Management ``Alerts_GetAll``."""
    return {
        "id": f"/subscriptions/{ALERT_SUBSCRIPTION}/providers/Microsoft.AlertsManagement/alerts/{alert_id}",
        "type": "Microsoft.AlertsManagement/alerts",
        "name": rule,
        "properties": {
            "essentials": {
                "severity": severity,
                "signalType": "Metric",
                "alertState": state,
                "monitorCondition": condition,
                "monitorService": service,
                "targetResource": target,
                "targetResourceName": target.rsplit("/", 1)[-1],
                "targetResourceGroup": "rg-app",
                "targetResourceType": "virtualmachines",
                "alertRule": f"/subscriptions/{ALERT_SUBSCRIPTION}/resourceGroups/rg-app/providers/"
                f"microsoft.insights/metricalerts/{rule}",
                "startDateTime": "2026-11-20T08:00:00.1234567Z",
                "lastModifiedDateTime": "2026-11-20T08:05:00Z",
                "description": "Percentage CPU above 90",
            }
        },
    }


ALERT_VAULT_ID = (
    f"/subscriptions/{ALERT_SUBSCRIPTION}/resourceGroups/rg-backup/providers/Microsoft.RecoveryServices/"
    "vaults/example-vault"
)
BACKUP_JOB_ID = "22222222-0000-0000-0000-00000000000a"


def backup_alert(alert_id: str = "11111111-0000-0000-0000-0000000000b1", *, context: dict | None = None) -> dict:
    """An Azure Backup failure alert on ``ALERT_VAULT_ID``; ``context`` is the
    ``properties.context`` the list carries (none by default)."""
    alert = monitor_alert(
        alert_id, rule="Backup failure", severity="Sev1", target=ALERT_VAULT_ID, service="Azure Backup"
    )
    essentials = alert["properties"]["essentials"]
    essentials.update(
        targetResourceType="Microsoft.RecoveryServices/vaults",
        targetResourceGroup="rg-backup",
        description="Fires when a scheduled backup in the vault fails",
        startDateTime="2026-11-20T08:30:00Z",
    )
    if context is not None:
        alert["properties"]["context"] = context
    return alert


def backup_job(
    job_id: str = BACKUP_JOB_ID,
    *,
    item: str = "app-vm-01",
    status: str = "Failed",
    start: str = "2026-11-20T08:00:00Z",
    vault: str = ALERT_VAULT_ID,
) -> dict:
    """A ``BackupJobs`` entry of the vault (``Jobs_Get`` shape)."""
    return {
        "id": f"{vault}/backupJobs/{job_id}",
        "name": job_id,
        "type": "Microsoft.RecoveryServices/vaults/backupJobs",
        "properties": {
            "jobType": "AzureIaaSVMJob",
            "backupManagementType": "AzureIaasVM",
            "entityFriendlyName": item,
            "operation": "Backup",
            "status": status,
            "startTime": start,
            "endTime": "2026-11-20T08:20:00Z",
            "activityId": "33333333-0000-0000-0000-000000000001",
            "errorDetails": [
                {
                    "errorCode": 400042,
                    "errorTitle": "The VM agent is not responding",
                    "errorString": "The backup extension could not reach the VM agent.",
                    "recommendations": ["Restart the VM agent service.", "Retry the backup."],
                }
            ]
            if status == "Failed"
            else [],
        },
    }


def availability_status(resource_id: str = ALERT_VM_ID, state: str = "Unavailable") -> dict:
    """A ``value`` entry of Resource Health ``AvailabilityStatuses_ListBySubscriptionId``."""
    return {
        "id": f"{resource_id}/providers/Microsoft.ResourceHealth/availabilityStatuses/current",
        "name": "current",
        "type": "Microsoft.ResourceHealth/AvailabilityStatuses",
        "properties": {
            "availabilityState": state,
            "title": f"{state}",
            "summary": "The virtual machine is stopping because of a host failure." if state != "Available" else "",
            "reasonType": "Unplanned" if state != "Available" else "",
            "occuredTime": "2026-11-20T08:10:00Z",
            "reportedTime": "2026-11-20T08:12:00Z",
        },
    }


def arm_page(items: list[dict], next_link: str = "") -> dict:
    page: dict = {"value": list(items)}
    if next_link:
        page["nextLink"] = next_link
    return page
