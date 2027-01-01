"""
PDF Electronic Seal (PAdES / X.509) & Tamper-Evident Verification Service.

Provides:
1. Auto-provisioned RSA-2048 X.509 Electronic Seal certificate & private key
   stored encrypted (Fernet enc:v1:) in `system_settings` (Zero-.env friendly).
2. Cryptographic PAdES-B-B certification signing (DocMDP NO_CHANGES) via pyHanko.
3. Crisp QR code PNG generation via segno for embedding into PDF reports.
4. Issued report registry persistence (`issued_reports` table) with exact SHA-256.
5. Byte-level SHA-256 + PAdES cryptographic verification for uploaded PDF files.
"""

from __future__ import annotations

import asyncio
import datetime
import hashlib
import io
import json
import logging
import re
import secrets
from dataclasses import dataclass
from typing import Any, Dict, Optional, Tuple

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.core.secrets import decrypt_secret, encrypt_secret
from backend.app.core.timezone import now_facility, now_utc, to_facility_time
from backend.app.models.issued_report import IssuedReport
from backend.app.models.settings import SystemSetting
from backend.app.services.settings_service import get_runtime_setting

logger = logging.getLogger(__name__)

_SEAL_KEY_SETTING = "pdf_seal_private_key_pem"
_SEAL_CERT_SETTING = "pdf_seal_cert_pem"

# In-memory cache of (cert_pem_bytes, key_pem_bytes, fingerprint_sha256, subject_str)
_CACHED_SEAL: Optional[Tuple[bytes, bytes, str, str]] = None


class ReportUidCollisionError(RuntimeError):
    """Raised when a generated report_uid collides with an existing row in issued_reports."""


@dataclass
class SignedReportResult:
    pdf_bytes: bytes
    report_uid: str
    sha256_hash: str
    file_size_bytes: int
    verify_url: str
    signed_pades: bool
    signer_subject: str
    signer_fingerprint: str


def clear_seal_cache() -> None:
    """Clear in-memory cached X.509 seal (useful in tests or key rotation)."""
    global _CACHED_SEAL
    _CACHED_SEAL = None


def generate_report_uid(prefix: str = "SD") -> str:
    """Generate a compact, URL-safe, human-readable document ID, e.g. SD-20261208-A1B2C3D4."""
    date_part = now_facility().strftime("%Y%m%d")
    rand_part = secrets.token_hex(4).upper()
    return f"{prefix}-{date_part}-{rand_part}"


def build_verify_url(report_uid: str) -> str:
    """Build canonical public verification URL using primary_domain runtime setting."""
    domain = str(get_runtime_setting("primary_domain", "") or "").strip()
    if domain:
        if domain.startswith("http://") or domain.startswith("https://"):
            base = domain.rstrip("/")
        else:
            base = f"https://{domain.rstrip('/')}"
    else:
        base = "https://sdgen.pp.ua"
    return f"{base}/verify/{report_uid}"


def generate_qr_png_bytes(url: str, scale: int = 4, border: int = 1) -> bytes:
    """Render a crisp PNG QR code into memory using pure-Python segno."""
    import segno

    qr = segno.make(url, error="m")
    buf = io.BytesIO()
    qr.save(buf, kind="png", scale=scale, border=border, dark="#0f172a", light="#ffffff")
    return buf.getvalue()


def _generate_self_signed_seal_pem(org_name: str) -> Tuple[bytes, bytes, str, str]:
    """Generate a new RSA-2048 self-signed X.509 Electronic Seal certificate."""
    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)

    safe_org = (org_name or "SD-GEN016 Service Desk").strip()[:64]
    subject = issuer = x509.Name([
        x509.NameAttribute(NameOID.COUNTRY_NAME, "UA"),
        x509.NameAttribute(NameOID.ORGANIZATION_NAME, safe_org),
        x509.NameAttribute(NameOID.COMMON_NAME, "SD-GEN016 Electronic Seal"),
    ])

    now = datetime.datetime.now(datetime.timezone.utc)
    cert = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(issuer)
        .public_key(private_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(minutes=5))
        .not_valid_after(now + datetime.timedelta(days=3650))
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(
            x509.KeyUsage(
                digital_signature=True,
                content_commitment=True,
                key_encipherment=False,
                data_encipherment=False,
                key_agreement=False,
                key_cert_sign=False,
                crl_sign=False,
                encipher_only=False,
                decipher_only=False,
            ),
            critical=True,
        )
        .sign(private_key, hashes.SHA256())
    )

    cert_pem = cert.public_bytes(serialization.Encoding.PEM)
    key_pem = private_key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    )
    fingerprint = cert.fingerprint(hashes.SHA256()).hex().upper()
    subject_str = f"CN=SD-GEN016 Electronic Seal, O={safe_org}, C=UA"
    return cert_pem, key_pem, fingerprint, subject_str


def _extract_cert_meta(cert_pem: bytes) -> Tuple[str, str]:
    cert = x509.load_pem_x509_certificate(cert_pem)
    fingerprint = cert.fingerprint(hashes.SHA256()).hex().upper()
    subject_str = cert.subject.rfc4514_string()
    return fingerprint, subject_str


async def get_or_create_seal_material(db: AsyncSession) -> Tuple[bytes, bytes, str, str]:
    """
    Retrieve the server's X.509 Electronic Seal certificate & private key from DB
    (encrypted via Fernet) or auto-generate and persist on first use.
    """
    global _CACHED_SEAL
    if _CACHED_SEAL is not None:
        return _CACHED_SEAL

    res = await db.execute(
        select(SystemSetting).where(SystemSetting.key.in_([_SEAL_KEY_SETTING, _SEAL_CERT_SETTING]))
    )
    rows = {row.key: row.value_json for row in res.scalars().all()}

    stored_key_raw = rows.get(_SEAL_KEY_SETTING)
    stored_cert_raw = rows.get(_SEAL_CERT_SETTING)

    if stored_key_raw and stored_cert_raw:
        try:
            enc_key = json.loads(stored_key_raw)
            cert_str = json.loads(stored_cert_raw)
            key_str = decrypt_secret(enc_key)
            if key_str and cert_str and "BEGIN" in key_str and "BEGIN CERTIFICATE" in cert_str:
                cert_pem = cert_str.encode("utf-8")
                key_pem = key_str.encode("utf-8")
                fingerprint, subject_str = _extract_cert_meta(cert_pem)
                _CACHED_SEAL = (cert_pem, key_pem, fingerprint, subject_str)
                return _CACHED_SEAL
        except Exception as exc:
            logger.warning("Stored PDF seal material could not be loaded (%s); regenerating", exc)

    org_name = str(get_runtime_setting("organization_name", "SD-GEN016 Service Desk") or "SD-GEN016 Service Desk")
    cert_pem, key_pem, fingerprint, subject_str = await asyncio.to_thread(_generate_self_signed_seal_pem, org_name)

    enc_key_val = json.dumps(encrypt_secret(key_pem.decode("utf-8")))
    cert_val = json.dumps(cert_pem.decode("utf-8"))

    for key_name, val_json in ((_SEAL_KEY_SETTING, enc_key_val), (_SEAL_CERT_SETTING, cert_val)):
        existing = await db.execute(select(SystemSetting).where(SystemSetting.key == key_name))
        obj = existing.scalar_one_or_none()
        if obj is not None:
            obj.value_json = val_json
        else:
            db.add(SystemSetting(key=key_name, value_json=val_json))

    await db.flush()
    _CACHED_SEAL = (cert_pem, key_pem, fingerprint, subject_str)
    return _CACHED_SEAL


def _sign_pdf_sync(
    raw_pdf_bytes: bytes,
    cert_pem: bytes,
    key_pem: bytes,
    reason: str,
    location: str,
    signer_name: str,
) -> bytes:
    """Apply a PAdES-B-B certification signature (DocMDP NO_CHANGES) to PDF bytes."""
    from asn1crypto import keys as asn1_keys
    from asn1crypto import pem as asn1_pem
    from asn1crypto import x509 as asn1_x509
    from pyhanko.pdf_utils.incremental_writer import IncrementalPdfFileWriter
    from pyhanko.sign import fields as sig_fields
    from pyhanko.sign import signers

    _, _, cert_der = asn1_pem.unarmor(cert_pem)
    _, _, key_der = asn1_pem.unarmor(key_pem)

    asn1_cert = asn1_x509.Certificate.load(cert_der)
    asn1_key = asn1_keys.PrivateKeyInfo.load(key_der)

    signer = signers.SimpleSigner(
        signing_cert=asn1_cert,
        signing_key=asn1_key,
        cert_registry=None,
    )

    writer = IncrementalPdfFileWriter(io.BytesIO(raw_pdf_bytes))
    sig_meta = signers.PdfSignatureMetadata(
        field_name="SDGEN016_Electronic_Seal",
        md_algorithm="sha256",
        reason=reason,
        location=location,
        name=signer_name,
        certify=True,
        docmdp_permissions=sig_fields.MDPPerm.NO_CHANGES,
    )

    out_buf = io.BytesIO()
    signers.sign_pdf(
        writer,
        signature_meta=sig_meta,
        signer=signer,
        output=out_buf,
    )
    return out_buf.getvalue()


async def sign_and_register_pdf(
    db: AsyncSession,
    raw_pdf_bytes: bytes,
    report_uid: str,
    report_type: str,
    title: str,
    period_label: str,
    issued_by: str,
    facility_id: Optional[int] = None,
    facility_name: Optional[str] = None,
    generator_id: Optional[int] = None,
    generator_name: Optional[str] = None,
    summary_data: Optional[Dict[str, Any]] = None,
) -> SignedReportResult:
    """
    Cryptographically sign a PDF with PAdES (DocMDP NO_CHANGES), compute its
    final SHA-256 hash, and register it in `issued_reports`.
    """
    cert_pem, key_pem, fingerprint, subject_str = await get_or_create_seal_material(db)
    org_name = str(get_runtime_setting("organization_name", "SD-GEN016 Service Desk") or "SD-GEN016 Service Desk")

    reason = f"Офіційний звіт SD-GEN016 ({report_uid}). Захист цілісності документа."
    location = "Ukraine (Europe/Kyiv)"
    signed_pades = False
    final_pdf_bytes = raw_pdf_bytes

    try:
        final_pdf_bytes = await asyncio.to_thread(
            _sign_pdf_sync,
            raw_pdf_bytes,
            cert_pem,
            key_pem,
            reason,
            location,
            f"SD-GEN016 Electronic Seal ({org_name})",
        )
        signed_pades = True
    except Exception as exc:
        logger.error("PAdES signing failed for %s (%s); falling back to SHA-256 registry only", report_uid, exc)
        final_pdf_bytes = raw_pdf_bytes
        signed_pades = False

    sha256_hash = hashlib.sha256(final_pdf_bytes).hexdigest()
    verify_url = build_verify_url(report_uid)

    record = IssuedReport(
        report_uid=report_uid,
        report_type=report_type,
        title=title[:255],
        facility_id=facility_id,
        facility_name=(facility_name[:255] if facility_name else None),
        generator_id=generator_id,
        generator_name=(generator_name[:255] if generator_name else None),
        period_label=(period_label or "")[:120],
        issued_by=(issued_by or "Система SD-GEN016")[:255],
        sha256_hash=sha256_hash,
        file_size_bytes=len(final_pdf_bytes),
        signed_pades=signed_pades,
        signer_subject=subject_str[:255],
        signer_fingerprint=fingerprint[:64],
        summary_json=json.dumps(summary_data, ensure_ascii=False) if summary_data else None,
        created_at=now_utc(),
    )
    db.add(record)
    try:
        await db.commit()
    except IntegrityError as exc:
        await db.rollback()
        raise ReportUidCollisionError(f"report_uid collision for {report_uid}") from exc

    return SignedReportResult(
        pdf_bytes=final_pdf_bytes,
        report_uid=report_uid,
        sha256_hash=sha256_hash,
        file_size_bytes=len(final_pdf_bytes),
        verify_url=verify_url,
        signed_pades=signed_pades,
        signer_subject=subject_str,
        signer_fingerprint=fingerprint,
    )


def _inspect_pades_sync(pdf_bytes: bytes, trusted_cert_pem: Optional[bytes]) -> Dict[str, Any]:
    """Inspect embedded PAdES signatures inside a PDF file."""
    from asn1crypto import pem as asn1_pem
    from asn1crypto import x509 as asn1_x509
    from pyhanko.pdf_utils.reader import PdfFileReader
    from pyhanko.sign.validation import validate_pdf_signature
    from pyhanko_certvalidator import ValidationContext

    result: Dict[str, Any] = {
        "has_signature": False,
        "intact": False,
        "valid": False,
        "trusted": False,
        "field_name": None,
        "signer_cn": None,
        "error": None,
    }
    try:
        reader = PdfFileReader(io.BytesIO(pdf_bytes), strict=False)
        sigs = list(reader.embedded_signatures)
        if not sigs:
            return result

        sig = sigs[-1]
        result["has_signature"] = True
        result["field_name"] = getattr(sig, "field_name", None)

        vc = None
        if trusted_cert_pem:
            try:
                _, _, der = asn1_pem.unarmor(trusted_cert_pem)
                trust_root = asn1_x509.Certificate.load(der)
                vc = ValidationContext(trust_roots=[trust_root], allow_fetching=False)
            except Exception:
                vc = None

        status = validate_pdf_signature(sig, signer_validation_context=vc)
        result["intact"] = bool(status.intact)
        result["valid"] = bool(status.valid)
        result["trusted"] = bool(getattr(status, "trusted", False))
        signing_cert = getattr(status, "signing_cert", None)
        if signing_cert is not None:
            try:
                result["signer_cn"] = signing_cert.subject.human_friendly
            except Exception:
                pass
    except Exception as exc:
        result["error"] = str(exc)

    return result


_PUBLIC_SUMMARY_KEYS = (
    "total_hours",
    "total_fuel_consumed_l",
    "runs_count",
    "maintenance_count",
    "faults_count",
)


def _public_issued_by(raw_issued_by: Optional[str]) -> str:
    """Strip trailing '(login)' from issued_by so account logins are not exposed publicly."""
    val = str(raw_issued_by or "").strip()
    if not val:
        return "Система SD-GEN016"
    cleaned = re.sub(r"\s*\([^()]*\)\s*$", "", val).strip()
    return cleaned or "Користувач SD-GEN016"


def serialize_issued_report(rec: IssuedReport) -> Dict[str, Any]:
    """Serialize IssuedReport for public verification responses (no sensitive PII or financial figures)."""
    summary: Dict[str, Any] = {}
    if rec.summary_json:
        try:
            raw_summary = json.loads(rec.summary_json)
            if isinstance(raw_summary, dict):
                summary = {k: raw_summary[k] for k in _PUBLIC_SUMMARY_KEYS if k in raw_summary}
        except Exception:
            summary = {}

    created_local = to_facility_time(rec.created_at)
    return {
        "report_uid": rec.report_uid,
        "report_type": rec.report_type,
        "title": rec.title,
        "facility_name": rec.facility_name or "Усі об'єкти",
        "generator_name": rec.generator_name or "Усі генератори",
        "period_label": rec.period_label,
        "issued_by": _public_issued_by(rec.issued_by),
        "sha256_hash": rec.sha256_hash,
        "file_size_bytes": rec.file_size_bytes,
        "signed_pades": bool(rec.signed_pades),
        "signer_subject": rec.signer_subject,
        "signer_fingerprint": rec.signer_fingerprint,
        "summary": summary,
        "created_at_kyiv": created_local.strftime("%d.%m.%Y %H:%M:%S") if created_local else "",
    }


async def verify_pdf_file(
    db: AsyncSession,
    pdf_bytes: bytes,
    expected_report_uid: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Verify an uploaded PDF file against:
    1. Exact byte-level SHA-256 match in `issued_reports`.
    2. Embedded PAdES cryptographic signature integrity.
    """
    uploaded_sha256 = hashlib.sha256(pdf_bytes).hexdigest()

    # Load server's certificate (if any) for trust check
    trusted_cert_pem: Optional[bytes] = None
    try:
        cert_pem, _, _, _ = await get_or_create_seal_material(db)
        trusted_cert_pem = cert_pem
    except Exception:
        trusted_cert_pem = None

    pades_info = await asyncio.to_thread(_inspect_pades_sync, pdf_bytes, trusted_cert_pem)

    # 1. Exact SHA-256 lookup in DB
    res_hash = await db.execute(
        select(IssuedReport).where(IssuedReport.sha256_hash == uploaded_sha256)
    )
    matched_by_hash = res_hash.scalar_one_or_none()

    # 2. Expected UID lookup (if user navigated via QR code /verify/<uid>)
    expected_rec = None
    if expected_report_uid:
        res_uid = await db.execute(
            select(IssuedReport).where(IssuedReport.report_uid == expected_report_uid.strip())
        )
        expected_rec = res_uid.scalar_one_or_none()

    if matched_by_hash is not None:
        # If user opened a specific report_uid page and uploaded a DIFFERENT valid report
        if expected_rec is not None and expected_rec.report_uid != matched_by_hash.report_uid:
            return {
                "status": "MISMATCH_UID",
                "verified": False,
                "message": (
                    f"Завантажений файл є оригіналом іншого звіту ({matched_by_hash.report_uid}), "
                    f"а не запитаного ({expected_rec.report_uid})."
                ),
                "uploaded_sha256": uploaded_sha256,
                "pades": pades_info,
                "report": serialize_issued_report(matched_by_hash),
            }

        pades_ok = (not matched_by_hash.signed_pades) or (pades_info["intact"] and pades_info["valid"])
        if pades_ok:
            return {
                "status": "VALID",
                "verified": True,
                "message": "Оригінал підтверджено: побайтовий SHA-256 та криптографічний підпис PAdES повністю збігаються.",
                "uploaded_sha256": uploaded_sha256,
                "pades": pades_info,
                "report": serialize_issued_report(matched_by_hash),
            }
        return {
            "status": "TAMPERED",
            "verified": False,
            "message": "Криптографічний підпис PAdES пошкоджено.",
            "uploaded_sha256": uploaded_sha256,
            "pades": pades_info,
            "report": serialize_issued_report(matched_by_hash),
        }

    # Not matched by SHA-256! Check if it's tampered
    if expected_rec is not None:
        return {
            "status": "TAMPERED",
            "verified": False,
            "message": (
                f"УВАГА! Завантажений файл НЕ збігається з оригіналом звіту {expected_rec.report_uid}. "
                "Документ було змінено або підроблено після формування!"
            ),
            "uploaded_sha256": uploaded_sha256,
            "expected_sha256": expected_rec.sha256_hash,
            "pades": pades_info,
            "report": serialize_issued_report(expected_rec),
        }

    if pades_info["has_signature"] and not (pades_info["intact"] and pades_info["valid"]):
        return {
            "status": "TAMPERED",
            "verified": False,
            "message": "УВАГА! У файлі виявлено порушений цифровий підпис — документ було модифіковано після підписання!",
            "uploaded_sha256": uploaded_sha256,
            "pades": pades_info,
            "report": None,
        }

    return {
        "status": "NOT_FOUND",
        "verified": False,
        "message": "Файл не знайдено в реєстрі виданих звітів SD-GEN016. Можливо, його було відредаговано або створено поза системою.",
        "uploaded_sha256": uploaded_sha256,
        "pades": pades_info,
        "report": None,
    }
