"""A support file for a device no definition fits: a limited SNMP walk with
the private values replaced by invented ones, in the layout of a test walk
(``tests/device_walks``), so it can be tried against a new definition.

Nothing here stores or sends anything. The caller shows the text and the
administrator saves it from the browser.

Replaced: addresses (IPv4, IPv6, MAC, also as table indexes when the address
is known), names (the device's own, inventory names, anything shaped like a
domain name), serial numbers (the entity table's, the inventory's, and long
upper-case tokens of letters and digits), contacts and locations, and SNMP
community strings and user names. One original always gets the same invented
value, so rows that refer to each other still do."""

from __future__ import annotations

import ipaddress
import json
import re
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

from netcontrol import custom_oids, device_recognition
from netcontrol.routes import snmp

MAX_ROWS = 4000
MAX_BYTES = 256 * 1024
MAX_VALUE = 255
MAX_LITERALS = 400
FILE_NAME = "plexus-support-walk.json"

SYSTEM = "1.3.6.1.2.1.1"
# (subtree, most rows): entity inventory, storage and processors, sensors.
SUBTREES = (
    ("1.3.6.1.2.1.47.1.1.1", 1200),
    ("1.3.6.1.2.1.25.2", 300),
    ("1.3.6.1.2.1.25.3", 300),
    ("1.3.6.1.2.1.99.1.1", 400),
)
ENTERPRISE_ROWS = 3000
_ENTERPRISE = re.compile(r"^(1\.3\.6\.1\.4\.1\.\d+)(?:\.|$)")
_CHECKPOINT_TUNNEL_ENTRY = "1.3.6.1.4.1.2620.500.9002.1."
# RUCKUS-CTRL-MIB access point tables (SmartZone): a row's index is the AP's
# MAC address as a string, its length (6) and then its six octets, with a
# radio or WLAN index after it in the tables below the AP table.
_RUCKUS_AP_TABLES = "1.3.6.1.4.1.25053.1.8.1.1.1.2."
_RUCKUS_COLUMN_ARCS = _RUCKUS_AP_TABLES.count(".") + 3  # table, entry, column
# PowerNet-MIB memSensorsStatusTable and memInputsStatusTable (APC modular
# environmental manager): a row's index is the module number and then the
# sensor or input number.
_APC_TWO_PART_TABLES = ("1.3.6.1.4.1.318.1.1.10.4.2.3.1.", "1.3.6.1.4.1.318.1.1.10.4.3.2.1.")

# Columns whose whole value is one kind of private text.
_FIELDS = {
    "1.3.6.1.2.1.1.4": "contact",
    "1.3.6.1.2.1.1.5": "name",
    "1.3.6.1.2.1.1.6": "location",
    "1.3.6.1.2.1.47.1.1.1.1.11": "serial",
    "1.3.6.1.2.1.47.1.1.1.1.14": "name",
    "1.3.6.1.2.1.47.1.1.1.1.15": "serial",
    "1.3.6.1.4.1.2620.1.6.16.3": "serial",  # svnApplianceSerialNumber
    "1.3.6.1.4.1.8741.2.1.1.2": "serial",  # snwlSysSerialNumber
    "1.3.6.1.4.1.8741.1.3.2.1.1.1.14": "name",  # sonicSAStatUserName (VPN policy)
    # Wireless controllers and access points: the names, serial numbers and
    # locations of the access points, and the network names a radio serves.
    "1.3.6.1.4.1.25053.1.4.1.1.1.15.13": "serial",  # ruckusSZSystemStatsSerialNumber
    "1.3.6.1.4.1.25053.1.8.1.1.1.2.1.1.5": "location",  # ruckusCtrlApZoneName
    "1.3.6.1.4.1.25053.1.8.1.1.1.2.1.1.28": "name",  # ruckusCtrlApName
    "1.3.6.1.4.1.25053.1.8.1.1.1.2.1.1.29": "location",  # ruckusCtrlApDescription
    "1.3.6.1.4.1.25053.1.8.1.1.1.2.1.1.32": "serial",  # ruckusCtrlApSerialNumber
    "1.3.6.1.4.1.25053.1.8.1.1.1.2.1.1.34": "location",  # ruckusCtrlApLocation
    "1.3.6.1.4.1.4329.15.3.2.1.3": "serial",  # sysSerialNo (Extreme controller)
    "1.3.6.1.4.1.4329.15.3.5.1.2.1.2": "name",  # apName
    "1.3.6.1.4.1.4329.15.3.5.1.2.1.3": "location",  # apDesc
    "1.3.6.1.4.1.4329.15.3.5.1.2.1.4": "serial",  # apSerialNumber
    "1.3.6.1.4.1.4329.15.3.5.1.2.1.29": "name",  # apHostname
    "1.3.6.1.4.1.4329.15.3.5.1.2.1.30": "location",  # apLocation
    "1.3.6.1.4.1.41112.1.6.1.2.1.6": "name",  # unifiVapEssId (a network name)
    # APC environmental monitors (PowerNet-MIB): the unit's and its modules'
    # serial numbers, and the names and places people give modules, sensors
    # and contact inputs (a room, a rack, a customer).
    "1.3.6.1.4.1.318.1.1.10.3.1.1": "name",  # emsIdentEMSName
    "1.3.6.1.4.1.318.1.1.10.3.1.6": "serial",  # emsIdentSerialNumber
    "1.3.6.1.4.1.318.1.1.10.4.1.2.1.2": "name",  # memModulesStatusModuleName
    "1.3.6.1.4.1.318.1.1.10.4.1.2.1.3": "location",  # memModulesStatusModuleLocation
    "1.3.6.1.4.1.318.1.1.10.4.1.2.1.5": "serial",  # memModulesStatusSerialNumber
    "1.3.6.1.4.1.318.1.1.10.4.2.3.1.3": "name",  # memSensorsStatusSensorName
    "1.3.6.1.4.1.318.1.1.10.4.2.3.1.4": "location",  # memSensorsStatusSensorLocation
    "1.3.6.1.4.1.318.1.1.10.4.3.2.1.3": "name",  # memInputsStatusInputName
    "1.3.6.1.4.1.318.1.1.10.4.3.2.1.4": "location",  # memInputsStatusInputLocation
    # ATEN-IPMI-MIB (Supermicro BMC): its user table answers the user names
    # and the passwords; they are replaced as a community string is.
    "1.3.6.1.4.1.21317.1.9.1.2": "community",  # username
    "1.3.6.1.4.1.21317.1.9.1.3": "community",  # password
    "1.3.6.1.4.1.21317.1.22.4": "community",  # smtpUsername
    "1.3.6.1.4.1.21317.1.5.6": "name",  # hostName
    "1.3.6.1.4.1.21317.1.21.6": "name",  # hostname
    "1.3.6.1.4.1.21317.1.6.1": "serial",  # serialNumber (motherboard)
    "1.3.6.1.4.1.21317.1.6.3.1.6": "serial",  # dimmSerialNo
    "1.3.6.1.4.1.21317.1.7.1.1.3": "serial",  # serial (RAID controller)
    "1.3.6.1.4.1.21317.1.7.2.1.10": "serial",  # sn (disk)
    "1.3.6.1.4.1.21317.1.14.2.1.13": "serial",  # psuSerialNumber
    "1.3.6.1.4.1.21317.1.16.1.3": "serial",  # chassisSerialNumber
    "1.3.6.1.4.1.21317.1.16.2.4": "serial",  # boardSerialNumber
    "1.3.6.1.4.1.21317.1.16.3.6": "serial",  # productSerialNumber
    "1.3.6.1.4.1.21317.1.19.2.1.10": "serial",  # serialNum (NVMe drive)
    "1.3.6.1.4.1.21317.1.16.3.7": "serial",  # productAssetTag
    "1.3.6.1.4.1.21317.1.21.4": "serial",  # ipv6DUID (holds a hardware address)
    # A server may be named by one word, which no pattern below finds.
    "1.3.6.1.4.1.21317.1.20.1.8": "name",  # nicFqdn
    "1.3.6.1.4.1.21317.1.17.3": "name",  # primaryNTPServer
    "1.3.6.1.4.1.21317.1.17.4": "name",  # secondaryNTPServer
    "1.3.6.1.4.1.21317.1.22.2": "name",  # smtpServer
    "1.3.6.1.4.1.21317.1.22.5": "contact",  # smtpSenderEmail
    "1.3.6.1.4.1.21317.1.11.1.3": "contact",  # destinationAddress (alert receiver)
    # A storage system's pools, datasets and volumes are named after people
    # and projects (TRUENAS-MIB; the df table of NetApp's custom MIB).
    "1.3.6.1.4.1.50536.1.1.1.1.2": "name",  # zpoolName
    "1.3.6.1.4.1.50536.1.2.1.1.2": "name",  # zvolDescr
    "1.3.6.1.4.1.50536.1.6.1.1.2": "name",  # datasetDescr
    "1.3.6.1.4.1.789.1.5.4.1.2": "name",  # dfFileSys
}
# What each kind of invented value is counted as for the administrator.
_LABELS = {
    "ipv4": "addresses",
    "ipv6": "addresses",
    "mac": "addresses",
    "name": "names",
    "serial": "serial numbers",
    "contact": "contacts and locations",
    "location": "contacts and locations",
    "community": "community strings",
}
_POOLS = ("192.0.2", "198.51.100", "203.0.113")
_INVENT = {
    "ipv4": lambda n: f"{_POOLS[(n - 1) // 254 % 3]}.{(n - 1) % 254 + 1}",
    "ipv6": lambda n: f"2001:db8::{n:x}",
    "mac": lambda n: f"00:00:5e:00:53:{n % 256:02x}",
    "name": lambda n: f"device-{n}.example.com",
    "serial": lambda n: f"EXAMPLE{n:04d}",
    "contact": lambda n: f"contact-{n}@example.com",
    "location": lambda n: f"Example location {n}",
    "community": lambda n: f"example-community-{n}",
}
_PATTERNS = (
    r"(?P<email>(?<![A-Za-z0-9._%+-])[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,})",
    r"(?P<mac>(?<![0-9A-Fa-f:.-])(?:(?:[0-9A-Fa-f]{2}[:-]){5}[0-9A-Fa-f]{2}|(?:[0-9A-Fa-f]{4}\.){2}[0-9A-Fa-f]{4})"
    r"(?![0-9A-Fa-f:.-]))",
    r"(?P<ipv6>(?<![\w:.])(?:[0-9A-Fa-f]{0,4}:){2,7}[0-9A-Fa-f]{0,4}(?![\w:.]))",
    r"(?P<ipv4>(?<![\d.])(?:\d{1,3}\.){3}\d{1,3}(?:/\d{1,2})?(?![\d.]))",
    r"(?P<fqdn>(?<![\w.-])(?:[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?\.)+[A-Za-z]{2,}(?![\w-]))",
    r"(?P<serial>(?<![A-Za-z0-9-])(?=[A-Z0-9]*[A-Z])(?=[A-Z0-9]*[0-9])[A-Z0-9]{8,}(?![A-Za-z0-9-]))",
)


@dataclass(frozen=True)
class Known:
    """Private values Plexus already holds: the device's and the inventory's
    names, serial numbers and addresses, and SNMP communities and user names."""

    names: tuple[str, ...] = ()
    serials: tuple[str, ...] = ()
    addresses: tuple[str, ...] = ()
    secrets: tuple[str, ...] = ()


class _Invented:
    """One invented value per original, per kind: ``{kind: {key: (original, invented)}}``."""

    def __init__(self) -> None:
        self.seen: dict[str, dict[str, tuple[str, str]]] = {kind: {} for kind in _INVENT}
        self.used: dict[str, set[str]] = {kind: set() for kind in _INVENT}

    def get(self, kind: str, original: str, *, found: bool = True) -> str:
        """``found`` is False for a value Plexus knows but has not met in the walk."""
        table = self.seen[kind]
        key = original.lower()
        if key not in table:
            table[key] = (original, _INVENT[kind](len(table) + 1))
        if found:
            self.used[kind].add(key)
        return table[key][1]

    def counts(self) -> dict[str, int]:
        """Distinct values replaced in the walk's answers, by what they are."""
        totals: dict[str, int] = {}
        for kind, keys in self.used.items():
            if keys:
                totals[_LABELS[kind]] = totals.get(_LABELS[kind], 0) + len(keys)
        return totals


def _plain(value: Any) -> int | str | bytes | None:
    """An SNMP answer as a whole number, text, or bytes that are not text.
    None for no answer (a pysnmp sentinel)."""
    if isinstance(value, bool | int):
        return int(value)
    if isinstance(value, str):
        return value if snmp._snmp_str(value) or not value.strip() else None
    if not isinstance(value, bytes) and str(value).strip() and not snmp._snmp_str(value):
        return None
    if type(value).__name__ == "IpAddress":
        return str(value.prettyPrint())
    if isinstance(value, bytes) or hasattr(value, "asOctets"):
        raw = value if isinstance(value, bytes) else bytes(value.asOctets())
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            return raw
        return text if all(c.isprintable() or c in "\r\n\t" for c in text) else raw
    try:
        return int(value)
    except Exception:
        text = str(value.prettyPrint() if hasattr(value, "prettyPrint") else value)
        return text if snmp._snmp_str(text) or not text.strip() else None


def _first_label(name: str) -> str:
    label = name.partition(".")[0]
    return label if label != name and len(label) >= 4 and not label.isdigit() else ""


def _address(text: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    try:
        return ipaddress.ip_address(text)
    except ValueError:
        return None


def _field(oid: str) -> str | None:
    """The kind of private text the whole value of an instance is, by its
    column: the instance less its last arc, or, in the Ruckus access point
    tables, less its whole index; in the APC sensor and input tables, less
    the module and the sensor or input number."""
    column = oid.rpartition(".")[0]
    kind = _FIELDS.get(column)
    if kind is None and oid.startswith(_RUCKUS_AP_TABLES):
        kind = _FIELDS.get(".".join(oid.split(".")[:_RUCKUS_COLUMN_ARCS]))
    if kind is None and oid.startswith(_APC_TWO_PART_TABLES):
        kind = _FIELDS.get(column.rpartition(".")[0])
    return kind


def _ruckus_ap_mac(oid: str) -> str:
    """The AP MAC address (12 hex digits) in the index of a Ruckus access
    point table instance; "" for any other instance."""
    if not oid.startswith(_RUCKUS_AP_TABLES):
        return ""
    index = oid.split(".")[_RUCKUS_COLUMN_ARCS:]
    if len(index) < 7 or index[0] != "6" or not all(arc.isdigit() and int(arc) < 256 for arc in index[1:7]):
        return ""
    return bytes(int(arc) for arc in index[1:7]).hex()


class _Sanitiser:
    def __init__(self, known: Known) -> None:
        self.invented = _Invented()
        self.literals: dict[str, str] = {}
        for kind, words in (("community", known.secrets), ("serial", known.serials), ("name", known.names)):
            for word in words:
                self.learn(kind, word)
                if kind == "name":
                    self.learn(kind, _first_label(word.strip()))
        for text in known.addresses:
            address = _address(text)
            if address is not None and not (address.is_unspecified or address.is_loopback):
                self.invented.get(f"ipv{address.version}", str(address), found=False)
        self.pattern: re.Pattern[str] | None = None

    def learn(self, kind: str, word: str) -> None:
        word = word.strip()
        # A reference to a stored secret is not the secret.
        if len(word) >= 3 and "{{" not in word and len(self.literals) < MAX_LITERALS:
            self.literals.setdefault(word.lower(), kind)

    def compile(self) -> None:
        words = sorted(self.literals, key=len, reverse=True)
        known = (
            [rf"(?P<known>(?i:(?<![A-Za-z0-9])(?:{'|'.join(map(re.escape, words))})(?![A-Za-z0-9])))"] if words else []
        )
        self.pattern = re.compile("|".join((*known, *_PATTERNS)))

    def _swap(self, match: re.Match[str]) -> str:
        kind, text = match.lastgroup or "", match.group()
        get = self.invented.get
        if kind == "known":
            return get(self.literals[text.lower()], text)
        if kind == "email":
            return get("contact", text)
        if kind == "mac":
            return get("mac", re.sub(r"[^0-9a-f]", "", text.lower()))
        if kind in ("ipv4", "ipv6"):
            host, slash, prefix = text.partition("/")
            address = _address(host)
            # Not an address after all, or one that names no host (a mask,
            # the unspecified or the loopback address).
            if address is None or address.is_unspecified or address.is_loopback or host.startswith("255."):
                return text
            return get(kind, str(address)) + slash + prefix
        return get("name" if kind == "fqdn" else "serial", text)

    def text(self, oid: str, value: str) -> str:
        assert self.pattern is not None
        kind = _field(oid)
        value = value[:MAX_VALUE]
        stripped = value.strip()
        if kind and stripped and (kind != "serial" or snmp.real_serial(stripped)):
            return self.invented.get(kind, stripped)
        return self.pattern.sub(self._swap, value)[:MAX_VALUE]

    def binary(self, raw: bytes) -> str:
        if len(raw) == 6:
            return self.invented.get("mac", raw.hex())
        if len(raw) in (4, 16):
            address = ipaddress.ip_address(raw)
            if not address.is_unspecified:
                return self.invented.get(f"ipv{address.version}", str(address))
        return "0x" + "00" * min(len(raw), 32)

    def index_swaps(self) -> tuple[dict[str, str], dict[str, str], list[tuple[str, str]]]:
        """Private values as the arcs of a table index: IPv4 (four arcs),
        MAC (six) and text (its characters, with or without their count)."""
        seen = self.invented.seen
        four = {original: new for original, new in seen["ipv4"].values()}
        six = {
            ".".join(str(b) for b in bytes.fromhex(original)): ".".join(str(int(p, 16)) for p in new.split(":"))
            for original, new in seen["mac"].values()
            if len(original) == 12
        }
        texts: list[tuple[str, str]] = []
        for kind in ("name", "serial", "contact", "location", "community"):
            for original, new in seen[kind].values():
                old_arcs, new_arcs = (".".join(str(ord(c)) for c in word) for word in (original, new))
                texts.append((f".{len(original)}.{old_arcs}.", f".{len(new)}.{new_arcs}."))
                texts.append((f".{old_arcs}.", f".{new_arcs}."))
        return four, six, texts


def _index(oid: str, four: dict[str, str], six: dict[str, str], texts: list[tuple[str, str]]) -> str:
    arcs = oid.split(".")
    # Start at the peer, so an overlapping inventory address cannot consume
    # part of the column and the first arcs of the peer before it is masked.
    position = _CHECKPOINT_TUNNEL_ENTRY.count(".") + 1 if oid.startswith(_CHECKPOINT_TUNNEL_ENTRY) else 7
    out = arcs[:position]  # never the object's own number
    while position < len(arcs):
        for width, table in ((6, six), (4, four)):
            new = table.get(".".join(arcs[position : position + width]))
            if new is not None:
                out.extend(new.split("."))
                position += width
                break
        else:
            out.append(arcs[position])
            position += 1
    text = ".".join(out) + "."
    for old, new in texts:
        if old in text:
            text = text.replace(old, new)
    return text[:-1]


def sanitise(rows: dict[str, Any], known: Known | None = None) -> tuple[dict[str, int | str], dict[str, int]]:
    """``rows`` (instance OID to raw answer) with every private value
    replaced, and how many distinct values of each kind were replaced."""
    plain: dict[str, int | str | bytes] = {}
    for oid, value in rows.items():
        oid = str(oid)
        converted = _plain(value)
        if converted is not None and custom_oids.OID_RE.fullmatch(oid):
            plain[oid] = converted
    cleaner = _Sanitiser(known or Known())
    for oid, value in plain.items():
        # CHECKPOINT-MIB tunnelEntry: the four arcs after the column are
        # the peer even if its address column is hidden. sk185047 and
        # sk130633 show an extra .0 after them; leave that suffix intact.
        if oid.startswith(_CHECKPOINT_TUNNEL_ENTRY):
            index = oid.removeprefix(_CHECKPOINT_TUNNEL_ENTRY).split(".", 5)
            peer = _address(".".join(index[1:5]))
            if peer is not None and peer.version == 4:
                cleaner.invented.get("ipv4", str(peer))
        # RUCKUS-CTRL-MIB: the AP's MAC address is in the index of every
        # row, also when the walk holds no column that answers it.
        if mac := _ruckus_ap_mac(oid):
            cleaner.invented.get("mac", mac)
        kind = _field(oid)
        if kind and isinstance(value, str) and (kind != "serial" or snmp.real_serial(value)):
            cleaner.learn(kind, value)
            if kind == "name":
                cleaner.learn(kind, _first_label(value.strip()))
    cleaner.compile()
    walk: dict[str, int | str] = {}
    for oid, value in plain.items():
        if isinstance(value, bytes):
            walk[oid] = cleaner.binary(value)
        elif isinstance(value, str) and oid != device_recognition.SYS_OBJECT_ID_OID:
            walk[oid] = cleaner.text(oid, value)
        else:
            walk[oid] = value
    swaps = cleaner.index_swaps()
    return {_index(oid, *swaps): value for oid, value in walk.items()}, cleaner.invented.counts()


def render(walk: dict[str, int | str]) -> tuple[str, int, bool]:
    """The file's text, its row count, and whether rows were left out to keep
    it within ``MAX_ROWS`` and ``MAX_BYTES``."""
    ordered = sorted(walk.items(), key=lambda item: snmp.oid_sort_key(item[0]))
    keep = min(len(ordered), MAX_ROWS)
    while True:
        text = json.dumps({"walk": dict(ordered[:keep]), "identity": {}, "expected": {}}, indent=2, ensure_ascii=True)
        if len(text) <= MAX_BYTES or not keep:  # ASCII: one byte per character
            return text, keep, keep < len(ordered)
        keep = keep * 9 // 10


async def collect(table: custom_oids.WalkTable) -> tuple[dict[str, Any], bool]:
    """The limited walk: the system group, the entity, storage, processor and
    sensor tables, and the subtree of the maker the device names. Raw answers,
    and whether every subtree was read to its end."""
    rows, complete = await table(SYSTEM, 100)
    if not rows:
        raise ConnectionError("No SNMP response")
    rows = dict(list(rows.items())[:100])
    maker = _ENTERPRISE.match(snmp._snmp_str(rows.get(device_recognition.SYS_OBJECT_ID_OID, "")))
    for oid, cap in (*SUBTREES, *(((maker.group(1), ENTERPRISE_ROWS),) if maker else ())):
        room = min(cap, MAX_ROWS - len(rows))
        if room <= 0:
            return rows, False
        found, whole = await table(oid, room)
        complete = complete and whole and len(found) <= room
        rows.update(list(found.items())[:room])
    return rows, complete


def known_values(host: dict, hosts: Iterable[dict], configs: Iterable[Any]) -> Known:
    """``host`` is the device, ``hosts`` the inventory, ``configs`` SNMP
    settings of any shape (communities and SNMPv3 names are found by key)."""
    names = [str(host.get("hostname") or "")]
    addresses = [str(host.get("ip_address") or "")]
    for other in hosts:
        name = str(other.get("hostname") or "")
        # A plain word as a name would also be a word of the device's own text.
        if len(name) >= 4 and not name.isalpha():
            names.append(name)
        addresses.append(str(other.get("ip_address") or ""))
    secrets: list[str] = []

    def gather(node: Any) -> None:
        if isinstance(node, dict):
            for key, value in node.items():
                if key in ("community", "username", "auth_password", "priv_password") and isinstance(value, str):
                    secrets.append(value)
                else:
                    gather(value)
        elif isinstance(node, list | tuple):
            for item in node:
                gather(item)

    gather(list(configs))
    return Known(
        names=tuple(n for n in names if n),
        serials=tuple(s for s in (snmp.real_serial(host.get("serial_number")),) if s),
        addresses=tuple(a for a in addresses if a),
        # The two defaults every agent ships with are no one's secret, and
        # are words a device also uses for other things.
        secrets=tuple(s for s in secrets if s and s.strip().lower() not in ("public", "private")),
    )


def build(rows: dict[str, Any], known: Known, complete: bool = True) -> dict:
    walk, replaced = sanitise(rows, known)
    content, count, cut = render(walk)
    return {
        "file_name": FILE_NAME,
        "content": content,
        "rows": count,
        "incomplete": cut or not complete,
        "replaced": replaced,
    }
