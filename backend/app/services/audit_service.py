import json
import logging
import re
from typing import Optional, Any
from sqlalchemy import select
from sqlalchemy.orm import raiseload
from sqlalchemy.ext.asyncio import AsyncSession
from backend.app.database import utc_now
from backend.app.models.audit import AuditLog, SystemAdjustment

logger = logging.getLogger("audit_service")

SENSITIVE_KEY_MARKERS = (
    "password", "passwd", "pwd", "secret", "token", "credential",
    "api_key", "apikey", "private_key", "encryption_key", "access_key",
    "auth_key", "signing_key", "master_key", "session_key", "client_secret",
    "service_account", "firebase_service_account",
    "database_url", "conn_str", "connection_string", "bearer", "key",
    "authorization", "cookie", "set-cookie", "dsn", "jwt", "private",
)

NON_SENSITIVE_KEY_ALLOWLIST = {
    "updated_keys",
    "changed_keys",
    "foreign_key",
    "primary_key",
    "sort_key",
    "idempotency_key",
}

_SENSITIVE_TOKEN_RE = re.compile(r"(^|[_.\-\s])(auth|pass)$")

_INLINE_SECRET_KV_RE = re.compile(
    r'(?i)(["\']?(?:password|passwd|pwd|pass|secret|token|api_?key|authorization|cookie|dsn|credential|'
    r'private_key|encryption_key|auth_key|signing_key|access_key|master_key|session_key|'
    r'client_secret|database_url|connection_string|conn_str|auth)["\']?\s*[:=]\s*)'
    r'("[^"]*"|\'[^\']*\'|[^\s,;}\]]+)'
)
_INLINE_BEARER_RE = re.compile(r"(?i)\b(Bearer|Basic)\s+[A-Za-z0-9\-._~+/]+=*")
_INLINE_URL_CREDS_RE = re.compile(
    r"(?i)\b(postgres(?:ql)?|mysql|redis|mongodb(?:\+srv)?|amqps?)://[^:@/\s]+:[^@/\s]+@"
)

INVALID_JSON_PLACEHOLDER = "[INVALID_JSON_REDACTED]"


def redact_inline_secrets(text: str) -> str:
    """Redact common secret patterns (key=value, Bearer/Basic tokens, DB URLs with passwords) inside strings."""
    if not text:
        return text
    cleaned = _INLINE_URL_CREDS_RE.sub(r"\1://[REDACTED]@", text)
    cleaned = _INLINE_BEARER_RE.sub(r"\1 [REDACTED]", cleaned)
    cleaned = _INLINE_SECRET_KV_RE.sub(r"\1[REDACTED]", cleaned)
    return cleaned


def is_sensitive_key(key: str) -> bool:
    """Returns True if the key name indicates a sensitive secret."""
    k = str(key).strip().lower()
    if k in NON_SENSITIVE_KEY_ALLOWLIST:
        return False
    if any(marker in k for marker in SENSITIVE_KEY_MARKERS):
        return True
    return bool(_SENSITIVE_TOKEN_RE.search(k))


def sanitize_audit_details(data: Any) -> Any:
    """
    Recursively inspects dicts, lists, tuples and sets, redacting any sensitive fields
    such as passwords, tokens, API keys, encryption keys and secrets with '[REDACTED]',
    and scrubbing inline secret patterns in string values.
    """
    if isinstance(data, dict):
        sanitized = {}
        # Check if this dict describes a field change where 'field' or 'field_name' itself is sensitive
        target_field = data.get("field") or data.get("field_name")
        field_is_sensitive = is_sensitive_key(target_field) if isinstance(target_field, str) else False

        for k, v in data.items():
            if is_sensitive_key(k):
                sanitized[k] = "[REDACTED]"
            elif field_is_sensitive and str(k).lower() in ("old_value", "new_value", "value"):
                sanitized[k] = "[REDACTED]"
            else:
                sanitized[k] = sanitize_audit_details(v)
        return sanitized
    elif isinstance(data, (list, tuple, set)):
        return [sanitize_audit_details(item) for item in data]
    elif isinstance(data, str):
        return redact_inline_secrets(data)
    return data


async def log_audit(
    db: AsyncSession,
    action: str,
    entity_type: str,
    entity_id: Optional[str] = None,
    user_id: Optional[int] = None,
    details: Optional[dict] = None,
    ip_address: Optional[str] = None
) -> AuditLog:
    sanitized = sanitize_audit_details(details) if details else None
    details_str = json.dumps(sanitized, ensure_ascii=False, default=str) if sanitized else None
    audit = AuditLog(
        user_id=user_id,
        action=action,
        entity_type=entity_type,
        entity_id=str(entity_id) if entity_id is not None else None,
        details_json=details_str,
        ip_address=ip_address,
        created_at=utc_now()
    )
    db.add(audit)
    await db.flush()
    return audit


async def record_system_adjustment(
    db: AsyncSession,
    user_id: int,
    entity_type: str,
    entity_id: int,
    field_name: str,
    old_value: Any,
    new_value: Any,
    reason: str,
    facility_id: Optional[int] = None,
    target_name: Optional[str] = None,
    ip_address: Optional[str] = None
) -> SystemAdjustment:
    sanitized_old = "[REDACTED]" if is_sensitive_key(field_name) else str(old_value)
    sanitized_new = "[REDACTED]" if is_sensitive_key(field_name) else str(new_value)
    adj = SystemAdjustment(
        user_id=user_id,
        facility_id=facility_id,
        target_name=target_name,
        entity_type=entity_type,
        entity_id=entity_id,
        field_name=field_name,
        old_value=sanitized_old,
        new_value=sanitized_new,
        reason=reason.strip(),
        created_at=utc_now()
    )
    db.add(adj)
    await db.flush()

    # Also register this adjustment in the central audit log
    await log_audit(
        db=db,
        action="SYSTEM_ADJUSTMENT",
        entity_type=entity_type,
        entity_id=str(entity_id),
        user_id=user_id,
        details={
            "facility_id": facility_id,
            "target_name": target_name,
            "field": field_name,
            "old_value": sanitized_old,
            "new_value": sanitized_new,
            "reason": reason.strip(),
        },
        ip_address=ip_address
    )
    return adj


async def sanitize_historical_audit_logs(db: AsyncSession) -> int:
    """
    Scans existing AuditLog records for any unredacted sensitive keys in details_json,
    sanitizes them, and persists the sanitized JSON. Returns the count of sanitized records.
    """
    res = await db.execute(
        select(AuditLog)
        .options(raiseload(AuditLog.user))
        .where(AuditLog.details_json.is_not(None))
    )
    logs = res.scalars().all()
    count = 0
    for log in logs:
        if not log.details_json:
            continue
        try:
            parsed = json.loads(log.details_json)
        except Exception as exc:
            logger.warning("Redacting malformed audit log details_json (id=%s): %s", log.id, exc)
            log.details_json = json.dumps({"raw_redacted": INVALID_JSON_PLACEHOLDER}, ensure_ascii=False)
            count += 1
            continue

        sanitized = sanitize_audit_details(parsed)
        sanitized_str = json.dumps(sanitized, ensure_ascii=False, default=str)
        if sanitized_str != log.details_json:
            log.details_json = sanitized_str
            count += 1
    if count > 0:
        await db.commit()
    return count

