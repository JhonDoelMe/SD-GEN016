from typing import Optional
from sqlalchemy import Column, Integer, BigInteger, String, Boolean, DateTime, Table, ForeignKey
from sqlalchemy.orm import relationship
from backend.app.database import Base, utc_now


# Many-to-Many: User <-> Role
user_roles = Table(
    "user_roles",
    Base.metadata,
    Column("user_id", Integer, ForeignKey("users.id", ondelete="CASCADE"), primary_key=True),
    Column("role_id", Integer, ForeignKey("roles.id", ondelete="CASCADE"), primary_key=True),
)

# Many-to-Many: Role <-> Permission
role_permissions = Table(
    "role_permissions",
    Base.metadata,
    Column("role_id", Integer, ForeignKey("roles.id", ondelete="CASCADE"), primary_key=True),
    Column("permission_id", Integer, ForeignKey("permissions.id", ondelete="CASCADE"), primary_key=True),
)


class Permission(Base):
    __tablename__ = "permissions"

    id = Column(Integer, primary_key=True, index=True)
    code = Column(String(100), unique=True, nullable=False, index=True)
    description = Column(String(255), nullable=True)

    roles = relationship("Role", secondary=role_permissions, back_populates="permissions")


class Role(Base):
    __tablename__ = "roles"

    id = Column(Integer, primary_key=True, index=True)
    name = Column(String(50), unique=True, nullable=False, index=True)
    description = Column(String(255), nullable=True)

    permissions = relationship("Permission", secondary=role_permissions, back_populates="roles", lazy="selectin")
    users = relationship("User", secondary=user_roles, back_populates="roles")


class User(Base):
    __tablename__ = "users"

    id = Column(Integer, primary_key=True, index=True)
    login = Column(String(100), unique=True, nullable=False, index=True)
    email = Column(String(255), nullable=True)
    email_verified = Column(Boolean, default=False, nullable=False)
    pending_email = Column(String(255), nullable=True)
    password_hash = Column(String(255), nullable=False)
    full_name = Column(String(255), nullable=False)
    is_active = Column(Boolean, default=True, nullable=False)
    is_superadmin = Column(Boolean, default=False, nullable=False)
    email_notifications_enabled = Column(Boolean, default=True, nullable=False)
    telegram_notifications_enabled = Column(Boolean, default=False, nullable=False)
    quiet_mode_outside_work_hours = Column(Boolean, default=False, nullable=False)
    alert_region = Column(String(100), nullable=True)
    alert_district = Column(String(120), nullable=True)
    alert_city = Column(String(120), nullable=True)
    notifications_read_at = Column(DateTime, nullable=True)
    facility_id = Column(Integer, ForeignKey("facilities.id", ondelete="SET NULL"), nullable=True, index=True)
    avatar_path = Column(String(255), nullable=True)
    telegram_id = Column(BigInteger, unique=True, nullable=True, index=True)
    telegram_username = Column(String(100), nullable=True)
    google_sub = Column(String(128), unique=True, nullable=True, index=True)
    auth_provider = Column(String(32), nullable=True)
    created_at = Column(DateTime, default=utc_now, nullable=False)
    updated_at = Column(DateTime, default=utc_now, onupdate=utc_now, nullable=False)

    @property
    def avatar_url(self) -> Optional[str]:
        if not self.avatar_path:
            return None
        return f"/uploads/{self.avatar_path.lstrip('/')}"

    facility = relationship("Facility", back_populates="users")
    roles = relationship("Role", secondary=user_roles, back_populates="users", lazy="selectin")
    runs = relationship("GeneratorRun", back_populates="user")
    maintenance_records = relationship("MaintenanceRecord", back_populates="user")
    faults = relationship("Fault", foreign_keys="Fault.user_id", back_populates="user")
    fuel_receipts = relationship("FuelReceipt", back_populates="user")
    fuel_transfers = relationship("FuelTransfer", back_populates="user")
    audit_logs = relationship("AuditLog", back_populates="user")
    adjustments = relationship("SystemAdjustment", back_populates="user")
    password_resets = relationship("PasswordResetToken", back_populates="user", cascade="all, delete-orphan")


class PasswordResetToken(Base):
    __tablename__ = "password_resets"

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    token_hash = Column(String(64), unique=True, nullable=False, index=True)
    expires_at = Column(DateTime, nullable=False, index=True)
    used = Column(Boolean, default=False, nullable=False)
    created_at = Column(DateTime, default=utc_now, nullable=False)

    user = relationship("User", back_populates="password_resets")


class EmailVerificationToken(Base):
    __tablename__ = "email_verification_tokens"

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    email = Column(String(255), nullable=False)
    token_hash = Column(String(64), unique=True, nullable=False, index=True)
    expires_at = Column(DateTime, nullable=False, index=True)
    used = Column(Boolean, default=False, nullable=False)
    created_at = Column(DateTime, default=utc_now, nullable=False)


class TelegramAuthSession(Base):
    __tablename__ = "telegram_auth_sessions"

    id = Column(Integer, primary_key=True, index=True)
    token_hash = Column(String(64), unique=True, nullable=False, index=True)
    purpose = Column(String(20), nullable=False, default="login")  # login | link
    initiator_user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=True, index=True)
    status = Column(String(20), nullable=False, default="pending", index=True)  # pending | confirmed | cancelled | consumed | expired
    telegram_id = Column(BigInteger, nullable=True, index=True)
    telegram_username = Column(String(100), nullable=True)
    telegram_full_name = Column(String(255), nullable=True)
    resolved_user_id = Column(Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True)
    client_device = Column(String(120), nullable=True)
    client_ip = Column(String(45), nullable=True)
    expires_at = Column(DateTime, nullable=False, index=True)
    created_at = Column(DateTime, default=utc_now, nullable=False)
