"""Cached GitHub Release & CI monitor for the public SD-GEN016 OTA Release Monitor."""

from __future__ import annotations

import base64
import json
import os
import re
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from typing import Any, Callable, Optional

FetchFunc = Callable[[str, dict[str, str], float], tuple[int, str]]


def _default_http_get(url: str, headers: dict[str, str], timeout: float) -> tuple[int, str]:
    req = urllib.request.Request(url, headers=headers, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return int(resp.status), resp.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace") if exc.fp else ""
        return int(exc.code), body


def _normalize_ver(ver: str) -> str:
    return (ver or "").strip().lstrip("vV")


def _parse_semver(ver: str) -> tuple[int, int, int]:
    cleaned = _normalize_ver(ver)
    parts: list[int] = []
    for token in re.split(r"[-+]", cleaned)[0].split(".")[:3]:
        try:
            parts.append(int(token))
        except ValueError:
            parts.append(0)
    while len(parts) < 3:
        parts.append(0)
    return (parts[0], parts[1], parts[2])


class ReleaseMonitor:
    """Checks GitHub main/release/CI independently with caching and safe degradation."""

    def __init__(
        self,
        *,
        github_repo: Optional[str] = None,
        github_branch: Optional[str] = None,
        github_token: Optional[str] = None,
        ci_mode: Optional[str] = None,
        cache_ttl_sec: Optional[float] = None,
        timeout_sec: float = 8.0,
        fetch_fn: Optional[FetchFunc] = None,
    ) -> None:
        self.github_repo = (github_repo if github_repo is not None else os.getenv("OTA_GITHUB_REPO", "JhonDoelMe/SD-GEN016")).strip()
        self.github_branch = (github_branch if github_branch is not None else os.getenv("OTA_GITHUB_BRANCH", "main")).strip()
        self.github_token = (github_token if github_token is not None else os.getenv("GITHUB_TOKEN", "")).strip()
        self.ci_mode = (ci_mode if ci_mode is not None else os.getenv("OTA_CI_MODE", "auto")).strip().lower()
        raw_ttl = os.getenv("OTA_GITHUB_CACHE_TTL_SEC", "300")
        self.cache_ttl_sec = float(cache_ttl_sec if cache_ttl_sec is not None else raw_ttl)
        self.timeout_sec = timeout_sec
        self._fetch_fn = fetch_fn or _default_http_get
        self._lock = threading.Lock()
        self._cached_github: Optional[dict[str, Any]] = None
        self._cached_at: float = 0.0

    def _headers(self) -> dict[str, str]:
        hdrs = {
            "Accept": "application/vnd.github+json",
            "User-Agent": "SD-GEN016-OTA-Monitor/1.0",
            "X-GitHub-Api-Version": "2022-11-28",
        }
        if self.github_token:
            hdrs["Authorization"] = f"Bearer {self.github_token}"
        return hdrs

    def _safe_json_get(self, url: str) -> tuple[Optional[Any], str]:
        try:
            code, body = self._fetch_fn(url, self._headers(), self.timeout_sec)
        except Exception as exc:
            return None, f"Помилка з'єднання з GitHub API ({type(exc).__name__})"
        if code == 403 and "rate limit" in body.lower():
            return None, "Перевищено ліміт запитів GitHub API (HTTP 403). Налаштуйте GITHUB_TOKEN."
        if code == 404:
            return None, "Ресурс не знайдено на GitHub (HTTP 404)."
        if code >= 400 or code < 200:
            return None, f"GitHub API повернув HTTP {code}."
        try:
            return json.loads(body), ""
        except Exception:
            return None, "Некоректна JSON-відповідь від GitHub API."

    def fetch_github_state(self, force_refresh: bool = False) -> dict[str, Any]:
        """Return cached or freshly fetched GitHub source/release/CI snapshot."""
        now = time.monotonic()
        with self._lock:
            if (
                not force_refresh
                and self._cached_github is not None
                and (now - self._cached_at) < self.cache_ttl_sec
            ):
                return self._cached_github

        checked_at = datetime.now(timezone.utc).isoformat()
        if not self.github_repo:
            snapshot = self._empty_github(checked_at, "OTA_GITHUB_REPO не налаштовано.")
            with self._lock:
                self._cached_github = snapshot
                self._cached_at = now
            return snapshot

        base = f"https://api.github.com/repos/{self.github_repo}"

        # 1. Source version from version.json on main
        source_info: dict[str, Any] = {
            "status": "UNKNOWN",
            "version": None,
            "version_code": None,
            "commit_sha": None,
            "detail": "",
        }
        vj_data, vj_err = self._safe_json_get(f"{base}/contents/version.json?ref={self.github_branch}")
        if isinstance(vj_data, dict) and vj_data.get("content"):
            try:
                decoded = base64.b64decode(str(vj_data["content"])).decode("utf-8")
                parsed = json.loads(decoded)
                source_info["version"] = _normalize_ver(str(parsed.get("versionName") or ""))
                source_info["version_code"] = int(parsed.get("versionCode") or 0)
                source_info["status"] = "OK" if source_info["version"] else "UNKNOWN"
            except Exception:
                source_info["detail"] = "Не вдалося розібрати version.json із GitHub."
        else:
            source_info["detail"] = vj_err or "version.json недоступний."

        # Commit SHA of branch HEAD
        commit_data, commit_err = self._safe_json_get(f"{base}/commits/{self.github_branch}")
        if isinstance(commit_data, dict) and commit_data.get("sha"):
            source_info["commit_sha"] = str(commit_data["sha"])[:12]
        elif not source_info["detail"] and commit_err:
            source_info["detail"] = commit_err

        # 2. Latest GitHub Release
        release_info: dict[str, Any] = {
            "status": "UNKNOWN",
            "version": None,
            "tag_name": None,
            "published_at": None,
            "html_url": None,
            "detail": "",
        }
        rel_data, rel_err = self._safe_json_get(f"{base}/releases/latest")
        if isinstance(rel_data, dict) and rel_data.get("tag_name"):
            tag = str(rel_data["tag_name"])
            release_info.update(
                {
                    "status": "OK",
                    "tag_name": tag,
                    "version": _normalize_ver(tag),
                    "published_at": rel_data.get("published_at"),
                    "html_url": rel_data.get("html_url"),
                    "detail": "",
                }
            )
        else:
            release_info["detail"] = rel_err or "Опублікований GitHub Release відсутній."

        # 3. Latest CI workflow run on target branch
        ci_info: dict[str, Any] = {
            "status": "UNKNOWN",
            "conclusion": None,
            "run_status": None,
            "run_number": None,
            "head_sha": None,
            "updated_at": None,
            "html_url": None,
            "last_success_run_number": None,
            "last_success_at": None,
            "last_success_sha": None,
            "last_success_url": None,
            "detail": "",
        }
        runs_data, runs_err = self._safe_json_get(
            f"{base}/actions/runs?branch={self.github_branch}&per_page=10"
        )
        if isinstance(runs_data, dict) and isinstance(runs_data.get("workflow_runs"), list):
            runs = runs_data["workflow_runs"]
            if runs:
                latest = runs[0]
                conclusion = str(latest.get("conclusion") or "").lower()
                run_status = str(latest.get("status") or "").lower()
                ci_info["run_number"] = latest.get("run_number")
                ci_info["conclusion"] = conclusion or None
                ci_info["run_status"] = run_status or None
                ci_info["head_sha"] = str(latest.get("head_sha") or "")[:12] or None
                ci_info["updated_at"] = latest.get("updated_at")
                ci_info["html_url"] = latest.get("html_url")
                if run_status == "completed" and conclusion == "success":
                    ci_info["status"] = "OK"
                elif run_status == "completed" and conclusion in ("failure", "timed_out", "cancelled", "startup_failure"):
                    ci_info["status"] = "ERROR"
                    ci_info["detail"] = f"Останній CI Run #{latest.get('run_number')} завершився зі статусом {conclusion}."
                else:
                    ci_info["status"] = "WARNING"
                    ci_info["detail"] = f"CI Run #{latest.get('run_number')} ще виконується ({run_status})."

                for r in runs:
                    if str(r.get("conclusion") or "").lower() == "success":
                        ci_info["last_success_run_number"] = r.get("run_number")
                        ci_info["last_success_at"] = r.get("updated_at")
                        ci_info["last_success_sha"] = str(r.get("head_sha") or "")[:12] or None
                        ci_info["last_success_url"] = r.get("html_url")
                        break
            else:
                ci_info["detail"] = "Немає запусків CI для гілки."
        else:
            ci_info["detail"] = runs_err or "GitHub Actions API недоступний."

        snapshot = {
            "checked_at": checked_at,
            "github_repo": self.github_repo,
            "github_branch": self.github_branch,
            "source": source_info,
            "release": release_info,
            "ci": ci_info,
        }
        with self._lock:
            self._cached_github = snapshot
            self._cached_at = now
        return snapshot

    @staticmethod
    def _empty_github(checked_at: str, detail: str) -> dict[str, Any]:
        return {
            "checked_at": checked_at,
            "github_repo": "",
            "github_branch": "",
            "source": {"status": "UNKNOWN", "version": None, "version_code": None, "commit_sha": None, "detail": detail},
            "release": {"status": "UNKNOWN", "version": None, "tag_name": None, "published_at": None, "html_url": None, "detail": detail},
            "ci": {
                "status": "UNKNOWN",
                "conclusion": None,
                "run_status": None,
                "run_number": None,
                "head_sha": None,
                "updated_at": None,
                "html_url": None,
                "last_success_run_number": None,
                "last_success_at": None,
                "last_success_sha": None,
                "last_success_url": None,
                "detail": detail,
            },
        }

    def build_status_report(
        self,
        *,
        apk_manifest: dict[str, Any],
        web_manifest: dict[str, Any],
        server_manifest: dict[str, Any],
        local_ci_report: dict[str, Any] | None = None,
        force_refresh: bool = False,
    ) -> dict[str, Any]:
        """Build consolidated public Release Monitor status report (zero secrets)."""
        gh = self.fetch_github_state(force_refresh=force_refresh)

        # Separate GitHub Actions manual workflow status (never blocks Local Gate)
        gh_actions = dict(gh["ci"])
        gh_raw_st = str(gh_actions.get("status") or "UNKNOWN").upper()
        if gh_raw_st == "OK":
            gh_actions["label"] = "Manual workflow: SUCCESS"
        elif gh_raw_st == "ERROR":
            gh_actions["label"] = "GitHub Actions: UNAVAILABLE" if "billing" in str(gh_actions.get("detail") or "").lower() else "Manual workflow: FAILED"
        elif gh_raw_st == "UNKNOWN":
            gh_actions["label"] = "Manual workflow: NOT RUN"
        else:
            gh_actions["label"] = f"Manual workflow: {gh_raw_st}"

        # Local Release Gate status (independent primary CI gate with STALE detection)
        gh_source_sha = str(gh["source"].get("commit_sha") or "").strip().lower()
        gh_source_ver = _normalize_ver(str(gh["source"].get("version") or ""))
        if local_ci_report:
            raw_st = str(local_ci_report.get("status") or "UNKNOWN").upper()
            mapped_st = {"PASS": "OK", "OK": "OK", "FAIL": "ERROR", "ERROR": "ERROR"}.get(raw_st, "UNKNOWN")
            rep_sha = str(local_ci_report.get("commit_sha") or "").strip().lower()
            rep_ver = _normalize_ver(str(local_ci_report.get("version") or local_ci_report.get("version_name") or ""))
            is_stale = False
            stale_reason = ""
            if gh_source_sha and rep_sha and not (gh_source_sha.startswith(rep_sha[:7]) or rep_sha.startswith(gh_source_sha[:7])):
                is_stale = True
                stale_reason = f"Звіт для іншого коміту ({rep_sha[:12]} ≠ {gh_source_sha[:12]})."
            elif gh_source_ver and rep_ver and rep_ver != gh_source_ver:
                is_stale = True
                stale_reason = f"Звіт для іншої версії (v{rep_ver} ≠ v{gh_source_ver})."

            display_status = "WARNING" if (is_stale and mapped_st == "OK") else mapped_st
            local_label = (
                "Local Gate: STALE" if is_stale
                else ("CI: OK (Local Gate)" if mapped_st == "OK" else ("Local Gate: FAIL" if mapped_st == "ERROR" else "Local Gate: UNKNOWN"))
            )
            ci_data = {
                "status": display_status,
                "label": local_label,
                "is_stale": is_stale,
                "source": "local",
                "conclusion": "stale" if is_stale else ("success" if mapped_st == "OK" else ("failure" if mapped_st == "ERROR" else "unknown")),
                "run_status": "completed",
                "run_number": local_ci_report.get("id"),
                "head_sha": rep_sha[:12] or None,
                "commit_url": f"https://github.com/{gh['github_repo']}/commit/{rep_sha}" if (gh["github_repo"] and rep_sha and rep_sha != "unknown") else None,
                "updated_at": local_ci_report.get("finished_at") or local_ci_report.get("created_at"),
                "html_url": None,
                "working_tree_clean": bool(local_ci_report.get("working_tree_clean", True)),
                "tests_total": int(local_ci_report.get("tests_total") or 0),
                "tests_passed": int(local_ci_report.get("tests_passed") or 0),
                "tests_failed": int(local_ci_report.get("tests_failed") or 0),
                "tests_skipped": int(local_ci_report.get("tests_skipped") or 0),
                "duration_seconds": float(local_ci_report.get("duration_seconds") or 0.0),
                "summary": local_ci_report.get("summary") or "",
                "checks": local_ci_report.get("checks") or {},
                "detail": stale_reason if is_stale else ("" if mapped_st == "OK" else (local_ci_report.get("summary") or "Локальний гейт не пройдено.")),
            }
        else:
            ci_data = {
                "status": "UNKNOWN",
                "label": "Local Gate: UNKNOWN",
                "is_stale": False,
                "source": "local",
                "conclusion": None,
                "run_status": None,
                "run_number": None,
                "head_sha": None,
                "commit_url": None,
                "updated_at": None,
                "html_url": None,
                "working_tree_clean": True,
                "tests_total": 0,
                "tests_passed": 0,
                "tests_failed": 0,
                "tests_skipped": 0,
                "duration_seconds": 0.0,
                "summary": "",
                "checks": {},
                "detail": "Локальний Release Gate ще не надсилав звіт.",
            }

        source_ver = gh["source"].get("version") or None
        gh_rel_ver = gh["release"].get("version") or None
        apk_ver = _normalize_ver(str(apk_manifest.get("version_name") or "")) if apk_manifest.get("has_release") else None
        web_ver = _normalize_ver(str(web_manifest.get("version_name") or "")) if web_manifest.get("has_web_bundle") else None
        srv_ver = _normalize_ver(str(server_manifest.get("version_name") or "")) if server_manifest.get("has_server_package") else None

        versions = {
            "source_version": source_ver,
            "github_release_version": gh_rel_ver,
            "ota_android_version": apk_ver,
            "ota_web_version": web_ver,
            "ota_server_package_version": srv_ver,
        }

        # Reference version: prefer GitHub source, else highest available OTA version
        known_vers = [v for v in (source_ver, gh_rel_ver, apk_ver, web_ver, srv_ver) if v]
        reference_ver = source_ver or (max(known_vers, key=_parse_semver) if known_vers else None)

        mismatches: list[str] = []
        if reference_ver:
            for key, label in (
                ("github_release_version", "GitHub Release"),
                ("ota_android_version", "Android APK"),
                ("ota_web_version", "Web-OTA"),
                ("ota_server_package_version", "Server ZIP"),
            ):
                val = versions[key]
                if val and val != reference_ver:
                    mismatches.append(f"{label} ({val}) ≠ еталон ({reference_ver})")

        def _artifact_status(has_pkg: bool, ver: Optional[str], sig_status: str) -> tuple[str, str]:
            if not has_pkg:
                return "ERROR", "Пакет відсутній на OTA-сервері."
            if sig_status == "invalid":
                return "ERROR", "Недійсний криптографічний підпис!"
            if reference_ver and ver and ver != reference_ver:
                return "WARNING", f"Застаріла або неузгоджена версія (очікується {reference_ver})."
            if sig_status == "unsigned":
                return "WARNING", "Пакет опубліковано без Ed25519-підпису."
            return "OK", "Перевірено та узгоджено."

        apk_sig = str(apk_manifest.get("signature_status") or ("verified" if apk_manifest.get("apk_cert_sha256") else "unknown"))
        web_sig = str(web_manifest.get("signature_status") or ("verified" if web_manifest.get("signature_verified") else ("unsigned" if not web_manifest.get("signature_ed25519") else "unknown")))
        srv_sig = str(server_manifest.get("signature_status") or ("verified" if server_manifest.get("signature_verified") else ("unsigned" if not server_manifest.get("signature_ed25519") else "unknown")))

        apk_status, apk_detail = _artifact_status(bool(apk_manifest.get("has_release")), apk_ver, apk_sig)
        web_status, web_detail = _artifact_status(bool(web_manifest.get("has_web_bundle")), web_ver, web_sig)
        srv_status, srv_detail = _artifact_status(bool(server_manifest.get("has_server_package")), srv_ver, srv_sig)

        gh_source_status = gh["source"]["status"]
        gh_rel_status = gh["release"]["status"]
        ci_status = ci_data["status"]

        if gh_rel_status == "OK" and reference_ver and gh_rel_ver and gh_rel_ver != reference_ver:
            gh_rel_status = "WARNING"

        # Overall status (never OK when any critical check failed or mismatches exist)
        all_statuses = [apk_status, web_status, srv_status, gh_source_status, gh_rel_status, ci_status]
        if "ERROR" in all_statuses:
            overall_status = "ERROR"
        elif mismatches or "WARNING" in all_statuses:
            overall_status = "WARNING"
        elif "UNKNOWN" in all_statuses:
            overall_status = "UNKNOWN"
        else:
            overall_status = "OK"

        return {
            "overall_status": overall_status,
            "checked_at": gh["checked_at"],
            "reference_version": reference_ver,
            "versions": versions,
            "mismatches": mismatches,
            "github": {
                "repo": gh["github_repo"],
                "branch": gh["github_branch"],
                "source": gh["source"],
                "release": {**gh["release"], "status": gh_rel_status},
                "ci": ci_data,
                "github_actions": gh_actions,
            },
            "artifacts": {
                "android": {
                    "status": apk_status,
                    "detail": apk_detail,
                    "version_name": apk_ver,
                    "version_code": int(apk_manifest.get("version_code") or 0),
                    "file_size": int(apk_manifest.get("file_size") or 0),
                    "sha256": apk_manifest.get("sha256") or "",
                    "signature_status": apk_sig,
                    "apk_cert_sha256": apk_manifest.get("apk_cert_sha256") or "",
                    "published_at": apk_manifest.get("published_at"),
                },
                "web": {
                    "status": web_status,
                    "detail": web_detail,
                    "version_name": web_ver,
                    "version_code": int(web_manifest.get("web_build") or 0),
                    "min_native_version_code": int(web_manifest.get("min_native_version_code") or 0),
                    "file_size": int(web_manifest.get("file_size") or 0),
                    "sha256": web_manifest.get("sha256") or "",
                    "signature_status": web_sig,
                    "key_id": web_manifest.get("key_id") or "",
                    "published_at": web_manifest.get("published_at"),
                },
                "server": {
                    "status": srv_status,
                    "detail": srv_detail,
                    "version_name": srv_ver,
                    "version_code": int(server_manifest.get("version_code") or 0),
                    "file_size": int(server_manifest.get("file_size") or 0),
                    "sha256": server_manifest.get("sha256") or "",
                    "signature_status": srv_sig,
                    "key_id": server_manifest.get("key_id") or "",
                    "published_at": server_manifest.get("published_at"),
                },
            },
        }
