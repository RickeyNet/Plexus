# Diagnosis runbooks

A diagnosis runbook is a list of up to 15 steps that look for the cause of a
problem on a device. Each step reads one thing, and its result says which step
comes next or which finding ends the run. A run ends with one finding.

It only reads. A step cannot change a device: show commands must be on the
allow list of the device type, and there is no step for configuration.

## Where it is and what you need

Open **Change > Delegator > Diagnosis**. Seeing runbooks needs the `jobs`
feature; creating and saving them needs **Modify** on it (`jobs.write`).
Without it, and on a built-in runbook, **View** opens the runbook read only.

The page lists, creates and edits runbooks. A runbook cannot yet be deleted
from a page; that is done through the [API](#api).

## Built-in runbooks

Plexus comes with these runbooks, marked **Built in**. They are added when
Plexus starts, on a new or an existing server, and a later release may change
them. They cannot be edited or deleted: choose **Copy** to start your own from
one. None starts by itself; to have one [start on an
alert](#starting-a-runbook-when-an-alert-is-raised), choose **Set Alerts**
beside it, type the alerts and **Save Alerts**. A later release leaves those
alerts in place, and a copy starts with them too.

| Runbook | What it does | Device types |
|---|---|---|
| **Device down** | Pings the device and tries to sign in; reads version, uptime and log | All below |
| **Interface errors** | Reads the error counters of the interfaces, their state and the log | A |
| **BGP neighbor lost** | Checks that a BGP neighbor is up; reads neighbors, interfaces, routes and log | A, Fortinet, Palo Alto |
| **OSPF neighbor lost** | The same for OSPF | A, Fortinet, Palo Alto, B, Netgear |
| **High CPU** | Checks the polled CPU value (80% or more); reads processes and log | All below |
| **High packet loss** | Pings, checks the polled packet loss (5% or more); reads error counters, interfaces and CPU | All below |
| **Path broken** | Reads the chosen path test; when it did not reach its target, pings the first silent hop of that run from Plexus | All below |

- **A**: Cisco IOS, IOS-XE, IOS-XR, NX-OS, ASA and FTD, Juniper Junos, Arista
  EOS, Aruba AOS-CX.
- **B**: ArubaOS-Switch and ProCurve.
- **All below**: A, B, Fortinet, Palo Alto and Netgear ProSAFE.

Fortinet and Palo Alto have no log command to read, and Fortinet, Palo Alto, B
and Netgear none for the error counters of every interface, so those parts are
left out on them. The neighbor runbooks cannot tell which neighbor you lost:
when some are up, compare the output with the one you expected.

## Running a runbook

A device page and the page of an alert about a device have a **Diagnosis**
section (with the `jobs` feature). Choose a **Runbook** (only those for the
device's type are offered) and **Run Diagnosis**. A runbook that signs in to
the device asks for the **Credential**; one that checks a path test asks which
**Path test** (this needs the `monitoring` feature). Run the path test first:
the diagnosis reads its newest run of the last 15 minutes.

The run is shown with its finding on top and its steps below, filling in while
it goes on: **Passed**, **Failed**, **Not read**, **Skipped**, **Running** or
**Waiting**. **View Output** shows what a show command step read, with secrets
masked. **View Path** on a path test step shows the stored run it read: its
result and hops, with a hop's inventory name only for a device you can see. It
needs the `monitoring` feature, and an old run may no longer be stored. Closing
the page does not stop a run.

- If the runbook is already running on the device, you are shown that run and
  who started it.
- **Cancel Run** is for the person who started it and for admins.
- Check steps share a limit of 8 sessions at once with
  [running state checks](monitoring.md#running-state-checks). Over it, a step
  stays **Running** until a session is free; the wait counts toward the 10
  minutes a run may take.
- A run cut off by a restart of Plexus ends as **Interrupted**, also after a
  crash, and you can start it again at once. A run another Plexus server on the
  same database is working on goes on. If the crashed server is not started
  again, or the database has not yet noticed that it is gone, its run ends once
  there was no sign of it for 10 minutes.
- Earlier runs on the device are listed underneath; **View** opens one. An
  alert page marks the runs started for that alert, and puts a finding on top
  only for such a run, one going on, or one you open.

Running and cancelling need **Modify** on `jobs` (`jobs.write`) and on the
device. Without it you can read the runs and their results.

## Starting a runbook when an alert is raised

A runbook can take its evidence while the problem is still there. Two things
are needed, and both are off until you set them:

1. The runbook names the alerts that start it, in **Start on alerts** (on a
   built-in runbook, **Set Alerts**): alert
   rule names, metrics (such as `host_unreachable`) or alert types (such as
   `threshold`), separated by commas. At most 20.
2. An admin turns on **Run diagnosis runbooks when an alert is raised** under
   **Settings > Monitoring** (`diagnosis_on_alert_raise`).

A new alert about an inventory device then starts each runbook that names it
and fits the device's type. The finding shows in the **Diagnosis** section of
the alert's page. A repeat of an alert that is still open starts nothing.
If the alert is acknowledged, cleared or resolved while a run is waiting,
Plexus drops that request, even if the same alert reopens before its turn.

The rules are those of the alert's show commands:

- A runbook that signs in uses the **service credential**, and only for a
  device whose address is confirmed. Set up the credential first.
- At most 4 such runs at a time and 50 waiting, and 3 per device in 10
  minutes, counted apart from the show commands.

A run that is not made is kept on the alert as **Not run**, with the reason:
alerts of the device are suppressed (or it is in a maintenance window), there
were too many alerts at once, the runbook was already running on the device,
Plexus could not sign in, the runbook checks a path test and the alert is
not about one, or Plexus was stopping while the run still waited for its turn.
A crash leaves no record of the runs that were waiting.

## Proposed fixes

To suggest a saved job for a finding, open **Delegator > Fixes > New fix**.
Choose a reviewed job, set **Propose when** to **A diagnosis finds a cause**
and select the runbook version and finding. [Preview and enable the rule](jobs.md#proposed-fixes).
The code identifies the finding; changing
the wording never supplies job inputs. A completed run can show the proposal
below its finding. A run linked to an alert must still refer to the same
open occurrence. Skipped, interrupted, cancelled or unread checks cannot
propose a fix. Runbook steps remain read-only.

## Creating or editing a runbook

Choose **+ New Runbook**, or **Edit** beside one.

| Field | What it is |
|---|---|
| **Name**, **Description** | Shown in the list |
| **Device types** | The devices the runbook is for |
| **Start on alerts** | Optional: the alerts that [start it](#starting-a-runbook-when-an-alert-is-raised) |
| **Findings** | What a run can end with: a short code, such as `interface_down`, and a sentence a person reads. The codes `cancelled`, `interrupted` and `skipped` are used by Plexus |
| **Default finding** | Used when the steps run out |
| **Steps** | Run from the top, in the order shown |

**+ Add Step** adds a step at the end. **Up** and **Down** move one, and
**Remove** takes it out.

## Steps

| What it does | What you fill in | Result |
|---|---|---|
| Read show commands | Topics, such as CPU or BGP, read with each device type's own commands, and/or commands, one per line. Up to 5 commands per step | Passes when they were read; it never fails |
| Check the running state | Routing neighbors, active gateway, a route or the matching lines of a show command, and the value expected | Passes or fails |
| Check a polled value | A value from the newest poll and what it should be. Nothing is sent to the device | Passes or fails |
| Ping | The device, or the first silent hop of the path test (only after a step that reads the path test) | Passes or fails |
| Read the path test | Nothing. The path test is chosen when the run starts | Passes when its newest run reached the target |

A step that could not be read (no sign-in, no answer, a result too old) is
neither passed nor failed. A runbook sends at most 20 commands in all.

## Where each result leads

Each step has three choices: **If it passes**, **If it fails** and **If it
cannot be read**. Each one goes to the next step, goes to a later step, or
ends the run with a finding. A run never goes back to an earlier step.

A choice stays with its step or finding when you move steps or rename a code.
If you move the target above the step that leads to it, or remove it, the
choice says so; pick another before saving.

## Saving

Nothing is stored until you choose **Save Runbook** or **Create Runbook**.
When Plexus refuses a save, the reason is shown at the step it is about, or at
the top when it is about the whole runbook, and what you typed stays.

If someone else saved the same runbook after you opened it, your save is
refused. Close the runbook and open it again to see their version; your changes
are not merged. Closing with unsaved changes asks first. Reloading the page
loses them.

A run already going on keeps the steps it started with.

## API

See [API reference](api-reference.md).

```
GET    /api/diagnosis/runbooks?device_type=
GET    /api/diagnosis/runbooks/{id}
POST   /api/diagnosis/runbooks
PUT    /api/diagnosis/runbooks/{id}
PUT    /api/diagnosis/runbooks/{id}/on-alerts
DELETE /api/diagnosis/runbooks/{id}
POST   /api/diagnosis/runs
GET    /api/diagnosis/runs?host_id=&alert_id=
GET    /api/diagnosis/runs/{id}
POST   /api/diagnosis/runs/{id}/cancel
```

`on-alerts` takes `on_alerts` (a list of names; empty stops it starting) and,
optionally, the `version` you read. It works on built-in runbooks too.

Only the runbook's creator or an admin may delete it.
