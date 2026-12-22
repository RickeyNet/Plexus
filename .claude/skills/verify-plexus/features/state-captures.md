# State captures: before and after a change

**Change > Changes > State Captures** (`/change-management/state`) and the
**State Before and After** section of a deployment's **Details**. User guide:
`docs/deployments.md` "State before and after". Source:
`src/pages/StateCaptures/`, `src/pages/Deployments/DeploymentStateSection.tsx`,
backend `netcontrol/routes/state_captures.py`, `netcontrol/device_state.py`.

## Sub-features

- List: a checkbox per capture, **Compare Captures** (exactly two ticked),
  **+ Capture State**, **View Capture**.
- `?capture=<id>` one capture; `?capture=<earlier>&compare=<later>` two.
- **New Deployment > State checks**: the switch and five limits.

## A device to answer

As in [show-commands.md](show-commands.md): a `paramiko` server behind a
wrapped `netmiko.ConnectHandler`, and the owner of "Default SSH". It must also
take `configure terminal` (prompt `demo-sw(config)#`), `end` and `exit`,
answer `show running-config`, `show ip route`, `show ip ospf neighbor`,
`show interfaces description`, `show ip arp`, and stop listing its OSPF
neighbor once it was sent `ntp server`.

## Journey

```bash
MSYS_NO_PATHCONV=1 .venv/Scripts/python.exe .claude/skills/verify-plexus/drive.py run --ui <ui> --name state-deploy \
  --goto /change-management/deployments --click-text "New Deployment" --wait-text "State checks" \
  --fill-label "Name=New NTP server" --fill-label "Inventory Group=WAN Routers" --fill-label "Credential=Default SSH" \
  --fill "[role=dialog] textarea[id\$=commands]=ntp server 192.0.2.123" --click "button[type=submit]" --wait-text "State Before and After" \
  --goto /change-management/deployments --click-text "Execute" --click "[role=dialog] .btn-primary, [role=alertdialog] .btn-primary" \
  --wait-text "Pre-checks passed" --shot stream
```

About two minutes later (the checks, then 60 seconds) the status is
`verification failed`:

```bash
MSYS_NO_PATHCONV=1 .venv/Scripts/python.exe .claude/skills/verify-plexus/drive.py run --ui <ui> --name state-details \
  --goto "/change-management/deployments?deployment=1" --wait-text "State changed on 2 of 2" --wait-text "Routing neighbors lost (1, limit 0)" --shot details
```

## Gotchas

- The progress window closes its stream when the deployment completes: the
  verification is read in **Details**.
