# Реліз SD-GEN016 v6.11.0 (build 74) — 2027-01-01

## Головне
- **OTA Release Monitor (`/ota/`)**: публічний моніторинг стану та узгодженості версій GitHub, Android APK, Web-OTA, Server ZIP та перевірок CI.
- **Локальний Release Gate (`scripts/run_release_gate.ps1`)**: безкоштовна заміна GitHub Actions із відправкою статусу перевірок у Release Monitor (`POST /ota/api/ci/report`).
- **Посилений криптографічний захист Ed25519**:
  - обов'язкова перевірка підпису канонічного маніфесту Server ZIP із підтримкою ротації ключів (`key_id`);
  - підписаний маніфест Web-OTA з перевіркою на Android (прив'язка полів, захист від downgrade, JCA Ed25519 на Android 13+);
  - обов'язкова перевірка підпису та метаданих Android APK через `scripts/verify_apk.ps1`.
- **Безпечний staging, аудит і виправлення очищення старих серверних архівів**.
