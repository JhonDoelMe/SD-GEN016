import base64
import hashlib
import io
import json
import zipfile
from pathlib import Path
from unittest.mock import patch

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from backend.app.config import settings
from backend.app.services.system_update_service import apply_server_update_zip

REPO_ROOT = Path(__file__).resolve().parents[2]


def _make_zip(ver: str = "6.13.0", code: int = 76, extra=None) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("backend/app/main.py", f"# v{ver}\n")
        zf.writestr("version.json", json.dumps({"versionName": ver, "versionCode": code}))
        if extra:
            for item in extra:
                if len(item) == 3:
                    name, content, ext_attr = item
                    zi = zipfile.ZipInfo(name)
                    zi.external_attr = ext_attr
                    zf.writestr(zi, content)
                else:
                    zf.writestr(item[0], item[1])
    return buf.getvalue()


def _init_root(tmp_path: Path, ver: str = "6.12.0", code: int = 75) -> Path:
    root = tmp_path / "app"
    (root / "backend" / "app").mkdir(parents=True)
    (root / "backend" / "app" / "main.py").write_text(f"# v{ver}\n", encoding="utf-8")
    (root / "version.json").write_text(json.dumps({"versionName": ver, "versionCode": code}), encoding="utf-8")
    return root


def test_k1_unsigned_blocked_in_production_and_key_override_blocked(tmp_path):
    root = _init_root(tmp_path)
    orig_env, orig_req, orig_pub = settings.APP_ENV, settings.OTA_REQUIRE_SIGNATURE, settings.OTA_ED25519_PUBLIC_KEY
    try:
        # Unsigned blocked when APP_ENV=production
        settings.APP_ENV = "production"
        settings.OTA_REQUIRE_SIGNATURE = False
        settings.OTA_ED25519_PUBLIC_KEY = ""
        with pytest.raises(ValueError, match="OTA_ED25519_PUBLIC_KEY"):
            apply_server_update_zip(_make_zip(), root=root, run_migrations=False, install_deps=False)

        # Caller public_key_b64 CANNOT override configured OTA_ED25519_PUBLIC_KEY
        real_priv = Ed25519PrivateKey.generate()
        real_pub_b64 = base64.b64encode(
            real_priv.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
        ).decode()
        attacker_priv = Ed25519PrivateKey.generate()
        attacker_pub_b64 = base64.b64encode(
            attacker_priv.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
        ).decode()
        evil_zip = _make_zip("9.9.9", 999)
        evil_sig = base64.b64encode(attacker_priv.sign(evil_zip)).decode()

        settings.OTA_REQUIRE_SIGNATURE = True
        settings.OTA_ED25519_PUBLIC_KEY = real_pub_b64
        with pytest.raises(ValueError, match="підпис"):
            apply_server_update_zip(
                evil_zip,
                root=root,
                signature_ed25519=evil_sig,
                public_key_b64=attacker_pub_b64,
                run_migrations=False,
                install_deps=False,
            )

        # Valid signature with configured key succeeds
        good_zip = _make_zip("6.13.0", 76)
        good_sig = base64.b64encode(real_priv.sign(good_zip)).decode()
        good_sha = hashlib.sha256(good_zip).hexdigest()
        res = apply_server_update_zip(
            good_zip,
            root=root,
            expected_sha256=good_sha,
            signature_ed25519=good_sig,
            run_migrations=False,
            install_deps=False,
        )
        assert res["ok"] is True
        assert res["new_version"] == "6.13.0"
    finally:
        settings.APP_ENV, settings.OTA_REQUIRE_SIGNATURE, settings.OTA_ED25519_PUBLIC_KEY = (
            orig_env,
            orig_req,
            orig_pub,
        )


def test_k2_downgrade_duplicate_symlink_and_code_rollback(tmp_path):
    root = _init_root(tmp_path, "6.12.0", 75)
    orig_env, orig_req, orig_pub = settings.APP_ENV, settings.OTA_REQUIRE_SIGNATURE, settings.OTA_ED25519_PUBLIC_KEY
    try:
        settings.APP_ENV = "testing"
        settings.OTA_REQUIRE_SIGNATURE = False
        settings.OTA_ED25519_PUBLIC_KEY = ""

        # Downgrade blocked
        with pytest.raises(ValueError, match="downgrade"):
            apply_server_update_zip(_make_zip("5.0.0", 10), root=root, run_migrations=False, install_deps=False)

        # Duplicate ZIP entry blocked
        dup_zip = _make_zip("6.13.0", 76, extra=[("backend/app/main.py", "# DUP\n")])
        with pytest.raises(ValueError, match="дублікат"):
            apply_server_update_zip(dup_zip, root=root, run_migrations=False, install_deps=False)

        # Symlink blocked
        sym_zip = _make_zip("6.13.0", 76, extra=[("backend/app/link.py", "/etc/passwd", 0o120777 << 16)])
        with pytest.raises(ValueError, match="символьне посилання"):
            apply_server_update_zip(sym_zip, root=root, run_migrations=False, install_deps=False)

        # SHA-256 mismatch blocked
        ok_zip = _make_zip("6.13.0", 76)
        with pytest.raises(ValueError, match="SHA-256"):
            apply_server_update_zip(
                ok_zip,
                root=root,
                expected_sha256="0" * 64,
                run_migrations=False,
                install_deps=False,
            )

        # Code rollback on mid-update alembic failure
        with patch("backend.app.services.system_update_service.subprocess.run", side_effect=RuntimeError("alembic failed")):
            with pytest.raises(RuntimeError, match="alembic failed"):
                apply_server_update_zip(ok_zip, root=root, run_migrations=True, install_deps=False)
        assert (root / "backend" / "app" / "main.py").read_text(encoding="utf-8") == "# v6.12.0\n"
        assert json.loads((root / "version.json").read_text(encoding="utf-8"))["versionName"] == "6.12.0"
    finally:
        settings.APP_ENV, settings.OTA_REQUIRE_SIGNATURE, settings.OTA_ED25519_PUBLIC_KEY = (
            orig_env,
            orig_req,
            orig_pub,
        )


def test_k3_k4_web_ota_manager_and_env_example_guards():
    mgr = (REPO_ROOT / "android/app/src/main/java/ua/pp/sdgen/app/WebOtaManager.java").read_text(encoding="utf-8")
    env_ex = (REPO_ROOT / ".env.example").read_text(encoding="utf-8")

    # K-3: synchronous commit() used for critical Web-OTA rollback state
    assert ".commit();" in mgr
    assert "capPrefs.edit().putString(CAP_SERVER_PATH" in mgr
    assert ".putInt(KEY_PENDING_ATTEMPTS, attempts + 1).commit();" in mgr

    # K-4: backupDir atomic swap & duplicate entry guard
    assert "backupDir" in mgr
    assert "seenNames" in mgr

    # MP-2: OTA env keys documented in .env.example
    assert "OTA_ED25519_PUBLIC_KEY=" in env_ex
    assert "OTA_REQUIRE_SIGNATURE=" in env_ex
