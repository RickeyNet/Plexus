"""The CA certificates an administrator adds to what the app trusts:
``scripts/trusted_ca.py`` (the bundle) and the lines of
``deploy/docker-entrypoint.sh`` that run it, run for real with stubs.

DB-free: run with ``--noconftest``. Every certificate is made here.
"""

from __future__ import annotations

import datetime
import importlib.util
import os
import re
import socket
import ssl
import subprocess
import threading
from pathlib import Path

import httpx
import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from shell_harness import bash_path, write_script

REPO = Path(__file__).resolve().parents[1]
SCRIPT = REPO / "scripts" / "trusted_ca.py"
ENTRYPOINT = REPO / "deploy" / "docker-entrypoint.sh"
IMAGE_SCRIPT = "/usr/local/lib/plexus/trusted_ca.py"

_spec = importlib.util.spec_from_file_location("trusted_ca", SCRIPT)
assert _spec is not None and _spec.loader is not None
trusted_ca = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(trusted_ca)

BASH = bash_path()


def _certificate(
    name: str, *, issuer: tuple[x509.Certificate, ec.EllipticCurvePrivateKey] | None = None
) -> tuple[x509.Certificate, ec.EllipticCurvePrivateKey]:
    """A certificate named ``name`` and its key: a self-signed CA, or with
    ``issuer`` (a CA and its key) the certificate of the server ``name``."""
    key = ec.generate_private_key(ec.SECP256R1())
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, name)])
    now = datetime.datetime.now(datetime.UTC)
    builder = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(issuer[0].subject if issuer else subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(days=1))
        .not_valid_after(now + datetime.timedelta(days=30))
        .add_extension(x509.BasicConstraints(ca=issuer is None, path_length=None), critical=True)
        # The identifiers and key usage a strict verification (Python's default) asks for.
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False)
        .add_extension(
            x509.KeyUsage(
                digital_signature=True,
                key_cert_sign=issuer is None,
                crl_sign=issuer is None,
                content_commitment=False,
                key_encipherment=False,
                data_encipherment=False,
                key_agreement=False,
                encipher_only=False,
                decipher_only=False,
            ),
            critical=True,
        )
    )
    if issuer:
        builder = builder.add_extension(
            x509.AuthorityKeyIdentifier.from_issuer_public_key(issuer[1].public_key()), critical=False
        ).add_extension(x509.SubjectAlternativeName([x509.DNSName(name)]), critical=False)
    return builder.sign(issuer[1] if issuer else key, hashes.SHA256()), key


def _ca(name: str) -> x509.Certificate:
    """A self-signed CA certificate named ``name``."""
    return _certificate(name)[0]


def _pem(name: str) -> bytes:
    return _ca(name).public_bytes(serialization.Encoding.PEM)


def _trusted(bundle: Path) -> set[str]:
    """The names of the CAs a TLS context built from ``bundle`` trusts."""
    context = ssl.create_default_context(cafile=str(bundle))
    return {
        value for cert in context.get_ca_certs() for rdn in cert["subject"] for key, value in rdn if key == "commonName"
    }


@pytest.fixture
def dirs(tmp_path: Path) -> dict[str, Path]:
    """A public bundle with one CA, and the build and start directories."""
    public = tmp_path / "public.pem"
    public.write_bytes(b"# a comment line, as a public bundle has\n" + _pem("Example Public Root"))
    build, start = tmp_path / "plexus-build", tmp_path / "trusted-ca"
    build.mkdir()
    start.mkdir()
    return {"public": public, "build": build, "start": start, "out": tmp_path / "out" / "bundle.pem"}


def _build(dirs: dict[str, Path]) -> tuple[list[str], list[str]]:
    dirs["out"].parent.mkdir(exist_ok=True)
    return trusted_ca.build_bundle(dirs["public"], (dirs["build"], dirs["start"]), dirs["out"])


# ── The bundle ───────────────────────────────────────────────────────────────


def test_no_added_certificate_writes_no_bundle(dirs):
    # What the build directory holds in an image built without extra CAs.
    (dirs["build"] / "README.txt").write_text("Extra CA certificates", encoding="utf-8")

    assert _build(dirs) == ([], [])
    assert not dirs["out"].exists()


def test_a_missing_directory_is_not_an_error(dirs):
    dirs["start"].rmdir()

    assert _build(dirs) == ([], [])


def test_bundle_holds_the_public_cas_and_the_added_ones(dirs):
    (dirs["build"] / "proxy-root.crt").write_bytes(_pem("Example Build Proxy Root"))
    (dirs["start"] / "firewall-root.crt").write_bytes(_pem("Example Inspection Root"))

    added, skipped = _build(dirs)

    assert added == ["plexus-build/proxy-root.crt", "trusted-ca/firewall-root.crt"]
    assert skipped == []
    assert _trusted(dirs["out"]) == {"Example Public Root", "Example Build Proxy Root", "Example Inspection Root"}
    # The public bundle is kept as it is, comments included.
    assert dirs["out"].read_bytes().startswith(dirs["public"].read_bytes())


def test_a_der_certificate_as_windows_exports_it_is_read(dirs):
    der = _ca("Example Inspection Root").public_bytes(serialization.Encoding.DER)
    (dirs["start"] / "firewall-root.cer").write_bytes(der)

    assert _build(dirs) == (["trusted-ca/firewall-root.cer"], [])
    assert "Example Inspection Root" in _trusted(dirs["out"])


def test_a_file_with_a_chain_and_windows_line_ends_adds_every_certificate(dirs):
    chain = _pem("Example Inspection Issuing CA") + _pem("Example Inspection Root")
    (dirs["start"] / "chain.pem").write_bytes(chain.replace(b"\n", b"\r\n").rstrip())
    # No line end after it: the next file must still start on a line of its own.
    (dirs["start"] / "other.crt").write_bytes(_pem("Example Second Root").rstrip())

    added, skipped = _build(dirs)

    assert added == ["trusted-ca/chain.pem", "trusted-ca/other.crt"] and skipped == []
    assert {"Example Inspection Issuing CA", "Example Inspection Root", "Example Second Root"} <= _trusted(dirs["out"])
    assert b"\r" not in dirs["out"].read_bytes()


def test_a_file_that_is_no_certificate_is_skipped_and_named(dirs):
    key = ec.generate_private_key(ec.SECP256R1()).private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    )
    (dirs["start"] / "a-key.pem").write_bytes(key)
    (dirs["start"] / "broken.crt").write_bytes(
        b"-----BEGIN CERTIFICATE-----\nnot base64 !!\n-----END CERTIFICATE-----\n"
    )
    (dirs["start"] / "empty.crt").write_bytes(b"")
    (dirs["start"] / "notes.txt").write_text("not a certificate file by its name", encoding="utf-8")

    assert _build(dirs) == ([], ["trusted-ca/a-key.pem", "trusted-ca/broken.crt", "trusted-ca/empty.crt"])
    # Nothing to add: the app keeps its own public bundle.
    assert not dirs["out"].exists()


def test_a_bad_file_does_not_cost_the_good_one(dirs):
    (dirs["start"] / "broken.crt").write_bytes(b"-----BEGIN CERTIFICATE-----\nAAAA\n-----END CERTIFICATE-----\n")
    (dirs["start"] / "firewall-root.crt").write_bytes(_pem("Example Inspection Root"))

    assert _build(dirs) == (["trusted-ca/firewall-root.crt"], ["trusted-ca/broken.crt"])
    assert _trusted(dirs["out"]) == {"Example Public Root", "Example Inspection Root"}


def test_the_same_certificate_in_both_directories_is_written_once(dirs):
    pem = _pem("Example Inspection Root")
    (dirs["build"] / "proxy-root.crt").write_bytes(pem)
    (dirs["start"] / "proxy-root.crt").write_bytes(pem)

    added, _ = _build(dirs)

    assert added == ["plexus-build/proxy-root.crt", "trusted-ca/proxy-root.crt"]
    assert dirs["out"].read_bytes().count(b"BEGIN CERTIFICATE") == 2  # the public one and this one


def test_an_oversized_file_is_skipped(dirs):
    (dirs["start"] / "huge.crt").write_bytes(b"x" * (trusted_ca.MAX_FILE_BYTES + 1))

    assert _build(dirs) == ([], ["trusted-ca/huge.crt"])


def _handshake(tmp_path: Path, host: str, issuer: tuple[x509.Certificate, ec.EllipticCurvePrivateKey]) -> None:
    """A TLS handshake, as ``httpx`` verifies one by default, with a local
    server that presents a certificate for ``host`` signed by ``issuer``."""
    leaf, key = _certificate(host, issuer=issuer)
    chain, key_file = tmp_path / "server.pem", tmp_path / "server.key"
    chain.write_bytes(leaf.public_bytes(serialization.Encoding.PEM))
    key_file.write_bytes(
        key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
    )
    server_context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    server_context.load_cert_chain(chain, key_file)
    listener = socket.create_server(("127.0.0.1", 0))

    def serve() -> None:
        try:
            connection, _ = listener.accept()
            with connection, server_context.wrap_socket(connection, server_side=True):
                pass
        except OSError:
            pass  # the client refused the certificate

    thread = threading.Thread(target=serve, daemon=True)
    thread.start()
    try:
        with (
            socket.create_connection(listener.getsockname(), timeout=10) as raw,
            httpx.create_ssl_context(verify=True).wrap_socket(raw, server_hostname=host),
        ):
            pass
    finally:
        thread.join(timeout=10)
        listener.close()


def test_the_bundle_makes_the_app_trust_a_host_an_inspecting_firewall_re_signs(dirs, tmp_path, monkeypatch):
    """The report this is for: the app refuses a host whose certificate an
    inspecting firewall re-signed, until that firewall's CA is added."""
    firewall = _certificate("Example Inspection Root")
    monkeypatch.delenv("SSL_CERT_DIR", raising=False)
    monkeypatch.setenv("SSL_CERT_FILE", str(dirs["public"]))
    with pytest.raises(ssl.SSLCertVerificationError):
        _handshake(tmp_path, "floorplans.example.com", firewall)

    (dirs["start"] / "firewall-root.crt").write_bytes(firewall[0].public_bytes(serialization.Encoding.PEM))
    _build(dirs)
    monkeypatch.setenv("SSL_CERT_FILE", str(dirs["out"]))  # what the entrypoint exports

    _handshake(tmp_path, "floorplans.example.com", firewall)


# ── The command the entrypoint runs ──────────────────────────────────────────


def _main(dirs: dict[str, Path], monkeypatch, capsys) -> tuple[int, str, str]:
    monkeypatch.setattr(trusted_ca, "BUILD_CA_DIR", dirs["build"])
    monkeypatch.setattr(trusted_ca, "START_CA_DIR", dirs["start"])
    monkeypatch.setattr(trusted_ca, "BUNDLE", dirs["out"])
    monkeypatch.setattr(trusted_ca, "public_bundle", lambda: dirs["public"])
    code = trusted_ca.main()
    out, err = capsys.readouterr()
    return code, out, err


def test_main_prints_the_bundle_only_when_a_certificate_was_added(dirs, monkeypatch, capsys):
    dirs["out"].parent.mkdir()
    assert _main(dirs, monkeypatch, capsys) == (0, "", "")

    (dirs["start"] / "firewall-root.crt").write_bytes(_pem("Example Inspection Root"))
    (dirs["start"] / "broken.crt").write_bytes(b"junk")
    code, out, err = _main(dirs, monkeypatch, capsys)

    assert code == 0 and out.strip() == str(dirs["out"])
    assert "trusted-ca/firewall-root.crt" in err and "trusted-ca/broken.crt" in err


def test_main_fails_without_naming_a_bundle_it_could_not_write(dirs, monkeypatch, capsys):
    (dirs["start"] / "firewall-root.crt").write_bytes(_pem("Example Inspection Root"))
    # The folder of the bundle does not exist: as for a container not started as root.
    code, out, err = _main(dirs, monkeypatch, capsys)

    assert code == 1 and out == ""
    assert "not written" in err


def test_the_default_public_bundle_is_the_one_httpx_reads():
    import certifi

    assert trusted_ca.public_bundle() == Path(certifi.where())


# ── The image and its entrypoint ─────────────────────────────────────────────


def test_image_keeps_the_script_root_runs_outside_the_app_folder():
    """The entrypoint runs it as root, and the app user owns /app."""
    dockerfile = (REPO / "Dockerfile").read_text(encoding="utf-8")
    assert re.search(rf"^COPY scripts/trusted_ca\.py {re.escape(IMAGE_SCRIPT)}$", dockerfile, flags=re.M)
    entrypoint = ENTRYPOINT.read_text(encoding="utf-8")
    # Isolated mode: no module is imported from the working folder (/app).
    assert f"python -I {IMAGE_SCRIPT}" in entrypoint
    assert entrypoint.index(IMAGE_SCRIPT) < entrypoint.index("exec gosu")


def _start(tmp_path: Path, *, bundle: str = "", python_exit: int = 0, env: dict[str, str] | None = None) -> str:
    """Run the entrypoint with stubs on PATH; what the started app sees as
    ``SSL_CERT_FILE``. ``bundle`` is what the script prints (a bare file
    name here: Git Bash on Windows rewrites a value that reads as an
    absolute path)."""
    assert BASH is not None
    stub, bin_dir = tmp_path / "stub", tmp_path / "bin"
    stub.mkdir()
    (stub / "bundle").write_text(bundle, encoding="utf-8")
    for name in ("mkdir", "chown"):  # the entrypoint's own folders are not this test's
        write_script(bin_dir / name, "#!/bin/bash\nexit 0\n")
    write_script(bin_dir / "gosu", '#!/bin/bash\nshift\nexec "$@"\n')
    write_script(
        bin_dir / "python",
        f'#!/bin/bash\necho "$*" >> "${{STUB_DIR}}/python.log"\ncat "${{STUB_DIR}}/bundle"\nexit {python_exit}\n',
    )
    clean = {k: v for k, v in os.environ.items() if k not in ("SSL_CERT_FILE", "SSL_CERT_DIR")}
    done = subprocess.run(  # noqa: S603 - the repository's own script, with stubs
        [BASH, ENTRYPOINT.as_posix(), BASH, "-c", 'echo "trust=${SSL_CERT_FILE:-none}"'],
        env={**clean, "STUB_DIR": stub.as_posix(), "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}", **(env or {})},
        capture_output=True,
        text=True,
        timeout=60,
        check=True,
    )
    return done.stdout.strip()


needs_bash = pytest.mark.skipif(BASH is None, reason="needs bash")


@needs_bash
def test_entrypoint_starts_the_app_with_the_bundle_the_script_names(tmp_path):
    assert _start(tmp_path, bundle="written-bundle.pem\n") == "trust=written-bundle.pem"
    assert (tmp_path / "stub" / "python.log").read_text(encoding="utf-8").strip() == f"-I {IMAGE_SCRIPT}"


@needs_bash
def test_entrypoint_starts_the_app_unchanged_without_an_added_certificate(tmp_path):
    assert _start(tmp_path) == "trust=none"


@needs_bash
def test_entrypoint_starts_the_app_when_the_script_fails(tmp_path):
    assert _start(tmp_path, python_exit=1) == "trust=none"


@needs_bash
@pytest.mark.parametrize("name", ["SSL_CERT_FILE", "SSL_CERT_DIR"])
def test_entrypoint_leaves_a_bundle_named_in_env_alone(tmp_path, name):
    seen = _start(tmp_path, bundle="written-bundle.pem\n", env={name: "own-ca.pem"})

    assert seen == ("trust=own-ca.pem" if name == "SSL_CERT_FILE" else "trust=none")
    assert not (tmp_path / "stub" / "python.log").exists()
