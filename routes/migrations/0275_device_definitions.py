"""Keep administrators' definitions outside the directory replaced on upgrade."""

VERSION = 275
DESCRIPTION = "Administrator SNMP device definitions"


async def up(db):
    await db.execute("""
        CREATE TABLE IF NOT EXISTS device_definitions (
            id                INTEGER PRIMARY KEY AUTOINCREMENT,
            def_key           TEXT NOT NULL UNIQUE,
            title             TEXT NOT NULL,
            device_type       TEXT NOT NULL,
            schema            INTEGER NOT NULL,
            revision          INTEGER NOT NULL,
            body              TEXT NOT NULL,
            enabled           INTEGER NOT NULL DEFAULT 0,
            based_on_revision INTEGER,
            created_by        TEXT NOT NULL,
            created_at        TEXT NOT NULL,
            updated_by        TEXT NOT NULL,
            updated_at        TEXT NOT NULL
        )
    """)
    await db.commit()
