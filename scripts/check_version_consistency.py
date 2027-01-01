"""Verify versionName and versionCode consistency across all SD-GEN016 project manifests."""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def main() -> int:
    ver_data = json.loads((ROOT / "version.json").read_text(encoding="utf-8"))
    expected_name = str(ver_data["versionName"]).strip()
    expected_code = int(ver_data["versionCode"])

    errors: list[str] = []

    def check_regex(rel_path: str, pattern: str, expected: str, label: str) -> None:
        text = (ROOT / rel_path).read_text(encoding="utf-8")
        m = re.search(pattern, text)
        if not m:
            errors.append(f"{rel_path}: не знайдено {label}")
            return
        actual = m.group(1)
        if actual != expected:
            errors.append(f"{rel_path}: {label}={actual} ≠ очікуваного {expected}")

    pkg = json.loads((ROOT / "package.json").read_text(encoding="utf-8"))
    if str(pkg.get("version")) != expected_name:
        errors.append(f"package.json: version={pkg.get('version')} ≠ {expected_name}")

    check_regex("android/app/build.gradle", r"versionCode\s+(\d+)", str(expected_code), "versionCode")
    check_regex("android/app/build.gradle", r'versionName\s+"([^"]+)"', expected_name, "versionName")
    check_regex("backend/app/main.py", r'\bapp = FastAPI\([\s\S]*?\bversion="([^"]+)"', expected_name, "FastAPI version")
    check_regex("frontend/sw.js", r"CACHE_NAME = 'sd-gen016-v([^']+)'", expected_name, "SW CACHE_NAME")
    check_regex("frontend/js/view-loader.js", r"const ASSET_VERSION = vMatch \? vMatch\[1\] : '([^']+)'", expected_name, "ASSET_VERSION")
    check_regex("frontend/js/tracebox-init.js", r"release:\s*cfg\.release\s*\|\|\s*'([^']+)'", expected_name, "tracebox release")
    check_regex("frontend/index.html", r"SD-GEN016 • v(\d+\.\d+\.\d+)", expected_name, "index.html footer version")
    check_regex("frontend/setup.html", r"\?v=(\d+\.\d+\.\d+)", expected_name, "setup.html asset version")

    if errors:
        print(f"ERROR: Виявлено розбіжності версій відносно version.json (v{expected_name}, build {expected_code}):", file=sys.stderr)
        for err in errors:
            print(f"  - {err}", file=sys.stderr)
        return 1

    print(f"OK: усі маніфести узгоджені з v{expected_name} (versionCode={expected_code}).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
