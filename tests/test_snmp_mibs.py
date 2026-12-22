"""The MIB reader of custom pollers (netcontrol/snmp_mibs.py): module name,
objects and their OIDs, kinds and named numbers, names across uploaded
modules, and lookups by name and OID. Invented modules only."""

from __future__ import annotations

import pytest
from netcontrol import snmp_mibs

BASE = """
EXAMPLE-BASE-MIB DEFINITIONS ::= BEGIN
IMPORTS MODULE-IDENTITY, OBJECT-TYPE, Integer32, enterprises FROM SNMPv2-SMI
        TruthValue FROM SNMPv2-TC;   -- a comment ::= { enterprises 1 }
exampleBase MODULE-IDENTITY
    LAST-UPDATED "202601010000Z"
    ORGANIZATION "Example"
    DESCRIPTION "An example ::= { nope 9 } -- not a comment"
    ::= { enterprises 64998 }
exObjects OBJECT IDENTIFIER ::= { exampleBase 1 }
FanState ::= TEXTUAL-CONVENTION
    STATUS current
    DESCRIPTION "x"
    SYNTAX INTEGER { ok(1), failed(2) }
exTemp OBJECT-TYPE SYNTAX Integer32 MAX-ACCESS read-only STATUS current DESCRIPTION "t" ::= { exObjects 1 }
exFanTable OBJECT-TYPE SYNTAX SEQUENCE OF ExFanEntry ::= { exObjects 2 }
exFanEntry OBJECT-TYPE SYNTAX ExFanEntry INDEX { exFanIndex } ::= { exFanTable 1 }
ExFanEntry ::= SEQUENCE { exFanIndex Integer32, exFanOid OBJECT IDENTIFIER, exFanState FanState }
exFanIndex OBJECT-TYPE SYNTAX Integer32 ::= { exFanEntry 1 }
exFanOid OBJECT-TYPE SYNTAX OBJECT IDENTIFIER ::= { exFanEntry 2 }
exFanState OBJECT-TYPE SYNTAX FanState ::= { exFanEntry 3 }
exEnabled OBJECT-TYPE SYNTAX TruthValue ::= { exObjects 3 }
exRoot OBJECT IDENTIFIER ::= { iso(1) org(3) dod(6) internet(1) private(4) 99 }
exOrphan OBJECT-TYPE SYNTAX Integer32 ::= { otherModuleNode 4 }
notification1 NOTIFICATION-TYPE OBJECTS { exTemp } STATUS current DESCRIPTION "n" ::= { exObjects 0 1 }
END
"""
CHILD = """
EXAMPLE-CHILD-MIB DEFINITIONS ::= BEGIN
IMPORTS exObjects FROM EXAMPLE-BASE-MIB;
childValue OBJECT-TYPE SYNTAX INTEGER { low(1), high(2) } ::= { exObjects 9 }
END
"""
OIDS = "1.3.6.1.4.1.64998.1"


def test_a_module_is_read():
    parsed = snmp_mibs.parse_mib(BASE)
    assert parsed.module == "EXAMPLE-BASE-MIB"
    assert parsed.unresolved == ["otherModuleNode"]
    objects = {o.name: o for o in parsed.objects}
    assert objects["exampleBase"].oid == "1.3.6.1.4.1.64998"
    assert (objects["exTemp"].oid, objects["exTemp"].kind, objects["exTemp"].syntax) == (
        f"{OIDS}.1",
        "scalar",
        "Integer32",
    )
    assert objects["exFanTable"].kind == "table" and objects["exFanEntry"].kind == "row"
    assert objects["exFanOid"].oid == f"{OIDS}.2.1.2"  # a SEQUENCE member takes no other's value
    assert objects["exFanState"].kind == "column" and objects["exFanState"].enums == {"1": "ok", "2": "failed"}
    assert objects["exEnabled"].enums == {"1": "true", "2": "false"}
    assert objects["exRoot"].oid == "1.3.6.1.4.99"
    assert objects["notification1"].oid == f"{OIDS}.0.1" and objects["notification1"].kind == "notification"
    assert "exOrphan" not in objects

    child = snmp_mibs.parse_mib(CHILD, {o.name: o.oid for o in parsed.objects})
    assert [(o.name, o.oid, o.enums) for o in child.objects] == [("childValue", f"{OIDS}.9", {"1": "low", "2": "high"})]
    with pytest.raises(snmp_mibs.MibError, match="No object"):
        snmp_mibs.parse_mib(CHILD)


@pytest.mark.parametrize("text", ["", "just some text", "X DEFINITIONS ::= BEGIN END"])
def test_not_a_module(text):
    with pytest.raises(snmp_mibs.MibError):
        snmp_mibs.parse_mib(text)


def test_too_large():
    with pytest.raises(snmp_mibs.MibError, match="at most"):
        snmp_mibs.parse_mib("x" * (snmp_mibs.MAX_MIB_BYTES + 1))


def test_names_of_oids():
    rows = [
        {"module": "EXAMPLE-BASE-MIB", "name": "exFanState", "oid": f"{OIDS}.2.1.3", "enums": {"1": "ok"}},
        {"module": "EXAMPLE-BASE-MIB", "name": "exObjects", "oid": OIDS, "enums": {}},
    ]
    cat = snmp_mibs.Catalog(by_name={r["name"]: r for r in rows}, by_oid={r["oid"]: r for r in rows})
    assert snmp_mibs.name_of(f".{OIDS}.2.1.3.7", cat) == "EXAMPLE-BASE-MIB::exFanState.7"
    assert snmp_mibs.name_of(f"{OIDS}.5", cat) == "EXAMPLE-BASE-MIB::exObjects.5"
    assert snmp_mibs.name_of("1.3.6.1.2.1.1.5.0", cat) == ""
    assert snmp_mibs.enums_of(f"{OIDS}.2.1.3.7", cat) == {"1": "ok"}


IF_EXCERPT = """
EXAMPLE-IF-MIB DEFINITIONS ::= BEGIN
IMPORTS OBJECT-TYPE, Integer32, mib-2 FROM SNMPv2-SMI;
InterfaceIndex ::= TEXTUAL-CONVENTION
    DISPLAY-HINT "d"
    STATUS current
    DESCRIPTION "A unique value"
    SYNTAX Integer32 (1..2147483647)
DisplayName ::= TEXTUAL-CONVENTION STATUS current DESCRIPTION "x" SYNTAX OCTET STRING (SIZE (0..255))
Plain ::= INTEGER { on(1), off(2) }
ifTable OBJECT-TYPE SYNTAX SEQUENCE OF IfEntry ::= { interfaces 2 }
ifEntry OBJECT-TYPE SYNTAX IfEntry INDEX { ifIndex } ::= { ifTable 1 }
ifIndex OBJECT-TYPE SYNTAX InterfaceIndex ::= { ifEntry 1 }
ifDescr OBJECT-TYPE SYNTAX DisplayName ::= { ifEntry 2 }
ifAdminStatus OBJECT-TYPE SYNTAX INTEGER { up(1), down(2), testing(3) } ::= { ifEntry 7 }
ifPlain OBJECT-TYPE SYNTAX Plain ::= { ifEntry 99 }
END
"""


def test_a_type_takes_only_the_named_numbers_of_its_own_syntax():
    objects = {o.name: o for o in snmp_mibs.parse_mib(IF_EXCERPT).objects}
    assert objects["ifIndex"].enums == {}
    assert objects["ifDescr"].enums == {}
    assert objects["ifAdminStatus"].enums == {"1": "up", "2": "down", "3": "testing"}
    assert objects["ifPlain"].enums == {"1": "on", "2": "off"}


@pytest.mark.parametrize(
    "unit",
    [
        "A ::= TEXTUAL-CONVENTION\n",
        "IMPORTS x\n",
        "a OBJECT-TYPE SYNTAX INTEGER\n",
        "ab OBJECT IDENTIFIER\n",
        "-- c\n",
        '"x\n',
        "A ::= INTEGER\n",
        "a(1) ",
    ],
)
def test_a_large_hostile_file_is_read_in_linear_time(unit):
    import time

    text = "EXAMPLE-MIB DEFINITIONS ::= BEGIN\n" + unit * (snmp_mibs.MAX_MIB_BYTES // len(unit) // 2)
    started = time.monotonic()
    with pytest.raises(snmp_mibs.MibError):
        snmp_mibs.parse_mib(text)
    assert time.monotonic() - started < 10
