#!/usr/bin/env bash
# The signing key, trusted key and Docker client stay on the host.
set -euo pipefail
exec /usr/bin/python3 -I "$(dirname "$0")/plexus-environment.py" "$@"
