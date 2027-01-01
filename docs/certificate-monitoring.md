# Certificate Monitoring

Plexus keeps an inventory of the TLS certificates your devices use and
alerts before they expire. It has four sources, shown in one list under
**Monitoring > Devices > Certificates** (`/monitoring/devices/certificates`;
the old `/monitoring/certificates` still opens it) and on each device
page's Hardware tab, under **Certificates**:

- **Checked certificates.** On a schedule, Plexus makes a TLS handshake to
  the management address of every inventory host on a list of ports (443 by
  default) and reads the certificate the device presents.
- **Manual entries.** Certificates no check reaches, such as a RADIUS
  server's EAP certificate, a VPN CA, or an appliance without HTTPS: a name,
  an expiry date, where it lives and notes.
- **OPNsense certificates.** The certificates and CAs an OPNsense firewall
  reports through its API (see
  [OPNsense certificates](opnsense-topology.md#certificates)). They are
  listed read only; their alerts come from the OPNsense tracker.
- **BIG-IP certificates.** Certificates and chains assigned through the SSL
  profiles of [virtual servers](f5-big-ip.md#virtual-server-certificates).
  The read-only rows name the virtual servers that use each file.

## Where it is and what you need

| What | Where | Who |
|------|-------|-----|
| The list, the detail of a certificate | Monitoring > Devices > Certificates, a device page's Hardware tab | `monitoring` |
| Check now, manual entries (add, edit, delete) | Same places | `monitoring.write` |
| Ports, schedule, thresholds, findings that alert, per group and per device overrides | Settings > Monitoring > Certificates | admin |

A user limited to some inventory groups sees only the certificates of the
hosts they may see. A manual entry without a host is visible to
unrestricted users only.

## How a host is checked

Every **Every (hours)** (24 by default), each inventory host is checked once.
A new host gets its first check at a random time within the first interval,
and each next check is one interval later give or take 10 %, so the checks
of a large inventory spread out over the day. At most **Hosts at once**
(8 by default) are checked together; the checks run while monitoring is
enabled and **Check certificates on a schedule** is on. With several Plexus
processes, each host is checked by one of them.

For each port of the host:

1. A TLS handshake is made to the host's address, with the system trust
   store. Nothing is sent after the handshake: no HTTP request, no
   credential. When the host name is a DNS name (it has a dot), it is sent
   as the server name (SNI).
2. When the certificate does not verify against the trust store (most
   devices use a self-signed one), a second handshake reads it without
   verification.
3. The certificate and the chain the device sent are parsed and stored:
   subject, issuer, alternative names, serial, signature algorithm, key
   type and size, validity, SHA-256 fingerprint, and whether it is trusted,
   self-signed and issued for the host's address or name.

A port that refuses the connection, does not answer within **Timeout (s)**
or does not speak TLS has **no certificate**. That is never an alert. A port
that served a certificate before and now serves none keeps its last
certificate, marked **No longer served**, and its alerts are resolved; it
is removed 30 days after it was last seen.

### Which hosts and ports

The ports are the **Ports** of the settings, plus the extra ports of the
host's inventory group and of the host (Settings > Monitoring >
Certificates > Groups and devices), at most 32 per host. A group or a host
can be **Opted out**; a host's own setting wins over its group's, so one
device of an opted-out group can still be **Checked**.

A host is not contacted when:

- it has no address;
- its address awaits an admin's confirmation (an address written by someone
  who is not an admin; see [Administration](administration.md)), as for the
  other collection that goes to a device unattended;
- it or its group is opted out;
- the outbound address check refuses the address.

The address check is the one of the probes and integrations (cloud metadata
addresses, link-local, multicast, reserved and unspecified addresses are
refused; `APP_SSRF_ALLOW` is honoured), except that private and loopback
addresses stay allowed, as for the monitoring poll of the same host. Only
inventory host addresses and the configured ports are contacted: nobody
can make Plexus open a TLS connection to an address of their choosing.
When a host is skipped or a port leaves its list, the certificates read on
it before are removed and their alerts resolved.

## Alerts

Alerts are raised by the server into the monitoring alerts (the Alerts tab,
the notification channels), on the certificate's inventory host, with
alert type `certificate`:

| Metric | Severity | Raised | Resolved |
|--------|----------|--------|----------|
| `cert_expiry` | warning | the certificate ends within **Warning (days left)** (30) | a renewed certificate is read, or the port no longer serves it |
| `cert_expiry` | critical | within **Critical (days left)** (7), and once expired | as above |
| `cert_weak` | info | an RSA (or DSA) key under 2048 bits, or an SHA-1 or MD5 signature, while **Alert on weak keys and signatures** is on | the certificate is replaced by a strong one, or the setting is turned off |
| `cert_changed` | info | the certificate on a port was replaced (old and new fingerprint), only with **Alert when a certificate is replaced** on (off by default) | an event: acknowledge it |

One expiry alert per tier: a certificate that gets closer to its end raises
the critical alert and resolves the warning, as for the OPNsense
certificates. An alert suppression of the host (or its group) for the
metric holds the alert until it ends. A manual entry without a host has no
monitoring alert row: its alert goes to the notification channels once per
tier. Manual entries are evaluated every hour.

### One alert per certificate

- **Synthetic probes.** A checked certificate gets no expiry alert of its own
  when an enabled https or TLS probe with certificate alerts (its
  `cert_warn_days` above 0) already watches it: the probe's inventory host
  is this host, or its target is the host's address or host name, and its
  port is the same (443 for an https URL without a port). The probe raises
  `probe_cert_expiry`; the list says **Alerted by probe '<name>'**. Weak and
  replaced certificate alerts are still raised (a probe does not raise them).
- **OPNsense.** A checked certificate gets no expiry alert when the host is
  an OPNsense firewall whose tracked certificates include one with the same
  end (to the second) and the same common name: the OPNsense tracker alerts
  on it.

## The list

Certificates are sorted by days left, expired first. The filters are
**Expiring** (within the warning window, not yet expired), **Expired**,
**Self-signed** and **Weak**; the search matches the host, port, name,
common name, issuer and location; both live in the URL (`?filter=`, `?q=`).
A row names its device (a link to the device page) and, under the days
left, why it is flagged. A click on a row opens its detail, at its own URL
(`?cert=<key>`, such as `?cert=scan:12`, on the list or the device page):
why it is flagged (the expiry against today, a certificate no longer
served, not trusted, a name that does not match, weak findings, and who
alerts on its expiry when another source does), its device page, its
alerts (the Alerts list kept to this certificate's expiry, weak key and
replaced alerts by its key, `?subject_kind=certificate&subject_ref=<key>`,
not a search for its name), every field, the chain the device sent, the certificates it
replaced (the last 10) and, for a checked one, the host's last and next
check. Back closes it.

**Check now** under Certificates on a device page's Hardware tab checks that device at once
(the same rules: an opted-out host or one whose address awaits
confirmation is not contacted) and moves its next check one interval on.

## Settings

Settings > Monitoring > Certificates (admin):

| Setting | Default | Range |
|---------|---------|-------|
| Check certificates on a schedule | on | |
| Ports | 443 | at most 16 |
| Every (hours) | 24 | 1 to 168 |
| Hosts at once | 8 | 1 to 32 |
| Timeout (s) | 5 | 1 to 30, per handshake |
| Warning (days left) | 30 | 1 to 365 |
| Critical (days left) | 7 | 0 to 364, below Warning |
| Alert on weak keys and signatures | on | |
| Alert when a certificate is replaced | off | |

## Retention

The certificates themselves are current state: one row per checked port
and one per manual entry. A certificate no longer served is removed 30 days
after it was last seen. The replacements of a certificate are kept, at most
10 per certificate, for the SLA retention (`sla_retention_days`, 400 days by
default). See [Data Retention](../DATA_RETENTION.md).

## Limits

- Only the management address of each host is checked, from the Plexus
  server. A certificate served on another address (a VPN gateway's outside
  interface) or with a server name the inventory does not hold needs a
  manual entry or an https probe.
- VPN PKI certificates (IKE), RADIUS server (EAP) certificates and other
  certificates not served on a TLS port are not read; use manual entries.
- A device that only speaks a TLS version or cipher the server's OpenSSL
  refuses (TLS 1.0, export ciphers) has no certificate read.
- Trust is checked against the Plexus server's system trust store; a
  certificate of an internal CA counts as not trusted unless that CA is in
  the store.
- OPNsense and BIG-IP use fixed expiry thresholds (30 and 7 days). Their
  alerts are evaluated when the source is collected.

## API

| Method | Endpoint | |
|--------|----------|---|
| GET | `/api/monitoring/certificates?host_id=` | The list |
| GET | `/api/monitoring/certificates/{id}` | One certificate with its chain, replacements and schedule |
| POST | `/api/monitoring/certificates/hosts/{host_id}/check` | Check now (`monitoring.write`) |
| POST | `/api/monitoring/certificates` | Add a manual entry (`monitoring.write`) |
| PUT / DELETE | `/api/monitoring/certificates/{id}` | Change a manual entry / delete an entry (`monitoring.write`) |
| GET / PUT | `/api/admin/monitoring/certificates/settings` | Settings (admin) |
| GET | `/api/admin/monitoring/certificates/overrides` | Group and device overrides (admin) |
| PUT | `/api/admin/monitoring/certificates/overrides/{host or group}/{id}` | Set one; `enabled` null and no ports removes it (admin) |

See [API Reference](api-reference.md#certificate-inventory) for the fields.
