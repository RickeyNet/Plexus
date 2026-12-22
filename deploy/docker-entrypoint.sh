#!/bin/sh

# Ensure firmware storage and the in-app update handoff directory exist.
# Only chown those directories (not all of /app/state) so we do not fail on
# keys/db files in the named volume.
mkdir -p /app/state/software_images /app/state/updates
chown -R plexus:plexus /app/state/software_images 2>/dev/null || true
chown -R plexus:plexus /app/state/updates 2>/dev/null || true

# Outbound HTTPS trust. With a CA certificate in certs/trusted-ca/ (read at
# every start) or deploy/build-ca/ (built into the image), the script writes
# a bundle of the public CAs plus those and prints its path; without one it
# prints nothing and the app trusts the public CAs as before. A bundle named
# in .env is left alone. The script is the image's root-owned copy, run in
# isolated mode: nothing the app user can write runs as root. A failure
# never stops the start. See deploy/FIREWALL.md, section 7d.
if [ -z "${SSL_CERT_FILE:-}" ] && [ -z "${SSL_CERT_DIR:-}" ]; then
    if ca_bundle=$(python -I /usr/local/lib/plexus/trusted_ca.py) && [ -n "$ca_bundle" ]; then
        export SSL_CERT_FILE="$ca_bundle"
    fi
fi

exec gosu plexus "$@"
