# Ansible environments

An environment names an exact version of Ansible together with the collections
and Python packages a playbook needs. A check shows what is installed on the
runner and whether it matches those pins.

## Where it is and what you need

Open **Settings > Ansible Environments** as an administrator. You can save
pins before the [runner service](../deploy/DEPLOYMENT.md#isolated-ansible-runs)
is installed. **Check** needs that service and a local image on its host.

## Add or change an environment

1. Choose **New environment**, or **Copy** to start with another environment's
   pins. **Built-in** follows the release and cannot be edited or deleted.
2. Enter a unique name and an exact Ansible core version, for example `2.22.1`.
   Use a release in the 2.20, 2.21 or 2.22 series.
3. List collections one per line, for example `ansible.utils==6.1.1`. List
   their dependencies too. For Python packages use `name==version`, for
   example `requests==2.34.2`. Leave either list empty if you need none.
4. **Save**. **Edit** makes a new version when pins change. A rename or
   description change keeps the current version and its check. If another
   administrator saved first, reopen the editor to see the newer values.

## Check the image

An offline install includes **Built-in**. For other pins a host administrator
can [import a signed environment file](../deploy/DEPLOYMENT.md#offline-ansible-environments).
Refresh the list after import and check the matching environment.

Choose **Check**. The runner starts a temporary container with no network
and reads Ansible's version, the collection list and installed Python packages.
It does not run a playbook or download packages. The Ansible version and
collection list must match exactly, and each requested Python package must
be present at the pinned version. Dependencies may add other Python packages.
The runner also checks collection manifests and Python package requirements
inside the image. A missing or incompatible dependency fails the check even
when the pins match. The result names the dependency alongside the installed
Ansible version and collections. Update the runner service if the dependency
check is unavailable.

The last completed result names the server when available. The check can
fail even when the pins are valid: the service may be unavailable or the
host may need a [local image registered for the content digest](../deploy/DEPLOYMENT.md#checking-ansible-environments).
Expand **Pinned content** for the digest. Correct the problem and check again.
Checks of different versions cannot overwrite each other's readings.

## Who can do what

Only administrators can see these records or add, copy, edit, check or delete
them. **Delete** asks for confirmation. If a task references the environment,
Plexus names the tasks and keeps the record. Deletion removes the saved
versions and results, not an image managed by the host. A saved job override
does not block deletion. That saved job needs a new choice before it can run.
Job history keeps the environment name and version.

## Limits

Saving pins does not build an image. Before [selecting the environment](jobs.md#choosing-an-ansible-environment)
on a task or saved job, approve the image on the runner host and check it here.
System packages, package sources requiring passwords and multi-file playbooks
are not supported in this form.

## API

See [Ansible environments in the API reference](api-reference.md#ansible-environments).

```text
GET    /api/ansible-environments
POST   /api/ansible-environments
PUT    /api/ansible-environments/{id}
POST   /api/ansible-environments/{id}/check
DELETE /api/ansible-environments/{id}
```
