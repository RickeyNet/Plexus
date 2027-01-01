# Writing a New Playbook

1. Create a file in `playbooks/`, e.g. `playbooks/my_script.py`
2. Subclass `BasePlaybook` and decorate with `@register_playbook`
3. Implement `async def run()` as an async generator yielding `LogEvent`s

```python
from runner import BasePlaybook, LogEvent, register_playbook


@register_playbook
class MyScript(BasePlaybook):
    filename = "my_script.py"
    display_name = "My Automation Script"
    description = "Does something useful"
    tags = ["example"]
    requires_template = False

    async def run(self, hosts, credentials, template_commands=None, dry_run=True):
        yield self.log_info(f"Starting on {len(hosts)} hosts")

        async def run_host(host):
            ip = host["ip_address"]
            yield self.log_info(f"Processing {ip}", host=ip)

            # Your automation logic here
            # Use credentials["username"], credentials["password"]
            # Use template_commands if requires_template = True

            yield self.log_success(f"Finished processing {ip}", host=ip)

        async for event in self.run_hosts_concurrently(hosts, run_host):
            yield event

        yield self.log_success("All done.")
```

   `run_hosts_concurrently` runs `run_host` for several hosts at a time. An
   exception raised in `run_host` fails that host only: it is written to the
   job log as an error line for the host, with the traceback, and the other
   hosts run on. Catch the errors you expect (a device that does not answer
   in time) and yield `self.log_error(..., host=...)` yourself for a
   clearer line.

   Plexus reads each host's result from these events. Use the same `host`
   value in every event of one host:

   - `self.log_error(..., host=...)` marks the host as failed. Put the
     cause in the first line of the message: the summary shows that line.
   - `self.log_success("Finished processing ...", host=...)` marks it as
     finished, unless an error named it.

   The job ends as `success` when no host failed, `partial` when some
   finished and some failed, and `failed` when hosts failed and none
   finished (or `run()` itself raised). The log then ends with a summary
   that Plexus writes: the counts and each failed host with its error. See
   [Running jobs](jobs.md#the-summary-at-the-end-of-the-log).

4. Restart the server - playbooks auto-register on import
5. Register it in the DB via API:
```bash
curl -X POST http://localhost:8080/api/playbooks \
  -H "Content-Type: application/json" \
  -d '{"name": "My Script", "filename": "my_script.py", "description": "...", "tags": ["example"]}'
```

## Run inputs and dry run

A playbook can declare the typed inputs its launch dialog asks for, in code,
as `parameters_schema`. The types and attributes are listed in
[Running jobs](jobs.md#run-inputs); the server checks every value before the
job is queued. A schema saved on the task in the UI overrides the code one.

```python
@register_playbook
class SetDescription(BasePlaybook):
    filename = "set_description.py"
    display_name = "Set Interface Description"
    description = "Sets one interface description"
    tags = ["example"]

    parameters_schema = [
        {"name": "interface", "type": "string", "label": "Interface", "required": True,
         "regex": "[A-Za-z]+[0-9/.]+"},
        {"name": "text", "type": "string", "label": "Description", "max": 200},
        {"name": "peer", "type": "ip", "label": "Peer address"},
        {"name": "target", "type": "host", "label": "Device"},
    ]

    async def run(self, hosts, credentials, template_commands=None, dry_run=True):
        commands = [f"interface {self.inputs['interface']}", f"description {self.inputs.get('text', '')}"]
        if dry_run:
            for cmd in commands:
                yield self.log_info(f"[DRY-RUN] Would apply: {cmd}")
            return
        ...  # push the commands
```

Inside `run()`:

- `self.inputs` (also `self.parameters`) holds the validated values: numbers
  as `int`, yes/no as `bool`, lists as lists, a host as
  `{id, hostname, ip_address, device_type}`, a group as `{id, name}`, and a
  secret as its decrypted value. Secret values are removed from the job log.
- `dry_run` (also `self.dry_run`) is `True` unless the user chose **Run and
  commit**. A dry run must not change any device: read and print what would
  change, but do not call `send_config_set` or `save_config`.
- A playbook that cannot preview sets `supports_dry_run = False` on the
  class. The launch dialog then offers only **Run and commit**, behind a
  confirmation, and the server refuses a dry run of it.

The built-in playbooks that change devices (**Enable NetFlow Export**,
**SNMPv3 Configurator**, **Template Configurator**, **VLAN 1 Remediation**)
all honour `dry_run`; **NTP Compliance Check** only reads.
`tests/test_job_inputs.py` checks that none of them writes in a dry run.

Ansible playbooks receive the inputs as extra vars (`{{ vlan_id }}`) and run
with `--check --diff` in a dry run.

## Outputs for a workflow

A Python playbook can hand named values to the steps that run after it in a
workflow. Declare them as `outputs_schema` and emit one with `self.output`:

```python
    outputs_schema = [
        {"name": "new_version", "type": "string", "label": "Version after the change"},
        {"name": "ports_changed", "type": "integer"},
    ]

    async def run(self, hosts, credentials, template_commands=None, dry_run=True):
        ...
        yield self.output("ports_changed", 12)
```

- Types: `string` (one line, at most 1000 characters), `integer`, `boolean`.
  At most 20 outputs. The names `status`, `job_id`, `hosts_ok`,
  `hosts_failed`, `hosts_skipped`, `devices_ok` and `devices_failed` are the
  job's own and cannot be declared. A declaration that breaks a rule gives
  the task no outputs.
- A value is for the whole job, not per device. Emitted twice, the last
  value is kept and the log says so. A name that is not declared, a value of
  another type and values over 16 KB together are dropped with a log line.
- The log names an output that was set, not its value.
- Never emit a secret. A value that holds a secret of the job (a secret
  variable, the credential's password or enable secret) is dropped whole: it
  is not stored, shown or passed on.
- The step that reads a value checks it as a typed input of its own task.

A job also hands on which devices finished and which failed, read from the
same events that make the counts: a `success` event with "Finished
processing" and a `host`, and `error` events with a `host`. Name the device
by its hostname or its address in `host`, or a later step cannot run on
"only the devices that finished". Ansible playbooks give these lists and no
declared values.

## Device sessions

The built-in playbooks that change devices open their SSH sessions through
`run_device_session` in `templates/playbooks/_common.py`. It connects with
Netmiko, enters enable mode, runs your work on the device, turns an error
into the device's error line (with the device's last output) and
disconnects.

```python
from templates.playbooks._common import SESSION_INPUTS, DeviceSession, run_device_session


@register_playbook
class SetBanner(BasePlaybook):
    filename = "set_banner.py"
    display_name = "Set Login Banner"
    parameters_schema = [*SESSION_INPUTS]

    async def run(self, hosts, credentials, template_commands=None, dry_run=True):
        async def run_host(host):
            ip, name = host["ip_address"], host.get("hostname", host["ip_address"])

            async def work(session: DeviceSession):
                current = await session.show("show running-config | include banner")
                yield self.log_info(current or "No banner.", host=name)
                if not dry_run:
                    await session.configure(["banner login ^Authorised use only^"])
                    await session.save()
                yield self.log_success(f"Finished processing {name}", host=name)

            async for event in run_device_session(
                self, ip, name, host.get("device_type", "cisco_ios"), credentials, work
            ):
                yield event

        async for event in self.run_hosts_concurrently(hosts, run_host):
            yield event
```

- `session.show(command)` returns the output of a show command,
  `session.configure(lines)` sends configuration lines and returns the
  device's output, `session.save()` writes the configuration to startup.
  Each gives the device the time limits described in
  [Running jobs](jobs.md#device-sessions-of-the-built-in-tasks).
  `session.conn` is the Netmiko connection, for anything else.
- `SESSION_INPUTS` adds **Log the device session** and **Relaxed prompt
  matching** to the launch dialog. `run_device_session` reads them from
  `self.inputs`; leave them out and both stay off.
- While `work` yields nothing for 30 seconds, `run_device_session` adds an
  info line, `Still waiting for <device> to answer`, and repeats it every 30
  seconds until the step ends. Yield a line of your own before a slow step
  (`Saving running config ...`) so the log says which step it is.

## Simulation Mode

When Netmiko is not installed, playbooks that support it (like VLAN 1
Remediation) automatically run in simulation mode with realistic fake
output. This is useful for frontend development and demos.
