import datetime
from sqlalchemy import Column, Integer, String, Boolean, DateTime, Text, Index
from backend.app.database import Base


def _utc_now_naive() -> datetime.datetime:
    return datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)


class IssuedReport(Base):
    """Registry of cryptographically sealed PDF reports issued by SD-GEN016."""

    __tablename__ = "issued_reports"

    id = Column(Integer, primary_key=True, index=True)
    report_uid = Column(String(40), unique=True, nullable=False, index=True)
    report_type = Column(String(40), nullable=False, default="OPERATIONAL_PDF")
    title = Column(String(255), nullable=False)
    facility_id = Column(Integer, nullable=True, index=True)
    facility_name = Column(String(255), nullable=True)
    generator_id = Column(Integer, nullable=True, index=True)
    generator_name = Column(String(255), nullable=True)
    period_label = Column(String(120), nullable=False, default="")
    issued_by = Column(String(255), nullable=False, default="Система SD-GEN016")
    sha256_hash = Column(String(64), nullable=False, index=True)
    file_size_bytes = Column(Integer, nullable=False, default=0)
    signed_pades = Column(Boolean, nullable=False, default=True)
    signer_subject = Column(String(255), nullable=True)
    signer_fingerprint = Column(String(64), nullable=True)
    summary_json = Column(Text, nullable=True)
    created_at = Column(DateTime, nullable=False, default=_utc_now_naive, index=True)

    __table_args__ = (
        Index("ix_issued_reports_uid_sha256", "report_uid", "sha256_hash"),
    )
