"""Ed25519 signing, canonical manifest binding, and key-rotation verification helpers."""

from __future__ import annotations

import base64
import hashlib
import json
import os
from dataclasses import dataclass
from typing import Any, Optional

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey


class SignatureVerificationError(ValueError):
    """Raised when an OTA package or manifest fails Ed25519 verification."""


@dataclass(frozen=True)
class VerificationResult:
    verified: bool
    status: str  # "verified" | "unsigned" | "invalid" | "unknown"
    key_id: str = ""
    mode: str = ""  # "manifest" | "raw" | ""
    detail: str = ""


def compute_key_id(public_key_bytes: bytes) -> str:
    """Compute a deterministic short key_id from raw 32-byte Ed25519 public key."""
    return "ed25519-" + hashlib.sha256(public_key_bytes).hexdigest()[:12]


def parse_public_keyring(
    keys_env: str = "",
    legacy_key_b64: str = "",
    legacy_key_id: str = "",
) -> dict[str, bytes]:
    """Parse Ed25519 public keyring from JSON map, comma list, and/or legacy single key."""
    keyring: dict[str, bytes] = {}

    raw_keys = (keys_env or "").strip()
    if raw_keys:
        if raw_keys.startswith("{"):
            parsed = json.loads(raw_keys)
            if not isinstance(parsed, dict):
                raise SignatureVerificationError("OTA_ED25519_PUBLIC_KEYS має бути JSON-об'єктом {key_id: base64}.")
            for kid, b64 in parsed.items():
                kid_clean = str(kid).strip()
                pub_bytes = _decode_raw_pubkey(str(b64).strip())
                if kid_clean:
                    keyring[kid_clean] = pub_bytes
        else:
            for item in raw_keys.split(","):
                item = item.strip()
                if not item:
                    continue
                if ":" in item:
                    kid, b64 = item.split(":", 1)
                    kid_clean = kid.strip()
                    pub_bytes = _decode_raw_pubkey(b64.strip())
                    keyring[kid_clean] = pub_bytes
                else:
                    pub_bytes = _decode_raw_pubkey(item)
                    keyring[compute_key_id(pub_bytes)] = pub_bytes

    leg = (legacy_key_b64 or "").strip()
    if leg:
        pub_bytes = _decode_raw_pubkey(leg)
        kid = (legacy_key_id or "").strip() or compute_key_id(pub_bytes)
        keyring.setdefault(kid, pub_bytes)
        keyring.setdefault("default", pub_bytes)

    return keyring


def load_keyring_from_env() -> dict[str, bytes]:
    """Load configured Ed25519 public keyring from environment variables."""
    return parse_public_keyring(
        keys_env=os.getenv("OTA_ED25519_PUBLIC_KEYS", ""),
        legacy_key_b64=os.getenv("OTA_ED25519_PUBLIC_KEY", ""),
        legacy_key_id=os.getenv("OTA_ED25519_KEY_ID", ""),
    )


def _decode_raw_pubkey(b64_str: str) -> bytes:
    try:
        raw = base64.b64decode(b64_str, validate=True)
    except Exception as exc:
        raise SignatureVerificationError("Некоректний формат base64 публічного ключа Ed25519.") from exc
    if len(raw) != 32:
        raise SignatureVerificationError(f"Публічний ключ Ed25519 має містити 32 байти (отримано {len(raw)}).")
    return raw


def build_canonical_manifest(
    *,
    channel: str,
    version_name: str,
    version_code: int,
    sha256: str,
    file_size: int,
    key_id: str,
    min_native_version_code: int = 0,
    published_at: str = "",
) -> dict[str, Any]:
    """Construct canonical signed manifest payload bound to package identity & checksum."""
    payload: dict[str, Any] = {
        "schema_version": 1,
        "channel": str(channel).strip().lower(),
        "version_name": str(version_name).strip(),
        "version_code": int(version_code),
        "sha256": str(sha256).strip().lower(),
        "file_size": int(file_size),
        "key_id": str(key_id).strip(),
    }
    if payload["channel"] == "web":
        payload["min_native_version_code"] = int(min_native_version_code)
    if published_at:
        payload["published_at"] = str(published_at).strip()
    return payload


def canonical_manifest_bytes(manifest: dict[str, Any]) -> bytes:
    """Serialize manifest deterministically for Ed25519 signing/verification."""
    return json.dumps(manifest, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("utf-8")


def verify_package_signature(
    *,
    file_path: str,
    expected_channel: str,
    expected_version_name: str,
    expected_version_code: int,
    expected_sha256: str,
    expected_file_size: int,
    expected_min_native: int = 0,
    signature_b64: str = "",
    key_id: str = "",
    signed_manifest_json: str = "",
    keyring: Optional[dict[str, bytes]] = None,
    require_signature: bool = False,
) -> VerificationResult:
    """Verify Ed25519 signature over canonical manifest (preferred) or legacy raw package bytes."""
    sig_clean = (signature_b64 or "").strip()
    manifest_raw = (signed_manifest_json or "").strip()
    req_key_id = (key_id or "").strip()
    active_keyring = keyring if keyring is not None else {}

    if not sig_clean:
        if require_signature:
            raise SignatureVerificationError("Відсутній обов'язковий підпис Ed25519 (signature_ed25519).")
        return VerificationResult(
            verified=False,
            status="unsigned",
            key_id=req_key_id,
            detail="Підпис Ed25519 не надано.",
        )

    if not active_keyring:
        if require_signature:
            raise SignatureVerificationError(
                "Перевірка підпису обов'язкова, але публічні ключі Ed25519 не налаштовані на сервері."
            )
        return VerificationResult(
            verified=False,
            status="unknown",
            key_id=req_key_id,
            detail="Публічні ключі Ed25519 не налаштовані на сервері.",
        )

    try:
        sig_bytes = base64.b64decode(sig_clean, validate=True)
    except Exception as exc:
        raise SignatureVerificationError("Некоректний base64-формат підпису Ed25519.") from exc

    if len(sig_bytes) != 64:
        raise SignatureVerificationError("Некоректна довжина підпису Ed25519 (очікується 64 байти).")

    # Preferred mode: canonical manifest bound to channel, version, SHA-256, size, key_id
    if manifest_raw:
        try:
            manifest_obj = json.loads(manifest_raw)
        except Exception as exc:
            raise SignatureVerificationError("Пошкоджений JSON у signed_manifest.") from exc
        if not isinstance(manifest_obj, dict):
            raise SignatureVerificationError("signed_manifest має бути JSON-об'єктом.")

        if int(manifest_obj.get("schema_version") or 0) != 1:
            raise SignatureVerificationError("Непідтримувана schema_version у signed_manifest.")
        if str(manifest_obj.get("channel") or "").strip().lower() != expected_channel.strip().lower():
            raise SignatureVerificationError("Канал у signed_manifest не збігається з каналом завантаження.")
        if str(manifest_obj.get("version_name") or "").strip() != expected_version_name.strip():
            raise SignatureVerificationError("version_name у signed_manifest не збігається з метаданими пакета.")
        if int(manifest_obj.get("version_code") or -1) != int(expected_version_code):
            raise SignatureVerificationError("version_code у signed_manifest не збігається з метаданими пакета.")
        if str(manifest_obj.get("sha256") or "").strip().lower() != expected_sha256.strip().lower():
            raise SignatureVerificationError("SHA-256 у signed_manifest не збігається з контрольним хешем файлу.")
        if int(manifest_obj.get("file_size") or -1) != int(expected_file_size):
            raise SignatureVerificationError("file_size у signed_manifest не збігається з розміром файлу.")
        if expected_channel.strip().lower() == "web":
            if int(manifest_obj.get("min_native_version_code") or 0) != int(expected_min_native):
                raise SignatureVerificationError("min_native_version_code у signed_manifest не збігається.")

        manifest_kid = str(manifest_obj.get("key_id") or "").strip()
        if req_key_id and manifest_kid and req_key_id != manifest_kid:
            raise SignatureVerificationError("key_id не збігається з key_id у signed_manifest.")
        effective_kid = manifest_kid or req_key_id

        candidates = _select_candidate_keys(active_keyring, effective_kid)
        if not candidates:
            raise SignatureVerificationError(f"Невідомий key_id підпису: {effective_kid or '(порожній)'}.")

        payload_bytes = canonical_manifest_bytes(manifest_obj)
        for kid, pub_bytes in candidates:
            try:
                Ed25519PublicKey.from_public_bytes(pub_bytes).verify(sig_bytes, payload_bytes)
                return VerificationResult(
                    verified=True,
                    status="verified",
                    key_id=kid,
                    mode="manifest",
                    detail="Підпис маніфесту Ed25519 підтверджено.",
                )
            except InvalidSignature:
                continue
        raise SignatureVerificationError("Недійсний криптографічний підпис Ed25519 маніфесту пакета!")

    # Legacy raw-bytes fallback (compatible with older sign_ota.py without manifest)
    candidates = _select_candidate_keys(active_keyring, req_key_id)
    if not candidates:
        raise SignatureVerificationError(f"Невідомий key_id підпису: {req_key_id or '(порожній)'}.")

    with open(file_path, "rb") as fp:
        raw_payload = fp.read()

    for kid, pub_bytes in candidates:
        try:
            Ed25519PublicKey.from_public_bytes(pub_bytes).verify(sig_bytes, raw_payload)
            return VerificationResult(
                verified=True,
                status="verified",
                key_id=kid,
                mode="raw",
                detail="Legacy-підпис Ed25519 файлу підтверджено.",
            )
        except InvalidSignature:
            continue
    raise SignatureVerificationError("Недійсний криптографічний підпис Ed25519 пакета!")


def _select_candidate_keys(keyring: dict[str, bytes], key_id: str) -> list[tuple[str, bytes]]:
    if key_id:
        if key_id in keyring:
            return [(key_id, keyring[key_id])]
        return []
    # Deduplicate by raw public key bytes while preserving order
    seen: set[bytes] = set()
    out: list[tuple[str, bytes]] = []
    for kid, pub in keyring.items():
        if pub not in seen:
            seen.add(pub)
            out.append((kid, pub))
    return out
