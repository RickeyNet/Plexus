"""Tests for Meraki security compliance.

* catalog      - every check is well-formed; built-in Meraki profiles name
                 real checks
* evaluation   - the sample organization produces the expected findings per
                 target (organization / network / switch), unknown checks
                 and unreadable payloads are reported, not swallowed
* collector    - fetches only what the profile's checks need; 403 marks a
                 payload unreadable, 404 skips it
* host scans   - rules of type "meraki" are ignored by the running-config
                 evaluator
* HTTP API     - checks catalog, assignment CRUD, background scan of the
                 demo organization, results, status, summary, validation
"""

from __future__ import annotations

import json
from functools import partial

import httpx
import netcontrol.app as app_module
import pytest
from netcontrol.integrations.meraki import payload_cache
from netcontrol.integrations.meraki.client import MerakiClient
from netcontrol.integrations.meraki.collector import collect_organization
from netcontrol.integrations.meraki.compliance import (
    CHECKS,
    ENDPOINTS,
    SCOPES,
    Unreadable,
    build_sample_compliance_raw,
    catalog,
    collect_compliance_data,
    evaluate_profile,
    required_endpoints,
    rule_template,
    summarise_results,
)
from routes.builtin_compliance_profiles import BUILTIN_PROFILES


@pytest.fixture(autouse=True)
def _empty_payload_cache():
    """Payloads kept by one test (keyed by row ids that restart with every
    test database) must not reach the next."""
    payload_cache.clear()
    yield
    payload_cache.clear()


# ── Catalog ──────────────────────────────────────────────────────────────────


def test_every_check_is_well_formed():
    assert len(CHECKS) >= 35
    for check in CHECKS.values():
        assert check.scope in SCOPES
        assert check.name and check.description and check.ios_equivalent
        for key in check.requires:
            assert key in ENDPOINTS or key in ("ports", "device", "network", "ssid"), (check.id, key)
        if check.scope == "device":
            assert "ports" in check.requires or any(
                ENDPOINTS[k][0] == "device" for k in check.requires if k in ENDPOINTS
            )
    entries = catalog()
    assert {e["id"] for e in entries} == set(CHECKS)
    assert all(e["category_label"] for e in entries)


def test_rule_template_selects_the_check_with_defaults():
    rule = rule_template("switch_port_access_policy")
    assert rule["type"] == "meraki" and rule["check"] == "switch_port_access_policy"
    assert rule["params"]["allowed_types"] == ["Sticky MAC allow list", "MAC allow list", "Custom access policy"]
    assert "params" not in rule_template("mx_amp_enabled")


def test_builtin_meraki_profiles_reference_known_checks():
    meraki_profiles = [p for p in BUILTIN_PROFILES if p[0].startswith("Meraki ")]
    assert len(meraki_profiles) == 4
    for _name, _desc, _sev, rules in meraki_profiles:
        assert rules
        for rule in rules:
            assert rule["type"] == "meraki"
            assert rule["check"] in CHECKS, rule["check"]
            # The built-in parameters are the check's defaults.
            assert rule.get("params", {}) == CHECKS[rule["check"]].params


def test_required_endpoints_follow_the_rules():
    assert required_endpoints([rule_template("switch_port_bpdu_guard")]) == {"switch_ports"}
    assert required_endpoints([rule_template("switch_port_unused_disabled")]) == {"switch_ports", "port_statuses"}
    assert required_endpoints([rule_template("switch_dhcp_rogue_alert")]) == {"dhcp_server_policy", "alerts"}
    assert required_endpoints([rule_template("ssid_pmf_enabled")]) == {"ssids"}
    assert required_endpoints([rule_template("ssid_guest_isolated")]) == {"ssids", "ssid_l3_firewall"}
    assert required_endpoints([{"type": "must_contain", "pattern": "x"}]) == set()
    assert required_endpoints([{"type": "meraki", "check": "nope"}]) == set()


# ── Evaluation ───────────────────────────────────────────────────────────────


@pytest.fixture(scope="module")
def sample_results() -> list[dict]:
    rules = [rule_template(check_id) for check_id in CHECKS]
    return evaluate_profile(rules, build_sample_compliance_raw())


def _target(results: list[dict], kind: str, name: str) -> dict:
    return next(r for r in results if r["target_kind"] == kind and r["target_name"] == name)


def _failed(result: dict) -> set[str]:
    return {f["check"] for f in result["findings"] if f["passed"] is False}


def test_sample_targets_cover_org_networks_and_switches(sample_results):
    kinds = {r["target_kind"] for r in sample_results}
    assert kinds == {"org", "network", "device", "ssid"}
    assert sample_results[0]["target_kind"] == "org"
    # Only switches are device targets; access points and appliances have no port checks.
    assert all(r["model"].startswith("MS") for r in sample_results if r["target_kind"] == "device")
    counts = summarise_results(sample_results)
    assert counts["targets"] == len(sample_results) and counts["errors"] == 0
    assert counts["non_compliant"] > 0 and counts["compliant"] > 0


def test_sample_weak_branch_fails_the_switch_and_appliance_checks(sample_results):
    boston = _target(sample_results, "network", "Branch-Boston")
    assert boston["status"] == "non-compliant"
    assert {
        "switch_dhcp_server_policy",
        "switch_arp_inspection",
        "switch_storm_control",
        "mx_ip_source_guard",
        "mx_ids_prevention",
        "mx_firewalled_services",
        "mx_port_forwarding_restricted",
        "mx_l3_firewall_logging",
        "net_syslog_configured",
        "net_snmp_no_v2c",
    } <= _failed(boston)
    # The evidence names the offending object.
    pf = next(f for f in boston["findings"] if f["check"] == "mx_port_forwarding_restricted")
    assert pf["evidence"] and "Camera NVR" in pf["evidence"][0]

    atlanta = _target(sample_results, "network", "Branch-Atlanta")
    assert atlanta["status"] == "compliant", _failed(atlanta)


def test_sample_weak_switch_fails_port_checks_with_port_evidence(sample_results):
    weak = _target(sample_results, "device", "Branch-Boston-SW1")
    assert weak["status"] == "non-compliant"
    assert {
        "switch_port_access_policy",
        "switch_port_bpdu_guard",
        "switch_port_native_vlan",
        "switch_port_trunk_pruned",
        "switch_port_storm_control",
    } <= _failed(weak)
    access = next(f for f in weak["findings"] if f["check"] == "switch_port_access_policy")
    assert "3 of" in access["detail"]
    assert any("port 5" in e for e in access["evidence"])
    # The unused-ports check needs live port statuses, which the sample does
    # not carry: it is not applicable rather than failed.
    assert "switch_port_unused_disabled" not in {f["check"] for f in weak["findings"]}

    healthy = _target(sample_results, "device", "HQ-DataCenter-SW1")
    assert healthy["status"] == "compliant", _failed(healthy)


def test_sample_ssids_are_targets_with_per_ssid_findings(sample_results):
    ssids = [r for r in sample_results if r["target_kind"] == "ssid"]
    # Two enabled SSIDs per wireless network, each its own target, in its network.
    networks = {r["network_name"] for r in sample_results if r["target_kind"] == "network"}
    assert len(ssids) == 2 * len(networks)
    assert all(r["network_name"] and r["model"].startswith("SSID ") for r in ssids)

    weak_corp = next(r for r in ssids if r["network_name"] == "Branch-Boston" and r["target_name"] == "Corp")
    assert _failed(weak_corp) == {"ssid_wpa2_or_better", "ssid_radius_redundancy", "ssid_pmf_enabled"}
    # Guest-only checks leave no finding on a corporate SSID.
    corp_checks = {f["check"] for f in weak_corp["findings"]}
    assert not corp_checks & {"ssid_guest_isolated", "ssid_guest_lan_firewall", "ssid_guest_bandwidth_limit"}
    assert "ssid_splash_on_open" not in corp_checks

    weak_guest = next(r for r in ssids if r["network_name"] == "Branch-Boston" and r["target_name"] == "Guest")
    assert _failed(weak_guest) == {"ssid_guest_isolated", "ssid_guest_lan_firewall", "ssid_guest_bandwidth_limit"}
    lan = next(f for f in weak_guest["findings"] if f["check"] == "ssid_guest_lan_firewall")
    assert "allow" in lan["detail"]
    assert "ssid_enterprise_auth" not in {f["check"] for f in weak_guest["findings"]}

    good_guest = next(r for r in ssids if r["network_name"] == "Branch-Atlanta" and r["target_name"] == "Guest")
    assert good_guest["status"] == "compliant", _failed(good_guest)
    good_corp = next(r for r in ssids if r["network_name"] == "Branch-Atlanta" and r["target_name"] == "Corp")
    assert good_corp["status"] == "compliant", _failed(good_corp)


def test_ssid_checks_without_the_per_ssid_payload():
    raw = build_sample_compliance_raw()
    raw["ssids_detail"] = {}
    rules = [rule_template("ssid_guest_isolated"), rule_template("ssid_guest_lan_firewall")]
    results = evaluate_profile(rules, raw)
    guests = [r for r in results if r["target_name"] == "Guest"]
    assert guests
    for g in guests:
        checks = {f["check"] for f in g["findings"]}
        # The optional firewall payload is missing: isolation is judged on the
        # SSID alone; the firewall-only check is not applicable.
        assert checks == {"ssid_guest_isolated"}
    # An unreadable SSID list becomes one unreadable target for the network.
    raw["networks_detail"]["N_1000"]["ssids"] = Unreadable("HTTP 403")
    results = evaluate_profile(rules, raw)
    hq = next(r for r in results if r["network_id"] == "N_1000")
    assert hq["status"] == "error" and hq["target_id"] == "N_1000:*" and hq["unreadable_rules"] == 2


def test_sample_org_findings_name_the_admins(sample_results):
    org = sample_results[0]
    assert org["status"] == "non-compliant"
    failed = _failed(org)
    assert {"org_admins_2fa", "org_admins_active", "org_login_2fa_enforced"} <= failed
    assert "org_snmp_v3_only" not in failed and "org_login_lockout" not in failed
    two_fa = next(f for f in org["findings"] if f["check"] == "org_admins_2fa")
    assert two_fa["evidence"] == ["Former Contractor <contractor@example.net>"]


def test_rule_params_override_defaults():
    raw = build_sample_compliance_raw()
    strict = {"type": "meraki", "check": "org_login_lockout", "params": {"max_attempts": 3}}
    results = evaluate_profile([strict], raw)
    assert results[0]["findings"][0]["passed"] is False
    assert "5 attempts" in results[0]["findings"][0]["detail"]
    # Exempting the weak ports by name clears the access-policy finding.
    exempt = {
        "type": "meraki",
        "check": "switch_port_access_policy",
        "params": {"exempt_name_pattern": "^Access [5-7]$"},
    }
    weak = _target(evaluate_profile([exempt], raw), "device", "Branch-Boston-SW1")
    assert weak["status"] == "compliant"


def test_unknown_check_and_unreadable_payload_are_reported():
    raw = build_sample_compliance_raw()
    raw["org"]["admins"] = Unreadable("HTTP 403")
    raw["switch_ports"] = Unreadable("HTTP 403")
    rules = [
        {"name": "Typo", "type": "meraki", "check": "does_not_exist"},
        rule_template("org_admins_2fa"),
        rule_template("org_login_strong_passwords"),
        rule_template("switch_port_bpdu_guard"),
    ]
    results = evaluate_profile(rules, raw)
    org = results[0]
    by_check = {f["check"]: f for f in org["findings"]}
    assert by_check["does_not_exist"]["unreadable"] and "Unknown Meraki check" in by_check["does_not_exist"]["detail"]
    assert by_check["org_admins_2fa"]["unreadable"] and "HTTP 403" in by_check["org_admins_2fa"]["detail"]
    assert by_check["org_login_strong_passwords"]["passed"] is True
    # Unreadable is not a violation: the status says the scan could not tell.
    assert org["status"] == "error" and org["failed_rules"] == 0 and org["unreadable_rules"] == 2
    switches = [r for r in results if r["target_kind"] == "device"]
    assert switches and all(r["status"] == "error" for r in switches)


def test_non_meraki_rules_and_inapplicable_networks_are_ignored():
    raw = build_sample_compliance_raw()
    # A wireless-only network has no switch or appliance checks.
    raw["networks"][0]["productTypes"] = ["wireless"]
    rules = [{"type": "must_contain", "pattern": "ntp"}, rule_template("switch_rstp_enabled")]
    results = evaluate_profile(rules, raw)
    names = {r["target_name"] for r in results}
    assert raw["networks"][0]["name"] not in names
    assert all(r["target_kind"] == "network" for r in results)
    assert evaluate_profile([{"type": "regex_match", "pattern": "x"}], raw) == []


# ── Collector ────────────────────────────────────────────────────────────────


def _client(handler) -> MerakiClient:
    return MerakiClient("test-key", transport=httpx.MockTransport(handler), requests_per_second=50)


@pytest.mark.asyncio
async def test_collector_fetches_only_what_the_rules_need():
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path.split("/api/v1/", 1)[1]
        seen.append(path)
        if path == "organizations/1":
            return httpx.Response(200, json={"id": "1", "name": "Acme"})
        if path == "organizations/1/networks":
            return httpx.Response(
                200,
                json=[
                    {"id": "N1", "name": "Site A", "productTypes": ["switch", "appliance"]},
                    {"id": "N2", "name": "Site B", "productTypes": ["wireless"]},
                    {"id": "N3", "name": "Site C", "productTypes": ["wireless"]},
                ],
            )
        if path == "organizations/1/devices":
            return httpx.Response(
                200,
                json=[
                    {"serial": "S1", "name": "sw1", "model": "MS120", "networkId": "N1", "productType": "switch"},
                    {"serial": "A1", "name": "ap1", "model": "MR46", "networkId": "N2", "productType": "wireless"},
                ],
            )
        if path == "organizations/1/switch/ports/bySwitch":
            return httpx.Response(
                200,
                json=[
                    {
                        "serial": "S1",
                        "ports": [
                            {"portId": "1", "enabled": True, "type": "access", "stpGuard": "disabled", "vlan": 10},
                            {"portId": "2", "enabled": True, "type": "trunk", "stpGuard": "loop guard", "vlan": 99},
                        ],
                    }
                ],
            )
        if path == "networks/N1/switch/dhcpServerPolicy":
            return httpx.Response(403, json={"errors": ["forbidden"]})
        if path == "networks/N1/switch/stp":
            return httpx.Response(404, json={"errors": ["not found"]})
        if path == "networks/N2/wireless/ssids":
            return httpx.Response(
                200,
                json=[
                    {
                        "number": 0,
                        "name": "Guest WiFi",
                        "enabled": True,
                        "authMode": "psk",
                        "ipAssignmentMode": "Bridge mode",
                    },
                    {"number": 1, "name": "Unused", "enabled": False, "authMode": "open"},
                ],
            )
        if path == "networks/N3/wireless/ssids":
            return httpx.Response(403, json={"errors": ["forbidden"]})
        if path == "networks/N2/wireless/ssids/0/firewall/l3FirewallRules":
            return httpx.Response(
                200,
                json={
                    "rules": [{"comment": "Wireless clients accessing LAN", "policy": "deny", "destCidr": "Local LAN"}]
                },
            )
        if path == "organizations/1/devices/syslog/servers/byNetwork":
            servers = [{"host": "192.0.2.10", "port": 514, "roles": ["applianceEventLog"]}]
            return httpx.Response(
                200,
                json={
                    "items": [
                        {"network": {"id": "N1"}, "servers": servers},
                        {"network": {"id": "N2"}, "servers": []},
                        # A network outside the organization's selection is ignored.
                        {"network": {"id": "N9"}, "servers": servers},
                    ],
                    "meta": {"counts": {"items": {"total": 3, "remaining": 0}}},
                },
            )
        if path.endswith("syslogServers"):
            return httpx.Response(200, json={"servers": [{"host": "192.0.2.11", "port": 514, "roles": ["Flows"]}]})
        raise AssertionError(f"unexpected call {path}")

    rules = [
        rule_template("switch_dhcp_server_policy"),
        rule_template("switch_rstp_enabled"),
        rule_template("switch_port_bpdu_guard"),
        rule_template("net_syslog_configured"),
        rule_template("ssid_guest_isolated"),
    ]
    async with _client(handler) as client:
        raw = await collect_compliance_data(client, "1", rules)

    # Switch endpoints only for the switch network; no wireless, appliance
    # or organization settings were requested. Syslog comes from one
    # organization call; only Site C, missing from it, is read by itself.
    assert "networks/N2/switch/dhcpServerPolicy" not in seen
    assert [p for p in seen if p.endswith("syslogServers")] == ["networks/N3/syslogServers"]
    assert raw["networks_detail"]["N1"]["syslog"]["servers"][0]["host"] == "192.0.2.10"
    assert raw["networks_detail"]["N2"]["syslog"] == {"servers": []} and "N9" not in raw["networks_detail"]
    assert not any("loginSecurity" in p for p in seen)
    # The per-SSID firewall is read for the enabled SSID only, and never for the switch network.
    assert "networks/N2/wireless/ssids/0/firewall/l3FirewallRules" in seen
    assert not any("ssids/1/" in p for p in seen) and not any(p.startswith("networks/N1/wireless") for p in seen)
    assert raw["ssids_detail"]["N2"]["0"]["ssid_l3_firewall"]["rules"]
    assert isinstance(raw["networks_detail"]["N1"]["dhcp_server_policy"], Unreadable)
    assert raw["networks_detail"]["N1"]["stp"] is None
    assert raw["switch_ports"]["S1"][0]["portId"] == "1"
    assert raw["errors"] and raw["errors"][0]["status"] == 403

    results = evaluate_profile(rules, raw)
    site_a = _target(results, "network", "Site A")
    checks = {f["check"]: f for f in site_a["findings"]}
    assert checks["switch_dhcp_server_policy"]["unreadable"]
    assert "switch_rstp_enabled" not in checks  # 404: not applicable
    assert checks["net_syslog_configured"]["passed"] is True
    sw1 = _target(results, "device", "sw1")
    assert _failed(sw1) == {"switch_port_bpdu_guard"}
    assert not any(r["target_name"] == "ap1" for r in results)
    guest = _target(results, "ssid", "Guest WiFi")
    assert guest["status"] == "compliant" and "denies Local LAN" in guest["findings"][0]["detail"]
    site_c = next(r for r in results if r["target_kind"] == "ssid" and r["network_name"] == "Site C")
    assert site_c["status"] == "error"


@pytest.mark.asyncio
async def test_collector_falls_back_to_syslog_per_network():
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path.split("/api/v1/", 1)[1]
        seen.append(path)
        if path == "organizations/1":
            return httpx.Response(200, json={"id": "1", "name": "Acme"})
        if path == "organizations/1/networks":
            return httpx.Response(
                200,
                json=[{"id": n, "name": f"Site {n}", "productTypes": ["appliance"]} for n in ("N1", "N2")],
            )
        if path == "organizations/1/devices":
            return httpx.Response(200, json=[])
        if path == "organizations/1/devices/syslog/servers/byNetwork":
            return httpx.Response(403, json={"errors": ["forbidden"]})
        if path == "networks/N1/syslogServers":
            return httpx.Response(200, json={"servers": [{"host": "192.0.2.10", "port": 514, "roles": ["Flows"]}]})
        if path == "networks/N2/syslogServers":
            return httpx.Response(200, json={"servers": []})
        raise AssertionError(f"unexpected call {path}")

    rules = [rule_template("net_syslog_configured")]
    async with _client(handler) as client:
        raw = await collect_compliance_data(client, "1", rules)

    assert sorted(p for p in seen if p.endswith("syslogServers")) == [
        "networks/N1/syslogServers",
        "networks/N2/syslogServers",
    ]
    # The refused organization call is no collection warning: every network was read.
    assert raw["errors"] == []
    results = evaluate_profile(rules, raw)
    assert _target(results, "network", "Site N1")["status"] == "compliant"
    assert _failed(_target(results, "network", "Site N2")) == {"net_syslog_configured"}


@pytest.mark.asyncio
async def test_collector_requires_the_inventory():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, json={"errors": ["Invalid API key"]})

    from netcontrol.integrations.meraki.client import MerakiApiError

    async with _client(handler) as client:
        with pytest.raises(MerakiApiError) as exc:
            await collect_compliance_data(client, "1", [rule_template("org_admins_2fa")])
    assert exc.value.status_code == 401


def _port_status_handler(seen: list[str], by_switch: httpx.Response):
    """An organization of three switches for the unused-port check;
    ``by_switch`` answers the organization-wide port status call."""

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path.split("/api/v1/", 1)[1]
        seen.append(path)
        if path == "organizations/1":
            return httpx.Response(200, json={"id": "1", "name": "Acme"})
        if path == "organizations/1/networks":
            return httpx.Response(200, json=[{"id": "N1", "name": "Site A", "productTypes": ["switch"]}])
        if path == "organizations/1/devices":
            return httpx.Response(
                200,
                json=[
                    {"serial": s, "name": f"sw-{s}", "model": "MS120", "networkId": "N1", "productType": "switch"}
                    for s in ("S1", "S2", "S3")
                ],
            )
        if path == "organizations/1/switch/ports/bySwitch":
            return httpx.Response(
                200,
                json=[{"serial": s, "ports": [{"portId": "1", "enabled": True}]} for s in ("S1", "S2", "S3")],
            )
        if path == "organizations/1/switch/ports/statuses/bySwitch":
            return by_switch
        if path.startswith("devices/") and path.endswith("/switch/ports/statuses"):
            return httpx.Response(200, json=[{"portId": "1", "enabled": True, "status": "Connected"}])
        raise AssertionError(f"unexpected call {path}")

    return handler


@pytest.mark.asyncio
async def test_collector_reads_port_statuses_organization_wide():
    seen: list[str] = []
    by_switch = httpx.Response(
        200,
        json={
            "items": [
                {"serial": "S1", "ports": [{"portId": "1", "enabled": True, "status": "Disconnected"}]},
                {"serial": "S2", "ports": [{"portId": "1", "enabled": True, "status": "Connected"}]},
                # A switch of a network outside the selection is ignored.
                {"serial": "S9", "ports": [{"portId": "1", "enabled": True, "status": "Disconnected"}]},
            ],
            "meta": {"counts": {"items": {"total": 3, "remaining": 0}}},
        },
    )
    rules = [rule_template("switch_port_unused_disabled")]
    async with _client(_port_status_handler(seen, by_switch)) as client:
        raw = await collect_compliance_data(client, "1", rules)

    # One organization call covers S1 and S2; only S3, missing from it, is read by itself.
    assert [p for p in seen if p.startswith("devices/")] == ["devices/S3/switch/ports/statuses"]
    assert raw["devices_detail"]["S1"]["port_statuses"][0]["status"] == "Disconnected"
    assert "S9" not in raw["devices_detail"] and raw["errors"] == []
    results = evaluate_profile(rules, raw)
    assert _failed(_target(results, "device", "sw-S1")) == {"switch_port_unused_disabled"}
    assert _target(results, "device", "sw-S2")["status"] == "compliant"
    assert _target(results, "device", "sw-S3")["status"] == "compliant"


@pytest.mark.asyncio
async def test_collector_falls_back_to_port_statuses_per_switch():
    seen: list[str] = []
    refused = httpx.Response(404, json={"errors": ["not found"]})
    rules = [rule_template("switch_port_unused_disabled")]
    async with _client(_port_status_handler(seen, refused)) as client:
        raw = await collect_compliance_data(client, "1", rules)

    assert sorted(p for p in seen if p.startswith("devices/")) == [
        f"devices/{s}/switch/ports/statuses" for s in ("S1", "S2", "S3")
    ]
    # The refused organization call is no collection warning: every switch was read.
    assert raw["errors"] == []
    assert all(r["status"] == "compliant" for r in evaluate_profile(rules, raw) if r["target_kind"] == "device")


# ── Host scans ignore Meraki rules ───────────────────────────────────────────


@pytest.mark.asyncio
async def test_host_scan_skips_meraki_rules(monkeypatch):
    import netcontrol.routes.compliance as compliance_module
    from netcontrol.routes.device_config import DeviceConfig

    async def _fake_config(_host, _creds, **_kwargs):
        return DeviceConfig(1, "hostname sw1\nip dhcp snooping\n", "", created=False, reused=True)

    monkeypatch.setattr(compliance_module, "get_device_config", _fake_config)
    profile = {
        "rules": json.dumps(
            [
                {"name": "snooping", "type": "must_contain", "pattern": "ip dhcp snooping"},
                rule_template("switch_dhcp_server_policy"),
            ]
        )
    }
    result = await compliance_module._evaluate_host_compliance({"id": 1, "ip_address": "10.0.0.1"}, profile, {})
    assert result["status"] == "compliant"
    assert result["total_rules"] == 1 and result["passed_rules"] == 1
    assert [f["name"] for f in json.loads(result["findings"])] == ["snooping"]


# ── HTTP API ─────────────────────────────────────────────────────────────────


class _CsrfClient:
    def __init__(self, client, csrf):
        self._c, self._headers = client, {"X-CSRF-Token": csrf}

    def get(self, url, **kw):
        return self._c.get(url, **kw)

    def post(self, url, **kw):
        return self._c.post(url, headers=self._headers, **kw)

    def put(self, url, **kw):
        return self._c.put(url, headers=self._headers, **kw)

    def delete(self, url, **kw):
        return self._c.delete(url, headers=self._headers, **kw)


@pytest.fixture
def api(monkeypatch, request):
    monkeypatch.setenv("APP_SECRET_KEY", "test-secret-key-meraki-compliance")
    monkeypatch.setenv("APP_API_TOKEN", "")
    monkeypatch.setenv("APP_REQUIRE_API_TOKEN", "false")
    monkeypatch.setenv("PLEXUS_DEV_BOOTSTRAP", "1")
    monkeypatch.setattr(app_module, "APP_API_TOKEN", "")
    import netcontrol.routes.meraki_compliance as routes_module
    import netcontrol.routes.meraki_topology as topology_module

    topology_module._SNAPSHOT_CACHE.clear()
    routes_module._running_scans.clear()

    from starlette.testclient import TestClient

    client = TestClient(app_module.app, raise_server_exceptions=False)
    client.__enter__()
    request.addfinalizer(lambda: client.__exit__(None, None, None))
    resp = client.post("/api/auth/login", json={"username": "admin", "password": "netcontrol"})
    return _CsrfClient(client, resp.json().get("csrf_token", ""))


def _wait_for_job(api, job_id: str) -> dict:
    job: dict = {}
    for _ in range(400):
        resp = api.get(f"/api/compliance/meraki/scans/{job_id}")
        assert resp.status_code == 200, resp.text
        job = resp.json()
        if job["status"] != "running":
            break
    return job


def _meraki_profile_id(api, name: str) -> int:
    api.post("/api/compliance/profiles/load-builtin")
    return next(p["id"] for p in api.get("/api/compliance/profiles").json() if p["name"] == name)


def test_api_checks_catalog_and_orgs(api):
    api._c.cookies.clear()
    assert api.get("/api/compliance/meraki/checks").status_code == 401


def test_api_catalog_lists_checks_with_rule_templates(api):
    body = api.get("/api/compliance/meraki/checks").json()
    ids = {c["id"] for c in body["checks"]}
    assert "switch_dhcp_server_policy" in ids and "switch_port_access_policy" in ids
    port = next(c for c in body["checks"] if c["id"] == "switch_port_access_policy")
    assert port["rule"]["type"] == "meraki" and port["scope"] == "device"
    assert body["categories"]["switching"]

    # Only Meraki organizations are offered (never their keys).
    assert api.get("/api/compliance/meraki/orgs").json() == []
    api.post("/api/sources/sample")
    orgs = api.get("/api/compliance/meraki/orgs").json()
    assert len(orgs) == 1 and orgs[0]["is_sample"] and not orgs[0]["has_api_key"]
    assert "api_key" not in orgs[0] and "api_key_enc" not in orgs[0]


def test_api_profile_validation_rejects_unknown_meraki_check(api):
    bad = api.post(
        "/api/compliance/profiles",
        json={"name": "Bad", "rules": [{"name": "x", "type": "meraki", "check": "no_such_check"}]},
    )
    assert bad.status_code == 400 and "Unknown Meraki check" in bad.text
    ok = api.post(
        "/api/compliance/profiles",
        json={"name": "Good", "rules": [rule_template("mx_amp_enabled")]},
    )
    assert ok.status_code == 201
    worse = api.put(
        f"/api/compliance/profiles/{ok.json()['id']}",
        json={"rules": [{"type": "meraki", "check": "mx_amp_enabled", "params": "nope"}]},
    )
    assert worse.status_code == 400


def test_api_profile_validation_rejects_regex_re2_cannot_compile(api):
    lookahead = [{"name": "No default", "type": "regex_match", "pattern": r"hostname (?!Router)\S+"}]
    bad = api.post("/api/compliance/profiles", json={"name": "Look", "rules": lookahead})
    assert bad.status_code == 400 and "invalid regex" in bad.text
    ok = api.post(
        "/api/compliance/profiles",
        json={"name": "Plain", "rules": [{"name": "ssh", "type": "regex_match", "pattern": r"ip ssh version \d"}]},
    )
    assert ok.status_code == 201
    worse = api.put(f"/api/compliance/profiles/{ok.json()['id']}", json={"rules": lookahead})
    assert worse.status_code == 400


def test_api_assignment_crud_and_scan_of_the_demo_organization(api):
    org_ref = api.post("/api/sources/sample").json()["org_ref"]
    profile_id = _meraki_profile_id(api, "Meraki Switch Security Baseline")

    # A profile without Meraki rules cannot be assigned to an organization.
    ios_profile = next(p["id"] for p in api.get("/api/compliance/profiles").json() if p["name"].startswith("CIS IOS"))
    refused = api.post("/api/compliance/meraki/assignments", json={"profile_id": ios_profile, "org_ref": org_ref})
    assert refused.status_code == 400

    created = api.post(
        "/api/compliance/meraki/assignments",
        json={"profile_id": profile_id, "org_ref": org_ref, "interval_seconds": 7200},
    )
    assert created.status_code == 201, created.text
    assignment_id = created.json()["id"]
    dup = api.post("/api/compliance/meraki/assignments", json={"profile_id": profile_id, "org_ref": org_ref})
    assert dup.status_code == 409

    listed = api.get("/api/compliance/meraki/assignments").json()
    assert len(listed) == 1
    assert listed[0]["profile_name"] == "Meraki Switch Security Baseline"
    assert listed[0]["org_name"].startswith("Sample Organization") and listed[0]["enabled"] is True
    assert listed[0]["interval_seconds"] == 7200 and listed[0]["last_scan_at"] is None

    updated = api.put(f"/api/compliance/meraki/assignments/{assignment_id}", json={"enabled": False})
    assert updated.status_code == 200 and updated.json()["enabled"] is False

    started = api.post(f"/api/compliance/meraki/assignments/{assignment_id}/scan-now")
    assert started.status_code == 202, started.text
    job = _wait_for_job(api, started.json()["job_id"])
    assert job["status"] == "completed", job
    result = job["result"]
    assert result["targets"] > 0 and result["non_compliant"] >= 2 and result["errors"] == 0
    assert result["status"] == "non-compliant"

    after = api.get(f"/api/compliance/meraki/assignments?profile_id={profile_id}").json()[0]
    assert after["last_scan_at"] and after["last_scan_status"] == "non-compliant"

    rows = api.get(f"/api/compliance/meraki/results?scan_id={result['scan_id']}&limit=500").json()
    assert len(rows) == result["targets"]
    kinds = {r["target_kind"] for r in rows}
    assert kinds == {"network", "device"}  # the switch baseline has no organization checks
    assert all("findings" not in r for r in rows)
    weak = next(r for r in rows if r["target_name"] == "Branch-Boston-SW1")
    assert weak["status"] == "non-compliant" and weak["model"] == "MS120-24P"
    detail = api.get(f"/api/compliance/meraki/results/{weak['id']}").json()
    assert isinstance(detail["findings"], list)
    failed = [f for f in detail["findings"] if f["passed"] is False]
    assert failed and all(f["evidence"] for f in failed if f["check"].startswith("switch_port_"))

    status = api.get(f"/api/compliance/meraki/status?org_ref={org_ref}").json()
    assert len(status) == result["targets"]
    assert status[0]["status"] == "non-compliant"  # worst first

    summary = api.get("/api/compliance/meraki/summary").json()
    assert summary["targets_scanned"] == result["targets"]
    assert summary["targets_non_compliant"] == result["non_compliant"]
    assert summary["last_scan_at"]

    # The host summary and host status stay host-only.
    assert api.get("/api/compliance/summary").json()["hosts_scanned"] == 0

    deleted = api.delete(f"/api/compliance/meraki/results/{weak['id']}")
    assert deleted.status_code == 200
    assert api.get(f"/api/compliance/meraki/results/{weak['id']}").status_code == 404

    assert api.delete(f"/api/compliance/meraki/assignments/{assignment_id}").status_code == 200
    assert api.get("/api/compliance/meraki/assignments").json() == []
    # Results outlive their assignment.
    assert len(api.get(f"/api/compliance/meraki/results?scan_id={result['scan_id']}&limit=500").json()) == len(rows) - 1


def test_api_on_demand_scan_runs_one_per_organization(api):
    org_ref = api.post("/api/sources/sample").json()["org_ref"]
    profile_id = _meraki_profile_id(api, "Meraki Dashboard Access Hardening")
    started = api.post("/api/compliance/meraki/scan", json={"profile_id": profile_id, "org_ref": org_ref})
    assert started.status_code == 202, started.text
    # A second scan of the same organization while one runs is refused (or
    # the first has already finished, in which case it is accepted).
    second = api.post("/api/compliance/meraki/scan", json={"profile_id": profile_id, "org_ref": org_ref})
    assert second.status_code in (202, 409)
    job = _wait_for_job(api, started.json()["job_id"])
    assert job["status"] == "completed", job
    rows = api.get(f"/api/compliance/meraki/results?scan_id={job['result']['scan_id']}").json()
    assert len(rows) == 1 and rows[0]["target_kind"] == "org"
    assert rows[0]["status"] == "non-compliant" and rows[0]["assignment_id"] is None

    missing = api.post("/api/compliance/meraki/scan", json={"profile_id": profile_id, "org_ref": 999})
    assert missing.status_code == 404
    assert api.get("/api/compliance/meraki/scans/nope").status_code == 404


def test_api_scan_requires_an_api_key_unless_sample(api, monkeypatch):
    org = api.post("/api/sources", json={"name": "Acme", "org_id": "1"}).json()["org"]
    profile_id = _meraki_profile_id(api, "Meraki Wireless Security Baseline")
    refused = api.post("/api/compliance/meraki/scan", json={"profile_id": profile_id, "org_ref": org["id"]})
    assert refused.status_code == 400

    # With a key, the collector is called with the resolved organization id.
    import netcontrol.routes.meraki_compliance as routes_module

    async def _fake_collect(_client, org_id, rules, _options, progress, *, recall=None):
        assert org_id == "1" and all(r["type"] == "meraki" for r in rules)
        assert recall is None  # a scan someone starts reads everything live
        progress({"phase": "networks"})
        raw = build_sample_compliance_raw()
        raw["organization"] = {"id": "1", "name": "Acme"}
        return raw

    monkeypatch.setattr(routes_module, "collect_compliance_data", _fake_collect)
    api.put(f"/api/sources/{org['id']}", json={"api_key": "k"})
    started = api.post("/api/compliance/meraki/scan", json={"profile_id": profile_id, "org_ref": org["id"]})
    assert started.status_code == 202, started.text
    job = _wait_for_job(api, started.json()["job_id"])
    assert job["status"] == "completed", job
    assert job["result"]["org_name"] == "Acme"
    rows = api.get("/api/compliance/meraki/results").json()
    assert rows and all(r["target_kind"] == "ssid" for r in rows)


def test_scheduled_loop_runs_due_meraki_assignments(api):
    import asyncio

    import netcontrol.routes.compliance as compliance_module

    org_ref = api.post("/api/sources/sample").json()["org_ref"]
    profile_id = _meraki_profile_id(api, "Meraki Security Appliance Baseline")
    created = api.post("/api/compliance/meraki/assignments", json={"profile_id": profile_id, "org_ref": org_ref})
    assert created.status_code == 201

    # Run the loop body inside the app's event loop (the TestClient portal).
    portal = api._c.portal
    assert portal is not None
    stats = portal.call(lambda: compliance_module._run_compliance_check_once(force=True))
    assert stats["meraki_assignments_run"] == 1
    assert stats["meraki_targets_scanned"] > 0 and stats["meraki_violations"] >= 1
    # Not due again straight away.
    again = portal.call(lambda: compliance_module._run_compliance_check_once(force=True))
    assert again["meraki_assignments_run"] == 0
    listed = api.get("/api/compliance/meraki/assignments").json()
    assert listed[0]["last_scan_status"] == "non-compliant"
    del asyncio


# ── Bulk assign and bulk scan ────────────────────────────────────────────────

_BULK_PROFILES = ("Meraki Switch Security Baseline", "Meraki Dashboard Access Hardening")


def _bulk_assign(api, profile_ids: list[int], org_refs: list[int]):
    return api.post(
        "/api/compliance/meraki/assignments/bulk",
        json={"profile_ids": profile_ids, "org_refs": org_refs, "interval_seconds": 7200},
    )


def _acme_org(api) -> dict:
    """A second Meraki organization with a key (its collection is monkeypatched)."""
    org = api.post("/api/sources", json={"name": "Acme", "org_id": "1"}).json()["org"]
    api.put(f"/api/sources/{org['id']}", json={"api_key": "k"})
    return org


def test_scheduled_loop_collects_an_organization_once_for_all_its_profiles(api, monkeypatch):
    import netcontrol.routes.compliance as compliance_module
    import netcontrol.routes.meraki_compliance as routes_module

    org = _acme_org(api)
    _bulk_assign(api, [_meraki_profile_id(api, name) for name in _BULK_PROFILES], [org["id"]])
    calls: list[int] = []

    async def _fake_collect(_client, org_id, rules, _options, _progress, **_kwargs):
        calls.append(len(rules))
        raw = build_sample_compliance_raw()
        raw["organization"] = {"id": org_id, "name": "Acme"}
        return raw

    monkeypatch.setattr(routes_module, "collect_compliance_data", _fake_collect)
    portal = api._c.portal
    assert portal is not None
    stats = portal.call(lambda: compliance_module._run_compliance_check_once(force=True))
    assert stats["meraki_assignments_run"] == 2
    assert len(calls) == 1
    listed = api.get("/api/compliance/meraki/assignments").json()
    assert {a["last_scan_status"] for a in listed} == {"non-compliant"}
    assert len({r["scan_id"] for r in api.get("/api/compliance/meraki/results").json()}) == 2
    assert routes_module._running_scans == {}


def test_scheduled_loop_marks_every_profile_of_a_failed_organization(api, monkeypatch):
    import netcontrol.routes.compliance as compliance_module
    import netcontrol.routes.meraki_compliance as routes_module
    from netcontrol.integrations.meraki.client import MerakiApiError

    org = _acme_org(api)
    _bulk_assign(api, [_meraki_profile_id(api, name) for name in _BULK_PROFILES], [org["id"]])

    async def _failing_collect(*_args, **_kwargs):
        raise MerakiApiError("denied", status_code=401)

    monkeypatch.setattr(routes_module, "collect_compliance_data", _failing_collect)
    portal = api._c.portal
    assert portal is not None
    stats = portal.call(lambda: compliance_module._run_compliance_check_once(force=True))
    assert stats["meraki_assignments_run"] == 0
    listed = api.get("/api/compliance/meraki/assignments").json()
    assert [a["last_scan_status"] for a in listed] == ["failed", "failed"]
    assert all("API key was rejected" in a["last_scan_message"] for a in listed)
    assert routes_module._running_scans == {}


def test_api_bulk_assign_creates_every_pair_once(api):
    org_ref = api.post("/api/sources/sample").json()["org_ref"]
    profile_ids = [_meraki_profile_id(api, name) for name in _BULK_PROFILES]

    created = _bulk_assign(api, profile_ids + profile_ids[:1], [org_ref, org_ref])
    assert created.status_code == 201, created.text
    body = created.json()
    assert body["created_count"] == 2 and body["skipped_count"] == 0
    assert {(c["profile_id"], c["org_ref"]) for c in body["created"]} == {(p, org_ref) for p in profile_ids}
    listed = api.get("/api/compliance/meraki/assignments").json()
    assert len(listed) == 2 and all(a["interval_seconds"] == 7200 for a in listed)

    again = _bulk_assign(api, profile_ids, [org_ref]).json()
    assert again["created_count"] == 0 and again["skipped_count"] == 2
    assert again["created"] == [] and {s["profile_id"] for s in again["skipped"]} == set(profile_ids)


def test_api_bulk_assign_validates_everything_first(api):
    org_ref = api.post("/api/sources/sample").json()["org_ref"]
    meraki = _meraki_profile_id(api, _BULK_PROFILES[0])
    ios = next(p for p in api.get("/api/compliance/profiles").json() if p["name"].startswith("CIS IOS"))

    refused = _bulk_assign(api, [meraki, ios["id"]], [org_ref])
    assert refused.status_code == 400 and ios["name"] in refused.text
    assert _bulk_assign(api, [meraki, 99999], [org_ref]).status_code == 404
    assert _bulk_assign(api, [meraki], [org_ref, 99999]).status_code == 404
    assert api.get("/api/compliance/meraki/assignments").json() == []

    assert _bulk_assign(api, [], [org_ref]).status_code == 422
    assert _bulk_assign(api, [meraki], []).status_code == 422


def test_api_bulk_scan_of_named_and_all_enabled_assignments(api):
    import netcontrol.routes.meraki_compliance as routes_module

    assert api.post("/api/compliance/meraki/scan-bulk", json={}).status_code == 400
    org_ref = api.post("/api/sources/sample").json()["org_ref"]
    profile_ids = [_meraki_profile_id(api, name) for name in _BULK_PROFILES]
    created = _bulk_assign(api, profile_ids, [org_ref]).json()["created"]
    ids = [c["id"] for c in created]
    assert api.post("/api/compliance/meraki/scan-bulk", json={"assignment_ids": [ids[0], 99999]}).status_code == 404

    started = api.post("/api/compliance/meraki/scan-bulk", json={"assignment_ids": ids})
    assert started.status_code == 202, started.text
    assert started.json()["assignments_total"] == 2 and started.json()["skipped"] == []
    job = _wait_for_job(api, started.json()["job_id"])
    assert job["kind"] == "meraki-compliance-bulk-scan"
    assert job["status"] == "completed", job
    assert job["progress"]["assignments_done"] == 2 and job["progress"]["orgs_done"] == 1
    result = job["result"]
    assert result["bulk"] is True and result["assignments_scanned"] == 2 and result["assignments_failed"] == 0
    rows = result["results"]
    assert {r["assignment_id"] for r in rows} == set(ids)
    assert [r["profile_name"] for r in rows] == sorted(_BULK_PROFILES)
    assert len({r["scan_id"] for r in rows}) == 2
    for row in rows:
        stored = api.get(f"/api/compliance/meraki/results?scan_id={row['scan_id']}&limit=500").json()
        assert len(stored) == row["targets"] > 0
        assert all(s["assignment_id"] == row["assignment_id"] for s in stored)
    assert result["targets"] == sum(r["targets"] for r in rows)
    listed = api.get("/api/compliance/meraki/assignments").json()
    assert all(a["last_scan_status"] == "non-compliant" for a in listed)
    assert routes_module._running_scans == {}

    # A disabled assignment is left out of the all-enabled form ...
    api.put(f"/api/compliance/meraki/assignments/{ids[1]}", json={"enabled": False})
    started = api.post("/api/compliance/meraki/scan-bulk", json={})
    assert started.status_code == 202, started.text
    assert started.json()["assignments_total"] == 1
    job = _wait_for_job(api, started.json()["job_id"])
    assert [r["assignment_id"] for r in job["result"]["results"]] == [ids[0]]
    # ... but scanned when named.
    started = api.post("/api/compliance/meraki/scan-bulk", json={"assignment_ids": [ids[1]]})
    assert started.status_code == 202, started.text
    job = _wait_for_job(api, started.json()["job_id"])
    assert job["status"] == "completed" and job["result"]["results"][0]["assignment_id"] == ids[1]
    assert routes_module._running_scans == {}

    # Every assignment disabled: nothing to scan.
    api.put(f"/api/compliance/meraki/assignments/{ids[0]}", json={"enabled": False})
    assert api.post("/api/compliance/meraki/scan-bulk", json={}).status_code == 400


def test_api_bulk_scan_refuses_an_organization_already_scanning(api):
    import netcontrol.routes.meraki_compliance as routes_module

    org_ref = api.post("/api/sources/sample").json()["org_ref"]
    profile_id = _meraki_profile_id(api, _BULK_PROFILES[0])
    assignment_id = _bulk_assign(api, [profile_id], [org_ref]).json()["created"][0]["id"]
    routes_module._running_scans[org_ref] = "other-job"
    try:
        busy = api.post("/api/compliance/meraki/scan-bulk", json={"assignment_ids": [assignment_id]})
    finally:
        routes_module._running_scans.pop(org_ref, None)
    assert busy.status_code == 409 and "already running" in busy.text


def test_api_bulk_scan_collects_each_organization_once(api, monkeypatch):
    import netcontrol.routes.meraki_compliance as routes_module
    from netcontrol.integrations.meraki.compliance import meraki_rules

    org = _acme_org(api)
    profile_ids = [_meraki_profile_id(api, name) for name in _BULK_PROFILES]
    _bulk_assign(api, profile_ids, [org["id"]])
    calls: list[set[str]] = []

    async def _fake_collect(_client, org_id, rules, _options, progress, **_kwargs):
        calls.append({r["check"] for r in rules})
        progress({"phase": "networks", "calls_done": 3, "calls_total": 7})
        raw = build_sample_compliance_raw()
        raw["organization"] = {"id": org_id, "name": "Acme"}
        return raw

    monkeypatch.setattr(routes_module, "collect_compliance_data", _fake_collect)
    started = api.post("/api/compliance/meraki/scan-bulk", json={})
    assert started.status_code == 202, started.text
    job = _wait_for_job(api, started.json()["job_id"])
    assert job["status"] == "completed", job
    assert len(calls) == 1
    # The API calls of the collection show in the job's progress.
    assert job["progress"]["calls_done"] == 3 and job["progress"]["calls_total"] == 7
    # The one collection covers the checks of both profiles.
    profiles = {p["id"]: p for p in api.get("/api/compliance/profiles").json()}
    wanted = {r["check"] for pid in profile_ids for r in meraki_rules(routes_module._profile_rules(profiles[pid]))}
    assert calls[0] == wanted
    assert len({r["scan_id"] for r in job["result"]["results"]}) == 2


def test_api_bulk_scan_failure_of_one_organization_spares_the_others(api, monkeypatch):
    import netcontrol.routes.meraki_compliance as routes_module
    from netcontrol.integrations.meraki.client import MerakiApiError

    sample_ref = api.post("/api/sources/sample").json()["org_ref"]
    acme = _acme_org(api)
    profile_ids = [_meraki_profile_id(api, name) for name in _BULK_PROFILES]
    _bulk_assign(api, profile_ids, [sample_ref, acme["id"]])

    async def _failing_collect(*_args, **_kwargs):
        raise MerakiApiError("denied", status_code=401)

    monkeypatch.setattr(routes_module, "collect_compliance_data", _failing_collect)
    started = api.post("/api/compliance/meraki/scan-bulk", json={})
    assert started.status_code == 202, started.text
    job = _wait_for_job(api, started.json()["job_id"])
    assert job["status"] == "partial", job
    result = job["result"]
    assert result["assignments_total"] == 4 and result["assignments_failed"] == 2 and result["orgs_total"] == 2
    failed = [r for r in result["results"] if r["status"] == "failed"]
    assert {r["org_ref"] for r in failed} == {acme["id"]} and all(r["scan_id"] is None for r in failed)
    assert all("API key was rejected" in r["message"] for r in failed)
    ok = [r for r in result["results"] if r["org_ref"] == sample_ref]
    assert len(ok) == 2 and all(r["scan_id"] and r["status"] == "non-compliant" for r in ok)
    listed = api.get("/api/compliance/meraki/assignments").json()
    assert {a["last_scan_status"] for a in listed if a["org_ref"] == acme["id"]} == {"failed"}
    assert routes_module._running_scans == {}


# ── Reuse of a topology collection's payloads ────────────────────────────────

_REUSE_RULES = [
    "switch_rstp_enabled",  # stp: reusable
    "switch_port_bpdu_guard",  # switch ports by switch: reusable
    "mx_l3_firewall_logging",  # l3 firewall: reusable
    "mx_port_forwarding_restricted",  # port forwarding: reusable, 404 here
    "mx_one_to_one_nat_restricted",  # 1:1 NAT: reusable, 403 here (never kept)
    "ssid_requires_auth",  # SSID list: reusable
    "switch_dhcp_server_policy",  # not reusable
]


def _reuse_handler(seen: list[str]):
    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path.split("/api/v1/", 1)[1]
        seen.append(path)
        routes = {
            "organizations/1": {"id": "1", "name": "Acme"},
            "organizations/1/networks": [
                {"id": "N1", "name": "Site A", "productTypes": ["switch", "appliance"]},
                {"id": "N2", "name": "Site B", "productTypes": ["wireless"]},
            ],
            "organizations/1/devices": [
                {"serial": "S1", "name": "sw1", "model": "MS120", "networkId": "N1", "productType": "switch"},
                {"serial": "M1", "name": "mx1", "model": "MX68", "networkId": "N1", "productType": "appliance"},
                {"serial": "A1", "name": "ap1", "model": "MR46", "networkId": "N2", "productType": "wireless"},
            ],
            "organizations/1/switch/ports/bySwitch": [
                {
                    "serial": "S1",
                    "ports": [
                        {"portId": "1", "enabled": True, "type": "access", "stpGuard": "disabled", "vlan": 10},
                        {"portId": "2", "enabled": True, "type": "access", "stpGuard": "bpdu guard", "vlan": 10},
                    ],
                }
            ],
            "networks/N1/switch/stp": {"rstpEnabled": False},
            "networks/N1/switch/dhcpServerPolicy": {"defaultPolicy": "allow"},
            "networks/N1/appliance/firewall/l3FirewallRules": {
                "rules": [{"comment": "Default rule", "policy": "allow", "destCidr": "Any", "syslogEnabled": False}]
            },
            "networks/N2/wireless/ssids": [
                {"number": 0, "name": "Lobby", "enabled": True, "authMode": "open"},
                {"number": 1, "name": "Unused", "enabled": False, "authMode": "open"},
            ],
        }
        if path in routes:
            return httpx.Response(200, json=routes[path])
        if path == "networks/N1/appliance/firewall/oneToOneNatRules":
            return httpx.Response(403, json={"errors": ["forbidden"]})
        return httpx.Response(404, json={"errors": ["not found"]})

    return handler


_TOPOLOGY_OPTIONS = {"include_uplink_metrics": False, "include_vpn_stats": False, "include_clients": False}


@pytest.mark.asyncio
async def test_compliance_reuses_what_a_topology_collection_read(monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(payload_cache, "_clock", lambda: now[0])
    rules = [rule_template(check) for check in _REUSE_RULES]

    topology_seen: list[str] = []
    async with _client(_reuse_handler(topology_seen)) as client:
        topology = await collect_organization(
            client, "1", _TOPOLOGY_OPTIONS, remember=partial(payload_cache.remember, 7)
        )
    # The kept payload is not the object the topology build goes on to use.
    kept = payload_cache.recall(7, "networks/N1/switch/stp", 3600)[1]
    assert kept == topology["networks_detail"]["N1"]["stp"] and kept is not topology["networks_detail"]["N1"]["stp"]
    assert "networks/N1/appliance/firewall/portForwardingRules" in topology_seen

    live_seen: list[str] = []
    async with _client(_reuse_handler(live_seen)) as client:
        live = await collect_compliance_data(client, "1", rules)

    now[0] += 840
    seen: list[str] = []
    progress: list[dict] = []
    async with _client(_reuse_handler(seen)) as client:
        raw = await collect_compliance_data(
            client,
            "1",
            rules,
            progress=progress.append,
            recall=partial(payload_cache.recall, 7, max_age_seconds=3600),
        )

    reusable = {
        "organizations/1/switch/ports/bySwitch",
        "networks/N1/switch/stp",
        "networks/N1/appliance/firewall/l3FirewallRules",
        "networks/N1/appliance/firewall/portForwardingRules",  # the remembered 404
        "networks/N2/wireless/ssids",
    }
    assert reusable <= set(live_seen)
    assert not reusable & set(seen)
    # The inventory, a path that is not reusable and a reusable one that
    # failed for the topology collection are read live.
    assert sorted(seen) == sorted(
        [
            "organizations/1",
            "organizations/1/networks",
            "organizations/1/devices",
            "networks/N1/switch/dhcpServerPolicy",
            "networks/N1/appliance/firewall/oneToOneNatRules",
        ]
    )
    assert evaluate_profile(rules, raw) == evaluate_profile(rules, live)
    assert raw["reused"] == {"payloads": 5, "oldest_seconds": 840}
    assert "reused" not in live
    # A reused payload is no API call: the progress counts the live calls only.
    assert progress[-1]["calls_done"] == progress[-1]["calls_total"] == len(seen)
    assert payload_cache.recall(7, "networks/N1/appliance/firewall/portForwardingRules", 3600)[:2] == (True, None)
    assert payload_cache.recall(7, "networks/N1/appliance/firewall/oneToOneNatRules", 3600)[0] is False


def test_payload_cache_keeps_reusable_paths_within_their_age(monkeypatch):
    now = [0.0]
    monkeypatch.setattr(payload_cache, "_clock", lambda: now[0])
    assert payload_cache.is_reusable("networks/N1/wireless/ssids")
    assert not payload_cache.is_reusable("networks/N1/wireless/ssids/0/firewall/l3FirewallRules")
    assert not payload_cache.is_reusable("organizations/1/devices")
    assert not payload_cache.is_reusable("devices/S1/switch/ports/statuses")
    assert not payload_cache.is_reusable("organizations/1/switch/ports/statuses/bySwitch")

    payload_cache.remember(1, "organizations/1/devices", [{"serial": "S1"}])
    assert payload_cache.recall(1, "organizations/1/devices", 600) == (False, None, 0.0)

    payload_cache.remember(1, "networks/N1/switch/stp", {"rstpEnabled": True})
    now[0] = 599
    assert payload_cache.recall(1, "networks/N1/switch/stp", 600) == (True, {"rstpEnabled": True}, 599)
    now[0] = 601
    assert payload_cache.recall(1, "networks/N1/switch/stp", 600)[0] is False
    assert payload_cache.recall(2, "networks/N1/switch/stp", 600)[0] is False
    # Never past the retention limit, whatever the reader asks; a write purges.
    now[0] = payload_cache.RETENTION_SECONDS + 1
    assert payload_cache.recall(1, "networks/N1/switch/stp", 10 * payload_cache.RETENTION_SECONDS)[0] is False
    payload_cache.remember(2, "networks/N2/switch/stp", None)
    assert 1 not in payload_cache._entries
    payload_cache.forget(2)
    assert payload_cache._entries == {}


def test_only_scheduled_scans_reuse_payloads(api, monkeypatch):
    import netcontrol.routes.compliance as compliance_module
    import netcontrol.routes.meraki_compliance as routes_module

    org = _acme_org(api)
    created = _bulk_assign(api, [_meraki_profile_id(api, _BULK_PROFILES[0])], [org["id"]]).json()["created"]
    windows: list[int] = []

    async def _fake_raw(_org, _rules, *, progress=None, reuse_seconds=0):
        windows.append(reuse_seconds)
        raw = build_sample_compliance_raw()
        raw["organization"] = {"id": "1", "name": "Acme"}
        return raw

    monkeypatch.setattr(routes_module, "collect_meraki_compliance_raw", _fake_raw)
    portal = api._c.portal
    assert portal is not None
    stats = portal.call(lambda: compliance_module._run_compliance_check_once(force=True))
    assert stats["meraki_assignments_run"] == 1
    assert windows == [routes_module._SCHEDULED_REUSE_SECONDS] == [3600]

    profile_id = created[0]["profile_id"]
    started = api.post("/api/compliance/meraki/scan", json={"profile_id": profile_id, "org_ref": org["id"]})
    assert _wait_for_job(api, started.json()["job_id"])["status"] == "completed"
    started = api.post(f"/api/compliance/meraki/assignments/{created[0]['id']}/scan-now")
    assert _wait_for_job(api, started.json()["job_id"])["status"] == "completed"
    started = api.post("/api/compliance/meraki/scan-bulk", json={})
    assert _wait_for_job(api, started.json()["job_id"])["status"] == "completed"
    assert windows == [3600, 0, 0, 0]


def test_scan_message_names_the_reused_payloads(api):
    import netcontrol.routes.meraki_compliance as routes_module
    import routes.database as db
    from netcontrol.integrations.meraki.compliance import meraki_rules

    org_ref = api.post("/api/sources/sample").json()["org_ref"]
    profile_id = _meraki_profile_id(api, _BULK_PROFILES[0])
    portal = api._c.portal
    assert portal is not None
    org = portal.call(db.get_meraki_org, org_ref)
    profile = portal.call(db.get_compliance_profile, profile_id)
    rules = meraki_rules(routes_module._profile_rules(profile))

    live_raw = build_sample_compliance_raw()
    live = portal.call(lambda: routes_module.store_meraki_compliance_scan(org, profile, rules, live_raw))
    raw = build_sample_compliance_raw()
    raw["reused"] = {"payloads": 12, "oldest_seconds": 805}
    reused = portal.call(lambda: routes_module.store_meraki_compliance_scan(org, profile, rules, raw))

    assert live["reused_payloads"] == 0 and "reused" not in live["message"]
    assert live["message"].startswith(f"{live['targets']} targets, ")
    assert reused["reused_payloads"] == 12
    assert reused["message"] == live["message"] + ", 12 payloads reused from a collection up to 14 min old"


def test_topology_build_keeps_payloads_only_for_an_organization_with_compliance(api):
    import netcontrol.routes.meraki_topology as topology_module

    org = _acme_org(api)
    portal = api._c.portal
    assert portal is not None
    assert portal.call(topology_module._compliance_payload_sink, org["id"]) is None

    created = _bulk_assign(api, [_meraki_profile_id(api, _BULK_PROFILES[0])], [org["id"]]).json()["created"]
    sink = portal.call(topology_module._compliance_payload_sink, org["id"])
    assert sink is not None
    sink("networks/N1/switch/stp", {"rstpEnabled": True})
    assert payload_cache.recall(org["id"], "networks/N1/switch/stp", 60)[:2] == (True, {"rstpEnabled": True})

    api.put(f"/api/compliance/meraki/assignments/{created[0]['id']}", json={"enabled": False})
    assert portal.call(topology_module._compliance_payload_sink, org["id"]) is None

    # Deleting the organization entry drops what was kept for it.
    assert api.delete(f"/api/sources/{org['id']}").status_code == 200
    assert payload_cache.recall(org["id"], "networks/N1/switch/stp", 60)[0] is False


# ── Export ───────────────────────────────────────────────────────────────────


def _sheets(payload: bytes) -> dict[str, list[list[str]]]:
    """Each tab of an exported workbook by title, as rows of cell texts."""
    import io
    import re
    import zipfile
    from xml.etree import ElementTree

    ns = {"m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
    with zipfile.ZipFile(io.BytesIO(payload)) as archive:
        workbook = ElementTree.fromstring(archive.read("xl/workbook.xml"))
        titles = [s.get("name") or "" for s in workbook.iter(f"{{{ns['m']}}}sheet")]
        out: dict[str, list[list[str]]] = {}
        for number, title in enumerate(titles, start=1):
            sheet = ElementTree.fromstring(archive.read(f"xl/worksheets/sheet{number}.xml"))
            rows = []
            for row in sheet.iter(f"{{{ns['m']}}}row"):
                cells: dict[int, str] = {}
                for cell in row:
                    column = re.match(r"[A-Z]+", cell.get("r") or "A")
                    index = 0
                    for letter in column.group(0) if column else "A":
                        index = index * 26 + ord(letter) - 64
                    cells[index - 1] = "".join(t.text or "" for t in cell.iter() if t.tag.endswith(("}t", "}v")))
                rows.append([cells.get(i, "") for i in range(max(cells, default=-1) + 1)])
            out[title] = rows
    return out


def test_report_counts_topics_targets_and_the_remediation_plan(sample_results):
    from netcontrol.integrations.meraki.compliance_report import (
        FINDING_COLUMNS,
        RESULT_PASS,
        build_report,
        topic_label,
    )

    results = [{**r, "org_ref": 1, "org_name": "Org A", "profile_name": "All checks"} for r in sample_results]
    report = build_report(results, generated_at="2026-01-01 00:00:00")
    summary = dict((row[0], row[1]) for row in report.summary)
    findings = [f for r in sample_results for f in r["findings"]]
    failed = [f for f in findings if f["passed"] is False and not f["unreadable"]]
    assert summary["Checks evaluated"] == len(findings)
    assert summary["Checks failed"] == len(failed)
    assert summary["Targets scanned (target x profile)"] == len(sample_results)
    assert summary["Targets non-compliant"] == sum(1 for r in sample_results if r["status"] == "non-compliant")
    assert summary["Configuration changes needed (check x target)"] == len(failed)

    # The topics in catalog order, each with its own tab of the findings to fix only.
    assert [row[0] for row in report.topics] == list(report.findings)
    assert list(report.findings)[0] == topic_label("switching")
    assert sum(row[3] for row in report.topics) == len(failed)
    result_column = FINDING_COLUMNS.index("Result")
    assert all(row[result_column] != RESULT_PASS for rows in report.findings.values() for row in rows)
    assert sum(len(rows) for rows in report.findings.values()) == len(failed)

    # The plan lists each failing check once, the most widespread first.
    plan_checks = [row[-1] for row in report.plan]
    assert sorted(plan_checks) == sorted({f["check"] for f in failed})
    counts = [row[3] for row in report.plan]
    assert counts == sorted(counts, reverse=True)
    assert all(row[2] for row in report.plan)  # the requirement of each check

    with_passed = build_report(results, generated_at="x", include_passed=True)
    assert sum(len(rows) for rows in with_passed.findings.values()) == len(findings)

    wireless = build_report(results, generated_at="x", category="wireless")
    assert list(wireless.findings) == [topic_label("wireless")]
    wireless_rows = wireless.findings[topic_label("wireless")]
    assert wireless_rows and all(CHECKS[row[-2]].category == "wireless" for row in wireless_rows)
    assert all(row[result_column] != RESULT_PASS for row in wireless_rows)
    assert {row[3] for row in wireless.targets} == {"SSID"}


def test_api_export_of_the_demo_organization(api):
    org_ref = api.post("/api/sources/sample").json()["org_ref"]
    profile_id = _meraki_profile_id(api, "Meraki Switch Security Baseline")
    started = api.post("/api/compliance/meraki/scan", json={"profile_id": profile_id, "org_ref": org_ref})
    job = _wait_for_job(api, started.json()["job_id"])
    assert job["status"] == "completed", job

    resp = api.get(f"/api/compliance/meraki/export?org_ref={org_ref}")
    assert resp.status_code == 200, resp.text
    assert resp.headers["content-type"].startswith("application/vnd.openxmlformats")
    assert 'filename="meraki-compliance-' in resp.headers["content-disposition"]
    assert resp.headers["content-disposition"].endswith('.xlsx"')
    sheets = _sheets(resp.content)
    assert list(sheets)[:4] == ["Summary", "By topic", "By target", "Remediation plan"]
    assert "Switching (MS)" in sheets
    summary = {row[0]: row[1] for row in sheets["Summary"][1:]}
    assert summary["Targets scanned (target x profile)"] == str(job["result"]["targets"])
    assert int(summary["Checks failed"]) > 0
    switching = sheets["Switching (MS)"]
    assert switching[0][:3] == ["Organization", "Network", "Target"]
    weak = [row for row in switching[1:] if row[2] == "Branch-Boston-SW1"]
    assert weak and all(row[9] == "Fail" for row in weak) and any(row[11] for row in weak)

    csv_resp = api.get(f"/api/compliance/meraki/export?format=csv&org_ref={org_ref}")
    assert csv_resp.status_code == 200 and csv_resp.headers["content-type"].startswith("text/csv")
    lines = csv_resp.text.splitlines()
    assert lines[0].startswith("Topic,Organization,Network,Target")
    assert any(line.startswith("Switching (MS),") for line in lines[1:])

    assert api.get("/api/compliance/meraki/export?category=nope").status_code == 400
    assert api.get("/api/compliance/meraki/export?format=pdf").status_code == 422
    empty = _sheets(api.get("/api/compliance/meraki/export?org_ref=999").content)
    assert list(empty) == ["Summary", "By topic", "By target", "Remediation plan"]
