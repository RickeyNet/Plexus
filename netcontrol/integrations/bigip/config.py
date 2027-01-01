"""Stable, searchable BIG-IP settings from the collector's allow-listed objects."""

from __future__ import annotations

from netcontrol.integrations.bigip import collector as c

HEADER = "# F5 BIG-IP configuration (read only)"
INCOMPLETE = "The BIG-IP configuration read was incomplete. Check the source account's access and collect again."

# No statistics, health, certificate contents, device keys or software details.
CONFIG_READS = (
    *(r for r in c.READS if r.shape),
    *c.NETWORK_READS,
    *(r for r in c.CERTIFICATE_READS if r.key != "ssl_certificates"),
)
_MEMBER_SETTINGS = tuple(f for f in c.MEMBER_FIELDS if f not in ("state", "session", "ephemeral"))


class IncompleteConfig(ValueError):
    """A partial read must not look like a set of deleted objects."""


def _value(value: object) -> str:
    if not isinstance(value, (str, int, float)):
        raise IncompleteConfig(INCOMPLETE)
    # Keep one setting per line without joining a secret keyword to a word
    # or escape sequence on the preceding line.
    return str(value).replace("\\", "\\\\").replace("\r", "\\r ").replace("\n", "\\n ")


def _objects(rows: object) -> list[tuple[str, dict]]:
    if not isinstance(rows, list):
        raise IncompleteConfig(INCOMPLETE)
    named: dict[str, dict] = {}
    for row in rows:
        if not isinstance(row, dict) or not (row.get("fullPath") or row.get("name")):
            raise IncompleteConfig(INCOMPLETE)
        path = _value(row.get("fullPath") or row["name"])
        if path in named:
            raise IncompleteConfig(INCOMPLETE)
        named[path] = row
    return sorted(named.items())


def _settings(prefix: str, row: dict, fields: tuple[str, ...]) -> list[str]:
    lines = [prefix]
    indent = "    " if prefix.startswith("  ") else "  "
    for key in fields:
        if key in ("name", "partition", "fullPath") or row.get(key) is None:
            continue
        value = row[key]
        if isinstance(value, list):
            values = [_value(v) for v in value]
            # Rule execution and failover preference depend on order.
            if key not in ("rules", "haOrder"):
                values.sort()
            lines.extend(f"{indent}{key}: {v}" for v in values)
        else:
            lines.append(f"{indent}{key}: {_value(value)}")
    return lines


def config_text(raw: dict) -> str:
    """One object per stanza. Keep configured disables but not monitor transitions."""
    lines = [HEADER]
    network = raw.get("network") or {}
    profiles = raw.get("certificates") or {}
    for section, key, fields in (
        (raw, "devices", ("hostname", "managementIp", "configsyncIp", "mirrorIp", "timeZone")),
        (raw, "device_groups", c.DEVICE_GROUP_FIELDS),
        (raw, "traffic_groups", c.TRAFFIC_GROUP_FIELDS),
        (raw, "virtual_servers", c.VIRTUAL_FIELDS),
        (raw, "pools", c.POOL_FIELDS),
        (network, "self_ips", c.SELF_IP_FIELDS),
        (network, "routes", c.ROUTE_FIELDS),
        (network, "snat_pools", c.SNAT_POOL_FIELDS),
        (profiles, "client_ssl_profiles", c.SSL_PROFILE_FIELDS),
        (profiles, "server_ssl_profiles", c.SSL_PROFILE_FIELDS),
    ):
        for path, row in _objects(section.get(key)):
            lines.extend(_settings(f"{key} {path}", row, fields))
            if key == "device_groups":
                lines.extend(f"  device {name}" for name, _ in _objects(row.get("devices")))
            elif key == "virtual_servers":
                if not row.get("destination"):
                    raise IncompleteConfig(INCOMPLETE)
                translation = row.get("sourceAddressTranslation")
                if translation:
                    lines.extend(_settings("  sourceAddressTranslation", translation, c.SOURCE_TRANSLATION_FIELDS))
                for name, profile in _objects(row.get("profiles")):
                    lines.extend(_settings(f"  profile {name}", profile, c.PROFILE_FIELDS))
            elif key == "pools":
                for name, member in _objects(row.get("members")):
                    if c.is_true(member.get("ephemeral")):
                        continue
                    lines.extend(_settings(f"  member {name}", member, _MEMBER_SETTINGS))
                    for prop in ("state", "session"):
                        if str(member.get(prop)).startswith("user-"):
                            lines.append(f"    {prop}: {_value(member[prop])}")
                    if member.get("fqdn"):
                        lines.append(f"    fqdn: {_value(member['fqdn']['name'])}")
            elif key == "client_ssl_profiles":
                for name, chain in _objects(row.get("certKeyChain", [])):
                    lines.extend(_settings(f"  certKeyChain {name}", chain, c.CERT_KEY_CHAIN_FIELDS))
    return "\n".join(lines) + "\n"
