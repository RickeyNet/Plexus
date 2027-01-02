# Meraki Alerts (near real time)

Plexus learns about Meraki problems within about a minute, instead of at the
next hourly topology collection, through two ingest paths that share one
normaliser and one alert pipeline:

1. **Polling** (outbound only, on by default). Every 60 seconds Plexus reads
   the active assurance alerts of each Meraki organization you have added as a
   source. It works in every deployment, including one with no inbound
   internet access.
2. **Webhook receiver** (inbound, off by default). Meraki POSTs each alert to
   `https://<plexus>/api/webhooks/meraki` as it fires. It needs Plexus (or a
   proxy in front of it) to be reachable from the internet over HTTPS.

Both paths produce the same alert record, so the same Meraki alert arriving by
both paths is one Plexus alert, and a resolve from either path closes it.

Contents:

- [How it works](#how-it-works)
- [Scenario A: internal-only deployment (polling only)](#scenario-a-internal-only-deployment-polling-only)
- [Scenario B: internet-reachable deployment (webhook and polling)](#scenario-b-internet-reachable-deployment-webhook-and-polling)
- [Scenario C: internal deployment that still wants push](#scenario-c-internal-deployment-that-still-wants-push)
- [Scenario D: many networks, organizations and templates](#scenario-d-many-networks-organizations-and-templates)
- [Security model](#security-model)
- [Settings reference](#settings-reference)
- [API](#api)
- [Troubleshooting](#troubleshooting)
- [Limitations](#limitations)

## How it works

### The two paths

| | Polling | Webhook |
|---|---|---|
| Direction | Plexus to Meraki (HTTPS, outbound) | Meraki to Plexus (HTTPS, inbound) |
| Meraki call | `GET /organizations/{organizationId}/assurance/alerts` with `active=true`, `dismissed=false`, `resolved=false`, `perPage=300`, following the `Link` header for more pages | none; Meraki sends a JSON body to the HTTP server you configure |
| What arrives | Meraki's assurance (Health) alerts: categories `connectivity`, `device_health`, `configuration`, `experience_metrics` and `insights`, for example a device that is unreachable, CRC errors on a switch port, high channel utilization | the alert types you turn on per network under **Network-wide > Configure > Alerts** and send to the HTTP server, for example "APs went down", "Switch went down", "Settings changed", VPN connectivity changes, uplink failover |
| Latency | up to one poll interval (60 seconds by default) after Meraki raises the assurance alert | Meraki's documentation says on average within 90 seconds of the event; alerts with a threshold (for example "offline for 5 minutes") wait for it, and some take up to about 10 minutes |
| Resolve | an alert the poll reported before and no longer reports is resolved | a recovery event ("... came up", "... back online", "... recovered") closes the matching alert; an alert type with no recovery event is closed after 24 hours with no new event (`webhook_open_ttl_hours`) |
| Cost | one API call per organization per poll (more only when an organization has more than 300 active alerts) | none on the Meraki API |
| Setup | an API key on the source, nothing else | a shared secret in Plexus, an HTTP server and alert recipients in each Meraki network, public HTTPS reachability |

Polling does not need any change in the Meraki dashboard. The webhook path
reports what the Meraki alert settings send, and nothing else.

Plexus never changes anything in Meraki: the API client issues GET requests
only, and the webhook receiver is registered by hand in the Meraki dashboard.

### One alert record

Each poll row and each webhook is turned into the same record
(`netcontrol/integrations/meraki/alerts.py`): source organization, network,
device serial and name, alert type, title and message, severity, start and
resolve times, and the path it came from (`poll` or `webhook`). Severity is
mapped from Meraki's `alertLevel` (webhooks) or `severity` (assurance alerts):

| Meraki | Plexus |
|---|---|
| `critical` | critical |
| `warning` | warning |
| `informational` | info |
| anything else | warning |

Records are stored in the `meraki_alerts` table and listed under
**Monitoring > Alerts** with the **Source** filter on **Meraki** (`?source=meraki`),
under the alerts it raised, with a search (alert name and
message, device name or serial, network, organization, alert type and
category), a severity filter, an organization filter when there is more
than one, and sortable columns (see [Vendor alerts](monitoring.md#vendor-alerts)).
The search and filters run on the server over every stored alert; the
panel lists up to 500 and says so when more match. The monitoring alerts
they raise are under **Monitoring > Alerts**: **Open in Alerts** on the
panel opens that list with **Meraki** chosen in its source list.

### Deduplication

The dedupe key is `meraki:<source id>:<subject>:<condition>`:

- the **subject** is the device serial (`d:Q2XX-AAAA-0001`), else the network
  (`n:N_...`), else the organization;
- the **condition** is the alert type with a trailing state word removed
  ("went down", "came up", "down", "up", "offline", "online", "recovered",
  "cleared" and similar) and known equivalents merged. Today one equivalence
  is known: the device-down family (`unreachable` from the poll,
  `stopped_reporting` from the "APs went down" webhook, `started_reporting`
  from the "APs came up" webhook, and the
  "<devices> went down" / "<devices> came up" webhook types) is `device_down`.

So an AP that goes down is one alert whether the webhook or the poll reports
it first, and the "APs came up" webhook resolves it. An alert type that the
two paths name differently, and that is not in the equivalence list, stays two
alerts (see [Limitations](#limitations)).

A resolved alert is reopened only by an event that started after it was
resolved, so Meraki retrying an old delivery does not reopen it.

### Raising alerts

Alerts are raised on the server, never only in the browser, and once per
open alert (again only if the severity gets worse):

- **warning** and **critical** alerts are raised; **info** alerts are stored
  and listed only;
- when the alert's device is an inventory host (matched by serial number or
  host name, the same matching the topology map uses, or the host the
  topology map already matched to that device), Plexus creates a monitoring
  alert on the host (alert type `meraki_alert`, dedup key
  `meraki_alert:<key>`); it is listed under **Monitoring > Alerts** and the
  notification channels deliver it;
- otherwise Plexus creates a monitoring alert with no host, under the
  device's name (listed under **Monitoring > Alerts** for users not limited
  to inventory groups; see
  [alert-notification-channels.md](alert-notification-channels.md));
- the notification leads with what Meraki reports and the device it is about,
  then labelled observations Meraki sent with the alert (the devices an
  incident affects, readings with their units such as `Packet loss pct: 12.5%`, and
  `Since:` the UTC time it started). An alert Meraki sent with no such detail
  is just the headline. The text is fixed when the alert is raised, so detail
  that arrives later never sends another notification, and the recovery notice
  repeats it. Values Meraki sends inside a list (an MT sensor's
  `triggerData`) are not in the notification; the alert detail shows them;
- when the alert resolves, its monitoring alert is acknowledged as
  `auto-resolved` and the channels get a recovery notice;
- an alert whose device or network is muted
  ([meraki-topology.md](meraki-topology.md#muting)) is stored but not
  raised: it is listed with **Plexus: Muted**, and hidden from the list
  unless **Show muted** is ticked.

Every step is best effort: a failure is logged with the exception type only
and never stops the poll loop or the webhook response.

### Ports that do not count

With **Interface down alerts** in **Settings > Monitoring** on **Links between
network devices**, a Meraki alert that says only that a switch port lost its
link is raised when that port is critical, in a link aggregation, or its last
known neighbor is a network device
([monitoring.md](monitoring.md#interface-down-alerts-links-between-network-devices)).
Otherwise (an unplugged computer, printer or phone, or a port Plexus cannot
classify) it is stored and listed with **Plexus: Not a network link**, and
neither raised nor notified. An alert that names several ports is raised when
one of them counts, and one that names no port always is. Alerts about port
errors, PoE, power, speed, uplinks or the switch itself are not affected.

Meraki alerts of one switch and type share a record, so a held-back alert is
checked again on every delivery: an uplink that goes down while a computer is
unplugged is raised. After the setting is changed back, a held-back alert is
raised at the next poll or webhook that reports it.

### Devices removed from Meraki

When a poll no longer reports an alert it reported before, and the alert's
device is one the availability tracker follows, Plexus asks Meraki whether
the device still exists (`GET /organizations/{organizationId}/devices`
filtered to those serials: one more request for that organization, on that
poll only). A device Meraki no longer lists is deleted from availability
tracking at once, with its uplinks, tunnels and mute, so it leaves the
Dashboard within about one poll interval instead of at the next collection.
A device that is still listed (it came back online, or the alert was
dismissed) is kept. If the request fails, nothing is removed and the next
collection decides (see
[Removed entities](meraki-topology.md#removed-entities)).

### Overlap with the hourly availability alerts

The topology availability tracker
([meraki-topology.md](meraki-topology.md#availability-tracking)) raises
`topology_availability` alerts when a scheduled collection sees a Meraki
device, uplink or tunnel go down. A device that goes down can therefore be
reported by both features. Plexus avoids the duplicate notification for the
device-down case:

- if the tracker already alerted on the device, a later Meraki `device_down`
  alert is stored and listed with **Plexus: Already notified (availability)**
  and is not notified again;
- if a Meraki `device_down` alert was raised first, the tracker records the
  outage in the availability history but does not notify again.

Uplink and tunnel alerts have no such link: a WAN uplink failure can be
notified once by a Meraki alert (when Meraki sends one) and once by the next
collection. The two alert types are distinct (`meraki_alert` and
`topology_availability`), so notification channel rules can tell them apart.

The same holds for every Meraki alert that is not about the device being
down. When Meraki reports a reduced link speed, CRC errors or high loss on
a device and the next collection sees that device degraded, the channels
get two notices: one for the Meraki alert, and one for the degraded
availability alert, whose message names the Meraki alert.

### Likely outage cause

When a Meraki or Cato site or WAN uplink, a [Cisco Catalyst SD-WAN site or transport](cisco-sdwan.md#availability-and-sla),
or an OPNsense gateway goes down, its availability alert can carry
the likely cause: **Regional ISP outage** (below), **ISP link down**,
**Circuit degradation**, **VPN or hub problem**, **Power problem** or
**Unknown**, with a confidence (low, medium or high) and the evidence in plain words. Plexus reads it from what it has
already collected and pings nothing. Inventory hosts of any vendor get one too, on
their host down alert: see
[Likely cause of a site outage](monitoring.md#likely-cause-of-a-site-outage).

A site that goes down alerts as its appliance (MX or Z), so that device
alert carries the site's cause; its uplinks are behind it and raise no alert
of their own. An appliance whose standby partner still works gets no cause,
and neither do switches, access points and other devices. When Meraki's own
device-down alert came first, the availability alert is not raised; the
collection that shows the appliance down keeps the cause on the open Meraki
alert instead, whether or not the appliance is an inventory device. It sends no
second notification, so the cause is on the alert's page only, and later
re-checks, later regional counts and outside sources do not update it.

A Cato site that goes down alerts as the site or, when its Socket is an
inventory host, as the Socket, and either carries the site's cause. See
[Vendor monitoring coverage](vendor-monitoring-coverage.md) for what Cato
supplies.

A Meraki uplink that reads **not connected**, or a Cato WAN link that is
disconnected with no public address, is down when Plexus already tracks that
link. A port that never had a link is ignored. A link you unplug for good stays
down: mute it or mark it not monitored.

An OPNsense gateway that goes down alerts as a WAN uplink, which carries the
cause. See
[Vendor monitoring coverage](vendor-monitoring-coverage.md) for what OPNsense
supplies.

A firewall that was read before and **cannot be connected to** any more alerts
too, as the firewall (its site), with a cause. Plexus goes by its collections
alone, with no extra read and no ping:

- It takes two collections in a row, at least five minutes apart, that could
  not connect (no connection accepted in time, or no route to it). With hourly
  collections the alert comes about an hour after the first failure.
- A refused API key, a certificate error, a refused connection, a name that
  does not resolve, a TLS handshake that fails or hangs, a slow or unreadable
  answer, and an address that was changed and never read raise nothing.
- So that trouble with Plexus's own uplink is not read as outages, when Plexus
  has other sources, something beyond that uplink must have been read since the
  first failure: a Meraki or Cato source, a cloud account, or a source at a
  public address (not an OPNsense firewall whose gateways all read as down). A
  source on a private address or name may be on Plexus's own network and does
  not count. **If every other source is like that, for example firewalls all
  reached over a VPN, no alert is raised.** Only the latest read of a source
  counts, so one that answered after the first failure and has failed since
  does not. One that has not been read again since it answered still does.
- A cloud account is another source when Plexus reads it on a schedule
  (discovery or status reads) or has tried to read it since the first failure.
  A discovery or status read of it that worked since counts; while its reads
  fail, a monitored host on Plexus's own network does not stand in for it.
- With no other source, a monitored inventory host must have answered since;
  when only hosts on private addresses did, the alert says that trouble with
  the uplink cannot be ruled out. When Plexus has nothing else to read, the
  alert goes out and says so.
- A firewall whose inventory host Plexus monitors itself raises nothing here:
  its host down alert covers it.
- The cause is picked as for any other outage. The firewall's last readings are
  from before the drop, so it is often **Unknown**; a regional ISP outage, a
  UPS on battery or loss that rose before the drop can name one.
- The alert closes at the next collection that reads the firewall, and its
  cause is checked again as under [After the site is back](#after-the-site-is-back).
  Its gateways and tunnels keep their last state meanwhile.

- The cause is part of the alert's notification: email and chat messages end
  with **Likely cause** and the evidence, and webhook and PagerDuty payloads
  carry `outage_cause` (`cause`, `confidence`, `evidence`, `text`).
- The down alert of a site, WAN uplink or WAN appliance that has a cause is
  stored and keeps it (`outage_cause`, JSON, in the alert's API answer), with
  or without an inventory host. The alert's own page
  (Monitoring > Alerts, open the alert) shows it under **Likely cause** with
  its confidence and evidence; after a re-check changed it, also what was
  thought before. **Unknown** shows no confidence and says what was missing.
  The list of alerts does not show causes.
- An alert with no inventory host is listed under Alerts and closes when the
  site or link is back, with no recovery notice. Only users who are not
  limited to some devices can see it. A degraded link's alert, and an alert
  with no cause, stay a notification only.
- A down summary does not list causes.
- A **UPS on battery** at the site is considered when the alert is raised. If
  Plexus already holds that alert, still open or cleared only after the drop,
  and last read it on battery within the two hours before the drop, a site that
  no longer answers reads **Power problem** at once. The devices that count as
  at the site are those under [After the site is back](#after-the-site-is-back).
- A Meraki site with one WAN that goes dark with no such UPS alert or other sign
  reads **Unknown**. A later look,
  [after the site is back](#after-the-site-is-back), can still find a power
  problem.
- **Circuit degradation** comes from the loss and latency Plexus stored for the
  link, so a collection or a status read can find it. It needs an earlier
  reading and two raised ones in the 30 minutes before the drop: Meraki and
  Cato give five-minute readings, an OPNsense gateway one at each collection.
  If the stored readings cannot be read in time, the cause is decided without
  them.
- Which alerts are raised, held, muted or grouped does not depend on the
  cause. If it cannot be decided within a few seconds, the alert goes out
  without one.

### After the site is back

Some signs of a power problem only arrive once a site is reachable again, so
Plexus looks at the outage once more, for alerts of every source that reports
WAN uplinks. For two hours after a site, device or WAN uplink comes back, it
reads the **UPS on battery** and **Device restarted** alerts of the inventory
devices at that site: the source's own devices there, and any device placed at
the same Geolocation site. When none of the source's devices there is placed
(there may be none in the inventory), the devices at the Geolocation site
with the same name as the site count. A UPS that is only in the same inventory
group is not found.

- **UPS on battery** during the outage, in the two hours before it, or first
  found within 15 minutes after the site came back (a UPS there often cannot
  be read while the site is dark): the cause becomes **Power problem**,
  whatever it was.
- **Only a restart** during the outage: **Unknown**, or no cause, becomes
  **Power problem** with low confidence. Another cause stays, since a restart
  can be a planned one.
- What was thought at the time stays in the evidence and in the alert's API
  answer (`outage_cause.thought_at_the_time`).
- No second notification is sent.
- A Plexus restart during the outage changes nothing: all of this is read from
  stored alerts.

### Regional ISP outage

When several sites lose the same ISP in the same area, their alerts say that a
**Regional ISP outage** is likely, with a count such as "4 of 5 comparable
sites lost Example Fibre within 60 minutes of each other". Plexus compares the
sites of every source that reports WAN uplinks (Meraki, Cato, Cisco Catalyst SD-WAN, FMC, Panorama,
OPNsense), whatever organization or vendor they belong to, and pings nothing.

- **How many.** At least 3 sites, and at least 20% of the comparable ones.
  Confidence is higher from 5 sites on and from half of the comparable ones.
- **Same ISP.** The provider of an active circuit record that ends on the
  link, else the name the vendor gives, else the owner of the public address
  in the ASN database (`APP_FLOW_ASN_DB`). Names are matched without endings
  such as "Inc." or "Communications"; the same network number (ASN) also
  makes two links one ISP.
- **Same area.** Within about 50 km. A site's position is that of the
  Geolocation site its inventory device is placed at, else the one Meraki
  holds. A site with only a city (Cato) is compared with sites in that city;
  place its device under Geolocation to compare it with other vendors' sites.
- **What counts as lost.** The site's link with that ISP is down, or the whole
  site is offline and that ISP was its only one.
- **Not compared.** Sites whose ISP or area is unknown, and drops first seen
  after more than 90 minutes without a read of the source.
- **Lost contact.** If a source's sites elsewhere or on other ISPs went
  offline too, the vendor's cloud or Plexus lost contact, and the source's
  offline sites are left out. If sites on other ISPs in the area went offline
  as well (a power cut), no ISP is blamed.
- **Later sites.** An open alert is updated when more sites join; it sends no
  second notice, and the count does not go down as sites recover. An alert
  that went out as a notification only is not updated.
- **What was thought before.** An open alert that changes to Regional ISP
  outage from another cause, or from none, keeps the earlier one
  (`outage_cause.thought_at_the_time`, empty for none). Later rises in the
  count keep that first one.
- **Privacy.** The alert holds counts and the site's own ISP, never the names
  of other sites.

A source is compared after its next collection following the upgrade, which
stores the ISP and position of its links.

### Outside outage sources

Plexus can also ask an outside source whether an ISP or a country has a known
outage, whether users report trouble with an ISP, or whether there is a power
outage around a site. There are four
sources, and each one's Settings entry says the same things in short:

- **Cloudflare Radar** covers known internet outages and verified traffic
  anomalies of an ISP's network or a whole country over the last 7 days. It
  does not see a single site or circuit. The page does not mark it as paid; it
  needs a Cloudflare account.
- **ThousandEyes** covers network outages that ThousandEyes Internet Insights
  detected on an ISP's network over the last 7 days. It does not see a single
  site or circuit, and says nothing about a whole country. It is paid: it needs
  your own ThousandEyes subscription with an **Internet Insights** license.
- **PowerOutage.us** covers power outages that utilities in the US, Canada and
  the UK report around a site's coordinates. It is paid: it needs your own API
  subscription with the **Standard + Locations** package
  ([below](#poweroutageus)).
- **Downdetector** covers spikes in user reports about an ISP. The reports cover
  a whole country, never one site. It is paid: it needs your own Downdetector
  **Enterprise API** plan ([below](#downdetector)).

Every source is off until an administrator turns it on with its own API key,
and nothing needs one. Outage causes work without any of them: a cause is always
worked out from what Plexus has already collected, as described above.

To turn on Cloudflare Radar, create a Cloudflare API token with the **Radar
Read** permission, open **Settings > Outage Sources** (administrators), and save
the token as the **Cloudflare Radar API key**. Then tick **Use Cloudflare Radar**,
which is available only once a key is saved. The page says for each source what
it covers, whether it is paid and what is sent to it. The key is stored
encrypted and never shown again; type a new one to replace it, or **Remove
Cloudflare Radar key**, which asks first and turns the source off. Plexus must be able to reach
`api.cloudflare.com` over HTTPS. Check that Cloudflare's terms for Radar data
allow your use.

**Country of sites whose vendor names none** is on the Cloudflare Radar and
Downdetector entries, each with its own. ThousandEyes and PowerOutage.us have no
country field.

**Test** sends the key you entered, or else the saved one, once and says whether
it answered or refused the key. It saves nothing. For Cloudflare Radar it asks
about one country: the one in the Country field, else the saved one, else US.
For ThousandEyes it asks for the same outage list as below. For PowerOutage.us
it asks about one fixed point in the middle of the US, not a site's. For
Downdetector it asks for one company of the country, chosen as for Cloudflare
Radar.

**ThousandEyes** is turned on the same way, under **ThousandEyes**, with the
OAuth bearer token of a ThousandEyes user as the **API key**. Plexus must be
able to reach `api.thousandeyes.com` over HTTPS. It asks for the list of network
outages of the last 7 days (`POST /v7/internet-insights/outages/filter`) and
looks in it for the ISP's network number. The list is asked for once, kept for
15 minutes, and only while an outage of a link with a known ISP is open. It
backs causes as a report about the ISP's network does (below); it gives no
country reports and names no power cuts. An outage is matched by the network
number alone, so the line it adds to an alert says that the report covers the
ISP's whole network and may be about another area. A token without access, or an account
without the license, is shown as a refused key by **Test**, which asks for the
same list. The token's default account group is the one asked.

#### PowerOutage.us

Turn it on the same way, under **PowerOutage.us**, with your account's API key.
Plexus must be able to reach `poweroutage.us` over HTTPS. Check that your plan
and the service's terms of use allow this use of the data: the line it adds to
an alert is read by whoever and whatever you let read alerts (including the API
and AI access), and stays there after the source is turned off or the key
removed.

- **What is sent.** The coordinates, rounded to about 100 metres, of the sites
  with an open outage, several in one request, and your API key. No site name, device or
  address. A site without coordinates is skipped. Coordinates come from the
  device's Geolocation site, or else from the vendor.
- **When.** Only for open availability alerts of WAN uplinks, or of a site that
  is offline, that dropped within the last 2 hours: the service says what is out
  now, which says nothing about an older drop. An answer is kept for 15 minutes.
- **What changes.** When there is an outage at the site, the alert's evidence
  says so, with "Powered by PowerOutage.us"; nothing else of the answer is kept.
  It backs a **Power** cause. An **Unknown** cause of a site that is offline
  becomes **Power** with low confidence, also when another source reports an
  outage of the site's ISP, whichever answers first; both reports stay in the
  evidence. For a link down at a site that still answers it is only told. No outage changes nothing: not every utility shares
  where its outages are, so it is not proof the power is on.
- **Failures.** A refused key leaves the source alone for an hour; a rate limit
  for as long as it says (at least 15 minutes, at most an hour). This source was
  not tried with a real key: an answer Plexus cannot read is shown by **Test** as
  no usable answer, never taken as "no outage".

#### Downdetector

Turn it on the same way, under **Downdetector**, with the ready bearer token from
your Downdetector API dashboard (a client ID and client secret are not
supported). Save a country too when your sites' vendor names none. Plexus must
be able to reach `downdetectorapi.com` over HTTPS. Check that your plan and the
service's terms of use allow this use of the data: the line it adds to an alert
is read by whoever and whatever you let read alerts, and stays there after the
source is turned off.

- **What is sent.** The ISP's name (as the vendor, your circuit record or the
  ASN database gives it, without endings such as "Inc"), a two-letter country
  code and your API key. No site name, device or address.
- **Which company.** Downdetector lists companies by name, not by network
  number. Only one company of that country whose name is the ISP's counts;
  capitals, punctuation and endings such as "Inc" or "Cable" are ignored. With
  none, or more than one, or more results than fit one page, nothing is added.
  A match by name can still be wrong, so the alert names the company.
- **When.** Only for open availability alerts of WAN uplinks, or of a site that
  is offline, that dropped within the last 2 hours, and whose country and ISP
  are known. A dark site with more than one ISP is not asked about. An answer is
  kept for 15 minutes.
- **What counts as a spike.** Downdetector's `danger` status for the company now.
  `warning` and `success` add nothing.
- **What changes.** The alert's evidence says there is a spike, that it covers
  the whole country and that it is weak evidence for this one site. Otherwise it
  counts as a report about the ISP's network (below): an **Unknown** cause
  becomes **ISP link down** with low confidence, and ISP link, regional and
  degradation causes gain one level.
- **Failures.** A refused key leaves the source alone for an hour; a rate limit
  for as long as it says (at least 15 minutes, at most an hour). This source was
  not tried with a real key, and its limits and error codes are not confirmed:
  an answer Plexus cannot read is shown by **Test** as no usable answer, never
  taken as normal levels.

The points below are about Cloudflare Radar and ThousandEyes, except where they
say otherwise.

- **What is sent to Cloudflare Radar.** For each question, either the network
  number (ASN) of the ISP or a two-letter country code, and your API key. No site
  name, device, address or coordinates are sent. The network number comes from
  the link's public address in the ASN database (`APP_FLOW_ASN_DB`); without it
  an ISP is not asked about.
- **What is sent to ThousandEyes.** A request for the network outages of the
  last 7 days, which names no ISP, country or site, and your API key.
- **Country.** For Cloudflare Radar's country question: the country code the
  site's vendor gives (Cato gives one per site). For a site whose vendor gives
  no country code (Meraki, OPNsense), the country saved with the source, if any.
  A site whose vendor names a country that is not a two-letter code is not asked
  about a country.
- **When.** Only for open availability alerts of WAN uplinks, or of a site
  that is offline, that dropped within the last 7 days. One question per
  network number or country, whatever the number of sites; an answer is kept
  for 15 minutes.
- **What changes.** A report about the ISP's network (a known outage, or a
  verified traffic anomaly of the network, which the alert words as less traffic
  than usual) that covers the time of the drop is added to the evidence. An **Unknown** cause becomes **ISP link
  down** with low confidence; ISP link, regional and degradation causes gain
  one level of confidence, once for each source. **Power problem** gains a
  level only from a report that names a power cut, on the ISP's network or
  across the whole country. **VPN or hub problem** stays. Any other report
  about the whole country is only added to the evidence; when Radar limits an
  outage to part of the country, that line names the part in Radar's words.
  When there is a report about the ISP's network that names no power cut, the
  only report about the country that is added as well is a power cut across it.
- **It is kept.** What a source added stays on the alert when a later regional
  update changes the cause, also when the source no longer answers. A report
  published after the alert was raised is added when that source is next asked,
  unless it was published after the link came back, which is not added.
- **A new occurrence.** When an open alert counts a new occurrence that has its
  own cause, what a source had added goes with the old cause, until that source
  is asked again and still reports the outage.
- **When it does not answer.** The alerts stay as they are and nothing waits
  for it. After a refused token it is left alone for an hour, and after a rate
  limit for at least 15 minutes (saving the settings asks again).
- **Where it shows.** On the alert's page. It is added after the alert was
  raised, so the notification does not carry it, and an alert that went out
  as a notification only gets none. Host down alerts of inventory hosts
  are not asked about.

### What Meraki reports about an availability alert

A `topology_availability` alert only says that a Meraki device, uplink or
tunnel is degraded or down. When Meraki itself has an open alert about the
same thing, the availability alert names it:

- **The message.** The alert's message ends with what Meraki reports, for
  example "Device lobby-ap at Branch (Meraki Example) is degraded (was up).
  Meraki reports: High packet loss on the wireless uplink". It is the message
  the notification channels send.
- **The alert detail.** **Monitoring > Alerts**, then the alert, shows a
  **What Meraki reports** section: each matching Meraki alert with its
  description, severity, whether it is open or resolved, when it started and
  resolved, the devices it affects and the path that reported it (poll,
  webhook). An alert Plexus heard of only after the availability alert was
  raised is marked **Reported after this alert**; a Meraki alert that
  resolves later shows as resolved.

- **The incident detail.** Each Meraki alert in that section, and the section
  of a Meraki alert's own page, also shows its source (the Meraki organization
  and whether a poll or a webhook delivered it), when it was first and last
  seen and the times Meraki sent, every affected device with its model, the
  readings Meraki sent and an **Open this alert in the Meraki Dashboard** link.
  A link is shown only when it is an https address on a Meraki domain; any
  other is dropped. A person limited to some devices sees only the affected
  devices they can access: the rest are counted ("2 you cannot view") and not
  named, and the free-form readings are withheld while any device is hidden.
  An older alert whose stored detail is small or was cut shows what is left.

A Meraki alert matches when it is of the same organization, about the same
resource and open while the availability alert was (or resolved at most 15
minutes before it was raised):

| The availability alert is about | Meraki alerts that match, best first |
|---|---|
| A device (any product type: appliance, switch, wireless, camera, cellular gateway, sensor) | an alert about that device (its serial); an alert about several devices that lists it; a network-wide alert of its network of the same product type, or of none |
| An uplink or tunnel | an alert about, or listing, a device at either end |
| A site | a network-wide alert of that network; an alert about one of its devices |

When more than one Meraki alert matches equally well, none is called the
cause: the message says "Meraki reports 2 alerts that may explain it" and
names up to three, and the detail lists them all (up to ten). When none
matches, the message is unchanged.

The match changes nothing else: the alert keeps its key, so it is
deduplicated and resolved as before, a muted device or network raises
nothing, and no extra notification is sent when a Meraki alert arrives
later (the detail shows it). An alert that matches no inventory host goes
only to the notification channels, so its message is all it carries. A
user limited to some devices sees only the Meraki alerts raised on devices
they can read.

**Recovery.** When Meraki resolves its alert (a recovery webhook, or a
poll that no longer reports it), the Meraki alert's own monitoring alert is
resolved as `auto-resolved` with a recovery notice, and the availability
alert's detail shows the Meraki alert as **Resolved**. The availability
alert itself is closed as `auto-resolved`, with a recovery notice, when a
later collection sees the device up again.

#### Access point diagnostics

A matched alert about an MR access point adds what the access point shows:

- **Link or power alerts** (the Meraki text names a link, port, Ethernet,
  speed, duplex, PoE or power) add the Ethernet reading from
  `GET /organizations/{organizationId}/wireless/devices/ethernet/statuses`
  (scope `wireless:telemetry:read`): each port's negotiated speed and duplex,
  for example "Port 1: 100 Mbps full duplex", the time Plexus read it, and
  the power Meraki reports: the PoE power mode (`full` or `low`) and whether
  PoE and AC power are connected, for example "Power: FULL (PoE connected,
  AC not connected)". A port at 100 Mbps or less is flagged as a reduced link, but
  the reading is **context**: it says "Meraki does not say this speed caused
  the problem" unless Meraki's own alert is about speed, duplex or
  negotiation, when it says Meraki reports it as a cause.
- **Other wireless alerts** add the access point's state, client count and
  radios turned off from the last topology collection, with its time. No
  extra Meraki call.

The Ethernet read is one paged call (1000 rows a page, following the
`Link` header) per source, shared by every alert and kept for 5 minutes; it
uses the source's rate limit and honors `Retry-After`. If Meraki refuses it
(a key without the scope), the access point is not listed, or the call
fails, the alert detail still shows the Meraki alert and says the reading was
not readable or missing; a failed call is not retried for a minute. After a
failed refresh the last reading is shown marked out of date, for up to 24
hours.

#### Switch port diagnostics

A matched alert about a port of an MS switch adds that port's readings from the
last topology collection, with its time. No extra Meraki call. The port comes
from the alert's own data (`portNum`, `portId` or `port`) or a "port 12" in
its text; an alert that names no port shows no port readings, and the
switch's other ports are never listed. Only the readings that bear on the
alert are shown:

- **CRC, FCS, error or discard alerts**: the port's errors.
- **Port up/down or link alerts**: whether the port is enabled and its link
  status.
- **Speed, duplex or negotiation alerts**: the port's speed, duplex and
  configured negotiation.
- **PoE or power alerts**: whether PoE is enabled on the port.

The live columns (link, speed, duplex, errors) exist only when the source
collects port statuses (`GET /devices/{serial}/switch/ports/statuses`, one call
per switch, off by default); without them only the port settings are shown and
the detail says so.

#### Sensor diagnostics

A matched alert about an MT sensor adds what **the Meraki alert itself**
carries about the sensor: its name and serial, the metric (temperature,
humidity, water, door and so on), the reading that tripped it, its unit, the
threshold and the time Meraki observed it. No extra Meraki call.

- The **threshold** is shown only when the alert's condition states one for
  that metric; Plexus never works one out, so otherwise it reads "threshold
  not reported".
- A reading always shows its observation time and is never called the current
  value. It is marked as possibly out of date when the Meraki alert has since
  resolved, when Meraki sent no observation time, or when the reading is more
  than an hour older than the later of the time you view the alert and the
  last time Plexus saw it (an open alert that no new event has refreshed
  therefore ages while you watch).
- An **offline** sensor shows no reading at all (its last value says nothing
  about now); the detail gives the time the Meraki alert started.
- A value, unit or time the alert does not carry reads as not reported, never
  zero.

#### Camera and other device diagnostics

A matched alert about an MV camera, a Systems Manager device or a product
type Plexus does not know yet adds what **the Meraki alert itself** carries:
the device's model, LAN address, MAC address and firmware when the alert's
device row has them, and the plain values of the alert's own data (a webhook's
`alertData`, or an assurance alert's extra fields), for example a motion
zone or a reason. No extra Meraki call. An unknown product type gets the same
generic readings plus its product type as Meraki reports it; it is never
treated as a camera or any other family. The family comes from the product
type Meraki sends; when that is one Plexus does not know, it comes from the
model, so an unknown type whose model starts like a known family's (a `Z`
model reads as an appliance) gets that family's section instead.

- Links (a snapshot link is a credential), secrets, lists and values nested
  more than two levels deep are not shown, and at most eight readings are.
- An alert whose data carries nothing says so ("carries nothing about what
  happened") and points to Dashboard; a value the alert lacks is left out,
  never shown as zero.

**Dashboard details with no API equivalent.** Meraki documents no call that
explains why a camera alert fired, so Plexus cannot show these Dashboard
details: the camera's live view and snapshot, motion and people-count
history, the recorded video around the event, the camera's uplink and
connection quality, and its recent event log. The same holds for the details
of a Systems Manager device and of any type Plexus does not know. Open the
alert's Dashboard link for them. Switch, access point, appliance, cellular
gateway and sensor alerts have their own sections above and the same limit:
only what the documented calls and the alert carry is shown.

#### WAN diagnostics

A matched alert about the WAN of an MX, a Z teleworker gateway or an MG
cellular gateway adds the readings of **the uplink or tunnel the alert names**
from the last topology collection, with its time. No extra Meraki call. The
uplink comes from the alert's own data (`uplink`, `interface` or `wan`) or
"WAN 2" or "cellular" in its text; the VPN peer only from its data
(`peerNetworkId`, `peerNetworkName`, `peerName`). An alert that names no
uplink or peer shows no WAN readings, and an uplink or peer the collection
does not hold is said to be missing: another uplink or peer is never shown in
its place. Only the readings that bear on the alert are shown:

- **Uplink down, up or connectivity alerts**: the uplink's status and address.
- **Failover alerts**: the uplink's status and which uplink carries traffic now.
- **Loss or latency alerts**: the uplink's newest five-minute loss and latency.
- **Signal alerts (MG)**: the cellular uplink's RSRP, RSRQ, signal type and provider.
- **VPN tunnel alerts**: the named peer's reachability and, for a Meraki
  peer, its newest loss and latency. A non-Meraki peer has no statistics.

A value Meraki did not report reads "not reported", never zero. Loss and
latency exist only when the source collects them (off by default).

#### Checked end to end

The whole path was run in the app on invented data, with a stand-in for the
Meraki API: an alert arriving by poll and by webhook, the degraded
availability alert the next collection raises, its message and
notification, the alert detail, and the recovery. What it showed:

- **Access point at 100 Mbps full duplex.** A webhook (sent twice, as a
  retry would be) and a poll both reporting "Ethernet speed degraded" are
  one Meraki alert, seen by both paths, notified once. The degraded alert's
  message ends "Meraki reports: ... Speed: 100 Mbps", and its detail shows
  "Ethernet 0: 100 Mbps full duplex. Meraki reports this link speed as a
  cause.", the read time and the power.
- **Switch port CRC errors (polled).** The degraded alert names the Meraki
  alert; the detail shows port 12, and says that live port status is not
  collected for the source when port statuses are off.
- **Every product family.** Access point, switch, appliance (WAN 2 loss and
  latency), cellular gateway, camera and sensor alerts each matched the
  degraded alert of their device and added their own section; a Systems
  Manager device and a type Plexus does not know got the generic readings on
  the Meraki alert's own page.
- **Unavailable readings.** A key without `wireless:telemetry:read` showed
  "not readable with this source's API key"; an access point missing from
  Meraki's Ethernet list showed "did not list this access point"; a
  cellular gateway with no collected uplink reading said so. The rest of the
  detail still showed.
- **Duplicates and recovery.** A wrong shared secret was refused (401). A
  repeated webhook or poll sent nothing more. "APs came up" closed the
  "APs went down" alert with a recovery notice, and a late retry of the
  down event did not reopen it. A poll that no longer reported the incidents
  resolved them with recovery notices.

Not checked against a live organization: the field names and type IDs come
from Meraki's API reference and webhook sample alerts.

## Scenario A: internal-only deployment (polling only)

Use this when Plexus has no inbound access from the internet. You get every
assurance alert within one poll interval. You do not get the webhook-only
alert types (for example "Settings changed", motion and sensor alerts, or
alert types that are not assurance alerts).

### Requirements

- Outbound HTTPS (TCP 443) from the Plexus host or container to the Meraki
  Dashboard API host of each organization's region. The default is
  `api.meraki.com`; an organization in another region uses that region's host
  (the source's **Base URL**, which must be under `meraki.com`, `meraki.cn`,
  `meraki.in`, `meraki.ca` or `gov-meraki.com`). Meraki can redirect API
  calls to a shard host under the same domain, so allow the domain, not one
  address. If you use an explicit proxy, set `HTTPS_PROXY` for the Plexus
  container.
- A Dashboard API key on each Meraki source. Read-only organization access is
  enough: Plexus only issues GET requests. The key must be able to read the
  organization's assurance alerts (OAuth scope
  `dashboard:general:telemetry:read` if you use an OAuth token).

### Steps

1. Add the Meraki organization under **Topology > Sources > Add Source**
   with its organization ID and API key (see
   [meraki-topology.md](meraki-topology.md#quick-start)). A source with an
   API key is polled automatically.
2. Open **Topology > Sources** as an administrator and expand
   **Meraki alerts**. Check that **Poll assurance alerts** is on and the
   interval suits you (60 seconds by default).
3. Click **Poll Now**. The organization's row shows **Last success** with the
   time, or **Last error** (for example `HTTP 401`).
4. Open **Monitoring > Alerts** and pick **Meraki** in **Source**: active
   alerts are listed under **Meraki alerts**, below the list.

### Tuning the interval against the API budget

Meraki allows 10 requests per second per organization, shared by every
application that uses the organization's API keys (with a short burst
allowance), and 100 requests per second per source IP. A request over the
limit gets HTTP 429 with `Retry-After`, which the Plexus client honours.

The alert poll costs one request per organization per interval: at the
default 60 seconds that is about 0.02 requests per second, far below the
budget. The interval can be set from 30 seconds to one hour. The heavy
topology collection (hourly by default) and a compliance scan share the
same budget: Plexus takes the requests of all three from one schedule per
organization, so the poll waits its turn while one of them runs. Other
tools that use the organization's API also count, so keep the poll interval
at 60 seconds or more unless you need faster detection.

A source that fails (401 or 403: the key is wrong or lacks access; 404: the
key cannot see the organization or the assurance endpoint is not available to
it; a timeout) is backed off: retried after two intervals, then four, and so
on, at most hourly for 401/403/404 and every ten minutes for other errors.
Other organizations keep being polled. **Poll Now** ignores the back-off.

## Scenario B: internet-reachable deployment (webhook and polling)

Use this when Meraki can reach Plexus over HTTPS. Webhooks add the alert
types that are not assurance alerts and usually arrive faster; keep polling on
as a backstop for missed or disabled webhook deliveries.

### 1. Set the shared secret in Plexus

1. In **Topology > Sources**, expand **Meraki alerts**.
2. Click **Generate** (or type a secret of 16 to 256 printable characters)
   and copy it with the copy button. The secret is stored encrypted and is
   never shown again.
3. Click **Set Secret**. The receiver turns on and **Copy URL** gives the
   receiver URL (`https://<this host>/api/webhooks/meraki`). The URL is built
   from the address your browser uses; if that is an internal name, replace
   the host with the public one Meraki will use.

Until a secret is set the receiver answers 404, the same as a path that does
not exist.

### 2. Create the HTTP server in the Meraki dashboard

In each network that should send alerts (or in its configuration template,
see [Scenario D](#scenario-d-many-networks-organizations-and-templates)):

1. Go to **Network-wide > Configure > Alerts**.
2. Under **Webhooks**, add an HTTP server:
   - **Name**: for example `Plexus`;
   - **URL**: the public receiver URL from step 1;
   - **Shared secret**: the secret from step 1;
   - **Payload template**: the default Meraki JSON template. Plexus reads the
     standard fields (`organizationId`, `networkId`, `deviceSerial`,
     `alertTypeId`, `alertLevel`, `occurredAt`, `alertData`) and the
     `sharedSecret` field in the body; a custom template that drops these
     fields or moves the secret into a header is not accepted.
3. Use **Send test webhook**. Meraki reports "Webhook test was successful!"
   and Plexus shows the time under **Last test webhook** (and **Last
   delivery**). A test delivery never creates an alert.
4. Choose the alerts: add the HTTP server as a recipient under **Default
   recipients** (every alert type you turn on) or on individual alert types,
   and turn on the alert types you want (device went down, uplink failover,
   VPN connectivity change, and so on). Alerts with a threshold ("offline for
   more than N minutes") are sent when the threshold passes.
5. Save.

### 3. TLS

Meraki only delivers webhooks to HTTPS URLs with a certificate from a
publicly trusted certificate authority. A self-signed certificate or one from
an internal CA is rejected. The receiver must answer within two seconds;
Plexus checks the secret and answers before it does the alert work. Meraki
retries a failed delivery up to two times (three attempts in all), and
disables an HTTP server whose deliveries keep failing (more than 100 failed
attempts in 24 hours) and emails the organization's administrators.

### 4. Expose only the receiver (nginx)

Do not expose the Plexus web UI to the internet. The bundled
`deploy/nginx.conf` serves everything on 443 for the internal audience. Add a
second, public listener that serves only the receiver path, on its own public
address or port with its own publicly trusted certificate, and keep the
firewall closing everything else (see `deploy/FIREWALL.md`):

```nginx
# deploy/nginx.conf is included in the http context (conf.d), so the zone can
# be declared at the top of the file.
limit_req_zone $binary_remote_addr zone=meraki_webhook:1m rate=20r/s;

server {
    # A public address (or a dedicated port) used for nothing else.
    listen 203.0.113.10:443 ssl;
    server_name hooks.example.com;

    ssl_certificate     /etc/nginx/certs/public-fullchain.pem;
    ssl_certificate_key /etc/nginx/certs/public-key.pem;
    ssl_protocols       TLSv1.2 TLSv1.3;
    ssl_ciphers         HIGH:!aNULL:!MD5;

    # Meraki webhook bodies are a few KB; Plexus refuses more than 256 KiB.
    client_max_body_size 256k;

    add_header X-Content-Type-Options nosniff always;
    add_header Strict-Transport-Security "max-age=31536000" always;

    location = /api/webhooks/meraki {
        limit_except POST { deny all; }
        limit_req zone=meraki_webhook burst=100 nodelay;
        # Optional source allowlist, see "Source IP allowlisting":
        # allow 198.51.100.0/24;
        # deny all;
        proxy_pass http://plexus:8080;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        # Overwrite, never append: the sender must not choose its address.
        proxy_set_header X-Forwarded-For $remote_addr;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_http_version 1.1;
        proxy_set_header Connection '';
        proxy_read_timeout 10s;
    }

    # Nothing else is served on the public listener.
    location / {
        return 404;
    }
}
```

Publish the extra address or port in `docker-compose.yml` (for example
`"203.0.113.10:443:443"` next to the existing mappings) and mount the public
certificate next to the internal one. nginx passes the sender's address in
`X-Forwarded-For`, and Plexus trusts that header from the nginx container
(`FORWARDED_ALLOW_IPS` in `docker-compose.yml`), so its own rate limit applies
per Meraki source IP.

Plexus also rate limits the receiver itself when API rate limiting is on (the
default): 600 deliveries per rate-limit window (60 seconds by default) per
source IP, counted separately from the anonymous API limit so a burst of
alerts is not rejected.

### 5. Verify

- **Send test webhook** in Meraki sets **Last test webhook** in Plexus.
- Unplug a lab access point (or wait for a real alert): the alert appears
  under **Monitoring > Alerts** (Source **Meraki**) in **Meraki alerts** with **Via**
  `webhook`, and later `poll, webhook` when the poll sees it too.

## Scenario C: internal deployment that still wants push

Plexus stays internal, and something else that Meraki can reach forwards the
webhook path to it. Whatever you choose, forward only `POST
/api/webhooks/meraki`, keep the body limit, terminate TLS with a publicly
trusted certificate at the edge, and leave the shared secret check to Plexus
(the edge cannot verify it).

### Option 1: reverse proxy in a DMZ

A reverse proxy (nginx, HAProxy, a web application firewall) in the DMZ
accepts HTTPS from the internet and forwards the one path to Plexus over the
internal network.

1. Give the proxy a public name and a publicly trusted certificate.
2. Use the `location = /api/webhooks/meraki` block from Scenario B, with
   `proxy_pass` pointing at the internal Plexus address over HTTPS
   (`proxy_pass https://plexus.internal.example.com;`) and
   `proxy_ssl_verify on` with your internal CA.
3. Allow only the proxy to reach Plexus on 443 from the DMZ, and only the
   proxy's public listener to be reachable from the internet.
4. Have the proxy set `X-Forwarded-For` to the sender's address, and have
   the Plexus nginx restore it with `set_real_ip_from <proxy address>` and
   `real_ip_header X-Forwarded-For` (see "Behind another load balancer" in
   `deploy/DEPLOYMENT.md`), so the per-source-IP rate limit sees Meraki's
   addresses rather than the proxy's.

Trade-offs: the most control and no third party in the path; needs a DMZ, a
public certificate and a firewall change.

### Option 2: outbound-only tunnel

A tunnel agent next to Plexus opens an outbound connection to a tunnel
provider, which gives you a public HTTPS hostname and forwards requests back
through the tunnel (for example Cloudflare Tunnel or ngrok). No inbound
firewall rule is needed.

1. Run the agent on a host that can reach Plexus.
2. Route only the path `/api/webhooks/meraki` to Plexus; answer 404 for
   everything else (most providers support path rules).
3. Use the provider's public hostname as the Meraki HTTP server URL.

Trade-offs: quick and needs no inbound port; the provider terminates TLS and
sees the payloads (including the shared secret), and Plexus depends on the
provider's availability. Restrict the tunnel to the one path and keep the
agent's credentials as carefully as any other secret.

### Option 3: cloud relay

A small function in a cloud account you control (for example AWS Lambda
behind API Gateway, or Azure Functions) receives the webhook and forwards it
to Plexus over a private connection you already have (site-to-site VPN,
Direct Connect, ExpressRoute).

1. Expose the function on HTTPS with the provider's certificate.
2. Forward the body unchanged, with `Content-Type: application/json`, to
   `https://<internal plexus>/api/webhooks/meraki` over the private link.
3. Return the status Plexus returns, within two seconds.

Trade-offs: no public address on your network; you run and secure another
component, and deliveries fail while the private link is down (Meraki retries
twice, and polling still covers assurance alerts).

## Scenario D: many networks, organizations and templates

- **One receiver for everything.** Every network and organization uses the
  same receiver URL and the same shared secret. Plexus maps each delivery's
  `organizationId` to the Meraki source with that organization ID. A
  delivery for an organization with no source is acknowledged, counted
  (**for organizations with no source here**) and ignored; its content is
  not logged.
- **Configuration templates.** Networks bound to a configuration template
  take their alert settings from the template. Configure the HTTP server and
  recipients once in the template (**Organization > Configuration templates**,
  then the template's **Network-wide > Alerts**) instead of per network.
- **Many unbound networks.** The HTTP server and alert recipients are
  per-network settings in Meraki. Set them network by network in the
  dashboard, or script them with the Dashboard API (`networks/{networkId}/
  webhooks/httpServers` and `networks/{networkId}/alerts/settings`) using a
  key with write access that you run yourself. Plexus does not do this: its
  key is read-only by design.
- **Webhook-only organizations.** A source with an organization ID but no API
  key receives webhooks and is never polled. To stop polling a source that
  has a key, untick it in the **Poll** column of **Meraki alerts**; its
  webhooks are still accepted. To stop its webhooks, remove the HTTP server
  in Meraki.
- **Both paths together.** Keep polling on when webhooks are set up: it
  catches alerts whose deliveries failed, closes alerts that the webhook path
  has no recovery event for (when the poll also reported them), and costs one
  call per organization per interval. Deduplication keeps it to one Plexus
  alert and one notification.

## Security model

- **Shared secret in the body, not a signature.** Meraki puts the shared
  secret in the JSON body (`sharedSecret`); it does not sign the payload. The
  secret is what authenticates a delivery, so it only protects the receiver
  if TLS protects it in transit: use HTTPS end to end.
- **Comparison.** Plexus compares the secret with `hmac.compare_digest`
  (constant time). A wrong or missing secret gets `401 {"detail":
  "Unauthorized"}`, with no hint which part was wrong.
- **Storage.** The secret is encrypted at rest with the same key that
  encrypts Meraki API keys (`routes.crypto`), is never logged, and is never
  returned by the API; the settings only say `webhook_secret_configured`.
- **Hidden until configured.** With no secret, or with the receiver turned
  off, `POST /api/webhooks/meraki` answers `404 {"detail": "Not Found"}`, the
  same as a path that does not exist.
- **No session, no CSRF, only this path.** The receiver is exempt from
  session authentication and CSRF by exact path (`WEBHOOK_PATHS` in
  `netcontrol/app.py`); every other API path keeps both.
- **Input limits.** JSON only (`415` otherwise), at most 256 KiB (`413`), a
  JSON object (`400` otherwise), and a per-source-IP rate limit (`429`).
- **Rotating the secret.**
  1. Generate a new secret in Plexus and copy it, but do not save yet.
  2. In Meraki, update the HTTP server's shared secret in every network or
     template that uses it.
  3. Save the new secret in Plexus (**Rotate Secret**).
  Deliveries sent between steps 2 and 3 are rejected with 401; Meraki retries
  them twice, and polling covers the assurance alerts meanwhile. Keep the gap
  short, or do it in a quiet period.
- **Turning it off.** **Turn Off** keeps the secret but answers 404; **Clear
  Secret** removes it. Remove the HTTP server in Meraki as well, or Meraki
  will disable it after repeated failures.
- **Source IP allowlisting.** Meraki's webhook documentation asks receivers
  to allow Meraki's IP ranges through their firewall but does not list the
  ranges on that page. The Meraki dashboard's **Help > Firewall info** page
  lists the cloud address ranges for your organization; confirm with that
  page (or Cisco Meraki support) which ranges deliver webhooks in your region
  before you rely on an allowlist, and re-check it when Meraki announces
  changes. An allowlist is defence in depth on top of the shared secret, not
  a replacement.
- **What is logged.** Failures are logged with the exception type only.
  Rejected deliveries and deliveries for unknown organizations are counted,
  not logged with their content. The payload, the secret and the API key are
  never logged. Settings changes are audited (`monitoring` /
  `meraki_alerts.settings_updated`, with `secret=set|rotated|cleared|unchanged`
  but never the secret), and so is **Poll Now** (`meraki_alerts.polled`).

## Settings reference

Stored in the `meraki_alerts` auth setting; changed under **Topology >
Sources > Meraki alerts** or with `PUT /api/monitoring/meraki-alerts/settings`
(administrators only).

| Setting | Default | Meaning |
|---|---|---|
| `poll_enabled` | `true` | Poll the assurance alerts of every Meraki source with an API key |
| `interval_seconds` | `60` | Seconds between polls, 30 to 3600 |
| `excluded_sources` | `[]` | Source ids that are not polled (their webhooks are still accepted) |
| `webhook_enabled` | `false` | Receiver on; it also needs a secret, and setting a secret turns it on |
| `webhook_secret` | not set | Write-only shared secret, 16 to 256 printable characters, stored encrypted |
| `webhook_open_ttl_hours` | `24` | A webhook-only alert with no event for this long is resolved (1 to 720) |

Status, shown in the same panel and returned by the settings API: last poll
time and result, per-source last success and last error, last delivery, last
test webhook, accepted and rejected deliveries, deliveries for unknown
organizations, last processing error.

Retention: resolved alerts older than the monitoring retention
(`retention_days`, **Settings > Monitoring**) are deleted by the monitoring
retention cleanup.

## API

See the "Meraki alerts" section of [api-reference.md](api-reference.md) and
`AUTHORIZATION_MATRIX.md`:

- `GET /api/monitoring/meraki-alerts` (monitoring feature)
- `GET` / `PUT /api/monitoring/meraki-alerts/settings` (admin)
- `POST /api/monitoring/meraki-alerts/poll` (admin)
- `GET /api/admin/outage-sources`, `PUT /api/admin/outage-sources/{source}`,
  `POST /api/admin/outage-sources/{source}/test`
  (admin; [outside outage sources](#outside-outage-sources))
- `POST /api/webhooks/meraki` (Meraki only, shared secret)

## Troubleshooting

**Nothing arrives by polling.** Check the organization's row under **Meraki
alerts**: no row means the source has no organization ID, is a demo entry or
is not a Meraki source. **Last error** `no API key`, `HTTP 401` or `HTTP 403`
means the key is missing, wrong or lacks access to the organization;
`HTTP 404` means the key cannot see the organization (check the organization
ID) or the assurance alerts endpoint is not available to it; `Meraki API
unreachable` means the outbound HTTPS path is blocked (Scenario A
requirements). Fix it and click **Poll Now**, which skips the back-off. An
organization with no active assurance alerts lists nothing, which is normal.

**Nothing arrives by webhook.** Use **Send test webhook** in Meraki, then
look at **Last test webhook** and **Last delivery**:

- neither changes: the delivery does not reach Plexus. Check DNS, the public
  certificate (it must be publicly trusted), the firewall and the proxy path;
  `curl -i -X POST https://<public host>/api/webhooks/meraki -H
  'Content-Type: application/json' -d '{}'` from outside should return 401
  (receiver on) or 404 (receiver off), never a timeout;
- **rejected (wrong secret)** goes up: the secret in Meraki and in Plexus
  differ. Set them again;
- **for organizations with no source here** goes up: add the organization as
  a Meraki source with its organization ID;
- the test works but real alerts do not come: the HTTP server is not a
  recipient of those alert types, or the alert types are not turned on in
  that network (or its template).

**404 from the receiver.** No secret is set, or the receiver is turned off.
Set the secret or click **Turn On**. A proxy that answers 404 for the path
also looks like this; check the proxy's access log.

**401 from the receiver.** Wrong or missing `sharedSecret`. A custom payload
template that does not include the secret in the body always gets 401; use the
default template.

**Duplicate notifications.** Expected for one case: an alert type that the
poll and the webhook name differently and that is not in the equivalence
list (see [Deduplication](#deduplication)), or an uplink or tunnel failure
reported by both a Meraki alert and the hourly availability tracker. Both
alerts carry their alert type, so a notification rule can drop one of them.
If the same alert keeps notifying, check whether it resolves and reopens
(**Show resolved**): each new occurrence after a resolve is notified.

**A device I muted still shows.** A muted device is left off the Dashboard
and sends no notifications, but stays listed under **Monitoring >
Availability & SLA > Integrations** with a **Muted** badge, by design, so a mute never hides
something without a trace. Its Meraki alerts are hidden unless **Show muted**
is ticked.

**A removed device is still listed.** A device with no open Meraki alert
when it was removed waits for the next topology collection (hourly by
default; **Collect Now** in the Sources dialog does it at once).

**Rate limiting.** Repeated `HTTP 429` in **Last error** means the
organization's API budget is used up by Plexus's collection and other tools
together: raise `interval_seconds`, or the topology collection interval, or
find the other consumer. A `429` from the receiver means one source IP sent
more than 600 deliveries in one rate-limit window; Meraki retries, and the
limit is reset after the window.

**Clock and time zones.** Plexus stores and shows times as UTC
(`YYYY-MM-DD HH:MM:SS`) and converts Meraki's ISO 8601 times (`occurredAt`,
`startedAt`, `resolvedAt`), which carry a zone, to UTC. A wrong clock on the
Plexus host makes `last_seen` and the 24-hour webhook expiry wrong, and can
stop a resolved alert from reopening on a new occurrence (a new occurrence
reopens only when it started after the stored resolve time). Keep the host on
NTP.

## Limitations

- **Equivalent types.** Cross-path deduplication merges the device-down
  family only. Other alert types merge only when both paths use the same type
  name after the state word is removed. Meraki publishes the webhook alert
  types per organization (`GET /organizations/{organizationId}/webhooks/
  alertTypes`) and the assurance types in its API reference; more
  equivalences can be added to `CONDITION_ALIASES` in
  `netcontrol/integrations/meraki/alerts.py` as they are confirmed.
- **Webhook recoveries.** Many webhook alert types have no recovery event.
  They stay open until a recovery-looking event of the same condition, a poll
  that reported them and no longer does, or the 24-hour expiry.
- **Test webhook detection.** Meraki does not document the test payload.
  Plexus treats a delivery as a test when its `alertId` is all zeros, its
  `alertData` has `"test": true`, or its type says "test"; any other test
  delivery is processed like a real alert (and expires after 24 hours).
  **Last delivery** shows any accepted delivery either way.
- **One subject per alert.** An assurance alert that names several devices is
  recorded against the first one (lowest `order`); the count is kept in the
  record's detail.
- **Evidence is kept across deliveries.** While an alert stays open, what the poll
  and the webhook each know is merged into its detail: an update that leaves a
  field empty never erases it, a repeated delivery changes nothing, and each
  further affected device is added. A reopened alert starts again from its own
  delivery and keeps nothing of the earlier one. When both paths report a
  different value for one field, the latest delivery's value is shown.
- **Info alerts are not notified.** They are listed only.
- **Two notices for one problem.** Apart from the device-down family, a
  Meraki alert and the degraded availability alert of the same device are
  both notified (see [Overlap](#overlap-with-the-hourly-availability-alerts)).
- **Fast removal needs an alert.** Only a removed device that had an open
  alert the poll reported is removed within a minute; any other removed
  device, network or tunnel is removed at the next collection.
- **Uplink and tunnel overlap** with the hourly availability alerts is not
  suppressed (see [Overlap with the hourly availability
  alerts](#overlap-with-the-hourly-availability-alerts)).
- **Device availability history.** The poll does not call
  `devices/availabilities/changeHistory`. Device online and offline history is
  already recorded by the availability tracker from every collection, and the
  assurance `unreachable` alert already reports a device that goes down, so
  the second call per organization per poll would add little; it is a
  candidate if per-minute availability history is wanted.
- **Other vendors.** Near-real-time alert ingestion exists for Meraki only;
  see [vendor-monitoring-coverage.md](vendor-monitoring-coverage.md#vendor-alert-feeds).
