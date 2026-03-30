# =============================================================================
#  models.py — SQLAlchemy models untuk Aplikasi Absensi Digital
#  ✅ MySQL-compatible (via PyMySQL / mysqlclient)
#  Perubahan dari versi PostgreSQL:
#    - UUID(as_uuid=False) → String(36) + CHAR(36) via TypeDecorator
#    - JSONB           → JSON
#    - INET            → String(45)  — cukup untuk IPv6
#    - db.ARRAY(...)   → JSON        — MySQL tidak punya native ARRAY
#    - Enum create_type=False → pakai String + CheckConstraint (lebih portable)
#    - postgresql_where di Index dihapus (MySQL tidak support partial index)
#    - DateTime(timezone=True) → DateTime (MySQL DATETIME tidak simpan tz,
#      aplikasi bertanggung jawab menyimpan semua waktu dalam UTC/WIB)
# =============================================================================

from __future__ import annotations

import uuid
from datetime import date, datetime, time
from zoneinfo import ZoneInfo

from flask_login import UserMixin
from flask_sqlalchemy import SQLAlchemy
from sqlalchemy import (
    BigInteger, Boolean, CheckConstraint, Column, Date,
    DateTime, Enum, ForeignKey, Index, Integer, Numeric,
    String, Text, Time, UniqueConstraint, JSON,
    event,
)
from sqlalchemy.orm import relationship, validates

db = SQLAlchemy()

WIB = ZoneInfo("Asia/Jakarta")


def _uuid() -> str:
    return str(uuid.uuid4())


def _now() -> datetime:
    return datetime.now(WIB)


# ---------------------------------------------------------------------------
# Enum values — tetap sama, dipakai di Column Enum(...) bawah
# ---------------------------------------------------------------------------
USER_ROLES      = ("employee", "manager", "executive")
ATTEND_STATUSES = ("present", "late", "absent", "day_off", "extra_off", "sick", "remote")
LEAVE_TYPES     = ("day_off", "extra_off", "sick")
LEAVE_STATUSES  = ("pending", "approved", "rejected", "cancelled")


# =============================================================================
#  1. Office
# =============================================================================

class Office(db.Model):
    __tablename__ = "offices"

    id                     = Column(String(36), primary_key=True, default=_uuid)
    name                   = Column(String(100), nullable=False)
    address                = Column(Text)
    latitude               = Column(Numeric(10, 7), nullable=False)
    longitude              = Column(Numeric(10, 7), nullable=False)
    radius_meters          = Column(Integer, nullable=False, default=150)
    timezone               = Column(String(50), nullable=False, default="Asia/Jakarta")
    work_start             = Column(Time, nullable=False, default=time(8, 0))
    work_end               = Column(Time, nullable=False, default=time(17, 0))
    late_tolerance_minutes = Column(Integer, nullable=False, default=15)
    is_active              = Column(Boolean, nullable=False, default=True)
    meta                   = Column(JSON)                           # ← JSONB → JSON
    created_at             = Column(DateTime, nullable=False, default=_now)
    updated_at             = Column(DateTime, onupdate=_now)

    __table_args__ = (
        Index("idx_offices_active", "is_active"),
    )

    user_offices     = relationship("UserOffice",    back_populates="office", lazy="dynamic",
                                    cascade="all, delete-orphan")
    work_schedules   = relationship("WorkSchedule",  back_populates="office", lazy="dynamic",
                                    cascade="all, delete-orphan")
    attendance_logs  = relationship("AttendanceLog", back_populates="office", lazy="dynamic")
    company_day_offs = relationship("CompanyDayOff", back_populates="office", lazy="dynamic")

    def __repr__(self) -> str:
        return f"<Office {self.name}>"

    @property
    def lat(self) -> float:
        return float(self.latitude)

    @property
    def lng(self) -> float:
        return float(self.longitude)


# =============================================================================
#  2. User
# =============================================================================

class User(UserMixin, db.Model):
    """
    Semua pengguna sistem: employee, manager, executive.
    Flask-Login menggunakan is_active dari kolom DB secara langsung.
    Soft-delete via deleted_at (NULL = aktif).
    """
    __tablename__ = "users"

    id                  = Column(String(36), primary_key=True, default=_uuid)
    full_name           = Column(String(150), nullable=False)
    email               = Column(String(200), nullable=False)
    password_hash       = Column(String(255), nullable=False)
    role                = Column(
                            Enum(*USER_ROLES, name="user_role"),
                            nullable=False, default="employee"
                          )
    employee_code       = Column(String(50))
    department          = Column(String(100))
    phone               = Column(String(20))
    avatar_url          = Column(Text)
    is_active           = Column(Boolean, nullable=False, default=True)
    last_login_at       = Column(DateTime)
    password_changed_at = Column(DateTime)
    meta                = Column(JSON)                              # ← JSONB → JSON
    deleted_at          = Column(DateTime)
    created_at          = Column(DateTime, nullable=False, default=_now)
    updated_at          = Column(DateTime, onupdate=_now)

    __table_args__ = (
        UniqueConstraint("email", name="users_email_unique"),
        Index("idx_users_active",  "is_active"),
        Index("idx_users_role",    "role"),
        Index("idx_users_deleted", "deleted_at"),
    )

    user_offices = relationship(
        "UserOffice", back_populates="user", lazy="dynamic",
        foreign_keys="UserOffice.user_id",
        cascade="all, delete-orphan",
    )
    work_schedules = relationship(
        "WorkSchedule", back_populates="user", lazy="dynamic",
        foreign_keys="WorkSchedule.user_id",
        cascade="all, delete-orphan",
    )
    leave_requests = relationship(
        "LeaveRequest", back_populates="user", lazy="dynamic",
        foreign_keys="LeaveRequest.user_id",
        cascade="all, delete-orphan",
    )
    attendance_logs = relationship(
        "AttendanceLog", back_populates="user", lazy="dynamic",
        foreign_keys="AttendanceLog.user_id",
    )
    notifications = relationship(
        "Notification", back_populates="user", lazy="dynamic",
        cascade="all, delete-orphan",
    )

    def get_id(self) -> str:
        return str(self.id)

    @property
    def initials(self) -> str:
        parts = self.full_name.strip().split()
        if len(parts) >= 2:
            return (parts[0][0] + parts[1][0]).upper()
        return self.full_name[:2].upper()

    @property
    def first_name(self) -> str:
        return self.full_name.split()[0]

    @property
    def primary_office(self) -> "Office | None":
        uo = UserOffice.query.filter_by(user_id=self.id, is_primary=True).first()
        return uo.office if uo else None

    def __repr__(self) -> str:
        return f"<User {self.email} [{self.role}]>"


# =============================================================================
#  3. UserOffice
# =============================================================================

class UserOffice(db.Model):
    __tablename__ = "user_offices"

    user_id     = Column(String(36), ForeignKey("users.id",   ondelete="CASCADE"), primary_key=True)
    office_id   = Column(String(36), ForeignKey("offices.id", ondelete="CASCADE"), primary_key=True)
    is_primary  = Column(Boolean, nullable=False, default=True)
    assigned_at = Column(DateTime, nullable=False, default=_now)
    assigned_by = Column(String(36), ForeignKey("users.id"), nullable=True)

    user     = relationship("User",   back_populates="user_offices", foreign_keys=[user_id])
    office   = relationship("Office", back_populates="user_offices", foreign_keys=[office_id])
    assigner = relationship("User",   foreign_keys=[assigned_by])

    def __repr__(self) -> str:
        return f"<UserOffice user={self.user_id} office={self.office_id} primary={self.is_primary}>"


# =============================================================================
#  4. WorkSchedule
#  MySQL tidak punya tipe ARRAY — work_days & day_off_day disimpan sebagai JSON
#  Di Python tetap bisa dipakai sebagai list: schedule.work_days = [1,2,3,4,5,6]
# =============================================================================

class WorkSchedule(db.Model):
    __tablename__ = "work_schedules"

    id              = Column(String(36), primary_key=True, default=_uuid)
    user_id         = Column(String(36), ForeignKey("users.id",   ondelete="CASCADE"), nullable=False)
    office_id       = Column(String(36), ForeignKey("offices.id", ondelete="CASCADE"), nullable=False)
    work_days       = Column(JSON, nullable=False)               # ← INTEGER[] → JSON
    day_off_day     = Column(JSON, nullable=False)               # ← INTEGER[] → JSON
    effective_from  = Column(Date, nullable=False)
    effective_until = Column(Date)
    note            = Column(Text)
    created_by      = Column(String(36), ForeignKey("users.id"), nullable=True)
    created_at      = Column(DateTime, nullable=False, default=_now)

    __table_args__ = (
        # MySQL tidak support partial index — index biasa sudah cukup
        Index("idx_schedule_user_active", "user_id", "effective_until"),
    )

    user            = relationship("User",   back_populates="work_schedules", foreign_keys=[user_id])
    office          = relationship("Office", back_populates="work_schedules")
    created_by_user = relationship("User",   foreign_keys=[created_by])

    def __repr__(self) -> str:
        return f"<WorkSchedule user={self.user_id} from={self.effective_from}>"


# =============================================================================
#  5. CompanyDayOff
# =============================================================================

class CompanyDayOff(db.Model):
    __tablename__ = "company_day_offs"

    id          = Column(String(36), primary_key=True, default=_uuid)
    office_id   = Column(String(36), ForeignKey("offices.id"), nullable=True)
    date        = Column(Date, nullable=False)
    name        = Column(String(150), nullable=False)
    applies_to  = Column(String(20), nullable=False, default="all")
    declared_by = Column(String(36), ForeignKey("users.id"), nullable=False)
    note        = Column(Text)
    created_at  = Column(DateTime, nullable=False, default=_now)

    __table_args__ = (
        CheckConstraint("applies_to IN ('all', 'office')", name="ck_company_day_off_applies_to"),
        Index("idx_company_dayoff_date", "date"),
    )

    office   = relationship("Office", back_populates="company_day_offs")
    declarer = relationship("User",   foreign_keys=[declared_by])

    def __repr__(self) -> str:
        return f"<CompanyDayOff {self.date} '{self.name}'>"


# =============================================================================
#  6. LeaveRequest
# =============================================================================

class LeaveRequest(db.Model):
    __tablename__ = "leave_requests"

    id             = Column(String(36), primary_key=True, default=_uuid)
    user_id        = Column(String(36), ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    reviewed_by    = Column(String(36), ForeignKey("users.id"), nullable=True)
    leave_type     = Column(
                       Enum(*LEAVE_TYPES, name="leave_type"),
                       nullable=False
                     )
    start_date     = Column(Date, nullable=False)
    end_date       = Column(Date, nullable=False)
    total_days     = Column(Integer, nullable=False)
    reason         = Column(Text)
    attachment_url = Column(Text)
    status         = Column(
                       Enum(*LEAVE_STATUSES, name="leave_status"),
                       nullable=False, default="pending"
                     )
    manager_note   = Column(Text)
    reviewed_at    = Column(DateTime)
    created_at     = Column(DateTime, nullable=False, default=_now)
    updated_at     = Column(DateTime, onupdate=_now)

    __table_args__ = (
        CheckConstraint("total_days > 0",        name="ck_leave_total_days_positive"),
        CheckConstraint("end_date >= start_date", name="leave_dates_valid"),
        Index("idx_leave_user",   "user_id", "created_at"),
        Index("idx_leave_status", "status"),                       # partial index dihapus
        Index("idx_leave_dates",  "start_date", "end_date"),
    )

    user            = relationship("User",         back_populates="leave_requests", foreign_keys=[user_id])
    reviewer        = relationship("User",         foreign_keys=[reviewed_by])
    attendance_logs = relationship("AttendanceLog", back_populates="leave_request", lazy="dynamic")

    @property
    def type_label(self) -> str:
        return {"day_off": "Libur", "extra_off": "Izin", "sick": "Sakit"}.get(self.leave_type, self.leave_type)

    @property
    def status_label(self) -> str:
        return {
            "pending":   "Menunggu",
            "approved":  "Disetujui",
            "rejected":  "Ditolak",
            "cancelled": "Dibatalkan",
        }.get(self.status, self.status)

    @property
    def date_label(self) -> str:
        MONTHS_SHORT = ["","Jan","Feb","Mar","Apr","Mei","Jun",
                        "Jul","Agu","Sep","Okt","Nov","Des"]
        if self.start_date == self.end_date:
            return f"{self.start_date.day} {MONTHS_SHORT[self.start_date.month]}"
        return (f"{self.start_date.day} {MONTHS_SHORT[self.start_date.month]}"
                f" – {self.end_date.day} {MONTHS_SHORT[self.end_date.month]}")

    def __repr__(self) -> str:
        return f"<LeaveRequest user={self.user_id} {self.leave_type} {self.start_date}>"


# =============================================================================
#  7. AttendanceLog
# =============================================================================

class AttendanceLog(db.Model):
    __tablename__ = "attendance_logs"

    id                  = Column(String(36), primary_key=True, default=_uuid)
    user_id             = Column(String(36), ForeignKey("users.id"),   nullable=False)
    office_id           = Column(String(36), ForeignKey("offices.id"), nullable=False)
    work_date           = Column(Date, nullable=False)
    check_in_at         = Column(DateTime)
    check_out_at        = Column(DateTime)
    check_in_lat        = Column(Numeric(10, 7))
    check_in_lng        = Column(Numeric(10, 7))
    check_out_lat       = Column(Numeric(10, 7))
    check_out_lng       = Column(Numeric(10, 7))
    gps_accuracy_meters = Column(Numeric(8, 2))
    distance_meters     = Column(Numeric(8, 2))
    status              = Column(
                            Enum(*ATTEND_STATUSES, name="attend_status"),
                            nullable=False
                          )
    late_minutes        = Column(Integer, default=0)
    working_minutes     = Column(Integer)
    leave_request_id    = Column(String(36), ForeignKey("leave_requests.id"),   nullable=True)
    company_day_off_id  = Column(String(36), ForeignKey("company_day_offs.id"), nullable=True)
    is_flagged          = Column(Boolean, nullable=False, default=False)
    flag_reason         = Column(String(200))
    source              = Column(String(20), nullable=False, default="gps")
    meta                = Column(JSON)                              # ← JSONB → JSON
    created_at          = Column(DateTime, nullable=False, default=_now)
    updated_at          = Column(DateTime, onupdate=_now)

    __table_args__ = (
        UniqueConstraint("user_id", "work_date", "office_id", name="attendance_unique_per_day"),
        Index("idx_attendance_user_date",   "user_id",   "work_date"),
        Index("idx_attendance_office_date", "office_id", "work_date"),
        Index("idx_attendance_work_date",   "work_date"),
        Index("idx_attendance_status",      "status"),
        Index("idx_attendance_flagged",     "is_flagged"),          # partial index dihapus
    )

    user            = relationship("User",           back_populates="attendance_logs", foreign_keys=[user_id])
    office          = relationship("Office",         back_populates="attendance_logs")
    leave_request   = relationship("LeaveRequest",   back_populates="attendance_logs")
    company_day_off = relationship("CompanyDayOff",  foreign_keys=[company_day_off_id])
    corrections     = relationship("AttendanceCorrection", back_populates="attendance_log",
                                   lazy="dynamic", cascade="all, delete-orphan")

    @property
    def status_label(self) -> str:
        return {
            "present":   "Hadir",
            "late":      "Terlambat",
            "absent":    "Tidak hadir",
            "day_off":   "Libur",
            "extra_off": "Izin",
            "sick":      "Sakit",
            "remote":    "Remote",
        }.get(self.status, self.status)

    @property
    def working_hours_label(self) -> str:
        if not self.working_minutes:
            return "-"
        h, m = divmod(self.working_minutes, 60)
        return f"{h}j {m}m"

    @property
    def check_in_str(self) -> str:
        return self.check_in_at.strftime("%H:%M") if self.check_in_at else "-"

    @property
    def check_out_str(self) -> str:
        return self.check_out_at.strftime("%H:%M") if self.check_out_at else "-"

    def __repr__(self) -> str:
        return f"<AttendanceLog user={self.user_id} date={self.work_date} status={self.status}>"


# =============================================================================
#  8. AttendanceCorrection
# =============================================================================

class AttendanceCorrection(db.Model):
    __tablename__ = "attendance_corrections"

    id               = Column(String(36), primary_key=True, default=_uuid)
    attendance_id    = Column(String(36), ForeignKey("attendance_logs.id"), nullable=False)
    corrected_by     = Column(String(36), ForeignKey("users.id"),           nullable=False)
    old_check_in_at  = Column(DateTime)
    old_check_out_at = Column(DateTime)
    old_status       = Column(Enum(*ATTEND_STATUSES, name="attend_status"))
    new_check_in_at  = Column(DateTime)
    new_check_out_at = Column(DateTime)
    new_status       = Column(Enum(*ATTEND_STATUSES, name="attend_status"))
    reason           = Column(Text, nullable=False)
    created_at       = Column(DateTime, nullable=False, default=_now)

    attendance_log = relationship("AttendanceLog", back_populates="corrections")
    corrector      = relationship("User", foreign_keys=[corrected_by])

    def __repr__(self) -> str:
        return f"<AttendanceCorrection log={self.attendance_id} by={self.corrected_by}>"


# =============================================================================
#  9. Notification
# =============================================================================

class Notification(db.Model):
    __tablename__ = "notifications"

    id         = Column(String(36), primary_key=True, default=_uuid)
    user_id    = Column(String(36), ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    type       = Column(String(50),  nullable=False)
    title      = Column(String(200), nullable=False)
    body       = Column(Text)
    channel    = Column(String(20),  nullable=False, default="in_app")
    ref_type   = Column(String(50))
    ref_id     = Column(String(36))
    is_read    = Column(Boolean, nullable=False, default=False)
    read_at    = Column(DateTime)
    created_at = Column(DateTime, nullable=False, default=_now)

    __table_args__ = (
        # Partial index tidak didukung MySQL — index biasa sudah cukup
        Index("idx_notif_user_unread", "user_id", "is_read"),
    )

    user = relationship("User", back_populates="notifications")

    def mark_read(self) -> None:
        self.is_read = True
        self.read_at = _now()

    def __repr__(self) -> str:
        return f"<Notification user={self.user_id} type={self.type} read={self.is_read}>"


# =============================================================================
#  10. AuditLog
# =============================================================================

class AuditLog(db.Model):
    __tablename__ = "audit_logs"

    id         = Column(BigInteger, primary_key=True, autoincrement=True)
    actor_id   = Column(String(36), ForeignKey("users.id"), nullable=True)
    actor_role = Column(String(20))
    action     = Column(String(100), nullable=False)
    table_name = Column(String(50))
    record_id  = Column(String(36))
    old_data   = Column(JSON)                                       # ← JSONB → JSON
    new_data   = Column(JSON)                                       # ← JSONB → JSON
    ip_address = Column(String(45))                                 # ← INET → VARCHAR(45)
    user_agent = Column(Text)
    created_at = Column(DateTime, nullable=False, default=_now)

    __table_args__ = (
        Index("idx_audit_actor",  "actor_id",   "created_at"),
        Index("idx_audit_record", "table_name", "record_id"),
    )

    actor = relationship("User", foreign_keys=[actor_id])

    def __repr__(self) -> str:
        return f"<AuditLog action={self.action} actor={self.actor_id}>"


# =============================================================================
#  SQLAlchemy event: emulasi trigger updated_at
# =============================================================================

def _set_updated_at(mapper, connection, target):
    target.updated_at = _now()


for _model in (Office, User, LeaveRequest, AttendanceLog):
    event.listen(_model, "before_update", _set_updated_at)


__all__ = [
    "db",
    "Office", "User", "UserOffice", "WorkSchedule", "CompanyDayOff",
    "LeaveRequest", "AttendanceLog", "AttendanceCorrection",
    "Notification", "AuditLog",
    "USER_ROLES", "ATTEND_STATUSES", "LEAVE_TYPES", "LEAVE_STATUSES",
]