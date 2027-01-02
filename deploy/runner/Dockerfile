# The image an isolated Ansible run starts from: the Built-in environment.
#
# It holds Ansible, ansible-runner, the collections of requirements-ansible.yml
# and the libraries they call, at the versions the app's own lock pins - and
# nothing of Plexus: no code, no key, no setting. The runner service on the
# host (deploy/plexus-runner-broker.py) starts one container of it per run,
# read-only, as user 1000, with the playbook handed in through standard input.
#
# Build from the repository root (docker-compose.yml does, under the profile
# "environment", which is never started):
#   docker build -f deploy/runner/Dockerfile -t plexus-environment/builtin:local .
#
# The base image is the one of the app's Dockerfile; move both together.
FROM python:3.14-slim@sha256:03d49e06b761277805c529646a538515c22d7b1e2240fc62b704b0e027a2ae2e AS base

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1

# Build-time corporate CA support, as in the app's Dockerfile.
COPY deploy/build-ca/ /usr/local/share/ca-certificates/plexus-build/
RUN update-ca-certificates

RUN sed -i 's|http://deb.debian.org|https://deb.debian.org|g' \
        /etc/apt/sources.list.d/debian.sources 2>/dev/null || \
    sed -i 's|http://deb.debian.org|https://deb.debian.org|g' /etc/apt/sources.list \
    ; apt-get update && apt-get upgrade -y --no-install-recommends \
    && apt-get install -y --no-install-recommends openssh-client \
    && rm -rf /var/lib/apt/lists/*

# Only the entries of the app's hashed lock that Ansible needs
# (tools/runner_requirements.py), installed with their hashes. The lock and
# pip itself do not stay in the image.
COPY requirements-lock.txt requirements-pip.txt tools/runner_requirements.py /build/
RUN python /build/runner_requirements.py /build/requirements-lock.txt > /build/runner-requirements.txt \
    && pip install --no-cache-dir --require-hashes -r /build/requirements-pip.txt \
    && pip install --no-cache-dir --require-hashes -r /build/runner-requirements.txt \
    && pip uninstall -y pip \
    && rm -rf /build

# The server speaks to ansible-runner 2.4 (the label below says so to the
# runner service, which refuses an image without it).
RUN python -c "import importlib.metadata as m; v = m.version('ansible-runner'); assert v.startswith('2.4.'), v"

# Ansible's local connection expands ~ to the home of the account, not to
# $HOME. Both must be /tmp: a run's only writable home (see the end).
RUN useradd -M -d /tmp -u 1000 runner


# The collections, installed as the app's Dockerfile installs them: exact
# versions, --no-deps, and from their Git repositories when Ansible Galaxy
# does not answer. Git stays in this stage.
FROM base AS collections

RUN apt-get update && apt-get install -y --no-install-recommends git \
    && rm -rf /var/lib/apt/lists/*
COPY requirements-ansible.yml requirements-ansible-git.yml /build/
RUN ansible-galaxy collection install --no-deps -r /build/requirements-ansible.yml -p /usr/share/ansible/collections \
    || { echo "Ansible Galaxy install failed: building the pinned releases from their Git repositories"; \
         rm -rf /usr/share/ansible/collections; \
         ansible-galaxy collection install --no-deps --offline -r /build/requirements-ansible-git.yml -p /usr/share/ansible/collections; } \
    && chmod -R a+rX /usr/share/ansible

# Apply the app's reviewed SSH changes after either install path. Check the
# digest here too, before copying only the collections into the run image.
COPY tools/prepare_ansible_collections.sh tools/check_ansible_collections.py /build/tools/
COPY netcontrol/ansible_device_types.py /build/netcontrol/
RUN sh /build/tools/prepare_ansible_collections.sh \
    && python /build/tools/check_ansible_collections.py --installed /usr/share/ansible/collections


FROM base

COPY --from=collections /usr/share/ansible/collections /usr/share/ansible/collections

ARG PLEXUS_VERSION=""
LABEL plexus.ansible-runner="2.4" \
      plexus.environment="builtin" \
      plexus.environment.version="${PLEXUS_VERSION}"

# A run's file system is read-only but for two memory folders the runner
# service mounts: /runner (the run folder) and /tmp (home and Ansible's
# working files).
ENV HOME=/tmp
USER runner
WORKDIR /tmp
ENTRYPOINT ["ansible-runner"]
CMD ["worker", "--private-data-dir", "/runner"]
