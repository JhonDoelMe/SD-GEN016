# -*- coding: utf-8 -*-
import importlib.util
from pathlib import Path


def _load_builder():
    script_path = Path(__file__).resolve().parents[2] / "scripts" / "build_install_zip.py"
    spec = importlib.util.spec_from_file_location("build_install_zip", script_path)
    mod = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(mod)
    return mod


def test_install_zip_strict_allowlist():
    builder = _load_builder()
    inc = builder.should_include

    # Must INCLUDE runtime/hosting essentials
    for path in (
        "backend/app/main.py",
        "backend/alembic/env.py",
        "backend/requirements.txt",
        "frontend/index.html",
        "frontend/js/core.js",
        "alembic.ini",
        "Dockerfile",
        "docker-compose.yml",
        ".dockerignore",
        ".env.example",
        "docker/nginx.conf",
        "docker/ssl/.gitkeep",
        "uploads/.gitkeep",
        "backups/.gitkeep",
        "version.json",
        "LICENSE",
        "update.py",
        "docs/DEPLOYMENT_VPS.md",
        "docs/USER_AND_ADMIN_MANUAL.md",
    ):
        assert inc(path) is True, f"Expected to include {path}"

    # Must EXCLUDE repo/dev/android/agent/test/secret clutter
    for path in (
        "android/app/build.gradle",
        "android/gradlew",
        "ota-server/app.py",
        "scripts/release_android.ps1",
        "scripts/build_install_zip.py",
        "scripts/bump-version.js",
        "backend/tests/test_auth.py",
        "backend/requirements-dev.txt",
        "AGENT.md",
        "AGENTS.md",
        "CHANGELOG.md",
        "RELEASE_NOTES_v6.0.0.md",
        "README.md",
        "package.json",
        "package-lock.json",
        "capacitor.config.json",
        ".geminiignore",
        ".gitguardian.yml",
        ".gitignore",
        ".env",
        ".ota.env",
        "backend/app/__pycache__/main.cpython-314.pyc",
        "backend/app/local_debug.py",
        "service_desk.db",
        "docs/BUSINESS_RULES.md",
    ):
        assert inc(path) is False, f"Expected to exclude {path}"
