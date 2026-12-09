"""The reach of a range a site holds (netcontrol.ipam_reach): what the
platform reports, and the reach rules that fill it in where it says
nothing. DB-free: runs with ``--noconftest``."""

from __future__ import annotations

from netcontrol import ipam_reach as reach

SITE_A = reach.topology_owner_key({"org_ref": 1, "site_id": "N_a"})
SITE_B = reach.topology_owner_key({"org_ref": 1, "site_id": "N_b"})

TEMPLATE = "198.51.100.0/24"  # the template's ranges, held at every site
DATA = "198.51.100.64/26"  # one of them
VOICE = "198.51.100.128/26"
TRANSLATED = "203.0.113.64/26"  # a VPN NAT subnet


def test_owner_keys():
    assert SITE_A == "topology:1:N_a"
    assert reach.cloud_owner_key("aws", "vpc-0abc") == "cloud:aws:vpc-0abc"


def test_derive_reach():
    assert reach.derive_reach(None) == reach.REACH_UNKNOWN
    assert reach.derive_reach(None, TRANSLATED) == reach.REACH_UNKNOWN
    assert reach.derive_reach(False) == reach.REACH_LOCAL
    assert reach.derive_reach(False, TRANSLATED) == reach.REACH_LOCAL
    assert reach.derive_reach(True) == reach.REACH_ROUTED
    assert reach.derive_reach(True, TRANSLATED) == reach.REACH_NAT


def test_match_rule_prefers_the_site_then_the_most_specific_subnet():
    rules = [
        {"id": 1, "subnet": TEMPLATE, "site_key": "", "reach": "local"},
        {"id": 2, "subnet": DATA, "site_key": "", "reach": "local"},
        {"id": 3, "subnet": TEMPLATE, "site_key": SITE_A, "reach": "routed"},
    ]
    # A rule naming the site wins over a more specific one for every site.
    assert reach.match_rule(rules, DATA, SITE_A)["id"] == 3
    assert reach.match_rule(rules, DATA, SITE_B)["id"] == 2
    assert reach.match_rule(rules, VOICE, SITE_B)["id"] == 1
    # A rule holds the same range or a larger one, never a smaller one.
    assert reach.match_rule(rules, "198.51.100.0/23", SITE_B) is None
    assert reach.match_rule(rules, "192.0.2.0/26", SITE_B) is None
    assert reach.match_rule(rules, "2001:db8::/64", SITE_B) is None
    assert reach.match_rule(rules, "not a cidr", SITE_B) is None


def test_match_rule_skips_rules_with_a_bad_subnet():
    rules = [{"id": 1, "subnet": "bad", "site_key": "", "reach": "local"}]
    assert reach.match_rule(rules, DATA, SITE_A) is None


def test_resolve_reach_platform_wins():
    rules = [{"id": 7, "subnet": TEMPLATE, "site_key": "", "reach": "local"}]
    assert reach.resolve_reach(DATA, SITE_A, True, rules=rules) == {
        "reach": "routed",
        "reach_source": "discovered",
        "nat_subnet": "",
        "rule_id": 7,
        "rule_disagrees": True,
    }
    local = reach.resolve_reach(DATA, SITE_A, False, rules=rules)
    assert local["reach"] == "local" and local["rule_disagrees"] is False


def test_resolve_reach_nat_agrees_with_a_local_rule():
    rules = [{"id": 7, "subnet": TEMPLATE, "site_key": "", "reach": "local"}]
    nat = reach.resolve_reach(DATA, SITE_A, True, TRANSLATED, rules)
    assert nat["reach"] == "nat"
    assert nat["nat_subnet"] == TRANSLATED
    assert nat["rule_disagrees"] is False


def test_resolve_reach_rule_fills_in_unknown():
    rules = [
        {"id": 1, "subnet": TEMPLATE, "site_key": "", "reach": "local"},
        {"id": 2, "subnet": DATA, "site_key": SITE_A, "reach": "routed"},
    ]
    assert reach.resolve_reach(DATA, SITE_A, None, rules=rules) == {
        "reach": "routed",
        "reach_source": "rule",
        "nat_subnet": "",
        "rule_id": 2,
        "rule_disagrees": False,
    }
    assert reach.resolve_reach(DATA, SITE_B, None, rules=rules)["reach"] == "local"


def test_resolve_reach_unknown_without_a_rule():
    assert reach.resolve_reach(DATA, SITE_A, None) == {
        "reach": "unknown",
        "reach_source": "",
        "nat_subnet": "",
        "rule_id": None,
        "rule_disagrees": False,
    }


def test_resolve_reach_ignores_a_rule_with_an_unknown_reach():
    rules = [{"id": 1, "subnet": TEMPLATE, "site_key": "", "reach": "nat"}]
    assert reach.resolve_reach(DATA, SITE_A, None, rules=rules)["reach"] == "unknown"
    assert reach.resolve_reach(DATA, SITE_A, True, rules=rules)["rule_disagrees"] is False


def test_reach_counts_list_every_reach():
    assert reach.reach_counts([]) == {"routed": 0, "local": 0, "nat": 0, "unknown": 0}
    assert reach.reach_counts(["local", "local", "routed", "nat", "bogus"]) == {
        "routed": 1,
        "local": 2,
        "nat": 1,
        "unknown": 1,
    }
    assert reach.is_local_reach("local") and reach.is_local_reach("nat")
    assert not reach.is_local_reach("routed") and not reach.is_local_reach("unknown")


def test_group_kind_first_match_wins():
    assert reach.group_kind(["routed", "routed", "local"]) == reach.OVERLAP_VPN_CONFLICT
    assert reach.group_kind(["routed", "local", "local", "unknown"]) == reach.OVERLAP_SHADOWED
    assert reach.group_kind(["routed", "nat"]) == reach.OVERLAP_SHADOWED
    assert reach.group_kind(["routed", "unknown"]) == reach.OVERLAP_UNKNOWN
    assert reach.group_kind(["local", "unknown"]) == reach.OVERLAP_UNKNOWN
    # A site template's ranges, local everywhere (a VPN NAT range too).
    assert reach.group_kind(["local"] * 40) == reach.OVERLAP_SHARED_LOCAL
    assert reach.group_kind(["local", "nat", "nat"]) == reach.OVERLAP_SHARED_LOCAL


def test_pair_kind_drops_two_local_sides():
    assert reach.pair_kind("routed", "routed") == reach.OVERLAP_VPN_CONFLICT
    assert reach.pair_kind("routed", "local") == reach.OVERLAP_SHADOWED
    assert reach.pair_kind("nat", "routed") == reach.OVERLAP_SHADOWED
    assert reach.pair_kind("unknown", "routed") == reach.OVERLAP_UNKNOWN
    assert reach.pair_kind("local", "unknown") == reach.OVERLAP_UNKNOWN
    assert reach.pair_kind("local", "nat") is None
    assert reach.pair_kind("local", "local") is None


def test_overlap_rank_puts_the_most_serious_first():
    kinds = ["shared_local", "overlap", "vpn_conflict", "shadowed", "other"]
    assert sorted(kinds, key=reach.overlap_rank) == ["vpn_conflict", "shadowed", "overlap", "shared_local", "other"]


def test_reach_split_text_names_the_reaches_counted():
    assert reach.reach_split_text({"routed": 2, "local": 38, "nat": 0, "unknown": 0}) == "local at 38, routed at 2"
    assert reach.reach_split_text({"nat": 2, "unknown": 1}, " · ") == "VPN NAT at 2 · unknown at 1"
    assert reach.reach_split_text({}) == ""
