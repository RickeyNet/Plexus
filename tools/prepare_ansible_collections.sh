#!/bin/sh
# Both images use the same reviewed arubanetworks.aoscx 4.4.0 SSH helper,
# whether the collection came from Galaxy or the pinned Git fallback.
# Keep commands and config on the existing network_cli socket. The
# --installed check verifies the resulting digest and absence of setup.
set -eu
cd /usr/share/ansible/collections/ansible_collections/arubanetworks/aoscx/plugins/module_utils
sed -i -e '/^from .*\.aoscx_ztp import /,/^$/d' \
       -e '/^_DEVICE_ZTP = False$/d' \
       -e '/^    connection = Connection(module\._socket_path)$/,/^    return connection$/c\    return Connection(module._socket_path)  # Plexus: use only the configured session.' \
       aoscx.py
rm aoscx_ztp.py
