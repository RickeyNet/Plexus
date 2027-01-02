"""Keep APIC configuration versions independently of topology map retention."""

VERSION = 291
DESCRIPTION = "Cisco ACI configuration history by source"


async def up(db):
    await db.execute(
        """CREATE TABLE IF NOT EXISTS aci_config_versions (
            id              SERIAL PRIMARY KEY,
            org_ref         INTEGER NOT NULL,
            captured_at     TEXT NOT NULL,
            checked_at      TEXT NOT NULL,
            object_count    INTEGER NOT NULL,
            config_json     TEXT NOT NULL,
            observed_json   TEXT NOT NULL,
            audit_json      TEXT NOT NULL
        )"""
    )
    await db.execute(
        "DO $$ BEGIN "
        "ALTER TABLE aci_config_versions ADD CONSTRAINT fk_aci_config_versions_org_ref_meraki_orgs "
        "FOREIGN KEY (org_ref) REFERENCES meraki_orgs(id) ON DELETE CASCADE; "
        "EXCEPTION WHEN duplicate_object THEN NULL; END $$"
    )
    await db.execute("CREATE INDEX IF NOT EXISTS idx_aci_config_source ON aci_config_versions(org_ref, id)")
    await db.commit()
