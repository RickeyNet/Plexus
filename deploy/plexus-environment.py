"""Transfer a checked Ansible image between hosts. Python 3.10+, standard library only.

The file is a 64-byte Ed25519 signature, one signed JSON line, then the
config and layer blobs in order. No Docker archive metadata crosses the
boundary: only the importer constructs the archive Docker will actually load.
"""

import argparse
import fcntl
import hashlib
import io
import json
import os
import re
import runpy
import shutil
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path

DEPLOY = Path(__file__).resolve().parent
STATUS = DEPLOY.parent / "state/runner-status"
IMPORTS = STATUS / "imports"
SIGNING_KEY = Path("/etc/plexus/environment-signing.pem")
TRUSTED_KEY = Path("/etc/plexus/environment-trusted.pem")
FORMAT = "plexus-environment-v1"
MAX_HEADER = 2 * 1024 * 1024
CHUNK = 1024 * 1024


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def catalogue(operation, data):
    command = [
        "docker", "compose", "exec", "-T", "--user", "plexus", "plexus",
        "python", "-m", "netcontrol.ansible_transfer", operation,
    ]
    return json.loads(subprocess.check_output(command, cwd=DEPLOY.parent, input=json.dumps(data).encode(), timeout=90))


def signature(folder, header, *, verify=None):
    key = SIGNING_KEY if verify is None else TRUSTED_KEY
    info = key.stat()
    require(info.st_uid == 0 and not info.st_mode & (0o077 if verify is None else 0o022),
            f"Check ownership and permissions on {key}")
    manifest = folder / "manifest"
    manifest.write_bytes(header)
    command = ["openssl", "pkeyutl", "-rawin", "-inkey", str(key), "-in", str(manifest)]
    if verify is None:
        signed = subprocess.check_output([*command, "-sign"])
        require(len(signed) == 64, "Use an Ed25519 signing key.")
        return signed
    proof = folder / "signature"
    proof.write_bytes(verify)
    result = subprocess.run([*command, "-verify", "-pubin", "-sigfile", str(proof)], stdout=subprocess.DEVNULL)
    require(result.returncode == 0, "Missing or invalid environment signature.")


def tag(config):
    require(re.fullmatch(r"sha256:[0-9a-f]{64}", config), "Invalid config digest.")
    # Never move Built-in, base, another import or one of the stack's tags.
    return "plexus-environment/imported:" + config[7:]


def approval(digest):
    require(re.fullmatch("[0-9a-f]{64}", digest), "Invalid pin digest.")
    broker = runpy.run_path(str(DEPLOY / "plexus-runner-broker.py"))
    settings = broker["read_settings"](str(STATUS / "broker.conf"))
    settings["imports"] = str(IMPORTS)
    approved = broker["approved_image"](settings, digest)
    if approved is None:
        require(f"check_image.{digest}" not in settings and not (IMPORTS / digest).exists(),
                "The host has a check-only or invalid entry for these pins.")
    return approved


def image_parts(archive):
    manifest = archive.extractfile("manifest.json")
    require(manifest, "Missing Docker image manifest.")
    (entry,) = json.load(manifest)
    parts = [entry["Config"], *entry["Layers"]]
    require(1 < len(parts) <= 256, "Expected one single-platform image with layers.")
    return parts


def export_image(args, folder):
    data = catalogue("export", {"name": args.name, "version": args.version})
    image = data["image"]
    require(data["name"] == args.name and data["version"] == args.version, "Unexpected environment.")
    require(approval(data["digest"]) == image, "Export requires the host-approved run image.")
    saved = folder / "saved.tar"
    subprocess.run(["docker", "save", "-o", str(saved), image], check=True)
    # Reserve the header so even a large image only needs one streaming
    # pass. Publish the file without replacing an earlier export.
    output = args.output or Path(f"environment-{data['digest']}.plexus")
    with tarfile.open(saved, "r:") as archive, tempfile.NamedTemporaryFile(dir=output.parent) as out:
        sizes = []
        digest = hashlib.sha256()
        out.seek(64 + MAX_HEADER)
        for name in image_parts(archive):
            member = archive.getmember(name)
            require(member.isfile(), "Expected a regular Docker blob.")
            sizes.append(member.size)
            blob = archive.extractfile(member)
            while chunk := blob.read(CHUNK):
                digest.update(chunk)
                out.write(chunk)
            if len(sizes) == 1:
                # The source engine may identify a manifest or index instead
                # of the config. Use the config digest to compare across stores.
                config = "sha256:" + digest.hexdigest()
                data.update(config=config, tag=tag(config))
        data.update(format=FORMAT, sizes=sizes, sha256=digest.hexdigest())
        header = json.dumps(data, separators=(",", ":"), sort_keys=True).encode()
        require(len(header) < MAX_HEADER, "Environment manifest too large.")
        header = header.ljust(MAX_HEADER - 1) + b"\n"
        out.seek(0)
        out.write(signature(folder, header) + header)
        out.flush()
        os.fsync(out.fileno())
        os.link(out.name, output)
    print(f"Signed {output} ({image})")


class ImageReader:
    """Hash exactly the bytes written into the private Docker load archive."""

    def __init__(self, source):
        self.source = source
        self.digest = hashlib.sha256()

    def read(self, size):
        chunk = self.source.read(size)
        self.digest.update(chunk)
        return chunk


def stage_image(source, data, path):
    # The original format only exported images whose source ID was the
    # config hash. Always verify that claim against the actual bytes.
    config = data.get("config", data["image"])
    local_tag = tag(config)
    require(data["tag"] == local_tag, "Refusing an unexpected image name.")
    sizes = data["sizes"]
    require(isinstance(sizes, list) and 1 < len(sizes) <= 256
            and all(type(size) is int and 0 < size < 2**33 for size in sizes)
            and sum(sizes) == os.fstat(source.fileno()).st_size - source.tell(), "Invalid image lengths.")
    reader = ImageReader(source)
    names = [config[7:] + ".json", *(f"layer-{i}.tar" for i in range(1, len(sizes)))]
    manifest = json.dumps([{"Config": names[0], "RepoTags": [local_tag], "Layers": names[1:]}]).encode()
    with tarfile.open(path, "w") as archive:
        info = tarfile.TarInfo("manifest.json")
        info.size = len(manifest)
        archive.addfile(info, io.BytesIO(manifest))
        for name, size in zip(names, sizes, strict=True):
            info = tarfile.TarInfo(name)
            info.size = size
            archive.addfile(info, reader)
            if name == names[0]:
                require("sha256:" + reader.digest.hexdigest() == config, "Image config digest mismatch.")
    require(not source.read(1) and reader.digest.hexdigest() == data["sha256"], "Environment image hash mismatch.")
    return config


def verify_local_image(image, config, folder):
    """Check the immutable local image, never a second lookup of a movable tag.

    Docker can rewrite manifests and recompress layers during load. The
    signed config, including its ordered *uncompressed* layer digests, is
    independent of those storage details.
    """
    require(re.fullmatch(r"sha256:[0-9a-f]{64}", image), "Invalid local Docker image ID.")
    saved = folder / "installed.tar"
    subprocess.run(["docker", "save", "-o", str(saved), image], check=True)
    with tarfile.open(saved, "r:") as archive:
        parts = image_parts(archive)
        raw = archive.extractfile(parts[0]).read()
        require("sha256:" + hashlib.sha256(raw).hexdigest() == config,
                "Local image does not match the signed config. Check existing approvals.")
        expected = json.loads(raw)["rootfs"]["diff_ids"]
    layers = subprocess.check_output(["docker", "image", "inspect", "--format", "{{json .RootFS.Layers}}", image])
    require(len(expected) == len(parts) - 1 and json.loads(layers) == expected,
            "Local image layers do not match the signed config.")


def import_image(args, folder):
    archive = folder / "load.tar"
    with args.file.open("rb") as source:
        proof, header = source.read(64), source.read(MAX_HEADER)
        require(len(header) == MAX_HEADER, "Unsigned or incomplete environment file.")
        signature(folder, header, verify=proof)
        data = json.loads(header)
        require(data["format"] == FORMAT and type(data["version"]) is int and data["version"] > 0,
                "Unsupported environment format or version.")
        config = stage_image(source, data, archive)
    catalogue("validate", data)
    # Serialize only the publication phase. On interruption the same file
    # can be imported again, even if the image or catalogue row already exists.
    with (STATUS / "transfer.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        existing = approval(data["digest"])
        if existing and subprocess.run(["docker", "image", "inspect", existing], stdout=subprocess.DEVNULL).returncode == 0:
            # Keep a prior local approval only if it covers the same content.
            actual = existing
        else:
            subprocess.run(["docker", "load", "-i", str(archive)], check=True)
            actual = subprocess.check_output(
                ["docker", "image", "inspect", "--format", "{{.Id}}", tag(config)], text=True
            ).strip()
            require(not existing or existing == actual, "Another image is approved for these pins.")
        archive.unlink()
        verify_local_image(actual, config, folder)
        row = catalogue("import", {**data, "image": actual})
        if not existing:
            entry = folder / "approval"
            entry.write_text(actual + "\n", encoding="ascii")
            # A default ACL on the install folder overrides the umask. The
            # runner service refuses an approval others can write to.
            entry.chmod(0o600)
            IMPORTS.mkdir(mode=0o700, exist_ok=True)
            os.link(entry, IMPORTS / data["digest"])
    print(f"Environment {row['id']} version {row['version']} imported. Choose Check in Settings > Ansible Environments.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    operations = parser.add_subparsers(required=True)
    export = operations.add_parser("export")
    export.add_argument("name")
    export.add_argument("version", type=int)
    export.add_argument("-o", "--output", type=Path)
    export.set_defaults(action=export_image)
    load = operations.add_parser("import")
    load.add_argument("file", type=Path)
    load.set_defaults(action=import_image)
    args = parser.parse_args()
    require(os.geteuid() == 0, "Run this command with sudo on the runner host.")
    for tool in ("docker", "openssl"):
        require(shutil.which(tool), f"{tool} is required.")
    os.umask(0o077)
    with tempfile.TemporaryDirectory(dir=STATUS) as directory:
        args.action(args, Path(directory))


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError, tarfile.TarError) as exc:
        sys.exit(f"Environment transfer failed: {exc}")
