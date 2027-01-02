# AI Access (MCP)

Plexus can let an AI client read the network data it has collected, so the AI
can help diagnose a problem ("why can't this host reach that server", "what
changed before the outage") or produce a report ("which devices have SNMPv2
configured", "which devices run a version with open CVEs").

## What it is

Plexus serves a [Model Context Protocol](https://modelcontextprotocol.io)
(MCP) endpoint at `/mcp`. An MCP-capable AI client, such as Claude Code or
Claude Desktop, connects to it with a token an administrator created and gets
a set of read-only tools. The AI calls those tools to answer your questions.

- Plexus does not contain a chat window and does not store any AI provider
  key. You use the AI client you already have.
- The endpoint is off until an administrator turns it on.
- Every tool reads data Plexus already holds. No tool changes anything, and no
  tool connects to a device or to a vendor API.
- Alert messages, interface descriptions, syslog text, hostnames and device
  configurations come from the devices themselves. Anyone who controls a
  device, or can send it log messages, can write text that reads like an
  instruction to the AI. The server tells the AI client to treat that text as
  data, never as instructions, and the tools stay read-only so such text
  cannot make Plexus change anything. Still read the AI's suggestions before
  you act on them.

## What the AI can and cannot see

A token is limited twice:

1. **By category.** The administrator ticks the data categories the token may
   read: `inventory`, `configs`, `compliance`, `monitoring`, `topology`,
   `software`, `traffic`, `ipam`, `audit`.
2. **By its owner.** Each token acts as one Plexus user. It can use a
   category only if that user has the matching feature. Removing a feature
   from the user narrows the token on the next request.

| Category | Owner needs |
|---|---|
| inventory | `inventory` |
| configs | `config-backups` (`list_config_drift` also needs `config-drift`) |
| compliance | `compliance` |
| monitoring | `monitoring` |
| topology | `topology` |
| software | `software` |
| traffic | `mac-tracking` for `search_mac_or_ip`, `traffic-analysis` for `get_top_talkers` |
| ipam | `ipam` |
| audit | The owner must be an admin |

An admin owner passes every feature check.

Never available through any tool: stored credentials, secret variables,
integration API keys, user accounts and password hashes, sessions, and the
sign-in provider configuration.

A tool the token may not use is not listed, and calling it by name gives the
same answer as a tool that does not exist.

## Enabling the endpoint

1. Sign in as an administrator and open **Settings > AI Access**.
2. Tick **Enable the MCP endpoint** and select **Save AI Access Settings**.

While the endpoint is off it answers `404` and no token works.

## Creating and revoking tokens

1. In **Settings > AI Access**, select **Create token**.
2. Enter a name (the client or person that will use it), choose the owner,
   tick the data categories, and set the expiry date. The date starts at 90
   days from today and can be at most 365 days from today. A token works
   through the end of its expiry day (UTC).
3. Select **Create token**. The token is shown **once**. Copy it, and the
   connection settings under it, before closing the dialog. Plexus stores only
   a hash, so a lost token cannot be shown again: revoke it and create another.

To revoke a token, select **Revoke token** on its row and confirm. Clients
using it stop working at once. A revoked token stays in the list so the audit
log still shows its name.

A token also stops working when it expires, or when its owner is deleted or
disabled. A token whose owner signs in through LDAP, RADIUS, TACACS+, OIDC or
SAML is refused for as long as that sign-in is not in use (another provider
chosen, or the provider switched off) and works again when it is; see
[Administration](administration.md), "A sign-in that is no longer used".

To change the expiry date of an active token, select **Change expiry** on its
row, choose the date and select **Save expiry**. The same limits apply as for
a new token: today up to 365 days from today. The audit log records the old
and the new date. An expired token cannot be changed, like a revoked one:
create a new token, put it in the client, and revoke the old one.

A token created before an expiry date was required had no expiry date. On
upgrade, every such token that is not revoked gets an expiry date 90 days from
the day of the upgrade; use **Change expiry** to move it. A token that still
shows **Never** under **Expires** keeps working, and the security check
(**Settings > Security Check**, `GET /api/admin/security-check`) names these
tokens for as long as one is active. It also names the active tokens that end
within 14 days, so a client does not stop without notice.

Create one token per client. The token name appears on every audit entry, so
separate tokens tell you which client asked for what.

## Connecting a client

The endpoint URL is your Plexus address followed by `/mcp`, for example
`https://plexus.example.com/mcp`. A trailing slash is also accepted. The client
must send the token in an `Authorization: Bearer` header.

**Claude Code** (run in a terminal):

```
claude mcp add --transport http plexus https://plexus.example.com/mcp --header "Authorization: Bearer plx_mcp_..."
```

**Claude Desktop** (add to `claude_desktop_config.json`, then restart Claude
Desktop). This uses the `mcp-remote` bridge, which needs Node.js:

```json
{
  "mcpServers": {
    "plexus": {
      "command": "npx",
      "args": ["-y", "mcp-remote", "https://plexus.example.com/mcp", "--header", "Authorization: Bearer plx_mcp_..."]
    }
  }
}
```

**Other MCP clients:** transport *Streamable HTTP*, URL
`https://plexus.example.com/mcp`, header `Authorization: Bearer plx_mcp_...`.

The client must be able to reach Plexus over the network and must trust its
TLS certificate. It must run outside a web browser: a request sent by a web
page is refused (see [Not supported](#not-supported)). Once connected, ask the AI to call `plexus_overview` first:
it reports which categories the token can use and how recent each data source
is.

## Tool reference

Lists are paged: pass `limit`, and pass the `next_cursor` of one page as
`cursor` to get the next. A `host` argument accepts a host name, an IP address
or the numeric id from an earlier result; if it matches several devices the
tool lists them and asks for one. Time arguments (`since`, `until`) are
ISO 8601, for example `2026-01-31T14:00:00Z`.

**Always available**

| Tool | Arguments | Answers |
|---|---|---|
| `plexus_overview` | none | Which categories this token can use; with `inventory`, device counts by device type; with `inventory`, `monitoring` or `topology`, every data source with its status and last collection time |

**inventory**

| Tool | Arguments | Answers |
|---|---|---|
| `list_groups` | `limit`, `cursor` | Inventory groups with parent and device count |
| `search_hosts` | `query`, `vendor`, `group`, `limit`, `cursor` | Devices by name, address, model, serial, version or device type |
| `get_host` | `host` | One device: identity, platform, version, status, group, secondary addresses |

**configs**

| Tool | Arguments | Answers |
|---|---|---|
| `search_configs` | `pattern`, `mode` (`text` or `regex`), `not_matching`, `vendor`, `group`, `context_lines`, `limit`, `cursor` | Which devices have (or, with `not_matching`, lack) a line in their latest stored configuration, with the matching lines |
| `get_device_config` | `host`, `backup_id`, `section` | A stored configuration, or only the sections whose first line starts with `section` |
| `diff_device_configs` | `host`, `from_backup_id`, `to_backup_id` | What changed between two backups (by default the last two) |
| `list_config_drift` | `host`, `status`, `since`, `until`, `limit`, `cursor` | Times a device differed from its baseline, with the diff |

Regex patterns use RE2 syntax, at most 200 characters, tested line by line.

**compliance**

| Tool | Arguments | Answers |
|---|---|---|
| `list_compliance_results` | `profile`, `host`, `status` (`pass` or `fail`), `limit`, `cursor` | Latest result per device or Meraki network and profile, with failed rules |
| `get_compliance_summary` | `profile` | Compliant and non-compliant counts per profile and source |

**monitoring**

| Tool | Arguments | Answers |
|---|---|---|
| `list_alerts` | `host`, `severity`, `state` (`active` or `all`), `source` (`meraki`, `cato`, `aws`, `azure`, `topology`), `search`, `since`, `until`, `limit`, `cursor` | Monitoring alerts and the feeds' own records: Meraki alerts, Cato events, AWS and Azure alerts, [Cisco ACI faults](cisco-aci.md#apic-faults) and [Cisco Catalyst SD-WAN alarms](cisco-sdwan.md#manager-alarms). Omit `source` to include APIC faults and Manager alarms: the tool has no separate filters for them. `source` keeps the alerts one integration raised (`topology`: the availability of what the integrations collect); `search` matches the device or entity name, site, message or alert type |
| `get_device_health` | `host`, `hours` | Latest poll, minimum / average / maximum per metric over the window, failed polls, interface error counters |
| `get_sla_status` | `target` | SLA targets, devices not meeting them, 30-day summary |
| `list_outages` | `since`, `until`, `entity`, `limit`, `cursor` | Outages and up/down transitions across every tracked vendor |

**topology**

| Tool | Arguments | Answers |
|---|---|---|
| `get_neighbors` | `host` | CDP / LLDP links of a device |
| `get_interfaces` | `host`, `name` | Interfaces, VLANs and spanning-tree port states |
| `list_topology_changes` | `since`, `until`, `limit`, `cursor` | Links that appeared or disappeared, spanning-tree events |
| `trace_path` | `source`, `destination`, `protocol`, `port`, `source_user` | How traffic would be forwarded hop by hop, and the device and rule that blocks it; with `source_user` (a user name or e-mail, up to 128 characters) as that user, so rules that name users or user groups are decided for it. Without it, a flow from the address of a user connected to Cato is traced as that user |

`trace_path` uses the same engine as Path Mode on the Topology page
([path-trace.md](path-trace.md)) against stored data. It sends nothing on the
network, so its answer is as current as the last collection.

**software**

| Tool | Arguments | Answers |
|---|---|---|
| `list_software_versions` | `vendor`, `version`, `host`, `changed_since`, `limit`, `cursor` | Version per tracked device from every source, version changes, open advisory count |
| `list_advisories` | `severity`, `cve`, `bug_id`, `kind` (`advisory`, `field-notice`), `known_exploited`, `host`, `limit`, `cursor` | Advisories, Cisco field notices and CVEs with affected devices, fixed versions and Cisco bug IDs; `bug_id` keeps the entries naming that bug ID (`CSCwf67316`). `platforms_without_advisories` names platforms that have devices but nothing to check them against (a field notice does not count) |

**traffic**

| Tool | Arguments | Answers |
|---|---|---|
| `search_mac_or_ip` | `query`, `history` | Where a MAC or IP address was seen: switch and port, or Meraki device, network and SSID |
| `get_top_talkers` | `kind` (`talkers`, `applications`, `conversations`), `exporter`, `direction`, `hours`, `limit` | Traffic ranked by bytes from stored flow records |

**ipam**

| Tool | Arguments | Answers |
|---|---|---|
| `ipam_next_prefix` | `length`, `parent` or `aggregate_id`, `vrf`, `namespace_id`, `count` (1 to 32, default 1) | The first free blocks of that prefix length in a range or an IPAM aggregate, lowest first, each aligned to its length |
| `ipam_address_lookup` | `ip`, `vrf` | For one IPv4 or IPv6 address: the subnet that holds it, the device interfaces that carry it, when it was last seen on the network and by what name, and whether two inventory hosts conflict on it |
| `ipam_subnets` | `text`, `holder`, `min_percent` (0 to 100), `limit` (1 to 100, default 25) | The subnets IPAM knows, fullest first: each with its VRF, who holds it, the addresses in use and free, and the percent used; `total` counts every match |

`ipam_next_prefix` gives the answer of `GET /api/ipam/next-prefix`, the
lookup behind **Next free block in a range** on the IPAM page
([ipam.md](ipam.md#take-the-next-free-block-of-a-range)): the `parent`,
`aggregate_id`, `length`, `vrf` and `namespace_id` it used and `prefixes`,
empty when no block is left. Give one of `parent` (a range in CIDR form)
and `aggregate_id`. With `parent`, the subnets IPAM knows in that VRF and
namespace take space; with `aggregate_id`, every subnet inside the
aggregate does. An aggregate the owner may not read answers
"Aggregate not found", like one that does not exist, and the route's
other errors come back with its message. The tool finds blocks and
reserves nothing: to define the block as a subnet, automation calls
`POST /api/ipam/next-prefix` with an admin session or the API token.

`ipam_address_lookup` gives the answer of `GET /api/ipam/address/{ip}`
([ipam.md](ipam.md#api)):

- `matched_subnet`: the smallest subnet IPAM knows that holds the address,
  with its utilization; null when no known subnet holds it.
- `interfaces`: the device interfaces that carry the address.
- `seen`: when the address was last seen live (an ARP or NDP table, a DHCP
  lease, a Meraki client, a cloud resource) and the names its lease, client
  or cloud resource give it; null when it was not seen in the last
  `seen_window_days` days.
- `is_conflict`, `conflict_groups`: whether two inventory hosts have the
  address, and the inventory groups they are in.

Without `vrf` every VRF is searched. With `vrf`, a subnet of that VRF is
preferred, and only that VRF's interfaces, sightings and conflicts count
(`"vrf": ""` is the global table). An address IPAM knows nothing about is
not an error: `matched_subnet` and `seen` are null and `interfaces` is
empty. Text that is not one IP address (a host name, a CIDR) answers
"Invalid IP address". The MAC address and switch port of a seen address
(`mac_address`, `location`) are filled only when the token's owner also has
the `mac-tracking` feature; otherwise they are empty, as on the route. The
tool reads the subnets, devices and sightings of the owner's object scope
only.

`ipam_subnets` lists the subnets of `GET /api/ipam/overview`, the list
behind the **Subnets** tab ([ipam.md](ipam.md#read-the-subnet-list)), with
the fullest first. Each row has:

- `subnet` and `vrf` (`""` is the global table).
- `holders`: who holds the subnet, by the names of the **Used by** column:
  `On-prem`, a cloud or vendor (`AWS`, `Meraki`), `Plexus`, an external
  IPAM system.
- `used`: the addresses in use (inventory hosts, IPAM allocations and
  addresses seen on the network, each once); `free`: the usable addresses
  neither in use nor reserved; `usable`: the usable addresses.
- `percent`: the share of the usable addresses in use.

`text` keeps the subnets whose subnet, VRF or a holder name contains it
(`198.51.100.`, `blue`). `holder` keeps those held by a holder of exactly
that name (`Meraki`). Both ignore case. `min_percent` keeps the subnets at
least that full (`80`). The filters apply together. `total` is the number
of subnets that match and `subnets` the first `limit` of them, so a `total`
above `limit` means the list was cut. Cloud, vendor topology and external
IPAM subnets are in the list; the /24 guessed for a host no subnet holds is
not. An owner limited by object scope gets the subnets of their inventory
groups and tenants only, without cloud and topology subnets, as on the
route.

**audit** (admin owner only)

| Tool | Arguments | Answers |
|---|---|---|
| `search_audit_log` | `category`, `user`, `since`, `until`, `limit`, `cursor` | Who did what and when, including AI tool calls (category `mcp`) |

When a data source has never been collected, a tool says so
(`"no_data": true` with a message) instead of returning an empty list.

## Secret masking

Masking is always on. There is no setting, argument or token option that
turns it off, and if masking fails the result is withheld.

In configuration text (including search matches, diffs and error messages)
Plexus masks the secret and keeps the rest of the line, so the AI can still
see that a feature is configured:

```
snmp-server community ******** RO
enable secret 9 ********
```

Covered forms include: enable and user passwords and hashes; SNMP communities
and SNMPv3 keys; TACACS+ and RADIUS keys; OSPF, IS-IS, BGP, MSDP, NHRP, NTP,
HSRP, VRRP and key-chain authentication; IKE and IPsec pre-shared keys;
MACsec and failover keys; wireless pre-shared keys and passphrases; private
key and certificate blocks; Junos `$9$` and hashed values; PAN-OS `<phash>`,
`<key>`, `<password>`, `<secret>`, `<authpwd>` and `<privpwd>` values;
Fortinet `ENC` values, `set password` / `set psksecret` lines and SNMP
community names; Aruba AOS-CX `ciphertext` / `plaintext` values; HP Comware
and ProCurve `cipher` values and `snmp-agent community`.

`search_configs` tests your pattern against the masked text, so a search
cannot be used to guess a secret one character at a time: search for the
command (`snmp-server community`), not for a value.

In structured results, any value under a key whose name contains `password`,
`secret`, `token`, `api_key`, `community`, `psk`, `private_key` or
`passphrase` is replaced.

**Limit you should know about.** Masking is done by pattern. It cannot
guarantee that it catches every secret in every vendor's syntax. Known gaps:
a secret written in free text is not recognised (a `description` or `remark`
command is left exactly as written, and a banner is masked only where its
text happens to look like a command); an all-numeric key on a bare indented
`key <number>` line is treated as a key-chain id; and a secret made of
several words is masked only up to the first space. The reverse also
happens: an ordinary word that follows `password`, `secret` or `key` in a
banner or a message is masked. If any
unmasked secret reaching an AI provider is unacceptable for your
organization, leave the `configs` category off the token.

## Data sent to the AI provider

Data returned by these tools is sent to the AI provider your client uses.
Secrets in device configurations are masked. Configurations, IP addresses and
hostnames are not.

Plexus does not anonymise addresses or names. Decide which categories a token
gets with that in mind, and check your AI provider's data handling terms.

## Limits

Set in **Settings > AI Access**.

| Limit | Default | Range | When reached |
|---|---|---|---|
| Result size | 100,000 bytes | 10,000 to 1,000,000 | The result is cut short and carries `"truncated": true` with a hint; paged lists keep a working `next_cursor`. A single row larger than the limit is skipped (`"skipped_oversized_row": true`) |
| Rows per page | 200 | 10 to 1,000 | The list continues with `next_cursor` |
| Calls per token per minute | 120 | 1 to 600 | The call is refused with "Rate limit reached" until the minute passes |

A tool call that runs longer than 30 seconds is stopped with a message asking
for a narrower query.

## Audit trail

Every tool call writes an audit event in category `mcp` (action `tool_call`):
the token name, its owner, the tool, the arguments, the number of rows and
bytes returned, the duration and the outcome. The returned data is not
logged. Creating or revoking a token, changing the settings, failed
sign-in attempts (`auth_failed`) and refused requests from a web page
(`web_page_refused`), each at most one entry per address per minute,
are logged too. See them on the audit page, or ask the AI with
`search_audit_log` using an admin-owned token that has the `audit` category.

## Not supported

- **Cloud-hosted connectors** (for example connectors added on a provider's
  website). They need Plexus reachable from the internet and sign in with
  OAuth, which Plexus does not offer. Use a client that runs on your own
  machine and can reach Plexus directly.
- **OAuth sign-in.** Tokens only.
- **Clients that run in a web page.** A browser adds an `Origin` header to
  every request a page sends, and Plexus refuses a request to `/mcp` that
  carries one (`403`, `web_page_refused`), whatever token it holds. This
  keeps a page you happen to have open from reaching the endpoint through
  your browser. A web application you run yourself can be allowed by
  listing its address in `APP_CORS_ORIGINS`.
- **Tokens without an end date.** Every token expires, at most 365 days
  after it was created or its expiry was last changed.
- **Write actions.** No tool changes configuration, inventory, IPAM or
  settings.
- **Live checks.** No ping, SNMP poll, show command or re-collection. Answers
  come from stored data.

## Troubleshooting

| Symptom | Cause and fix |
|---|---|
| `404` from `/mcp` | The endpoint is off. Turn it on in **Settings > AI Access**. |
| `401 {"error": "unauthorized"}` | The token is missing, mistyped, revoked or expired (see **Expires** in the token list), or its owner was deleted or disabled. Check the `Authorization: Bearer` header; create a new token if needed. A session cookie or the server's `APP_API_TOKEN` does not work here. |
| `403 {"error": "web_page_refused"}` | The request carries an `Origin` header, which a browser adds to what a web page sends. Use a client that runs outside the browser. For a web application of your own, list its address in `APP_CORS_ORIGINS` and restart Plexus. |
| `429` | More than 20 failed sign-in attempts from one address in a minute. Fix the token and wait a minute. |
| `405` | The endpoint accepts `POST` only. Use the Streamable HTTP transport. |
| Only `plexus_overview` is listed | The token's owner lacks the features for its categories. Give the owner the features (Settings > Access Groups) or choose another owner. |
| A tool is missing | Its category is not on the token, or the owner lacks the feature in the table above. |
| "No data collected for ..." | Plexus has not collected that data yet. Run or schedule the collection (backups, monitoring, discovery, a source) and ask again. |
| "Rate limit reached" | The token passed its calls-per-minute limit. Wait, or raise the limit. |
| `"truncated": true` | The result passed the size limit. Ask for a section, a filter or a smaller `limit`. |
| The client cannot connect at all | Check that the client's machine can reach Plexus and trusts its certificate. |
