from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]


def test_tz14_android_native_security_guards():
    java_dir = REPO_ROOT / "android/app/src/main/java/ua/pp/sdgen/app"
    fd_src = (java_dir / "FileDownloadPlugin.java").read_text(encoding="utf-8")
    vault_src = (java_dir / "OfflineAuthVault.java").read_text(encoding="utf-8")
    main_src = (java_dir / "MainActivity.java").read_text(encoding="utf-8")
    paths_xml = (REPO_ROOT / "android/app/src/main/res/xml/file_paths.xml").read_text(encoding="utf-8")

    # K-1: SSRF DNS resolution, origin-scoped Authorization header, size limits
    assert "InetAddress.getAllByName" in fd_src
    assert "isSiteLocalAddress()" in fd_src
    assert "isLoopbackAddress()" in fd_src
    assert "isSameApiOrigin(parsed)" in fd_src
    assert "MAX_DOWNLOAD_BYTES" in fd_src
    assert "MAX_BASE64_CHARS" in fd_src

    # K-2: FileProvider scoped paths (no path=".", no legacy ota_apks)
    assert 'path="."' not in paths_xml
    assert "ota_apks" not in paths_xml
    assert 'path="exports/"' in paths_xml

    # K-3: concurrent SAF saves keyed by callbackId
    assert "ConcurrentHashMap<String, PendingSave>" in fd_src
    assert "pendingSaves.put" in fd_src
    assert "pendingSaves.remove" in fd_src

    # MP-1 & MP-4: Intent scheme validation & synchronous commit on vault clear
    assert '"sdgen016".equalsIgnoreCase(scheme)' in main_src
    assert ".remove(PREF_TOKEN_ENC).commit();" in vault_src
