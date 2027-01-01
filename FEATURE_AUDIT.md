# Feature audit

Which Plexus features are usable, tested and set up automatically, and what
is missing. Started 2026-12-21 from a read-only review of the code, tests and
docs; nothing was run against a live network or a live vendor account.

Use it to track the work: tick **Tried** once you have used a feature on a
real install, and update the rating and notes as gaps close.

## How to read it

**Rating**: 5 = complete, well tested, fills itself in; 4 = solid, a few gaps;
3 = works, but thin tests or heavy manual setup; 2 = shaky or all manual;
1 = stub.

**Clicked through** means a browser journey exists in
`.claude/skills/verify-plexus/features/`. No area has a stub backend: the
differences are test depth, browser coverage and how much a user must set up.

Known bugs named here are tracked in `agent-index/known-issues.md`; fixing one
deletes it there too.

## Focus areas

### DKIM, SPF, DMARC, MX tracking: not built

- [ ] Decide whether to build it

Nothing in the repo, its branches or stashes tracks e-mail domain records. The
closest feature is the DNS synthetic probe (`netcontrol/synthetic_probes.py`):
it can check a TXT or MX record against an expected value, but only against an
explicitly set DNS server (the system resolver allows A/AAAA only), and it
does not parse or validate DKIM, SPF or DMARC.

Build option: a domain-record monitor on top of the DNS probe, with SPF,
DKIM selector and DMARC parsing, record-change and expiry alerts.

### Circuits: 3

- [ ] Tried on a real install

Record keeping: providers, provider networks, circuit types, circuit ID,
status, tenant, install and termination dates, commit rate, A/Z terminations
(site or provider network, optional device and interface), optional billing
link (`netcontrol/routes/circuits.py`, `routes/db/circuits.py`).

- Automatic: only the usage of a termination's device port as a share of the
  commit rate (reuses topology poller counters).
- Missing: contract-expiry alert (`termination_date` is only stored),
  circuit-down and usage alerts, cost and SLA fields, CSV import, display on
  the topology map. `TODO.md` has an open item for expiry, cost/SLA and
  topology.
- Tests: `tests/test_circuits.py` (15 tests). No frontend tests, no browser
  journey.
- Possible bug: `PUT /api/circuits/circuits/{id}/terminations/{side}` merges
  the body into the stored termination, so moving it from a site to a provider
  network without sending `site_id: null` keeps both and is refused. The page
  saves through the circuit update, so it is likely unaffected.

To do:
- [ ] Contract-expiry alert
- [ ] Circuit-down and usage alerts
- [ ] CSV import
- [ ] Frontend tests and a browser journey

### Lab / digital twin: 2

- [ ] Decide: cut to a "config sandbox", or build automatic twins

How it works today:
1. Change > Lab / Digital Twin, **New environment**.
2. **Add lab device**: type a host's numeric inventory ID to clone it (no
   picker), or paste a config. Clone copies hostname, IP, type, model and the
   latest config snapshot.
3. Offline: type commands, **Run simulation**. Text edit of the stored config,
   then diff, risk score and compliance check: the same engine as Risk
   analysis, an estimate with no syntax check.
4. Live: needs `containerlab` and Docker on the Plexus server, a container
   image per device, the image on the Settings > Lab Images allowlist (empty
   at install) for non-admins, and a node kind, image and credential ID typed
   by hand.

Problems:
- No automatic setup: one device at a time by typed ID; links are never built
  from the topology Plexus already has (drawn by hand in
  `lab_topology_links`); node kind and image set by hand.
- Live mode cannot run on the standard deployment: `containerlab` is not in
  the Dockerfile, compose file or deploy scripts.
- Live mode boots factory config: the topology YAML (`lab_runtime.py`
  `_build_topology_yaml`, `lab_topology.py`) has no `startup-config`, so the
  cloned config is never loaded.
- A live run overwrites the twin's stored config with the container's, so the
  cloned production config is lost after one run.
- Cisco IOS has no free image (only vrnetlab `vr-csr`, licensed), so most
  networks stay offline only.
- Deleting a twin or environment does not stop its container; promote to
  deployment is API only.
- Tests: 64 pytest tests (containerlab mocked); frontend only
  `LabImagesTab.test.tsx`, no `Lab.test.tsx`; no browser journey.

Automatic twin build (about 500-1,000 lines; useful only where images exist,
Arista, Nokia, FRR):
- [ ] Clone a whole group or site (loop over `clone_host`, with a picker)
- [ ] Build lab links from topology links (mapping real interface names to
      container endpoints is the hard part)
- [ ] Map device type to node kind and image
- [ ] Load the cloned config as `startup-config`
- [ ] Stop a live run from overwriting the cloned config
- [ ] Ship `containerlab` in the deployment, or say live mode needs a
      separate host

### Compliance: 3 for Cisco, 2 or less for other vendors

- [ ] Tried on a real install

Built-in profiles (`routes/builtin_compliance_profiles.py`): 13 in total. 9
are in Cisco IOS syntax (CIS IOS management, control and data plane; switch
port security; AAA; routing protocol authentication; encryption and VPN; SNMP
hardening; device hygiene). 4 are Meraki API profiles (switch, security
appliance, wireless, dashboard access), 40 checks in
`netcontrol/integrations/meraki/compliance.py`. The deeper `config_check`
rules (`netcontrol/compliance_checks.py`) read only IOS, IOS-XE, NX-OS,
IOS-XR, ASA and EOS.

| Vendor | Built-in profile | Scan possible | Auto-fix |
|---|---|---|---|
| Cisco IOS, IOS-XE | Yes | Yes | Yes |
| NX-OS, ASA | Partly | Yes | Yes |
| IOS-XR | Partly | Yes | No |
| Arista EOS | Partly (`config_check` only) | Yes | Yes |
| Aruba AOS-CX | No | Generic rules only | Yes |
| Juniper Junos | No | Generic rules only | No |
| FortiOS | No | Generic rules only | No |
| PAN-OS | No | Generic rules only | No |
| Cisco FTD | No | Generic rules only | No |
| Netgear, APC, Synology | No | Generic rules only | No |
| Meraki | Yes (API) | Yes | No |
| OPNsense | No | Config backed up, no rules | No |
| FMC, Panorama, Cato, Appgate, cloud | No | No | No |

"Generic rules" means `must_contain`, `regex_match` and the like over the
config backup or capture.

Setup is fully manual: **Load Built-in** (also overwrites any profile with a
built-in name), then assign profiles to inventory groups with a credential and
interval in the bulk-assign dialog. Nothing is assigned by vendor or platform
on discovery. `applies_if` works per rule, so a Cisco profile on a Junos group
mostly fails or reads N/A.

To do (rough sizes):
- [ ] All vendors: assign recommended profiles by vendor on discovery, and an
      "apply recommended baseline" action (medium, shared)
- [ ] **Load Built-in** must not overwrite a user-edited profile silently
- [ ] Arista EOS baseline profile (small to medium; parser and remediation exist)
- [ ] Cisco NX-OS baseline profile (small to medium)
- [ ] Cisco ASA baseline profile (small to medium)
- [ ] Aruba AOS-CX baseline profile (small to medium)
- [ ] Juniper Junos: profile, `config_check` parser, remediation with `delete` (1-2 weeks)
- [ ] FortiOS: profile, parser, remediation (1-2 weeks)
- [ ] PAN-OS: profile, parser, remediation (1-2 weeks)
- [ ] OPNsense: XML config rules (medium)
- [ ] Cisco FTD / FMC: API checks like Meraki's (1-2 weeks)
- [ ] Panorama: API checks (1-2 weeks)
- [ ] Cato: API checks (1-2 weeks)
- [ ] Netgear, APC, Synology: small hygiene profile at most (low value)

#### Missing CIS IOS controls

The nine Cisco IOS built-in profiles check the controls listed below as
missing. Each line gives the IOS command the check should look for and the
profile it belongs in. The list was written from knowledge of the CIS Cisco
IOS benchmark, not checked against its text; confirm each control against the
benchmark before building its check. Commands marked "where supported" depend
on platform.

Ticked: the rules added in recent commits.

- [x] `access-class` on every `line vty` (fails when the access list is not defined in the config): Management Plane
- [x] `service-policy input` under `control-plane` (control-plane policing applied): Control Plane

Management Plane:

- [ ] `login block-for <seconds> attempts <n> within <seconds>`: login throttling after failed logins
- [ ] `login on-failure log` and `login on-success log`: logging of login attempts
- [ ] `ip ssh source-interface <interface>`: SSH uses a fixed source address
- [ ] `ip ssh server algorithm encryption` (strong ciphers only): SSH cipher list
- [ ] `ip ssh server algorithm mac` (strong MACs only): SSH MAC list
- [ ] `ip ssh dh min size 2048`: SSH key-exchange group size
- [ ] `ip ssh logging events`: SSH session events logged
- [ ] `transport output none` on `line vty`: no outbound sessions from VTY lines
- [ ] `session-timeout` on `line vty` and `line con 0`: idle session limit
- [ ] `transport input none` on `line aux 0` (or `no exec`): AUX port disabled
- [ ] `ip http authentication local` or `ip http authentication aaa`: HTTP server requires login
- [ ] `ip http timeout-policy idle <s> life <s> requests <n>`: HTTP session limits
- [ ] `ip http max-connections <n>`: HTTP connection limit
- [ ] `security passwords min-length <n>`: minimum password length

Control Plane:

- [ ] `logging source-interface <interface>`: syslog uses a fixed source address
- [ ] `logging trap <level>` (informational or more detailed): syslog severity sent to servers
- [ ] `logging monitor <level>`: terminal log severity
- [ ] `service sequence-numbers`: log message sequence numbers
- [ ] `service timestamps debug datetime msec localtime show-timezone`: debug timestamps
- [ ] `ntp source <interface>`: NTP uses a fixed source address
- [ ] `ntp access-group peer|serve|serve-only|query-only <acl>`: NTP access restricted by ACL
- [ ] `ntp authentication-key <n> md5 <key>` together with `ntp trusted-key <n>`: NTP keys trusted
- [ ] `ntp server ... key <n>`: each NTP server uses a key
- [ ] `no ip gratuitous-arps`: gratuitous ARP disabled

Data Plane:

- [ ] `no ip redirects` on each routed interface: ICMP redirects off
- [ ] `no ip unreachables` on each routed interface: ICMP unreachables off
- [ ] `no ip mask-reply` on each routed interface: ICMP mask reply off
- [ ] `no ipv6 redirects` and `no ipv6 unreachables` on routed IPv6 interfaces
- [ ] `ip access-group <acl> in` on untrusted (external) interfaces: inbound filtering
- [ ] `no service dhcp`: DHCP server service off unless used
- [ ] `no ip bootp server`: BOOTP server off

Switch Port Security:

- [ ] `switchport nonegotiate` on access ports: DTP negotiation off
- [ ] `switchport port-security violation shutdown` (or `restrict`): violation action set

AAA:

- [ ] `login authentication <aaa-list>` on `line con 0`: console uses a named AAA list (the existing check accepts `login local`)
- [ ] `login authentication <aaa-list>` on `line vty 0 4` and `line vty 5 15`: VTY logins use AAA
- [ ] `aaa accounting exec default start-stop group <tacacs+|radius>`: exec session accounting (only command accounting is checked)
- [ ] `aaa accounting connection` and `aaa accounting network`: connection and network accounting
- [ ] `aaa authorization commands <level> default group <tacacs+|radius>`: command authorization for each privilege level
- [ ] `aaa authorization network default group <tacacs+|radius>`: network authorization
- [ ] `aaa authentication enable default group <tacacs+|radius>`: enable password checked by AAA

Routing Protocol Authentication:

- [ ] `ip rip authentication mode md5` and `ip rip authentication key-chain` (when RIP is configured): RIP authentication
- [ ] `key chain` with `key-string` and send/accept lifetimes (when routing keys are used): key chain in use

Encryption & VPN:

- [ ] `crypto key generate rsa modulus 2048` (or larger): RSA key length, not just a key being present
- [ ] `ip http secure-ciphersuite` with no weak suites: HTTPS cipher suites

SNMP Hardening:

- [ ] `snmp-server community <name> RW`: must not exist (read-write community)
- [ ] `snmp-server group <name> v3 priv access <acl>`: SNMPv3 group restricted by ACL (the existing check accepts any group)
- [ ] `snmp-server user <name> <group> v3 auth sha ... priv aes <bits>`: SNMPv3 privacy algorithm (the existing check looks at auth only)
- [ ] `snmp-server host <ip> version 3 priv`: trap host uses SNMPv3 with privacy
- [ ] `snmp-server enable traps`: traps enabled
- [ ] `snmp-server view <name> <oid> included|excluded`: MIB view restricts what SNMP can read
- [ ] `no snmp-server system-shutdown`: SNMP cannot reload the device

Device Hygiene:

- [ ] `no service pad`: X.3 PAD service off
- [ ] `no service config`: network autoconfig off
- [ ] `no ip domain-lookup` (when DNS names are not used): DNS lookup off

### Change Management: 2.5

- [ ] Tried on a real install

Tabs (`ChangeManagement.tsx`): Risk Analysis, Deployments, State Captures,
Maintenance, Change Log. There is no Approvals tab: `/approvals` opens the
Jobs page, a separate playbook approval queue.

| Tab | Rating | Notes |
|---|---|---|
| Risk Analysis | 2 | Keyword scoring, Cisco syntax only; its approval does nothing; a failed capture scores low |
| Deployments | 2.5 | Approval and window gates and the push work for Cisco-like CLIs; rollback after a success is impossible |
| State Captures | 3.5 | Tested, browser journey |
| Maintenance | 2.5 | Tested; expired-window and default-policy traps; UTC drift; gates deployments only |
| Change Log | 3 | Works for inventory-type objects; deployments, windows and analyses are not in it |

How the pieces connect:
- Risk Analysis reads a backup or the live config, applies the typed commands
  as text (append lines; `no X` deletes every line containing X) and scores by
  keyword (`_compute_risk_score`).
- A deployment linked to a high or critical analysis, or aimed at a
  production group, needs approval (`plan_deployment`). Nothing checks the
  analysis covers the same commands or hosts. Approving an analysis has no
  effect, and you can approve your own.
- `execute_deployment` waits for approval, checks maintenance windows
  (`evaluate_change_gate`), captures, pushes, captures again and verifies 60
  seconds later.
- Maintenance windows gate only deployments: jobs, compliance remediation,
  drift revert and upgrades push without checking them.

Setup:
- A credential and inventory groups; `environment=production` on a group for
  automatic approval.
- Approval needs an admin other than the creator, so a one-admin install
  cannot approve its own production change.
- Commands are typed as raw CLI or copied from job templates. Only intended
  config remediation (IOS family) and Lab promote generate them.

Vendors:
- Push is Netmiko `send_config_set` plus `save_config`: IOS, IOS-XE, NX-OS and
  EOS should work; IOS-XR likely fails (no explicit commit; not verified).
- Rollback negates lines with `no ` (`_build_revert_commands`) with no
  platform check: on Junos, FortiOS or PAN-OS it would send invalid lines.
- Risk keywords are Cisco only.

Tests: maintenance windows 24, state captures 13, deployment access,
approval, masking, double-execute and credentials about 29. No tests for risk
analysis, rollback or post-verification. Vitest only for Deployments helpers
and State Captures. Browser journey only for State Captures.

Bugs found by reading the code (not run):
1. Rollback after a successful deployment is never possible: the deployment
   ends `verified` or `verification_failed`, and `rollback_deployment` accepts
   only `completed`, `failed` or `post-check`. Confirmed in
   `netcontrol/routes/deployments.py`.
2. An expired one-off block window blocks its groups forever, with a past
   "next opens" date.
3. New windows default to `block_outside_window`, so a window made only to
   mute alerts blocks deployments; a window with no groups blocks every group.
4. Approve is shown to non-admins (`isApprover` in `DeploymentDetailModal.tsx`
   checks only "not the creator"); the server answers 403.
5. A rejected deployment cannot request approval again from the page; it must
   be deleted and recreated.
6. When every host fails to capture, the analysis saves as low (0.0) and can
   be linked to a deployment to skip the approval rule.
7. `post_check_failures` is counted but never sets the final status.
8. Re-running a failed deployment captures "pre" again; rollback uses the
   newest, partly changed config.
9. A restart can still leave deployments `executing` or `rolling-back`.
   Fixed for `verifying`: startup marks interrupted verification as
   `verification_failed` so the deployment can be rolled back.
10. Fixed: rollback is refused during `post-check`, including when a retry
    reaches that phase while the rollback request is in progress.
11. Recurring windows are worked out in UTC: they move an hour at daylight
    saving changes and can land on the wrong day near midnight.
12. `no shutdown` in a simulation removes every line containing "shutdown".

Overlap: Lab offline simulation is a near copy of Risk Analysis offline mode.
Compliance remediation and drift revert push with their own logic, outside
approval and windows.

To do (ranked):
- [ ] Make rollback platform aware (refuse non-IOS, or Junos `delete` /
      `rollback`)
- [ ] Expired one-off windows stop blocking; new windows default to warn;
      recurring windows in local time
- [ ] Send compliance remediation, drift revert and job pushes through the
      window and approval gates (or `plan_deployment`)
- [ ] Approve button for admins only; re-request after rejection; reset
      running deployments at startup; failed analysis saved as unknown
- [ ] "Deploy this" from Risk Analysis, compliance and intended remediation;
      bind the analysis to the deployment's commands and hosts
- [ ] Deployments in the Change Log; deployment approvals on `/approvals`
- [ ] Tests for rollback, verification and risk scoring, and a browser journey

## Monitoring

| Tried | Feature | Rating | Tests (pytest / vitest) | Clicked through | Setup | Notes |
|---|---|---|---|---|---|---|
| [ ] | Dashboard (home) | 5 | 9 / 23 | Yes | None | Headline device count can differ from its Show devices list |
| [ ] | Monitoring core: polling, SNMP health, alerts | 5 (under ~300 devices) | 50+ / 71 | Yes | Automatic | With SNMPv3 devices a poll round runs past 5 minutes from about 300-400 devices |
| [ ] | Custom dashboards | 3 | 3 / several | No | Every panel by hand | Panel API accepts an unknown `chart_type`; the export then fails to import |
| [ ] | Incidents | 3 | 1 file, 11 / 1 | Yes | Automatic | |
| [ ] | Baseline alerting | 3 | 2 / 2 | Yes | Rules by hand | Disabling or deleting a rule leaves its open alerts open |
| [ ] | Suppressions | 3 | none dedicated / 1 | No | Manual | |
| [ ] | OID profiles, MIBs, REST pollers | 4 | 3+ / 2 | Yes | Manual definitions | |
| [ ] | SLA monitoring | 4 | 4 / 3 | Tab only | Targets by hand | |
| [ ] | Syslog and SNMP traps | 4 | 15+ / 4 | Events only | Point devices at Plexus | Rules tab scrolls sideways at 375px |
| [ ] | Flow collector / traffic analysis | 3 | 7 / 3 | No | Off by default; exporters on devices | |
| [ ] | Certificate monitoring | 4 | 2 / 2 | No | Scans inventory hosts every 24 h | Manual entry's expiry shows a day early west of UTC |
| [ ] | Services and synthetic probes | 3 | 3 / 3 | Tab only | Every probe by hand | Nothing suggested from inventory |
| [ ] | Path tests | 3 | 1 (39) / 2 | No | Per target by hand | |
| [ ] | Linux / Ubuntu host monitoring | 2-3 | 2 / 2 | No | Agent on each server, re-copied on every upgrade | |
| [ ] | Remote pollers | 3 | 3 / 1 | No | Separate poller, assign groups | A new poll result key is dropped unless added to `extra_result_keys()` |
| [ ] | Notification channels and webhooks | 4 | 4+ / 3 | Yes | Channels by hand | |
| [ ] | Metric compare | 3 | 0 / 1 | Chart zoom only | Pick devices | |
| [ ] | Top lists | 4 | 4 / 1 | No | Automatic | |
| [ ] | Graph templates | 3 | 2 / 2 | No | Manual templates | |
| [ ] | Reports | 3 | 11 / 3 | No | Schedules by hand | Billing needs circuits on a polled interface |

## Configuration, change and compliance

| Tried | Feature | Rating | Tests (pytest / vitest) | Clicked through | Setup | Notes |
|---|---|---|---|---|---|---|
| [ ] | Jobs, playbooks, templates, show commands | 4 | ~15 / 6 | Yes | A credential | |
| [ ] | Config backups, drift, state captures | 4 | ~9 / 8 | Yes | Backup policy and credential | |
| [ ] | Intended config | 3 | 4 / 3 | No | Templates by hand | Remediation only IOS, IOS-XE, NX-OS, EOS, AOS-CX, ASA |
| [ ] | Deployments and rollback | 2.5 | 7 / 1 | No | Commands by hand | Rollback impossible after a successful deployment; see Change Management |
| [ ] | Risk analysis | 2 | none direct / 0 | No | Manual | Keyword and Cisco-only scoring; see Change Management |
| [ ] | Maintenance windows | 2.5 | 1 (24) / 0 | No | Manual | Expired windows block forever; UTC drift; see Change Management |
| [ ] | Change log and approvals | 3 | 3 / 1 | No | None | Deployments not in the Change Log |
| [ ] | Compliance (host) | 3 (Cisco 4, others 2) | ~8 / 7 | Yes | High | See Focus areas |
| [ ] | Meraki compliance | 3 | 1 / 1 | No | Meraki source, assignments | |
| [ ] | Audit log and CIS audit | 3 | 4 / 0 | No | Config snapshots | |
| [ ] | Software versions, CVE feeds, hardware EoL | 4 | 6+ / 6 | No | Automatic; feeds need internet | AWS Inspector, Security Hub, Defender for Cloud feeds not built |
| [ ] | Upgrade campaigns | 3 (IOS-XE 4) | ~20 / 1 | No | Images by hand | Only Cisco IOS-XE and APC UPS |
| [ ] | Validation rules | 3 | 1 / 1 | No | Manual | |

## Platform, access and API

| Tried | Feature | Rating | Tests (pytest / vitest) | Clicked through | Setup | Notes |
|---|---|---|---|---|---|---|
| [ ] | Credentials, secret variables, secrets providers | 4 | ~20 / 2 | No | Manual | Non-admin with `credentials` sees a 403 in Secret variables |
| [ ] | Sign-in, SSO (OIDC, SAML, LDAP, RADIUS, TACACS+), object permissions | 4 | per provider + ~8 / 4 | Local sign-in only | External identity provider | Fake-IdP tests only; refused sign-in shows "401 ..." |
| [ ] | AI access (MCP) | 4 | 13 / 3 | No | Create a token | |
| [ ] | GraphQL | 4 | 3 / 0 | No | None | |
| [ ] | ChatOps | 3 | 1 / 0 | No | Slack, Teams or Webex app | |
| [ ] | Plugins | 2 | 1 / 0 | No | Framework only | No plugin ships |
| [ ] | Federation | 3 | 2 / 1 | No | Second Plexus instance | |
| [ ] | Git data sources | 3 | 1 / 1 | No | Manual | |
| [ ] | Export templates | 3 | 1 / 1 | No | Manual | |
| [ ] | Custom fields, tags, dynamic groups | 4 | 5 / 1 | No | Manual definitions | |

## Topology, assets and cloud

| Tried | Feature | Rating | Tests (pytest / vitest) | Clicked through | Setup | Notes |
|---|---|---|---|---|---|---|
| [ ] | Inventory and device page | 4 | ~21 / ~34 | Yes | Discovery or import | Group card menu cut off in small groups (Edit, Delete unreachable) |
| [ ] | Discovery and bulk import | 4 | 11 / 1 | No | Subnets, credentials, SNMP profiles | SNMP discovery set only through the admin API |
| [ ] | Topology map | 4.5 | ~150 / 40 | Yes | Add a source | Tidy layout fails in the HTML export |
| [ ] | Path trace and saved paths | 4 | ~390 / 6+ | Yes | Collected configs | Unknown or wrong verdicts: uncollected identity groups, AWS/GCP IPv6, Azure Standard public IP with no NSG |
| [ ] | Endpoint / MAC tracking | 4 | 42 / 2 | Yes | Polled switches | |
| [ ] | Reachability sweep, Summarize | 3.5 | 29 / 2 | No | None | |
| [ ] | Traffic analysis | 3.5 | ~100 / 2 | No | Flow exporters | |
| [ ] | IPAM, DHCP, VRFs and VLANs, external IPAM | 4 | ~340 / 15 | Yes | Fed by topology, cloud, leases | 8 known issues; DHCP sync fixed at 30 minutes |
| [ ] | Sync framework (NetBox, Nautobot, ServiceNow) | 2.5 | 18 / 0 | No | High | IP addresses keyed without VRF: duplicates and stale allocations |
| [ ] | DCIM (racks, cables, power, modules) | 2 | 12 / 0 | No | All manual | `docs/dcim.md` says no module inventory is collected, yet Hardware collects modules |
| [ ] | Floor plans | 3.5 | 36 / 6 | Yes | Upload and place by hand | |
| [ ] | AP planner | 4 | 97 / 11 | Yes | Meraki import, else manual | Fallback floor can belong to another site; stale image size after a plan change |
| [ ] | Wireless | 3.5 | 39 / - | Yes | Polled controllers, Meraki | No rogue AP alerts; no Aruba Central or Mist; not checked on a live 9800 |
| [ ] | Routing (BGP intent) | 3 | 14+ / 1 | No | Intent by hand, "Suggest from observed" | |
| [ ] | Virtualization | 2.5 | 12 / 0 | No | Cloud VMs automatic; on-prem by hand | No vCenter or Proxmox connector |
| [ ] | Organization, locations, tenancy | 3 | 15 / 2 | No | Manual hierarchy | |
| [ ] | Cloud visibility and cloud alerts (AWS, Azure, GCP) | 3.5 | ~425 / 4 | No | Cloud credentials | TLS-inspecting proxies break the SDKs; undecryptable credentials fail silently; no GCP alert feed |
| [ ] | Hardware inventory | 4 | 92 / 1 | Device page | Automatic | |

## Vendor integrations

All were built from vendor API references and sample answers, not checked
against live accounts (`docs/vendor-monitoring-coverage.md`).

| Tried | Vendor | Rating | Tests | Depth |
|---|---|---|---|---|
| [ ] | Meraki | 4.5 | 162 | Topology, clients, uplinks, AutoVPN, alerts, compliance, AP import |
| [ ] | Cato | 4.5 | 228 | Topology, alerts, egress and shared-host checks, client reports, site config |
| [ ] | OPNsense | 4.5 | 352 | Rules and history, CARP, IDS, NetFlow, live trace, drift, backups |
| [ ] | APC UPS | 4 | ~129 | Readings, traps, firmware tracking and upgrade |
| [ ] | FMC (+ FDM) | 3.5 | 93 | Topology, rules for path trace, VPN pools; no SD-WAN metrics or tunnel traffic |
| [ ] | Panorama | 3.5 | 50 | Topology and rules; no SD-WAN metrics; User-ID groups not collected |
| [ ] | Appgate | 3 | 58 | Topology and sessions (capped at 500); no latency or tunnel traffic |
| [ ] | Synology | 3 | 42 | NAS readings only |
| [ ] | Aruba | 2.5 | 25 | SSH/SNMP driver only; Instant On SNMP read-only; no Aruba Central |
| [ ] | Netgear | 2.5 | 14 | Driver only; smart switches SNMP only; no optics |

## Never clicked through in a browser

Try these first: Lab, Circuits, DCIM, Sync, Virtualization, Change
Management (every tab), Reports, flow analysis, probes and services, path
tests, certificates, remote pollers, Linux agents, custom dashboards,
discovery, bulk import.

## Next steps

1. [ ] Compliance for every vendor: assign recommended profiles by vendor on
       discovery; baseline profiles for EOS, NX-OS, ASA and AOS-CX; then
       Junos, FortiOS and PAN-OS.
2. [ ] Change Management: rollback after success, window traps, gates on
       every push path (see Focus areas).
3. [ ] Lab: cut to a config sandbox, or build automatic twins (see Focus areas).
4. [ ] Circuits: contract-expiry and circuit-down alerts, CSV import.
5. [ ] Small known bugs: orphaned baseline alerts, dashboard panel
       `chart_type` check, certificate date shift.
6. [ ] DKIM, SPF, DMARC monitoring, if wanted.
7. [ ] Virtualization: a vCenter or Proxmox connector.
8. [ ] DCIM: fill modules from hardware inventory, or fix `docs/dcim.md`.
