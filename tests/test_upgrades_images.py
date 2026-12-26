"""Tests for upgrade software image upload and delete endpoints."""

from __future__ import annotations

import hashlib
import io

import netcontrol.app as app_module
import pytest
from netcontrol.routes import upgrades


class _AuthClient:
    def __init__(self, client, csrf_token: str):
        self._client = client
        self._csrf = csrf_token

    def _headers(self, extra=None):
        headers = {"X-CSRF-Token": self._csrf}
        if extra:
            headers.update(extra)
        return headers

    def get(self, url, **kw):
        return self._client.get(url, **kw)

    def post(self, url, **kw):
        kw.setdefault("headers", {})
        kw["headers"].update(self._headers())
        return self._client.post(url, **kw)

    def patch(self, url, **kw):
        kw.setdefault("headers", {})
        kw["headers"].update(self._headers())
        return self._client.patch(url, **kw)

    def delete(self, url, **kw):
        kw.setdefault("headers", {})
        kw["headers"].update(self._headers())
        return self._client.delete(url, **kw)


@pytest.fixture
def image_client(tmp_path, monkeypatch):
    images_dir = tmp_path / "software_images"
    monkeypatch.setattr(upgrades, "SOFTWARE_IMAGES_DIR", str(images_dir))
    monkeypatch.setenv("APP_SECRET_KEY", "test-secret-key-upgrades-images")
    monkeypatch.setenv("APP_API_TOKEN", "")
    monkeypatch.setenv("APP_REQUIRE_API_TOKEN", "false")
    monkeypatch.setenv("APP_ALLOW_SELF_REGISTER", "true")
    monkeypatch.setenv("PLEXUS_DEV_BOOTSTRAP", "1")
    monkeypatch.setattr(app_module, "APP_API_TOKEN", "")

    from starlette.testclient import TestClient

    client = TestClient(app_module.app, raise_server_exceptions=False)
    client.__enter__()

    resp = client.post(
        "/api/auth/login",
        json={
            "username": "admin",
            "password": "netcontrol",
        },
    )
    csrf_token = resp.json().get("csrf_token", "")
    try:
        yield _AuthClient(client, csrf_token), images_dir
    finally:
        # Exit the TestClient context so the app lifespan shuts down and
        # cancels its background loops; otherwise they outlive this test
        # and stop the next test's DB connection out from under it.
        client.__exit__(None, None, None)


@pytest.mark.parametrize(
    ("name", "version"),
    [
        ("cat9k_iosxe.17.09.04a.SPA.bin", "17.09.04"),
        ("junos-install-ex-x86-64-23.4R2-S4.11.tgz", "23.4R2-S4.11"),
        ("junos-install-ex-x86-64.tgz", ""),
    ],
)
def test_upload_reads_the_version_from_the_name(image_client, name, version):
    client, _images_dir = image_client
    resp = client.post("/api/upgrades/images", files={"file": (name, io.BytesIO(b"x"), "application/octet-stream")})
    assert resp.status_code == 200, resp.text
    assert resp.json()["version"] == version


def test_upload_and_delete_image(image_client):
    client, images_dir = image_client
    payload = b"fake-iosxe-image-bytes"
    resp = client.post(
        "/api/upgrades/images",
        files={"file": ("cat9k_iosxe.17.09.04a.SPA.bin", io.BytesIO(payload), "application/octet-stream")},
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["filename"] == "cat9k_iosxe.17.09.04a.SPA.bin"
    assert body["file_size"] == len(payload)
    assert (images_dir / body["filename"]).is_file()

    listed = client.get("/api/upgrades/images")
    assert listed.status_code == 200
    assert len(listed.json()) == 1
    assert listed.json()[0]["sha512_hash"] == hashlib.sha512(payload).hexdigest()

    delete_resp = client.delete(f"/api/upgrades/images/{body['id']}")
    assert delete_resp.status_code == 200, delete_resp.text
    assert not (images_dir / body["filename"]).exists()
    assert client.get("/api/upgrades/images").json() == []


def test_upload_rejects_duplicate_filename(image_client):
    client, _images_dir = image_client
    files = {
        "file": ("duplicate.bin", io.BytesIO(b"first"), "application/octet-stream"),
    }
    first = client.post("/api/upgrades/images", files=files)
    assert first.status_code == 200, first.text

    second = client.post(
        "/api/upgrades/images",
        files={"file": ("duplicate.bin", io.BytesIO(b"second"), "application/octet-stream")},
    )
    assert second.status_code == 409, second.text
    assert "already exists" in second.json()["error"]["message"].lower()


def test_classic_ios_image_gets_its_release_from_the_name(image_client, monkeypatch):
    client, _images_dir = image_client

    def upload(name: str) -> dict:
        reply = client.post(
            "/api/upgrades/images", files={"file": (name, io.BytesIO(b"x"), "application/octet-stream")}
        )
        assert reply.status_code == 200, reply.text
        return reply.json()

    assert upload("c2960x-universalk9-tar.152-7.E8.tar")["version"] == "15.2(7)E8"
    assert upload("cat9k_iosxe.17.15.05.SPA.bin")["version"] == "17.15.05"
    # IOS XE 3.x names its own release first, then the IOS one.
    assert upload("cat3k_caa-universalk9.SPA.03.06.06E.152-2.E6.bin")["version"] == "03.06.06"
    assert upload("cat3k_caa-universalk9.SPA.03.03.05SE.150-1.EZ5.bin")["version"] == "03.03.05"
    assert upload("custom.bin")["version"] == ""

    # A row stored before the name could be read, with no version.
    old = upload("c2900-universalk9-mz.SPA.159-3.M3.bin")
    assert client.patch(f"/api/upgrades/images/{old['id']}", json={"version": ""}).status_code == 200
    assert client.get(f"/api/upgrades/images/{old['id']}").json()["version"] == "15.9(3)M3"
    listed = {img["filename"]: img["version"] for img in client.get("/api/upgrades/images").json()}
    assert listed["c2900-universalk9-mz.SPA.159-3.M3.bin"] == "15.9(3)M3"


def test_losing_concurrent_upload_keeps_the_stored_file(image_client, monkeypatch):
    """Two uploads of one name can both pass the early duplicate check; the
    one whose row insert loses must leave the stored file as it was."""
    client, images_dir = image_client
    first = client.post(
        "/api/upgrades/images",
        files={"file": ("race.bin", io.BytesIO(b"first-image"), "application/octet-stream")},
    )
    assert first.status_code == 200, first.text

    # The second request checked before the first one's row existed.
    async def not_found_yet(_filename):
        return None

    monkeypatch.setattr(upgrades.db, "get_upgrade_image_by_filename", not_found_yet)
    second = client.post(
        "/api/upgrades/images",
        files={"file": ("race.bin", io.BytesIO(b"second-image-longer"), "application/octet-stream")},
    )

    assert second.status_code == 409, second.text
    assert (images_dir / "race.bin").read_bytes() == b"first-image"
    assert sorted(p.name for p in images_dir.iterdir()) == ["race.bin"]


def test_upload_rejects_invalid_filename(image_client):
    client, images_dir = image_client
    resp = client.post(
        "/api/upgrades/images",
        files={"file": ("bad name.bin", io.BytesIO(b"x"), "application/octet-stream")},
    )
    assert resp.status_code == 400, resp.text
    assert images_dir.exists() is False or list(images_dir.iterdir()) == []


def test_upload_returns_503_when_storage_not_writable(image_client, monkeypatch):
    client, _images_dir = image_client

    def _fail_verify() -> None:
        raise OSError("permission denied")

    monkeypatch.setattr(upgrades, "_verify_software_images_writable", _fail_verify)
    resp = client.post(
        "/api/upgrades/images",
        files={"file": ("test.bin", io.BytesIO(b"x"), "application/octet-stream")},
    )
    assert resp.status_code == 503, resp.text
    assert "unable to store" in resp.json()["error"]["message"].lower()


def test_find_existing_image_path_prefers_primary(tmp_path, monkeypatch):
    primary = tmp_path / "state" / "software_images"
    legacy = tmp_path / "repo" / "software_images"
    primary.mkdir(parents=True)
    legacy.mkdir(parents=True)
    name = "cat9k_iosxe.17.15.05.SPA.bin"
    (primary / name).write_bytes(b"primary")
    (legacy / name).write_bytes(b"legacy")

    monkeypatch.setattr(upgrades, "SOFTWARE_IMAGES_DIR", str(primary))
    monkeypatch.setattr(upgrades, "_REPO_ROOT", str(tmp_path / "repo"))

    found = upgrades._find_existing_image_path(name)
    assert found == str(primary / name)


def test_find_existing_image_path_falls_back_to_legacy_dir(tmp_path, monkeypatch):
    """A file uploaded under the older repo-root scheme is still found."""
    primary = tmp_path / "state" / "software_images"
    legacy = tmp_path / "repo" / "software_images"
    primary.mkdir(parents=True)
    legacy.mkdir(parents=True)
    name = "cat9k_iosxe.17.15.05.SPA.bin"
    (legacy / name).write_bytes(b"legacy")  # only exists in the legacy location

    monkeypatch.setattr(upgrades, "SOFTWARE_IMAGES_DIR", str(primary))
    monkeypatch.setattr(upgrades, "_REPO_ROOT", str(tmp_path / "repo"))

    found = upgrades._find_existing_image_path(name)
    assert found == str(legacy / name)


def test_find_existing_image_path_returns_none_when_absent(tmp_path, monkeypatch):
    primary = tmp_path / "state" / "software_images"
    primary.mkdir(parents=True)
    monkeypatch.setattr(upgrades, "SOFTWARE_IMAGES_DIR", str(primary))
    monkeypatch.setattr(upgrades, "_REPO_ROOT", str(tmp_path / "repo"))

    assert upgrades._find_existing_image_path("missing.bin") is None


def test_find_existing_image_path_rejects_traversal(tmp_path, monkeypatch):
    primary = tmp_path / "state" / "software_images"
    primary.mkdir(parents=True)
    secret = tmp_path / "secret.bin"
    secret.write_bytes(b"top secret")
    monkeypatch.setattr(upgrades, "SOFTWARE_IMAGES_DIR", str(primary))
    monkeypatch.setattr(upgrades, "_REPO_ROOT", str(tmp_path / "repo"))

    # os.path.basename strips the traversal, so it never escapes the roots.
    assert upgrades._find_existing_image_path("../secret.bin") is None


def _upload(client, name: str):
    return client.post("/api/upgrades/images", files={"file": (name, io.BytesIO(b"image"), "application/octet-stream")})


@pytest.mark.parametrize(
    "name,platform,version",
    [
        ("nxos64-cs.10.6.2.F.bin", "nxos", "10.6(2)"),
        ("nxos.7.0.3.I7.9.bin", "nxos", "7.0(3)I7(9)"),
        ("n9000-epld.10.5.2.F.img", "nxos_epld", "10.5(2)"),
        ("cat9k_iosxe.17.15.05.SPA.bin", "iosxe", "17.15.05"),
    ],
)
def test_upload_records_the_platform_and_release_of_the_file(image_client, name, platform, version):
    client, _images_dir = image_client
    resp = _upload(client, name)
    assert resp.status_code == 200, resp.text
    assert (resp.json()["platform"], resp.json()["version"]) == (platform, version)
    (stored,) = client.get("/api/upgrades/images").json()
    assert (stored["platform"], stored["version"]) == (platform, version)


@pytest.mark.parametrize("name", ["nxos64-cs.latest.bin", "n9000-epld.latest.img", "nxos.CSCxx00000-1.0.0.rpm"])
def test_upload_refuses_an_nxos_file_that_is_not_an_image(image_client, name):
    client, images_dir = image_client
    resp = _upload(client, name)
    assert resp.status_code == 400, resp.text
    assert "is not the name of an NX-OS image" in resp.json()["error"]["message"]
    assert client.get("/api/upgrades/images").json() == []
    assert not images_dir.exists() or list(images_dir.iterdir()) == []
