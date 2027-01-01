# Cisco ACI

Connect one APIC address per fabric to collect controllers, leaf and spine
switches, fabric links and external connections. To explore an invented
fabric without a login, choose **Topology > Sources > Load Sample > Cisco
ACI**. **Reload Sample** refreshes the same source. Samples are never
collected on a schedule.

## Account and permissions

Use a dedicated local APIC account. For broad visibility, assign the
`admin` role with **read-only** privileges in security domain `all`.
Plexus needs no write privileges. A narrower account must at least see
the fabric nodes (`fabricNode`) and the controller's fabric identity
(`infraCont`). A successful check only confirms the objects APIC shows
that account. Compare the devices with the fabric you expect.

In Plexus, use an administrator account with Topology access to manage
the login and Inventory access to import devices. **Collect Now** and
**Load Sample** require Modify on Topology and unrestricted inventory scope.

## Add and schedule a source

1. Open **Topology > Sources > Add Source > Cisco ACI**. Enter a name,
   the APIC HTTPS address (for example `https://apic.example.com`), the
   username and password. Use only the host and optional port.
2. If APIC uses a private certificate authority, paste its CA certificate
   in PEM format. Plexus always checks the server certificate and stores
   the password encrypted.
3. Choose scheduled collection and an interval in minutes, or use the
   default interval. Turn on the global collection schedule in **Sources**
   for automatic collection.
4. Choose **Add Cisco ACI**. Plexus saves the source, checks access and
   starts the first collection after a successful check. On a saved
   source, **Test Login** checks access without saving a snapshot.
   **Collect Now** refreshes the inventory and map. If a scheduled
   collection is already running, setup follows that collection. Choose
   **Retry** if the first collection fails.

| Message | What to check |
|---|---|
| User name or password refused | Check the local APIC username and re-enter the password. |
| Server certificate not trusted | Check the address against the certificate name, the expiry date and the issuing CA. |
| Account cannot read inventory | Check read permission for the named class and security domain. A denied optional read is a collection warning. |
| Saved fabric could not be confirmed | Check the fabric domain and controller serials. Use a new source for a different fabric. |

## Import, edit and delete

Choose devices and an inventory group at the end of setup or return to
**Import Devices**. Nothing is added until you confirm the import. Only
controllers, leaves and spines with a unique usable fabric IP address are
offered. That address may not be reachable from Plexus. New hosts use
source monitoring. A name or address match alone cannot link an existing
host to a fabric. Repeating an import skips already linked devices.

In **Edit**, leave the password blank to keep it. Changing the address
or CA requires entering the password again. Plexus checks login changes
against the same fabric before saving. A failed check leaves the old
settings in place. Changing access clears the previous account's devices
from Monitoring. Use **Collect Now** to refresh Monitoring and the device
list before importing again. **Delete** removes the login and collection history;
imported inventory hosts remain.

## Limits

No APIC release has been qualified on a live fabric. Device status remains
unknown. The reported builds are inventory details only. See
[vendor monitoring coverage](vendor-monitoring-coverage.md) for the
availability, SLA and software tracking gaps.

## API

Use `provider: "cisco_aci"`, `base_url`, `api_key` (password), and
`options` with `username` and optional `ca_pem`. Scheduling uses
`auto_collect` and `collect_interval_seconds` (zero uses the default).
The login check returns `ok`, `message` and, on failure, a `reason`
such as `password`, `certificate` or `permission`.

```text
POST   /api/sources
POST   /api/sources/{org_ref}/validate
PUT    /api/sources/{org_ref}
POST   /api/sources/{org_ref}/build
GET    /api/sources/builds/{job_id}
GET    /api/sources/{org_ref}/importable-devices
POST   /api/sources/{org_ref}/import-devices
DELETE /api/sources/{org_ref}
POST   /api/sources/sample?provider=cisco_aci
```

See the [API reference](api-reference.md) for import fields.
