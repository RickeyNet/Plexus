# App Monitoring - Home Assistant and Jellyfin

An **application probe** (probe type `app`) checks a self-hosted application
through its own HTTP API, without an agent on its host. It is a synthetic
probe like the HTTP, TCP, DNS and ICMP ones (see
[service-monitoring.md](service-monitoring.md)): the same schedule, checks
and daily rollups, the same down, slow and certificate alerts, and it can be
a member of a service with an SLA. On top of up / down and the response
time it reads the application's version, whether the application reports an
update, and a few health facts.

| Application | Credential | Up when |
|---|---|---|
| Home Assistant | Long-lived access token (required) | `GET /api/` answers `200` with its `message`, and the core is not stopping or stopped |
| Jellyfin | API key (optional) | `GET /health` answers `200`, and the server is not shutting down (read only with a key) |

## Adding one

1. **Monitoring > Probes > + Add probe**, type **Application**.
2. Pick the application and enter its **base URL**, the address the
   application answers on, with scheme and port:
   `https://ha.example.com:8123`, `http://media.example.com:8096`. No path
   query; a trailing `/` is dropped. Redirects are not followed, so use the
   address the API answers on directly (a reverse proxy that redirects
   `http` to `https` needs the `https` URL). Over `http` the credential
   crosses the network unencrypted: use `https` where the application
   offers it.
3. Enter the credential (below), and **Test** it: the result shows what was
   read, and nothing is saved.
4. Optionally link it to an inventory host: its alerts are raised on that
   host and it follows that host's permissions.

### Home Assistant: a long-lived access token

In Home Assistant, open your user profile (the name at the bottom of the
sidebar), the **Security** tab, **Long-lived access tokens**, **Create
token**. Copy it at once: Home Assistant shows it only then. The token acts
as the user who created it, so a dedicated non-administrator user is
enough: everything Plexus reads is readable by any user.

### Jellyfin: an API key (optional)

Without a key, Plexus reads the public endpoints only (up / down, version,
product). With one it also reads whether a restart is pending, whether
the server is shutting down, and the number of active sessions. Create it
in the Jellyfin dashboard under **API Keys**, **+**, with a name such as
`plexus`. Jellyfin API keys have full access: Plexus sends it only to the
probe's own address and only on the reads below.

### How the credential is kept

The token or key is stored encrypted, sent only with the probe's own
requests, and never returned by the API (a probe only says
`has_credential`) nor shown in the form: leave the field blank to keep it.
It is replaced from the check's detail and warnings if an answer echoes it.
A stored credential is not reused when the address, the application or the
TLS verification changes to something weaker: the edit has to send it
again. Jellyfin's key can be removed (**Remove the stored API key**).

## What is read

Every request is a `GET` from the Plexus server, through the outbound
address check (the same allow / deny rules as every other probe), with
redirects off, a size cap on every answer (256 KiB, 1 MiB for a list) and
the probe's timeout for the whole check (at most twice the timeout across
all its requests). Answers are parsed, the few fields below are kept, and
the rest is thrown away; no raw body is stored.

**Home Assistant** (REST API, `Authorization: Bearer <token>`):

| Request | Kept |
|---|---|
| `GET /api/` | Reachability: its status and time are the check's |
| `GET /api/config` | `version`, `state` (`RUNNING`; `NOT_RUNNING`, `STOPPING`, `FINAL_WRITE` or `STOPPED` is a down check) |
| `GET /api/states/update.home_assistant_core_update` | Core update entity: `on` / `off`, `installed_version`, `latest_version`, `skipped_version` |
| `GET /api/states/update.home_assistant_operating_system_update` | The same for Home Assistant OS |
| `GET /api/states/update.home_assistant_supervisor_update` | The same for the Supervisor |

The update entities exist on Home Assistant OS and Supervised installs; an
entity that answers `404` is "not applicable" (a Container or Core install),
never an error, and sets the **Install type** fact. A version skipped in
Home Assistant shows as up to date with the skipped release named.

**Jellyfin**:

| Request | Kept |
|---|---|
| `GET /health` | Reachability: its status and time are the check's (`503` while starting) |
| `GET /System/Info/Public` | `Version`, `ProductName`, `StartupWizardCompleted` |
| `GET /System/Info` (with a key) | `HasPendingRestart`, `IsShuttingDown` (down) |
| `GET /Sessions?activeWithinSeconds=600` (with a key) | The number of sessions only, not who or what |

Jellyfin's key is sent as `Authorization: MediaBrowser Token="<key>"`.

### What is not read

- Home Assistant: `/api/states` (every entity), history, logs, the
  Supervisor API, add-ons, and nothing that changes state.
- Jellyfin: users, libraries, items, activity log, scheduled tasks, plugins.
- Neither application's "update now": Plexus never installs anything.

## Versions, updates and advisories

The version of each probe is a device in **Software**
([software-versions.md](software-versions.md)): `probe:<id>` for Home
Assistant Core (platform `home-assistant`) or the Jellyfin server
(`jellyfin`), and `probe:<id>:os` / `probe:<id>:supervisor` for Home
Assistant OS (`home-assistant-os`) and Supervisor
(`home-assistant-supervisor`). A probe linked to an inventory host follows
that host's permissions there too. The device list refreshes when a check
reads a new version.

**Update available** is shown, not alerted, as OPNsense's pending update
is: on the probe list (a badge), in the probe's results and on the device
in Software (`update <version>`). Home Assistant reports it per component
from its update entities. Jellyfin reports no latest version (its
`HasUpdateAvailable` field is deprecated), so none is shown for it.

Security advisories come from the GitHub repository security advisories of
`home-assistant/core` and `jellyfin/jellyfin`, synced daily when turned on
in Software's settings (off by default, no token needed); only advisories
whose affected range is a plain version range are stored, see
[software-versions.md](software-versions.md#github-advisories-home-assistant-jellyfin).
A matching version opens a software alert as for every other platform.

## Alerts

The probe's own: down after `failures_to_alert` failed checks, slow above
`latency_warn_ms`, the certificate (`https` only) inside `cert_warn_days`,
raised on the server into `monitoring_alerts` (with a host) or the
notification channels, and resolved when they clear. A refused token is a
down check with "the access token was refused (HTTP 401)". A read after the
first that fails (an update entity, `/System/Info`) does not fail the
check: it is listed under the facts as a warning.

## Not confirmed

This was built from the applications' documentation and invented answers;
it has **not been run against a live Home Assistant or Jellyfin**.

- The three Home Assistant update entity ids are the ones the `hassio`
  integration's source derives (device names "Home Assistant Core",
  "Home Assistant Operating System", "Home Assistant Supervisor" and the
  entity name "Update"); no documentation page lists them. An entity the
  user renamed reads as not applicable.
- Jellyfin's `GET /health` is in its monitoring documentation, not in its
  OpenAPI description.
- The `MediaBrowser Token="..."` header form is from the Jellyfin team's
  client guidance; older servers also accept `X-Emby-Token`, which Plexus
  does not send.
