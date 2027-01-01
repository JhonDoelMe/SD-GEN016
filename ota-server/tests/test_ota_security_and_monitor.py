"""Security, key-rotation, manifest-binding, staging/rollback, and Release Monitor tests."""

from __future__ import annotations

import base64
import hashlib
import io
import json
import sys
import zipfile
from pathlib import Path

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
from fastapi.testclient import TestClient

OTA_DIR = Path(__file__).resolve().parents[1]
if str(OTA_DIR) not in sys.path:
    sys.path.insert(0, str(OTA_DIR))

from app import create_ota_app  # noqa: E402
from monitor import ReleaseMonitor  # noqa: E402
from signing import build_canonical_manifest, canonical_manifest_bytes, compute_key_id  # noqa: E402


def _gen_keypair() -> tuple[Ed25519PrivateKey, str, bytes]:
    priv = Ed25519PrivateKey.generate()
    pub_raw = priv.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
    return priv, compute_key_id(pub_raw), pub_raw


def _sign_manifest(
    priv: Ed25519PrivateKey,
    key_id: str,
    channel: str,
    version_name: str,
    version_code: int,
    payload: bytes,
    min_native: int = 0,
) -> tuple[str, str]:
    manifest = build_canonical_manifest(
        channel=channel,
        version_name=version_name,
        version_code=version_code,
        sha256=hashlib.sha256(payload).hexdigest(),
        file_size=len(payload),
        key_id=key_id,
        min_native_version_code=min_native,
    )
    raw = canonical_manifest_bytes(manifest)
    sig_b64 = base64.b64encode(priv.sign(raw)).decode("ascii")
    return raw.decode("utf-8"), sig_b64


def _fake_server_zip(version: str = "6.10.0") -> bytes:
    buf = io.BytesIO()
    prefix = f"sd-gen016-v{version}"
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_STORED) as zf:
        zf.writestr(f"{prefix}/backend/app/main.py", ("print('ok')\n" * 60).encode("utf-8"))
        zf.writestr(f"{prefix}/docker-compose.yml", b"services:\n  app:\n    build: .\n")
    return buf.getvalue()


def _fake_web_zip(tag: str = "v6.10.0") -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("index.html", f"<!doctype html><html><body>{tag}</body></html>" * 10)
        zf.writestr("frontend/js/ota-updater.js", "// ota" * 20)
    return buf.getvalue()


def _fake_apk(tag: str = "apk") -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_STORED) as zf:
        zf.writestr("AndroidManifest.xml", (tag * 200).encode("utf-8"))
        zf.writestr("classes.dex", b"dex\n035\x00" + (tag * 100).encode("utf-8"))
    return buf.getvalue()


def test_server_zip_mandatory_signature_and_tamper_rejection(tmp_path: Path) -> None:
    priv1, kid1, pub1 = _gen_keypair()
    priv2, kid2, _ = _gen_keypair()
    token = "admin-token-secure-1234567890"
    headers = {"X-OTA-Admin-Token": token}

    app = create_ota_app(
        data_dir=str(tmp_path),
        admin_token=token,
        public_keyring={kid1: pub1},
        require_server_signature=True,
    )
    client = TestClient(app)
    zbytes = _fake_server_zip("6.10.0")

    # 1. Missing signature rejected
    r_missing = client.post(
        "/ota/api/server/releases",
        headers=headers,
        files={"file": ("srv.zip", io.BytesIO(zbytes), "application/zip")},
        data={"version_code": "73", "version_name": "6.10.0"},
    )
    assert r_missing.status_code == 400
    assert "підпис" in r_missing.json()["detail"].lower()

    # 2. Signed with unknown key rejected
    man_bad_k, sig_bad_k = _sign_manifest(priv2, kid2, "server", "6.10.0", 73, zbytes)
    r_unk = client.post(
        "/ota/api/server/releases",
        headers=headers,
        files={"file": ("srv.zip", io.BytesIO(zbytes), "application/zip")},
        data={
            "version_code": "73",
            "version_name": "6.10.0",
            "signature_ed25519": sig_bad_k,
            "key_id": kid2,
            "signed_manifest": man_bad_k,
        },
    )
    assert r_unk.status_code == 400
    assert "key_id" in r_unk.json()["detail"]

    # 3. Valid manifest signature accepted
    man_ok, sig_ok = _sign_manifest(priv1, kid1, "server", "6.10.0", 73, zbytes)
    r_ok = client.post(
        "/ota/api/server/releases",
        headers=headers,
        files={"file": ("srv.zip", io.BytesIO(zbytes), "application/zip")},
        data={
            "version_code": "73",
            "version_name": "6.10.0",
            "signature_ed25519": sig_ok,
            "key_id": kid1,
            "signed_manifest": man_ok,
        },
    )
    assert r_ok.status_code == 201
    assert r_ok.json()["signature_verified"] is True
    assert r_ok.json()["signature_status"] == "verified"
    assert r_ok.json()["key_id"] == kid1

    # 4. Tampered bytes with valid old manifest rejected; active v73 untouched
    tampered = zbytes + b"TAMPER"
    r_tamp = client.post(
        "/ota/api/server/releases",
        headers=headers,
        files={"file": ("srv.zip", io.BytesIO(tampered), "application/zip")},
        data={
            "version_code": "74",
            "version_name": "6.10.1",
            "signature_ed25519": sig_ok,
            "key_id": kid1,
            "signed_manifest": man_ok,
        },
    )
    assert r_tamp.status_code == 400
    assert client.get("/ota/api/server/latest").json()["version_code"] == 73

    # 5. Wrong version_code in manifest rejected
    man_wrong_v, sig_wrong_v = _sign_manifest(priv1, kid1, "server", "6.10.0", 99, zbytes)
    r_ver = client.post(
        "/ota/api/server/releases",
        headers=headers,
        files={"file": ("srv.zip", io.BytesIO(zbytes), "application/zip")},
        data={
            "version_code": "74",
            "version_name": "6.10.1",
            "signature_ed25519": sig_wrong_v,
            "key_id": kid1,
            "signed_manifest": man_wrong_v,
        },
    )
    assert r_ver.status_code == 400

    # 6. Audit log recorded both ok and rejected uploads
    logs = client.get("/ota/api/audit", headers=headers).json()["logs"]
    outcomes = {entry["outcome"] for entry in logs}
    assert "ok" in outcomes and "rejected" in outcomes


def test_key_rotation_and_legacy_raw_signature_and_disk_cleanup(tmp_path: Path) -> None:
    priv_old, kid_old, pub_old = _gen_keypair()
    priv_new, kid_new, pub_new = _gen_keypair()
    token = "admin-token-rotate-1234567890"
    headers = {"X-OTA-Admin-Token": token}

    app = create_ota_app(
        data_dir=str(tmp_path),
        admin_token=token,
        public_keyring={kid_old: pub_old, kid_new: pub_new},
        require_server_signature=True,
    )
    client = TestClient(app)

    # Legacy raw-bytes signature signed by old key
    zip1 = _fake_server_zip("6.9.0")
    raw_sig = base64.b64encode(priv_old.sign(zip1)).decode("ascii")
    r1 = client.post(
        "/ota/api/server/releases",
        headers=headers,
        files={"file": ("srv1.zip", io.BytesIO(zip1), "application/zip")},
        data={"version_code": "71", "version_name": "6.9.0", "signature_ed25519": raw_sig, "key_id": kid_old},
    )
    assert r1.status_code == 201
    assert r1.json()["signature_verified"] is True

    # New manifest signed by rotated new key
    zip2 = _fake_server_zip("6.10.0")
    man2, sig2 = _sign_manifest(priv_new, kid_new, "server", "6.10.0", 73, zip2)
    r2 = client.post(
        "/ota/api/server/releases",
        headers=headers,
        files={"file": ("srv2.zip", io.BytesIO(zip2), "application/zip")},
        data={
            "version_code": "73",
            "version_name": "6.10.0",
            "signature_ed25519": sig2,
            "key_id": kid_new,
            "signed_manifest": man2,
        },
    )
    assert r2.status_code == 201
    assert r2.json()["key_id"] == kid_new

    # Delete inactive v71 and verify file is actually removed from disk (_safe_unlink fix)
    old_file = tmp_path / "server_packages" / "sd-gen016-server-v6.9.0-b71.zip"
    assert old_file.is_file()
    assert client.delete("/ota/api/server/releases/71", headers=headers).status_code == 200
    assert not old_file.exists()


def test_corrupted_upload_does_not_replace_active_release(tmp_path: Path) -> None:
    token = "admin-token-corrupt-1234567890"
    headers = {"X-OTA-Admin-Token": token}
    app = create_ota_app(data_dir=str(tmp_path), admin_token=token, require_server_signature=False)
    client = TestClient(app)

    good = _fake_server_zip("6.10.0")
    assert client.post(
        "/ota/api/server/releases",
        headers=headers,
        files={"file": ("good.zip", io.BytesIO(good), "application/zip")},
        data={"version_code": "73", "version_name": "6.10.0"},
    ).status_code == 201

    # Truncated/corrupted ZIP with PK header
    bad = b"PK\x03\x04" + b"\x00" * 1024
    r_bad = client.post(
        "/ota/api/server/releases",
        headers=headers,
        files={"file": ("bad.zip", io.BytesIO(bad), "application/zip")},
        data={"version_code": "74", "version_name": "6.10.1"},
    )
    assert r_bad.status_code == 400
    assert client.get("/ota/api/server/latest").json()["version_code"] == 73
    assert list((tmp_path / ".staging").iterdir()) == []


def test_web_ota_signed_manifest_verification(tmp_path: Path) -> None:
    priv, kid, pub = _gen_keypair()
    token = "admin-token-web-sig-1234567890"
    headers = {"X-OTA-Admin-Token": token}
    app = create_ota_app(
        data_dir=str(tmp_path),
        admin_token=token,
        public_keyring={kid: pub},
        require_web_signature=True,
    )
    client = TestClient(app)

    web_zip = _fake_web_zip("v6.10.0")
    # Missing signature rejected when required
    assert client.post(
        "/ota/api/web/releases",
        headers=headers,
        files={"file": ("web.zip", io.BytesIO(web_zip), "application/zip")},
        data={"web_build": "73", "version_name": "6.10.0", "min_native_version_code": "27"},
    ).status_code == 400

    # Valid signature accepted and exposed in /ota/api/web/latest
    man, sig = _sign_manifest(priv, kid, "web", "6.10.0", 73, web_zip, min_native=27)
    r_ok = client.post(
        "/ota/api/web/releases",
        headers=headers,
        files={"file": ("web.zip", io.BytesIO(web_zip), "application/zip")},
        data={
            "web_build": "73",
            "version_name": "6.10.0",
            "min_native_version_code": "27",
            "signature_ed25519": sig,
            "key_id": kid,
            "signed_manifest": man,
        },
    )
    assert r_ok.status_code == 201
    latest = client.get("/ota/api/web/latest?current_native_code=72&current_web_build=72").json()
    assert latest["signature_status"] == "verified"
    assert latest["key_id"] == kid
    assert latest["signed_manifest"] == man
    assert latest["web_update_available"] is True


def test_release_monitor_states_unknown_error_warning_and_ok(tmp_path: Path) -> None:
    priv, kid, pub = _gen_keypair()
    token = "super-secret-admin-token-999999"
    gh_secret = "ghp_SUPER_SECRET_NEVER_LEAK"
    headers = {"X-OTA-Admin-Token": token}

    def _seed_all(client: TestClient, ver: str = "6.10.0", code: int = 73) -> None:
        apk = _fake_apk(ver)
        assert client.post(
            "/ota/api/releases",
            headers=headers,
            files={"file": ("app.apk", io.BytesIO(apk), "application/vnd.android.package-archive")},
            data={"version_code": str(code), "version_name": ver},
        ).status_code == 201

        web = _fake_web_zip(ver)
        wman, wsig = _sign_manifest(priv, kid, "web", ver, code, web, min_native=27)
        assert client.post(
            "/ota/api/web/releases",
            headers=headers,
            files={"file": ("web.zip", io.BytesIO(web), "application/zip")},
            data={
                "web_build": str(code),
                "version_name": ver,
                "min_native_version_code": "27",
                "signature_ed25519": wsig,
                "key_id": kid,
                "signed_manifest": wman,
            },
        ).status_code == 201

        srv = _fake_server_zip(ver)
        sman, ssig = _sign_manifest(priv, kid, "server", ver, code, srv)
        assert client.post(
            "/ota/api/server/releases",
            headers=headers,
            files={"file": ("srv.zip", io.BytesIO(srv), "application/zip")},
            data={
                "version_code": str(code),
                "version_name": ver,
                "signature_ed25519": ssig,
                "key_id": kid,
                "signed_manifest": sman,
            },
        ).status_code == 201

    # Case 1: GitHub API rate limit (403) -> UNKNOWN, never OK, no secret leak
    def fetch_403(url: str, hdrs: dict, timeout: float) -> tuple[int, str]:
        return 403, '{"message": "API rate limit exceeded"}'

    mon_403 = ReleaseMonitor(github_token=gh_secret, fetch_fn=fetch_403)
    app1 = create_ota_app(data_dir=str(tmp_path / "c1"), admin_token=token, public_keyring={kid: pub}, monitor=mon_403)
    c1 = TestClient(app1)
    _seed_all(c1)
    st1 = c1.get("/ota/api/status").json()
    assert st1["overall_status"] == "UNKNOWN"
    assert st1["github"]["source"]["status"] == "UNKNOWN"
    assert st1["github"]["release"]["status"] == "UNKNOWN"
    assert st1["github"]["ci"]["status"] == "UNKNOWN"
    raw_st1 = json.dumps(st1)
    assert token not in raw_st1 and gh_secret not in raw_st1

    # Case 2: All match + CI success -> OK
    vj_b64 = base64.b64encode(json.dumps({"versionName": "6.10.0", "versionCode": 73}).encode()).decode()

    def fetch_ok(url: str, hdrs: dict, timeout: float) -> tuple[int, str]:
        if "contents/version.json" in url:
            return 200, json.dumps({"content": vj_b64})
        if "/commits/" in url:
            return 200, json.dumps({"sha": "c5bbc96abcdef1234567890"})
        if "/releases/latest" in url:
            return 200, json.dumps({"tag_name": "v6.10.0", "html_url": "https://github.com/x/y/releases/tag/v6.10.0"})
        if "/actions/runs" in url:
            return 200, json.dumps({"workflow_runs": [{"run_number": 160, "status": "completed", "conclusion": "success", "head_sha": "c5bbc96"}]})
        return 404, "{}"

    mon_ok = ReleaseMonitor(github_token=gh_secret, fetch_fn=fetch_ok)
    app2 = create_ota_app(data_dir=str(tmp_path / "c2"), admin_token=token, public_keyring={kid: pub}, monitor=mon_ok)
    c2 = TestClient(app2)
    _seed_all(c2)
    # Without Local Gate report, overall status is UNKNOWN (never falsely OK)
    assert c2.get("/ota/api/status").json()["overall_status"] == "UNKNOWN"
    assert c2.post(
        "/ota/api/ci/report",
        headers=headers,
        json={"status": "PASS", "commit_sha": "c5bbc96abcdef1234567890", "version": "6.10.0", "android_version_code": 73},
    ).status_code == 201
    st2 = c2.get("/ota/api/status").json()
    assert st2["overall_status"] == "OK"
    assert st2["mismatches"] == []
    assert st2["versions"] == {
        "source_version": "6.10.0",
        "github_release_version": "6.10.0",
        "ota_android_version": "6.10.0",
        "ota_web_version": "6.10.0",
        "ota_server_package_version": "6.10.0",
    }

    # Landing page renders Release Monitor with all 5 version keys
    landing = c2.get("/ota/")
    assert landing.status_code == 200
    assert "Release Monitor" in landing.text
    for key in ("source_version", "github_release_version", "ota_android_version", "ota_web_version", "ota_server_package_version"):
        assert key in landing.text
    assert token not in landing.text and gh_secret not in landing.text

    # Case 3: Local Gate FAIL -> ERROR; GitHub Actions failure alone stays isolated in github_actions
    def fetch_ci_fail(url: str, hdrs: dict, timeout: float) -> tuple[int, str]:
        if "/actions/runs" in url:
            return 200, json.dumps({"workflow_runs": [{"run_number": 159, "status": "completed", "conclusion": "failure", "head_sha": "deadbeef"}]})
        return fetch_ok(url, hdrs, timeout)

    mon_fail = ReleaseMonitor(fetch_fn=fetch_ci_fail)
    app3 = create_ota_app(data_dir=str(tmp_path / "c3"), admin_token=token, public_keyring={kid: pub}, monitor=mon_fail)
    c3 = TestClient(app3)
    _seed_all(c3)
    assert c3.post(
        "/ota/api/ci/report",
        headers=headers,
        json={"status": "PASS", "commit_sha": "c5bbc96abcdef1234567890", "version": "6.10.0", "android_version_code": 73},
    ).status_code == 201
    st3_pass = c3.get("/ota/api/status").json()
    assert st3_pass["overall_status"] == "OK"
    assert st3_pass["github"]["github_actions"]["status"] == "ERROR"

    assert c3.post(
        "/ota/api/ci/report",
        headers=headers,
        json={"status": "FAIL", "commit_sha": "c5bbc96abcdef1234567890", "version": "6.10.0", "android_version_code": 73},
    ).status_code == 201
    st3 = c3.get("/ota/api/status").json()
    assert st3["overall_status"] == "ERROR"
    assert st3["github"]["ci"]["status"] == "ERROR"

    # Case 4: Version mismatch -> WARNING
    vj_new = base64.b64encode(json.dumps({"versionName": "6.11.0", "versionCode": 74}).encode()).decode()

    def fetch_mismatch(url: str, hdrs: dict, timeout: float) -> tuple[int, str]:
        if "contents/version.json" in url:
            return 200, json.dumps({"content": vj_new})
        return fetch_ok(url, hdrs, timeout)

    mon_mis = ReleaseMonitor(fetch_fn=fetch_mismatch)
    app4 = create_ota_app(data_dir=str(tmp_path / "c4"), admin_token=token, public_keyring={kid: pub}, monitor=mon_mis)
    c4 = TestClient(app4)
    _seed_all(c4, ver="6.10.0", code=73)
    st4 = c4.get("/ota/api/status").json()
    assert st4["overall_status"] == "WARNING"
    assert len(st4["mismatches"]) == 4


def test_local_ci_report_overrides_failed_github_ci(tmp_path: Path) -> None:
    priv, kid, pub = _gen_keypair()
    token = "admin-token-local-ci-1234567890"
    headers = {"X-OTA-Admin-Token": token}

    vj_b64 = base64.b64encode(json.dumps({"versionName": "6.10.0", "versionCode": 73}).encode()).decode()

    def fetch_gh_ci_blocked(url: str, hdrs: dict, timeout: float) -> tuple[int, str]:
        if "contents/version.json" in url:
            return 200, json.dumps({"content": vj_b64})
        if "/commits/" in url:
            return 200, json.dumps({"sha": "3d97c5e359c3"})
        if "/releases/latest" in url:
            return 200, json.dumps({"tag_name": "v6.10.0", "html_url": "https://github.com/x/y/releases/tag/v6.10.0"})
        if "/actions/runs" in url:
            return 200, json.dumps({"workflow_runs": [{"run_number": 160, "status": "completed", "conclusion": "failure", "head_sha": "3d97c5e"}]})
        return 404, "{}"

    mon = ReleaseMonitor(ci_mode="local", fetch_fn=fetch_gh_ci_blocked)
    app = create_ota_app(data_dir=str(tmp_path), admin_token=token, public_keyring={kid: pub}, monitor=mon)
    client = TestClient(app)

    # Seed matching signed artifacts
    apk = _fake_apk("6.10.0")
    assert client.post(
        "/ota/api/releases",
        headers=headers,
        files={"file": ("app.apk", io.BytesIO(apk), "application/vnd.android.package-archive")},
        data={"version_code": "73", "version_name": "6.10.0"},
    ).status_code == 201
    web = _fake_web_zip("6.10.0")
    wman, wsig = _sign_manifest(priv, kid, "web", "6.10.0", 73, web, min_native=27)
    assert client.post(
        "/ota/api/web/releases",
        headers=headers,
        files={"file": ("web.zip", io.BytesIO(web), "application/zip")},
        data={"web_build": "73", "version_name": "6.10.0", "min_native_version_code": "27", "signature_ed25519": wsig, "key_id": kid, "signed_manifest": wman},
    ).status_code == 201
    srv = _fake_server_zip("6.10.0")
    sman, ssig = _sign_manifest(priv, kid, "server", "6.10.0", 73, srv)
    assert client.post(
        "/ota/api/server/releases",
        headers=headers,
        files={"file": ("srv.zip", io.BytesIO(srv), "application/zip")},
        data={"version_code": "73", "version_name": "6.10.0", "signature_ed25519": ssig, "key_id": kid, "signed_manifest": sman},
    ).status_code == 201

    # Before local report -> UNKNOWN
    assert client.get("/ota/api/status").json()["github"]["ci"]["status"] == "UNKNOWN"

    # Unauthenticated report rejected
    assert client.post("/ota/api/ci/report", json={"status": "OK"}).status_code == 401

    # Submit valid local CI report -> overall OK and landing shows Local Release Gate
    rep = client.post(
        "/ota/api/ci/report",
        headers=headers,
        json={
            "status": "OK",
            "commit_sha": "3d97c5e359c3",
            "version_name": "6.10.0",
            "version_code": 73,
            "summary": "Усі локальні перевірки пройдено (5/5)",
            "checks": {"pytest": "OK", "js_syntax": "OK"},
        },
    )
    assert rep.status_code == 201
    st = client.get("/ota/api/status").json()
    assert st["overall_status"] == "OK"
    assert st["github"]["ci"]["source"] == "local"
    assert st["github"]["ci"]["status"] == "OK"
    # Separate GitHub Actions manual status must be exposed without overriding Local Gate
    assert "github_actions" in st["github"]
    assert "label" in st["github"]["github_actions"]
    assert "Local Release Gate" in client.get("/ota/").text or "CI: OK (Local Gate)" in client.get("/ota/").text

    # Dedicated OTA_CI_REPORT_TOKEN support & forged/invalid JSON/SHA rejection
    app_ci = create_ota_app(
        data_dir=str(tmp_path / "ci_tok"),
        admin_token=token,
        ci_report_token="dedicated-ci-token-xyz-1234567890",
        public_keyring={kid: pub},
        monitor=mon,
    )
    c_ci = TestClient(app_ci)
    assert c_ci.post("/ota/api/ci/report", json={"status": "PASS"}).status_code == 401
    assert c_ci.post("/ota/api/ci/report", headers={"X-OTA-CI-Token": "wrong"}, json={"status": "PASS"}).status_code == 401
    assert c_ci.post("/ota/api/ci/report", headers={"X-OTA-CI-Token": "dedicated-ci-token-xyz-1234567890"}, json={"status": "PASS", "commit_sha": "not-a-sha!"}).status_code == 422

    # Valid PASS report with dirty working tree flag
    r_dirty = c_ci.post(
        "/ota/api/ci/report",
        headers={"X-OTA-CI-Token": "dedicated-ci-token-xyz-1234567890"},
        json={
            "status": "PASS",
            "commit_sha": "3d97c5e359c3",
            "branch": "main",
            "version": "6.10.0",
            "android_version_code": 73,
            "working_tree_clean": False,
            "tests_total": 300,
            "tests_passed": 299,
            "tests_failed": 0,
            "tests_skipped": 1,
            "duration_seconds": 42.5,
            "runner": "local-windows-pwsh",
            "report_version": "1",
            "summary": "Усі перевірки пройдено",
        },
    )
    assert r_dirty.status_code == 201
    assert r_dirty.json()["status"] == "PASS"
    assert r_dirty.json()["working_tree_clean"] is False
    assert r_dirty.json()["tests_total"] == 300

    # STALE detection when report commit_sha != GitHub main commit_sha
    r_stale = c_ci.post(
        "/ota/api/ci/report",
        headers={"X-OTA-CI-Token": "dedicated-ci-token-xyz-1234567890"},
        json={"status": "PASS", "commit_sha": "000000000000", "version": "6.10.0"},
    )
    assert r_stale.status_code == 201
    st_stale = c_ci.get("/ota/api/status").json()
    assert st_stale["github"]["ci"]["is_stale"] is True
    assert st_stale["github"]["ci"]["label"] == "Local Gate: STALE"
    assert st_stale["github"]["ci"]["status"] == "WARNING"


def test_apk_cert_fingerprint_enforcement_and_bypass_rejection(tmp_path: Path) -> None:
    import pytest

    token = "admin-token-cert-guard-1234567890"
    headers = {"X-OTA-Admin-Token": token}
    expected_cert = "e2a4ec0903e020fc143bbaba93ed4d357fd13e134a2069c95b3d3a85291f3597"

    # Fail-closed production startup: missing keys or disabled server signature MUST block startup
    with pytest.raises(RuntimeError, match="OTA_REQUIRE_SERVER_SIGNATURE"):
        create_ota_app(
            data_dir=str(tmp_path / "strict1"),
            admin_token=token,
            require_server_signature=False,
            strict_startup=True,
        )
    with pytest.raises(RuntimeError, match="Ed25519"):
        create_ota_app(
            data_dir=str(tmp_path / "strict2"),
            admin_token=token,
            public_keyring={},
            require_server_signature=True,
            strict_startup=True,
        )

    app = create_ota_app(
        data_dir=str(tmp_path / "cert"),
        admin_token=token,
        expected_apk_cert_sha256=expected_cert,
        require_server_signature=True,
    )
    client = TestClient(app)
    unsigned_apk = _fake_apk("bypass")

    # Bypass 1: unsigned APK with NO client cert rejected
    assert client.post(
        "/ota/api/releases",
        headers=headers,
        files={"file": ("app.apk", io.BytesIO(unsigned_apk), "application/vnd.android.package-archive")},
        data={"version_code": "75", "version_name": "6.11.1"},
    ).status_code == 400

    # Bypass 2: SPOOFED client apk_cert_sha256 on unsigned APK MUST be rejected (server never trusts client)
    spoof_res = client.post(
        "/ota/api/releases",
        headers=headers,
        files={"file": ("app.apk", io.BytesIO(unsigned_apk), "application/vnd.android.package-archive")},
        data={"version_code": "75", "version_name": "6.11.1", "apk_cert_sha256": expected_cert},
    )
    assert spoof_res.status_code == 400

    # Bypass 3: mismatched client cert rejected
    assert client.post(
        "/ota/api/releases",
        headers=headers,
        files={"file": ("app.apk", io.BytesIO(unsigned_apk), "application/vnd.android.package-archive")},
        data={"version_code": "75", "version_name": "6.11.1", "apk_cert_sha256": "0" * 64},
    ).status_code == 400

    # Bypass 4: Server ZIP with require_server_signature=True and missing keys rejected
    srv = _fake_server_zip("6.11.1")
    srv_res = client.post(
        "/ota/api/server/releases",
        headers=headers,
        files={"file": ("srv.zip", io.BytesIO(srv), "application/zip")},
        data={"version_code": "75", "version_name": "6.11.1"},
    )
    assert srv_res.status_code == 400
