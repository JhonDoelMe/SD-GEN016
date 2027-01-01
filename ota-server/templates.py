"""HTML templates for the standalone OTA landing page and admin dashboard."""

from __future__ import annotations

import html
import io
from typing import Any

try:
    import segno
except ImportError:  # pragma: no cover - installed in production container
    segno = None


def _build_qr_svg(url: str) -> str:
    if segno is None:
        return (
            '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 100" '
            'width="112" height="112"><rect width="100" height="100" fill="#fff"/>'
            '<text x="50" y="54" text-anchor="middle" font-size="12" fill="#0f172a">QR</text></svg>'
        )
    qr = segno.make(url, error="M")
    buf = io.BytesIO()
    qr.save(buf, kind="svg", scale=4, border=2, xmldecl=False, dark="#0f172a", light="#ffffff")
    return buf.getvalue().decode("utf-8")


def _format_size(num_bytes: int) -> str:
    if num_bytes <= 0:
        return "0 МБ"
    return f"{num_bytes / (1024 * 1024):.2f} МБ"


def _status_pill(status: str, label: str = "") -> str:
    st = str(status or "UNKNOWN").upper()
    cls_map = {
        "OK": "st-ok",
        "WARNING": "st-warn",
        "ERROR": "st-err",
        "UNKNOWN": "st-unk",
    }
    cls = cls_map.get(st, "st-unk")
    text = html.escape(label or st)
    return f'<span class="st-pill {cls}">{text}</span>'


def _sig_label(sig_status: str) -> str:
    s = str(sig_status or "unknown").lower()
    if s == "verified":
        return "Підпис перевірено"
    if s == "unsigned":
        return "Без підпису"
    if s == "invalid":
        return "Підпис недійсний"
    return "Невідомо"


def _render_monitor_section(
    status_report: dict[str, Any] | None,
    apk_history: list[dict[str, Any]] | None = None,
    web_history: list[dict[str, Any]] | None = None,
) -> str:
    if not status_report:
        return ""
    overall = str(status_report.get("overall_status") or "UNKNOWN").upper()
    checked_raw = str(status_report.get("checked_at") or "")
    checked_display = html.escape(checked_raw[:19].replace("T", " ") + " UTC" if checked_raw else "—")
    vers = status_report.get("versions") or {}
    gh = status_report.get("github") or {}
    gh_src = gh.get("source") or {}
    gh_rel = gh.get("release") or {}
    gh_ci = gh.get("ci") or {}
    gh_actions = gh.get("github_actions") or {}
    arts = status_report.get("artifacts") or {}
    art_apk = arts.get("android") or {}
    art_web = arts.get("web") or {}
    art_srv = arts.get("server") or {}
    mismatches = status_report.get("mismatches") or []

    def _v(val: Any) -> str:
        return html.escape(f"v{val}" if val else "—")

    mismatch_html = ""
    if mismatches:
        items = "".join(f"<li>{html.escape(str(m))}</li>" for m in mismatches)
        mismatch_html = f'<div class="mismatch-box"><strong>Виявлено розбіжності версій:</strong><ul>{items}</ul></div>'

    commit_sha = html.escape(str(gh_src.get("commit_sha") or "—"))
    gh_rel_url = html.escape(str(gh_rel.get("html_url") or ""))
    gh_rel_tag = html.escape(str(gh_rel.get("tag_name") or "—"))
    gh_rel_cell = (
        f'<a class="mon-link" href="{gh_rel_url}" target="_blank" rel="noopener">{gh_rel_tag}</a>'
        if gh_rel_url
        else gh_rel_tag
    )
    ci_is_local = str(gh_ci.get("source") or "") == "local"
    ci_source_label = str(gh_ci.get("label") or ("Local Release Gate" if ci_is_local else "GitHub Actions"))
    ci_sha = html.escape(str(gh_ci.get("head_sha") or "—"))
    ci_commit_url = html.escape(str(gh_ci.get("commit_url") or ""))
    ci_sha_html = f'<a class="mon-link" href="{ci_commit_url}" target="_blank" rel="noopener"><code>{ci_sha}</code></a>' if ci_commit_url else f"<code>{ci_sha}</code>"
    tests_total = int(gh_ci.get("tests_total") or 0)
    tests_passed = int(gh_ci.get("tests_passed") or 0)
    tests_failed = int(gh_ci.get("tests_failed") or 0)
    tests_skipped = int(gh_ci.get("tests_skipped") or 0)
    wt_clean = bool(gh_ci.get("working_tree_clean", True))
    wt_html = "чисте дерево" if wt_clean else "<span style='color:#fde68a;'>є незакомічені зміни</span>"
    tests_html = f"Тести: {tests_passed}/{tests_total} (fail: {tests_failed}, skip: {tests_skipped})" if tests_total > 0 else html.escape(str(gh_ci.get("summary") or "—"))
    ci_cell = f"{ci_sha_html} · {tests_html} · {wt_html}"

    gha_label = html.escape(str(gh_actions.get("label") or "Manual workflow: NOT RUN"))
    gha_url = html.escape(str(gh_actions.get("html_url") or ""))
    gha_run = gh_actions.get("run_number")
    gha_detail = (
        f'<a class="mon-link" href="{gha_url}" target="_blank" rel="noopener">Run #{gha_run}</a>'
        if (gha_url and gha_run)
        else (f"Run #{gha_run}" if gha_run else "—")
    )

    extra_rows = ""
    for item in (apk_history or [])[:4]:
        extra_rows += (
            f'<li><span>APK v{html.escape(str(item.get("version_name") or ""))} '
            f'(build {int(item.get("version_code") or 0)})</span>'
            f'<span class="hist-date">{html.escape(str(item.get("published_at") or "")[:10])}</span></li>'
        )
    for item in (web_history or [])[:4]:
        extra_rows += (
            f'<li><span>Web-OTA v{html.escape(str(item.get("version_name") or ""))} '
            f'(build {int(item.get("web_build") or 0)})</span>'
            f'<span class="hist-date">{html.escape(str(item.get("published_at") or "")[:10])}</span></li>'
        )
    extra_hist_block = (
        f'<div class="mon-subhist"><div class="section-label">Останні публікації APK та Web-OTA</div>'
        f'<ul class="history-list">{extra_rows}</ul></div>'
        if extra_rows
        else ""
    )

    gh_src_note = f'<div class="mon-note">{html.escape(str(gh_src.get("detail")))}</div>' if gh_src.get("detail") else ""
    gh_rel_note = f'<div class="mon-note">{html.escape(str(gh_rel.get("detail")))}</div>' if gh_rel.get("detail") else ""
    gh_ci_note = f'<div class="mon-note">{html.escape(str(gh_ci.get("detail")))}</div>' if gh_ci.get("detail") else ""

    return f"""
    <section class="monitor-card" aria-label="Моніторинг релізів">
      <div class="mon-header">
        <div>
          <div class="section-label" style="margin:0;">Release Monitor</div>
          <div class="mon-checked">Остання перевірка: {checked_display}</div>
        </div>
        {_status_pill(overall, overall)}
      </div>
      {mismatch_html}
      <div class="mon-table-wrap">
        <table class="mon-table">
          <thead>
            <tr>
              <th>Джерело</th>
              <th>Версія</th>
              <th>Деталі / Підпис</th>
              <th>Статус</th>
            </tr>
          </thead>
          <tbody>
            <tr>
              <td><code>source_version</code><br><small>GitHub main</small></td>
              <td><strong>{_v(vers.get("source_version"))}</strong></td>
              <td>Commit: <code>{commit_sha}</code>{gh_src_note}</td>
              <td>{_status_pill(str(gh_src.get("status") or "UNKNOWN"))}</td>
            </tr>
            <tr>
              <td><code>github_release_version</code><br><small>GitHub Release</small></td>
              <td><strong>{_v(vers.get("github_release_version"))}</strong></td>
              <td>Тег: {gh_rel_cell}{gh_rel_note}</td>
              <td>{_status_pill(str(gh_rel.get("status") or "UNKNOWN"))}</td>
            </tr>
            <tr>
              <td><code>local_gate</code><br><small>{html.escape(ci_source_label)}</small></td>
              <td><strong>{html.escape(str(gh_ci.get("status") or "UNKNOWN"))}</strong><br><small>основний гейт</small></td>
              <td>{ci_cell}{gh_ci_note}</td>
              <td>{_status_pill(str(gh_ci.get("status") or "UNKNOWN"))}</td>
            </tr>
            <tr>
              <td><code>github_actions</code><br><small>{gha_label}</small></td>
              <td><strong>—</strong><br><small>ручний запуск</small></td>
              <td>{gha_detail}</td>
              <td>{_status_pill("UNKNOWN", "MANUAL")}</td>
            </tr>
            <tr>
              <td><code>ota_android_version</code><br><small>Android APK</small></td>
              <td><strong>{_v(vers.get("ota_android_version"))}</strong><br><small>code {int(art_apk.get("version_code") or 0)}</small></td>
              <td>{_format_size(int(art_apk.get("file_size") or 0))} · {html.escape(_sig_label(str(art_apk.get("signature_status") or "")))}</td>
              <td>{_status_pill(str(art_apk.get("status") or "UNKNOWN"))}</td>
            </tr>
            <tr>
              <td><code>ota_web_version</code><br><small>Web-OTA</small></td>
              <td><strong>{_v(vers.get("ota_web_version"))}</strong><br><small>build {int(art_web.get("version_code") or 0)}</small></td>
              <td>{_format_size(int(art_web.get("file_size") or 0))} · {html.escape(_sig_label(str(art_web.get("signature_status") or "")))}</td>
              <td>{_status_pill(str(art_web.get("status") or "UNKNOWN"))}</td>
            </tr>
            <tr>
              <td><code>ota_server_package_version</code><br><small>Server ZIP</small></td>
              <td><strong>{_v(vers.get("ota_server_package_version"))}</strong><br><small>code {int(art_srv.get("version_code") or 0)}</small></td>
              <td>{_format_size(int(art_srv.get("file_size") or 0))} · {html.escape(_sig_label(str(art_srv.get("signature_status") or "")))}</td>
              <td>{_status_pill(str(art_srv.get("status") or "UNKNOWN"))}</td>
            </tr>
          </tbody>
        </table>
      </div>
      {extra_hist_block}
    </section>
    """


def render_landing_page(
    manifest: dict[str, Any],
    web_manifest: dict[str, Any] | None = None,
    server_manifest: dict[str, Any] | None = None,
    server_history: list[dict[str, Any]] | None = None,
    status_report: dict[str, Any] | None = None,
    apk_history: list[dict[str, Any]] | None = None,
    web_history: list[dict[str, Any]] | None = None,
) -> str:
    """Render the public, shareable APK & Server Install ZIP distribution landing page."""
    app_name = html.escape(str(manifest.get("app_name") or "SD-GEN016"))
    app_id = html.escape(str(manifest.get("app_id") or "ua.pp.sdgen.app"))
    landing_url = str(manifest.get("landing_url") or "https://sdgen.pp.ua/ota/")
    download_url = html.escape(str(manifest.get("download_url") or "/ota/download/latest.apk"))
    has_release = bool(manifest.get("has_release"))
    version_name = html.escape(str(manifest.get("version_name") or "—"))
    version_code = int(manifest.get("version_code") or 0)
    size_str = _format_size(int(manifest.get("file_size") or 0))
    sha256 = html.escape(str(manifest.get("sha256") or "—"))
    published_raw = str(manifest.get("published_at") or "")
    published_display = html.escape(published_raw[:19].replace("T", " ") + " UTC" if published_raw else "—")
    changelog_raw = str(manifest.get("changelog") or "").strip()
    changelog_html = (
        html.escape(changelog_raw).replace("\n", "<br>")
        if changelog_raw
        else "Стабільна релізна збірка для Android."
    )
    qr_svg = _build_qr_svg(landing_url)

    web_info = web_manifest or {}
    has_web_ota = bool(web_info.get("has_web_bundle"))
    web_ver = html.escape(str(web_info.get("version_name") or ""))
    web_build_num = int(web_info.get("web_build") or 0)
    web_badge_html = (
        f'<div class="meta-item"><span>Web-OTA інтерфейс</span><strong>v{web_ver} (build {web_build_num})</strong></div>'
        if has_web_ota
        else '<div class="meta-item"><span>Пакет</span><strong>' + app_id + "</strong></div>"
    )

    action_block = (
        f"""
        <a class="btn-primary" href="{download_url}">
          Завантажити APK (v{version_name})
        </a>
        <div class="meta-grid">
          <div class="meta-item"><span>Базовий APK</span><strong>v{version_name} (build {version_code})</strong></div>
          <div class="meta-item"><span>Розмір</span><strong>{size_str}</strong></div>
          <div class="meta-item"><span>Опубліковано</span><strong>{published_display}</strong></div>
          {web_badge_html}
        </div>
        <div class="changelog">
          <div class="section-label">Що нового (Android)</div>
          <p>{changelog_html}</p>
        </div>
        <div class="hash-box">
          <span>SHA-256 (APK):</span>
          <code>{sha256}</code>
        </div>
        """
        if has_release
        else """
        <div class="empty-box">
          Релізи APK ще не опубліковані на сервері. Завантажте першу збірку через панель адміністратора або скрипт релізу.
        </div>
        """
    )

    srv_info = server_manifest or {}
    has_server = bool(srv_info.get("has_server_package"))
    srv_ver = html.escape(str(srv_info.get("version_name") or "—"))
    srv_code = int(srv_info.get("version_code") or 0)
    srv_size = _format_size(int(srv_info.get("file_size") or 0))
    srv_file = html.escape(str(srv_info.get("file_name") or f"sd-gen016-v{srv_ver}-install.zip"))
    srv_sha = html.escape(str(srv_info.get("sha256") or "—"))
    srv_url = html.escape(str(srv_info.get("download_url") or "/ota/download/server/latest.zip"))
    srv_pub_raw = str(srv_info.get("published_at") or "")
    srv_pub_display = html.escape(srv_pub_raw[:19].replace("T", " ") + " UTC" if srv_pub_raw else "—")
    srv_cl_raw = str(srv_info.get("changelog") or "").strip()
    srv_cl_html = (
        html.escape(srv_cl_raw).replace("\n", "<br>")
        if srv_cl_raw
        else "Повний Zero-.env серверний інсталяційний пакет (Backend + Frontend + Docker + Docs)."
    )

    history_rows = ""
    for item in (server_history or []):
        h_ver = html.escape(str(item.get("version_name") or ""))
        h_code = int(item.get("version_code") or 0)
        h_size = _format_size(int(item.get("file_size") or 0))
        h_date = html.escape(str(item.get("published_at") or "")[:10])
        h_dl = html.escape(str(item.get("version_download_url") or f"/ota/download/server/{h_code}.zip"))
        h_badge = ' <span class="pill-mini">Актуальний</span>' if item.get("is_active") else ""
        history_rows += (
            f'<li>'
            f'<a href="{h_dl}">v{h_ver} (build {h_code}) — {h_size}</a>{h_badge}'
            f'<span class="hist-date">{h_date}</span>'
            f'</li>'
        )
    history_block = (
        f"""
        <div class="steps" style="margin-top: 14px;">
          <div class="section-label">Архів серверних збірок</div>
          <ul class="history-list">{history_rows}</ul>
        </div>
        """
        if history_rows
        else ""
    )

    server_section = (
        f"""
        <div class="divider"></div>
        <span class="badge badge-server">Серверний пакет • Install / Update ZIP</span>
        <h2 style="margin: 10px 0 6px; font-size: 20px;">Встановлення та оновлення сервера</h2>
        <p class="subtitle" style="margin-bottom: 16px;">Чистий інсталяційний архів (без секретів і БД) для розгортання нового сервера через Web Setup Wizard <code>/setup</code> або Docker.</p>
        <a class="btn-primary btn-server" href="{srv_url}">
          Завантажити {srv_file}
        </a>
        <div class="meta-grid">
          <div class="meta-item"><span>Версія сервера</span><strong>v{srv_ver} (build {srv_code})</strong></div>
          <div class="meta-item"><span>Розмір архіву</span><strong>{srv_size}</strong></div>
          <div class="meta-item"><span>Опубліковано</span><strong>{srv_pub_display}</strong></div>
          <div class="meta-item"><span>Режим</span><strong>Zero-.env (/setup)</strong></div>
        </div>
        <div class="changelog">
          <div class="section-label">Опис релізу сервера</div>
          <p>{srv_cl_html}</p>
        </div>
        <div class="hash-box">
          <span>SHA-256 (ZIP):</span>
          <code>{srv_sha}</code>
        </div>
        <div class="steps">
          <div class="section-label">Швидке розгортання з архіву</div>
          <ol>
            <li>Розпакуйте <code>{srv_file}</code> на сервері та перейдіть у директорію проєкту.</li>
            <li>Для Docker виконайте <code>docker compose up -d --build</code> (або <code>uvicorn backend.app.main:app --port 8000</code>).</li>
            <li>Відкрийте сайт — запуститься одноразовий <strong>Web Setup Wizard (<code>/setup</code>)</strong> для створення бази й SuperAdmin.</li>
          </ol>
        </div>
        {history_block}
        """
        if has_server
        else """
        <div class="divider"></div>
        <span class="badge badge-server">Серверний пакет • Install / Update ZIP</span>
        <div class="empty-box" style="margin-top: 12px;">
          Інсталяційні ZIP-пакети сервера ще не опубліковані. Завантажте архів через <code>/ota/admin</code> або <code>scripts/release_server_zip.ps1</code>.
        </div>
        """
    )

    monitor_section = _render_monitor_section(
        status_report,
        apk_history=apk_history,
        web_history=web_history,
    )
    escaped_landing = html.escape(landing_url)
    return f"""<!DOCTYPE html>
<html lang="uk">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <meta http-equiv="Cache-Control" content="no-store">
  <title>{app_name} — Встановлення та оновлення Android APK</title>
  <style>
    :root {{
      color-scheme: dark;
      --bg: #0b1120;
      --card: #111827;
      --border: #1f2937;
      --text: #f8fafc;
      --muted: #94a3b8;
      --accent: #3b82f6;
      --accent-hover: #2563eb;
      --surface: #0f172a;
    }}
    * {{ box-sizing: border-box; }}
    body {{
      margin: 0;
      min-height: 100vh;
      font-family: system-ui, -apple-system, Segoe UI, Roboto, sans-serif;
      background: radial-gradient(circle at top, #172554 0%, var(--bg) 55%);
      color: var(--text);
      display: flex;
      justify-content: center;
      padding: 24px 16px 40px;
    }}
    .card {{
      width: 100%;
      max-width: 620px;
      background: var(--card);
      border: 1px solid var(--border);
      border-radius: 20px;
      padding: 28px 24px;
      box-shadow: 0 24px 60px rgba(0, 0, 0, 0.45);
    }}
    .badge {{
      display: inline-block;
      padding: 4px 10px;
      border-radius: 999px;
      background: rgba(59, 130, 246, 0.18);
      color: #93c5fd;
      font-size: 12px;
      font-weight: 600;
      letter-spacing: 0.04em;
      text-transform: uppercase;
    }}
    .badge-server {{
      background: rgba(16, 185, 129, 0.18);
      color: #6ee7b7;
    }}
    .divider {{
      margin: 26px 0 20px;
      border-top: 1px solid var(--border);
    }}
    h1 {{ margin: 12px 0 6px; font-size: 26px; }}
    .subtitle {{ margin: 0 0 22px; color: var(--muted); font-size: 14px; line-height: 1.5; }}
    .btn-primary {{
      display: block;
      width: 100%;
      text-align: center;
      text-decoration: none;
      background: var(--accent);
      color: #fff;
      font-weight: 700;
      font-size: 16px;
      padding: 15px 18px;
      border-radius: 12px;
      transition: background 0.15s ease;
    }}
    .btn-primary:hover {{ background: var(--accent-hover); }}
    .btn-server {{ background: #059669; }}
    .btn-server:hover {{ background: #047857; }}
    .history-list {{
      list-style: none;
      margin: 0;
      padding: 0;
      display: grid;
      gap: 8px;
      font-size: 13px;
    }}
    .history-list li {{
      display: flex;
      justify-content: space-between;
      align-items: center;
      gap: 8px;
      flex-wrap: wrap;
      border-bottom: 1px solid rgba(148, 163, 184, 0.12);
      padding-bottom: 6px;
    }}
    .history-list li:last-child {{ border-bottom: 0; padding-bottom: 0; }}
    .history-list a {{ color: #6ee7b7; text-decoration: none; font-weight: 600; }}
    .history-list a:hover {{ text-decoration: underline; }}
    .hist-date {{ color: var(--muted); font-size: 12px; }}
    .pill-mini {{
      display: inline-block;
      margin-left: 6px;
      padding: 1px 7px;
      border-radius: 999px;
      background: rgba(16, 185, 129, 0.18);
      color: #6ee7b7;
      font-size: 11px;
      font-weight: 600;
    }}
    .meta-grid {{
      display: grid;
      grid-template-columns: 1fr 1fr;
      gap: 10px;
      margin-top: 18px;
    }}
    .meta-item {{
      background: var(--surface);
      border: 1px solid var(--border);
      border-radius: 10px;
      padding: 10px 12px;
    }}
    .meta-item span {{ display: block; font-size: 11px; color: var(--muted); margin-bottom: 3px; }}
    .meta-item strong {{ font-size: 13px; word-break: break-word; }}
    .changelog, .steps, .qr-wrap {{
      margin-top: 18px;
      background: var(--surface);
      border: 1px solid var(--border);
      border-radius: 12px;
      padding: 14px 16px;
    }}
    .section-label {{ font-size: 12px; font-weight: 700; color: #93c5fd; text-transform: uppercase; margin-bottom: 8px; }}
    .changelog p {{ margin: 0; font-size: 14px; line-height: 1.55; color: #e2e8f0; }}
    .hash-box {{
      margin-top: 14px;
      font-size: 11px;
      color: var(--muted);
      word-break: break-all;
      background: #090d16;
      padding: 8px 10px;
      border-radius: 8px;
    }}
    .hash-box code {{ color: #cbd5e1; font-family: ui-monospace, monospace; }}
    .qr-wrap {{
      display: flex;
      align-items: center;
      gap: 16px;
    }}
    .qr-box {{
      background: #fff;
      padding: 6px;
      border-radius: 10px;
      flex-shrink: 0;
      line-height: 0;
    }}
    .qr-box svg {{ width: 112px; height: 112px; }}
    .share-row {{ display: flex; gap: 8px; margin-top: 8px; flex-wrap: wrap; }}
    .btn-ghost {{
      border: 1px solid var(--border);
      background: #1e293b;
      color: var(--text);
      border-radius: 8px;
      padding: 8px 12px;
      font-size: 13px;
      cursor: pointer;
      text-decoration: none;
    }}
    .steps ol {{ margin: 0; padding-left: 18px; font-size: 13px; line-height: 1.65; color: #cbd5e1; }}
    .empty-box {{
      padding: 18px;
      border-radius: 12px;
      background: rgba(245, 158, 11, 0.12);
      border: 1px solid rgba(245, 158, 11, 0.35);
      color: #fde68a;
      font-size: 14px;
      line-height: 1.5;
    }}
    .footer {{
      margin-top: 18px;
      display: flex;
      justify-content: space-between;
      align-items: center;
      font-size: 12px;
      color: var(--muted);
    }}
    .footer a {{ color: #93c5fd; text-decoration: none; }}
    .monitor-card {{
      margin: 0 0 22px;
      background: var(--surface);
      border: 1px solid var(--border);
      border-radius: 14px;
      padding: 14px 16px;
    }}
    .mon-header {{
      display: flex;
      justify-content: space-between;
      align-items: center;
      gap: 10px;
      margin-bottom: 10px;
    }}
    .mon-checked {{ font-size: 11px; color: var(--muted); margin-top: 2px; }}
    .st-pill {{
      display: inline-block;
      padding: 3px 9px;
      border-radius: 999px;
      font-size: 11px;
      font-weight: 700;
      letter-spacing: 0.03em;
      white-space: nowrap;
    }}
    .st-ok {{ background: rgba(16, 185, 129, 0.2); color: #6ee7b7; border: 1px solid rgba(16, 185, 129, 0.35); }}
    .st-warn {{ background: rgba(245, 158, 11, 0.2); color: #fde68a; border: 1px solid rgba(245, 158, 11, 0.35); }}
    .st-err {{ background: rgba(239, 68, 68, 0.2); color: #fca5a5; border: 1px solid rgba(239, 68, 68, 0.35); }}
    .st-unk {{ background: rgba(148, 163, 184, 0.2); color: #cbd5e1; border: 1px solid rgba(148, 163, 184, 0.3); }}
    .mismatch-box {{
      margin: 8px 0 10px;
      padding: 9px 12px;
      border-radius: 10px;
      background: rgba(245, 158, 11, 0.12);
      border: 1px solid rgba(245, 158, 11, 0.35);
      color: #fde68a;
      font-size: 12px;
    }}
    .mismatch-box ul {{ margin: 4px 0 0; padding-left: 18px; }}
    .mon-table-wrap {{ overflow-x: auto; }}
    .mon-table {{ width: 100%; border-collapse: collapse; font-size: 12px; }}
    .mon-table th, .mon-table td {{
      padding: 7px 6px;
      border-bottom: 1px solid rgba(148, 163, 184, 0.14);
      text-align: left;
      vertical-align: top;
    }}
    .mon-table tr:last-child td {{ border-bottom: 0; }}
    .mon-table th {{ color: var(--muted); font-weight: 600; font-size: 11px; }}
    .mon-table small {{ color: var(--muted); font-size: 11px; }}
    .mon-link {{ color: #93c5fd; text-decoration: none; font-weight: 600; }}
    .mon-link:hover {{ text-decoration: underline; }}
    .mon-note {{ color: #fde68a; font-size: 11px; margin-top: 2px; }}
    .mon-subhist {{ margin-top: 12px; padding-top: 10px; border-top: 1px solid rgba(148, 163, 184, 0.14); }}
    @media (max-width: 480px) {{
      .meta-grid {{ grid-template-columns: 1fr; }}
      .qr-wrap {{ flex-direction: column; text-align: center; }}
    }}
  </style>
</head>
<body>
  <main class="card">
    <span class="badge">OTA Service • Android</span>
    <h1>{app_name}</h1>
    <p class="subtitle">Офіційна сторінка моніторингу релізів, встановлення та оновлення додатка. Посилання завжди веде на найсвіжіший перевірений реліз.</p>
    {monitor_section}
    {action_block}
    <div class="qr-wrap">
      <div class="qr-box">{qr_svg}</div>
      <div>
        <div class="section-label">Переслати колезі</div>
        <div style="font-size: 13px; color: #cbd5e1; word-break: break-all;">{escaped_landing}</div>
        <div class="share-row">
          <button class="btn-ghost" type="button" onclick="copyShareLink()">Скопіювати посилання</button>
        </div>
      </div>
    </div>
    <div class="steps">
      <div class="section-label">Як встановити на Android</div>
      <ol>
        <li>Натисніть <strong>Завантажити APK</strong> і відкрийте завантажений файл.</li>
        <li>Якщо Android запитає дозвіл на встановлення з цього джерела — увімкніть його у налаштуваннях.</li>
        <li>Надалі нові версії інтерфейсу надходитимуть миттєво через Web-OTA всередині додатка без перевстановлення APK.</li>
      </ol>
    </div>
    {server_section}
    <div class="footer">
      <span>Релізний підпис SHA-256 перевірено</span>
      <a href="/ota/admin">Керування релізами</a>
    </div>
  </main>
  <script>
    function copyShareLink() {{
      const url = {landing_url!r};
      if (navigator.clipboard && navigator.clipboard.writeText) {{
        navigator.clipboard.writeText(url).then(() => alert('Посилання скопійовано: ' + url));
      }} else {{
        prompt('Скопіюйте посилання:', url);
      }}
    }}
  </script>
</body>
</html>"""


def render_admin_page(public_base_url: str) -> str:
    """Render lightweight OTA admin dashboard protected via X-OTA-Admin-Token."""
    base_escaped = html.escape(public_base_url.rstrip("/"))
    return f"""<!DOCTYPE html>
<html lang="uk">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <meta http-equiv="Cache-Control" content="no-store">
  <title>SD-GEN016 OTA — Адмін-панель</title>
  <style>
    :root {{
      color-scheme: dark;
      --bg: #0b1120;
      --card: #111827;
      --border: #1f2937;
      --text: #f8fafc;
      --muted: #94a3b8;
      --accent: #3b82f6;
      --danger: #ef4444;
      --ok: #10b981;
    }}
    * {{ box-sizing: border-box; }}
    body {{
      margin: 0;
      font-family: system-ui, -apple-system, Segoe UI, Roboto, sans-serif;
      background: var(--bg);
      color: var(--text);
      padding: 24px 16px 60px;
    }}
    .wrap {{ max-width: 920px; margin: 0 auto; display: grid; gap: 18px; }}
    .card {{
      background: var(--card);
      border: 1px solid var(--border);
      border-radius: 16px;
      padding: 20px;
    }}
    h1, h2 {{ margin: 0 0 12px; }}
    .row {{ display: flex; gap: 10px; flex-wrap: wrap; align-items: center; }}
    input, textarea {{
      width: 100%;
      padding: 10px 12px;
      border-radius: 10px;
      border: 1px solid var(--border);
      background: #0f172a;
      color: var(--text);
      font-size: 14px;
    }}
    label {{ display: block; font-size: 12px; color: var(--muted); margin: 10px 0 4px; }}
    button {{
      border: 0;
      border-radius: 10px;
      padding: 10px 16px;
      font-weight: 600;
      font-size: 14px;
      cursor: pointer;
      background: var(--accent);
      color: #fff;
    }}
    button.secondary {{ background: #1e293b; border: 1px solid var(--border); }}
    button.danger {{ background: rgba(239, 68, 68, 0.2); color: #fca5a5; border: 1px solid rgba(239, 68, 68, 0.4); }}
    table {{ width: 100%; border-collapse: collapse; font-size: 13px; }}
    th, td {{ padding: 10px 8px; border-bottom: 1px solid var(--border); text-align: left; vertical-align: top; }}
    th {{ color: var(--muted); font-weight: 600; }}
    .pill {{
      display: inline-block; padding: 2px 8px; border-radius: 999px; font-size: 11px; font-weight: 700;
    }}
    .pill-ok {{ background: rgba(16, 185, 129, 0.2); color: #6ee7b7; }}
    .pill-warn {{ background: rgba(245, 158, 11, 0.2); color: #fde68a; }}
    .grid-2 {{ display: grid; grid-template-columns: 1fr 1fr; gap: 12px; }}
    @media (max-width: 640px) {{ .grid-2 {{ grid-template-columns: 1fr; }} }}
  </style>
</head>
<body>
  <div class="wrap">
    <div class="card row" style="justify-content: space-between;">
      <div>
        <h1 style="font-size:22px; margin:0;">SD-GEN016 OTA — Керування релізами</h1>
        <div style="font-size:13px; color:var(--muted); margin-top:4px;">
          Фіксоване посилання: <a href="/ota/" style="color:#93c5fd;">{base_escaped}/</a> · Прямий APK: <a href="/ota/download/latest.apk" style="color:#93c5fd;">{base_escaped}/download/latest.apk</a>
        </div>
      </div>
      <div class="row">
        <input id="adminToken" type="password" placeholder="OTA Admin Token" style="width:240px;">
        <button type="button" onclick="saveAndLoad()">Увійти / Оновити</button>
      </div>
    </div>

    <div id="adminBody" style="display:none; gap:18px;">
      <div class="card">
        <h2 style="font-size:17px;">Завантажити новий APK</h2>
        <form id="uploadForm" onsubmit="uploadApk(event)">
          <div class="grid-2">
            <div>
              <label>Файл APK (.apk)</label>
              <input id="apkFile" type="file" accept=".apk" required>
            </div>
            <div>
              <label>versionName (напр. 5.6.3)</label>
              <input id="versionName" type="text" placeholder="5.6.3" required>
            </div>
            <div>
              <label>versionCode (ціле число &gt; поточного)</label>
              <input id="versionCode" type="number" min="1" required>
            </div>
            <div>
              <label>Мін. підтримуваний versionCode (0 = не блокувати)</label>
              <input id="uploadMinSupported" type="number" min="0" placeholder="Не змінювати або число">
            </div>
          </div>
          <label>Список змін (Changelog)</label>
          <textarea id="changelog" rows="3" placeholder="Виправлено..."></textarea>
          <div class="row" style="margin-top:12px;">
            <label style="display:flex; align-items:center; gap:8px; margin:0; cursor:pointer;">
              <input id="isMandatory" type="checkbox" style="width:auto;"> Примусове оновлення (is_mandatory)
            </label>
            <button type="submit">Опублікувати реліз</button>
          </div>
        </form>
      </div>

      <div class="card">
        <h2 style="font-size:17px;">Політика підтримки старих версій</h2>
        <div class="row">
          <div style="flex:1; min-width:220px;">
            <label style="margin-top:0;">Мінімально підтримуваний versionCode (усі нижчі версії блокуватимуться вимогою оновити)</label>
            <input id="policyMinCode" type="number" min="0" value="0">
          </div>
          <button type="button" onclick="saveMinSupported()">Зберегти політику</button>
        </div>
      </div>

      <div class="card" style="overflow-x:auto;">
        <h2 style="font-size:17px;">Історія релізів APK</h2>
        <table>
          <thead>
            <tr>
              <th>Версія</th>
              <th>Статус</th>
              <th>Розмір</th>
              <th>Завантажень</th>
              <th>Changelog / SHA-256</th>
              <th>Дії</th>
            </tr>
          </thead>
          <tbody id="releasesBody"></tbody>
        </table>
      </div>

      <div class="card">
        <h2 style="font-size:17px;">Завантажити Web-OTA бандл (ZIP без перевстановлення APK)</h2>
        <form id="uploadWebForm" onsubmit="uploadWebBundle(event)">
          <div class="grid-2">
            <div>
              <label>Файл Web-бандлу (.zip)</label>
              <input id="webFile" type="file" accept=".zip" required>
            </div>
            <div>
              <label>versionName (напр. 5.8.1)</label>
              <input id="webVersionName" type="text" placeholder="5.8.1" required>
            </div>
            <div>
              <label>webBuild (ціле число &gt; поточного)</label>
              <input id="webBuild" type="number" min="1" required>
            </div>
            <div>
              <label>Мін. нативний versionCode APK (0 = будь-який)</label>
              <input id="webMinNative" type="number" min="0" value="0">
            </div>
          </div>
          <label>Список змін Web-OTA</label>
          <textarea id="webChangelog" rows="2" placeholder="Оновлення інтерфейсу..."></textarea>
          <div class="row" style="margin-top:12px;">
            <label style="display:flex; align-items:center; gap:8px; margin:0; cursor:pointer;">
              <input id="webIsMandatory" type="checkbox" style="width:auto;"> Обовʼязкове Web-оновлення
            </label>
            <button type="submit">Опублікувати Web-OTA</button>
          </div>
        </form>
      </div>

      <div class="card" style="overflow-x:auto;">
        <h2 style="font-size:17px;">Історія Web-OTA бандлів</h2>
        <table>
          <thead>
            <tr>
              <th>Версія</th>
              <th>Статус</th>
              <th>Розмір / Мін. APK</th>
              <th>Завантажень</th>
              <th>Changelog / SHA-256</th>
              <th>Дії</th>
            </tr>
          </thead>
          <tbody id="webBundlesBody"></tbody>
        </table>
      </div>

      <div class="card">
        <h2 style="font-size:17px;">Завантажити серверний інсталяційний пакет (Zero-.env ZIP)</h2>
        <form id="uploadServerForm" onsubmit="uploadServerPackage(event)">
          <div class="grid-2">
            <div>
              <label>Інсталяційний архів (.zip)</label>
              <input id="serverFile" type="file" accept=".zip" required>
            </div>
            <div>
              <label>versionName (напр. 5.9.1)</label>
              <input id="serverVersionName" type="text" placeholder="5.9.1" required>
            </div>
            <div>
              <label>versionCode (ціле число &gt; поточного)</label>
              <input id="serverVersionCode" type="number" min="1" required>
            </div>
          </div>
          <label>Список змін серверного релізу</label>
          <textarea id="serverChangelog" rows="2" placeholder="Опис змін..."></textarea>
          <div class="row" style="margin-top:12px;">
            <button type="submit">Опублікувати серверний пакет</button>
          </div>
        </form>
      </div>

      <div class="card" style="overflow-x:auto;">
        <h2 style="font-size:17px;">Історія серверних інсталяційних пакетів</h2>
        <table>
          <thead>
            <tr>
              <th>Версія</th>
              <th>Статус</th>
              <th>Розмір</th>
              <th>Завантажень</th>
              <th>Changelog / SHA-256</th>
              <th>Дії</th>
            </tr>
          </thead>
          <tbody id="serverPackagesBody"></tbody>
        </table>
      </div>
    </div>
  </div>
  <script>
    const STORAGE_KEY = 'sdgen_ota_admin_token';
    const tokenInput = document.getElementById('adminToken');
    tokenInput.value = sessionStorage.getItem(STORAGE_KEY) || '';
    if (tokenInput.value) loadReleases();

    function getToken() {{
      return tokenInput.value.trim();
    }}

    function saveAndLoad() {{
      const t = getToken();
      if (!t) return alert('Введіть OTA Admin Token');
      sessionStorage.setItem(STORAGE_KEY, t);
      loadReleases();
    }}

    async function apiFetch(url, opts = {{}}) {{
      const headers = new Headers(opts.headers || {{}});
      headers.set('X-OTA-Admin-Token', getToken());
      const res = await fetch(url, {{ ...opts, headers }});
      if (!res.ok) {{
        const err = await res.json().catch(() => ({{ detail: res.statusText }}));
        throw new Error(err.detail || res.statusText);
      }}
      return res.json();
    }}

    async function loadReleases() {{
      try {{
        const [data, webData, serverData] = await Promise.all([
          apiFetch('/ota/api/releases'),
          apiFetch('/ota/api/web/releases').catch(() => ({{ bundles: [] }})),
          apiFetch('/ota/api/server/releases').catch(() => ({{ packages: [] }})),
        ]);
        document.getElementById('adminBody').style.display = 'grid';
        document.getElementById('policyMinCode').value = data.min_supported_version_code || 0;
        const tbody = document.getElementById('releasesBody');
        tbody.innerHTML = '';
        for (const r of data.releases) {{
          const tr = document.createElement('tr');
          const mb = (r.file_size / (1024 * 1024)).toFixed(2) + ' МБ';
          const statusPill = r.is_active
            ? '<span class="pill pill-ok">Активний</span>'
            : '<span class="pill">Архів</span>';
          const mandatoryPill = r.is_mandatory
            ? ' <span class="pill pill-warn">Обовʼязковий</span>'
            : '';
          tr.innerHTML = `
            <td><strong>v${{escapeHtml(r.version_name)}}</strong><br><small>build ${{r.version_code}}</small></td>
            <td>${{statusPill}}${{mandatoryPill}}</td>
            <td>${{mb}}</td>
            <td>${{r.download_count}}</td>
            <td><div>${{escapeHtml(r.changelog || '—')}}</div><small style="color:var(--muted);">${{r.sha256.slice(0, 16)}}...</small></td>
            <td>
              <div class="row">
                <a class="secondary" style="padding:6px 10px; border-radius:8px; text-decoration:none; color:#fff; background:#1e293b;" href="/ota/download/${{r.version_code}}.apk">APK</a>
                ${{r.is_active ? '' : `<button type="button" class="secondary" onclick="activateVersion(${{r.version_code}})">Зробити активним</button>`}}
                <button type="button" class="danger" onclick="deleteVersion(${{r.version_code}})">Видалити</button>
              </div>
            </td>
          `;
          tbody.appendChild(tr);
        }}

        const webTbody = document.getElementById('webBundlesBody');
        if (webTbody) {{
          webTbody.innerHTML = '';
          for (const b of (webData.bundles || [])) {{
            const tr = document.createElement('tr');
            const kb = (b.file_size / 1024).toFixed(1) + ' КБ';
            const statusPill = b.is_active
              ? '<span class="pill pill-ok">Активний</span>'
              : '<span class="pill">Архів</span>';
            const mandatoryPill = b.is_mandatory
              ? ' <span class="pill pill-warn">Обовʼязковий</span>'
              : '';
            tr.innerHTML = `
              <td><strong>v${{escapeHtml(b.version_name)}}</strong><br><small>web build ${{b.web_build}}</small></td>
              <td>${{statusPill}}${{mandatoryPill}}</td>
              <td>${{kb}}<br><small>мін. APK: ${{b.min_native_version_code || 0}}</small></td>
              <td>${{b.download_count}}</td>
              <td><div>${{escapeHtml(b.changelog || '—')}}</div><small style="color:var(--muted);">${{b.sha256.slice(0, 16)}}...</small></td>
              <td>
                <div class="row">
                  <a class="secondary" style="padding:6px 10px; border-radius:8px; text-decoration:none; color:#fff; background:#1e293b;" href="/ota/download/web/${{b.web_build}}.zip">ZIP</a>
                  ${{b.is_active ? '' : `<button type="button" class="secondary" onclick="activateWebBundle(${{b.web_build}})">Зробити активним</button>`}}
                  <button type="button" class="danger" onclick="deleteWebBundle(${{b.web_build}})">Видалити</button>
                </div>
              </td>
            `;
            webTbody.appendChild(tr);
          }}
        }}

        const srvTbody = document.getElementById('serverPackagesBody');
        if (srvTbody) {{
          srvTbody.innerHTML = '';
          for (const p of (serverData.packages || [])) {{
            const tr = document.createElement('tr');
            const mb = (p.file_size / (1024 * 1024)).toFixed(2) + ' МБ';
            const statusPill = p.is_active
              ? '<span class="pill pill-ok">Активний</span>'
              : '<span class="pill">Архів</span>';
            tr.innerHTML = `
              <td><strong>v${{escapeHtml(p.version_name)}}</strong><br><small>build ${{p.version_code}}</small></td>
              <td>${{statusPill}}</td>
              <td>${{mb}}</td>
              <td>${{p.download_count}}</td>
              <td><div>${{escapeHtml(p.changelog || '—')}}</div><small style="color:var(--muted);">${{p.sha256.slice(0, 16)}}...</small></td>
              <td>
                <div class="row">
                  <a class="secondary" style="padding:6px 10px; border-radius:8px; text-decoration:none; color:#fff; background:#1e293b;" href="/ota/download/server/${{p.version_code}}.zip">ZIP</a>
                  ${{p.is_active ? '' : `<button type="button" class="secondary" onclick="activateServerPackage(${{p.version_code}})">Зробити активним</button>`}}
                  <button type="button" class="danger" onclick="deleteServerPackage(${{p.version_code}})">Видалити</button>
                </div>
              </td>
            `;
            srvTbody.appendChild(tr);
          }}
        }}
      }} catch (e) {{
        document.getElementById('adminBody').style.display = 'none';
        alert('Помилка авторизації або запиту: ' + e.message);
      }}
    }}

    function escapeHtml(s) {{
      return String(s).replace(/[&<>"']/g, ch => ({{ '&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;' }}[ch]));
    }}

    async function uploadApk(ev) {{
      ev.preventDefault();
      const file = document.getElementById('apkFile').files[0];
      if (!file) return;
      const fd = new FormData();
      fd.append('file', file);
      fd.append('version_code', document.getElementById('versionCode').value);
      fd.append('version_name', document.getElementById('versionName').value.trim());
      fd.append('changelog', document.getElementById('changelog').value.trim());
      fd.append('is_mandatory', document.getElementById('isMandatory').checked ? 'true' : 'false');
      const minSup = document.getElementById('uploadMinSupported').value.trim();
      if (minSup !== '') fd.append('min_supported_version_code', minSup);
      try {{
        await apiFetch('/ota/api/releases', {{ method: 'POST', body: fd }});
        document.getElementById('uploadForm').reset();
        await loadReleases();
        alert('Реліз успішно опубліковано!');
      }} catch (e) {{
        alert('Помилка публікації: ' + e.message);
      }}
    }}

    async function saveMinSupported() {{
      const minVal = parseInt(document.getElementById('policyMinCode').value || '0', 10);
      try {{
        await apiFetch('/ota/api/policy', {{
          method: 'PATCH',
          headers: {{ 'Content-Type': 'application/json' }},
          body: JSON.stringify({{ min_supported_version_code: minVal }}),
        }});
        await loadReleases();
        alert('Політику оновлено!');
      }} catch (e) {{
        alert('Помилка: ' + e.message);
      }}
    }}

    async function activateVersion(code) {{
      try {{
        await apiFetch('/ota/api/policy', {{
          method: 'PATCH',
          headers: {{ 'Content-Type': 'application/json' }},
          body: JSON.stringify({{ active_version_code: code }}),
        }});
        await loadReleases();
      }} catch (e) {{
        alert('Помилка: ' + e.message);
      }}
    }}

    async function deleteVersion(code) {{
      if (!confirm('Видалити реліз build ' + code + '?')) return;
      try {{
        await apiFetch('/ota/api/releases/' + code, {{ method: 'DELETE' }});
        await loadReleases();
      }} catch (e) {{
        alert('Помилка: ' + e.message);
      }}
    }}

    async function uploadWebBundle(ev) {{
      ev.preventDefault();
      const file = document.getElementById('webFile').files[0];
      if (!file) return;
      const fd = new FormData();
      fd.append('file', file);
      fd.append('web_build', document.getElementById('webBuild').value);
      fd.append('version_name', document.getElementById('webVersionName').value.trim());
      fd.append('min_native_version_code', document.getElementById('webMinNative').value || '0');
      fd.append('changelog', document.getElementById('webChangelog').value.trim());
      fd.append('is_mandatory', document.getElementById('webIsMandatory').checked ? 'true' : 'false');
      try {{
        await apiFetch('/ota/api/web/releases', {{ method: 'POST', body: fd }});
        document.getElementById('uploadWebForm').reset();
        await loadReleases();
        alert('Web-OTA бандл успішно опубліковано!');
      }} catch (e) {{
        alert('Помилка публікації Web-OTA: ' + e.message);
      }}
    }}

    async function activateWebBundle(build) {{
      try {{
        await apiFetch('/ota/api/web/policy', {{
          method: 'PATCH',
          headers: {{ 'Content-Type': 'application/json' }},
          body: JSON.stringify({{ active_web_build: build }}),
        }});
        await loadReleases();
      }} catch (e) {{
        alert('Помилка: ' + e.message);
      }}
    }}

    async function deleteWebBundle(build) {{
      if (!confirm('Видалити Web-OTA бандл build ' + build + '?')) return;
      try {{
        await apiFetch('/ota/api/web/releases/' + build, {{ method: 'DELETE' }});
        await loadReleases();
      }} catch (e) {{
        alert('Помилка: ' + e.message);
      }}
    }}

    async function uploadServerPackage(ev) {{
      ev.preventDefault();
      const file = document.getElementById('serverFile').files[0];
      if (!file) return;
      const fd = new FormData();
      fd.append('file', file);
      fd.append('version_code', document.getElementById('serverVersionCode').value);
      fd.append('version_name', document.getElementById('serverVersionName').value.trim());
      fd.append('changelog', document.getElementById('serverChangelog').value.trim());
      try {{
        await apiFetch('/ota/api/server/releases', {{ method: 'POST', body: fd }});
        document.getElementById('uploadServerForm').reset();
        await loadReleases();
        alert('Серверний інсталяційний пакет успішно опубліковано!');
      }} catch (e) {{
        alert('Помилка публікації серверного пакета: ' + e.message);
      }}
    }}

    async function activateServerPackage(code) {{
      try {{
        await apiFetch('/ota/api/server/policy', {{
          method: 'PATCH',
          headers: {{ 'Content-Type': 'application/json' }},
          body: JSON.stringify({{ active_version_code: code }}),
        }});
        await loadReleases();
      }} catch (e) {{
        alert('Помилка: ' + e.message);
      }}
    }}

    async function deleteServerPackage(code) {{
      if (!confirm('Видалити серверний пакет build ' + code + '?')) return;
      try {{
        await apiFetch('/ota/api/server/releases/' + code, {{ method: 'DELETE' }});
        await loadReleases();
      }} catch (e) {{
        alert('Помилка: ' + e.message);
      }}
    }}
  </script>
</body>
</html>"""
