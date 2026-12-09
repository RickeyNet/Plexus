"""
Migration 0182: IPAM reach rules.

Adds ``ipam_reach_rules``: whether a range is ``routed`` (advertised into
the site-to-site VPN, other sites reach it) or ``local`` (it stays at the
site), for the sources that do not report it themselves (firewall ranges,
VPN pools, sites whose VPN settings were not collected). A rule names a
subnet in canonical CIDR form (it covers every range inside it), the owner
key of one site (``site_key``, ``netcontrol.ipam_reach.topology_owner_key``)
or ``''`` for every site, the site's name when the rule was saved
(``site_label``), a ``note``, who created and last changed it and when (UTC
``YYYY-MM-DD HH:MM:SS`` text). One rule per subnet and site. Matching:
``netcontrol.ipam_reach``; storage: ``routes.db.ipam_reach``. Idempotent.
"""

from __future__ import annotations

VERSION = 182
DESCRIPTION = "IPAM reach rules: a range routed or local, for every site or one site"


async def up(db) -> None:
    await db.execute(
        """CREATE TABLE IF NOT EXISTS ipam_reach_rules (
            id              SERIAL PRIMARY KEY,
            subnet          TEXT    NOT NULL,
            site_key        TEXT    NOT NULL DEFAULT '',
            site_label      TEXT    NOT NULL DEFAULT '',
            reach           TEXT    NOT NULL,
            note            TEXT    NOT NULL DEFAULT '',
            created_by      TEXT    NOT NULL DEFAULT '',
            updated_by      TEXT    NOT NULL DEFAULT '',
            created_at      TEXT    NOT NULL DEFAULT '',
            updated_at      TEXT    NOT NULL DEFAULT '',
            UNIQUE (subnet, site_key)
        )"""
    )
    await db.commit()
