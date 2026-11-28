# -*- coding: utf-8 -*-
import hashlib
import io
import json
import zipfile
from pathlib import Path

import pytest

from backend.app.services.system_update_service import (
    apply_server_update_zip,
    detect_deployment_mode,
    is_allowed_update_path,
)


def _make_fake_update_zip(version_name: str = "6.1.0", version_code: int = 41, include_evil: bool = False) -> bytes:
    buf = io.BytesIO()
    prefix = f"sd-gen016-v{version_name}"
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(f"{prefix}/backend/app/main.py", "# updated main v6.1.0\n")
        zf.writestr(f"{prefix}/backend/requirements.txt", "fastapi==0.115.0\n")
        zf.writestr(f"{prefix}/frontend/index.html", "<html>new</html>\n")
        zf.writestr(
            f"{prefix}/version.json",
            json.dumps({"versionName": version_name, "versionCode": version_code}),
        )
        # Should be ignored even if present in an archive
        zf.writestr(f"{prefix}/data/service_desk.db", "OVERWRITE_ATTEMPT")
        zf.writestr(f"{prefix}/.env", "SECRET=BAD")
        if include_evil:
            zf.writestr("../../evil.txt", "pwned")
    return buf.getvalue()


def test_is_allowed_update_path():
    assert is_allowed_update_path("backend/app/main.py") is True
    assert is_allowed_update_path("frontend/js/admin.js") is True
    assert is_allowed_update_path("update.py") is True
    assert is_allowed_update_path("data/service_desk.db") is False
    assert is_allowed_update_path("data/instance.config.json") is False
    assert is_allowed_update_path("uploads/receipt.jpg") is False
    assert is_allowed_update_path(".env") is False
    assert is_allowed_update_path(".venv/lib/x.py") is False
    assert is_allowed_update_path("../escape.txt") is False


def test_apply_server_update_zip_preserves_data_and_creates_backup(tmp_path: Path):
    # Seed existing shared-hosting installation
    (tmp_path / "backend" / "app").mkdir(parents=True)
    (tmp_path / "backend" / "app" / "main.py").write_text("# old main\n", encoding="utf-8")
    (tmp_path / "backend" / "requirements.txt").write_text("fastapi==0.115.0\n", encoding="utf-8")
    (tmp_path / "frontend").mkdir(parents=True)
    (tmp_path / "frontend" / "index.html").write_text("<html>old</html>\n", encoding="utf-8")
    (tmp_path / "version.json").write_text(json.dumps({"versionName": "6.0.1", "versionCode": 40}), encoding="utf-8")
    (tmp_path / "data").mkdir()
    (tmp_path / "data" / "service_desk.db").write_text("REAL_PROD_DB", encoding="utf-8")
    (tmp_path / ".env").write_text("REAL_ENV=1", encoding="utf-8")
    (tmp_path / "tmp").mkdir()  # Simulate Passenger hosting

    zbytes = _make_fake_update_zip("6.1.0", 41)
    sha = hashlib.sha256(zbytes).hexdigest()

    res = apply_server_update_zip(
        zbytes,
        root=tmp_path,
        expected_sha256=sha,
        run_migrations=False,
        install_deps=False,
    )
    assert res["ok"] is True
    assert res["previous_version"] == "6.0.1"
    assert res["new_version"] == "6.1.0"
    assert res["new_build"] == 41
    assert res["files_updated"] == 4
    assert res["restart_triggered"] is True
    assert (tmp_path / "tmp" / "restart.txt").is_file()

    # Code updated
    assert "# updated main v6.1.0" in (tmp_path / "backend" / "app" / "main.py").read_text(encoding="utf-8")
    assert "<html>new</html>" in (tmp_path / "frontend" / "index.html").read_text(encoding="utf-8")

    # User data & env strictly preserved
    assert (tmp_path / "data" / "service_desk.db").read_text(encoding="utf-8") == "REAL_PROD_DB"
    assert (tmp_path / ".env").read_text(encoding="utf-8") == "REAL_ENV=1"

    # Pre-update backup created
    assert res["backup_file"] and (tmp_path / "backups" / res["backup_file"]).is_file()


def test_apply_server_update_zip_rejects_bad_sha_and_zip_slip(tmp_path: Path):
    zbytes = _make_fake_update_zip("6.1.0", 41)
    with pytest.raises(ValueError, match="SHA-256"):
        apply_server_update_zip(zbytes, root=tmp_path, expected_sha256="0" * 64, run_migrations=False, install_deps=False)

    evil_zip = _make_fake_update_zip("6.1.0", 41, include_evil=True)
    with pytest.raises(ValueError, match="небезпечний шлях"):
        apply_server_update_zip(evil_zip, root=tmp_path, run_migrations=False, install_deps=False)


@pytest.mark.asyncio
async def test_system_update_status_endpoint(client, superadmin_auth):
    res = await client.get("/api/v1/system/update/status", headers=superadmin_auth)
    assert res.status_code == 200
    data = res.json()
    assert data["mode"] in ("shared_hosting", "docker", "readonly")
    assert "current_version" in data
    assert "current_build" in data
