# =============================================================================
#  models.py — SQLAlchemy models untuk Aplikasi Absensi Digital
#  ✅ MySQL-compatible (via PyMySQL / mysqlclient)
#
#  BREAKING CHANGE (migration_new_tables.sql):
#    Tabel `picos` lama (gabungan device + akun) dipecah menjadi:
#      Pico         → hardware headset (picos)
#      PicoAccount  → akun platform per karyawan (pico_accounts)
#    Equipment kini menggunakan paired_pico_id & held_by_user_id
#    ProductionPerformance kini merujuk ke pico_account_id, bukan pico_id
#    Ditambahkan model EquipmentAssignment untuk riwayat assignment alat
#
#  UPDATE (migration_shift_system.sql) v2.0:
#    Ditambahkan model Shift (master data shift kerja per kantor).
#    WorkSchedule kini memiliki FK ke shifts.id (shift_id).
#    AttendanceLog kini memiliki FK ke shifts.id (shift_id) + shift_date.
#    UNIQUE constraint attendance_logs diubah: (user_id, shift_id, shift_date).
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
# Enum values
# ---------------------------------------------------------------------------
USER_ROLES      = ("employee", "manager", "executive")
ATTEND_STATUSES = ("present", "late", "absent", "day_off", "extra_off", "sick", "remote")
LEAVE_TYPES     = ("day_off", "extra_off", "sick")
LEAVE_STATUSES  = ("pending", "approved", "rejected", "cancelled")
SWAP_STATUSES = ("pending", "accepted", "rejected", "cancelled", "expired")

# Pico hardware device
PICO_STATUSES        = ("active", "maintenance", "retired", "lost")
# Pico account (akun platform karyawan)
PICO_ACCOUNT_STATUSES = ("active", "inactive", "resigned")
GENDER_VALUES         = ("male", "female", "other")

EQUIPMENT_CATEGORIES = ("tracker", "camera", "cable", "charger", "mount", "storage", "other")
EQUIPMENT_STATUSES   = ("available", "in_use", "maintenance", "retired", "lost")
ACCOUNT_TYPES        = ("bank", "gopay", "ovo", "dana", "shopepay", "bsi_mobile", "other_ewallet")
PROJECT_STATUSES     = ("active", "completed", "on_hold", "cancelled")
INSPECT_RESULTS      = ("INSPECT_PASSED", "INSPECT_FAILED", "INSPECT_WAITING", "INSPECT_SKIPPED")

# Tipe shift yang didukung sistem
# Tipe shift yang didukung sistem — 7 jadwal kerja perusahaan
#   management  → Kantor         : 08:30–17:30
#   shift_1     → Produksi 1     : 07:00–15:00
#   shift_2     → Produksi 2     : 16:00–00:00  (crosses_midnight)
#   shift_3     → Inventaris 1   : 06:00–14:00
#   shift_4     → Inventaris 2   : 11:00–19:00
#   shift_5     → Inventaris 3   : 17:00–01:00  (crosses_midnight)
#   shift_6     → Security       : 23:00–08:00  (crosses_midnight)
SHIFT_TYPES = ("management", "shift_1", "shift_2", "shift_3", "shift_4", "shift_5", "shift_6")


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
    meta                   = Column(JSON)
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
    shifts           = relationship("Shift",         back_populates="office", lazy="dynamic",
                                    cascade="all, delete-orphan")

    def __repr__(self) -> str:
        return f"<Office {self.name}>"

    @property
    def lat(self) -> float:
        return float(self.latitude)

    @property
    def lng(self) -> float:
        return float(self.longitude)


# =============================================================================
#  2. Department  (master data departemen perusahaan)
# =============================================================================

class Department(db.Model):
    """
    Master data departemen perusahaan.

    Fitur utama:
      • color           → warna badge di UI (hex 7 karakter, default #4f6ef7)
      • default_shift_type → tipe shift bawaan karyawan di departemen ini
      • rotation_enabled   → aktifkan rotasi shift otomatis setiap Senin 00:01
      • rotation_shift_a / rotation_shift_b → pasangan shift yang dirotasi bergantian

    Relasi:
      employees → User.department_id (FK, nullable agar user tanpa dept tetap valid)
    """
    __tablename__ = "departments"

    id                  = Column(String(36), primary_key=True, default=_uuid)
    name                = Column(String(100), nullable=False, unique=True)
    description         = Column(String(255))
    color               = Column(String(7), nullable=False, default="#4f6ef7",
                                  comment="Warna badge hex, e.g. #4f6ef7")
    default_shift_type  = Column(
                            Enum(*SHIFT_TYPES, name="dept_shift_type_enum"),
                            nullable=True,
                            comment="Shift default karyawan di departemen ini"
                          )
    rotation_enabled    = Column(Boolean, nullable=False, default=False,
                                  comment="True = rotasi otomatis aktif setiap Senin")
    rotation_shift_a    = Column(
                            Enum(*SHIFT_TYPES, name="dept_rot_a_enum"),
                            nullable=True,
                            comment="Shift A dalam pasangan rotasi"
                          )
    rotation_shift_b    = Column(
                            Enum(*SHIFT_TYPES, name="dept_rot_b_enum"),
                            nullable=True,
                            comment="Shift B dalam pasangan rotasi"
                          )
    created_at          = Column(DateTime, nullable=False, default=_now)
    updated_at          = Column(DateTime, onupdate=_now)

    __table_args__ = (
        UniqueConstraint("name", name="uq_department_name"),
        Index("idx_dept_rotation", "rotation_enabled"),
    )

    employees = relationship(
        "User", back_populates="department_obj", lazy="dynamic",
        foreign_keys="User.department_id",
    )

    # ── Computed properties ────────────────────────────────────────────────

    @property
    def employee_count(self) -> int:
        """Hitung karyawan aktif (belum dihapus) di departemen ini."""
        return (
            self.employees
            .filter_by(deleted_at=None)
            .count()
        )

    @property
    def shift_label(self) -> str:
        _MAP = {
            "management": "Kantor",
            "shift_1":    "Produksi 1",
            "shift_2":    "Produksi 2",
            "shift_3":    "Inventaris 1",
            "shift_4":    "Inventaris 2",
            "shift_5":    "Inventaris 3",
            "shift_6":    "Security",
        }
        return _MAP.get(self.default_shift_type or "", self.default_shift_type or "—")

    def to_dict(self) -> dict:
        return {
            "id":                 self.id,
            "name":               self.name,
            "description":        self.description,
            "color":              self.color,
            "default_shift_type": self.default_shift_type,
            "rotation_enabled":   self.rotation_enabled,
            "rotation_shift_a":   self.rotation_shift_a,
            "rotation_shift_b":   self.rotation_shift_b,
            "employee_count":     self.employee_count,
        }

    def __repr__(self) -> str:
        return f"<Department {self.name}>"


# =============================================================================
#  3. User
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
    department          = Column(String(100),
                                  comment="Nama departemen legacy (string). Gunakan department_id untuk relasi FK.")
    department_id       = Column(String(36), ForeignKey("departments.id", ondelete="SET NULL"),
                                  nullable=True,
                                  comment="FK ke departments.id — null = belum masuk departemen")
    phone               = Column(String(20))
    avatar_url          = Column(Text)
    is_active           = Column(Boolean, nullable=False, default=True)
    last_login_at       = Column(DateTime)
    password_changed_at = Column(DateTime)
    meta                = Column(JSON)
    deleted_at          = Column(DateTime)
    created_at          = Column(DateTime, nullable=False, default=_now)
    updated_at          = Column(DateTime, onupdate=_now)

    __table_args__ = (
        UniqueConstraint("email", name="users_email_unique"),
        Index("idx_users_active",      "is_active"),
        Index("idx_users_role",        "role"),
        Index("idx_users_deleted",     "deleted_at"),
        Index("idx_users_department",  "department_id"),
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
    swap_requests_sent = relationship(
        "ShiftSwapRequest",
        foreign_keys="ShiftSwapRequest.requester_id",
        back_populates="requester",
        lazy="dynamic",
        cascade="all, delete-orphan",
    )
    swap_requests_received = relationship(
        "ShiftSwapRequest",
        foreign_keys="ShiftSwapRequest.target_id",
        back_populates="target",
        lazy="dynamic",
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
    bank_accounts = relationship(
        "BankAccount", back_populates="user", lazy="dynamic",
        foreign_keys="BankAccount.user_id",
        cascade="all, delete-orphan",
    )
    # Satu user bisa punya satu pico_account (akun platform Pico)
    pico_account = relationship(
        "PicoAccount", foreign_keys="PicoAccount.user_id",
        back_populates="user", uselist=False,
    )
    department_obj = relationship(
        "Department", back_populates="employees",
        foreign_keys="User.department_id",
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
#  NEW — Shift  (master data shift kerja per kantor)
#
#  Satu baris = satu tipe shift di satu kantor.
#  Kantor dengan 3 shift → 3 baris (management, shift_1, shift_2).
#  is_active memungkinkan nonaktifkan shift tanpa menghapus data historis.
# =============================================================================

class Shift(db.Model):
    """
    Master data shift kerja per kantor.

    Tujuh shift yang diimplementasikan:
      shift_3     → Inventaris 1  06:00 – 14:00  cutoff 06:30  #0891b2
      shift_1     → Produksi 1    07:00 – 15:00  cutoff 07:30  #16a34a
      management  → Kantor        08:30 – 17:30  cutoff 09:00  #2563eb
      shift_4     → Inventaris 2  11:00 – 19:00  cutoff 11:30  #d97706
      shift_2     → Produksi 2    16:00 – 00:00  cutoff 16:30  #9333ea  (crosses_midnight)
      shift_5     → Inventaris 3  17:00 – 01:00  cutoff 17:30  #db2777  (crosses_midnight)
      shift_6     → Security      23:00 – 08:00  cutoff 23:30  #0f172a  (crosses_midnight)

    crosses_midnight = True  → shift_2, shift_5, shift_6 (selesai dini hari).
    Untuk shift yang melewati tengah malam, shift_date selalu tanggal MULAI shift.
    """
    __tablename__ = "shifts"

    id                     = Column(String(36), primary_key=True, default=_uuid)
    office_id              = Column(String(36), ForeignKey("offices.id", ondelete="RESTRICT"),
                                    nullable=False,
                                    comment="FK ke offices.id — shift milik kantor ini")
    name                   = Column(String(80), nullable=False,
                                    comment="Nama display, e.g. Shift 1 — Produksi")
    shift_type             = Column(
                                Enum(*SHIFT_TYPES, name="shift_type_enum"),
                                nullable=False,
                                comment="Tipe shift: management=kantor, shift_1=pagi, shift_2=sore-malam"
                             )
    work_start             = Column(Time, nullable=False,
                                    comment="Jam mulai kerja, e.g. 07:00:00")
    work_end               = Column(Time, nullable=False,
                                    comment="Jam selesai kerja, e.g. 15:00:00")
    cutoff_time            = Column(Time, nullable=False,
                                    comment="Batas check-in; lewat ini → otomatis ABSENT oleh scheduler")
    late_tolerance_minutes = Column(Integer, nullable=False, default=15,
                                    comment="Menit toleransi keterlambatan setelah work_start")
    crosses_midnight       = Column(Boolean, nullable=False, default=False,
                                    comment="True jika shift melewati tengah malam (Produksi 2, Inventaris 3, Security)")
    checkin_open_before_minutes = Column(Integer, nullable=False, default=120,
                                    comment="Berapa menit sebelum work_start karyawan sudah bisa check-in")
    checkout_grace_minutes      = Column(Integer, nullable=False, default=120,
                                    comment="Berapa menit toleransi check-out setelah work_end")
    is_active              = Column(Boolean, nullable=False, default=True,
                                    comment="Soft-disable; False = nonaktif tanpa hapus data historis")
    color_hex              = Column(String(7),
                                    comment="Warna UI opsional, e.g. #1B4F72")
    meta                   = Column(JSON,
                                    comment="Extensible — data tambahan future-proof")
    created_at             = Column(DateTime, nullable=False, default=_now)
    updated_at             = Column(DateTime, onupdate=_now)

    __table_args__ = (
        Index("idx_shift_office_type", "office_id", "shift_type"),
        Index("idx_shift_active",      "is_active"),
        Index("idx_shift_type",        "shift_type"),
    )

    office           = relationship("Office",       back_populates="shifts")
    work_schedules   = relationship("WorkSchedule", back_populates="shift", lazy="dynamic")
    attendance_logs  = relationship("AttendanceLog", back_populates="shift", lazy="dynamic")

    # ------------------------------------------------------------------
    # Computed properties
    # ------------------------------------------------------------------

    @property
    def type_label(self) -> str:
        return {
            "management": "Kantor",
            "shift_1":    "Produksi 1",
            "shift_2":    "Produksi 2",
            "shift_3":    "Inventaris 1",
            "shift_4":    "Inventaris 2",
            "shift_5":    "Inventaris 3",
            "shift_6":    "Security",
        }.get(self.shift_type, self.shift_type)

    @property
    def time_range_label(self) -> str:
        """e.g. '07:00 – 15:00'"""
        fmt = lambda t: t.strftime("%H:%M") if t else "—"  # noqa: E731
        return f"{fmt(self.work_start)} – {fmt(self.work_end)}"

    @property
    def cutoff_label(self) -> str:
        return self.cutoff_time.strftime("%H:%M") if self.cutoff_time else "—"

    def is_checkin_allowed(self, now: datetime) -> bool:
        """
        True jika jam sekarang berada dalam window check-in shift ini:
          work_start - checkin_open_before_minutes  ≤  now  <  cutoff_time

        Batas bawah (open_from) = work_start dikurangi checkin_open_before_minutes
        (default 120 menit / 2 jam), sehingga karyawan tidak bisa check-in terlalu
        jauh sebelum shift dimulai (misal Shift 2 jam 16:00 tidak bisa check-in jam 09:00).

        Untuk shift normal (crosses_midnight=False): perbandingan langsung.
        Untuk shift malam (crosses_midnight=True): logika sama karena
          cutoff selalu di hari yang sama dengan work_start.
        """
        from datetime import timedelta
        now_time = now.time().replace(second=0, microsecond=0)
        cutoff   = self.cutoff_time.replace(second=0, microsecond=0)

        # Hitung open_from = work_start - checkin_open_before_minutes
        open_before = self.checkin_open_before_minutes or 120
        open_dt     = (
            datetime.combine(now.date(), self.work_start)
            - timedelta(minutes=open_before)
        )
        open_from = open_dt.time()

        return open_from <= now_time < cutoff

    def is_checkout_allowed(self, now: datetime) -> bool:
        """
        True jika sekarang berada dalam window check-out shift ini.

        Untuk shift normal (crosses_midnight=False):
            work_start ≤ now ≤ work_end + checkout_grace_minutes

        Untuk shift malam (crosses_midnight=True):
            Window check-out = work_start s.d. work_end-hari-berikutnya + grace.
            Kita bandingkan sebagai datetime penuh (bukan time) agar wrap tengah
            malam ditangani dengan benar.
            Contoh Shift 2 (16:00–00:00, grace 120 mnt):
                window_open  = 16:00 hari-shift
                window_close = 02:00 hari-shift+1
            Contoh Shift 5 (17:00–01:00, grace 120 mnt):
                window_open  = 17:00 hari-shift
                window_close = 03:00 hari-shift+1
        """
        from datetime import timedelta as _td

        grace = self.checkout_grace_minutes or 120

        if not self.crosses_midnight:
            # Shift normal: semua dalam satu hari kalender
            now_time   = now.time().replace(second=0, microsecond=0)
            start      = self.work_start.replace(second=0, microsecond=0)
            close_time = (
                datetime.combine(now.date(), self.work_end)
                + _td(minutes=grace)
            ).time()
            return start <= now_time <= close_time

        # Shift malam: bandingkan sebagai datetime penuh
        # Tentukan "shift_date" = tanggal saat shift dimulai
        if now.time() < self.work_start:
            # Dini hari — kita masih dalam shift yang dimulai kemarin
            shift_start_dt = datetime.combine(now.date() - _td(days=1), self.work_start)
        else:
            shift_start_dt = datetime.combine(now.date(), self.work_start)

        # work_end ada di hari berikutnya dari shift_start_dt
        shift_end_dt   = datetime.combine(
            shift_start_dt.date() + _td(days=1), self.work_end
        )
        window_close_dt = shift_end_dt + _td(minutes=grace)

        now_naive = now.replace(tzinfo=None)
        return shift_start_dt <= now_naive <= window_close_dt

    @property
    def checkin_window_label(self) -> str:
        """Label window buka–tutup check-in, e.g. '06:20 – 08:30'"""
        from datetime import timedelta
        open_before = self.checkin_open_before_minutes or 120
        open_dt  = datetime.combine(datetime.today(), self.work_start) - timedelta(minutes=open_before)
        fmt      = lambda t: t.strftime("%H:%M")  # noqa: E731
        return f"{fmt(open_dt.time())} – {fmt(self.cutoff_time)}"

    @property
    def checkout_window_label(self) -> str:
        """Label window buka–tutup check-out, e.g. '08:30 – 17:00' atau '17:00 – +03:00'"""
        from datetime import timedelta
        grace    = self.checkout_grace_minutes or 120
        close_dt = datetime.combine(datetime.today(), self.work_end) + timedelta(minutes=grace)
        fmt      = lambda t: t.strftime("%H:%M")  # noqa: E731
        # Jika shift lewat tengah malam, tambahkan prefix '+' agar operator tahu
        # bahwa jam selesai berada di hari berikutnya
        close_str = (f"+{fmt(close_dt.time())}" if self.crosses_midnight
                     else fmt(close_dt.time()))
        return f"{fmt(self.work_start)} – {close_str}"

    def is_late(self, check_in_at: datetime) -> bool:
        """True jika check-in melewati work_start + late_tolerance_minutes.

        [BUG-LATE-TIER FIX] Delegasi ke late_minutes_for() agar konsisten:
        is_late True  ↔  late_minutes_for > 0.
        Sebelumnya pakai second-precision comparison sementara late_minutes_for
        pakai integer-minute truncation — menyebabkan is_late=True tapi
        late_minutes=0 pada window 1–59 detik di awal tiap tier.
        """
        return self.late_minutes_for(check_in_at) > 0

    def late_minutes_for(self, check_in_at: datetime) -> int:
        """Hitung menit keterlambatan (0 jika tidak terlambat)."""
        scheduled = datetime.combine(check_in_at.date(), self.work_start)
        delta = check_in_at.replace(tzinfo=None) - scheduled
        minutes = int(delta.total_seconds() / 60)
        return max(0, minutes - self.late_tolerance_minutes)

    def __repr__(self) -> str:
        return f"<Shift {self.shift_type} office={self.office_id}>"


class ShiftSwapRequest(db.Model):
    """
    Pengajuan tukar shift antar karyawan.
 
    Alur:
      1. A buat pengajuan → status = 'pending', notif dikirim ke B
      2. B terima          → status = 'accepted'
                             Dua WorkSchedule override dibuat (1 untuk A, 1 untuk B)
                             Notif dikirim ke A + manajer
      3. B tolak           → status = 'rejected', notif ke A
      4. A batalkan        → status = 'cancelled' (hanya dari status pending)
 
    Mekanisme WorkSchedule override:
      Saat accepted, sistem membuat WorkSchedule baru:
        • Untuk A: effective_from = effective_until = swap_date,    shift_id = target_shift_id
        • Untuk B: effective_from = effective_until = target_date,  shift_id = requester_shift_id
      get_user_shift() sudah order by effective_from DESC → override ini otomatis menang.
    """
    __tablename__ = "shift_swap_requests"
 
    id = Column(String(36), primary_key=True, default=_uuid)
 
    # ── Pihak A (pengaju) ────────────────────────────────────────────────────
    requester_id       = Column(
        String(36), ForeignKey("users.id",  ondelete="CASCADE"), nullable=False
    )
    requester_shift_id = Column(
        String(36), ForeignKey("shifts.id", ondelete="SET NULL"), nullable=True,
        comment="Shift A pada swap_date saat pengajuan dibuat"
    )
    swap_date          = Column(Date, nullable=False,
                                comment="Tanggal yang ingin ditukar dari sisi A")
 
    # ── Pihak B (target) ─────────────────────────────────────────────────────
    target_id          = Column(
        String(36), ForeignKey("users.id",  ondelete="CASCADE"), nullable=False
    )
    target_shift_id    = Column(
        String(36), ForeignKey("shifts.id", ondelete="SET NULL"), nullable=True,
        comment="Shift B pada target_date saat pengajuan dibuat"
    )
    target_date        = Column(Date, nullable=False,
                                comment="Tanggal yang ingin ditukar dari sisi B (bisa sama dengan swap_date)")
    duration_days      = Column(Integer, nullable=False, default=1,
                                comment="Durasi tukar shift dalam hari kerja (1–7), dipilih oleh karyawan")

    # ── Status & catatan ────────────────────────────────────────────────────
    status = Column(
        Enum(*SWAP_STATUSES, name="swap_status_enum"),
        nullable=False, default="pending",
    )
    requester_note = Column(Text)
    target_note    = Column(Text)
 
    # ── Referensi override WorkSchedule (untuk audit/rollback) ──────────────
    req_override_ws_id = Column(
        String(36), ForeignKey("work_schedules.id", ondelete="SET NULL"), nullable=True,
        comment="WorkSchedule override yang dibuat untuk A saat accepted"
    )
    tgt_override_ws_id = Column(
        String(36), ForeignKey("work_schedules.id", ondelete="SET NULL"), nullable=True,
        comment="WorkSchedule override yang dibuat untuk B saat accepted"
    )
 
    # ── Timestamps ───────────────────────────────────────────────────────────
    created_at  = Column(DateTime, nullable=False, default=_now)
    resolved_at = Column(DateTime)
    updated_at  = Column(DateTime, onupdate=_now)
 
    __table_args__ = (
        Index("idx_swap_requester", "requester_id", "status"),
        Index("idx_swap_target",    "target_id",    "status"),
        Index("idx_swap_date",      "swap_date"),
        Index("idx_swap_status",    "status"),
    )
 
    # ── Relationships ────────────────────────────────────────────────────────
    requester        = relationship("User",         foreign_keys=[requester_id],
                                    back_populates="swap_requests_sent")
    target           = relationship("User",         foreign_keys=[target_id],
                                    back_populates="swap_requests_received")
    requester_shift  = relationship("Shift",        foreign_keys=[requester_shift_id])
    target_shift     = relationship("Shift",        foreign_keys=[target_shift_id])
    req_override_ws  = relationship("WorkSchedule", foreign_keys=[req_override_ws_id])
    tgt_override_ws  = relationship("WorkSchedule", foreign_keys=[tgt_override_ws_id])
 
    # ── Computed properties ──────────────────────────────────────────────────
 
    @property
    def swap_end_date(self) -> "date | None":
        """
        Tanggal terakhir efektif pertukaran = swap_date + (duration_days − 1) hari kerja.
        Dihitung secara on-the-fly; tidak disimpan ke DB agar tidak perlu sinkronisasi.
        Contoh: swap_date = Senin 5 Mei, duration_days = 3 → swap_end_date = Rabu 7 Mei.
        Jika duration_days = 1, kembalikan swap_date itu sendiri.
        """
        if not self.swap_date:
            return None
        n = self.duration_days or 1
        if n <= 1:
            return self.swap_date
        from datetime import timedelta as _td
        d, added = self.swap_date, 0
        while added < (n - 1):
            d = d + _td(days=1)
            if d.weekday() < 5:       # 0 = Senin … 4 = Jumat
                added += 1
        return d

    @property
    def status_label(self) -> str:
        return {
            "pending":   "Menunggu",
            "accepted":  "Disetujui",
            "rejected":  "Ditolak",
            "cancelled": "Dibatalkan",
            "expired":   "Kedaluwarsa",
        }.get(self.status, self.status)
 
    @property
    def is_pending(self) -> bool:
        return self.status == "pending"
 
    @property
    def is_resolved(self) -> bool:
        return self.status in ("accepted", "rejected", "cancelled", "expired")
 
    def __repr__(self) -> str:
        return (
            f"<ShiftSwapRequest {self.requester_id[:8]}→{self.target_id[:8]} "
            f"{self.swap_date}↔{self.target_date} [{self.status}]>"
        )


# =============================================================================
#  4. WorkSchedule  (updated: tambah shift_id)
# =============================================================================

class WorkSchedule(db.Model):
    __tablename__ = "work_schedules"

    id              = Column(String(36), primary_key=True, default=_uuid)
    user_id         = Column(String(36), ForeignKey("users.id",   ondelete="CASCADE"), nullable=False)
    office_id       = Column(String(36), ForeignKey("offices.id", ondelete="CASCADE"), nullable=False)
    # NEW: FK ke shifts — NULL berarti belum di-assign shift (fallback ke management)
    shift_id        = Column(String(36), ForeignKey("shifts.id",  ondelete="SET NULL"), nullable=True,
                             comment="FK ke shifts.id — shift yang berlaku; NULL = fallback management")
    work_days       = Column(JSON, nullable=False)
    day_off_day     = Column(JSON, nullable=False)
    effective_from  = Column(Date, nullable=False)
    effective_until = Column(Date)
    note            = Column(Text)
    created_by      = Column(String(36), ForeignKey("users.id"), nullable=True)
    created_at      = Column(DateTime, nullable=False, default=_now)

    __table_args__ = (
        Index("idx_schedule_user_active", "user_id", "effective_until"),
        Index("idx_schedule_shift",       "shift_id", "effective_until"),  # NEW
    )

    user            = relationship("User",   back_populates="work_schedules", foreign_keys=[user_id])
    office          = relationship("Office", back_populates="work_schedules")
    shift           = relationship("Shift",  back_populates="work_schedules")               # NEW
    created_by_user = relationship("User",   foreign_keys=[created_by])

    def __repr__(self) -> str:
        return f"<WorkSchedule user={self.user_id} from={self.effective_from}>"


# =============================================================================
#  5. LeaveRequest  (pengajuan izin karyawan)
# =============================================================================

class LeaveRequest(db.Model):
    """
    Pengajuan izin / sakit / cuti karyawan.
    Satu baris = satu pengajuan (bisa multi-hari).
    """
    __tablename__ = "leave_requests"

    id           = Column(String(36), primary_key=True, default=_uuid)
    user_id      = Column(String(36), ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    leave_type   = Column(
                    Enum(*LEAVE_TYPES, name="leave_type_enum"),
                    nullable=False,
                    comment="day_off=cuti, extra_off=izin, sick=sakit"
                  )
    start_date   = Column(Date, nullable=False)
    end_date     = Column(Date, nullable=False)
    total_days   = Column(Integer, nullable=False, default=1)
    reason       = Column(Text)
    status       = Column(
                    Enum(*LEAVE_STATUSES, name="leave_status_enum"),
                    nullable=False, default="pending"
                  )
    reviewed_by  = Column(String(36), ForeignKey("users.id"), nullable=True)
    reviewed_at  = Column(DateTime)
    manager_note = Column(Text)
    created_at   = Column(DateTime, nullable=False, default=_now)
    updated_at   = Column(DateTime, onupdate=_now)

    __table_args__ = (
        Index("idx_leave_user_status",  "user_id", "status"),
        Index("idx_leave_start_date",   "start_date"),
        Index("idx_leave_status",       "status"),
    )

    user         = relationship("User", back_populates="leave_requests",  foreign_keys=[user_id])
    reviewer     = relationship("User", foreign_keys=[reviewed_by])
    attendance_logs = relationship("AttendanceLog", back_populates="leave_request", lazy="dynamic")

    @property
    def leave_type_label(self) -> str:
        return {
            "day_off":   "Cuti",
            "extra_off": "Izin",
            "sick":      "Sakit",
        }.get(self.leave_type, self.leave_type)

    @property
    def status_label(self) -> str:
        return {
            "pending":   "Menunggu",
            "approved":  "Disetujui",
            "rejected":  "Ditolak",
            "cancelled": "Dibatalkan",
        }.get(self.status, self.status)

    def __repr__(self) -> str:
        return f"<LeaveRequest user={self.user_id} {self.start_date}→{self.end_date} [{self.status}]>"


# =============================================================================
#  6. CompanyDayOff  (hari libur perusahaan)
# =============================================================================

DAYOFF_TYPES = ("nasional", "bersama", "mingguan", "perusahaan")

class CompanyDayOff(db.Model):
    __tablename__ = "company_day_offs"

    id           = Column(String(36), primary_key=True, default=_uuid)
    office_id    = Column(String(36), ForeignKey("offices.id"), nullable=True)
    date         = Column(Date, nullable=False)
    name         = Column(String(150), nullable=False)
    applies_to   = Column(String(20), nullable=False, default="all")
    dayoff_type  = Column(String(20), nullable=False, default="perusahaan")  # NEW
    declared_by  = Column(String(36), ForeignKey("users.id"), nullable=False)
    note         = Column(Text)
    created_at   = Column(DateTime, nullable=False, default=_now)

    __table_args__ = (
        CheckConstraint("applies_to  IN ('all','office')",
                        name="ck_company_day_off_applies_to"),
        CheckConstraint("dayoff_type IN ('nasional','bersama','mingguan','perusahaan')",
                        name="ck_company_day_off_type"),
        Index("idx_company_dayoff_date", "date"),
    )

    office   = relationship("Office", back_populates="company_day_offs")
    declarer = relationship("User",   foreign_keys=[declared_by])

    def __repr__(self) -> str:
        return f"<CompanyDayOff {self.date} '{self.name}' [{self.dayoff_type}]>"

# =============================================================================
#  7. AttendanceLog  (updated: tambah shift_id + shift_date, update UNIQUE)
# =============================================================================

class AttendanceLog(db.Model):
    __tablename__ = "attendance_logs"

    id                  = Column(String(36), primary_key=True, default=_uuid)
    user_id             = Column(String(36), ForeignKey("users.id"),   nullable=False)
    office_id           = Column(String(36), ForeignKey("offices.id"), nullable=False)
    # NEW: FK ke shifts — NULL = log era pra-implementasi shift
    shift_id            = Column(String(36), ForeignKey("shifts.id",  ondelete="SET NULL"), nullable=True,
                                 comment="FK ke shifts.id — NULL berarti log pra-sistem shift")
    work_date           = Column(Date, nullable=False,
                                 comment="Tanggal kerja (backward-compatible, tidak dihapus)")
    # NEW: tanggal shift aktual (untuk shift malam = tanggal shift mulai, bukan selesai)
    shift_date          = Column(Date, nullable=True,
                                 comment="Tanggal shift — selalu tanggal shift MULAI (penting untuk shift malam)")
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
    meta                = Column(JSON)
    created_at          = Column(DateTime, nullable=False, default=_now)
    updated_at          = Column(DateTime, onupdate=_now)

    __table_args__ = (
        # NEW UNIQUE: (user_id, shift_id, shift_date) — mendukung 1 user di 2 shift berbeda di hari sama
        # Menggantikan attendance_unique_per_day (user_id, work_date, office_id) — lihat migration Fase 2D
        UniqueConstraint("user_id", "shift_id", "shift_date", name="attendance_unique_per_shift"),
        Index("idx_attendance_user_date",   "user_id",   "work_date"),
        Index("idx_attendance_office_date", "office_id", "work_date"),
        Index("idx_attendance_work_date",   "work_date"),
        Index("idx_attendance_status",      "status"),
        Index("idx_attendance_flagged",     "is_flagged"),
        Index("idx_attendance_shift_date",  "shift_id",  "shift_date"),  # NEW
    )

    user            = relationship("User",           back_populates="attendance_logs", foreign_keys=[user_id])
    office          = relationship("Office",         back_populates="attendance_logs")
    shift           = relationship("Shift",          back_populates="attendance_logs")             # NEW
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

    @property
    def effective_date(self) -> date:
        """Tanggal efektif log — shift_date jika ada, fallback ke work_date."""
        return self.shift_date or self.work_date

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
    old_data   = Column(JSON)
    new_data   = Column(JSON)
    ip_address = Column(String(45))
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
#  11. Pico  — DEVICE / HARDWARE ONLY
# =============================================================================

class Pico(db.Model):
    """
    Hardware headset Pico 4 milik perusahaan.
    Tidak menyimpan data akun / karyawan — gunakan PicoAccount untuk itu.
    """
    __tablename__ = "picos"

    id               = Column(String(36),  primary_key=True, default=_uuid)
    pico_number      = Column(String(20),  unique=True, nullable=True)
    serial_number    = Column(String(100), unique=True, nullable=True)
    model            = Column(String(100))
    firmware_version = Column(String(50))
    purchase_date    = Column(Date)
    warranty_until   = Column(Date)
    status           = Column(Enum(*PICO_STATUSES, name="pico_device_status"),
                               nullable=False, default="active")
    notes            = Column(Text)
    created_at       = Column(DateTime, nullable=False, default=_now)
    updated_at       = Column(DateTime, onupdate=_now)
    deleted_at       = Column(DateTime)

    __table_args__ = (
        Index("idx_pico_number", "pico_number"),
        Index("idx_pico_status", "status"),
    )

    pico_accounts = relationship(
        "PicoAccount", foreign_keys="PicoAccount.current_pico_id",
        back_populates="current_pico", lazy="dynamic",
    )
    equipment = relationship(
        "Equipment", foreign_keys="Equipment.paired_pico_id",
        back_populates="paired_pico", lazy="dynamic",
    )

    @property
    def current_account(self) -> "PicoAccount | None":
        return self.pico_accounts.filter_by(deleted_at=None).first()

    @property
    def tracker(self) -> "Equipment | None":
        return (
            Equipment.query
            .filter_by(paired_pico_id=self.id, category="tracker", deleted_at=None)
            .first()
        )

    @property
    def status_label(self) -> str:
        return {
            "active":      "Aktif",
            "maintenance": "Maintenance",
            "retired":     "Tidak dipakai",
            "lost":        "Hilang",
        }.get(self.status, self.status)

    def __repr__(self) -> str:
        return f"<Pico {self.pico_number}>"


# =============================================================================
#  12. PicoAccount
# =============================================================================

class PicoAccount(db.Model):
    __tablename__ = "pico_accounts"

    id               = Column(String(36), primary_key=True, default=_uuid)
    pico_username    = Column(String(100), nullable=False)
    call_name        = Column(String(100))
    user_id          = Column(String(36),
                               ForeignKey("users.id", ondelete="SET NULL"),
                               nullable=True)
    gender           = Column(Enum(*GENDER_VALUES, name="gender_enum"), nullable=True)
    height_cm        = Column(Numeric(5, 2))
    arm_length_cm    = Column(Numeric(5, 2))
    leg_length_cm    = Column(Numeric(5, 2))
    current_pico_id  = Column(String(36),
                               ForeignKey("picos.id", ondelete="SET NULL"),
                               nullable=True)
    status           = Column(Enum(*PICO_ACCOUNT_STATUSES, name="pico_account_status"),
                               nullable=False, default="active")
    notes            = Column(Text)
    created_at       = Column(DateTime, nullable=False, default=_now)
    updated_at       = Column(DateTime, onupdate=_now)
    deleted_at       = Column(DateTime)

    __table_args__ = (
        UniqueConstraint("pico_username", name="uq_pico_username"),
        Index("idx_pa_user",         "user_id"),
        Index("idx_pa_current_pico", "current_pico_id"),
        Index("idx_pa_status",       "status"),
    )

    user         = relationship("User",  foreign_keys=[user_id], back_populates="pico_account")
    current_pico = relationship("Pico",  foreign_keys=[current_pico_id], back_populates="pico_accounts")
    performances = relationship("ProductionPerformance", back_populates="pico_account", lazy="dynamic")
    assignments  = relationship(
        "EquipmentAssignment", foreign_keys="EquipmentAssignment.pico_account_id",
        back_populates="pico_account", lazy="dynamic",
    )

    @property
    def status_label(self) -> str:
        return {
            "active":   "Aktif",
            "inactive": "Tidak aktif",
            "resigned": "Resign",
        }.get(self.status, self.status)

    @property
    def gender_label(self) -> str:
        return {
            "male":   "Laki-laki",
            "female": "Perempuan",
            "other":  "Lainnya",
        }.get(self.gender or "", "—")

    def __repr__(self) -> str:
        return f"<PicoAccount {self.pico_username}>"


# =============================================================================
#  13. Equipment
# =============================================================================

class Equipment(db.Model):
    __tablename__ = "equipment"

    id               = Column(String(36),  primary_key=True, default=_uuid)
    code             = Column(String(50),  nullable=False)
    name             = Column(String(150), nullable=False)
    category         = Column(Enum(*EQUIPMENT_CATEGORIES, name="equipment_category"),
                               nullable=False, default="other")
    brand            = Column(String(100))
    model            = Column(String(100))
    serial_number    = Column(String(100), unique=True, nullable=True)
    purchase_date    = Column(Date)
    warranty_until   = Column(Date)
    paired_pico_id   = Column(String(36),
                               ForeignKey("picos.id", ondelete="SET NULL"),
                               nullable=True)
    held_by_user_id  = Column(String(36),
                               ForeignKey("users.id", ondelete="SET NULL"),
                               nullable=True)
    status           = Column(Enum(*EQUIPMENT_STATUSES, name="equipment_status"),
                               nullable=False, default="available")
    notes            = Column(Text)
    meta             = Column(JSON)
    created_at       = Column(DateTime, nullable=False, default=_now)
    updated_at       = Column(DateTime, onupdate=_now)
    deleted_at       = Column(DateTime)

    __table_args__ = (
        UniqueConstraint("code", name="uq_equipment_code"),
        Index("idx_equip_category",    "category"),
        Index("idx_equip_status",      "status"),
        Index("idx_equip_paired_pico", "paired_pico_id"),
        Index("idx_equip_held_by",     "held_by_user_id"),
    )

    paired_pico = relationship("Pico",  foreign_keys=[paired_pico_id], back_populates="equipment")
    holder      = relationship("User",  foreign_keys=[held_by_user_id])
    assignments = relationship(
        "EquipmentAssignment", foreign_keys="EquipmentAssignment.equipment_id",
        back_populates="equipment", lazy="dynamic",
    )

    @property
    def category_label(self) -> str:
        return {
            "tracker":  "Tracker",
            "camera":   "Kamera",
            "cable":    "Kabel",
            "charger":  "Charger",
            "mount":    "Mount",
            "storage":  "Penyimpanan",
            "other":    "Lainnya",
        }.get(self.category, self.category)

    @property
    def status_label(self) -> str:
        return {
            "available":   "Tersedia",
            "in_use":      "Digunakan",
            "maintenance": "Maintenance",
            "retired":     "Tidak dipakai",
            "lost":        "Hilang",
        }.get(self.status, self.status)

    def __repr__(self) -> str:
        return f"<Equipment {self.code} '{self.name}' [{self.status}]>"


# =============================================================================
#  14. EquipmentAssignment
# =============================================================================

class EquipmentAssignment(db.Model):
    __tablename__ = "equipment_assignments"

    id              = Column(String(36), primary_key=True, default=_uuid)
    pico_account_id = Column(String(36),
                              ForeignKey("pico_accounts.id", ondelete="SET NULL"),
                              nullable=True)
    user_id         = Column(String(36),
                              ForeignKey("users.id", ondelete="SET NULL"),
                              nullable=True)
    pico_id         = Column(String(36),
                              ForeignKey("picos.id", ondelete="SET NULL"),
                              nullable=True)
    equipment_id    = Column(String(36),
                              ForeignKey("equipment.id", ondelete="SET NULL"),
                              nullable=True)
    assigned_at     = Column(DateTime, nullable=False, default=_now)
    returned_at     = Column(DateTime, nullable=True)
    assigned_by     = Column(String(36),
                              ForeignKey("users.id", ondelete="SET NULL"),
                              nullable=True)
    notes           = Column(Text)
    created_at      = Column(DateTime, nullable=False, default=_now)

    __table_args__ = (
        Index("idx_ea_pico_account", "pico_account_id"),
        Index("idx_ea_user",         "user_id"),
        Index("idx_ea_pico",         "pico_id"),
        Index("idx_ea_equipment",    "equipment_id"),
        Index("idx_ea_active",       "returned_at"),
    )

    pico_account = relationship("PicoAccount", foreign_keys=[pico_account_id],
                                 back_populates="assignments")
    user         = relationship("User",        foreign_keys=[user_id])
    pico         = relationship("Pico",        foreign_keys=[pico_id])
    equipment    = relationship("Equipment",   foreign_keys=[equipment_id],
                                 back_populates="assignments")
    assigner     = relationship("User",        foreign_keys=[assigned_by])

    @property
    def is_active(self) -> bool:
        return self.returned_at is None

    def __repr__(self) -> str:
        return f"<EquipmentAssignment pico_acc={self.pico_account_id} active={self.is_active}>"


# =============================================================================
#  15. BankAccount
# =============================================================================

class BankAccount(db.Model):
    __tablename__ = "bank_accounts"

    id             = Column(String(36),  primary_key=True, default=_uuid)
    user_id        = Column(String(36),  ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    account_type   = Column(Enum(*ACCOUNT_TYPES, name="account_type"),
                             nullable=False, default="bank")
    bank_name      = Column(String(100))
    bank_branch    = Column(String(100))
    account_number = Column(String(50),  nullable=False)
    account_name   = Column(String(150), nullable=False)
    is_primary     = Column(Boolean, nullable=False, default=False)
    is_verified    = Column(Boolean, nullable=False, default=False)
    verified_by    = Column(String(36), ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    verified_at    = Column(DateTime)
    rejection_note = Column(Text, nullable=True,
                             comment="Catatan penolakan dari manajer. NULL = belum/sudah diterima.")
    notes          = Column(Text)
    created_at     = Column(DateTime, nullable=False, default=_now)
    updated_at     = Column(DateTime, onupdate=_now)
    deleted_at     = Column(DateTime)

    __table_args__ = (
        Index("idx_bank_user",    "user_id"),
        Index("idx_bank_primary", "user_id", "is_primary"),
    )

    user     = relationship("User", back_populates="bank_accounts", foreign_keys=[user_id])
    verifier = relationship("User", foreign_keys=[verified_by])

    @property
    def type_label(self) -> str:
        return {
            "bank":          "Bank",
            "gopay":         "GoPay",
            "ovo":           "OVO",
            "dana":          "DANA",
            "shopepay":      "ShopeePay",
            "bsi_mobile":    "BSI Mobile",
            "other_ewallet": "E-Wallet lainnya",
        }.get(self.account_type, self.account_type)

    @property
    def is_ewallet(self) -> bool:
        return self.account_type in ("gopay", "ovo", "dana", "shopepay", "bsi_mobile", "other_ewallet")

    @property
    def masked_number(self) -> str:
        n = self.account_number
        return ("*" * (len(n) - 4) + n[-4:]) if len(n) > 4 else n

    @property
    def verification_status(self) -> str:
        """
        Status verifikasi sesuai state machine:
          verified          -> is_verified=T
          rejected          -> is_verified=F, rejection_note ada
          needs_reverify    -> is_verified=F, verified_at ada, rejection_note NULL
          pending           -> is_verified=F, verified_at NULL, rejection_note NULL
        """
        if self.is_verified:
            return "verified"
        if self.rejection_note:
            return "rejected"
        if self.verified_at:
            return "needs_reverify"
        return "pending"

    @property
    def verification_status_label(self) -> str:
        return {
            "verified":       "Terverifikasi",
            "rejected":       "Ditolak",
            "needs_reverify": "Perlu Reverifikasi",
            "pending":        "Belum Diverifikasi",
        }.get(self.verification_status, self.verification_status)

    def __repr__(self) -> str:
        return f"<BankAccount user={self.user_id} {self.account_type} primary={self.is_primary}>"


# =============================================================================
#  16. ProductionProject
# =============================================================================

class ProductionProject(db.Model):
    __tablename__ = "production_projects"

    id            = Column(String(36),  primary_key=True, default=_uuid)
    project_code  = Column(String(100), nullable=False)
    project_name  = Column(String(200))
    client_name   = Column(String(150))
    team          = Column(String(100))
    platform_id   = Column(String(50))
    start_date    = Column(Date)
    end_date      = Column(Date)
    status        = Column(Enum(*PROJECT_STATUSES, name="project_status"),
                            nullable=False, default="active")
    target_videos = Column(Integer)
    description   = Column(Text)
    meta          = Column(JSON)
    created_at    = Column(DateTime, nullable=False, default=_now)
    updated_at    = Column(DateTime, onupdate=_now)

    __table_args__ = (
        UniqueConstraint("project_code", name="uq_project_code"),
        Index("idx_project_status", "status"),
    )

    performances = relationship("ProductionPerformance", back_populates="project", lazy="dynamic")

    @property
    def total_videos(self) -> int:
        return self.performances.count()

    @property
    def passed_count(self) -> int:
        return self.performances.filter_by(inspect_result="INSPECT_PASSED").count()

    @property
    def failed_count(self) -> int:
        return self.performances.filter_by(inspect_result="INSPECT_FAILED").count()

    @property
    def pass_rate(self) -> float:
        total = self.total_videos
        return round(self.passed_count / total * 100, 1) if total else 0.0

    @property
    def status_label(self) -> str:
        return {
            "active":    "Aktif",
            "completed": "Selesai",
            "on_hold":   "Ditunda",
            "cancelled": "Dibatalkan",
        }.get(self.status, self.status)

    def __repr__(self) -> str:
        return f"<ProductionProject {self.project_code}>"


# =============================================================================
#  17. ProductionPerformance
# =============================================================================

class ProductionPerformance(db.Model):
    __tablename__ = "production_performances"

    id                        = Column(String(36), primary_key=True, default=_uuid)
    project_code              = Column(String(100), ForeignKey(
                                    "production_projects.project_code", onupdate="CASCADE"
                                ), nullable=False)
    pico_username             = Column(String(100), nullable=False)
    pico_account_id           = Column(String(36),
                                    ForeignKey("pico_accounts.id", ondelete="SET NULL"),
                                    nullable=True)
    user_id                   = Column(String(36),
                                    ForeignKey("users.id", ondelete="SET NULL"),
                                    nullable=True)
    data_name                 = Column(String(200), nullable=False)
    team                      = Column(String(100))
    task_name                 = Column(String(200))
    platform_task_id          = Column(Integer)
    start_produce_time        = Column(DateTime)
    inspect_time              = Column(DateTime)
    fps                       = Column(Numeric(6, 2))
    video_duration            = Column(Numeric(10, 2))
    inspect_result            = Column(Enum(*INSPECT_RESULTS, name="inspect_result"))
    inspect_error_type_en     = Column(String(200))
    inspect_error_type_cn     = Column(String(200))
    inspect_issue_description = Column(Text)
    import_batch              = Column(String(200))
    imported_at               = Column(DateTime, nullable=False, default=_now)
    created_at                = Column(DateTime, nullable=False, default=_now)
    updated_at                = Column(DateTime, onupdate=_now)

    __table_args__ = (
        UniqueConstraint("project_code", "data_name", name="uq_perf_data"),
        Index("idx_perf_project",      "project_code"),
        Index("idx_perf_pico_uname",   "pico_username"),
        Index("idx_perf_pico_account", "pico_account_id"),
        Index("idx_perf_user",         "user_id"),
        Index("idx_perf_result",       "inspect_result"),
        Index("idx_perf_date",         "start_produce_time"),
        Index("idx_perf_task",         "platform_task_id"),
    )

    project      = relationship("ProductionProject", back_populates="performances")
    pico_account = relationship("PicoAccount",       back_populates="performances")
    user         = relationship("User",              foreign_keys=[user_id])

    @property
    def result_label(self) -> str:
        return {
            "INSPECT_PASSED":  "Lulus",
            "INSPECT_FAILED":  "Gagal",
            "INSPECT_WAITING": "Menunggu",
            "INSPECT_SKIPPED": "Dilewati",
        }.get(self.inspect_result or "", self.inspect_result or "-")

    @property
    def duration_label(self) -> str:
        if not self.video_duration:
            return "-"
        secs = int(self.video_duration)
        return f"{secs // 60}m {secs % 60}s" if secs >= 60 else f"{secs}s"

    def __repr__(self) -> str:
        return (
            f"<ProductionPerformance {self.project_code} "
            f"/ {self.data_name} [{self.inspect_result}]>"
        )


# =============================================================================
#  SQLAlchemy event: emulasi trigger updated_at
# =============================================================================

def _set_updated_at(mapper, connection, target):
    target.updated_at = _now()


for _model in (Office, User, Department, LeaveRequest, AttendanceLog, Shift,
               Pico, PicoAccount, Equipment):
    event.listen(_model, "before_update", _set_updated_at)


__all__ = [
    "db",
    "Office", "User", "UserOffice", "WorkSchedule", "CompanyDayOff",
    "Department",                                                          # NEW
    "Shift",
    "LeaveRequest", "AttendanceLog", "AttendanceCorrection",
    "Notification", "AuditLog",
    # Inventaris
    "Pico", "PicoAccount", "Equipment", "EquipmentAssignment",
    "BankAccount",
    "ProductionProject", "ProductionPerformance",
    # Konstanta
    "USER_ROLES", "ATTEND_STATUSES", "LEAVE_TYPES", "LEAVE_STATUSES",
    "PICO_STATUSES", "PICO_ACCOUNT_STATUSES", "GENDER_VALUES",
    "EQUIPMENT_CATEGORIES", "EQUIPMENT_STATUSES",
    "ACCOUNT_TYPES", "PROJECT_STATUSES", "INSPECT_RESULTS",
    "SHIFT_TYPES",  # 7 tipe: management, shift_1–6 (shift_6=23:00–08:00 crosses_midnight)
    # Shift
    "ShiftSwapRequest", "SWAP_STATUSES",
]