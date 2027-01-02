# ──────────────────────────────────────────────────────────────────────────────
# Stage 1: build the React frontend (netcontrol/static/frontend)
# ──────────────────────────────────────────────────────────────────────────────
# Base images are pinned to the multi-arch index digest (the release build is
# multi-platform), so a re-pushed tag cannot change what is built. Dependabot
# (.github/dependabot.yml, docker ecosystem) proposes digest bumps.
FROM node:26-alpine@sha256:454d0b047f8c94058fee4e5c4c05c6ff84eb61989321c334cbb6f343f295a9eb AS frontend-build
# Same layout as the repository: the bundle imports the stylesheet, fonts and
# images from netcontrol/static/{css,fonts,img} by relative path.
WORKDIR /src/netcontrol/static/frontend

# Extra CA certificates the build trusts (deploy/build-ca/*.crt, PEM): the
# root CA of a TLS-inspecting proxy on the build host (Cato, Zscaler, ...)
# that re-signs the registry's certificate. Empty by default; see
# deploy/build-ca/README.txt. Node uses its own bundle, so the files are
# handed to npm through NODE_EXTRA_CA_CERTS only when there are any.
COPY deploy/build-ca/ /build-ca/

# Copy manifests first so the install layer caches across source-only changes.
COPY netcontrol/static/frontend/package.json netcontrol/static/frontend/package-lock.json ./
RUN if ls /build-ca/*.crt >/dev/null 2>&1; then \
        cat /build-ca/*.crt > /build-ca/bundle.pem && export NODE_EXTRA_CA_CERTS=/build-ca/bundle.pem; \
    fi \
    && npm ci --no-audit --no-fund

COPY netcontrol/static/css/ ../css/
COPY netcontrol/static/fonts/ ../fonts/
COPY netcontrol/static/img/ ../img/
COPY netcontrol/static/frontend/ ./
RUN npm run build

# ──────────────────────────────────────────────────────────────────────────────
# Stage 2: runtime image
# ──────────────────────────────────────────────────────────────────────────────
FROM python:3.14-slim@sha256:6d1ef73b35eb9aa9e2e268517bc82e2e8ec7a74dbac397b46c70b020331084d0

ENV PYTHONUNBUFFERED=1
WORKDIR /app

# Extra CA certificates the build trusts (see the frontend stage above). Added
# to the system store, which apt, pip (truststore) and the Pyodide fetch
# (urllib) all read.
COPY deploy/build-ca/ /usr/local/share/ca-certificates/plexus-build/
RUN update-ca-certificates

# System dependencies for python-ldap and pysnmp, and git + ssh for Git data
# sources (docs/git-data-sources.md). The packages of the pinned base image
# are upgraded first, so a Debian security fix released after that image was
# built (the release scan refuses a fixed HIGH or CRITICAL) is in the image.
# Use HTTPS mirrors: the build host blocks outbound plain HTTP (port 80),
# so the default http:// deb.debian.org URIs time out.
RUN sed -i 's|http://deb.debian.org|https://deb.debian.org|g' \
        /etc/apt/sources.list.d/debian.sources 2>/dev/null || \
    sed -i 's|http://deb.debian.org|https://deb.debian.org|g' /etc/apt/sources.list \
    ; apt-get update && apt-get upgrade -y --no-install-recommends \
    && apt-get install -y --no-install-recommends \
    libldap2-dev libsasl2-dev libssl-dev gcc gosu git openssh-client \
    && rm -rf /var/lib/apt/lists/*

# Install from a hashed lock so the image contains exactly what the SBOM
# (built from the same files in CI) declares. requirements*.txt are copied
# only so the locks' "-r requirements.txt" provenance comments resolve.
#
# Cloud Visibility provider SDKs (AWS/Azure/GCP). Off by default for bare
# `docker build`; docker-compose.yml and the CI-published images (edge,
# releases) pass INSTALL_CLOUD_SDKS=true so live cloud collection works.
# With it the image installs requirements-cloud-lock.txt instead: one hashed
# lock of requirements.txt plus requirements-cloud.txt, pinned to the same
# versions as requirements-lock.txt (tools/check_requirements_lock.py).
# Set it to false for a smaller image that never attaches cloud accounts.
#
# pip itself is upgraded from a hashed pin too (requirements-pip.txt), so
# no install in this image takes whatever PyPI serves at build time.
#
# pip is removed once the lock is installed: nothing in the running image
# calls it (an update builds or pulls a new image, which installs its
# packages here), and it is attack surface the image does not need. Its
# vendored copy of setuptools' pkg_resources also made the release scan
# report setuptools CVEs for code that is not installed.
ARG INSTALL_CLOUD_SDKS=false
COPY requirements.txt requirements-lock.txt requirements-cloud.txt requirements-cloud-lock.txt requirements-pip.txt ./
RUN LOCK=requirements-lock.txt; \
    if [ "$INSTALL_CLOUD_SDKS" = "true" ]; then LOCK=requirements-cloud-lock.txt; fi; \
    pip install --no-cache-dir --require-hashes -r requirements-pip.txt \
    && pip install --no-cache-dir --require-hashes -r "$LOCK" \
    && pip uninstall -y pip

# Ansible collections for the device types Plexus maps to Ansible
# (netcontrol/ansible_device_types.py), so an Ansible task starts with no
# download at run time, also on an offline install: ansible-core (in the
# locks above) carries only the built-in modules. Every version is exact in
# requirements-ansible.yml and --no-deps keeps the resolver from adding
# anything that file does not pin. They go to the system collections path,
# which Ansible searches for every user, and are made world-readable: the
# app runs as plexus, not as the root that installs them here.
#
# Ansible Galaxy is the first source. When it does not answer (it has been
# down for hours at a time), the same releases are built from their Git
# repositories, at the commits requirements-ansible-git.yml pins, with
# nothing left of the failed try and no further call to Galaxy (--offline).
# The check after "COPY . ." holds either result to the pinned versions.
COPY requirements-ansible.yml requirements-ansible-git.yml ./
RUN ansible-galaxy collection install --no-deps -r requirements-ansible.yml -p /usr/share/ansible/collections \
    || { echo "Ansible Galaxy install failed: building the pinned releases from their Git repositories"; \
         rm -rf /usr/share/ansible/collections; \
         ansible-galaxy collection install --no-deps --offline -r requirements-ansible-git.yml -p /usr/share/ansible/collections; } \
    && chmod -R a+rX /usr/share/ansible \
    && rm -rf /root/.ansible

# For both sources of arubanetworks.aoscx 4.4.0, keep commands and config
# on the existing network_cli socket. Initial password setup does not belong
# in a job. The --installed step below checks the resulting file's digest.
RUN cd /usr/share/ansible/collections/ansible_collections/arubanetworks/aoscx/plugins/module_utils \
    && sed -i -e '/^from .*\.aoscx_ztp import /,/^$/d' \
              -e '/^_DEVICE_ZTP = False$/d' \
              -e '/^    connection = Connection(module\._socket_path)$/,/^    return connection$/c\    return Connection(module._socket_path)  # Plexus: use only the configured session.' \
              aoscx.py \
    && rm aoscx_ztp.py

COPY . .

# What was installed is exactly what requirements-ansible.yml pins: the
# versions, each collection's own dependencies, a connection plugin for every
# supported device type, and read access for the app's user. A build that
# would ship an image where a mapped device type cannot run stops here.
RUN python tools/check_ansible_collections.py --installed /usr/share/ansible/collections

# The Pyodide runtime (MPL-2.0) the Topology HTML export embeds so the file
# traces paths itself, offline. On by default; --build-arg
# INCLUDE_PYODIDE=false leaves it out (exports then carry only the traces run
# on the server). A vendor directory already in the build context with the
# pinned version is kept as is.
ARG INCLUDE_PYODIDE=true
RUN if [ "$INCLUDE_PYODIDE" = "true" ]; then python scripts/fetch_pyodide.py; fi

# Pull in the pre-built React bundle from the frontend stage. Source files
# under netcontrol/static/frontend/ (TS, package.json, etc) are not needed at
# runtime - only the dist/ directory - and the /static mount would serve them
# to anyone, so everything else there is removed. (.dockerignore cannot
# exclude them: the node stage above copies the source from the same context.)
RUN find /app/netcontrol/static/frontend -mindepth 1 -maxdepth 1 ! -name dist -exec rm -rf {} +
COPY --from=frontend-build /src/netcontrol/static/frontend/dist /app/netcontrol/static/frontend/dist

RUN mkdir -p /app/state /app/certs /app/state/software_images
RUN useradd -m -u 1000 plexus && chown -R plexus:plexus /app

COPY deploy/docker-entrypoint.sh /docker-entrypoint.sh
RUN chmod +x /docker-entrypoint.sh
# The entrypoint runs this as root (the CA certificates an administrator adds
# to what outbound HTTPS trusts), so it is kept outside /app, which the app
# user owns.
COPY scripts/trusted_ca.py /usr/local/lib/plexus/trusted_ca.py

# Entrypoint runs as root to fix volume permissions, then drops to plexus.
USER root
ENTRYPOINT ["/docker-entrypoint.sh"]

# Release builds set these so the running container can self-identify via
# /api/version without git on PATH.  The bootstrap.sh / setup.sh flow does
# not pass them, so dev builds fall through to the netcontrol/version.py
# fallback ("1.1.0", no SHA).
ARG PLEXUS_VERSION=""
ARG PLEXUS_GIT_SHA=""
ENV PLEXUS_VERSION=${PLEXUS_VERSION}
ENV PLEXUS_GIT_SHA=${PLEXUS_GIT_SHA}

EXPOSE 8080

HEALTHCHECK --interval=30s --timeout=5s --start-period=60s --retries=3 CMD \
  python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8080/api/health', timeout=4)"

CMD ["python", "templates/run.py", "--host", "0.0.0.0", "--port", "8080"]
