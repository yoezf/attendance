# =============================================================================
#  routes.py — Semua route produksi aplikasi Absensi Digital
#
#  Struktur Blueprint:
#    auth_bp      →  /auth/login  /auth/logout  /auth/forgot-password
#    employee_bp  →  /employee/dashboard  /checkin  /checkout  /history  /leave
#    manager_bp   →  /manager/dashboard  /employees  /leaves  /corrections
#                    /reports  /offices
#    executive_bp →  /executive/dashboard  /report/download
#
#  Dependensi (wajib ada di requirements.txt):
#    Flask, Flask-Login, Flask-WTF, SQLAlchemy, Werkzeug, python-dateutil
#
#  UPDATE v2.0 — Multi-Shift System:
#    + Shift     → model baru, di-import dari models
#    + get_user_shift()         → resolve shift aktif per user
#    + resolve_shift_date()     → tanggal efektif shift (penting untuk shift malam)
#    + is_past_cutoff_for_user() → cek cutoff shift-aware
#    + mark_absent_at_cutoff()  → parameter shift_type, simpan shift_id + shift_date
#    + _do_checkin()            → simpan shift_id + shift_date ke AttendanceLog
#    + _build_checkin_status()  → past_cutoff dihitung per shift user
# =============================================================================

from __future__ import annotations

# Standard Library
import csv
import io
import json
import math
import re
from datetime import date, datetime, time as dtime, timedelta
from itertools import groupby
from functools import wraps
from zoneinfo import ZoneInfo

# Third Party
import pandas as pd
from flask import (
    Blueprint,
    abort,
    current_app,
    flash,
    jsonify,
    redirect,
    render_template,
    request,
    send_file,
    session,
    url_for,
)
from flask_babel import gettext as _, lazy_gettext as _l
from flask_login import (
    current_user,
    login_required,
    login_user,
    logout_user,
)
# CSRF exempt untuk endpoint GET JSON (tidak perlu CSRF karena hanya baca data)
try:
    from flask_wtf.csrf import csrf_exempt as _csrf_exempt
except ImportError:
    def _csrf_exempt(f):
        return f
from sqlalchemy import func, text
from sqlalchemy.orm import joinedload
from werkzeug.security import (
    check_password_hash,
    generate_password_hash as _gen_hash,
)
from werkzeug.utils import secure_filename

# ── Local models — import eksplisit agar semua blueprint bisa akses tanpa NameError ──
from .models import (
    db,
    User,
    Office,
    UserOffice,
    Shift,
    Department,
    WorkSchedule,
    CompanyDayOff,
    AttendanceLog,
    AttendanceCorrection,
    AuditLog,
    LeaveRequest,
    BankAccount,
    Notification,
    Pico,
    PicoAccount,
    Equipment,
    EquipmentAssignment,
    ProductionProject,
    ProductionPerformance,
    ShiftSwapRequest,
)

# Constants
ROLE_MANAGER = "manager"

VALID_STATUSES = [
    "present",
    "late",
    "absent",
    "day_off",
    "extra_off",
    "sick",
    "remote",
]

# ---------------------------------------------------------------------------
# Konstanta & zona waktu
# ---------------------------------------------------------------------------
WIB = ZoneInfo("Asia/Jakarta")

ROLE_EMPLOYEE  = "employee"
ROLE_MANAGER   = "manager"
ROLE_EXECUTIVE = "executive"

MONTHS_ID = [
    "", "Januari", "Februari", "Maret", "April", "Mei", "Juni",
    "Juli", "Agustus", "September", "Oktober", "November", "Desember",
]
DAYS_ID = ["Senin", "Selasa", "Rabu", "Kamis", "Jumat", "Sabtu", "Minggu"]


# =============================================================================
#  Helpers
# =============================================================================

def generate_password_hash(password: str) -> str:
    """Paksa pbkdf2:sha256 agar kompatibel lintas versi Werkzeug."""
    return _gen_hash(password, method="pbkdf2:sha256")


def now_wib() -> datetime:
    return datetime.now(WIB)


def today_wib() -> date:
    return now_wib().date()


def format_date_id(d: date) -> str:
    return f"{d.day} {MONTHS_ID[d.month]} {d.year}"


def greeting_now() -> str:
    hour = now_wib().hour
    if hour < 11:
        return _("Selamat pagi")
    if hour < 15:
        return _("Selamat siang")
    return _("Selamat sore")


def today_label() -> str:
    now = now_wib()
    return f"{DAYS_ID[now.weekday()]}, {now.day} {MONTHS_ID[now.month]} {now.year}"


def haversine(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    R = 6_371_000
    phi1, phi2 = math.radians(lat1), math.radians(lat2)
    dphi    = math.radians(lat2 - lat1)
    dlambda = math.radians(lng2 - lng1)
    a = math.sin(dphi / 2) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(dlambda / 2) ** 2
    return R * 2 * math.atan2(math.sqrt(a), math.sqrt(1 - a))


# ---------------------------------------------------------------------------
# Shift helpers
# ---------------------------------------------------------------------------

def get_user_shift(user: User, at: datetime | None = None) -> Shift | None:
    """
    Resolve shift aktif untuk seorang karyawan pada waktu tertentu.

    Urutan resolusi:
      1. Ambil WorkSchedule aktif user (effective_from ≤ today ≤ effective_until)
      2. Jika schedule punya shift_id → return Shift tersebut
      3. Fallback ke management HANYA jika user tidak punya riwayat schedule
         sama sekali — mencegah karyawan produksi/inventaris yang schedulenya
         expired jatuh ke shift "Kantor".

    Returns None jika kantor tidak punya shift yang dikonfigurasi.
    """
    today = (at or now_wib()).date()

    schedule = WorkSchedule.query.filter(
        WorkSchedule.user_id        == user.id,
        WorkSchedule.effective_from <= today,
        db.or_(
            WorkSchedule.effective_until == None,   # noqa: E711
            WorkSchedule.effective_until >= today,
        ),
    ).order_by(WorkSchedule.effective_from.desc()).first()

    if schedule and schedule.shift_id:
        shift = Shift.query.filter_by(id=schedule.shift_id, is_active=True).first()
        if shift:
            return shift

    # Fallback ke management HANYA untuk karyawan yang belum pernah
    # punya schedule sama sekali (karyawan baru tanpa assignment).
    # Jika karyawan punya riwayat schedule tapi semua expired → return None,
    # sehingga mereka tidak salah masuk shift "Kantor".
    has_any_schedule = WorkSchedule.query.filter_by(user_id=user.id).first()
    if has_any_schedule:
        return None   # punya riwayat tapi expired — jangan fallback ke Kantor

    # Karyawan baru tanpa riwayat schedule sama sekali → fallback management
    uo = UserOffice.query.filter_by(user_id=user.id, is_primary=True).first()
    if not uo:
        return None

    return Shift.query.filter_by(
        office_id  = uo.office_id,
        shift_type = "management",
        is_active  = True,
    ).first()


def resolve_shift_date(shift: Shift, now: datetime) -> date:
    """
    Tentukan shift_date (tanggal efektif shift) berdasarkan jam sekarang.

    Untuk shift normal (crosses_midnight=False): shift_date = hari ini.

    Untuk shift malam (crosses_midnight=True), ada TIGA zona waktu dalam sehari:
      A) [open_from .. work_start)  -> window check-in hari ini -> shift_date = hari ini
         Contoh Shift 2 (work_start=16:00, open=120 mnt): jam 14:00-15:59 -> hari ini
      B) [work_start .. 23:59]      -> shift berjalan hari ini  -> shift_date = hari ini
      C) [00:00 .. open_from)       -> dini hari, shift kemarin -> shift_date = kemarin
         Contoh Shift 2: jam 00:00-13:59 -> kemarin

    BUG LAMA: hanya pakai `now.time() < work_start -> kemarin`, yang menyebabkan
    check-in jam 15:30 (zona A) salah dianggap dini hari (zona C) -> shift_date=kemarin.
    Akibatnya: log tersimpan dengan tanggal salah, checkout dianggap sudah lewat,
    dan statistik bulan tidak sesuai.

    FIX: hitung open_from dulu, lalu tentukan zona dengan benar.
    """
    today = now.date()
    if not shift.crosses_midnight:
        return today

    # Hitung open_from = work_start - checkin_open_before_minutes
    open_before = getattr(shift, "checkin_open_before_minutes", 120) or 120
    open_dt     = datetime.combine(today, shift.work_start) - timedelta(minutes=open_before)
    open_from   = open_dt.time()

    # Zona A & B: now >= open_from -> shift hari ini
    # (mencakup window check-in sebelum work_start DAN shift yang sudah berjalan)
    if now.time() >= open_from:
        return today

    # Zona C: now < open_from -> dini hari, masih dalam shift yang dimulai kemarin
    return today - timedelta(days=1)


def is_past_cutoff(now: datetime | None = None) -> bool:
    """
    Backward-compatible: True jika jam sekarang >= 09:00 WIB.
    Untuk logika shift-aware, gunakan is_past_cutoff_for_user().
    """
    t = (now or now_wib())
    return (t.hour, t.minute) >= (9, 0)


def is_past_cutoff_for_user(user, now=None):
    """
    True HANYA jika waktu sekarang sudah melewati cutoff_time shift user.
    Tidak lagi mengembalikan True untuk kasus "terlalu awal" (sebelum window).

    Untuk shift normal (crosses_midnight=False):
        Past cutoff = now_time >= cutoff_time.

    Untuk shift malam (crosses_midnight=True, mis. shift_6: 23:00–08:00, cutoff 23:30):
        Kita cek apakah user berada dalam window check-in shift-nya.
        Window check-in = [work_start - open_before, cutoff_time].
        Jika now TIDAK berada dalam window check-in, kita cek apakah kita di
        SISI KANAN cutoff (setelah cutoff dalam hari yang sama), bukan sisi
        kiri (dini hari setelah shift lewat tengah malam).

        Contoh shift_6 (23:00–08:00, cutoff 23:30, open 120 mnt sebelum = 21:00):
          - Jam 21:00–23:30 → dalam window  → past_cutoff = False
          - Jam 23:30+      → past cutoff   → past_cutoff = True
          - Jam 00:00–08:00 (dini hari) → sudah lewat cutoff juga = True
            (karena mereka harusnya sudah check-in sebelum 23:30)
    """
    t     = now or now_wib()
    shift = get_user_shift(user, at=t)
    if shift is None:
        return is_past_cutoff(t)

    now_time = t.time().replace(second=0, microsecond=0)
    cutoff   = shift.cutoff_time.replace(second=0, microsecond=0)

    if not shift.crosses_midnight:
        return now_time >= cutoff

    # Shift crosses_midnight: setelah resolve_shift_date diperbaiki, logika ini
    # menjadi lebih sederhana. shift_date sudah benar, kita hanya perlu cek
    # apakah now sudah melewati cutoff_time pada hari yang sama dengan work_start.
    #
    # Zona waktu (Shift 2: work_start=16:00, cutoff=16:30, open=14:00):
    #   [14:00..16:30) -> dalam window atau belum cutoff  -> False
    #   [16:30..23:59] -> sudah melewati cutoff           -> True
    #   [00:00..13:59] -> dini hari, sudah past cutoff kemarin -> True
    #
    # Cara membedakan dini hari vs terlalu awal hari ini:
    #   Dini hari:    now_time < 12:00 (jam kecil setelah tengah malam)
    #   Terlalu awal: now_time >= 12:00 tapi < open_from (sore sebelum window buka)
    #   -> terlalu awal bukan past_cutoff, ditangani is_too_early_for_user

    from datetime import timedelta as _td2, time as _time2
    open_before = getattr(shift, "checkin_open_before_minutes", 120) or 120
    open_dt     = datetime.combine(t.date(), shift.work_start) - _td2(minutes=open_before)
    open_from   = open_dt.time()

    # Dalam window check-in atau belum cutoff
    if open_from <= now_time < cutoff:
        return False

    # Sudah lewat cutoff (sisi kanan)
    if now_time >= cutoff:
        return True

    # now_time < open_from: bedakan dini hari vs terlalu awal
    # Shift crosses_midnight selalu dimulai sore (>= 12:00),
    # sehingga dini hari (now < 12:00) pasti sudah past cutoff kemarin.
    if now_time < _time2(12, 0):
        return True  # Dini hari setelah shift malam

    return False  # Siang/sore sebelum window buka -> too_early, bukan past_cutoff

def is_too_early_for_user(user, now=None):
    """
    True jika waktu sekarang BELUM masuk window check-in shift user.

    Aturan:
      1. checkin_open_before_minutes = NULL → default 120 menit
      2. checkin_open_before_minutes = 0   → tidak ada batas awal (always False)
      3. Nilai positif                     → hitung open_from = work_start - open_before

    Untuk shift crosses_midnight (misal Shift 2: work_start=16:00, open_before=120):
      - open_from = 14:00
      - Zona A [14:00..16:00) → dalam window → False
      - Zona B [16:00..23:59] → shift berjalan → False
      - Zona C [00:00..13:59] → dini hari (shift kemarin) → False (bukan "terlalu awal")
      - Siang [12:00..13:59]  → sebelum window hari ini → True (terlalu awal)

    TIDAK menggunakan circular import — fungsi sudah ada di module yang sama.
    """
    t     = now or now_wib()
    shift = get_user_shift(user, at=t)
    if shift is None:
        return False

    raw_open_before = getattr(shift, 'checkin_open_before_minutes', None)
    if raw_open_before is None:
        open_before = 120
    elif raw_open_before == 0:
        return False
    else:
        open_before = int(raw_open_before)

    now_time = t.time().replace(second=0, microsecond=0)

    # Untuk shift crosses_midnight: dini hari (zona C) bukan "terlalu awal"
    # melainkan masih dalam shift malam kemarin. is_past_cutoff_for_user
    # yang akan menangani skenario ini.
    if shift.crosses_midnight and now_time < dtime(12, 0):
        return False

    open_dt   = datetime.combine(t.date(), shift.work_start) - timedelta(minutes=open_before)
    open_from = open_dt.time()

    return now_time < open_from


# =============================================================================
#  Decorators
# =============================================================================

def role_required(*roles: str):
    def decorator(f):
        @wraps(f)
        def wrapped(*args, **kwargs):
            if current_user.role not in roles:
                abort(403)
            return f(*args, **kwargs)
        return wrapped
    return decorator


# =============================================================================
#  Private helpers
# =============================================================================

def _dedup_logs_by_date(logs: list) -> list:
    """
    De-duplikasi log: jika satu user punya >1 log di tanggal efektif yang sama
    (shift_date atau work_date), pertahankan hanya SATU dengan prioritas:
      1. src != 'system'  (GPS / correction lebih dipercaya dari auto-absent)
      2. status != 'absent' (hadir/sakit/izin > absent)
      3. created_at terbaru (koreksi terakhir)

    Ini menyelesaikan duplikat yang terjadi karena scheduler menembak absent
    untuk shift yang berbeda dari shift aktif user di tanggal yang sama.
    """
    from collections import defaultdict
    buckets: dict = defaultdict(list)
    for lg in logs:
        eff = lg.shift_date or lg.work_date
        buckets[(lg.user_id, eff)].append(lg)

    result = []
    for group in buckets.values():
        if len(group) == 1:
            result.append(group[0])
            continue
        # Pilih log terbaik:
        # Prioritas 1: bukan sumber 'system' (GPS/correction lebih valid)
        non_system = [g for g in group if (g.source or "") != "system"]
        pool = non_system if non_system else group
        # Prioritas 2: bukan absent
        non_absent = [g for g in pool if g.status != "absent"]
        pool = non_absent if non_absent else pool
        # Prioritas 3: created_at terbaru
        best = max(pool, key=lambda g: g.created_at or datetime.min)
        result.append(best)

    # Kembalikan urutan asli (sort by user_id lalu tanggal efektif)
    result.sort(key=lambda g: (g.user_id, g.shift_date or g.work_date))
    return result


def _late_tier(minutes: int) -> str:
    """Klasifikasi tier keterlambatan untuk payroll.

    [BUG-LATE-TIER FIX] Ubah batas guard dari <= 0 menjadi < 0.
    minutes == 0 (boundary <1 menit penuh) tetap masuk tier1 karena
    record sudah ber-status 'late' — artinya threshold sudah dilanggar.
    """
    if minutes < 0:
        return None
    if minutes <= 10:
        return "tier1"   # 0–10 menit (termasuk boundary <1 mnt)
    if minutes <= 20:
        return "tier2"   # 11–20 menit
    if minutes <= 30:
        return "tier3"   # 21–30 menit
    return "tier4"       # >30 menit


def _summarize_logs(logs: list, dayoffs_by_date: dict = None) -> dict:
    """
    [BUG-8 FIX] Exclude log dengan source='deleted' dari summary.
    Extended: tracking late_tier1/2/3/4, total_late_min, dan libur breakdown.
    """
    result = {
        "present": 0, "late": 0, "absent": 0,
        "sick": 0, "day_off": 0, "extra_off": 0, "remote": 0,
        # Late tier breakdown (isi dari status=late)
        "late_tier1": 0, "late_tier2": 0, "late_tier3": 0, "late_tier4": 0,
        "total_late_min": 0,
        # Libur breakdown (isi dari status=day_off)
        "libur_nasional": 0, "libur_bersama": 0, "libur_perusahaan": 0,
    }
    for log in logs:
        if (log.source or "") == "deleted":
            continue
        key = log.status if log.status in ("present","late","absent","sick","day_off","extra_off","remote") else "absent"
        result[key] += 1

        # Late tier tracking
        # [BUG-LATE-TIER FIX] Hapus gate (late_minutes > 0): setiap record
        # status='late' wajib masuk tepat satu tier. Record dengan late_minutes=0
        # (boundary <1 mnt) masuk tier1 via _late_tier(0). Ini menjamin
        # sum(tier1..tier4) == s.late untuk semua karyawan tanpa sentuh DB.
        if log.status == "late":
            minutes = log.late_minutes or 0
            tier = _late_tier(minutes)
            if tier:
                result["late_" + tier] += 1
            result["total_late_min"] += minutes

        # Libur breakdown — dari company_day_off.dayoff_type
        # Fallback ke dayoffs_by_date jika FK company_day_off_id tidak ter-set
        if log.status == "day_off":
            cdo = log.company_day_off
            if cdo is None and dayoffs_by_date:
                log_date = getattr(log, "shift_date", None) or getattr(log, "work_date", None)
                cdo = dayoffs_by_date.get(log_date)
            if cdo:
                dtype = getattr(cdo, "dayoff_type", "perusahaan") or "perusahaan"
                if dtype == "nasional":
                    result["libur_nasional"] += 1
                elif dtype == "bersama":
                    result["libur_bersama"] += 1
                elif dtype == "perusahaan":
                    result["libur_perusahaan"] += 1
                # "mingguan" tidak dimasukkan karena tidak digaji
    return result


def write_audit(
    action: str,
    *,
    table: str | None = None,
    record_id=None,
    old_data: dict | None = None,
    new_data: dict | None = None,
) -> None:
    """
    Tulis satu baris ke tabel audit_logs.

    Dipanggil SEBELUM db.session.commit() — commit dilakukan oleh caller.
    Menyertakan actor_id, actor_role, ip_address, user_agent secara otomatis
    dari request context yang sedang aktif.

    Silent fail — jika terjadi exception (misal DB down atau tabel belum ada),
    flow utama tidak terganggu. Error hanya di-log ke app logger.
    """
    try:
        try:
            actor_id   = current_user.id   if current_user.is_authenticated else None
            actor_role = current_user.role if current_user.is_authenticated else None
        except Exception:
            actor_id   = None
            actor_role = None

        try:
            ip_address = request.headers.get("X-Forwarded-For", request.remote_addr)
            # Ambil IP pertama jika ada beberapa proxy
            if ip_address and "," in ip_address:
                ip_address = ip_address.split(",")[0].strip()
            user_agent = request.user_agent.string[:512] if request.user_agent else None
        except Exception:
            ip_address = None
            user_agent = None

        entry = AuditLog(
            actor_id   = actor_id,
            actor_role = actor_role,
            action     = action,
            table_name = table,
            record_id  = str(record_id) if record_id is not None else None,
            old_data   = old_data,
            new_data   = new_data,
            ip_address = ip_address,
            user_agent = user_agent,
        )
        db.session.add(entry)
    except Exception as exc:
        # Jangan crash flow utama hanya karena audit gagal
        try:
            import logging
            logging.getLogger(__name__).warning(
                f"[write_audit] Gagal menulis audit log action={action!r}: {exc}"
            )
        except Exception:
            pass


def _last_n_months(n: int) -> list[dict]:
    months = []
    now = today_wib()
    for i in range(n):
        m = now.month - i
        y = now.year
        while m <= 0:
            m += 12
            y -= 1
        months.append({
            "year":  y,
            "month": m,
            "value": f"{y}-{m:02d}",
            "label": f"{MONTHS_ID[m]} {y}",
        })
    return months

DEFAULT_WORK_DAYS = {1, 2, 3, 4, 5, 6}

def _count_working_days(user: User, date_from: date, date_to: date,
                         company_dayoff_dates: set) -> int:
    # Karyawan baru: hari kerja dimulai dari tanggal akun dibuat, bukan dari date_from
    if user.created_at:
        created_date = (
            user.created_at.date() if not user.created_at.tzinfo
            else user.created_at.astimezone(WIB).date()
        )
        effective_from = max(date_from, created_date)
    else:
        effective_from = date_from

    # Jika akun dibuat setelah range selesai, hari kerja = 0
    if effective_from > date_to:
        return 0

    schedule = WorkSchedule.query.filter(
        WorkSchedule.user_id        == user.id,
        WorkSchedule.effective_from <= date_to,
        db.or_(
            WorkSchedule.effective_until == None,   # noqa: E711
            WorkSchedule.effective_until >= effective_from,
        ),
    ).order_by(WorkSchedule.effective_from.desc()).first()

    work_days_set = set(schedule.work_days) if (schedule and schedule.work_days is not None) else {1, 2, 3, 4, 5, 6}
    
    count  = 0
    cursor = effective_from
    while cursor <= date_to:
        if cursor.isoweekday() in work_days_set and cursor not in company_dayoff_dates:
            count += 1
        cursor += timedelta(days=1)
    return count


def _home_url(role: str) -> str:
    destinations = {
        ROLE_EMPLOYEE:  url_for("employee.dashboard"),
        ROLE_MANAGER:   url_for("manager.dashboard"),
        ROLE_EXECUTIVE: url_for("executive.dashboard"),
    }
    return destinations.get(role, url_for("auth.login"))


def _redirect_home():
    return redirect(_home_url(current_user.role))


def _build_checkin_status(user):
    """
    Bangun context lengkap untuk state check-in/checkout user di dashboard.

    State yang mungkin (dievaluasi berurutan oleh Jinja):
      1. Sudah check-out               → done
      2. Sudah check-in, terlalu awal  → in_early  (checkout_too_early=True)
      3. Sudah check-in, boleh checkout → in        (can_checkout=True)
      4. Izin/libur                    → leave
      5. Past cutoff, belum check-in   → past_cutoff=True
      6. Terlalu awal, belum check-in  → too_early=True
      7. Dalam window check-in         → out (tampilkan tombol check-in)
    """
    from datetime import time as _time

    now       = now_wib()
    today     = now.date()
    shift     = get_user_shift(user, at=now)
 
    if shift:
        cutoff    = is_past_cutoff_for_user(user, now=now)
        too_early = (not cutoff) and is_too_early_for_user(user, now=now)
    else:
        cutoff    = is_past_cutoff(now)
        too_early = False
 
    # Cari log hari ini
    if shift:
        shift_date = resolve_shift_date(shift, now)
        today_log  = AttendanceLog.query.filter(
            AttendanceLog.user_id    == user.id,
            AttendanceLog.shift_id   == shift.id,
            AttendanceLog.shift_date == shift_date,
        ).order_by(AttendanceLog.check_in_at.desc()).first()
 
        if not today_log:
            today_log = AttendanceLog.query.filter(
                AttendanceLog.user_id == user.id,
                db.or_(
                    db.and_(
                        AttendanceLog.shift_date != None,
                        AttendanceLog.shift_date == shift_date,
                    ),
                    db.and_(
                        AttendanceLog.shift_date == None,
                        AttendanceLog.work_date  == shift_date,
                    ),
                ),
                AttendanceLog.check_in_at != None,
            ).order_by(AttendanceLog.check_in_at.desc()).first()
    else:
        shift_date = today
        today_log = AttendanceLog.query.filter(
            AttendanceLog.user_id   == user.id,
            AttendanceLog.work_date == today,
        ).order_by(AttendanceLog.check_in_at.desc()).first()
 
    already_checked_in  = today_log and today_log.check_in_at is not None
    already_checked_out = today_log and today_log.check_out_at is not None
 
    # --- Hitung checkout window ---
    # checkout_window_open = work_start shift (jam mulai boleh checkout)
    # checkout_window_end  = work_end + checkout_grace_minutes (cutoff checkout)
    checkout_window_open = None  # str "HH:MM"
    checkout_window_end  = None  # str "HH:MM"
 
    if shift:
        # Checkout dibuka mulai work_start (bukan lebih awal)
        checkout_window_open = shift.work_start.strftime("%H:%M")
 
        # Checkout ditutup: work_end + checkout_grace_minutes
        grace = getattr(shift, "checkout_grace_minutes", 0) or 0
        if grace > 0:
            from datetime import datetime as _dt
            close_dt = _dt.combine(today, shift.work_end) + timedelta(minutes=grace)
            # Handle crosses_midnight pada checkout_window_end
            checkout_window_end = close_dt.strftime("%H:%M")
        else:
            # Jika tidak ada grace, pakai cutoff_label dari shift jika ada
            checkout_window_end = getattr(shift, "cutoff_label", None) or shift.work_end.strftime("%H:%M")
 
    # --- Tentukan can_checkout dan checkout_too_early ---
    if already_checked_in and not already_checked_out:
        if shift:
            now_time = now.time().replace(second=0, microsecond=0)
            work_start = shift.work_start.replace(second=0, microsecond=0)
 
            # Apakah sekarang sudah >= work_start (checkout boleh)?
            # Untuk shift crosses_midnight: work_start bisa 16:00,
            # setelah tengah malam (dini hari) sudah lewat work_start kemarin → boleh checkout
            if shift.crosses_midnight:
                # Dini hari (< 12:00) → sudah lewat work_start kemarin → boleh checkout
                if now_time < _time(12, 0):
                    can_checkout       = True
                    checkout_too_early = False
                elif now_time >= work_start:
                    can_checkout       = True
                    checkout_too_early = False
                else:
                    # Siang sebelum work_start → terlalu awal
                    can_checkout       = False
                    checkout_too_early = True
            else:
                if now_time >= work_start:
                    can_checkout       = True
                    checkout_too_early = False
                else:
                    can_checkout       = False
                    checkout_too_early = True
        else:
            # Tidak ada shift → always allow (backend yang validasi)
            can_checkout       = True
            checkout_too_early = False
    else:
        can_checkout       = False
        checkout_too_early = False
 
    return {
        "today_log":           today_log,
        "past_cutoff":         cutoff,
        "too_early":           too_early,
        "can_checkout":        can_checkout,
        "checkout_too_early":  checkout_too_early,
        "checkout_window_open": checkout_window_open,
        "checkout_window_end":  checkout_window_end,
        "active_shift":        shift,
        "shift_date":          shift_date,
    }


def _build_shift_breakdown(today_attendance: list[dict]) -> list[dict]:
    """
    Hitung ringkasan kehadiran per shift dari today_attendance.

    Bucket berbasis shift_type saja — bukan (shift_type, shift_label) —
    sehingga karyawan dari kantor berbeda dengan shift_type yang sama
    (mis. "Kantor Pusat · Produksi 1" dan "Kantor Vivo 9 · Produksi 1")
    tetap digabung dalam 1 card, tidak muncul duplikat.

    Label diambil dari SHIFT_LABELS (hardcoded), bukan dari shift.name di DB,
    agar tampilan konsisten terlepas dari nama yang diset manager per kantor.
    """
    from collections import defaultdict

    SHIFT_LABELS = {
        "shift_3":    "Shift 3 – Inventaris",
        "shift_1":    "Shift 1 – Produksi",
        "management": "Manajemen / Kantor",
        "shift_4":    "Shift 4 – Inventaris",
        "shift_2":    "Shift 2 – Produksi",
        "shift_5":    "Shift 5 – Inventaris",
        "shift_6":    "Shift 6 – Security",
    }

    SHIFT_TYPE_ORDER = ["shift_3", "shift_1", "management", "shift_4", "shift_2", "shift_5", "shift_6"]

    buckets: dict[str, dict] = defaultdict(lambda: {
        "present": 0, "late": 0, "absent": 0,
        "izin": 0, "sakit": 0, "pending": 0, "other": 0,
    })

    for row in today_attendance:
        st = row.get("shift_type") or "management"
        s  = row.get("status", "pending")
        if s == "present":
            buckets[st]["present"] += 1
        elif s == "late":
            buckets[st]["late"] += 1
        elif s == "absent":
            buckets[st]["absent"] += 1
        elif s == "extra_off":
            buckets[st]["izin"] += 1
        elif s == "sick":
            buckets[st]["sakit"] += 1
        elif s == "pending":
            buckets[st]["pending"] += 1
        else:
            buckets[st]["other"] += 1

    def _sort_key(st: str) -> int:
        return SHIFT_TYPE_ORDER.index(st) if st in SHIFT_TYPE_ORDER else len(SHIFT_TYPE_ORDER)

    result = []
    for st in sorted(buckets.keys(), key=_sort_key):
        b     = buckets[st]
        total = sum(b.values())
        if total == 0:
            continue
        result.append({
            "shift_type":  st,
            "shift_label": SHIFT_LABELS.get(st, st),
            "present":     b["present"],
            "late":        b["late"],
            "hadir_total": b["present"] + b["late"],
            "absent":      b["absent"],
            "izin":        b["izin"],
            "sakit":       b["sakit"],
            "pending":     b["pending"],
            "total":       total,
        })

    return result


def _build_monthly_chart_data(employee_ids: list[str]) -> dict:
    """
    Bangun data chart hadir / izin / sakit / alpha per hari untuk bulan ini.
    Shift-aware: gunakan shift_date (bukan work_date) jika tersedia.
    Deduplication: 1 karyawan dihitung 1× per hari per status (pakai log terpenting).
    Return dict dengan keys: labels, hadir, izin, sakit, alpha
    """
    today       = today_wib()
    month_start = today.replace(day=1)

    logs = AttendanceLog.query.filter(
        AttendanceLog.user_id.in_(employee_ids),
        db.or_(
            db.and_(
                AttendanceLog.shift_date != None,  # noqa: E711
                AttendanceLog.shift_date >= month_start,
                AttendanceLog.shift_date <= today,
            ),
            db.and_(
                AttendanceLog.shift_date == None,  # noqa: E711
                AttendanceLog.work_date  >= month_start,
                AttendanceLog.work_date  <= today,
            ),
        ),
    ).all()

    # Prioritas status per (user, date): present > late > sick > extra_off > absent
    STATUS_PRIORITY = {"present": 5, "late": 4, "sick": 3, "extra_off": 2, "absent": 1}

    # Kumpulkan status terbaik per (user_id, date_str)
    best: dict[tuple, str] = {}
    for log in logs:
        d = (log.shift_date or log.work_date).isoformat()
        key = (str(log.user_id), d)
        cur_prio = STATUS_PRIORITY.get(best.get(key, ""), 0)
        new_prio = STATUS_PRIORITY.get(log.status, 0)
        if new_prio > cur_prio:
            best[key] = log.status

    by_date: dict[str, dict] = {}
    for (uid, ds), status in best.items():
        if ds not in by_date:
            by_date[ds] = {"hadir": 0, "izin": 0, "sakit": 0, "alpha": 0}
        if status in ("present", "late"):
            by_date[ds]["hadir"] += 1
        elif status == "extra_off":
            by_date[ds]["izin"] += 1
        elif status == "sick":
            by_date[ds]["sakit"] += 1
        elif status == "absent":
            by_date[ds]["alpha"] += 1

    sorted_dates = sorted(by_date.keys())

    return {
        "labels":      sorted_dates,
        "hadir":       [by_date[d]["hadir"]  for d in sorted_dates],
        "izin":        [by_date[d]["izin"]   for d in sorted_dates],
        "sakit":       [by_date[d]["sakit"]  for d in sorted_dates],
        "alpha":       [by_date[d]["alpha"]  for d in sorted_dates],
        "total_hadir": sum(by_date[d]["hadir"]  for d in sorted_dates),
        "total_izin":  sum(by_date[d]["izin"]   for d in sorted_dates),
        "total_sakit": sum(by_date[d]["sakit"]  for d in sorted_dates),
        "total_alpha": sum(by_date[d]["alpha"]  for d in sorted_dates),
    }


def _do_checkin(user, lat, lng, accuracy, offices_to_check):
    """
    Core check-in logic — shift-aware, dengan semua bug fixes.
 
    Perubahan dari versi lama:
      • Guard "too early" dan "past cutoff" dipisah (BUG-3 fix)
      • existing query tidak pakai filter office_id (BUG-1 fix)
      • check_in_at disimpan sebagai naive datetime (BUG-4 fix)
      • db.session.commit() di-wrap try/except IntegrityError (BUG-2 fix)
    """
    from sqlalchemy.exc import IntegrityError
 
    now      = now_wib()
    now_naive = now.replace(tzinfo=None)   # ← BUG-4 FIX: selalu naive
    today    = now.date()
 
    # Resolve shift aktif user
    shift      = get_user_shift(user, at=now)
    shift_date = resolve_shift_date(shift, now) if shift else today
 
    # ── Guard 1: Sudah melewati cutoff? ──────────────────────────────────────
    # BUG-3 FIX: is_past_cutoff_for_user sekarang HANYA cek now >= cutoff_time
    if is_past_cutoff_for_user(user, now=now):
        cutoff_label = shift.cutoff_label if shift else "09:00"
        return 403, {
            "status":  "cutoff",
            "message": _("Absensi sudah ditutup. Jam masuk adalah sebelum %(t)s WIB.",
                         t=cutoff_label),
        }
 
    # ── Guard 2: Terlalu awal (sebelum window check-in dibuka)? ──────────────
    # BUG-3 FIX: Guard terpisah dengan is_too_early_for_user + pesan yang tepat
    if shift and is_too_early_for_user(user, now=now):
        from datetime import timedelta as _td
        open_before = getattr(shift, 'checkin_open_before_minutes', 120) or 120
        open_time = (
            datetime.combine(now.date(), shift.work_start) - _td(minutes=open_before)
        ).strftime("%H:%M")
        return 403, {
            "status":  "too_early",
            "message": _("Absensi belum dibuka. Check-in tersedia mulai %(t)s WIB.",
                         t=open_time),
        }
 
    # ── Cari kantor dalam radius ──────────────────────────────────────────────
    office   = None
    distance = None
    nearest  = None
 
    for o in offices_to_check:
        d = haversine(lat, lng, float(o.latitude), float(o.longitude))
        if nearest is None or d < nearest:
            nearest = d
        if d <= o.radius_meters:
            office   = o
            distance = d
            break
 
    if not office:
        return 200, {
            "status":  "outside",
            "message": _("Anda di luar radius semua kantor. Jarak terdekat %(dist)s m.",
                         dist=int(nearest or 0)),
        }
 
    # ── Sudah check-in untuk shift ini? ──────────────────────────────────────
    # PENTING: Query menggunakan OR antara (shift_id + shift_date) DAN work_date
    # agar double check-in tidak lolos ketika jam sistem diubah di antara dua request.
    # Tanpa fallback work_date, shift_date bisa berubah (karena resolve_shift_date
    # bergantung pada now_time) → query tidak menemukan check-in lama → duplikat.
    if shift:
        existing_today = AttendanceLog.query.filter(
            AttendanceLog.user_id     == user.id,
            AttendanceLog.check_in_at != None,   # noqa: E711
            db.or_(
                # Primary: cek berdasarkan shift context
                db.and_(
                    AttendanceLog.shift_id   == shift.id,
                    AttendanceLog.shift_date == shift_date,
                ),
                # Fallback: cek work_date hari ini dan kemarin — mencegah
                # double check-in jika jam sistem berubah atau shift malam
                AttendanceLog.work_date.in_([shift_date, today]),
            ),
        ).first()
    else:
        existing_today = AttendanceLog.query.filter(
            AttendanceLog.user_id     == user.id,
            AttendanceLog.work_date   == today,
            AttendanceLog.check_in_at != None,   # noqa: E711
        ).first()

    if existing_today:
        return 409, {"status": "error", "message": _("Anda sudah check-in hari ini.")}
 
    # ── Cari log existing (absent dari scheduler, day_off, dst.) ─────────────
    # BUG-1 FIX: HAPUS filter office_id — scheduler mungkin pakai primary_office
    # yang berbeda dari kantor yang terdeteksi GPS. Filter hanya per shift context.
    if shift:
        existing = AttendanceLog.query.filter_by(
            user_id    = user.id,
            shift_id   = shift.id,
            shift_date = shift_date,
            # office_id TIDAK difilter — inilah root cause duplikat
        ).first()

        # BUG-LEGACY FIX: Cari legacy absent log (shift_id=NULL, shift_date=NULL)
        # yang dibuat scheduler lama sebelum migrasi multi-shift system.
        # Jika tidak ada log shift-aware, tapi ada legacy absent log untuk
        # work_date yang sama → migrate record ke shift system agar tidak membuat
        # 2 record (hadir + alpha) untuk karyawan yang sama di hari yang sama.
        if not existing:
            legacy = AttendanceLog.query.filter(
                AttendanceLog.user_id     == user.id,
                AttendanceLog.shift_id    == None,    # noqa: E711 — legacy record
                AttendanceLog.work_date   == shift_date,
                AttendanceLog.check_in_at == None,    # noqa: E711 — belum check-in
            ).first()
            if legacy:
                # Migrate: update shift info di record legacy
                # sehingga check-in update record ini (bukan buat duplikat baru)
                legacy.shift_id   = shift.id
                legacy.shift_date = shift_date
                existing = legacy
    else:
        existing = AttendanceLog.query.filter_by(
            user_id   = user.id,
            work_date = today,
        ).first()

    # Hitung keterlambatan
    if shift:
        if shift.is_late(now):
            late_minutes = shift.late_minutes_for(now)
            status       = "late"
        else:
            late_minutes = 0
            status       = "present"
    else:
        work_start_dt = now.replace(
            hour=office.work_start.hour,
            minute=office.work_start.minute,
            second=0, microsecond=0,
        )
        tolerance = timedelta(minutes=office.late_tolerance_minutes)
        if now > work_start_dt + tolerance:
            late_minutes = int((now - work_start_dt).total_seconds() / 60)
            status       = "late"
        else:
            late_minutes = 0
            status       = "present"
 
    # BUG-4 FIX: check_in_at disimpan sebagai NAIVE (strip timezone)
    fields = dict(
        check_in_at         = now_naive,   # ← sebelumnya: now (aware)
        check_in_lat        = lat,
        check_in_lng        = lng,
        gps_accuracy_meters = accuracy,
        distance_meters     = round(distance, 2),
        status              = status,
        late_minutes        = late_minutes,
        source              = "gps",
    )
 
    if existing:
        # Update record lama (misal: absent → present)
        for k, v in fields.items():
            setattr(existing, k, v)
        # Pastikan office_id diperbarui ke kantor yang terdeteksi GPS
        existing.office_id = office.id
        log = existing
    else:
        log = AttendanceLog(
            user_id    = user.id,
            office_id  = office.id,
            shift_id   = shift.id if shift else None,
            work_date  = shift_date,
            shift_date = shift_date,
            **fields,
        )
        db.session.add(log)
 
    write_audit("attendance.checkin", table="attendance_logs", record_id=log.id,
                new_data={"status": status, "late_minutes": late_minutes,
                          "shift_type": shift.shift_type if shift else None})
 
    # BUG-2 FIX: Tangkap IntegrityError (race condition / double-tap / duplicate)
    try:
        db.session.commit()
    except IntegrityError:
        db.session.rollback()
        # Kemungkinan: race condition antara dua request concurrent (double-tap)
        # Cek apakah sekarang sudah ada check-in yang valid
        if shift:
            actual = AttendanceLog.query.filter(
                AttendanceLog.user_id     == user.id,
                AttendanceLog.shift_id    == shift.id,
                AttendanceLog.shift_date  == shift_date,
                AttendanceLog.check_in_at != None,   # noqa: E711
            ).first()
        else:
            actual = AttendanceLog.query.filter(
                AttendanceLog.user_id     == user.id,
                AttendanceLog.work_date   == today,
                AttendanceLog.check_in_at != None,   # noqa: E711
            ).first()
 
        if actual:
            # Request concurrent lain sudah berhasil check-in
            return 409, {"status": "error", "message": _("Anda sudah check-in hari ini.")}
        # Kasus lain yang tidak terduga
        return 500, {"status": "error", "message": _("Gagal menyimpan absensi. Coba lagi.")}
 
    msg = (
        _("Check-in berhasil. Terlambat %(menit)s menit.", menit=late_minutes)
        if late_minutes else _("Check-in berhasil.")
    )
 
    return 200, {
        "status":        "ok",
        "attend_status": status,
        "late_minutes":  late_minutes,
        "check_in_at":   now_naive.strftime("%H:%M"),
        "message":       msg,
    }

 
def _do_checkout(user, lat, lng):
    """
    [BUG-5 FIX] Core check-out logic dengan perbaikan:
    1. Tidak ada validasi window checkout di backend (frontend handle UI-nya)
    2. Fallback lookup diperluas: cari log hingga 2 hari kebelakang
       untuk shift malam yang panjang (Security: 23:00-08:00)
    3. GPS tidak wajib untuk checkout (lat/lng bisa None → skip GPS check)
 
    Ganti _do_checkout() di routes.py dengan fungsi ini.
    """
    from sqlalchemy.exc import IntegrityError
    from .models import db, AttendanceLog
 
    today     = today_wib()
    now       = now_wib()
    now_naive = now.replace(tzinfo=None)
 
    shift = get_user_shift(user, at=now)
 
    # ── Lookup log check-in aktif ─────────────────────────────────────────────
    log = None
 
    if shift:
        shift_date = resolve_shift_date(shift, now)
        log = AttendanceLog.query.filter(
            AttendanceLog.user_id      == user.id,
            AttendanceLog.shift_id     == shift.id,
            AttendanceLog.shift_date   == shift_date,
            AttendanceLog.check_in_at  != None,
            AttendanceLog.check_out_at == None,
        ).first()
 
    # Fallback 1: shift berbeda / shift berubah mid-day → cari by work_date
    if log is None:
        for lookup_date in [today, today - timedelta(days=1)]:
            log = AttendanceLog.query.filter(
                AttendanceLog.user_id      == user.id,
                AttendanceLog.work_date    == lookup_date,
                AttendanceLog.check_in_at  != None,
                AttendanceLog.check_out_at == None,
            ).order_by(AttendanceLog.check_in_at.desc()).first()
            if log:
                break
 
    # [BUG-5 FIX] Fallback 2: shift malam yang panjang (Security 23:00-08:00)
    # bisa check-in kemarin sore dan checkout besok pagi — perlu cari 2 hari kebelakang
    if log is None:
        two_days_ago = today - timedelta(days=2)
        log = AttendanceLog.query.filter(
            AttendanceLog.user_id      == user.id,
            AttendanceLog.work_date    >= two_days_ago,
            AttendanceLog.check_in_at  != None,
            AttendanceLog.check_out_at == None,
        ).order_by(AttendanceLog.check_in_at.desc()).first()
 
    if not log:
        already_out = AttendanceLog.query.filter(
            AttendanceLog.user_id      == user.id,
            AttendanceLog.work_date.in_([today, today - timedelta(days=1)]),
            AttendanceLog.check_out_at != None,
        ).order_by(AttendanceLog.check_out_at.desc()).first()

        if already_out:
            return 409, {"status": "error", "message": "Anda sudah check-out hari ini."}
        return 400, {"status": "error", "message": "Anda belum check-in hari ini."}

    # [BUG-4 FIX] Validasi checkout window — backend enforce batas atas.
    if shift and not shift.is_checkout_allowed(now):
        checkout_end = getattr(shift, "checkout_end_label", None) or getattr(shift, "cutoff_label", None)
        msg = (
            f"Batas waktu check-out telah lewat (s/d {checkout_end} WIB)."
            if checkout_end
            else "Batas waktu check-out telah lewat."
        )
        return 403, {"status": "error", "message": msg}  # ← harus di dalam if

    # Hitung durasi kerja
    check_in_naive = (
        log.check_in_at.replace(tzinfo=None)
        if log.check_in_at and log.check_in_at.tzinfo
        else log.check_in_at
    )

    working_minutes = max(0, int((now_naive - check_in_naive).total_seconds() / 60))
 
    log.check_out_at    = now_naive
    log.check_out_lat   = lat
    log.check_out_lng   = lng
    log.working_minutes = working_minutes
 
    try:
        db.session.commit()
    except IntegrityError:
        db.session.rollback()
        return 500, {"status": "error", "message": "Gagal menyimpan check-out. Coba lagi."}
 
    hours, mins = divmod(working_minutes, 60)
    return 200, {
        "status":          "ok",
        "check_out_at":    now_naive.strftime("%H:%M"),
        "working_minutes": working_minutes,
        "message":         f"Check-out berhasil. Durasi kerja {hours}j {mins}m.",
    }
 

# =============================================================================
#  Blueprint: auth
# =============================================================================

auth_bp = Blueprint("auth", __name__, url_prefix="/auth")


@auth_bp.route("/login", methods=["GET"])
def login():
    if current_user.is_authenticated:
        return _redirect_home()
    return render_template("auth/login.html")


@auth_bp.route("/login", methods=["POST"])
def login_post():
    data     = request.get_json(silent=True) or {}
    email    = (data.get("email") or "").strip().lower()
    password = data.get("password") or ""

    if not email or not password:
        return jsonify({"message": _("Email dan kata sandi wajib diisi.")}), 401

    user = User.query.filter_by(email=email, deleted_at=None).first()
    if not user or not user.password_hash or "$" not in user.password_hash:
        return jsonify({"message": _("Email atau kata sandi salah.")}), 401

    try:
        pw_match = check_password_hash(user.password_hash, password)
    except ValueError:
        pw_match = False

    if not pw_match:
        return jsonify({"message": _("Email atau kata sandi salah.")}), 401
    if not user.is_active:
        return jsonify({"message": _("Akun Anda dinonaktifkan. Hubungi manajer.")}), 401

    remember = bool(data.get("remember", False))
    login_user(user, remember=remember)
    user.last_login_at = now_wib()
    write_audit("auth.login", table="users", record_id=user.id)
    db.session.commit()

    next_url  = request.args.get("next", "")
    safe_next = next_url if (next_url and next_url.startswith("/")) else None
    return jsonify({"redirect": safe_next or _home_url(user.role)})


@auth_bp.route("/logout")
def logout():
    logout_user()
    session.clear()
    flash(_("Anda telah keluar."), "info")
    return redirect(url_for("auth.login"))


@auth_bp.route("/forgot-password")
def forgot_password():
    return render_template("auth/login.html")


# =============================================================================
#  Blueprint: employee
# =============================================================================

employee_bp = Blueprint("employee", __name__, url_prefix="/employee")


@employee_bp.route("/dashboard")
@login_required
@role_required(ROLE_EMPLOYEE)
def dashboard():
    today = today_wib()

    user_office_rows = UserOffice.query.filter_by(user_id=current_user.id).all()
    offices    = [uo.office for uo in user_office_rows]
    primary_uo = next((uo for uo in user_office_rows if uo.is_primary), None)
    office     = primary_uo.office if primary_uo else (offices[0] if offices else None)

    checkin_ctx = _build_checkin_status(current_user)

    # Hitung label tanggal yang sesuai dengan shift_date (bukan selalu hari ini).
    # Untuk karyawan shift malam yang buka dashboard dini hari (mis. Shift 2 jam 09:00),
    # shift_date = kemarin → label harus menampilkan kemarin agar tidak membingungkan.
    sd = checkin_ctx.get("shift_date") or today
    shift_date_label = f"{DAYS_ID[sd.weekday()]}, {sd.day} {MONTHS_ID[sd.month]} {sd.year}"

    month_start = today.replace(day=1)
    logs_month  = AttendanceLog.query.filter(
        AttendanceLog.user_id   == current_user.id,
        AttendanceLog.work_date >= month_start,
        AttendanceLog.work_date <= today,
    ).all()
    month_stats = _summarize_logs(logs_month)

    pending_leave = LeaveRequest.query.filter_by(
        user_id=current_user.id, status="pending"
    ).first()

    return render_template(
        "employee/dashboard.html",
        greeting          = greeting_now(),
        today_label       = today_label(),
        shift_date_label  = shift_date_label,
        office            = office,
        offices           = offices,
        month_stats       = month_stats,
        pending_leave     = bool(pending_leave),
        **checkin_ctx,
    )


@employee_bp.route("/checkin", methods=["POST"])
@login_required
@role_required(ROLE_EMPLOYEE)
def checkin():
    data = request.get_json(silent=True) or {}
    lat  = data.get("lat")
    lng  = data.get("lng")

    if lat is None or lng is None:
        return jsonify({"status": "error", "message": _("Koordinat GPS tidak diterima.")}), 400

    user_offices = UserOffice.query.filter_by(user_id=current_user.id).all()
    if not user_offices:
        return jsonify({"status": "error", "message": _("Anda belum di-assign ke kantor.")}), 400

    offices_to_check = [uo.office for uo in user_offices if uo.office and uo.office.is_active]
    code, resp = _do_checkin(current_user, lat, lng, data.get("accuracy"), offices_to_check)
    return jsonify(resp), code


@employee_bp.route("/checkout", methods=["POST"])
@login_required
@role_required(ROLE_EMPLOYEE)
def checkout():
    data = request.get_json(silent=True) or {}
    lat  = data.get("lat")
    lng  = data.get("lng")

    if lat is None or lng is None:
        return jsonify({"status": "error", "message": _("Koordinat GPS tidak diterima.")}), 400

    if not UserOffice.query.filter_by(user_id=current_user.id).first():
        return jsonify({"status": "error", "message": _("Anda belum di-assign ke kantor.")}), 400

    code, resp = _do_checkout(current_user, lat, lng)
    return jsonify(resp), code


@employee_bp.route("/history")
@login_required
@role_required(ROLE_EMPLOYEE)
def history():
    month_str = request.args.get("month", "")
    try:
        if month_str:
            year, month = map(int, month_str.split("-"))
        else:
            raise ValueError
    except ValueError:
        now   = today_wib()
        year  = now.year
        month = now.month

    month_start = date(year, month, 1)
    month_end   = (
        date(year, month + 1, 1) - timedelta(days=1)
        if month < 12 else date(year + 1, 1, 1) - timedelta(days=1)
    )

    # FIX: gunakan shift_date jika ada, fallback ke work_date.
    # Log shift malam (crosses_midnight) menyimpan shift_date = tanggal mulai shift,
    # sehingga filter work_date saja akan melewatkan log yang shift_date-nya
    # masuk bulan ini tapi work_date-nya berbeda (atau sebaliknya).
    logs = (
        AttendanceLog.query
        .filter(
            AttendanceLog.user_id == current_user.id,
            db.or_(
                db.and_(
                    AttendanceLog.shift_date != None,          # noqa: E711
                    AttendanceLog.shift_date >= month_start,
                    AttendanceLog.shift_date <= month_end,
                ),
                db.and_(
                    AttendanceLog.shift_date == None,          # noqa: E711
                    AttendanceLog.work_date  >= month_start,
                    AttendanceLog.work_date  <= month_end,
                ),
            ),
        )
        .order_by(
            db.func.coalesce(AttendanceLog.shift_date, AttendanceLog.work_date).desc()
        )
        .all()
    )
    # De-duplikasi: jika ada >1 log di tanggal efektif yang sama (duplikat scheduler
    # vs GPS), tampilkan hanya yang terbaik agar history karyawan tidak membingungkan.
    logs = _dedup_logs_by_date(logs)

    return render_template(
        "employee/history.html",
        logs             = logs,
        month_stats      = _summarize_logs(logs),
        selected_year    = year,
        selected_month   = month,
        month_label      = f"{MONTHS_ID[month]} {year}",
        available_months = _last_n_months(12),
        today_label      = today_label(),
    )


@employee_bp.route("/history/data")
@login_required
@role_required(ROLE_EMPLOYEE)
def history_data():
    try:
        year  = int(request.args.get("year",  today_wib().year))
        month = int(request.args.get("month", today_wib().month))
    except (ValueError, TypeError):
        year  = today_wib().year
        month = today_wib().month

    month_start = date(year, month, 1)
    month_end   = (
        date(year, month + 1, 1) - timedelta(days=1)
        if month < 12 else date(year + 1, 1, 1) - timedelta(days=1)
    )

    # FIX: gunakan shift_date jika ada, fallback ke work_date (sama dengan /history).
    logs = (
        AttendanceLog.query
        .filter(
            AttendanceLog.user_id == current_user.id,
            db.or_(
                db.and_(
                    AttendanceLog.shift_date != None,          # noqa: E711
                    AttendanceLog.shift_date >= month_start,
                    AttendanceLog.shift_date <= month_end,
                ),
                db.and_(
                    AttendanceLog.shift_date == None,          # noqa: E711
                    AttendanceLog.work_date  >= month_start,
                    AttendanceLog.work_date  <= month_end,
                ),
            ),
        )
        .order_by(
            db.func.coalesce(AttendanceLog.shift_date, AttendanceLog.work_date).desc()
        )
        .all()
    )
    logs = _dedup_logs_by_date(logs)

    records = [
        {
            "id":              log.id,
            # Gunakan tanggal efektif (shift_date jika ada) agar history menampilkan
            # tanggal yang benar, terutama untuk shift malam yang crosses_midnight.
            "work_date":       (log.shift_date or log.work_date).isoformat(),
            "shift_type":      log.shift.shift_type if log.shift else None,
            "shift_label":     log.shift.type_label if log.shift else None,
            "status":          log.status,
            "check_in_at":     log.check_in_at.strftime("%H:%M")  if log.check_in_at  else None,
            "check_out_at":    log.check_out_at.strftime("%H:%M") if log.check_out_at else None,
            "late_minutes":    log.late_minutes or 0,
            "working_minutes": log.working_minutes,
            "office":          log.office.name if log.office else None,
            "note":            log.flag_reason or None,
            "source":          log.source,
        }
        for log in logs
    ]

    return jsonify({"records": records})


@employee_bp.route("/leave", methods=["GET"])
@login_required
@role_required(ROLE_EMPLOYEE)
def leave():
    requests_ = (
        LeaveRequest.query
        .filter_by(user_id=current_user.id)
        .order_by(LeaveRequest.created_at.desc())
        .all()
    )
    return render_template("employee/leave.html", leave_requests=requests_)


@employee_bp.route("/leave", methods=["POST"])
@login_required
@role_required(ROLE_EMPLOYEE)
def leave_submit():
    data       = request.get_json(silent=True) or {}
    leave_type = data.get("leave_type", "")

    if leave_type not in ("sick", "day_off", "extra_off"):
        return jsonify({"message": _("Jenis izin tidak valid.")}), 400

    try:
        start = date.fromisoformat(data["start_date"])
        end   = date.fromisoformat(data["end_date"])
    except (KeyError, ValueError):
        return jsonify({"message": _("Tanggal tidak valid.")}), 400

    if end < start:
        return jsonify({"message": _("Tanggal selesai harus setelah tanggal mulai.")}), 400

    overlap = LeaveRequest.query.filter(
        LeaveRequest.user_id    == current_user.id,
        LeaveRequest.status.in_(["pending", "approved"]),
        LeaveRequest.start_date <= end,
        LeaveRequest.end_date   >= start,
    ).first()
    if overlap:
        return jsonify({"message": _("Sudah ada pengajuan izin di tanggal tersebut.")}), 409

    total_days = (end - start).days + 1
    req = LeaveRequest(
        user_id    = current_user.id,
        leave_type = leave_type,
        start_date = start,
        end_date   = end,
        total_days = total_days,
        reason     = (data.get("reason") or "").strip() or None,
        status     = "pending",
    )
    db.session.add(req)
    write_audit("leave.submit", table="leave_requests", record_id=req.id,
                new_data={"leave_type": leave_type, "start_date": str(start), "end_date": str(end)})
    db.session.commit()

    return jsonify({"status": "ok", "message": _("Pengajuan izin berhasil dikirim.")})


@employee_bp.route("/leave/<leave_id>/cancel", methods=["POST"])
@login_required
@role_required(ROLE_EMPLOYEE)
def leave_cancel(leave_id):
    req = LeaveRequest.query.filter_by(
        id=leave_id, user_id=current_user.id, status="pending"
    ).first_or_404()

    req.status = "cancelled"
    write_audit("leave.cancel", table="leave_requests", record_id=req.id)
    db.session.commit()

    return jsonify({"status": "ok", "message": _("Pengajuan dibatalkan.")})


@employee_bp.route("/offices.json")
@login_required
@role_required(ROLE_EMPLOYEE)
def employee_offices_json():
    user_office_rows = UserOffice.query.filter_by(user_id=current_user.id).all()
    offices = [
        {
            "id":            str(o.id),
            "name":          o.name,
            "lat":           float(o.latitude),
            "lng":           float(o.longitude),
            "radius_meters": int(o.radius_meters),
        }
        for uo in user_office_rows
        if (o := uo.office) and o.is_active
    ]
    return jsonify({"offices": offices})

# =============================================================================
#  Employee — Shift Swap
# =============================================================================
 
@employee_bp.route("/shift-swap")
@login_required
def shift_swap():
    """
    Halaman utama tukar shift.
    Menampilkan:
      - Tab "Pengajuan Saya"  : swap yang current_user buat (sebagai A)
      - Tab "Permintaan Masuk": swap yang ditujukan ke current_user (sebagai B)
    """
    from .models import ShiftSwapRequest
 
    sent = (
        ShiftSwapRequest.query
        .filter_by(requester_id=current_user.id)
        .order_by(ShiftSwapRequest.created_at.desc())
        .limit(50)
        .all()
    )
    received = (
        ShiftSwapRequest.query
        .filter_by(target_id=current_user.id)
        .order_by(ShiftSwapRequest.created_at.desc())
        .limit(50)
        .all()
    )
 
    # Shift karyawan saat ini (untuk info panel atas)
    my_shift = get_user_shift(current_user)

    _my_dept = current_user.department_obj
    my_dept_name = _my_dept.name if _my_dept else None
    my_dept_is_rotation = bool(
        _my_dept and _my_dept.rotation_enabled
        and _my_dept.rotation_shift_a and _my_dept.rotation_shift_b
    )

    return render_template(
        "employee/shift_swap.html",
        sent=sent,
        received=received,
        my_shift=my_shift,
        today=today_wib(),
        my_dept_name=my_dept_name,
        my_dept_is_rotation=my_dept_is_rotation,
    )
 
 
@employee_bp.route("/shift-swap/request", methods=["POST"])
@login_required
def shift_swap_request():
    """
    Buat pengajuan tukar shift baru.

    Form fields:
      target_id     : UUID user B
      swap_date     : tanggal mulai tukar (YYYY-MM-DD)
      duration_days : jumlah hari kerja (1–7), dihitung otomatis dari
                      selisih tanggal mulai–selesai oleh JS di frontend
      note          : catatan opsional dari A

    Kedua pihak menukar shift di tanggal yang sama. Setelah durasi selesai,
    WorkSchedule override akan expire dan jadwal kembali ke rotasi normal
    yang ditetapkan manajer (Assign Massal / Atur Periode).

    Rotasi otomatis berlaku karena override punya effective_until = hari kerja ke-N.
    Untuk Shift 1 dan Shift 2 Produksi, jadwal normal sesudah itu
    mengikuti WorkSchedule yang berlaku (hasil Assign Massal atau Atur Periode).
    """
    from .models import ShiftSwapRequest
    from sqlalchemy.exc import IntegrityError

    target_id     = request.form.get("target_id",     "").strip()
    swap_date_s   = request.form.get("swap_date",     "").strip()
    duration_s    = request.form.get("duration_days", "1").strip()
    note          = request.form.get("note",          "").strip()

    # ── Validasi input ────────────────────────────────────────────────────────
    if not target_id or not swap_date_s:
        flash("Target dan tanggal wajib diisi.", "error")
        return redirect(url_for("employee.shift_swap"))

    try:
        swap_date = date.fromisoformat(swap_date_s)
        # Karyawan bisa memilih sendiri durasi 1–7 hari kerja.
        # Nilai dikirim oleh JS (dihitung dari selisih tanggal mulai & selesai).
        # Clamp ke range valid; jika tidak bisa di-parse, fallback ke 1.
        try:
            duration_days = max(1, min(7, int(duration_s)))
        except (ValueError, TypeError):
            duration_days = 1
    except (ValueError, TypeError):
        flash("Format tanggal tidak valid.", "error")
        return redirect(url_for("employee.shift_swap"))

    if swap_date < today_wib():
        flash("Tanggal swap tidak boleh di masa lalu.", "error")
        return redirect(url_for("employee.shift_swap"))

    if target_id == current_user.id:
        flash("Tidak bisa mengajukan tukar shift dengan diri sendiri.", "error")
        return redirect(url_for("employee.shift_swap"))

    target_user = User.query.filter_by(
        id=target_id, is_active=True, deleted_at=None
    ).first()
    if not target_user or target_user.role != "employee":
        flash("Karyawan target tidak ditemukan.", "error")
        return redirect(url_for("employee.shift_swap"))

    # ── Validasi shift swap compatibility ────────────────────────────────────
    _my_dept  = current_user.department_obj
    _tgt_dept = target_user.department_obj

    def _is_rotation_dept(dept):
        return bool(
            dept and dept.rotation_enabled
            and dept.rotation_shift_a and dept.rotation_shift_b
        )

    _my_is_rot  = _is_rotation_dept(_my_dept)
    _tgt_is_rot = _is_rotation_dept(_tgt_dept)

    # 1. Requester harus dari departemen rotasi (punya shift)
    if not _my_is_rot:
        _dept_name = _my_dept.name if _my_dept else "Anda"
        flash(
            f"Departemen {_dept_name} tidak memiliki jadwal rotasi shift, "
            "sehingga tidak dapat mengajukan tukar shift.",
            "error"
        )
        return redirect(url_for("employee.shift_swap"))

    # 2. Target harus dari departemen rotasi yang sama
    if not _tgt_is_rot:
        _tgt_name = _tgt_dept.name if _tgt_dept else target_user.full_name
        flash(
            f"{target_user.full_name} (departemen {_tgt_name}) tidak memiliki "
            "jadwal rotasi shift dan tidak dapat diajak tukar shift.",
            "error"
        )
        return redirect(url_for("employee.shift_swap"))

    if _tgt_dept.id != _my_dept.id:
        flash(
            f"Tukar shift hanya boleh antar sesama departemen. "
            f"Kamu ({_my_dept.name}) tidak bisa tukar shift dengan "
            f"{target_user.full_name} ({_tgt_dept.name}).",
            "error"
        )
        return redirect(url_for("employee.shift_swap"))

    # 3. Resolve shift di tanggal swap — cek setelah validasi dept
    swap_dt   = datetime.combine(swap_date, dtime(0, 0), tzinfo=WIB)
    req_shift = get_user_shift(current_user, at=swap_dt)
    tgt_shift = get_user_shift(target_user,  at=swap_dt)

    if not req_shift:
        flash("Shift kamu tidak ditemukan untuk tanggal tersebut.", "error")
        return redirect(url_for("employee.shift_swap"))
    if not tgt_shift:
        flash(
            f"Shift {target_user.full_name} tidak ditemukan untuk tanggal tersebut.",
            "error"
        )
        return redirect(url_for("employee.shift_swap"))

    # 4. Shift harus berbeda (tidak ada gunanya tukar shift yang sama)
    if req_shift.id == tgt_shift.id or req_shift.shift_type == tgt_shift.shift_type:
        flash(
            f"Kamu dan {target_user.full_name} sudah berada di shift yang sama "
            f"({req_shift.name}) pada tanggal tersebut. Tukar shift tidak diperlukan.",
            "warning"
        )
        return redirect(url_for("employee.shift_swap"))

    # ── Cek pengajuan pending yang sudah ada ──────────────────────────────────
    existing = ShiftSwapRequest.query.filter_by(
        requester_id=current_user.id,
        target_id=target_id,
        swap_date=swap_date,
        status="pending",
    ).first()
    if existing:
        flash("Sudah ada pengajuan pending untuk tanggal dan karyawan yang sama.", "warning")
        return redirect(url_for("employee.shift_swap"))

    # ── Buat pengajuan ────────────────────────────────────────────────────────
    swap_req = ShiftSwapRequest(
        id                 = str(__import__("uuid").uuid4()),
        requester_id       = current_user.id,
        requester_shift_id = req_shift.id if req_shift else None,
        swap_date          = swap_date,
        target_id          = target_id,
        target_shift_id    = tgt_shift.id if tgt_shift else None,
        target_date        = swap_date,          # selalu sama
        duration_days      = duration_days,
        requester_note     = note or None,
        status             = "pending",
    )
    db.session.add(swap_req)

    # ── Notifikasi ke B ───────────────────────────────────────────────────────
    req_shift_label = req_shift.name if req_shift else "Shift tidak diketahui"
    dur_label       = f"{duration_days} hari kerja" if duration_days > 1 else "1 hari"
    db.session.add(Notification(
        id       = str(__import__("uuid").uuid4()),
        user_id  = target_id,
        type     = "shift_swap_request",
        title    = "Pengajuan Tukar Shift",
        body     = (
            f"{current_user.full_name} mengajukan tukar shift pada "
            f"{format_date_id(swap_date)} ({req_shift_label}) selama {dur_label}."
        ),
        channel  = "in_app",
        ref_type = "shift_swap_request",
        ref_id   = swap_req.id,
    ))

    try:
        db.session.commit()
        flash(
            f"Pengajuan tukar shift berhasil dikirim ke {target_user.full_name}. "
            "Menunggu konfirmasi.",
            "success",
        )
    except IntegrityError:
        db.session.rollback()
        flash("Terjadi kesalahan saat menyimpan pengajuan. Coba lagi.", "error")

    return redirect(url_for("employee.shift_swap"))
 
 
@employee_bp.route("/shift-swap/candidates")
@login_required
def shift_swap_candidates():
    """
    AJAX endpoint: cari karyawan yang bisa diajak tukar shift.
    Query params:
      q         : search nama/kode karyawan (opsional)
      swap_date : tanggal swap sisi A (untuk tampilkan shift B di tanggal itu)

    Returns JSON: [ { id, full_name, department, shift_name, shift_type }, ... ]

    PENTING: Route ini harus terdaftar SEBELUM route /<swap_id>/... agar Werkzeug
    tidak salah menganggap literal "candidates" sebagai nilai <swap_id>.
    """
    if request.headers.get("X-Requested-With") != "XMLHttpRequest":
        return jsonify({"error": "AJAX only"}), 400

    q        = request.args.get("q",         "").strip()
    date_str = request.args.get("swap_date", "").strip()

    try:
        target_date = date.fromisoformat(date_str) if date_str else today_wib()
    except ValueError:
        target_date = today_wib()

    try:
        # Karyawan aktif selain diri sendiri, di kantor yang sama
        uo = UserOffice.query.filter_by(user_id=current_user.id, is_primary=True).first()
        if not uo:
            return jsonify([])

        # Jika bukan rotation dept, tidak bisa swap dengan siapapun
        _my_dept = current_user.department_obj
        _is_rot  = bool(
            _my_dept and _my_dept.rotation_enabled
            and _my_dept.rotation_shift_a and _my_dept.rotation_shift_b
        )
        if not _is_rot:
            return jsonify([])

        query = (
            User.query
            .join(UserOffice, UserOffice.user_id == User.id)
            .filter(
                UserOffice.office_id == uo.office_id,
                User.id != current_user.id,
                User.role == "employee",
                User.is_active == True,
                User.deleted_at == None,
            )
            .filter(User.department_id == _my_dept.id)
        )
        if q:
            query = query.filter(
                db.or_(
                    User.full_name.ilike(f"%{q}%"),
                    User.employee_code.ilike(f"%{q}%"),
                )
            )

        employees = query.order_by(User.full_name).limit(30).all()

        target_dt = datetime.combine(target_date, dtime(0, 0), tzinfo=WIB)
        my_shift  = get_user_shift(current_user, at=target_dt)

        result = []
        for emp in employees:
            shift = get_user_shift(emp, at=target_dt)

            # ── Cek kompatibilitas ───────────────────────────────────────────
            is_compatible = True
            reject_reason = ""

            emp_dept = emp.department_obj
            _emp_is_rot = _is_rot and emp_dept and emp_dept.id == _my_dept.id and bool(
                emp_dept.rotation_enabled
                and emp_dept.rotation_shift_a and emp_dept.rotation_shift_b
            )

            if not shift:
                is_compatible = False
                reject_reason = "Belum memiliki shift aktif"
            elif not _is_rot:
                is_compatible = False
                reject_reason = "Departemenmu tidak memiliki jadwal rotasi shift"
            elif not emp_dept or not (emp_dept.rotation_enabled
                    and emp_dept.rotation_shift_a and emp_dept.rotation_shift_b):
                is_compatible = False
                reject_reason = f"Departemen {emp.department or emp.full_name} tidak memiliki rotasi shift"
            elif my_shift and shift.shift_type == my_shift.shift_type:
                is_compatible = False
                reject_reason = f"Shift sama ({shift.name}) — tidak perlu ditukar"

            result.append({
                "id":            emp.id,
                "full_name":     emp.full_name,
                "department":    emp.department or "",
                "shift_name":    shift.name             if shift else "Belum di-assign",
                "shift_type":    shift.shift_type       if shift else "",
                "shift_time":    shift.time_range_label if shift else "",
                "is_compatible": is_compatible,
                "reject_reason": reject_reason,
            })

        return jsonify(result)

    except Exception as exc:
        from flask import current_app
        current_app.logger.error(f"[shift_swap_candidates] error: {exc}", exc_info=True)
        return jsonify({"error": "server_error", "detail": str(exc)}), 500


@employee_bp.route("/shift-swap/<swap_id>/respond", methods=["POST"])
@login_required
def shift_swap_respond(swap_id: str):
    """
    B merespons pengajuan: accept atau reject.
 
    Form fields:
      action  : 'accept' | 'reject'
      note    : catatan opsional dari B
    """
    from .models import ShiftSwapRequest
    from sqlalchemy.exc import IntegrityError
 
    swap_req = ShiftSwapRequest.query.filter_by(
        id=swap_id, target_id=current_user.id
    ).first_or_404()
 
    if not swap_req.is_pending:
        flash("Pengajuan ini sudah tidak bisa direspons.", "warning")
        return redirect(url_for("employee.shift_swap"))
 
    action = request.form.get("action", "").strip()
    note   = request.form.get("note",   "").strip()
 
    if action not in ("accept", "reject"):
        flash("Aksi tidak valid.", "error")
        return redirect(url_for("employee.shift_swap"))
 
    now = now_wib()
 
    if action == "reject":
        swap_req.status      = "rejected"
        swap_req.target_note = note or None
        swap_req.resolved_at = now
 
        # Notif ke A
        db.session.add(Notification(
            id       = str(__import__("uuid").uuid4()),
            user_id  = swap_req.requester_id,
            type     = "shift_swap_rejected",
            title    = "Pengajuan Tukar Shift Ditolak",
            body     = (
                f"{current_user.full_name} menolak pengajuan tukar shift "
                f"pada {format_date_id(swap_req.swap_date)}."
                + (f" Catatan: {note}" if note else "")
            ),
            channel  = "in_app",
            ref_type = "shift_swap_request",
            ref_id   = swap_req.id,
        ))
        db.session.commit()
        flash("Pengajuan tukar shift berhasil ditolak.", "info")
        return redirect(url_for("employee.shift_swap"))
 
    # ── ACCEPT ────────────────────────────────────────────────────────────────
    # 1. Hitung effective_until berdasarkan duration_days (lewati weekend/libur)
    # 2. Buat WorkSchedule override untuk A (pakai shift B, mulai swap_date)
    # 3. Buat WorkSchedule override untuk B (pakai shift A, mulai swap_date)
    # 4. Setelah effective_until, override expired → jadwal kembali ke rotasi normal
    # 5. Notif ke A dan semua manajer terkait

    req_user = User.query.get(swap_req.requester_id)
    tgt_user = current_user

    # Hitung effective_until: swap_date + duration_days hari kerja (Mon–Fri)
    duration_days = getattr(swap_req, "duration_days", 1) or 1

    def _add_work_days(start: date, n_days: int) -> date:
        """Tambah n_days hari kerja (Senin–Jumat) dari start."""
        if n_days <= 1:
            return start
        d, added = start, 0
        while added < (n_days - 1):
            d = d + timedelta(days=1)
            if d.weekday() < 5:   # 0=Mon … 4=Fri
                added += 1
        return d

    eff_until = _add_work_days(swap_req.swap_date, duration_days)

    # Office masing-masing pihak
    req_uo = UserOffice.query.filter_by(user_id=req_user.id, is_primary=True).first()
    tgt_uo = UserOffice.query.filter_by(user_id=tgt_user.id, is_primary=True).first()
    req_office_id = req_uo.office_id if req_uo else None
    tgt_office_id = tgt_uo.office_id if tgt_uo else None

    # FIX: Ambil work_days dari schedule aktif masing-masing pihak di tanggal swap,
    # bukan hardcode list(range(0,5)) yang 0-indexed dan melewatkan Jumat & Sabtu.
    def _resolve_work_days(uid: str, on_date) -> list:
        sched = WorkSchedule.query.filter(
            WorkSchedule.user_id        == uid,
            WorkSchedule.effective_from <= on_date,
            db.or_(
                WorkSchedule.effective_until == None,   # noqa: E711
                WorkSchedule.effective_until >= on_date,
            ),
        ).order_by(WorkSchedule.effective_from.desc()).first()
        if sched and sched.work_days:
            wd = list(sched.work_days)
            # Normalisasi: jika ada nilai 0, data lama 0-indexed → geser ke 1-indexed
            if 0 in wd:
                wd = [d + 1 for d in wd]
            return wd
        return list(DEFAULT_WORK_DAYS)  # fallback: Senin–Sabtu [1,2,3,4,5,6]

    req_work_days = _resolve_work_days(swap_req.requester_id, swap_req.swap_date)
    tgt_work_days = _resolve_work_days(swap_req.target_id,    swap_req.swap_date)

    ws_req = WorkSchedule(
        id             = str(__import__("uuid").uuid4()),
        user_id        = swap_req.requester_id,
        office_id      = req_office_id or tgt_office_id,
        shift_id       = swap_req.target_shift_id,    # A dapat shift B
        work_days      = req_work_days,
        day_off_day    = [],
        effective_from = swap_req.swap_date,
        effective_until= eff_until,
        note           = f"[SWAP {duration_days}d] Tukar shift dengan {tgt_user.full_name} — swap_req={swap_req.id}",
        created_by     = tgt_user.id,
    )
    ws_tgt = WorkSchedule(
        id             = str(__import__("uuid").uuid4()),
        user_id        = swap_req.target_id,
        office_id      = tgt_office_id or req_office_id,
        shift_id       = swap_req.requester_shift_id,  # B dapat shift A
        work_days      = tgt_work_days,
        day_off_day    = [],
        effective_from = swap_req.swap_date,
        effective_until= eff_until,
        note           = f"[SWAP {duration_days}d] Tukar shift dengan {req_user.full_name} — swap_req={swap_req.id}",
        created_by     = tgt_user.id,
    )
    db.session.add_all([ws_req, ws_tgt])
    db.session.flush()
 
    swap_req.status             = "accepted"
    swap_req.target_note        = note or None
    swap_req.resolved_at        = now
    swap_req.req_override_ws_id = ws_req.id
    swap_req.tgt_override_ws_id = ws_tgt.id

    req_shift_label = swap_req.requester_shift.name if swap_req.requester_shift else "—"
    tgt_shift_label = swap_req.target_shift.name   if swap_req.target_shift   else "—"
    dur_label       = f"{duration_days} hari kerja" if duration_days > 1 else "1 hari"

    # Notif ke A: diterima + info auto-revert
    db.session.add(Notification(
        id       = str(__import__("uuid").uuid4()),
        user_id  = swap_req.requester_id,
        type     = "shift_swap_accepted",
        title    = "Pengajuan Tukar Shift Diterima ✓",
        body     = (
            f"{tgt_user.full_name} menyetujui tukar shift. "
            f"Kamu akan bertugas {tgt_shift_label} mulai {format_date_id(swap_req.swap_date)} "
            f"selama {dur_label}. Setelah itu jadwal kembali ke rotasi normal otomatis."
        ),
        channel  = "in_app",
        ref_type = "shift_swap_request",
        ref_id   = swap_req.id,
    ))
 
    # Notif ke semua manajer di kantor yang terlibat
    office_ids = {req_office_id, tgt_office_id} - {None}
    if office_ids:
        manager_uos = (
            UserOffice.query
            .join(User, User.id == UserOffice.user_id)
            .filter(
                UserOffice.office_id.in_(office_ids),
                User.role == "manager",
                User.is_active == True,
                User.deleted_at == None,
            )
            .all()
        )
        for muo in manager_uos:
            db.session.add(Notification(
                id       = str(__import__("uuid").uuid4()),
                user_id  = muo.user_id,
                type     = "shift_swap_info",
                title    = "Info: Tukar Shift Disetujui",
                body     = (
                    f"{req_user.full_name} ({req_shift_label}) ↔ "
                    f"{tgt_user.full_name} ({tgt_shift_label}) "
                    f"mulai {format_date_id(swap_req.swap_date)} selama {dur_label} — sudah berlaku."
                ),
                channel  = "in_app",
                ref_type = "shift_swap_request",
                ref_id   = swap_req.id,
            ))
 
    try:
        db.session.commit()
        flash(
            f"Tukar shift disetujui. {req_user.full_name} dan {tgt_user.full_name} "
            f"menukar shift mulai {format_date_id(swap_req.swap_date)} selama {dur_label}. "
            "Jadwal kembali otomatis setelah masa tukar selesai.",
            "success",
        )
    except IntegrityError:
        db.session.rollback()
        flash("Terjadi kesalahan saat menyimpan. Coba lagi.", "error")
 
    return redirect(url_for("employee.shift_swap"))
 
 
@employee_bp.route("/shift-swap/<swap_id>/cancel", methods=["POST"])
@login_required
def shift_swap_cancel(swap_id: str):
    """A membatalkan pengajuan (hanya selama masih pending)."""
    from .models import ShiftSwapRequest
 
    swap_req = ShiftSwapRequest.query.filter_by(
        id=swap_id, requester_id=current_user.id
    ).first_or_404()
 
    if not swap_req.is_pending:
        flash("Hanya pengajuan berstatus 'Menunggu' yang bisa dibatalkan.", "warning")
        return redirect(url_for("employee.shift_swap"))
 
    swap_req.status      = "cancelled"
    swap_req.resolved_at = now_wib()
 
    # Hapus notif pending yang sudah dikirim ke B (opsional, tandai read)
    Notification.query.filter_by(
        ref_type="shift_swap_request",
        ref_id=swap_req.id,
        user_id=swap_req.target_id,
        is_read=False,
    ).update({"is_read": True})
 
    db.session.commit()
    flash("Pengajuan tukar shift berhasil dibatalkan.", "info")
    return redirect(url_for("employee.shift_swap"))
 
 
# =============================================================================
#  Employee — Rekening Bank / E-Wallet
# =============================================================================

def _notify_managers_bank_change(employee, account, action: str = "tambah") -> None:
    """
    Kirim notifikasi ke semua manajer aktif ketika karyawan menambah atau
    mengubah nomor rekening. Dipanggil SEBELUM db.session.commit().

    action: "tambah" | "ubah"
    """
    managers = User.query.filter(
        User.role       == ROLE_MANAGER,
        User.is_active  == True,
        User.deleted_at == None,   # noqa: E711
    ).all()

    action_label = "menambahkan" if action == "tambah" else "mengubah"
    body = (
        f"{employee.full_name} {action_label} rekening "
        f"{account.type_label}"
        + (f" ({account.bank_name})" if account.bank_name else "")
        + f" •••{account.account_number[-4:]}. Perlu verifikasi."
    )

    for mgr in managers:
        db.session.add(Notification(
            id       = str(__import__("uuid").uuid4()),
            user_id  = mgr.id,
            type     = "bank_account_pending",
            title    = f"Rekening Baru Perlu Verifikasi",
            body     = body,
            channel  = "in_app",
            ref_type = "bank_account",
            ref_id   = account.id,
        ))


@login_required
@role_required(ROLE_EMPLOYEE)
def bank_accounts():
    accounts = (
        BankAccount.query
        .filter_by(user_id=current_user.id, deleted_at=None)
        .order_by(BankAccount.is_primary.desc(), BankAccount.created_at.asc())
        .all()
    )
    return render_template("employee/bank_accounts.html", accounts=accounts)


@employee_bp.route("/bank-accounts", methods=["POST"])
@login_required
@role_required(ROLE_EMPLOYEE)
def bank_account_add():
    data           = request.get_json(silent=True) or {}
    account_type   = data.get("account_type", "bank")
    account_number = (data.get("account_number") or "").strip()
    account_name   = (data.get("account_name")   or "").strip()

    if not account_number or not account_name:
        return jsonify({"message": "Nomor rekening dan nama wajib diisi."}), 400

    VALID_TYPES = ("bank", "gopay", "ovo", "dana", "shopepay", "bsi_mobile", "other_ewallet")
    if account_type not in VALID_TYPES:
        return jsonify({"message": "Jenis akun tidak valid."}), 400

    existing_count = BankAccount.query.filter_by(user_id=current_user.id, deleted_at=None).count()
    if existing_count >= 5:
        return jsonify({"message": "Maksimal 5 rekening/e-wallet per karyawan."}), 400

    account = BankAccount(
        user_id        = current_user.id,
        account_type   = account_type,
        bank_name      = (data.get("bank_name")   or "").strip() or None,
        bank_branch    = (data.get("bank_branch")  or "").strip() or None,
        account_number = account_number,
        account_name   = account_name,
        is_primary     = existing_count == 0,
        notes          = (data.get("notes") or "").strip() or None,
    )
    db.session.add(account)
    write_audit("bank_account.add", table="bank_accounts", record_id=account.id,
                new_data={"type": account_type, "bank": account.bank_name})

    # ── Notifikasi ke semua manajer aktif ──────────────────────────────────────
    _notify_managers_bank_change(
        employee   = current_user,
        account    = account,
        action     = "tambah",
    )

    db.session.commit()

    return jsonify({"status": "ok", "message": "Rekening berhasil ditambahkan."})


@employee_bp.route("/bank-accounts/<account_id>/set-primary", methods=["POST"])
@login_required
@role_required(ROLE_EMPLOYEE)
def bank_account_set_primary(account_id):
    account = BankAccount.query.filter_by(
        id=account_id, user_id=current_user.id, deleted_at=None
    ).first_or_404()

    BankAccount.query.filter_by(user_id=current_user.id, deleted_at=None).update({"is_primary": False})
    account.is_primary = True
    write_audit("bank_account.set_primary", table="bank_accounts", record_id=account.id)
    db.session.commit()

    return jsonify({"status": "ok", "message": "Rekening utama berhasil diubah."})


@employee_bp.route("/bank-accounts/<account_id>/delete", methods=["POST"])
@login_required
@role_required(ROLE_EMPLOYEE)
def bank_account_delete(account_id):
    account = BankAccount.query.filter_by(
        id=account_id, user_id=current_user.id, deleted_at=None
    ).first_or_404()

    if account.is_verified:
        return jsonify({"message": "Rekening yang sudah diverifikasi tidak bisa dihapus."}), 400

    account.deleted_at = now_wib()
    if account.is_primary:
        lain = BankAccount.query.filter(
            BankAccount.user_id    == current_user.id,
            BankAccount.id         != account_id,
            BankAccount.deleted_at.is_(None),
        ).first()
        if lain:
            lain.is_primary = True

    write_audit("bank_account.delete", table="bank_accounts", record_id=account.id)
    db.session.commit()

    return jsonify({"status": "ok", "message": "Rekening berhasil dihapus."})


# =============================================================================
#  Employee: Profil Karyawan
#  GET  /employee/profile        → halaman profil (employee only)
#  POST /employee/profile/update → update field via AJAX modal
# =============================================================================

@employee_bp.route("/profile")
@login_required
@role_required(ROLE_EMPLOYEE)
def profile():
    """
    Halaman profil karyawan.
    Template: employee/profile.html
    Context:
      shift             → Shift aktif user saat ini (atau None)
      bank              → BankAccount primary user (atau None)
      schedule          → WorkSchedule aktif user (atau None)
      open_checkin_time → time — waktu buka check-in dihitung dari
                          shift.work_start - checkin_open_before_minutes
                          (atau None jika shift tidak ada / work_start None)
      week_dayoff_map   → dict {isoweekday(1–7): dayoff_type str}
                          berisi hari-hari yang libur pada minggu kalender saat ini
                          (Senin s.d. Minggu), diambil dari CompanyDayOff.
                          Default karyawan: Senin–Sabtu kerja, Minggu TIDAK otomatis
                          libur — manajer harus set entri 'mingguan' di kalender.

    FASE 1 FIX: open_checkin_time dihitung di sini karena model Shift tidak
    memiliki atribut open_checkin; nilai ini dipakai di profile.html sebagai
    pengganti shift.open_checkin yang tidak ada.
    """
    today = today_wib()

    # ── Shift aktif ─────────────────────────────────────────────────────────
    shift = get_user_shift(current_user)

    # ── FASE 1 FIX: Hitung waktu buka check-in ──────────────────────────────
    # Model Shift tidak punya atribut open_checkin — hitung dari work_start.
    # Logika sama dengan is_too_early_for_user() & _build_checkin_status().
    open_checkin_time = None
    if shift and getattr(shift, "work_start", None):
        try:
            open_before = getattr(shift, "checkin_open_before_minutes", 120) or 120
            open_dt     = datetime.combine(today, shift.work_start) - timedelta(minutes=open_before)
            open_checkin_time = open_dt.time()
        except Exception:
            open_checkin_time = None

    # ── Rekening bank utama ──────────────────────────────────────────────────
    bank = (
        BankAccount.query
        .filter_by(user_id=current_user.id, is_primary=True, deleted_at=None)
        .first()
    )
    if not bank:
        bank = (
            BankAccount.query
            .filter_by(user_id=current_user.id, deleted_at=None)
            .first()
        )

    # ── Jadwal kerja aktif ───────────────────────────────────────────────────
    schedule = (
        WorkSchedule.query
        .filter(
            WorkSchedule.user_id        == current_user.id,
            WorkSchedule.effective_from <= today,
            db.or_(
                WorkSchedule.effective_until.is_(None),
                WorkSchedule.effective_until >= today,
            ),
        )
        .order_by(WorkSchedule.effective_from.desc())
        .first()
    )

    # ── Libur perusahaan minggu ini (Senin–Minggu) ───────────────────────────
    # Ambil rentang Senin s.d. Minggu dari minggu kalender saat ini.
    # week_dayoff_map: {isoweekday: dayoff_type} — hanya hari yang ada entri libur.
    # Karyawan default bekerja Senin–Sabtu; Minggu libur HANYA jika manajer
    # mendaftarkannya di kalender (dayoff_type='mingguan').
    # Hari lain (nasional, bersama, perusahaan) juga masuk sebagai libur.
    week_start = today - timedelta(days=today.isoweekday() - 1)  # Senin minggu ini
    week_end   = week_start + timedelta(days=6)                   # Minggu minggu ini

    week_dayoffs = (
        CompanyDayOff.query
        .filter(
            CompanyDayOff.date >= week_start,
            CompanyDayOff.date <= week_end,
        )
        .order_by(CompanyDayOff.date.asc())
        .all()
    )

    # Bangun map: isoweekday (1=Sen…7=Min) → dayoff_type
    # Jika satu hari punya >1 entri (misal nasional + perusahaan), pakai yang pertama.
    week_dayoff_map = {}
    for d in week_dayoffs:
        iso = d.date.isoweekday()  # 1=Senin … 7=Minggu
        if iso not in week_dayoff_map:
            week_dayoff_map[iso] = d.dayoff_type

    # ── Akun Pico ────────────────────────────────────────────────────────────
    pico_account = None
    pa = current_user.pico_account
    if pa and pa.deleted_at is None:
        pico_account = pa

    return render_template(
        "employee/profile.html",
        shift             = shift,
        bank              = bank,
        schedule          = schedule,
        open_checkin_time = open_checkin_time,   # ← FASE 1 FIX
        week_dayoff_map   = week_dayoff_map,      # ← BARU: libur minggu ini
        pico_account      = pico_account,
    )


@employee_bp.route("/profile/update", methods=["POST"])
@login_required
@role_required(ROLE_EMPLOYEE)
def profile_update():
    """
    Update satu field profil via AJAX (JSON request dari profile.js).
    Body: { "field": "<nama_field>", "value": "<nilai_baru>" }
    Response: { "ok": true } atau { "ok": false, "error": "<pesan>" }

    Field yang diizinkan:
      fullname       → User.full_name
      phone          → User.phone
      account_number → BankAccount.account_number  (upsert)
      bank_name      → BankAccount.bank_name
      bank_branch    → BankAccount.bank_branch
    """
    data  = request.get_json(silent=True) or {}
    field = data.get("field", "").strip()
    value = (data.get("value") or "").strip()

    ALLOWED_FIELDS = {"fullname", "phone", "account_number", "bank_name", "bank_branch"}
    if field not in ALLOWED_FIELDS:
        return jsonify({"ok": False, "error": "Field tidak valid."}), 400

    try:
        # ── User fields ──────────────────────────────────────────────────────
        if field == "fullname":
            v = value[:150].strip()
            if len(v) < 2:
                return jsonify({"ok": False, "error": "Nama terlalu pendek (min 2 karakter)."}), 400
            current_user.full_name = v
            db.session.commit()

        elif field == "phone":
            current_user.phone = value[:20] if value else None
            db.session.commit()

        # ── Bank fields ──────────────────────────────────────────────────────
        else:
            bank = (
                BankAccount.query
                .filter_by(user_id=current_user.id, is_primary=True, deleted_at=None)
                .first()
            )
            if not bank:
                bank = (
                    BankAccount.query
                    .filter_by(user_id=current_user.id, deleted_at=None)
                    .first()
                )

            if not bank:
                # Hanya izinkan membuat rekening baru jika nomor rekening diberikan
                if field != "account_number":
                    return jsonify({
                        "ok": False,
                        "error": "Isi nomor rekening terlebih dahulu.",
                    }), 400
                if not value:
                    return jsonify({"ok": False, "error": "Nomor rekening tidak boleh kosong."}), 400
                # Buat rekening baru sebagai primary
                bank = BankAccount(
                    user_id        = current_user.id,
                    account_type   = "bank",
                    account_number = value[:50],
                    account_name   = current_user.full_name,
                    is_primary     = True,
                )
                db.session.add(bank)
            else:
                # Update field rekening yang ada
                if field == "account_number":
                    if not value:
                        return jsonify({"ok": False, "error": "Nomor rekening tidak boleh kosong."}), 400
                    old_number = bank.account_number
                    bank.account_number = value[:50]
                    # Reset verifikasi jika nomor berubah
                    if bank.is_verified or bank.account_number != old_number:
                        bank.is_verified    = False
                        bank.verified_by    = None
                        # verified_at SENGAJA tidak dihapus (state: perlu reverifikasi)
                        bank.rejection_note = None   # nomor baru → reset catatan tolak
                    if bank.account_number != old_number:
                        # Notifikasi ke manajer: nomor rekening berubah
                        _notify_managers_bank_change(current_user, bank, action="ubah")
                elif field == "bank_name":
                    bank.bank_name = value[:100] if value else None
                elif field == "bank_branch":
                    bank.bank_branch = value[:100] if value else None

            db.session.commit()

        return jsonify({"ok": True})

    except Exception as exc:
        db.session.rollback()
        current_app.logger.error(f"[profile_update] ERROR user={current_user.id} field={field}: {exc}", exc_info=True)
        return jsonify({"ok": False, "error": "Gagal menyimpan. Coba lagi."}), 500


# =============================================================================
#  POST /employee/profile/change-password  → ganti kata sandi dengan verifikasi
# =============================================================================

@employee_bp.route("/profile/change-password", methods=["POST"])
@login_required
@role_required(ROLE_EMPLOYEE)
def profile_change_password():
    """
    Ganti kata sandi karyawan via AJAX (JSON request dari profile.js).
    Body: { "current_password": "...", "new_password": "...", "confirm_password": "..." }
    Response: { "ok": true } atau { "ok": false, "error": "<pesan>" }

    Validasi:
      - current_password  → harus cocok dengan hash di database
      - new_password      → minimal 8 karakter
      - confirm_password  → harus sama dengan new_password
    """
    data             = request.get_json(silent=True) or {}
    current_password = (data.get("current_password") or "").strip()
    new_password     = (data.get("new_password") or "").strip()
    confirm_password = (data.get("confirm_password") or "").strip()

    # ── Validasi input ────────────────────────────────────────────────────────
    if not current_password:
        return jsonify({"ok": False, "field": "current_password",
                        "error": "Kata sandi saat ini tidak boleh kosong."}), 400

    if not new_password:
        return jsonify({"ok": False, "field": "new_password",
                        "error": "Kata sandi baru tidak boleh kosong."}), 400

    if len(new_password) < 8:
        return jsonify({"ok": False, "field": "new_password",
                        "error": "Kata sandi baru minimal 8 karakter."}), 400

    if new_password != confirm_password:
        return jsonify({"ok": False, "field": "confirm_password",
                        "error": "Konfirmasi kata sandi tidak cocok."}), 400

    # ── Verifikasi kata sandi lama ────────────────────────────────────────────
    if not check_password_hash(current_user.password_hash, current_password):
        return jsonify({"ok": False, "field": "current_password",
                        "error": "Kata sandi saat ini tidak sesuai."}), 400

    # ── Cegah penggunaan kata sandi yang sama ─────────────────────────────────
    if check_password_hash(current_user.password_hash, new_password):
        return jsonify({"ok": False, "field": "new_password",
                        "error": "Kata sandi baru tidak boleh sama dengan kata sandi lama."}), 400

    try:
        current_user.password_hash       = generate_password_hash(new_password)
        current_user.password_changed_at = now_wib()
        db.session.commit()

        write_audit(
            "change_password",
            table     = "users",
            record_id = current_user.id,
            old_data  = {"password_changed_at": str(current_user.password_changed_at)},
            new_data  = {"password_changed_at": str(now_wib())},
        )

        current_app.logger.info(
            f"[profile_change_password] user={current_user.id} berhasil ganti kata sandi."
        )
        return jsonify({"ok": True})

    except Exception as exc:
        db.session.rollback()
        current_app.logger.error(
            f"[profile_change_password] ERROR user={current_user.id}: {exc}", exc_info=True
        )
        return jsonify({"ok": False, "error": "Gagal menyimpan. Coba lagi."}), 500


# =============================================================================
#  POST /employee/profile/update-bank  → update rekening bank (terintegrasi)
#  FASE 3 — endpoint baru; menerima account_number + bank_name + bank_branch
#            sekaligus dengan validasi terpadu di backend.
#  Endpoint lama /profile/update TIDAK diubah — ini hanya TAMBAHAN.
# =============================================================================

# ── Konstanta validasi bank (module-level) ────────────────────────────────────
_EWALLET_NAMES   = {"gopay", "ovo", "dana", "shopeepay", "linkaja"}
_EWALLET_RE      = re.compile(r"^(\+62|08)[0-9]{8,11}$")
_BANK_DIGITS_MAP: "dict[str, int]" = {
    "bca": 10, "bni": 10, "bri": 15, "mandiri": 13, "bsi": 10,
    "cimb niaga": 13, "danamon": 10, "permata": 10, "btn": 13,
    "maybank": 12, "panin": 15, "ocbc": 10, "uob": 13,
    "seabank": 12, "bnc": 10, "jenius/smbc": 10, "allo bank": 10,
    "jago": 10, "blu bca digital": 16, "motion banking": 10, "superbank": 10,
}


def _validate_bank_account_number(account_number: str, bank_name: str) -> "str | None":
    """
    Validasi nomor rekening / e-wallet sesuai nama bank.
    Return: pesan error (str) jika tidak valid, None jika valid.
    """
    if not account_number:
        return "Nomor rekening tidak boleh kosong."

    key = (bank_name or "").strip().lower()

    if key in _EWALLET_NAMES:
        if not _EWALLET_RE.match(account_number):
            return "Format nomor e-wallet tidak valid (08xx atau +628xx, 10–13 digit)."
        return None

    if not account_number.isdigit():
        return "Nomor rekening hanya boleh berisi angka."

    expected = _BANK_DIGITS_MAP.get(key)
    if expected and len(account_number) != expected:
        return f"Nomor rekening {bank_name} harus tepat {expected} digit."

    if len(account_number) < 6 or len(account_number) > 20:
        return "Nomor rekening harus 6–20 digit."

    return None


@employee_bp.route("/profile/update-bank", methods=["POST"])
@login_required
@role_required(ROLE_EMPLOYEE)
def profile_update_bank():
    """
    FASE 3 — Update rekening bank sekaligus (terintegrasi).
    Body  : { "account_number": "...", "account_name": "...", "bank_name": "...", "bank_branch": "..." }
    Response: { "ok": true }
            | { "ok": false, "field": "<field>", "error": "<pesan>" }

    Validasi terpadu:
      - account_number tidak kosong dan sesuai format bank
      - account_name tidak kosong (nama pemilik rekening)
      - bank_name tidak kosong
    Endpoint lama (/profile/update) TIDAK diubah; ini endpoint baru.
    """
    data           = request.get_json(silent=True) or {}
    account_number = (data.get("account_number") or "").strip()
    bank_name      = (data.get("bank_name")      or "").strip()
    bank_branch    = (data.get("bank_branch")     or "").strip()
    account_name   = (data.get("account_name")   or "").strip()

    # ── Validasi bank_name ────────────────────────────────────────────────────
    if not bank_name:
        return jsonify({"ok": False, "field": "bank_name",
                        "error": "Nama bank tidak boleh kosong."}), 400
    if len(bank_name) > 100:
        return jsonify({"ok": False, "field": "bank_name",
                        "error": "Nama bank terlalu panjang (maks 100 karakter)."}), 400

    # ── Validasi account_number ───────────────────────────────────────────────
    acc_error = _validate_bank_account_number(account_number, bank_name)
    if acc_error:
        return jsonify({"ok": False, "field": "account_number", "error": acc_error}), 400

    # ── Validasi account_name (nama pemilik rekening) ─────────────────────────
    if not account_name or len(account_name) < 2:
        return jsonify({"ok": False, "field": "account_name",
                        "error": "Nama pemilik rekening minimal 2 karakter."}), 400
    if len(account_name) > 150:
        return jsonify({"ok": False, "field": "account_name",
                        "error": "Nama pemilik terlalu panjang (maks 150 karakter)."}), 400

    # ── Validasi bank_branch (opsional) ──────────────────────────────────────
    if bank_branch and len(bank_branch) > 100:
        return jsonify({"ok": False, "field": "bank_branch",
                        "error": "Nama kota/cabang terlalu panjang (maks 100 karakter)."}), 400

    # ── Resolve account_type sesuai ENUM model ───────────────────────────────
    # ACCOUNT_TYPES = ("bank","gopay","ovo","dana","shopepay","bsi_mobile","other_ewallet")
    # Nilai "ewallet" tidak ada di ENUM — map ke nama spesifik atau "other_ewallet"
    _BANK_NAME_TO_TYPE = {
        "gopay":     "gopay",
        "ovo":       "ovo",
        "dana":      "dana",
        "shopeepay": "shopepay",
        "linkaja":   "other_ewallet",
    }
    resolved_type = _BANK_NAME_TO_TYPE.get(bank_name.lower(), "bank")

    try:
        # Ambil atau buat BankAccount
        bank = (
            BankAccount.query
            .filter_by(user_id=current_user.id, is_primary=True, deleted_at=None)
            .first()
        )
        if not bank:
            bank = (
                BankAccount.query
                .filter_by(user_id=current_user.id, deleted_at=None)
                .first()
            )

        if not bank:
            bank = BankAccount(
                user_id      = current_user.id,
                account_type = resolved_type,
                account_name = account_name,
                is_primary   = True,
            )
            db.session.add(bank)
        else:
            # Reset verifikasi jika nomor rekening berubah
            if bank.account_number != account_number:
                bank.is_verified    = False
                bank.verified_by    = None
                # verified_at SENGAJA tidak dihapus (state: perlu reverifikasi)
                bank.rejection_note = None   # nomor baru → reset catatan tolak
            bank.account_type = resolved_type

        bank.account_number = account_number[:50]
        bank.account_name   = account_name[:150]
        bank.bank_name      = bank_name[:100]
        bank.bank_branch    = bank_branch[:100] if bank_branch else None

        db.session.commit()

        current_app.logger.info(
            f"[profile_update_bank] user={current_user.id} "
            f"bank={bank_name} account=***{account_number[-4:]}"
        )
        return jsonify({"ok": True})

    except Exception as exc:
        db.session.rollback()
        current_app.logger.error(
            f"[profile_update_bank] ERROR user={current_user.id}: {exc}",
            exc_info=True,
        )
        return jsonify({"ok": False, "error": "Gagal menyimpan. Coba lagi."}), 500


# =============================================================================
#  POST /employee/profile/update-pico  → update akun Pico (self-assessment)
# =============================================================================

@employee_bp.route("/profile/update-pico", methods=["POST"])
@login_required
@role_required(ROLE_EMPLOYEE)
def profile_update_pico():
    """
    Upsert data akun Pico milik karyawan yang sedang login.
    Bisa diisi sendiri (self-assessment) maupun oleh manajer via endpoint terpisah.
    Body JSON: { pico_username, call_name, gender, height_cm, arm_length_cm, leg_length_cm, notes }
    Response : { ok: true } | { ok: false, error, field? }
    """
    data = request.get_json(silent=True) or {}

    pico_username = (data.get("pico_username") or "").strip()
    if not pico_username:
        return jsonify({"ok": False, "error": "Username Pico wajib diisi.", "field": "pico_username"}), 400
    if len(pico_username) > 100:
        return jsonify({"ok": False, "error": "Username Pico maksimal 100 karakter.", "field": "pico_username"}), 400

    call_name = (data.get("call_name") or "").strip() or None
    gender    = data.get("gender") or None
    if gender and gender not in ("male", "female", "other"):
        gender = None
    notes = (data.get("notes") or "").strip()[:500] or None

    def _to_dec(val, label, lo, hi):
        if val in (None, ""):
            return None, None
        try:
            v = float(val)
        except (ValueError, TypeError):
            return None, f"{label} harus berupa angka."
        if v <= 0:
            return None, None
        if not (lo <= v <= hi):
            return None, f"{label} harus antara {lo}–{hi} cm."
        return v, None

    height_cm,     err_h = _to_dec(data.get("height_cm"),     "Tinggi badan",  50,  250)
    arm_length_cm, err_a = _to_dec(data.get("arm_length_cm"), "Panjang lengan", 30, 150)
    leg_length_cm, err_l = _to_dec(data.get("leg_length_cm"), "Panjang kaki",  30,  150)

    if err_h:
        return jsonify({"ok": False, "error": err_h, "field": "height_cm"}), 400
    if err_a:
        return jsonify({"ok": False, "error": err_a, "field": "arm_length_cm"}), 400
    if err_l:
        return jsonify({"ok": False, "error": err_l, "field": "leg_length_cm"}), 400

    try:
        pa = current_user.pico_account

        if pa is None or pa.deleted_at is not None:
            # Cek duplikasi username
            conflict = PicoAccount.query.filter_by(pico_username=pico_username).first()
            if conflict:
                return jsonify({
                    "ok": False,
                    "error": f"Username Pico '{pico_username}' sudah terdaftar.",
                    "field": "pico_username",
                }), 409
            pa = PicoAccount(
                pico_username = pico_username,
                call_name     = call_name,
                user_id       = current_user.id,
                gender        = gender,
                height_cm     = height_cm,
                arm_length_cm = arm_length_cm,
                leg_length_cm = leg_length_cm,
                notes         = notes,
                status        = "active",
            )
            db.session.add(pa)
            write_audit("pico_account.create_self", table="pico_accounts", record_id=pa.id,
                        new_data={"pico_username": pico_username, "user_id": current_user.id})
        else:
            # Cek konflik username jika berubah
            if pico_username != pa.pico_username:
                conflict = PicoAccount.query.filter(
                    PicoAccount.pico_username == pico_username,
                    PicoAccount.id            != pa.id,
                ).first()
                if conflict:
                    return jsonify({
                        "ok": False,
                        "error": f"Username Pico '{pico_username}' sudah dipakai akun lain.",
                        "field": "pico_username",
                    }), 409
            old = {"pico_username": pa.pico_username}
            pa.pico_username  = pico_username
            pa.call_name      = call_name
            pa.gender         = gender
            pa.height_cm      = height_cm
            pa.arm_length_cm  = arm_length_cm
            pa.leg_length_cm  = leg_length_cm
            pa.notes          = notes
            write_audit("pico_account.update_self", table="pico_accounts", record_id=pa.id,
                        old_data=old, new_data={"pico_username": pa.pico_username})

        db.session.commit()
        return jsonify({"ok": True})

    except Exception as exc:
        db.session.rollback()
        current_app.logger.error(
            f"[profile_update_pico] ERROR user={current_user.id}: {exc}", exc_info=True
        )
        return jsonify({"ok": False, "error": "Gagal menyimpan. Coba lagi."}), 500


# =============================================================================
#  Blueprint: manager
# =============================================================================

manager_bp = Blueprint("manager", __name__, url_prefix="/manager")


@manager_bp.route("/dashboard")
@login_required
@role_required(ROLE_MANAGER)
def dashboard():
    today = today_wib()

    mgr_office_rows = UserOffice.query.filter_by(user_id=current_user.id).all()
    offices    = [uo.office for uo in mgr_office_rows]
    primary_uo = next((uo for uo in mgr_office_rows if uo.is_primary), None)
    office     = primary_uo.office if primary_uo else (offices[0] if offices else None)

    checkin_ctx = _build_checkin_status(current_user)

    employees    = User.query.filter_by(role=ROLE_EMPLOYEE, is_active=True, deleted_at=None).all()
    employee_ids = [e.id for e in employees]

    # ── Ambil semua log hari ini: gunakan shift_date untuk shift-aware,
    #    fallback ke work_date untuk log lama (shift_id IS NULL).
    logs_today = AttendanceLog.query.filter(
        AttendanceLog.user_id.in_(employee_ids),
        db.or_(
            AttendanceLog.shift_date == today,   # log shift-aware
            db.and_(
                AttendanceLog.shift_date == None,  # noqa: E711
                AttendanceLog.work_date  == today, # log era lama
            ),
        ),
    ).options(joinedload(AttendanceLog.shift)).all()

    # Index logs per (user_id, shift_id) — satu user bisa punya banyak log
    # (mis. shift_1 pagi + shift_2 sore). shift_id=None dikelompokkan terpisah.
    from collections import defaultdict
    logs_by_uid_shift: dict[tuple, AttendanceLog] = {}
    for lg in logs_today:
        key = (str(lg.user_id), str(lg.shift_id) if lg.shift_id else "__legacy__")
        logs_by_uid_shift[key] = lg

    primary_offices = {
        str(uo.user_id): uo.office
        for uo in UserOffice.query.filter(
            UserOffice.user_id.in_(employee_ids),
            UserOffice.is_primary == True,  # noqa: E712
        ).all()
    }

    # Resolve shift aktif per karyawan (untuk karyawan yang belum check-in)
    now_dt = now_wib()
    emp_shifts: dict[str, list[Shift]] = {}
    for emp in employees:
        shift = get_user_shift(emp, at=now_dt)
        emp_shifts[str(emp.id)] = [shift] if shift else []

    filter_office_id = request.args.get("office_id")

    # ── Bangun baris tabel per (karyawan × shift) ─────────────────────────────
    today_attendance = []
    for emp in employees:
        emp_office = primary_offices.get(str(emp.id))
        if filter_office_id and (not emp_office or str(emp_office.id) != filter_office_id):
            continue

        # Kumpulkan semua log karyawan ini hari ini
        emp_logs = [
            lg for (uid, _sid), lg in logs_by_uid_shift.items()
            if uid == str(emp.id)
        ]

        # DEDUP FIX: Buang log absent/legacy tanpa check_in_at jika sudah ada
        # log yang punya check_in_at (check-in aktual). Mencegah tampilan
        # "hadir + alpha" akibat legacy record (shift_id=NULL) yang tidak
        # ter-update saat karyawan check-in dengan shift system baru.
        if len(emp_logs) > 1:
            actual_checkin_logs = [lg for lg in emp_logs if lg.check_in_at is not None]
            if actual_checkin_logs:
                emp_logs = actual_checkin_logs

        if emp_logs:
            # Ada log → tampilkan satu baris per log (per shift)
            for lg in emp_logs:
                shift_obj   = lg.shift
                shift_label = shift_obj.type_label if shift_obj else "—"
                shift_type  = shift_obj.shift_type if shift_obj else "management"
                today_attendance.append({
                    "name":        emp.full_name,
                    "department":  emp.department or "—",
                    "office":      emp_office.name if emp_office else "—",
                    "shift_label": shift_label,
                    "shift_type":  shift_type,
                    "status":      lg.status,
                    "check_in":    lg.check_in_at.strftime("%H:%M")  if lg.check_in_at  else None,
                    "check_out":   lg.check_out_at.strftime("%H:%M") if lg.check_out_at else None,
                    "late_minutes": lg.late_minutes or 0,
                })
        else:
            # Belum ada log sama sekali → tampilkan sebagai "belum hadir"
            # per shift yang dijadwalkan hari ini
            shifts_today = emp_shifts.get(str(emp.id), [])
            if not shifts_today:
                # Karyawan tanpa shift config
                today_attendance.append({
                    "name":        emp.full_name,
                    "department":  emp.department or "—",
                    "office":      emp_office.name if emp_office else "—",
                    "shift_label": "—",
                    "shift_type":  "management",
                    "status":      "pending",
                    "check_in":    None,
                    "check_out":   None,
                    "late_minutes": 0,
                })
            else:
                for sh in shifts_today:
                    today_attendance.append({
                        "name":        emp.full_name,
                        "department":  emp.department or "—",
                        "office":      emp_office.name if emp_office else "—",
                        "shift_label": sh.type_label,
                        "shift_type":  sh.shift_type,
                        "status":      "pending",
                        "check_in":    None,
                        "check_out":   None,
                        "late_minutes": 0,
                    })

    # ── Stat cards: hitung unik per karyawan (bukan per baris shift) ──────────
    # Agar 1 karyawan yang hadir di 2 shift tidak dihitung 2×
    uid_statuses: dict[str, set] = defaultdict(set)
    for row in today_attendance:
        uid_statuses[row["name"]].add(row["status"])

    def _has(uid_set, *statuses):
        return any(s in uid_set for s in statuses)

    # Total karyawan unik (bukan baris)
    unique_employees = len(uid_statuses)
    # Hadir = pernah present/late di salah satu shift (tidak semua absent)
    stat_present = sum(1 for s in uid_statuses.values() if _has(s, "present", "late"))
    stat_late    = sum(1 for s in uid_statuses.values() if "late"      in s)
    stat_absent  = sum(1 for s in uid_statuses.values() if _has(s, "absent"))
    stat_izin    = sum(1 for s in uid_statuses.values() if "extra_off" in s)
    stat_sakit   = sum(1 for s in uid_statuses.values() if "sick"      in s)
    stat_pending = sum(1 for s in uid_statuses.values() if "pending"   in s and not _has(s, "present", "late", "extra_off", "sick", "day_off"))

    team_stats = {
        "total":   unique_employees,
        "present": stat_present,
        "late":    stat_late,
        "absent":  stat_absent,
        "izin":    stat_izin,
        "sakit":   stat_sakit,
        "pending": stat_pending,
    }

    # ── Stat per shift (untuk breakdown bawah stat cards) ────────────────────
    shift_breakdown = _build_shift_breakdown(today_attendance)

    pending_leave_objs = (
        LeaveRequest.query
        .filter(
            LeaveRequest.status  == "pending",
            LeaveRequest.user_id != current_user.id,
        )
        .order_by(LeaveRequest.created_at.asc())
        .limit(10)
        .all()
    )
    # ── type_label & date_label dihitung di sini karena LeaveRequest model
    # tidak memiliki properti tersebut (AttributeError jika dipanggil langsung).
    # Gunakan _() agar teks masuk ke katalog terjemahan Flask-Babel.
    _LEAVE_TYPE_LABELS = {
        "sick":      _("Sakit"),
        "day_off":   _("Izin"),
        "extra_off": _("Cuti"),
    }

    def _leave_date_label(lv) -> str:
        if lv.start_date == lv.end_date:
            return format_date_id(lv.start_date)
        return f"{format_date_id(lv.start_date)} – {format_date_id(lv.end_date)}"

    pending_leaves = [
        {
            "id":         leave.id,
            "name":       leave.user.full_name,
            "type_label": _LEAVE_TYPE_LABELS.get(leave.leave_type, leave.leave_type),
            "date_label": _leave_date_label(leave),
        }
        for leave in pending_leave_objs
    ]

    chart_data = {}  # "tren bulan ini" dihapus dari tampilan — kirim dict kosong agar template tidak error

    notifications = (
        Notification.query
        .filter_by(user_id=current_user.id, is_read=False)
        .order_by(Notification.created_at.desc())
        .limit(5)
        .all()
    )

    all_offices = Office.query.filter_by(is_active=True).all()

    return render_template(
        "manager/dashboard.html",
        greeting         = greeting_now(),
        today_label      = today_label(),
        office           = office,
        offices          = offices,
        team_stats       = team_stats,
        shift_breakdown  = shift_breakdown,
        today_attendance = today_attendance,
        pending_leaves   = pending_leaves,
        all_offices      = all_offices,
        filter_office_id = filter_office_id,
        chart_data       = chart_data,        # dict kosong — template tidak menampilkan section ini
        notifications    = notifications,
        **checkin_ctx,
    )


@manager_bp.route("/checkin", methods=["POST"])
@login_required
@role_required(ROLE_MANAGER)
def manager_checkin():
    data = request.get_json(silent=True) or {}
    lat  = data.get("lat")
    lng  = data.get("lng")

    if lat is None or lng is None:
        return jsonify({"status": "error", "message": _("Koordinat GPS tidak diterima.")}), 400

    all_active_offices = Office.query.filter_by(is_active=True).all()
    if not all_active_offices:
        return jsonify({"status": "error", "message": _("Belum ada kantor aktif yang terdaftar.")}), 400

    code, resp = _do_checkin(current_user, lat, lng, data.get("accuracy"), all_active_offices)
    return jsonify(resp), code


@manager_bp.route("/checkout", methods=["POST"])
@login_required
@role_required(ROLE_MANAGER)
def manager_checkout():
    data = request.get_json(silent=True) or {}
    lat  = data.get("lat")
    lng  = data.get("lng")

    if lat is None or lng is None:
        return jsonify({"status": "error", "message": _("Koordinat GPS tidak diterima.")}), 400

    code, resp = _do_checkout(current_user, lat, lng)
    return jsonify(resp), code


# =============================================================================
#  Manager — Employees
# =============================================================================

@manager_bp.route("/employees")
@login_required
@role_required(ROLE_MANAGER)
def employees():
    q     = request.args.get("q", "").strip()
    query = User.query.filter(User.deleted_at == None, User.role == ROLE_EMPLOYEE)   # noqa: E711
    if q:
        query = query.filter(
            (User.full_name.ilike(f"%{q}%")) |
            (User.email.ilike(f"%{q}%")) |
            (User.department.ilike(f"%{q}%"))
        )
    users            = query.order_by(User.full_name).all()
    all_offices      = Office.query.filter_by(is_active=True).all()
    all_departments  = Department.query.order_by(Department.name).all()
    departments_data = [{"id": d.id, "name": d.name} for d in all_departments]
    all_shifts_raw   = Shift.query.filter_by(is_active=True).order_by(Shift.shift_type).all()

    # ── Hitung rekening pending per karyawan (untuk badge di tabel) ──────────
    # pending = is_verified=False AND deleted_at IS NULL
    # (mencakup "belum", "perlu reverifikasi", dan "ditolak")
    from sqlalchemy import and_
    _pending_rows = (
        db.session.query(BankAccount.user_id, func.count(BankAccount.id))
        .filter(
            BankAccount.deleted_at  == None,   # noqa: E711
            BankAccount.is_verified == False,   # noqa: E712
        )
        .group_by(BankAccount.user_id)
        .all()
    )
    pending_bank_by_user = {uid: cnt for uid, cnt in _pending_rows}

    # shifts_flat: deduplicated per shift_type untuk auto-select by dept
    _SS_ORDER = ["management","shift_1","shift_2","shift_3","shift_4","shift_5","shift_6"]
    _ss_map   = {}
    for _s in all_shifts_raw:
        if _s.shift_type not in _ss_map:
            _ss_map[_s.shift_type] = {
                "id":         str(_s.id),
                "type":       _s.shift_type,
                "type_label": _s.type_label,
                "time_range": _s.time_range_label,
            }
    shifts_flat = [_ss_map[t] for t in _SS_ORDER if t in _ss_map]

    departments_data = [
        {"id": d.id, "name": d.name, "default_shift_type": d.default_shift_type or ""}
        for d in all_departments
    ]

    # total pending untuk tab badge
    pending_bank_total = sum(pending_bank_by_user.values())

    return render_template(
        "manager/employees.html",
        users                = users,
        all_offices          = all_offices,
        all_departments      = all_departments,
        departments_data     = departments_data,
        all_shifts           = all_shifts_raw,
        shifts_flat          = shifts_flat,
        search_q             = q,
        pending_bank_by_user = pending_bank_by_user,
        pending_bank_total   = pending_bank_total,
    )


@manager_bp.route("/employees", methods=["POST"])
@login_required
@role_required(ROLE_MANAGER)
def employee_create():
    data     = request.get_json(silent=True) or {}
    required = ["full_name", "email", "password", "office_id"]
    missing  = [k for k in required if not data.get(k)]
    if missing:
        return jsonify({"message": f"Field wajib: {', '.join(missing)}"}), 400
 
    email = data["email"].strip().lower()
    if User.query.filter_by(email=email).first():
        return jsonify({"message": "Email sudah terdaftar."}), 409
 
    primary_office = Office.query.get(data["office_id"])
    if not primary_office:
        return jsonify({"message": "Kantor tidak ditemukan."}), 400
 
    pico_username = (data.get("pico_username") or "").strip()
    if pico_username and PicoAccount.query.filter_by(pico_username=pico_username).first():
        return jsonify({"message": f"Username Pico '{pico_username}' sudah terdaftar."}), 409
 
    # Validasi department_id — wajib diisi
    dept_id = (data.get("department_id") or "").strip() or None
    if not dept_id:
        return jsonify({"message": "Departemen wajib dipilih."}), 400
    dept_obj = Department.query.get(dept_id)
    if not dept_obj:
        return jsonify({"message": "Departemen tidak ditemukan."}), 400

    user = User(
        full_name     = data["full_name"].strip(),
        email         = email,
        password_hash = generate_password_hash(data["password"]),
        role          = ROLE_EMPLOYEE,
        department_id = dept_obj.id,
        department    = dept_obj.name,   # sinkron kolom legacy
        phone         = (data.get("phone") or "").strip() or None,
        employee_code = (data.get("employee_code") or "").strip() or None,
        is_active     = True,
    )
    db.session.add(user)
    db.session.flush()
 
    for off in Office.query.filter_by(is_active=True).all():
        db.session.add(UserOffice(
            user_id     = user.id,
            office_id   = off.id,
            is_primary  = (off.id == primary_office.id),
            assigned_by = current_user.id,
        ))
 
    # Auto-assign WorkSchedule: prioritas (1) pilihan manager, (2) default dept, (3) management
    default_shift_id = data.get("shift_id") or None
    if not default_shift_id:
        # Resolusi berdasarkan default_shift_type departemen
        _default_type = dept_obj.default_shift_type if dept_obj else None
        if not _default_type:
            _default_type = "management"  # fallback universal

        default_shift = Shift.query.filter_by(
            office_id  = primary_office.id,
            shift_type = _default_type,
            is_active  = True,
        ).first()
        if not default_shift:
            default_shift = Shift.query.filter_by(
                shift_type = _default_type,
                is_active  = True,
            ).first()
        if not default_shift:
            default_shift = Shift.query.filter_by(
                office_id = primary_office.id,
                is_active = True,
            ).first()
        if default_shift:
            default_shift_id = default_shift.id
 
    if default_shift_id:
        db.session.add(WorkSchedule(
            user_id         = user.id,
            office_id       = primary_office.id,
            shift_id        = default_shift_id,
            work_days       = [1, 2, 3, 4, 5],
            day_off_day     = 6,
            effective_from  = today_wib(),
            effective_until = None,  # berlaku tanpa batas
            created_by      = current_user.id,
        ))
 
    if pico_username:
        def _to_decimal(val):
            if val in (None, ""):
                return None
            try:
                return float(val)
            except (ValueError, TypeError):
                return None
 
        db.session.add(PicoAccount(
            pico_username = pico_username,
            call_name     = (data.get("pico_call_name") or "").strip() or None,
            user_id       = user.id,
            gender        = data.get("pico_gender") or None,
            height_cm     = _to_decimal(data.get("pico_height_cm")),
            arm_length_cm = _to_decimal(data.get("pico_arm_length_cm")),
            leg_length_cm = _to_decimal(data.get("pico_leg_length_cm")),
            status        = "active",
        ))
 
    write_audit("user.create", table="users", record_id=user.id,
                new_data={"email": email, "role": ROLE_EMPLOYEE,
                          "auto_shift_id": default_shift_id})
    db.session.commit()
 
    return jsonify({
        "status":   "ok",
        "message":  f"Karyawan {user.full_name} berhasil ditambahkan.",
        "user_id":  user.id,
        "shift_assigned": default_shift_id is not None,  # info tambahan
    })


@manager_bp.route("/employees/<user_id>", methods=["PUT"])
@login_required
@role_required(ROLE_MANAGER)
def employee_update(user_id):
    """
    [BUG-7 FIX] Terima update dari JSON ATAU form data,
    dan berikan error message yang jelas jika tidak ada perubahan.
 
    Ganti route PUT /manager/employees/<user_id> dengan fungsi ini.
    """
    user = User.query.filter_by(id=user_id, deleted_at=None).first_or_404()
 
    # [BUG-7 FIX] Terima JSON atau form data
    if request.is_json:
        data = request.get_json(silent=True) or {}
    else:
        data = request.form.to_dict()
 
    if not data:
        return jsonify({"message": "Tidak ada data yang diterima. Pastikan Content-Type: application/json."}), 400
 
    old = {
        "full_name":     user.full_name,
        "department_id": user.department_id,
        "department":    user.department,
        "phone":         user.phone,
        "is_active":     user.is_active,
        "employee_code": user.employee_code,
    }
 
    changed = False
 
    if "full_name" in data:
        new_name = (data["full_name"] or "").strip()
        if not new_name:
            return jsonify({"message": "Nama lengkap tidak boleh kosong."}), 400
        if new_name != user.full_name:
            user.full_name = new_name
            changed = True
 
    if "department_id" in data:
        new_dept_id = (data["department_id"] or "").strip() or None
        if not new_dept_id:
            return jsonify({"message": "Departemen wajib dipilih."}), 400
        dept_obj = Department.query.get(new_dept_id)
        if not dept_obj:
            return jsonify({"message": "Departemen tidak ditemukan."}), 400
        if new_dept_id != user.department_id:
            user.department_id = dept_obj.id
            user.department    = dept_obj.name   # sinkron kolom legacy
            changed = True

            # ── Auto-apply shift default saat dept berubah ────────────────
            _new_type = dept_obj.default_shift_type
            if _new_type:
                _today = today_wib()
                _active_ws = WorkSchedule.query.filter(
                    WorkSchedule.user_id        == user.id,
                    WorkSchedule.effective_from <= _today,
                    db.or_(
                        WorkSchedule.effective_until == None,   # noqa: E711
                        WorkSchedule.effective_until >= _today,
                    ),
                ).order_by(WorkSchedule.effective_from.desc()).first()

                _cur_shift = (
                    Shift.query.get(_active_ws.shift_id)
                    if _active_ws and _active_ws.shift_id else None
                )
                _needs_update = (not _cur_shift or _cur_shift.shift_type != _new_type)

                if _needs_update:
                    _uo_for_shift = UserOffice.query.filter_by(
                        user_id=user.id, is_primary=True
                    ).first()
                    _office_id_for_shift = (
                        (_uo_for_shift.office_id if _uo_for_shift else None)
                        or (_active_ws.office_id if _active_ws else None)
                    )
                    # BUG-2 FIX: cari shift di office yang sama dulu, baru fallback global
                    _new_shift = None
                    if _office_id_for_shift:
                        _new_shift = Shift.query.filter_by(
                            office_id=_office_id_for_shift,
                            shift_type=_new_type,
                            is_active=True,
                        ).first()
                    if not _new_shift:
                        # Fallback: shift dengan tipe yang sama di office manapun
                        _new_shift = Shift.query.filter_by(
                            shift_type=_new_type, is_active=True
                        ).first()
                    if _new_shift:
                        if _active_ws:
                            _active_ws.effective_until = _today - timedelta(days=1)
                        if _office_id_for_shift:
                            db.session.add(WorkSchedule(
                                user_id         = user.id,
                                office_id       = _office_id_for_shift,
                                shift_id        = _new_shift.id,
                                work_days       = (
                                    _active_ws.work_days if _active_ws else [1,2,3,4,5]
                                ),
                                day_off_day     = (
                                    _active_ws.day_off_day if _active_ws else 6
                                ),
                                effective_from  = _today,
                                effective_until = None,
                                created_by      = current_user.id,
                            ))
                            current_app.logger.info(
                                f"[employee_update] auto-shift: {user.full_name} "
                                f"dept→{dept_obj.name} shift→{_new_type}"
                            )
 
    if "phone" in data:
        new_phone = (data["phone"] or "").strip() or None
        if new_phone != user.phone:
            user.phone = new_phone
            changed = True
 
    if "employee_code" in data:
        new_code = (data["employee_code"] or "").strip() or None
        if new_code != user.employee_code:
            user.employee_code = new_code
            changed = True
 
    if "is_active" in data:
        new_active = bool(data["is_active"])
        if new_active != user.is_active:
            user.is_active = new_active
            changed = True
 
    if not changed:
        return jsonify({"status": "ok", "message": "Tidak ada perubahan yang disimpan."}), 200
 
    user.updated_at = now_wib()
    write_audit("user.update", table="users", record_id=user.id,
                old_data=old,
                new_data={"full_name": user.full_name, "is_active": user.is_active,
                          "department": user.department, "phone": user.phone})
    db.session.commit()

    resp_body = {"status": "ok", "message": "Data karyawan berhasil diperbarui."}
    if "department_id" in data:
        _latest_shift = get_user_shift(user)
        if _latest_shift:
            resp_body["shift_updated"]   = True
            resp_body["new_shift_label"] = _latest_shift.type_label
    return jsonify(resp_body)


@manager_bp.route("/employees/<user_id>", methods=["DELETE"])
@login_required
@role_required(ROLE_MANAGER)
def employee_delete(user_id):
    user = User.query.filter_by(id=user_id, deleted_at=None).first_or_404()
    user.deleted_at = now_wib()
    user.is_active  = False
    write_audit("user.delete", table="users", record_id=user.id)
    db.session.commit()
    return jsonify({"status": "ok", "message": _("%(name)s telah dinonaktifkan.", name=user.full_name)})


@manager_bp.route("/employees/<user_id>/reset-password", methods=["POST"])
@login_required
@role_required(ROLE_MANAGER)
def employee_reset_password(user_id):
    user   = User.query.filter_by(id=user_id, deleted_at=None).first_or_404()
    data   = request.get_json(silent=True) or {}
    new_pw = data.get("new_password", "").strip()

    if len(new_pw) < 6:
        return jsonify({"message": _("Password minimal 6 karakter.")}), 400

    user.password_hash       = generate_password_hash(new_pw)
    user.password_changed_at = now_wib()
    write_audit("user.reset_password", table="users", record_id=user.id)
    db.session.commit()
    return jsonify({"status": "ok", "message": _("Password berhasil direset.")})


@manager_bp.route("/employees/<user_id>/detail")
@login_required
@role_required(ROLE_MANAGER)
@_csrf_exempt
def employee_detail(user_id):
    user = User.query.filter_by(id=user_id, deleted_at=None).first_or_404()

    uo = UserOffice.query.filter_by(user_id=user.id, is_primary=True).first()
    primary_office = {"id": uo.office.id, "name": uo.office.name} if (uo and uo.office) else None

    # Info shift aktif
    shift = get_user_shift(user)
    shift_info = {
        "id":         shift.id,
        "name":       shift.name,
        "type":       shift.shift_type,
        "type_label": shift.type_label,
        "time_range": shift.time_range_label,
        "cutoff":     shift.cutoff_label,
        "color_hex":  shift.color_hex,
    } if shift else None

    pa = user.pico_account
    pico_data = None
    if pa and pa.deleted_at is None:
        pico_data = {
            "id":            pa.id,
            "pico_username": pa.pico_username,
            "call_name":     pa.call_name,
            "gender":        pa.gender,
            "gender_label":  pa.gender_label,
            "height_cm":     float(pa.height_cm)     if pa.height_cm     else None,
            "arm_length_cm": float(pa.arm_length_cm) if pa.arm_length_cm else None,
            "leg_length_cm": float(pa.leg_length_cm) if pa.leg_length_cm else None,
            "notes":         pa.notes,
            "status":        pa.status,
            "status_label":  pa.status_label,
            "current_pico":  pa.current_pico.pico_number if pa.current_pico else None,
        }

    bank_accounts = [
        {
            "id":                   ba.id,
            "account_type":         ba.account_type,
            "type_label":           ba.type_label,
            "bank_name":            ba.bank_name,
            "account_number":       ba.account_number,
            "account_name":         ba.account_name,
            "is_primary":           ba.is_primary,
            "is_verified":          ba.is_verified,
            "masked_number":        ba.masked_number,
            "rejection_note":       ba.rejection_note,
            "verification_status":  ba.verification_status,
        }
        for ba in user.bank_accounts.filter_by(deleted_at=None)
            .order_by(BankAccount.is_primary.desc(), BankAccount.created_at.asc())
            .all()
    ]

    return jsonify({
        "user": {
            "id":            user.id,
            "full_name":     user.full_name,
            "email":         user.email,
            "employee_code": user.employee_code,
            "department":    user.department,
            "department_id":  user.department_id,
            "phone":         user.phone,
            "role":          user.role,
            "is_active":     user.is_active,
            "last_login_at": user.last_login_at.strftime("%d %b %Y %H:%M") if user.last_login_at else None,
            "created_at":    user.created_at.strftime("%d %b %Y") if user.created_at else None,
            "primary_office": primary_office,
        },
        "active_shift":  shift_info,
        "pico_account":  pico_data,
        "bank_accounts": bank_accounts,
    })


@manager_bp.route("/employees/<user_id>/pico", methods=["PUT"])
@login_required
@role_required(ROLE_MANAGER)
def employee_pico_update(user_id):
    user = User.query.filter_by(id=user_id, deleted_at=None).first_or_404()
    data = request.get_json(silent=True) or {}

    def _to_decimal(val):
        if val in (None, ""):
            return None
        try:
            v = float(val)
            return v if v > 0 else None
        except (ValueError, TypeError):
            return None

    pico_username = (data.get("pico_username") or "").strip()
    if not pico_username:
        return jsonify({"message": _("Username Pico wajib diisi.")}), 400

    gender = data.get("gender") or None
    if gender and gender not in ("male", "female", "other"):
        gender = None

    status = data.get("status", "active")
    if status not in ("active", "inactive", "resigned"):
        status = "active"

    pa = user.pico_account

    if pa is None or pa.deleted_at is not None:
        if PicoAccount.query.filter_by(pico_username=pico_username).first():
            return jsonify({"message": _("Username Pico '%(u)s' sudah terdaftar.", u=pico_username)}), 409
        pa = PicoAccount(
            pico_username = pico_username,
            call_name     = (data.get("call_name") or "").strip() or None,
            user_id       = user.id,
            gender        = gender,
            height_cm     = _to_decimal(data.get("height_cm")),
            arm_length_cm = _to_decimal(data.get("arm_length_cm")),
            leg_length_cm = _to_decimal(data.get("leg_length_cm")),
            notes         = (data.get("notes") or "").strip() or None,
            status        = status,
        )
        db.session.add(pa)
        write_audit("pico_account.create", table="pico_accounts", record_id=pa.id,
                    new_data={"pico_username": pico_username, "user_id": user.id})
        db.session.commit()
        return jsonify({"status": "ok", "message": _("Akun Pico berhasil dibuat.")})

    old = {"pico_username": pa.pico_username, "status": pa.status}

    if pico_username != pa.pico_username:
        conflict = PicoAccount.query.filter(
            PicoAccount.pico_username == pico_username,
            PicoAccount.id            != pa.id,
        ).first()
        if conflict:
            return jsonify({"message": _("Username Pico '%(u)s' sudah dipakai akun lain.", u=pico_username)}), 409
        pa.pico_username = pico_username

    if "call_name"     in data: pa.call_name     = (data["call_name"] or "").strip() or None
    if "gender"        in data: pa.gender         = gender
    if "height_cm"     in data: pa.height_cm      = _to_decimal(data["height_cm"])
    if "arm_length_cm" in data: pa.arm_length_cm  = _to_decimal(data["arm_length_cm"])
    if "leg_length_cm" in data: pa.leg_length_cm  = _to_decimal(data["leg_length_cm"])
    if "status"        in data: pa.status          = status
    if "notes"         in data: pa.notes           = (data["notes"] or "").strip() or None

    write_audit("pico_account.update", table="pico_accounts", record_id=pa.id,
                old_data=old, new_data={"pico_username": pa.pico_username, "status": pa.status})
    db.session.commit()
    return jsonify({"status": "ok", "message": _("Data Pico berhasil diperbarui.")})


# =============================================================================
#  Manager — Shift Assignment
# =============================================================================

@manager_bp.route("/employees/<user_id>/shift", methods=["PUT"])
@login_required
@role_required(ROLE_MANAGER)
def employee_shift_update(user_id):
    """
    Assign atau ganti shift untuk karyawan.
    Body JSON: { "shift_id": "<uuid>" }
    shift_id = null → hapus assignment shift (fallback ke management)
    """
    user = User.query.filter_by(id=user_id, deleted_at=None).first_or_404()
    data = request.get_json(silent=True) or {}

    shift_id = (data.get("shift_id") or "").strip() or None

    # Ambil WorkSchedule aktif
    today    = today_wib()
    schedule = WorkSchedule.query.filter(
        WorkSchedule.user_id        == user.id,
        WorkSchedule.effective_from <= today,
        db.or_(
            WorkSchedule.effective_until == None,   # noqa: E711
            WorkSchedule.effective_until >= today,
        ),
    ).order_by(WorkSchedule.effective_from.desc()).first()

    if not schedule:
        return jsonify({"message": _("Karyawan belum memiliki jadwal kerja aktif.")}), 404

    if shift_id:
        shift = Shift.query.filter_by(id=shift_id, is_active=True).first()
        if not shift:
            return jsonify({"message": _("Shift tidak ditemukan atau tidak aktif.")}), 404
        # Validasi office dihapus — perusahaan fleksibel antar gedung.

    old_shift_id    = schedule.shift_id
    schedule.shift_id = shift_id

    write_audit("work_schedule.shift_update", table="work_schedules", record_id=schedule.id,
                old_data={"shift_id": str(old_shift_id) if old_shift_id else None},
                new_data={"shift_id": shift_id})
    db.session.commit()

    new_shift = get_user_shift(user)
    return jsonify({
        "status":  "ok",
        "message": _("Shift %(name)s berhasil di-assign.", name=user.full_name),
        "active_shift": {
            "id":         new_shift.id,
            "name":       new_shift.name,
            "type_label": new_shift.type_label,
            "time_range": new_shift.time_range_label,
            "cutoff":     new_shift.cutoff_label,
        } if new_shift else None,
    })


@manager_bp.route("/shifts")
@login_required
@role_required(ROLE_MANAGER)
def shifts_list():
    """Daftar semua shift aktif per kantor."""
    office_id = request.args.get("office_id", "")
    q = Shift.query.filter_by(is_active=True)
    if office_id:
        q = q.filter_by(office_id=office_id)

    shifts = q.order_by(Shift.office_id, Shift.shift_type).all()
    rows = [
        {
            "id":                     s.id,
            "office_id":              s.office_id,
            "office_name":            s.office.name if s.office else None,
            "name":                   s.name,
            "shift_type":             s.shift_type,
            "type_label":             s.type_label,
            "time_range":             s.time_range_label,
            "cutoff":                 s.cutoff_label,
            "late_tolerance_minutes": s.late_tolerance_minutes,
            "crosses_midnight":       s.crosses_midnight,
            "color_hex":              s.color_hex,
        }
        for s in shifts
    ]
    return jsonify({"shifts": rows})


# =============================================================================
#  Helper: Reschedule APScheduler dari data DB
# =============================================================================

def reschedule_absent_jobs(app) -> bool:
    """
    Reload semua auto-absent jobs di APScheduler berdasarkan cutoff_time
    terbaru dari tabel `shifts`.

    Dipanggil setiap kali manager menyimpan perubahan jam shift.
    Mengembalikan True jika berhasil, False jika scheduler tidak tersedia.
    """
    try:
        scheduler = app.extensions.get("apscheduler")
        if scheduler is None:
            app.logger.warning("[reschedule] APScheduler tidak ditemukan di app.extensions.")
            return False

        from apscheduler.triggers.cron import CronTrigger

        # Ambil cutoff per shift_type — jika ada beberapa kantor, pakai yang paling awal
        shift_cutoffs: dict[str, dtime] = {}
        shifts = Shift.query.filter_by(is_active=True).all()
        for s in shifts:
            st = s.shift_type
            if st not in shift_cutoffs or s.cutoff_time < shift_cutoffs[st]:
                shift_cutoffs[st] = s.cutoff_time

        job_map = {
            "shift_3":    "auto_absent_shift_3",
            "shift_1":    "auto_absent_shift_1",
            "management": "auto_absent_management",
            "shift_4":    "auto_absent_shift_4",
            "shift_2":    "auto_absent_shift_2",
            "shift_5":    "auto_absent_shift_5",
            "shift_6":    "auto_absent_shift_6",
        }

        for shift_type, job_id in job_map.items():
            cutoff = shift_cutoffs.get(shift_type)
            if cutoff is None:
                continue
            job = scheduler.get_job(job_id)
            if job is None:
                app.logger.warning(f"[reschedule] Job '{job_id}' tidak ditemukan di scheduler.")
                continue
            scheduler.reschedule_job(job_id, trigger=CronTrigger(hour=cutoff.hour, minute=cutoff.minute))
            app.logger.info(f"[reschedule] Job '{job_id}' → {cutoff.hour:02d}:{cutoff.minute:02d} WIB")

        return True

    except Exception as exc:
        app.logger.error(f"[reschedule] Gagal memperbarui jadwal: {exc}")
        return False


# =============================================================================
#  Manager — Shift Master (Konfigurasi jam shift)
# =============================================================================

@manager_bp.route("/shifts/master")
@login_required
@role_required(ROLE_MANAGER)
def shift_master():
    """
    Konfigurasi jam shift — tampilan global (bukan per kantor).
    Satu kartu per shift_type; edit/delete memengaruhi semua kantor sekaligus.
 
    v4 fixes:
    - Dict shift kini menyertakan checkin_window_label, checkout_window_label,
      checkin_open_before_minutes, checkout_grace_minutes agar modal pre-fill benar.
    - Tampilan dikelompokkan per shift_type, bukan per office.
    - available_types dikirim agar modal "Tambah Shift" tahu tipe yang belum ada.
    """
    from .models import SHIFT_TYPES
 
    all_shifts = (
        Shift.query.filter_by(is_active=True)
        .order_by(Shift.shift_type, Shift.created_at)
        .all()
    )
 
    # Ambil satu Shift object per shift_type (global config)
    ORDER = ["shift_3", "shift_1", "management", "shift_4", "shift_2", "shift_5", "shift_6"]
    seen: dict = {}
    for s in all_shifts:
        if s.shift_type not in seen:
            seen[s.shift_type] = s
 
    unique_shifts = [seen[t] for t in ORDER if t in seen]
    available_types = [t for t in ORDER if t not in seen]
 
    TYPE_LABELS = {
        "management": "Kantor",
        "shift_1":    "Produksi 1",
        "shift_2":    "Produksi 2",
        "shift_3":    "Inventaris 1",
        "shift_4":    "Inventaris 2",
        "shift_5":    "Inventaris 3",
        "shift_6":    "Security",
    }
 
    shifts_data = []
    for s in unique_shifts:
        shifts_data.append({
            "id":                          str(s.id),
            "name":                        s.name,
            "shift_type":                  s.shift_type,
            "type_label":                  s.type_label,
            "work_start":                  s.work_start.strftime("%H:%M") if s.work_start else "",
            "work_end":                    s.work_end.strftime("%H:%M")   if s.work_end   else "",
            "cutoff_time":                 s.cutoff_time.strftime("%H:%M") if s.cutoff_time else "",
            "late_tolerance_minutes":      s.late_tolerance_minutes,
            "crosses_midnight":            s.crosses_midnight,
            # ── BUGFIX: dua field ini sebelumnya hilang → modal reset ke default ──
            "checkin_open_before_minutes": s.checkin_open_before_minutes or 120,
            "checkout_grace_minutes":      s.checkout_grace_minutes or 120,
            # ── BUGFIX: window labels sebelumnya tidak ada → blank di kartu ──────
            "checkin_window_label":        s.checkin_window_label,
            "checkout_window_label":       s.checkout_window_label,
            "color_hex":                   s.color_hex or "#4f6ef7",
            "is_active":                   s.is_active,
        })
 
    scheduler_info: dict = {}
    try:
        scheduler = current_app.extensions.get("apscheduler")
        if scheduler:
            for job_id in (
                "auto_absent_shift_3", "auto_absent_shift_1", "auto_absent_management",
                "auto_absent_shift_4", "auto_absent_shift_2", "auto_absent_shift_5",
                "auto_absent_shift_6",
            ):
                job = scheduler.get_job(job_id)
                if job and job.next_run_time:
                    fields = {f.name: f for f in job.trigger.fields}
                    h = str(fields["hour"])
                    m = str(fields["minute"]).zfill(2)
                    scheduler_info[job_id] = f"{h}:{m}"
    except Exception:
        pass
 
    return render_template(
        "manager/shift_master.html",
        shifts_data     = shifts_data,
        scheduler_info  = scheduler_info,
        available_types = available_types,
        type_label_map  = TYPE_LABELS,
    )


@manager_bp.route("/shifts/<shift_id>/detail")
@login_required
@role_required(ROLE_MANAGER)
def shift_detail(shift_id):
    """JSON detail satu shift — untuk pre-fill form edit."""
    s = Shift.query.filter_by(id=shift_id).first_or_404()
    return jsonify({
        "id":                     str(s.id),
        "name":                   s.name,
        "shift_type":             s.shift_type,
        "type_label":             s.type_label,
        "work_start":             s.work_start.strftime("%H:%M") if s.work_start else "",
        "work_end":               s.work_end.strftime("%H:%M")   if s.work_end   else "",
        "cutoff_time":            s.cutoff_time.strftime("%H:%M") if s.cutoff_time else "",
        "late_tolerance_minutes":        s.late_tolerance_minutes,
        "crosses_midnight":              s.crosses_midnight,
        "checkin_open_before_minutes":   s.checkin_open_before_minutes or 120,
        "checkout_grace_minutes":        s.checkout_grace_minutes or 120,
        "color_hex":                     s.color_hex or "#4f6ef7",
        "office_name":                   s.office.name if s.office else "—",
    })


@manager_bp.route("/shifts/<shift_id>", methods=["PUT"])
@login_required
@role_required(ROLE_MANAGER)
def shift_update(shift_id):
    """
    Update konfigurasi shift + reschedule APScheduler.
    Semua perubahan dipropagasi ke shift dengan shift_type yang sama di kantor lain.
    Response kini menyertakan checkin_window & checkout_window untuk update UI tanpa reload.
    """
    s    = Shift.query.filter_by(id=shift_id).first_or_404()
    data = request.get_json(silent=True) or {}
    errors = []
 
    def _parse_time(val: str, field: str):
        try:
            parts = (val or "").strip().split(":")
            return dtime(int(parts[0]), int(parts[1]))
        except Exception:
            errors.append(f"Format {field} tidak valid. Gunakan HH:MM.")
            return None
 
    work_start  = _parse_time(data.get("work_start",  ""), "Jam Mulai")
    work_end    = _parse_time(data.get("work_end",    ""), "Jam Selesai")
    cutoff_time = _parse_time(data.get("cutoff_time", ""), "Jam Cutoff")
 
    name = (data.get("name") or "").strip()
    if not name:
        errors.append("Nama shift wajib diisi.")
 
    # ── BUGFIX: parseInt("0") || 15 = 15 di JS — di sini kita validasi di server ──
    try:
        late_tol = int(data.get("late_tolerance_minutes", 15))
        if not (0 <= late_tol <= 120):
            errors.append("Toleransi harus antara 0–120 menit.")
    except (ValueError, TypeError):
        errors.append("Toleransi harus berupa angka.")
        late_tol = 15
 
    color_hex = (data.get("color_hex") or "#4f6ef7").strip()
    if not (color_hex.startswith("#") and len(color_hex) in (4, 7)):
        color_hex = "#4f6ef7"
 
    crosses_midnight = bool(data.get("crosses_midnight", False))
 
    try:
        open_before = int(data.get("checkin_open_before_minutes", 120))
        if not (0 <= open_before <= 480):
            errors.append("Buka check-in harus antara 0–480 menit.")
    except (ValueError, TypeError):
        open_before = 120
 
    try:
        checkout_grace = int(data.get("checkout_grace_minutes", 120))
        if not (0 <= checkout_grace <= 480):
            errors.append("Toleransi check-out harus antara 0–480 menit.")
    except (ValueError, TypeError):
        checkout_grace = 120
 
    if errors or not all([work_start, work_end, cutoff_time]):
        return jsonify({"message": " | ".join(errors) or "Data tidak lengkap."}), 400
 
    old_data = {
        "name":                          s.name,
        "work_start":                    s.work_start.strftime("%H:%M") if s.work_start else None,
        "work_end":                      s.work_end.strftime("%H:%M")   if s.work_end   else None,
        "cutoff_time":                   s.cutoff_time.strftime("%H:%M") if s.cutoff_time else None,
        "late_tolerance_minutes":        s.late_tolerance_minutes,
        "crosses_midnight":              s.crosses_midnight,
        "checkin_open_before_minutes":   s.checkin_open_before_minutes,
        "checkout_grace_minutes":        s.checkout_grace_minutes,
        "color_hex":                     s.color_hex,
    }
 
    def _apply(shift_obj):
        shift_obj.name                        = name
        shift_obj.work_start                  = work_start
        shift_obj.work_end                    = work_end
        shift_obj.cutoff_time                 = cutoff_time
        shift_obj.late_tolerance_minutes      = late_tol
        shift_obj.crosses_midnight            = crosses_midnight
        shift_obj.checkin_open_before_minutes = open_before
        shift_obj.checkout_grace_minutes      = checkout_grace
        shift_obj.color_hex                   = color_hex
 
    # Update shift target + semua shift_type yang sama di kantor lain
    _apply(s)
    for sibling in Shift.query.filter(
        Shift.shift_type == s.shift_type,
        Shift.id         != s.id,
        Shift.is_active  == True,       # noqa: E712
    ).all():
        _apply(sibling)
 
    write_audit(
        "shift.update",
        table     = "shifts",
        record_id = shift_id,
        old_data  = old_data,
        new_data  = {
            "name": name, "work_start": work_start.strftime("%H:%M"),
            "work_end": work_end.strftime("%H:%M"), "cutoff_time": cutoff_time.strftime("%H:%M"),
            "late_tolerance_minutes": late_tol, "crosses_midnight": crosses_midnight,
            "checkin_open_before_minutes": open_before, "checkout_grace_minutes": checkout_grace,
            "color_hex": color_hex,
        },
    )
    db.session.commit()
 
    rescheduled = reschedule_absent_jobs(current_app._get_current_object())
 
    # Hitung window labels untuk response (JS update UI tanpa reload)
    from datetime import timedelta as _td
    open_dt    = datetime.combine(datetime.today(), work_start) - _td(minutes=open_before)
    close_dt   = datetime.combine(datetime.today(), work_end)   + _td(minutes=checkout_grace)
    checkin_w  = f"{open_dt.strftime('%H:%M')} – {cutoff_time.strftime('%H:%M')}"
    close_str  = (f"+{close_dt.strftime('%H:%M')}" if crosses_midnight else close_dt.strftime('%H:%M'))
    checkout_w = f"{work_start.strftime('%H:%M')} – {close_str}"
 
    return jsonify({
        "status":          "ok",
        "message":         f"Shift '{name}' berhasil diperbarui.",
        "rescheduled":     rescheduled,
        "new_cutoff":      cutoff_time.strftime("%H:%M"),
        "checkin_window":  checkin_w,
        "checkout_window": checkout_w,
    })

@manager_bp.route("/shifts", methods=["POST"])
@login_required
@role_required(ROLE_MANAGER)
def shift_create():
    """
    Tambah shift baru (shift_type yang belum ada di sistem).
    Shift dibuat untuk SEMUA kantor aktif agar konfigurasi tetap global.
    """
    from .models import SHIFT_TYPES
    data   = request.get_json(silent=True) or {}
    errors = []
 
    shift_type = (data.get("shift_type") or "").strip()
    if shift_type not in SHIFT_TYPES:
        errors.append("Tipe shift tidak valid.")
    else:
        if Shift.query.filter_by(shift_type=shift_type, is_active=True).first():
            errors.append("Shift tipe ini sudah ada. Gunakan tombol Edit untuk mengubah.")
 
    def _parse_time(val: str, field: str):
        try:
            parts = (val or "").strip().split(":")
            return dtime(int(parts[0]), int(parts[1]))
        except Exception:
            errors.append(f"Format {field} tidak valid. Gunakan HH:MM.")
            return None
 
    work_start  = _parse_time(data.get("work_start",  ""), "Jam Mulai")
    work_end    = _parse_time(data.get("work_end",    ""), "Jam Selesai")
    cutoff_time = _parse_time(data.get("cutoff_time", ""), "Jam Cutoff")
 
    name = (data.get("name") or "").strip()
    if not name:
        errors.append("Nama shift wajib diisi.")
 
    try:
        late_tol = int(data.get("late_tolerance_minutes", 15))
        if not (0 <= late_tol <= 120):
            errors.append("Toleransi harus antara 0–120 menit.")
    except (ValueError, TypeError):
        late_tol = 15
 
    color_hex = (data.get("color_hex") or "#4f6ef7").strip()
    if not (color_hex.startswith("#") and len(color_hex) in (4, 7)):
        color_hex = "#4f6ef7"
 
    crosses_midnight = bool(data.get("crosses_midnight", False))
 
    try:
        open_before = int(data.get("checkin_open_before_minutes", 120))
        if not (0 <= open_before <= 480):
            errors.append("Buka check-in harus antara 0–480 menit.")
    except (ValueError, TypeError):
        open_before = 120
 
    try:
        checkout_grace = int(data.get("checkout_grace_minutes", 120))
        if not (0 <= checkout_grace <= 480):
            errors.append("Toleransi check-out harus antara 0–480 menit.")
    except (ValueError, TypeError):
        checkout_grace = 120
 
    if errors or not all([work_start, work_end, cutoff_time]):
        return jsonify({"message": " | ".join(errors) or "Data tidak lengkap."}), 400
 
    offices = Office.query.filter_by(is_active=True).all()
    if not offices:
        return jsonify({"message": "Tidak ada kantor aktif yang terdaftar."}), 400
 
    for office in offices:
        new_shift = Shift(
            office_id                   = office.id,
            name                        = name,
            shift_type                  = shift_type,
            work_start                  = work_start,
            work_end                    = work_end,
            cutoff_time                 = cutoff_time,
            late_tolerance_minutes      = late_tol,
            crosses_midnight            = crosses_midnight,
            checkin_open_before_minutes = open_before,
            checkout_grace_minutes      = checkout_grace,
            color_hex                   = color_hex,
            is_active                   = True,
        )
        db.session.add(new_shift)
 
    write_audit(
        "shift.create",
        table    = "shifts",
        new_data = {
            "shift_type": shift_type, "name": name,
            "work_start":  work_start.strftime("%H:%M"),
            "work_end":    work_end.strftime("%H:%M"),
            "cutoff_time": cutoff_time.strftime("%H:%M"),
            "late_tolerance_minutes": late_tol,
            "crosses_midnight": crosses_midnight,
        },
    )
    db.session.commit()
    reschedule_absent_jobs(current_app._get_current_object())
 
    return jsonify({"status": "ok", "message": f"Shift '{name}' berhasil ditambahkan."}), 201

 
@manager_bp.route("/shifts/<shift_id>", methods=["DELETE"])
@login_required
@role_required(ROLE_MANAGER)
def shift_delete(shift_id):
    """
    Soft-delete shift (is_active → False) untuk semua kantor dengan shift_type yang sama.
    Ditolak (409) jika masih ada karyawan aktif terjadwal dengan shift ini.
    """
    s = Shift.query.filter_by(id=shift_id, is_active=True).first_or_404()
 
    all_same = Shift.query.filter_by(shift_type=s.shift_type, is_active=True).all()
    same_ids = [sh.id for sh in all_same]
 
    # Tolak jika ada jadwal karyawan yang masih aktif
    today = today_wib()
    active_count = WorkSchedule.query.filter(
        WorkSchedule.shift_id.in_(same_ids),
        db.or_(
            WorkSchedule.effective_until == None,       # noqa: E711
            WorkSchedule.effective_until >= today,
        ),
    ).count()
 
    if active_count > 0:
        return jsonify({
            "message": (
                f"Tidak bisa menghapus: {active_count} karyawan masih terjadwal "
                f"menggunakan shift ini. Pindahkan jadwal mereka terlebih dahulu."
            )
        }), 409
 
    shift_name = s.name
    shift_type = s.shift_type
 
    for sh in all_same:
        sh.is_active = False
 
    write_audit(
        "shift.delete",
        table     = "shifts",
        record_id = shift_id,
        old_data  = {
            "shift_type": shift_type,
            "name":       shift_name,
        },
    )
    db.session.commit()
 
    # Hapus / pause job scheduler yang bersangkutan
    try:
        scheduler = current_app.extensions.get("apscheduler")
        if scheduler:
            job_id = f"auto_absent_{shift_type}"
            if scheduler.get_job(job_id):
                scheduler.remove_job(job_id)
                current_app.logger.info(f"[scheduler] Job '{job_id}' dihapus (shift deleted).")
    except Exception as exc:
        current_app.logger.warning(f"[scheduler] Gagal hapus job setelah delete shift: {exc}")
 
    return jsonify({"status": "ok", "message": f"Shift '{shift_name}' berhasil dihapus."})

# =============================================================================
#  Manager — Shift Schedule (Jadwal Shift)
# =============================================================================


@manager_bp.route("/shift-schedule")
@login_required
@role_required(ROLE_MANAGER)
def shift_schedule():
    """Halaman manajemen jadwal shift: rotasi 2 mingguan & tukar shift."""
    today_date = today_wib()

    employees = User.query.filter_by(
        role=ROLE_EMPLOYEE, is_active=True, deleted_at=None
    ).order_by(User.full_name).all()

    emp_data = []
    for emp in employees:
        uo     = UserOffice.query.filter_by(user_id=emp.id, is_primary=True).first()
        office = uo.office if uo else None
        shift  = get_user_shift(emp)

        # Schedule aktif
        schedule = WorkSchedule.query.filter(
            WorkSchedule.user_id        == emp.id,
            WorkSchedule.effective_from <= today_date,
            db.or_(
                WorkSchedule.effective_until == None,   # noqa: E711
                WorkSchedule.effective_until >= today_date,
            ),
        ).order_by(WorkSchedule.effective_from.desc()).first()

        # Schedule berikutnya (masa depan)
        upcoming = WorkSchedule.query.filter(
            WorkSchedule.user_id        == emp.id,
            WorkSchedule.effective_from >  today_date,
        ).order_by(WorkSchedule.effective_from.asc()).first()

        upcoming_shift = None
        if upcoming and upcoming.shift_id:
            upcoming_shift = Shift.query.filter_by(
                id=upcoming.shift_id, is_active=True
            ).first()

        emp_data.append({
            "id":          str(emp.id),
            "full_name":   emp.full_name,
            "initials":    emp.initials,
            "department":    (emp.department.name if hasattr(emp.department, "name") else emp.department) or "—",
            "department_id": str(emp.department_id) if emp.department_id else "",
            "office_id":     str(office.id)   if office else None,
            "office_name": office.name      if office else "—",
            "schedule_id": str(schedule.id) if schedule else None,
            # ISO strings untuk JavaScript
            "eff_from":    schedule.effective_from.isoformat()  if schedule else None,
            "eff_until":   schedule.effective_until.isoformat() if (schedule and schedule.effective_until) else None,
            # Label berbahasa Indonesia untuk tampilan tabel
            "eff_from_label":  format_date_id(schedule.effective_from)  if schedule else None,
            "eff_until_label": format_date_id(schedule.effective_until) if (schedule and schedule.effective_until) else None,
            "shift": {
                "id":              str(shift.id),
                "type":            shift.shift_type,
                "type_label":      shift.type_label,
                "time_range":      shift.time_range_label,
                "checkin_window":  shift.checkin_window_label,
                "checkout_window": shift.checkout_window_label,
                "color_hex":       shift.color_hex or "#4f6ef7",
            } if shift else None,
            "upcoming": {
                "eff_from_label": format_date_id(upcoming.effective_from),
                "eff_until_label": format_date_id(upcoming.effective_until) if upcoming.effective_until else None,
                "shift": {
                    "type_label": upcoming_shift.type_label,
                    "color_hex":  upcoming_shift.color_hex or "#4f6ef7",
                } if upcoming_shift else None,
            } if upcoming else None,
        })

    # Semua shift aktif, dikelompokkan per kantor (untuk dropdown)
    all_shifts       = Shift.query.filter_by(is_active=True)\
                            .order_by(Shift.office_id, Shift.shift_type).all()
    shifts_by_office = {}
    for s in all_shifts:
        oid = str(s.office_id)
        if oid not in shifts_by_office:
            shifts_by_office[oid] = {
                "office_name": s.office.name if s.office else "—",
                "shifts": [],
            }
        shifts_by_office[oid]["shifts"].append({
            "id":         str(s.id),
            "name":       s.name,
            "type":       s.shift_type,
            "type_label": s.type_label,
            "time_range": s.time_range_label,
            "color_hex":  s.color_hex or "#4f6ef7",
        })

    # shifts_flat: DEDUPLIKASI per shift_type — satu entri per jenis shift
    # DB menyimpan satu row per kantor, tapi dropdown hanya butuh satu per tipe
    _seen_types: dict = {}
    for s in all_shifts:
        if s.shift_type not in _seen_types:
            _seen_types[s.shift_type] = s
    shifts_flat = [
        {
            "id":         str(s.id),
            "name":       s.name,
            "type":       s.shift_type,
            "type_label": s.type_label,
            "time_range": s.time_range_label,
            "color_hex":  s.color_hex or "#4f6ef7",
        }
        for s in _seen_types.values()
    ]

    all_offices      = Office.query.filter_by(is_active=True).all()
    filter_office_id = request.args.get("office_id", "")

    all_offices_json = [
        {"id": str(o.id), "name": o.name}
        for o in all_offices
    ]

    all_departments      = Department.query.order_by(Department.name).all()
    all_departments_json = [
        {"id": str(d.id), "name": d.name}
        for d in all_departments
    ]

    return render_template(
        "manager/shift_schedule.html",
        emp_data             = emp_data,
        shifts_flat          = shifts_flat,
        shifts_by_office     = shifts_by_office,
        all_offices          = all_offices,
        all_offices_json     = all_offices_json,
        filter_office_id     = filter_office_id,
        all_departments      = all_departments,
        all_departments_json = all_departments_json,
    )


@manager_bp.route("/shift-schedule/set", methods=["POST"])
@login_required
@role_required(ROLE_MANAGER)
def shift_schedule_set():
    """
    Buat periode shift baru untuk satu karyawan.

    Body JSON:
      {
        "user_id":         "<uuid>",
        "shift_id":        "<uuid>",
        "effective_from":  "YYYY-MM-DD",
        "effective_until": "YYYY-MM-DD"   ← opsional, null = tanpa batas
      }

    Logika:
      1. Ambil WorkSchedule terbaru sebagai template (copy work_days, day_off_day, office_id).
      2. Potong atau hapus schedule yang tumpang-tindih dengan periode baru.
      3. Buat WorkSchedule baru dengan shift_id + periode yang diminta.
    """
    data = request.get_json(silent=True) or {}

    user_id         = (data.get("user_id")         or "").strip()
    shift_id        = (data.get("shift_id")        or "").strip()
    effective_from  =  data.get("effective_from")
    effective_until =  data.get("effective_until")

    if not all([user_id, shift_id, effective_from]):
        return jsonify({"message": _("user_id, shift_id, dan effective_from wajib diisi.")}), 400

    user  = User.query.filter_by(id=user_id,  deleted_at=None, is_active=True).first_or_404()
    shift = Shift.query.filter_by(id=shift_id, is_active=True).first_or_404()

    try:
        eff_from  = date.fromisoformat(effective_from)
        eff_until = date.fromisoformat(effective_until) if effective_until else None
    except ValueError:
        return jsonify({"message": _("Format tanggal tidak valid (YYYY-MM-DD).")}), 400

    if eff_until and eff_until < eff_from:
        return jsonify({"message": _("Tanggal selesai tidak boleh sebelum tanggal mulai.")}), 400

    # Ambil schedule terbaru sebagai template (work_days, day_off_day, office_id)
    base_sched = WorkSchedule.query.filter_by(user_id=user_id)\
                     .order_by(WorkSchedule.effective_from.desc()).first()

    if base_sched:
        # ── Karyawan sudah punya schedule: ambil template work_days & day_off ──
        # Validasi office dihapus — perusahaan fleksibel antar gedung,
        # shift boleh dari kantor manapun karena jam kerja identik.
        template_office_id = base_sched.office_id
        template_work_days = base_sched.work_days
        template_day_off   = base_sched.day_off_day
    else:
        # ── Karyawan baru / belum punya schedule sama sekali ─────────────────
        uo = UserOffice.query.filter_by(user_id=user_id, is_primary=True).first()
        if not uo:
            return jsonify({
                "message": _("Karyawan belum di-assign ke kantor manapun. "
                              "Assign kantor terlebih dahulu di menu Karyawan.")
            }), 400

        # Default template: Senin–Jumat (isoweekday 1–5), libur Sabtu (6)
        template_office_id = uo.office_id
        template_work_days = [1, 2, 3, 4, 5]
        template_day_off   = 6

    # Potong schedule yang tumpang-tindih dengan periode baru
    sentinel = eff_until or date(9999, 12, 31)
    overlaps = WorkSchedule.query.filter(
        WorkSchedule.user_id        == user_id,
        WorkSchedule.effective_from <= sentinel,
        db.or_(
            WorkSchedule.effective_until == None,   # noqa: E711
            WorkSchedule.effective_until >= eff_from,
        ),
    ).all()

    for ov in overlaps:
        if ov.effective_from < eff_from:
            # Potong: set effective_until = eff_from - 1 hari
            ov.effective_until = eff_from - timedelta(days=1)
        else:
            # Sepenuhnya di dalam range baru → hapus
            db.session.delete(ov)

    new_ws = WorkSchedule(
        user_id         = user_id,
        office_id       = template_office_id,
        shift_id        = shift_id,
        work_days       = template_work_days,
        day_off_day     = template_day_off,
        effective_from  = eff_from,
        effective_until = eff_until,
        created_by      = current_user.id,
    )
    db.session.add(new_ws)

    write_audit(
        "work_schedule.shift_period_create",
        table     = "work_schedules",
        record_id = new_ws.id,
        new_data  = {
            "user_id":         user_id,
            "shift_id":        shift_id,
            "effective_from":  effective_from,
            "effective_until": effective_until,
        },
    )
    db.session.commit()

    return jsonify({
        "status":  "ok",
        "message": _(
            "Jadwal shift %(name)s berhasil diatur.",
            name=user.full_name,
        ),
    })


@manager_bp.route("/shift-schedule/swap", methods=["POST"])
@login_required
@role_required(ROLE_MANAGER)
def shift_schedule_swap():
    """
    Tukar shift antara dua karyawan (sementara, dengan durasi, bukan permanen).

    Body JSON:
      {
        "user_id_a":     "<uuid>",
        "user_id_b":     "<uuid>",
        "swap_date":     "YYYY-MM-DD",   # tanggal mulai (default: hari ini)
        "duration_days": 1..7           # hari kerja (default: 1, maks: 7)
      }

    Pola kerja:
      • Buat WorkSchedule override untuk A (shift B, mulai swap_date s/d eff_until)
      • Buat WorkSchedule override untuk B (shift A, mulai swap_date s/d eff_until)
      • Setelah effective_until, override expire → jadwal kembali ke rotasi normal
        yang berlaku sesuai Assign Massal / Atur Periode.
      • Hanya Shift 1 dan Shift 2 Produksi yang mengikuti rotasi otomatis
        (ditentukan jadwal manajer, bukan oleh mekanisme swap ini).

    Validasi:
      • Keduanya harus karyawan aktif.
      • Keduanya harus punya WorkSchedule aktif di swap_date.
      • Shift keduanya harus berbeda.
    """
    data  = request.get_json(silent=True) or {}
    uid_a         = (data.get("user_id_a") or "").strip()
    uid_b         = (data.get("user_id_b") or "").strip()
    swap_date_s   = (data.get("swap_date") or "").strip()
    # Manajer juga bisa memilih durasi 1–7 hari kerja secara bebas.
    try:
        duration_days = max(1, min(7, int(data.get("duration_days", 1) or 1)))
    except (ValueError, TypeError):
        duration_days = 1

    if not uid_a or not uid_b:
        return jsonify({"message": _("user_id_a dan user_id_b wajib diisi.")}), 400
    if uid_a == uid_b:
        return jsonify({"message": _("Tidak bisa tukar shift dengan diri sendiri.")}), 400

    user_a = User.query.filter_by(id=uid_a, deleted_at=None, is_active=True).first_or_404()
    user_b = User.query.filter_by(id=uid_b, deleted_at=None, is_active=True).first_or_404()

    today_date = today_wib()

    try:
        swap_date = date.fromisoformat(swap_date_s) if swap_date_s else today_date
    except ValueError:
        swap_date = today_date

    if swap_date < today_date:
        return jsonify({"message": _("Tanggal mulai tidak boleh di masa lalu.")}), 400

    # ── Validasi dept rotation ────────────────────────────────────────────────
    _dept_a  = user_a.department_obj
    _dept_b  = user_b.department_obj
    _a_rot   = _dept_a and _dept_a.rotation_enabled and _dept_a.rotation_shift_a and _dept_a.rotation_shift_b
    _b_rot   = _dept_b and _dept_b.rotation_enabled and _dept_b.rotation_shift_a and _dept_b.rotation_shift_b
    if _a_rot or _b_rot:
        _aid = _dept_a.id if _dept_a else None
        _bid = _dept_b.id if _dept_b else None
        if _aid != _bid:
            return jsonify({
                "message": _(
                    "Tukar shift lintas departemen tidak diizinkan: "
                    "%(a)s (%(da)s) ↔ %(b)s (%(db)s). "
                    "Karyawan produksi/rotasi hanya bisa tukar dengan sesama departemen.",
                    a=user_a.full_name, da=(_dept_a.name if _dept_a else "—"),
                    b=user_b.full_name, db=(_dept_b.name if _dept_b else "—"),
                )
            }), 400

    def _active_sched_at(uid, on_date):
        return WorkSchedule.query.filter(
            WorkSchedule.user_id        == uid,
            WorkSchedule.effective_from <= on_date,
            db.or_(
                WorkSchedule.effective_until == None,   # noqa: E711
                WorkSchedule.effective_until >= on_date,
            ),
        ).order_by(WorkSchedule.effective_from.desc()).first()

    sched_a = _active_sched_at(uid_a, swap_date)
    sched_b = _active_sched_at(uid_b, swap_date)

    if not sched_a or not sched_b:
        return jsonify({"message": _("Salah satu karyawan tidak memiliki jadwal aktif di tanggal tersebut.")}), 404

    if sched_a.shift_id == sched_b.shift_id:
        return jsonify({"message": _("Kedua karyawan sudah berada di shift yang sama.")}), 400

    # Hitung effective_until
    def _add_work_days(start: date, n: int) -> date:
        if n <= 1:
            return start
        d, added = start, 0
        while added < (n - 1):
            d += timedelta(days=1)
            if d.weekday() < 5:
                added += 1
        return d

    eff_until = _add_work_days(swap_date, duration_days)

    old_a, old_b = sched_a.shift_id, sched_b.shift_id

    # Buat override sementara (bukan potong permanen)
    uo_a = UserOffice.query.filter_by(user_id=uid_a, is_primary=True).first()
    uo_b = UserOffice.query.filter_by(user_id=uid_b, is_primary=True).first()

    # FIX: Ambil work_days dari schedule aktif masing-masing karyawan di tanggal swap.
    # Normalisasi 0-indexed → 1-indexed untuk data lama yang mungkin sudah tersimpan salah.
    def _norm_work_days(sched) -> list:
        if sched and sched.work_days:
            wd = list(sched.work_days)
            if 0 in wd:
                wd = [d + 1 for d in wd]
            return wd
        return list(DEFAULT_WORK_DAYS)  # fallback: Senin–Sabtu [1,2,3,4,5,6]

    work_days_a = _norm_work_days(sched_a)
    work_days_b = _norm_work_days(sched_b)

    db.session.add(WorkSchedule(
        id              = str(__import__("uuid").uuid4()),
        user_id         = uid_a,
        office_id       = (uo_a.office_id if uo_a else None) or sched_a.office_id,
        shift_id        = old_b,          # A dapat shift B
        work_days       = work_days_a,
        day_off_day     = [],
        effective_from  = swap_date,
        effective_until = eff_until,
        note            = f"[MGR-SWAP {duration_days}d] ↔ {user_b.full_name} — {swap_date.isoformat()}",
        created_by      = current_user.id,
    ))
    db.session.add(WorkSchedule(
        id              = str(__import__("uuid").uuid4()),
        user_id         = uid_b,
        office_id       = (uo_b.office_id if uo_b else None) or sched_b.office_id,
        shift_id        = old_a,          # B dapat shift A
        work_days       = work_days_b,
        day_off_day     = [],
        effective_from  = swap_date,
        effective_until = eff_until,
        note            = f"[MGR-SWAP {duration_days}d] ↔ {user_a.full_name} — {swap_date.isoformat()}",
        created_by      = current_user.id,
    ))

    write_audit(
        "work_schedule.shift_swap_temp",
        table     = "work_schedules",
        record_id = sched_a.id,
        old_data  = {"user_a_shift": str(old_a) if old_a else None,
                     "user_b_shift": str(old_b) if old_b else None},
        new_data  = {"user_a_shift": str(old_b) if old_b else None,
                     "user_b_shift": str(old_a) if old_a else None,
                     "swap_date":    swap_date.isoformat(),
                     "eff_until":    eff_until.isoformat(),
                     "duration_days": duration_days,
                     "swapped_with": uid_b},
    )
    db.session.commit()

    dur_label = f"{duration_days} hari kerja" if duration_days > 1 else "1 hari"
    return jsonify({
        "status":  "ok",
        "message": _(
            "Shift %(a)s ↔ %(b)s ditukar selama %(dur)s mulai %(tgl)s. "
            "Jadwal kembali otomatis setelah masa tukar selesai.",
            a=user_a.full_name, b=user_b.full_name,
            dur=dur_label, tgl=swap_date.isoformat(),
        ),
        "user_a": {"id": uid_a},
        "user_b": {"id": uid_b},
        "swap_date":    swap_date.isoformat(),
        "eff_until":    eff_until.isoformat(),
        "duration_days": duration_days,
    })


@manager_bp.route("/shift-schedule/bulk-set", methods=["POST"])
@login_required
@role_required(ROLE_MANAGER)
def shift_schedule_bulk_set():
    """
    Assign shift ke banyak karyawan sekaligus (bulk).

    Body JSON:
      {
        "user_ids":        ["<uuid>", ...],
        "shift_id":        "<uuid>",
        "effective_from":  "YYYY-MM-DD",
        "effective_until": "YYYY-MM-DD" | null
      }

    Logika per karyawan identik dengan shift_schedule_set(),
    termasuk fallback untuk karyawan yang belum punya WorkSchedule.

    Returns:
      { "status", "message", "success": N, "skipped": N, "errors": [...] }
    """
    data = request.get_json(silent=True) or {}

    user_ids        = data.get("user_ids") or []
    shift_id        = (data.get("shift_id") or "").strip()
    effective_from  = data.get("effective_from")
    effective_until = data.get("effective_until")

    # ── Validasi input dasar ──────────────────────────────────────────────
    if not user_ids or not isinstance(user_ids, list):
        return jsonify({"message": _("user_ids wajib berupa list dan tidak boleh kosong.")}), 400
    if len(user_ids) > 500:
        return jsonify({"message": _("Maksimal 500 karyawan per request.")}), 400
    if not shift_id:
        return jsonify({"message": _("shift_id wajib diisi.")}), 400
    if not effective_from:
        return jsonify({"message": _("effective_from wajib diisi.")}), 400

    try:
        eff_from  = date.fromisoformat(effective_from)
        eff_until = date.fromisoformat(effective_until) if effective_until else None
    except ValueError:
        return jsonify({"message": _("Format tanggal tidak valid (YYYY-MM-DD).")}), 400

    if eff_until and eff_until < eff_from:
        return jsonify({"message": _("Tanggal selesai tidak boleh sebelum tanggal mulai.")}), 400

    # ── Validasi shift ────────────────────────────────────────────────────
    shift = Shift.query.filter_by(id=shift_id, is_active=True).first()
    if not shift:
        return jsonify({"message": _("Shift tidak ditemukan atau tidak aktif.")}), 404

    # ── Proses per karyawan ───────────────────────────────────────────────
    success_count = 0
    skipped_count = 0
    errors        = []
    sentinel      = eff_until or date(9999, 12, 31)

    for uid in user_ids:
        uid = (uid or "").strip()
        if not uid:
            skipped_count += 1
            continue

        user = User.query.filter_by(
            id=uid, role=ROLE_EMPLOYEE, is_active=True, deleted_at=None
        ).first()
        if not user:
            skipped_count += 1
            errors.append(f"[{uid}] Karyawan tidak ditemukan / tidak aktif.")
            continue

        # Resolusi template (sama persis dengan shift_schedule_set)
        base_sched = WorkSchedule.query.filter_by(user_id=uid)\
                         .order_by(WorkSchedule.effective_from.desc()).first()

        if base_sched:
            # Validasi office dihapus — perusahaan fleksibel antar gedung.
            template_office_id = base_sched.office_id
            template_work_days = base_sched.work_days
            template_day_off   = base_sched.day_off_day
        else:
            uo = UserOffice.query.filter_by(user_id=uid, is_primary=True).first()
            if not uo:
                skipped_count += 1
                errors.append(f"[{user.full_name}] Belum di-assign ke kantor manapun.")
                continue
            template_office_id = uo.office_id
            template_work_days = [1, 2, 3, 4, 5]
            template_day_off   = 6

        try:
            # Potong / hapus schedule yang tumpang-tindih
            overlaps = WorkSchedule.query.filter(
                WorkSchedule.user_id        == uid,
                WorkSchedule.effective_from <= sentinel,
                db.or_(
                    WorkSchedule.effective_until == None,   # noqa: E711
                    WorkSchedule.effective_until >= eff_from,
                ),
            ).all()

            for ov in overlaps:
                if ov.effective_from < eff_from:
                    ov.effective_until = eff_from - timedelta(days=1)
                else:
                    db.session.delete(ov)

            db.session.add(WorkSchedule(
                user_id         = uid,
                office_id       = template_office_id,
                shift_id        = shift_id,
                work_days       = template_work_days,
                day_off_day     = template_day_off,
                effective_from  = eff_from,
                effective_until = eff_until,
                created_by      = current_user.id,
            ))
            success_count += 1

        except Exception as exc:
            db.session.rollback()
            errors.append(f"[{user.full_name}] Error: {exc}")
            continue

    # ── Commit ────────────────────────────────────────────────────────────
    if success_count:
        try:
            db.session.commit()
            write_audit(
                "work_schedule.bulk_shift_assign",
                table    = "work_schedules",
                new_data = {
                    "shift_id":        shift_id,
                    "shift_type":      shift.shift_type,
                    "effective_from":  effective_from,
                    "effective_until": effective_until,
                    "user_count":      success_count,
                    "user_ids":        user_ids[:50],
                },
            )
        except Exception as exc:
            db.session.rollback()
            return jsonify({
                "status":  "error",
                "message": f"Commit gagal: {exc}",
                "success": 0,
                "skipped": skipped_count,
                "errors":  errors,
            }), 500

    if success_count == 0:
        return jsonify({
            "status":  "error",
            "message": _("Tidak ada karyawan yang berhasil di-assign."),
            "success": 0,
            "skipped": skipped_count,
            "errors":  errors[:20],
        }), 400

    msg = _(
        "%(n)s karyawan berhasil di-assign ke shift %(shift)s.",
        n=success_count, shift=shift.type_label,
    )
    if skipped_count:
        msg += " " + _("%(n)s karyawan dilewati.", n=skipped_count)

    return jsonify({
        "status":  "ok",
        "message": msg,
        "success": success_count,
        "skipped": skipped_count,
        "errors":  errors[:20],
    })

# =============================================================================
#  Manager — Leaves
# =============================================================================

@manager_bp.route("/leaves")
@login_required
@role_required(ROLE_MANAGER)
def leaves():
    my_leave_requests = (
        LeaveRequest.query
        .filter_by(user_id=current_user.id)
        .order_by(LeaveRequest.created_at.desc())
        .all()
    )
    leave_list = (
        LeaveRequest.query
        .filter(LeaveRequest.user_id != current_user.id)
        .order_by(LeaveRequest.created_at.desc())
        .all()
    )
    return render_template(
        "manager/leaves.html",
        my_leave_requests = my_leave_requests,
        leave_list        = leave_list,
    )


@manager_bp.route("/leaves/<leave_id>/approve", methods=["POST"])
@login_required
@role_required(ROLE_MANAGER)
def leave_approve(leave_id):
    req  = LeaveRequest.query.filter_by(id=leave_id, status="pending").first_or_404()
    data = request.get_json(silent=True) or {}

    if str(req.user_id) == str(current_user.id):
        return jsonify({"message": _("Anda tidak dapat menyetujui pengajuan izin milik sendiri.")}), 403

    req.status       = "approved"
    req.reviewed_by  = current_user.id
    req.reviewed_at  = now_wib()
    req.manager_note = (data.get("note") or "").strip() or None

    attend_status = {"sick": "sick", "day_off": "day_off", "extra_off": "extra_off"}.get(req.leave_type, "day_off")

    # Resolve shift user untuk menyimpan shift_id + shift_date
    req_user      = User.query.get(req.user_id)
    user_office   = UserOffice.query.filter_by(user_id=req.user_id, is_primary=True).first()

    for delta in range(req.total_days):
        work_date   = req.start_date + timedelta(days=delta)
        # Coba resolve shift — pakai tanggal izin sebagai acuan
        shift       = get_user_shift(req_user) if req_user else None

        existing = AttendanceLog.query.filter_by(user_id=req.user_id, work_date=work_date).first()
        if existing:
            existing.status           = attend_status
            existing.leave_request_id = req.id
        else:
            if user_office:
                db.session.add(AttendanceLog(
                    user_id          = req.user_id,
                    office_id        = user_office.office_id,
                    shift_id         = shift.id if shift else None,
                    work_date        = work_date,
                    shift_date       = work_date,
                    status           = attend_status,
                    leave_request_id = req.id,
                    source           = "system",
                ))

    write_audit("leave.approve", table="leave_requests", record_id=req.id)
    db.session.commit()
    return jsonify({"status": "ok", "message": _("Pengajuan izin disetujui.")})


@manager_bp.route("/leaves/<leave_id>/reject", methods=["POST"])
@login_required
@role_required(ROLE_MANAGER)
def leave_reject(leave_id):
    req  = LeaveRequest.query.filter_by(id=leave_id, status="pending").first_or_404()
    data = request.get_json(silent=True) or {}
    note = (data.get("note") or "").strip()

    if str(req.user_id) == str(current_user.id):
        return jsonify({"message": _("Anda tidak dapat menolak pengajuan izin milik sendiri.")}), 403
    if not note:
        return jsonify({"message": _("Alasan penolakan wajib diisi.")}), 400

    req.status       = "rejected"
    req.reviewed_by  = current_user.id
    req.reviewed_at  = now_wib()
    req.manager_note = note

    write_audit("leave.reject", table="leave_requests", record_id=req.id, new_data={"note": note})
    db.session.commit()
    return jsonify({"status": "ok", "message": _("Pengajuan izin ditolak.")})


@manager_bp.route("/leaves", methods=["POST"])
@login_required
@role_required(ROLE_MANAGER)
def manager_leave_submit():
    data       = request.get_json(silent=True) or {}
    leave_type = data.get("leave_type", "")

    if leave_type not in ("sick", "day_off", "extra_off"):
        return jsonify({"message": _("Jenis izin tidak valid.")}), 400

    try:
        start = date.fromisoformat(data["start_date"])
        end   = date.fromisoformat(data["end_date"])
    except (KeyError, ValueError):
        return jsonify({"message": _("Tanggal tidak valid.")}), 400

    if end < start:
        return jsonify({"message": _("Tanggal selesai harus setelah tanggal mulai.")}), 400

    overlap = LeaveRequest.query.filter(
        LeaveRequest.user_id    == current_user.id,
        LeaveRequest.status.in_(["pending", "approved"]),
        LeaveRequest.start_date <= end,
        LeaveRequest.end_date   >= start,
    ).first()
    if overlap:
        return jsonify({"message": _("Sudah ada pengajuan izin di tanggal tersebut.")}), 409

    total_days = (end - start).days + 1
    req = LeaveRequest(
        user_id    = current_user.id,
        leave_type = leave_type,
        start_date = start,
        end_date   = end,
        total_days = total_days,
        reason     = (data.get("reason") or "").strip() or None,
        status     = "pending",
    )
    db.session.add(req)
    write_audit("leave.submit", table="leave_requests", record_id=req.id,
                new_data={"leave_type": leave_type, "start_date": str(start), "end_date": str(end), "role": "manager"})
    db.session.commit()

    return jsonify({"status": "ok", "message": _("Pengajuan izin berhasil dikirim.")})


@manager_bp.route("/leaves/<leave_id>/cancel", methods=["POST"])
@login_required
@role_required(ROLE_MANAGER)
def manager_leave_cancel(leave_id):
    req = LeaveRequest.query.filter_by(
        id=leave_id, user_id=current_user.id, status="pending"
    ).first_or_404()

    req.status = "cancelled"
    write_audit("leave.cancel", table="leave_requests", record_id=req.id,
                new_data={"role": "manager"})
    db.session.commit()

    return jsonify({"status": "ok", "message": _("Pengajuan dibatalkan.")})


# =============================================================================
#  Manager — Corrections  (FIXED — semua bug diperbaiki)
# =============================================================================

def _dayoff_to_dict(d):
    return {
        "id":           d.id,
        "date":         str(d.date),
        "name":         d.name,
        "dayoff_type":  d.dayoff_type if hasattr(d, "dayoff_type") else "perusahaan",
        "applies_to":   d.applies_to,
        "office_id":    d.office_id,
        "scope_label":  (_("Semua Karyawan") if d.applies_to == "all"
                         else (d.office.name if d.office else "—")),
        "note":         d.note or "",
        "declarer":     (d.declarer.full_name if d.declarer else ""),
    }

@manager_bp.route("/company-calendar")
@login_required
@role_required(ROLE_MANAGER)
def company_calendar():
    """
    Halaman Kalender Perusahaan — menggantikan /company-dayoffs lama.
    Mengirim SEMUA dayoff (tahun sekarang ± 1) agar JS bisa render bebas.
    """
    current_year = today_wib().year
    all_offices  = Office.query.filter_by(is_active=True).order_by(Office.name).all()
 
    year_from = current_year - 1
    year_to   = current_year + 2
 
    dayoffs = (
        CompanyDayOff.query
        .filter(
            db.extract("year", CompanyDayOff.date) >= year_from,
            db.extract("year", CompanyDayOff.date) <= year_to,
        )
        .order_by(CompanyDayOff.date.asc())
        .all()
    )
 
    dayoffs_json = json.dumps([_dayoff_to_dict(d) for d in dayoffs],
                              ensure_ascii=False)
 
    today_str = today_wib().isoformat()
 
    return render_template(
        "manager/company_calendar.html",
        all_offices     = all_offices,
        dayoffs_json    = dayoffs_json,
        selected_year   = current_year,
        available_years = list(range(year_from, year_to + 1)),
        today_str       = today_str,
    )
 
 
# ── Backward-compat redirect /manager/company-dayoffs → /manager/kalender ────
@manager_bp.route("/company-dayoffs")
@login_required
@role_required(ROLE_MANAGER)
def company_dayoffs():
    from flask import redirect, url_for
    return redirect(url_for("manager.company_calendar"))
 
 
# ── POST /manager/company-dayoffs  (create — tidak berubah, tambah dayoff_type) ──
@manager_bp.route("/company-dayoffs", methods=["POST"])
@login_required
@role_required(ROLE_MANAGER)
def company_dayoffs_create():
    data        = request.get_json(silent=True) or {}
    name        = (data.get("name") or "").strip()
    dates_raw   = data.get("dates") or []
    applies_to  = data.get("applies_to", "all")
    office_id   = (data.get("office_id") or "").strip() or None
    note        = (data.get("note") or "").strip() or None
    dayoff_type = (data.get("dayoff_type") or "perusahaan").strip()
 
    VALID_TYPES = ("nasional", "bersama", "mingguan", "perusahaan")
 
    if not name:
        return jsonify({"message": _("Nama hari libur wajib diisi.")}), 400
    if not dates_raw:
        return jsonify({"message": _("Pilih minimal satu tanggal.")}), 400
    if applies_to not in ("all", "office"):
        return jsonify({"message": _("applies_to tidak valid.")}), 400
    if dayoff_type not in VALID_TYPES:
        dayoff_type = "perusahaan"
    if applies_to == "office":
        if not office_id:
            return jsonify({"message": _("Pilih kantor untuk libur per-kantor.")}), 400
        if not Office.query.get(office_id):
            return jsonify({"message": _("Kantor tidak ditemukan.")}), 400
 
    created_objs = []
    skipped      = []
    for ds in dates_raw:
        try:
            d = date.fromisoformat(ds)
        except ValueError:
            continue
        if CompanyDayOff.query.filter(
            CompanyDayOff.date       == d,
            CompanyDayOff.applies_to == applies_to,
            CompanyDayOff.office_id  == office_id,
        ).first():
            skipped.append(ds)
            continue
        obj = CompanyDayOff(
            date        = d,
            name        = name,
            applies_to  = applies_to,
            dayoff_type = dayoff_type,
            office_id   = office_id if applies_to == "office" else None,
            declared_by = current_user.id,
            note        = note,
        )
        db.session.add(obj)
        created_objs.append(obj)
 
    if not created_objs:
        return jsonify({"message": _("Semua tanggal yang dipilih sudah terdaftar.")}), 409
 
    for obj in created_objs:
        _apply_company_dayoff_to_attendance(obj.date, applies_to, office_id)
 
    write_audit("company_dayoff.create", table="company_day_offs",
                new_data={"name": name, "dates": [str(o.date) for o in created_objs],
                          "applies_to": applies_to, "dayoff_type": dayoff_type})
    db.session.commit()
 
    msg = _("%(n)s hari libur berhasil ditambahkan.", n=len(created_objs))
    if skipped:
        msg += " " + _("%(n)s tanggal dilewati (sudah ada).", n=len(skipped))
 
    return jsonify({
        "status":  "ok",
        "message": msg,
        "created": [str(o.date) for o in created_objs],
        # Kirim back objek baru agar FE bisa update state tanpa reload
        "dayoffs": [_dayoff_to_dict(o) for o in created_objs],
    })
 
 
# ── DELETE /manager/company-dayoffs/<id>  (validasi deadline hari H) ──────────
@manager_bp.route("/company-dayoffs/<dayoff_id>", methods=["DELETE"])
@login_required
@role_required(ROLE_MANAGER)
def company_dayoffs_delete(dayoff_id):
    dayoff = CompanyDayOff.query.get_or_404(dayoff_id)
 
    # Batas: hanya boleh hapus s.d. hari H (tanggal libur itu sendiri)
    today = today_wib()
    if dayoff.date < today:
        return jsonify({
            "message": _("Tidak dapat menghapus — hari libur ini sudah lewat (%(d)s).",
                         d=str(dayoff.date))
        }), 403
 
    _revert_company_dayoff_attendance(dayoff)
    write_audit("company_dayoff.delete", table="company_day_offs", record_id=dayoff.id,
                old_data={"name": dayoff.name, "date": str(dayoff.date)})
    db.session.delete(dayoff)
    db.session.commit()
    return jsonify({"status": "ok", "message": _("Hari libur berhasil dihapus.")})
 
 
# ── PUT /manager/company-dayoffs/<id>  (validasi deadline hari H) ─────────────
@manager_bp.route("/company-dayoffs/<dayoff_id>", methods=["PUT"])
@login_required
@role_required(ROLE_MANAGER)
def company_dayoffs_update(dayoff_id):
    dayoff = CompanyDayOff.query.get_or_404(dayoff_id)
 
    # Batas: hanya boleh edit s.d. hari H (tanggal libur itu sendiri)
    today = today_wib()
    if dayoff.date < today:
        return jsonify({
            "message": _("Tidak dapat mengedit — hari libur ini sudah lewat (%(d)s).",
                         d=str(dayoff.date))
        }), 403
 
    data = request.get_json(silent=True) or {}
    name = (data.get("name") or "").strip()
 
    if not name:
        return jsonify({"message": _("Nama hari libur wajib diisi.")}), 400
 
    dayoff.name = name
    dayoff.note = (data.get("note") or "").strip() or None
    write_audit("company_dayoff.update", table="company_day_offs", record_id=dayoff.id,
                new_data={"name": dayoff.name})
    db.session.commit()
 
    return jsonify({
        "status":  "ok",
        "message": _("Hari libur diperbarui."),
        # Kembalikan objek terupdate agar FE update state tanpa reload
        "dayoff":  _dayoff_to_dict(dayoff),
    })


# =============================================================================
#  Manager — Corrections  (FIXED — semua bug diperbaiki)
# =============================================================================

@manager_bp.route("/corrections")
@login_required
@role_required(ROLE_MANAGER)
def corrections():
    """
    [BUG-10 FIX] Tambah server-side paginasi + filter action_type.
    [SEARCH-FIX] Tambah server-side filter by user name (search param).
    """
    page     = max(1, int(request.args.get("page", 1)))
    per_page = min(100, max(10, int(request.args.get("per_page", 50))))
    action   = request.args.get("action",    "").strip()
    search   = request.args.get("search",    "").strip()  # [SEARCH-FIX] filter nama karyawan
    uid      = request.args.get("user_id",   "").strip()  # advanced filter
    dfrom    = request.args.get("date_from", "").strip()
    dto      = request.args.get("date_to",   "").strip()

    q = (
        AttendanceCorrection.query
        .join(AttendanceLog, AttendanceCorrection.attendance_id == AttendanceLog.id)
        .join(User, AttendanceLog.user_id == User.id)
    )

    # [SEARCH-FIX] Filter nama karyawan (server-side, partial match)
    if search:
        q = q.filter(User.full_name.ilike(f"%{search}%"))

    # Filter user_id dari advanced filter
    if uid:
        q = q.filter(AttendanceLog.user_id == uid)

    # Filter rentang tanggal dari advanced filter
    if dfrom:
        try:
            q = q.filter(AttendanceCorrection.created_at >= date.fromisoformat(dfrom))
        except ValueError:
            pass
    if dto:
        try:
            q = q.filter(
                AttendanceCorrection.created_at < (
                    datetime.combine(date.fromisoformat(dto), dtime(0, 0)) + timedelta(days=1)
                )
            )
        except ValueError:
            pass

    # Server-side filter action type
    if action == "delete":
        q = q.filter(
            db.or_(
                AttendanceCorrection.reason.like("[DELETE]%"),
                AttendanceCorrection.reason.like("[BULK%"),
            )
        )
    elif action == "merge":
        q = q.filter(AttendanceCorrection.reason.like("[MERGE%"))
    elif action == "manual":
        q = q.filter(
            db.or_(
                AttendanceCorrection.reason.like("[MANUAL%"),
                AttendanceCorrection.reason.like("[BUAT%"),
            )
        )
    elif action == "correction":
        q = q.filter(
            ~AttendanceCorrection.reason.like("[DELETE]%"),
            ~AttendanceCorrection.reason.like("[MERGE%"),
            ~AttendanceCorrection.reason.like("[BULK%"),
            ~AttendanceCorrection.reason.like("[MANUAL%"),
            ~AttendanceCorrection.reason.like("[BUAT%"),
        )
    # action == "" → semua (default)

    paginated = (
        q.order_by(AttendanceCorrection.created_at.desc())
         .paginate(page=page, per_page=per_page, error_out=False)
    )

    employees = User.query.filter_by(
        role=ROLE_EMPLOYEE, is_active=True, deleted_at=None
    ).order_by(User.full_name).all()

    def _fmt_time(dt):
        return dt.strftime("%H:%M") if dt else "—"

    history = []
    for c in paginated.items:
        lg  = c.attendance_log
        if not lg:
            continue
        usr = lg.user
        history.append({
            "log_id":         lg.id,
            "employee":       usr.full_name if usr else "—",
            "dept":           (usr.department or "") if usr else "",
            "work_date":      str(lg.shift_date or lg.work_date),
            "old_in":         _fmt_time(c.old_check_in_at),
            "old_out":        _fmt_time(c.old_check_out_at),
            "old_status":     c.old_status or "",
            "new_in":         _fmt_time(c.new_check_in_at),
            "new_out":        _fmt_time(c.new_check_out_at),
            "new_status":     c.new_status or "",
            "current_status": lg.status or "",
            "action_type":    _classify_action(c.reason),
            "corrector":      c.corrector.full_name if c.corrector else "—",
        })

    return render_template(
        "manager/corrections.html",
        corrections    = history,
        employees      = employees,
        pagination     = paginated,
        current_action = action,
        current_search = search,   # [SEARCH-FIX] dikirim ke template untuk pre-fill input
    )


# ─────────────────────────────────────────────────────────────────────────────
# HELPER: Validasi waktu terhadap window shift
# ─────────────────────────────────────────────────────────────────────────────
def _validate_shift_window(shift, new_check_in: str | None, new_check_out: str | None) -> str | None:
    """
    Validasi bahwa new_check_in dan/atau new_check_out berada di dalam window
    yang diizinkan untuk shift tersebut.

    Kembalikan string pesan error jika tidak valid, atau None jika valid / tidak ada shift.

    Window check-in  : work_start − checkin_open_before_minutes  …  cutoff_time
    Window check-out : work_start  …  work_end + checkout_grace_minutes
                       (untuk crosses_midnight: menerima >= work_start ATAU <= work_end+grace mod 24h)
    """
    if not shift:
        return None

    if new_check_in:
        try:
            h, m      = map(int, new_check_in.split(":"))
            entered   = h * 60 + m
            open_min  = (shift.work_start.hour * 60 + shift.work_start.minute
                         - (shift.checkin_open_before_minutes or 120))
            if open_min < 0:
                open_min += 24 * 60
            cutoff_min = shift.cutoff_time.hour * 60 + shift.cutoff_time.minute
            if not (open_min <= entered <= cutoff_min):
                open_str   = f"{open_min // 60:02d}:{open_min % 60:02d}"
                cutoff_str = shift.cutoff_time.strftime("%H:%M")
                return (
                    f"Jam check-in {new_check_in} di luar window shift "
                    f"{shift.type_label} ({open_str}–{cutoff_str}). "
                    f"Shift ini: {shift.work_start.strftime('%H:%M')}–{shift.work_end.strftime('%H:%M')}."
                )
        except (ValueError, TypeError, AttributeError):
            pass  # biarkan backend melanjutkan jika parse gagal

    if new_check_out:
        try:
            h, m      = map(int, new_check_out.split(":"))
            entered   = h * 60 + m
            grace     = shift.checkout_grace_minutes or 120
            ws_min    = shift.work_start.hour * 60 + shift.work_start.minute
            we_min    = shift.work_end.hour * 60 + shift.work_end.minute

            if not shift.crosses_midnight:
                close_min = we_min + grace
                if close_min >= 24 * 60:
                    close_min -= 24 * 60
                valid = ws_min <= entered <= close_min
            else:
                # Shift malam: valid jika >= work_start (hari shift)
                # ATAU <= work_end + grace (dini hari berikutnya)
                we_plus_grace = we_min + grace
                if we_plus_grace >= 24 * 60:
                    we_plus_grace -= 24 * 60
                valid = (entered >= ws_min) or (entered <= we_plus_grace)

            if not valid:
                we_plus   = we_min + grace
                close_str = (f"+{we_plus % (24*60) // 60:02d}:{we_plus % (24*60) % 60:02d}"
                             if shift.crosses_midnight
                             else f"{(we_plus % (24*60)) // 60:02d}:{(we_plus % (24*60)) % 60:02d}")
                return (
                    f"Jam check-out {new_check_out} di luar window shift "
                    f"{shift.type_label} ({shift.work_start.strftime('%H:%M')}–{close_str}). "
                    f"Shift ini: {shift.work_start.strftime('%H:%M')}–{shift.work_end.strftime('%H:%M')}."
                )
        except (ValueError, TypeError, AttributeError):
            pass

    return None


@manager_bp.route("/corrections", methods=["POST"])
@login_required
@role_required(ROLE_MANAGER)
def correction_submit():
    """
    [BUG-1 FIX] Gunakan (log.shift_date or log.work_date) sbg effective_date
                saat datetime.combine — penting untuk shift malam.
    [BUG-8 FIX] Deteksi crosses_midnight pada working_minutes:
                jika check_out < check_in, tambah +1 hari ke check_out.
    [SHIFT-VALID] Tolak koreksi yang waktunya di luar window shift.
    """
    data          = request.get_json(silent=True) or {}
    attendance_id = data.get("attendance_id")
    reason        = (data.get("reason") or "").strip()

    if not attendance_id:
        return jsonify({"message": _("attendance_id wajib diisi.")}), 400
    if not reason:
        return jsonify({"message": _("Alasan koreksi wajib diisi.")}), 400

    log = AttendanceLog.query.get(attendance_id)
    if not log:
        return jsonify({"message": _("Data absensi tidak ditemukan.")}), 404

    # [SHIFT-VALID] Validasi waktu terhadap window shift SEBELUM memodifikasi data
    window_err = _validate_shift_window(
        log.shift,
        data.get("new_check_in")  or None,
        data.get("new_check_out") or None,
    )
    if window_err:
        return jsonify({"message": window_err}), 400

    correction = AttendanceCorrection(
        attendance_id    = log.id,
        corrected_by     = current_user.id,
        old_check_in_at  = log.check_in_at,
        old_check_out_at = log.check_out_at,
        old_status       = log.status,
        reason           = reason,
    )

    tz = ZoneInfo(log.office.timezone if log.office else "Asia/Jakarta")

    # [BUG-1 FIX] Gunakan effective_date (shift_date jika ada, fallback work_date)
    effective_date = log.shift_date or log.work_date

    if data.get("new_check_in"):
        h, m = map(int, data["new_check_in"].split(":"))
        log.check_in_at = datetime.combine(effective_date, dtime(h, m)).replace(tzinfo=tz)
        correction.new_check_in_at = log.check_in_at

    if data.get("new_check_out"):
        h, m = map(int, data["new_check_out"].split(":"))
        check_out_dt = datetime.combine(effective_date, dtime(h, m)).replace(tzinfo=tz)

        # [BUG-8 FIX] Untuk shift malam (crosses_midnight):
        # jika check_out < check_in, shift selesai keesokan harinya
        if log.check_in_at and check_out_dt < log.check_in_at:
            check_out_dt += timedelta(days=1)

        log.check_out_at = check_out_dt
        correction.new_check_out_at = log.check_out_at

    if data.get("new_status"):
        valid_statuses = ["present", "late", "absent", "day_off", "extra_off", "sick", "remote"]
        if data["new_status"] not in valid_statuses:
            return jsonify({"message": _("Status tidak valid.")}), 400
        log.status            = data["new_status"]
        correction.new_status = log.status

    # [BUG-8 FIX] working_minutes aman: check_out sudah +1 hari jika perlu
    if log.check_in_at and log.check_out_at:
        delta = log.check_out_at - log.check_in_at
        if delta.total_seconds() > 0:
            log.working_minutes = int(delta.total_seconds() / 60)
        # jika negatif (data rusak di DB), jangan simpan nilai negatif
        else:
            log.working_minutes = None

    # [BUG-LATE-RECALC FIX] Recalculate late_minutes setelah check_in_at dikoreksi.
    # Nilai GPS lama di DB diganti berdasarkan check_in_at baru vs work_start shift.
    if log.status == "late" and log.check_in_at:
        if log.shift:
            log.late_minutes = log.shift.late_minutes_for(log.check_in_at)
        elif log.office:
            tz_recalc = ZoneInfo(log.office.timezone or "Asia/Jakarta")
            work_start_dt = datetime.combine(
                effective_date, log.office.work_start
            ).replace(tzinfo=tz_recalc)
            log.late_minutes = max(
                0, int((log.check_in_at - work_start_dt).total_seconds() / 60)
            )
        else:
            log.late_minutes = 0
    elif log.status != "late":
        # Status dikoreksi ke non-late → hapus menit terlambat
        log.late_minutes = 0

    log.source = "correction"

    db.session.add(correction)
    write_audit("attendance.correction", table="attendance_logs", record_id=log.id,
                old_data={
                    "status":       correction.old_status,
                    "check_in_at":  correction.old_check_in_at.isoformat()  if correction.old_check_in_at  else None,
                    "check_out_at": correction.old_check_out_at.isoformat() if correction.old_check_out_at else None,
                },
                new_data={"status": log.status, "reason": reason})
    db.session.commit()

    return jsonify({"status": "ok", "message": _("Koreksi absensi berhasil disimpan.")})

# Route baru untuk mendeteksi dan mengisi absensi yang hilang

@manager_bp.route("/corrections/missing-dates")
@login_required
@role_required(ROLE_MANAGER)
def corrections_missing_dates():
    """
    Deteksi karyawan yang tidak punya log absensi di hari kerja tertentu.
    Berguna untuk menemukan absensi yang hilang.
    """
    user_id_str = request.args.get("user_id", "").strip()
    date_from = request.args.get("date_from", "").strip()
    date_to = request.args.get("date_to", "").strip()

    if not date_from or not date_to:
        return jsonify({"message": "date_from dan date_to wajib diisi."}), 400

    try:
        d_from = date.fromisoformat(date_from)
        d_to = date.fromisoformat(date_to)
    except ValueError:
        return jsonify({"message": "Format tanggal tidak valid."}), 400

    if (d_to - d_from).days > 31:
        return jsonify({"message": "Range maksimal 31 hari."}), 400

    q = User.query.filter_by(
        role=ROLE_EMPLOYEE,
        is_active=True,
        deleted_at=None
    )

    if user_id_str:
        q = q.filter_by(id=user_id_str)

    employees = q.all()

    missing = []
    all_dates = [
        d_from + timedelta(days=i)
        for i in range((d_to - d_from).days + 1)
    ]

    for emp in employees:
        if emp.created_at:
            created_date = (
                emp.created_at.date()
                if not emp.created_at.tzinfo
                else emp.created_at.astimezone(WIB).date()
            )
        else:
            created_date = d_from

        logs = AttendanceLog.query.filter(
            AttendanceLog.user_id == emp.id,
            db.or_(
                db.and_(
                    AttendanceLog.shift_date.isnot(None),
                    AttendanceLog.shift_date >= d_from,
                    AttendanceLog.shift_date <= d_to,
                ),
                db.and_(
                    AttendanceLog.shift_date.is_(None),
                    AttendanceLog.work_date >= d_from,
                    AttendanceLog.work_date <= d_to,
                ),
            ),
        ).all()

        logged_dates = set()

        for lg in logs:
            eff = lg.shift_date or lg.work_date
            if lg.source != "deleted":
                logged_dates.add(eff)

        emp_office_ids = [
            uo.office_id
            for uo in UserOffice.query.filter_by(user_id=emp.id).all()
        ]

        company_dayoffs = set(
            do.date
            for do in CompanyDayOff.query.filter(
                CompanyDayOff.date.between(d_from, d_to),
                db.or_(
                    CompanyDayOff.applies_to == "all",
                    CompanyDayOff.office_id.in_(emp_office_ids),
                ),
            ).all()
        )

        for d in all_dates:
            if d < created_date:
                continue

            if d in logged_dates:
                continue

            if d in company_dayoffs:
                continue

            if d.isoweekday() > 5:
                continue

            missing.append({
                "user_id": emp.id,
                "full_name": emp.full_name,
                "date": d.isoformat(),
                "day_name": DAYS_ID[d.weekday()],
            })

    return jsonify({
        "missing": missing,
        "total": len(missing),
        "range": {
            "from": date_from,
            "to": date_to
        },
    })

@manager_bp.route("/attendance-log")
@login_required
@role_required(ROLE_MANAGER)
def attendance_log_lookup():
     
    user_id_str = request.args.get("user_id", "").strip()
    date_str    = request.args.get("date",    "").strip()
 
    if not user_id_str or not date_str:
        return jsonify({"message": "Parameter user_id dan date wajib diisi."}), 400
 
    try:
        work_date = date.fromisoformat(date_str)
    except ValueError:
        return jsonify({"message": "Format tanggal tidak valid. Gunakan YYYY-MM-DD."}), 400
 
    user = User.query.filter_by(id=user_id_str, role=ROLE_EMPLOYEE, deleted_at=None).first()
    if not user:
        return jsonify({"message": "Karyawan tidak ditemukan."}), 404
 
    # [BUG-2 FIX] Sertakan created_at user di response — frontend pakai ini
    # sebagai petunjuk, BUKAN backend yang memblokir.
    user_created_date = None
    if user.created_at:
        user_created_date = (
            user.created_at.date() if not user.created_at.tzinfo
            else user.created_at.astimezone(WIB).date()
        ).isoformat()
 
    # Resolve shift info
    shift       = get_user_shift(user)
    office_data = {}
    if shift:
        office_data = {
            "work_start":           shift.work_start.strftime("%H:%M"),
            "work_end":             shift.work_end.strftime("%H:%M"),
            "late_tolerance":       shift.late_tolerance_minutes,
            "office_name":          shift.office.name if shift.office else None,
            "shift_type":           shift.shift_type,
            "shift_label":          shift.type_label,
            "cutoff":               shift.cutoff_label,
            # Window params untuk validasi di frontend & backend
            "checkin_open_before":  shift.checkin_open_before_minutes,
            "checkout_grace":       shift.checkout_grace_minutes,
            "crosses_midnight":     shift.crosses_midnight,
        }
    else:
        user_office = UserOffice.query.filter_by(user_id=user_id_str, is_primary=True).first()
        if user_office and user_office.office:
            o = user_office.office
            office_data = {
                "work_start":          o.work_start.strftime("%H:%M"),
                "work_end":            o.work_end.strftime("%H:%M"),
                "late_tolerance":      o.late_tolerance_minutes,
                "office_name":         o.name,
                "shift_type":          None,
                "shift_label":         None,
                "cutoff":              None,
                "checkin_open_before": None,
                "checkout_grace":      None,
                "crosses_midnight":    False,
            }
 
    candidate_logs = AttendanceLog.query.filter(
        AttendanceLog.user_id == user_id_str,
        db.or_(
            db.and_(
                AttendanceLog.shift_date != None,
                AttendanceLog.shift_date == work_date,
            ),
            db.and_(
                AttendanceLog.shift_date == None,
                AttendanceLog.work_date  == work_date,
            ),
        ),
    ).order_by(AttendanceLog.created_at.desc()).all()
 
    if not candidate_logs:
        return jsonify({
            "message":          f"Data absensi {user.full_name} pada {work_date.strftime('%d/%m/%Y')} tidak ditemukan.",
            "no_log":           True,
            "user_created_at":  user_created_date,   # [BUG-2 FIX]
            "allow_before_creation": True,            # [BUG-2 FIX] Manager selalu boleh koreksi
            **office_data,
        }), 404
 
    active_logs  = [lg for lg in candidate_logs if lg.source != "deleted"]
    deleted_logs = [lg for lg in candidate_logs if lg.source == "deleted"]
 
    if active_logs:
        candidate_logs = active_logs
    else:
        log = deleted_logs[0]
        return jsonify({
            "id":            log.id,
            "check_in":      log.check_in_at.strftime("%H:%M")  if log.check_in_at  else None,
            "check_out":     log.check_out_at.strftime("%H:%M") if log.check_out_at else None,
            "status":        log.status,
            "status_label":  log.status_label,
            "work_date":     str(log.work_date),
            "shift_date":    str(log.shift_date) if log.shift_date else None,
            "shift_type":    log.shift.shift_type if log.shift else None,
            "shift_label":   log.shift.type_label if log.shift else None,
            "source":        "deleted",
            "siblings":      [],
            "user_created_at": user_created_date,  # [BUG-2 FIX]
            "allow_before_creation": True,
            **office_data,
        })
 
    def _log_prio(lg):
        src_score    = 0 if (lg.source or "") == "system" else 1
        status_score = 0 if lg.status == "absent" else 1
        ts           = lg.created_at.timestamp() if lg.created_at else 0
        return (src_score, status_score, ts)
 
    log      = max(candidate_logs, key=_log_prio)
    siblings = [s for s in candidate_logs if s.id != log.id]
    tz_str   = office_data.get("office_name", "Asia/Jakarta") or "Asia/Jakarta"
 
    return jsonify({
        "id":            log.id,
        "check_in":      log.check_in_at.strftime("%H:%M")  if log.check_in_at  else None,
        "check_out":     log.check_out_at.strftime("%H:%M") if log.check_out_at else None,
        "status":        log.status,
        "status_label":  log.status_label,
        "work_date":     str(log.work_date),
        "shift_date":    str(log.shift_date) if log.shift_date else None,
        "shift_type":    log.shift.shift_type if log.shift else None,
        "shift_label":   log.shift.type_label if log.shift else None,
        "siblings":      [_serialize_log(s, tz_str) for s in siblings],
        "user_created_at": user_created_date,  # [BUG-2 FIX]
        "allow_before_creation": True,
        **office_data,
    })


@manager_bp.route("/corrections/create-log", methods=["POST"])
@login_required
@role_required(ROLE_MANAGER)
def correction_create_log():
    """
    [BUG-2 FIX] Duplikat check menggunakan shift_date OR work_date.
    [BUG-8 FIX] working_minutes handles crosses_midnight dengan benar.
    [LEAVE-FIX] check-in tidak wajib untuk status absent/sick/day_off/extra_off.
    [SHIFT-VALID] Tolak koreksi yang waktunya di luar window shift.
    """
    # Status yang tidak memerlukan jam check-in (absen/sakit/izin/libur)
    NO_CHECKIN_STATUSES = {"absent", "sick", "day_off", "extra_off"}

    data     = request.get_json(silent=True) or {}
    user_id  = (data.get("user_id")   or "").strip()
    date_str = (data.get("work_date") or "").strip()
    check_in = (data.get("check_in")  or "").strip()
    reason   = (data.get("reason")    or "").strip()

    if not user_id:
        return jsonify({"message": _("user_id wajib diisi.")}), 400
    if not date_str:
        return jsonify({"message": _("work_date wajib diisi.")}), 400
    if not reason:
        return jsonify({"message": _("Alasan wajib diisi.")}), 400

    try:
        work_date = date.fromisoformat(date_str)
    except ValueError:
        return jsonify({"message": _("Format tanggal tidak valid.")}), 400

    new_status = data.get("status", "present")
    if new_status not in ["present", "late", "absent", "day_off", "extra_off", "sick", "remote"]:
        return jsonify({"message": _("Status tidak valid.")}), 400

    # [LEAVE-FIX] Wajib check-in hanya untuk status hadir/terlambat/remote
    if not check_in and new_status not in NO_CHECKIN_STATUSES:
        return jsonify({"message": _("Jam check-in wajib diisi.")}), 400

    user = User.query.filter_by(id=user_id, role=ROLE_EMPLOYEE, deleted_at=None).first()
    if not user:
        return jsonify({"message": _("Karyawan tidak ditemukan.")}), 404

    # [BUG-2 FIX] Duplikat check: shift_date OR work_date (konsisten dgn lookup)
    existing = AttendanceLog.query.filter(
        AttendanceLog.user_id == user_id,
        AttendanceLog.source  != "deleted",   # ignore log yang sudah di-soft-delete
        db.or_(
            db.and_(
                AttendanceLog.shift_date != None,         # noqa: E711
                AttendanceLog.shift_date == work_date,
            ),
            db.and_(
                AttendanceLog.shift_date == None,          # noqa: E711
                AttendanceLog.work_date  == work_date,
            ),
        ),
    ).first()

    if existing:
        return jsonify({
            "message": _("Data absensi sudah ada untuk tanggal ini. Gunakan fitur Koreksi biasa."),
            "existing_id": existing.id,
        }), 409

    user_office = UserOffice.query.filter_by(user_id=user_id, is_primary=True).first()
    if not user_office:
        return jsonify({"message": _("Karyawan belum di-assign ke kantor.")}), 400

    tz = ZoneInfo(user_office.office.timezone if user_office.office else "Asia/Jakarta")

    # Resolve shift untuk validasi window dan deteksi crosses_midnight
    shift            = get_user_shift(user)
    crosses_midnight = getattr(shift, "crosses_midnight", False) if shift else False

    # [LEAVE-FIX] Parse check-in hanya jika diberikan
    check_in_dt = None
    if check_in:
        h_in, m_in  = map(int, check_in.split(":"))
        check_in_dt = datetime.combine(work_date, dtime(h_in, m_in)).replace(tzinfo=tz)

    # [SHIFT-VALID] Validasi window shift terhadap waktu yang diberikan
    check_out_str = (data.get("check_out") or "").strip()
    window_err = _validate_shift_window(
        shift,
        check_in  or None,
        check_out_str or None,
    )
    if window_err:
        return jsonify({"message": window_err}), 400

    check_out_dt    = None
    working_minutes = None

    if check_out_str:
        h_out, m_out = map(int, check_out_str.split(":"))
        check_out_dt = datetime.combine(work_date, dtime(h_out, m_out)).replace(tzinfo=tz)

        # [BUG-8 FIX] Shift malam: check_out mungkin dini hari keesokan harinya
        if check_in_dt and check_out_dt < check_in_dt:
            if crosses_midnight:
                check_out_dt += timedelta(days=1)
            # jika bukan crosses_midnight tapi check_out < check_in → tolak
            else:
                return jsonify({"message": _("Jam check-out tidak boleh lebih awal dari check-in.")}), 400

        if check_in_dt:
            delta = check_out_dt - check_in_dt
            if delta.total_seconds() > 0:
                working_minutes = int(delta.total_seconds() / 60)

    late_minutes = 0
    if new_status == "late" and check_in_dt:
        if shift:
            late_minutes = shift.late_minutes_for(check_in_dt)
        elif user_office.office:
            work_start   = datetime.combine(work_date, user_office.office.work_start).replace(tzinfo=tz)
            late_minutes = max(0, int((check_in_dt - work_start).total_seconds() / 60))

    log = AttendanceLog(
        user_id         = user_id,
        office_id       = user_office.office_id,
        shift_id        = shift.id if shift else None,
        work_date       = work_date,
        shift_date      = work_date,
        check_in_at     = check_in_dt,
        check_out_at    = check_out_dt,
        status          = new_status,
        late_minutes    = late_minutes,
        working_minutes = working_minutes,
        source          = "correction",
    )
    db.session.add(log)
    db.session.flush()

    db.session.add(AttendanceCorrection(
        attendance_id    = log.id,
        corrected_by     = current_user.id,
        new_check_in_at  = check_in_dt,
        new_check_out_at = check_out_dt,
        new_status       = new_status,
        reason           = f"[MANUAL] {reason}",   # prefix untuk konsistensi _classify_action
    ))

    write_audit("attendance.create_manual", table="attendance_logs", record_id=log.id,
                new_data={"user_id": user_id, "work_date": date_str,
                          "status": new_status, "reason": reason})
    db.session.commit()

    return jsonify({
        "status":  "ok",
        "message": _("Absensi manual untuk %(name)s pada %(date)s berhasil dibuat.",
                     name=user.full_name, date=date_str),
    })


# ─────────────────────────────────────────────────────────────────────────────
# HELPER
# ─────────────────────────────────────────────────────────────────────────────

def _log_priority(lg: "AttendanceLog") -> tuple:
    """Skor prioritas log: correction > GPS > system; non-absent > absent; terbaru."""
    src_map      = {"correction": 2, "gps": 1, "system": 0}
    src_score    = src_map.get(lg.source or "", 1)
    status_score = 0 if lg.status == "absent" else 1
    has_checkin  = 1 if lg.check_in_at else 0
    ts           = lg.created_at.timestamp() if lg.created_at else 0
    return (src_score, status_score, has_checkin, ts)


def _serialize_log(lg: "AttendanceLog", tz_str: str = "Asia/Jakarta") -> dict:
    """Serialisasi AttendanceLog ke dict ringkas untuk JSON response."""
    tz = ZoneInfo(tz_str)
    def fmt_dt(dt):
        if not dt:
            return None
        local = dt.astimezone(tz) if dt.tzinfo else dt
        return local.strftime("%H:%M")

    return {
        "id":              lg.id,
        "user_id":         lg.user_id,
        "user_name":       lg.user.full_name if lg.user else "—",
        "user_dept":       (lg.user.department or "") if lg.user else "",
        "work_date":       str(lg.work_date),
        "shift_date":      str(lg.shift_date) if lg.shift_date else None,
        "effective_date":  str(lg.shift_date or lg.work_date),
        "check_in":        fmt_dt(lg.check_in_at),
        "check_out":       fmt_dt(lg.check_out_at),
        "status":          lg.status,
        "source":          lg.source or "unknown",
        "late_minutes":    lg.late_minutes or 0,
        "working_minutes": lg.working_minutes,
        "is_flagged":      lg.is_flagged or False,
        "created_at":      lg.created_at.strftime("%d %b %Y %H:%M") if lg.created_at else "—",
        "office_name":     lg.office.name if lg.office else "—",
        "shift_label":     lg.shift.type_label if lg.shift else None,
    }


def _classify_action(reason: "str | None") -> str:
    """
    Klasifikasi tipe aksi dari prefix reason string.
    Harus sinkron dgn action_type_filter di __init__.py dan filter di corrections_history.
    """
    if not reason:
        return "correction"
    r = reason.upper()
    if r.startswith("[DELETE]"):   return "delete"
    if r.startswith("[MERGE"):     return "merge"
    if r.startswith("[BULK"):      return "bulk_delete"
    if r.startswith("[MANUAL") or r.startswith("[BUAT"):
        return "manual"
    return "correction"


# ─────────────────────────────────────────────────────────────────────────────
# 1. DETEKSI DUPLIKAT
# ─────────────────────────────────────────────────────────────────────────────

@manager_bp.route("/corrections/duplicates")
@login_required
@role_required(ROLE_MANAGER)
def corrections_duplicates():
    """
    Temukan semua karyawan + tanggal efektif yang memiliki >1 attendance_log.
    Exclude log yang sudah di-soft-delete (source='deleted').
    """
    date_from_str = request.args.get("date_from", "").strip()
    date_to_str   = request.args.get("date_to",   "").strip()
    uid_filter    = request.args.get("user_id",   "").strip()

    today = date.today()
    try:
        date_from = date.fromisoformat(date_from_str) if date_from_str else date(today.year, today.month, 1)
        date_to   = date.fromisoformat(date_to_str)   if date_to_str   else today
    except ValueError:
        return jsonify({"message": "Format tanggal tidak valid."}), 400

    eff_date = func.coalesce(AttendanceLog.shift_date, AttendanceLog.work_date).label("eff_date")

    subq = (
        db.session.query(
            AttendanceLog.user_id,
            eff_date,
            func.count(AttendanceLog.id).label("cnt"),
        )
        .filter(
            AttendanceLog.source != "deleted",     # exclude soft-deleted
            db.or_(
                db.and_(AttendanceLog.shift_date != None,   # noqa: E711
                        AttendanceLog.shift_date >= date_from,
                        AttendanceLog.shift_date <= date_to),
                db.and_(AttendanceLog.shift_date == None,   # noqa: E711
                        AttendanceLog.work_date  >= date_from,
                        AttendanceLog.work_date  <= date_to),
            )
        )
        .group_by(AttendanceLog.user_id, text("eff_date"))
        .having(func.count(AttendanceLog.id) > 1)
        .subquery()
    )

    dup_logs = (
        AttendanceLog.query
        .join(
            subq,
            db.and_(
                AttendanceLog.user_id == subq.c.user_id,
                func.coalesce(AttendanceLog.shift_date, AttendanceLog.work_date) == subq.c.eff_date,
            )
        )
        .join(User, AttendanceLog.user_id == User.id)
        .filter(
            User.deleted_at == None,           # noqa: E711
            AttendanceLog.source != "deleted", # exclude soft-deleted dari hasil
        )
    )

    if uid_filter:
        dup_logs = dup_logs.filter(AttendanceLog.user_id == uid_filter)

    dup_logs = dup_logs.order_by(
        func.coalesce(AttendanceLog.shift_date, AttendanceLog.work_date).desc(),
        AttendanceLog.user_id,
        AttendanceLog.created_at.desc(),
    ).all()

    groups: dict = {}
    for lg in dup_logs:
        tz_str = lg.office.timezone if lg.office else "Asia/Jakarta"
        eff    = str(lg.shift_date or lg.work_date)
        key    = f"{lg.user_id}_{eff}"
        if key not in groups:
            groups[key] = {
                "user_id":             lg.user_id,
                "user_name":           lg.user.full_name if lg.user else "—",
                "user_dept":           (lg.user.department or "") if lg.user else "",
                "eff_date":            eff,
                "logs":                [],
                "recommended_keep_id": None,
            }
        groups[key]["logs"].append(_serialize_log(lg, tz_str))

    for key, grp in groups.items():
        log_objs = [lg for lg in dup_logs
                    if f"{lg.user_id}_{lg.shift_date or lg.work_date}" == key]
        if log_objs:
            best = max(log_objs, key=_log_priority)
            grp["recommended_keep_id"] = best.id

    result = sorted(groups.values(), key=lambda x: x["eff_date"], reverse=True)

    return jsonify({
        "total_groups": len(result),
        "groups":       result,
    })


# ─────────────────────────────────────────────────────────────────────────────
# 2. MERGE DUPLIKAT
# ─────────────────────────────────────────────────────────────────────────────

@manager_bp.route("/corrections/duplicates/merge", methods=["POST"])
@login_required
@role_required(ROLE_MANAGER)
def corrections_merge_duplicates():
    """
    Merge grup duplikat: pertahankan 1 log primer (keep_id), hapus sisanya.

    [BUG-3 FIX] write_audit old_data sekarang menggunakan old_status_before_merge
                (dicapture SEBELUM lg.status diubah), bukan lg.status yang sudah berubah.
    """
    data       = request.get_json(silent=True) or {}
    keep_id    = (data.get("keep_id")    or "").strip()
    delete_ids = data.get("delete_ids",  [])
    reason     = (data.get("reason")     or "").strip()

    if not keep_id:
        return jsonify({"message": "keep_id wajib diisi."}), 400
    if not delete_ids or not isinstance(delete_ids, list):
        return jsonify({"message": "delete_ids wajib berisi minimal 1 ID."}), 400
    if not reason:
        return jsonify({"message": "Alasan merge wajib diisi."}), 400

    keep_log = AttendanceLog.query.get(keep_id)
    if not keep_log:
        return jsonify({"message": "Log yang dipertahankan tidak ditemukan."}), 404

    deleted_count = 0
    for did in delete_ids:
        if did == keep_id:
            continue
        lg = AttendanceLog.query.get(did)
        if not lg:
            continue
        if lg.user_id != keep_log.user_id:
            return jsonify({"message": f"Log {did} bukan milik karyawan yang sama."}), 400

        now = now_wib()

        # [BUG-3 FIX] Capture status & source asli SEBELUM diubah
        old_status_before_merge = lg.status
        old_source_before_merge = lg.source

        lg.is_flagged  = True
        lg.flag_reason = (
            f"[MERGED] Duplikat dihapus pada {now.strftime('%d %b %Y %H:%M')} "
            f"oleh {current_user.full_name}. Dipertahankan: {keep_id}. Alasan: {reason}"
        )
        lg.status = "absent"
        lg.source = "deleted"

        corr = AttendanceCorrection(
            attendance_id    = lg.id,
            corrected_by     = current_user.id,
            old_check_in_at  = lg.check_in_at,
            old_check_out_at = lg.check_out_at,
            old_status       = old_status_before_merge,
            new_status       = "absent",
            reason           = f"[MERGE DUPLIKAT] {reason}",
        )
        db.session.add(corr)

        # [BUG-3 FIX] Gunakan nilai asli (before change) di audit
        write_audit(
            "attendance.merge_duplicate",
            table="attendance_logs", record_id=lg.id,
            old_data={
                "status": old_status_before_merge,
                "source": old_source_before_merge,
            },
            new_data={
                "status":      "absent",
                "source":      "deleted",
                "merged_into": keep_id,
                "reason":      reason,
            },
        )
        deleted_count += 1

    db.session.commit()

    return jsonify({
        "status":        "ok",
        "deleted_count": deleted_count,
        "kept_id":       keep_id,
        "message":       f"{deleted_count} log duplikat berhasil dihapus. Log {keep_id} dipertahankan.",
    })


# ─────────────────────────────────────────────────────────────────────────────
# 3. BULK DELETE
# ─────────────────────────────────────────────────────────────────────────────

@manager_bp.route("/corrections/bulk-delete", methods=["POST"])
@login_required
@role_required(ROLE_MANAGER)
def corrections_bulk_delete():
    """
    Soft-delete banyak attendance_log sekaligus.

    [BUG-4 FIX] Capture old_source SEBELUM lg.source diubah ke 'deleted',
                sehingga audit trail merekam source asli yang benar.
    """
    data   = request.get_json(silent=True) or {}
    ids    = data.get("ids",    [])
    reason = (data.get("reason") or "").strip()

    if not ids or not isinstance(ids, list):
        return jsonify({"message": "ids wajib berisi minimal 1 ID."}), 400
    if not reason:
        return jsonify({"message": "Alasan penghapusan wajib diisi."}), 400
    if len(ids) > 100:
        return jsonify({"message": "Maksimal 100 log per operasi bulk."}), 400

    now     = now_wib()
    deleted = 0
    skipped = []

    for lid in ids:
        lg = AttendanceLog.query.get(lid)
        if not lg:
            skipped.append({"id": lid, "reason": "Tidak ditemukan"})
            continue
        if lg.source == "deleted":
            skipped.append({"id": lid, "reason": "Sudah dihapus"})
            continue

        old_status = lg.status
        # [BUG-4 FIX] Capture source asli SEBELUM diubah
        old_source = lg.source

        lg.is_flagged  = True
        lg.flag_reason = (
            f"[BULK DELETE] Dihapus {now.strftime('%d %b %Y %H:%M')} "
            f"oleh {current_user.full_name}. Alasan: {reason}"
        )
        lg.source = "deleted"

        corr = AttendanceCorrection(
            attendance_id    = lg.id,
            corrected_by     = current_user.id,
            old_check_in_at  = lg.check_in_at,
            old_check_out_at = lg.check_out_at,
            old_status       = old_status,
            new_status       = old_status,   # status tidak berubah, hanya source
            reason           = f"[BULK DELETE] {reason}",
        )
        db.session.add(corr)

        # [BUG-4 FIX] Gunakan old_source (asli) di audit, bukan lg.source yg sudah berubah
        write_audit(
            "attendance.bulk_delete",
            table="attendance_logs", record_id=lg.id,
            old_data={"status": old_status, "source": old_source},
            new_data={"source": "deleted", "reason": reason},
        )
        deleted += 1

    db.session.commit()

    return jsonify({
        "status":        "ok",
        "deleted_count": deleted,
        "skipped":       skipped,
        "message":       f"{deleted} log berhasil dihapus.",
    })


# ─────────────────────────────────────────────────────────────────────────────
# 4. DETAIL SATU LOG
# ─────────────────────────────────────────────────────────────────────────────

@manager_bp.route("/corrections/log/<log_id>")
@login_required
@role_required(ROLE_MANAGER)
def corrections_log_detail(log_id):
    """Kembalikan detail lengkap satu attendance_log beserta riwayat koreksinya."""
    lg = AttendanceLog.query.get(log_id)
    if not lg:
        return jsonify({"message": "Log tidak ditemukan."}), 404

    tz_str = lg.office.timezone if lg.office else "Asia/Jakarta"
    data   = _serialize_log(lg, tz_str)

    sibling_logs = AttendanceLog.query.filter(
        AttendanceLog.user_id == lg.user_id,
        AttendanceLog.id      != lg.id,
        db.or_(
            db.and_(AttendanceLog.shift_date != None,  # noqa: E711
                    AttendanceLog.shift_date == (lg.shift_date or lg.work_date)),
            db.and_(AttendanceLog.shift_date == None,  # noqa: E711
                    AttendanceLog.work_date  == lg.work_date),
        ),
    ).all()
    data["siblings"] = [_serialize_log(s, tz_str) for s in sibling_logs]

    data["corrections"] = [
        {
            "id":           c.id,
            "corrector":    c.corrector.full_name if c.corrector else "—",
            "old_in":       c.old_check_in_at.strftime("%H:%M")  if c.old_check_in_at  else "—",
            "old_out":      c.old_check_out_at.strftime("%H:%M") if c.old_check_out_at else "—",
            "old_status":   c.old_status or "—",
            "new_in":       c.new_check_in_at.strftime("%H:%M")  if c.new_check_in_at  else "—",
            "new_out":      c.new_check_out_at.strftime("%H:%M") if c.new_check_out_at else "—",
            "new_status":   c.new_status or "—",
            "reason":       c.reason or "—",
            "action_type":  _classify_action(c.reason),
            "created_at":   c.created_at.strftime("%d %b %Y %H:%M") if c.created_at else "—",
        }
        for c in sorted(lg.corrections, key=lambda x: x.created_at or datetime.min, reverse=True)
    ]

    return jsonify(data)


# ─────────────────────────────────────────────────────────────────────────────
# 5. DELETE SATU LOG
# ─────────────────────────────────────────────────────────────────────────────

@manager_bp.route("/corrections/log/<log_id>", methods=["DELETE"])
@login_required
@role_required(ROLE_MANAGER)
def corrections_log_delete(log_id):
    """
    Soft-delete satu attendance_log.

    [BUG-5 FIX] new_status = old_status (status tidak berubah saat delete,
                hanya source yang diubah ke 'deleted'). Audit juga merekam
                source asli sebelum perubahan.
    """
    data   = request.get_json(silent=True) or {}
    reason = (data.get("reason") or "").strip()

    if not reason:
        return jsonify({"message": "Alasan wajib diisi."}), 400

    lg = AttendanceLog.query.get(log_id)
    if not lg:
        return jsonify({"message": "Log tidak ditemukan."}), 404
    if lg.source == "deleted":
        return jsonify({"message": "Log sudah dihapus sebelumnya."}), 409

    now        = now_wib()
    old_status = lg.status
    old_source = lg.source  # [BUG-5 FIX] capture SEBELUM diubah

    lg.is_flagged  = True
    lg.flag_reason = (
        f"[DELETE] Dihapus {now.strftime('%d %b %Y %H:%M')} "
        f"oleh {current_user.full_name}. Alasan: {reason}"
    )
    lg.source = "deleted"
    # Status SENGAJA tidak diubah agar restore bisa kembalikan ke status semula

    corr = AttendanceCorrection(
        attendance_id    = lg.id,
        corrected_by     = current_user.id,
        old_check_in_at  = lg.check_in_at,
        old_check_out_at = lg.check_out_at,
        old_status       = old_status,
        new_status       = old_status,  # [BUG-5 FIX] status tidak berubah → sama dgn old
        reason           = f"[DELETE] {reason}",
    )
    db.session.add(corr)

    write_audit(
        "attendance.delete_log",
        table="attendance_logs", record_id=lg.id,
        old_data={"status": old_status, "source": old_source},  # [BUG-5 FIX] source asli
        new_data={"source": "deleted", "reason": reason},
    )
    db.session.commit()

    return jsonify({"status": "ok", "message": "Log absensi berhasil dihapus."})


# ─────────────────────────────────────────────────────────────────────────────
# 6. HISTORY KOREKSI DENGAN PAGINATION + FILTER KONSISTEN
# ─────────────────────────────────────────────────────────────────────────────

@manager_bp.route("/corrections/history")
@login_required
@role_required(ROLE_MANAGER)
def corrections_history():
    """
    Riwayat koreksi dengan pagination, filter tanggal, karyawan, tipe aksi.

    [BUG-9 FIX] Filter 'manual' kini konsisten dengan _classify_action:
                pakai prefix reason '[MANUAL%' atau '[BUAT%' (bukan hanya
                cek source='correction' AND old_check_in_at=None).

    Query params:
        page       int    (default 1)
        per_page   int    (default 30, max 100)
        user_id    string
        date_from  YYYY-MM-DD
        date_to    YYYY-MM-DD
        action     string  "correction" | "delete" | "merge" | "manual" | "bulk_delete"
    """
    page     = max(1, int(request.args.get("page",     1)))
    per_page = min(100, max(10, int(request.args.get("per_page", 30))))
    uid      = request.args.get("user_id",   "").strip()
    dfrom    = request.args.get("date_from", "").strip()
    dto      = request.args.get("date_to",   "").strip()
    action   = request.args.get("action",    "").strip()

    q = (
        AttendanceCorrection.query
        .join(AttendanceLog, AttendanceCorrection.attendance_id == AttendanceLog.id)
        .join(User, AttendanceLog.user_id == User.id)
    )

    if uid:
        q = q.filter(AttendanceLog.user_id == uid)

    if dfrom:
        try:
            q = q.filter(AttendanceCorrection.created_at >= date.fromisoformat(dfrom))
        except ValueError:
            pass

    if dto:
        try:
            # Sampai akhir hari (23:59:59)
            q = q.filter(
                AttendanceCorrection.created_at < (
                    datetime.combine(date.fromisoformat(dto), dtime(0, 0)) + timedelta(days=1)
                )
            )
        except ValueError:
            pass

    if action == "delete":
        q = q.filter(AttendanceCorrection.reason.like("[DELETE]%"))
    elif action == "bulk_delete":
        q = q.filter(AttendanceCorrection.reason.like("[BULK%"))
    elif action == "merge":
        q = q.filter(AttendanceCorrection.reason.like("[MERGE%"))
    elif action == "manual":
        # [BUG-9 FIX] Konsisten dengan _classify_action: cek prefix, bukan source/field
        q = q.filter(
            db.or_(
                AttendanceCorrection.reason.like("[MANUAL%"),
                AttendanceCorrection.reason.like("[BUAT%"),
            )
        )
    elif action == "correction":
        q = q.filter(
            ~AttendanceCorrection.reason.like("[DELETE]%"),
            ~AttendanceCorrection.reason.like("[MERGE%"),
            ~AttendanceCorrection.reason.like("[BULK%"),
            ~AttendanceCorrection.reason.like("[MANUAL%"),
            ~AttendanceCorrection.reason.like("[BUAT%"),
        )
    # action == "" → semua

    total   = q.count()
    records = q.order_by(AttendanceCorrection.created_at.desc()).paginate(
        page=page, per_page=per_page, error_out=False
    )

    items = []
    for c in records.items:
        lg = c.attendance_log
        items.append({
            "id":           c.id,
            "employee":     lg.user.full_name if lg and lg.user else "—",
            "dept":         (lg.user.department or "") if lg and lg.user else "",
            "work_date":    str(lg.shift_date or lg.work_date) if lg else "—",
            "corrector":    c.corrector.full_name if c.corrector else "—",
            "old_in":       c.old_check_in_at.strftime("%H:%M")  if c.old_check_in_at  else "—",
            "old_out":      c.old_check_out_at.strftime("%H:%M") if c.old_check_out_at else "—",
            "old_status":   c.old_status or "—",
            "new_in":       c.new_check_in_at.strftime("%H:%M")  if c.new_check_in_at  else "—",
            "new_out":      c.new_check_out_at.strftime("%H:%M") if c.new_check_out_at else "—",
            "new_status":   c.new_status or "—",
            "reason":       c.reason or "—",
            "created_at":   c.created_at.strftime("%d %b %Y %H:%M") if c.created_at else "—",
            "action_type":  _classify_action(c.reason),
        })

    return jsonify({
        "items":    items,
        "total":    total,
        "page":     page,
        "pages":    records.pages,
        "per_page": per_page,
    })


# ─────────────────────────────────────────────────────────────────────────────
# 7. RESTORE LOG YANG SUDAH DI-DELETE
# ─────────────────────────────────────────────────────────────────────────────

@manager_bp.route("/corrections/log/<log_id>/restore", methods=["POST"])
@login_required
@role_required(ROLE_MANAGER)
def corrections_log_restore(log_id):
    """
    Pulihkan log yang sudah di-soft-delete (source = 'deleted').
    Hanya bisa dilakukan jika tidak ada log aktif lain di tanggal yang sama.
    """
    data   = request.get_json(silent=True) or {}
    reason = (data.get("reason") or "").strip()
    if not reason:
        return jsonify({"message": "Alasan restore wajib diisi."}), 400

    lg = AttendanceLog.query.get(log_id)
    if not lg:
        return jsonify({"message": "Log tidak ditemukan."}), 404
    if lg.source != "deleted":
        return jsonify({"message": "Log ini tidak dalam status terhapus."}), 409

    eff_date  = lg.shift_date or lg.work_date
    conflicts = AttendanceLog.query.filter(
        AttendanceLog.user_id == lg.user_id,
        AttendanceLog.id      != lg.id,
        AttendanceLog.source  != "deleted",
        db.or_(
            db.and_(AttendanceLog.shift_date != None, AttendanceLog.shift_date == eff_date),  # noqa
            db.and_(AttendanceLog.shift_date == None, AttendanceLog.work_date  == eff_date),  # noqa
        ),
    ).count()

    if conflicts:
        return jsonify({
            "message": f"Terdapat {conflicts} log aktif lain di tanggal ini. Hapus dulu sebelum restore."
        }), 409

    old_source    = lg.source
    lg.source     = "correction"
    lg.is_flagged = False
    lg.flag_reason = None

    write_audit(
        "attendance.restore_log",
        table="attendance_logs", record_id=lg.id,
        old_data={"source": old_source},
        new_data={"source": "correction", "reason": reason},
    )
    db.session.commit()

    return jsonify({"status": "ok", "message": "Log absensi berhasil dipulihkan."})

# =============================================================================
#  Manager — Reports
# =============================================================================

@manager_bp.route("/reports")
@login_required
@role_required(ROLE_MANAGER)
def reports():
    """
    [BUG-8 FIX] Perbaikan report:
    1. Exclude log source='deleted' dari semua kalkulasi
    2. Filter karyawan berdasarkan created_at yang akurat
    3. Gunakan effective_date yang konsisten
    """
    from sqlalchemy.orm import joinedload
    from collections import defaultdict as _defaultdict

    filter_office_id = request.args.get("office_id", "")
    filter_dept_id   = request.args.get("dept", "").strip()
    date_from_str    = request.args.get("date_from", "").strip()
    date_to_str      = request.args.get("date_to",   "").strip()
    month_str        = request.args.get("month", "").strip()
 
    now_d = today_wib()
    try:
        if date_from_str and date_to_str:
            range_start = date.fromisoformat(date_from_str)
            range_end   = date.fromisoformat(date_to_str)
            if range_end < range_start:
                range_start, range_end = range_end, range_start
        else:
            raise ValueError("no date range")
    except ValueError:
        try:
            year, month = map(int, month_str.split("-"))
        except ValueError:
            year, month = now_d.year, now_d.month
        range_start = date(year, month, 1)
        range_end   = (
            date(year, month + 1, 1) - timedelta(days=1)
            if month < 12 else date(year + 1, 1, 1) - timedelta(days=1)
        )
 
    year  = range_start.year
    month = range_start.month
 
    all_offices      = Office.query.filter_by(is_active=True).all()
    all_departments  = Department.query.order_by(Department.name).all()
    available_months = _last_n_months(12)
 
    log_query = (
        AttendanceLog.query
        .join(User, AttendanceLog.user_id == User.id)
        .filter(
            User.deleted_at == None,
            User.is_active  == True,
            User.role.in_(["employee", "manager"]),
            AttendanceLog.source != "deleted",   # [BUG-8 FIX] exclude deleted
            db.or_(
                db.and_(
                    AttendanceLog.shift_date != None,
                    AttendanceLog.shift_date >= range_start,
                    AttendanceLog.shift_date <= range_end,
                ),
                db.and_(
                    AttendanceLog.shift_date == None,
                    AttendanceLog.work_date  >= range_start,
                    AttendanceLog.work_date  <= range_end,
                ),
            ),
        )
        .options(
            joinedload(AttendanceLog.user),
            joinedload(AttendanceLog.shift),
            joinedload(AttendanceLog.company_day_off),
        )
        .order_by(
            User.full_name,
            db.func.coalesce(AttendanceLog.shift_date, AttendanceLog.work_date),
        )
    )
 
    if filter_office_id:
        log_query = log_query.join(
            UserOffice,
            (UserOffice.user_id == AttendanceLog.user_id) & (UserOffice.is_primary == True),
        ).filter(UserOffice.office_id == filter_office_id)

    if filter_dept_id:
        log_query = log_query.filter(User.department_id == filter_dept_id)
 
    all_logs = log_query.all()
 
    log_ids = [lg.id for lg in all_logs]
    corrections_map: dict = {}
    if log_ids:
        for log_id_val, corrector_name in (
            db.session.query(AttendanceCorrection.attendance_id, User.full_name)
            .join(User, AttendanceCorrection.corrected_by == User.id, isouter=True)
            .filter(AttendanceCorrection.attendance_id.in_(log_ids))
            .order_by(AttendanceCorrection.attendance_id, AttendanceCorrection.created_at.desc())
            .all()
        ):
            if log_id_val not in corrections_map:
                corrections_map[log_id_val] = corrector_name or ""
 
    for lg in all_logs:
        lg.corrector_name = corrections_map.get(lg.id, "")
 
    _logs_by_user: dict = _defaultdict(list)
    _user_obj_map: dict = {}
    for lg in all_logs:
        _logs_by_user[lg.user_id].append(lg)
        if lg.user_id not in _user_obj_map:
            _user_obj_map[lg.user_id] = lg.user
 
    _ordered_user_ids = list(dict.fromkeys(lg.user_id for lg in all_logs))
 
    report_rows = []
    for _emp_id in _ordered_user_ids:
        logs = _logs_by_user[_emp_id]
        emp  = _user_obj_map[_emp_id]
 
        if emp.created_at:
            created_date = (
                emp.created_at.date() if not emp.created_at.tzinfo
                else emp.created_at.astimezone(WIB).date()
            )
            # [BUG-8 FIX] Filter log sebelum akun dibuat,
            # KECUALI koreksi manual atau GPS aktual
            logs = [
                lg for lg in logs
                if (lg.shift_date or lg.work_date) >= created_date
                or (lg.source or "") in ("correction",)
                or lg.check_in_at is not None
            ]
 
        if not logs:
            continue
 
        # [BUG-8 FIX] De-duplikasi setelah filter deleted
        logs_active = [lg for lg in logs if (lg.source or "") != "deleted"]
        if not logs_active:
            continue
        logs_dedup = _dedup_logs_by_date(logs_active)
 
        # [BUG-8 FIX] Gunakan _summarize_logs (sudah exclude deleted)
        stats = _summarize_logs(logs_dedup)
        report_rows.append({"user": emp, "stats": stats, "logs": logs_dedup})
 
    all_company_dayoffs = CompanyDayOff.query.filter(
        CompanyDayOff.date >= range_start,
        CompanyDayOff.date <= range_end,
    ).all()
 
    # Build date → CompanyDayOff map for fallback libur classification
    # (covers cases where AttendanceLog.company_day_off_id is NULL)
    _dayoffs_by_date: dict = {}
    for _cdo in all_company_dayoffs:
        if _cdo.dayoff_type in ("nasional", "bersama", "perusahaan"):
            _dayoffs_by_date.setdefault(_cdo.date, _cdo)
 
    # Re-patch libur stats using fallback map
    for row in report_rows:
        s = row["stats"]
        if s["libur_nasional"] == 0 and s["libur_bersama"] == 0 and s["libur_perusahaan"] == 0:
            for lg in row["logs"]:
                if lg.status == "day_off" and not lg.company_day_off:
                    lg_date = getattr(lg, "shift_date", None) or getattr(lg, "work_date", None)
                    cdo = _dayoffs_by_date.get(lg_date)
                    if cdo:
                        dtype = getattr(cdo, "dayoff_type", "perusahaan") or "perusahaan"
                        if dtype == "nasional":
                            s["libur_nasional"] += 1
                        elif dtype == "bersama":
                            s["libur_bersama"] += 1
                        elif dtype == "perusahaan":
                            s["libur_perusahaan"] += 1
 
    all_user_ids   = [row["user"].id for row in report_rows]
    user_office_map: dict = {}
    for uo in UserOffice.query.filter(UserOffice.user_id.in_(all_user_ids)).all():
        user_office_map.setdefault(str(uo.user_id), set()).add(str(uo.office_id))
 
    for row in report_rows:
        emp_office_ids = user_office_map.get(str(row["user"].id), set())
        dayoff_dates = {
            do.date for do in all_company_dayoffs
            if do.applies_to == "all" or (do.office_id and str(do.office_id) in emp_office_ids)
        }
        row["working_days"] = _count_working_days(row["user"], range_start, range_end, dayoff_dates)
 
    if range_start.month == range_end.month and range_start.year == range_end.year:
        period_label = f"{MONTHS_ID[range_start.month]} {range_start.year}"
    else:
        period_label = (
            f"{range_start.day} {MONTHS_ID[range_start.month]} {range_start.year}"
            f" – {range_end.day} {MONTHS_ID[range_end.month]} {range_end.year}"
        )
 
    return render_template(
        "manager/reports.html",
        report_rows         = report_rows,
        range_start         = range_start,
        range_end           = range_end,
        period_label        = period_label,
        # [BUG-8 FIX] alias yang dipakai template
        month_label         = period_label,
        selected_year       = year,
        selected_month      = month,
        date_from_str       = range_start.isoformat(),
        date_to_str         = range_end.isoformat(),
        year                = year,
        month               = month,
        all_offices         = all_offices,
        all_departments     = all_departments,
        available_months    = available_months,
        filter_office_id    = filter_office_id,
        filter_dept_id      = filter_dept_id,
        all_company_dayoffs = all_company_dayoffs,
    )


@manager_bp.route("/reports/backup-sql")
@login_required
@role_required(ROLE_MANAGER)
def backup_sql():
    """
    Ekspor SELURUH database ke format SQL dump (INSERT IGNORE).
    Mencakup semua 17 tabel dalam urutan FK-safe:
      offices → users → user_offices → shifts → work_schedules →
      company_day_offs → leave_requests → attendance_logs →
      attendance_corrections → notifications → audit_logs →
      picos → pico_accounts → equipment → equipment_assignments →
      bank_accounts → production_projects → production_performances

    Cara kerja:
      - Gunakan SQLAlchemy text() untuk SELECT * FROM setiap tabel
      - Kolom dibaca dari result.keys()
      - Nilai di-escape manual (SQL-safe, tidak butuh library eksternal)
      - Output: file .sql UTF-8 siap diimport ke DB yang sama (MySQL)
    """
    import io as _io
    from datetime import datetime as _dt, date as _date, time as _time
    from decimal import Decimal as _Decimal
    import json as _json

    now_str = now_wib().strftime("%Y-%m-%d %H:%M:%S")
    ts_file = now_wib().strftime("%Y%m%d_%H%M%S")

    # ── Urutan tabel: parent sebelum child (aman untuk FK) ────────────────────
    TABLE_ORDER = [
        "offices",
        "users",
        "user_offices",
        "shifts",
        "work_schedules",
        "company_day_offs",
        "leave_requests",
        "attendance_logs",
        "attendance_corrections",
        "notifications",
        "audit_logs",
        "picos",
        "pico_accounts",
        "equipment",
        "equipment_assignments",
        "bank_accounts",
        "production_projects",
        "production_performances",
    ]

    def _escape(val):
        """Konversi nilai Python ke representasi SQL yang aman."""
        if val is None:
            return "NULL"
        if isinstance(val, bool):
            return "1" if val else "0"
        if isinstance(val, int):
            return str(val)
        if isinstance(val, float):
            return repr(val)
        if isinstance(val, _Decimal):
            return str(val)
        if isinstance(val, (_dt,)):
            return "'" + val.strftime("%Y-%m-%d %H:%M:%S") + "'"
        if isinstance(val, _date):
            return "'" + val.strftime("%Y-%m-%d") + "'"
        if isinstance(val, _time):
            return "'" + val.strftime("%H:%M:%S") + "'"
        if isinstance(val, (dict, list)):
            return "'" + json.dumps(val, ensure_ascii=False).replace("'", "''") + "'"
        # String / Enum / UUID / Text
        return "'" + str(val).replace("'", "''") + "'"

    lines = []
    lines.append("-- =============================================================")
    lines.append("-- FULL DATABASE BACKUP — CC Indonesia Attendance System")
    lines.append(f"-- Dibuat  : {now_str} WIB")
    lines.append(f"-- Oleh    : {current_user.full_name} ({current_user.email})")
    lines.append("-- Format  : INSERT IGNORE (MySQL — aman untuk re-import / restore)")
    lines.append("-- Tabel   : " + ", ".join(TABLE_ORDER))
    lines.append("-- =============================================================")
    lines.append("")
    lines.append("SET FOREIGN_KEY_CHECKS = 0;")
    lines.append("SET NAMES utf8mb4;")
    lines.append("BEGIN;")
    lines.append("")

    grand_total = 0

    for table in TABLE_ORDER:
        try:
            result = db.session.execute(text(f"SELECT * FROM `{table}`"))
            cols   = list(result.keys())
            rows   = result.fetchall()
        except Exception as exc:
            lines.append(f"-- [SKIP] {table}: {exc}")
            lines.append("")
            continue

        lines.append(f"-- ── Tabel: {table} ({len(rows)} baris) " + "─" * max(0, 50 - len(table)))
        if not rows:
            lines.append(f"-- (kosong)")
            lines.append("")
            continue

        col_list = ", ".join(f"`{c}`" for c in cols)
        for row in rows:
            vals = ", ".join(_escape(v) for v in row)
            lines.append(
                f"INSERT IGNORE INTO `{table}` ({col_list}) VALUES ({vals});"
            )
        grand_total += len(rows)
        lines.append("")

    lines.append("COMMIT;")
    lines.append("SET FOREIGN_KEY_CHECKS = 1;")
    lines.append("")
    lines.append(f"-- Total baris diekspor : {grand_total}")
    lines.append(f"-- Total tabel          : {len(TABLE_ORDER)}")
    lines.append("-- Selesai.")

    sql_content = "\n".join(lines)
    buf = _io.BytesIO(sql_content.encode("utf-8"))

    return send_file(
        buf,
        mimetype      = "text/plain; charset=utf-8",
        as_attachment = True,
        download_name = f"backup_full_{ts_file}.sql",
    )


@manager_bp.route("/reports/download")
@login_required
@role_required(ROLE_MANAGER)
def reports_download():
    month_str        = request.args.get("month", "")
    filter_office_id = request.args.get("office_id", "")

    try:
        year, month = map(int, month_str.split("-"))
    except ValueError:
        now = today_wib()
        year, month = now.year, now.month

    month_start = date(year, month, 1)
    month_end   = (
        date(year, month + 1, 1) - timedelta(days=1)
        if month < 12 else date(year + 1, 1, 1) - timedelta(days=1)
    )

    employees = User.query.filter_by(role=ROLE_EMPLOYEE, is_active=True, deleted_at=None).all()

    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(["Nama", "Email", "Departemen", "Shift", "Hadir", "Terlambat", "Absen",
                     "Sakit", "Izin", "Total Hari Kerja", "Rata-rata Jam Kerja"])

    for emp in employees:
        if filter_office_id:
            primary = UserOffice.query.filter_by(user_id=emp.id, is_primary=True).first()
            if not primary or str(primary.office_id) != filter_office_id:
                continue
        shift      = get_user_shift(emp)
        shift_name = shift.type_label if shift else "—"
        # FIX: gunakan shift_date OR work_date (sama seperti reports())
        logs = AttendanceLog.query.filter(
            AttendanceLog.user_id == emp.id,
            db.or_(
                db.and_(
                    AttendanceLog.shift_date != None,        # noqa: E711
                    AttendanceLog.shift_date >= month_start,
                    AttendanceLog.shift_date <= month_end,
                ),
                db.and_(
                    AttendanceLog.shift_date == None,        # noqa: E711
                    AttendanceLog.work_date  >= month_start,
                    AttendanceLog.work_date  <= month_end,
                ),
            ),
        ).all()
        logs = _dedup_logs_by_date(logs)
        s   = _summarize_logs(logs)
        wm  = [l.working_minutes for l in logs if l.working_minutes]
        avg = round(sum(wm) / len(wm) / 60, 1) if wm else 0
        writer.writerow([
            emp.full_name, emp.email, emp.department or "-", shift_name,
            s["present"], s["late"], s["absent"], s["sick"], s["day_off"] + s["extra_off"],
            len(logs), avg,
        ])

    output.seek(0)
    return send_file(
        io.BytesIO(output.getvalue().encode("utf-8-sig")),
        mimetype      = "text/csv",
        as_attachment = True,
        download_name = f"laporan_{year}_{month:02d}.csv",
    )


# =============================================================================
#  Manager — Offices
# =============================================================================

@manager_bp.route("/offices")
@login_required
@role_required(ROLE_MANAGER)
def offices():
    all_offices = Office.query.order_by(Office.created_at.asc()).all()

    office_stats = {
        office.id: (
            UserOffice.query
            .join(User, User.id == UserOffice.user_id)
            .filter(
                UserOffice.office_id == office.id,
                User.deleted_at.is_(None),
                User.is_active == True,
                User.role == "employee",
            )
            .count()
        )
        for office in all_offices
    }

    return render_template("manager/offices.html", offices=all_offices, office_stats=office_stats)


@manager_bp.route("/offices", methods=["POST"])
@login_required
@role_required(ROLE_MANAGER)
def offices_create():
    data    = request.get_json(silent=True) or request.form
    name    = (data.get("name") or "").strip()
    address = (data.get("address") or "").strip()

    if not name:
        return jsonify(ok=False, error=_("Nama kantor wajib diisi.")), 400

    try:
        lat = float(data.get("latitude"))
        lng = float(data.get("longitude"))
    except (TypeError, ValueError):
        return jsonify(ok=False, error=_("Koordinat tidak valid.")), 400

    try:
        ws_h, ws_m = map(int, str(data.get("work_start", "08:00")).split(":"))
        we_h, we_m = map(int, str(data.get("work_end",   "17:00")).split(":"))
        office = Office(
            name                   = name,
            address                = address or None,
            latitude               = lat,
            longitude              = lng,
            radius_meters          = int(data.get("radius_meters", 150)),
            work_start             = dtime(ws_h, ws_m),
            work_end               = dtime(we_h, we_m),
            late_tolerance_minutes = int(data.get("late_tolerance_minutes", 15)),
            is_active              = True,
        )
        db.session.add(office)
        db.session.flush()

        for u in User.query.filter(
            User.deleted_at == None,  # noqa: E711
            User.is_active  == True,
            User.role.in_([ROLE_EMPLOYEE, ROLE_MANAGER]),
        ).all():
            if not UserOffice.query.filter_by(user_id=u.id, office_id=office.id).first():
                has_primary = UserOffice.query.filter_by(user_id=u.id, is_primary=True).first()
                db.session.add(UserOffice(
                    user_id     = u.id,
                    office_id   = office.id,
                    is_primary  = not bool(has_primary),
                    assigned_by = current_user.id,
                ))

        db.session.commit()
    except Exception as e:
        db.session.rollback()
        return jsonify(ok=False, error=str(e)), 500

    flash(_("Kantor '%(name)s' berhasil ditambahkan.", name=office.name), "success")
    return jsonify(ok=True, id=office.id)


@manager_bp.route("/offices/<office_id>", methods=["PUT"])
@login_required
@role_required(ROLE_MANAGER)
def offices_update(office_id):
    office = Office.query.get_or_404(office_id)
    data   = request.get_json(silent=True) or {}

    name = (data.get("name") or "").strip()
    if not name:
        return jsonify(ok=False, error=_("Nama kantor wajib diisi.")), 400

    try:
        lat = float(data.get("latitude"))
        lng = float(data.get("longitude"))
    except (TypeError, ValueError):
        return jsonify(ok=False, error=_("Koordinat tidak valid.")), 400

    try:
        ws_h, ws_m = map(int, str(data.get("work_start", "08:00")).split(":"))
        we_h, we_m = map(int, str(data.get("work_end",   "17:00")).split(":"))

        office.name                   = name
        office.address                = (data.get("address") or "").strip() or None
        office.latitude               = lat
        office.longitude              = lng
        office.radius_meters          = int(data.get("radius_meters", office.radius_meters))
        office.work_start             = dtime(ws_h, ws_m)
        office.work_end               = dtime(we_h, we_m)
        office.late_tolerance_minutes = int(data.get("late_tolerance_minutes", office.late_tolerance_minutes))
        db.session.commit()
    except Exception as e:
        db.session.rollback()
        return jsonify(ok=False, error=str(e)), 500

    return jsonify(ok=True)


@manager_bp.route("/offices/<office_id>/toggle", methods=["POST"])
@login_required
@role_required(ROLE_MANAGER)
def offices_toggle(office_id):
    office = Office.query.get_or_404(office_id)
    office.is_active = not office.is_active
    db.session.commit()
    return jsonify(ok=True, is_active=office.is_active)


@manager_bp.route("/offices/<office_id>/detail")
@login_required
@role_required(ROLE_MANAGER)
def offices_detail(office_id):
    office = Office.query.get_or_404(office_id)

    employees = [
        {
            "id":         str(uo.user.id),
            "full_name":  uo.user.full_name,
            "initials":   uo.user.initials,
            "department": uo.user.department or "—",
            "code":       uo.user.employee_code or "—",
            "is_primary": uo.is_primary,
            "is_active":  uo.user.is_active,
        }
        for uo in (
            UserOffice.query
            .join(User, User.id == UserOffice.user_id)
            .filter(UserOffice.office_id == office_id, User.deleted_at.is_(None))
            .order_by(User.full_name)
            .all()
        )
    ]

    # Sertakan info shift kantor ini
    shifts = Shift.query.filter_by(office_id=office_id, is_active=True).order_by(Shift.shift_type).all()
    shifts_data = [
        {
            "id":         s.id,
            "name":       s.name,
            "shift_type": s.shift_type,
            "type_label": s.type_label,
            "time_range": s.time_range_label,
            "cutoff":     s.cutoff_label,
            "color_hex":  s.color_hex,
        }
        for s in shifts
    ]

    return jsonify(ok=True, office={
        "id": str(office.id), "name": office.name, "address": office.address or "",
    }, employees=employees, shifts=shifts_data)


@manager_bp.route("/offices.json")
@login_required
@role_required(ROLE_MANAGER)
def manager_offices_json():
    offices = [
        {
            "id":            str(o.id),
            "name":          o.name,
            "lat":           float(o.latitude),
            "lng":           float(o.longitude),
            "radius_meters": int(o.radius_meters),
        }
        for o in Office.query.filter_by(is_active=True).all()
    ]
    return jsonify({"offices": offices})


# =============================================================================
#  Manager — Bank Accounts (verifikasi)
# =============================================================================

@manager_bp.route("/bank-accounts")
@login_required
@role_required(ROLE_MANAGER)
def manager_bank_accounts():
    accounts = (
        BankAccount.query
        .filter_by(deleted_at=None)
        .join(BankAccount.user)
        .filter(User.deleted_at.is_(None), User.role == ROLE_EMPLOYEE)
        .order_by(BankAccount.is_verified.asc(), BankAccount.created_at.desc())
        .all()
    )
    return render_template("manager/bank_accounts.html", accounts=accounts)


@manager_bp.route("/bank-accounts/all-json")
@login_required
@role_required(ROLE_MANAGER)
@_csrf_exempt
def manager_bank_accounts_json():
    """
    Endpoint JSON untuk halaman verifikasi rekening inline.
    Mengembalikan SEMUA rekening karyawan dengan nomor rekening PENUH (tidak di-mask).
    Diurutkan: pending/reverify pertama, lalu rejected, lalu verified.
    """
    accounts = (
        BankAccount.query
        .filter_by(deleted_at=None)
        .join(BankAccount.user)
        .filter(User.deleted_at.is_(None), User.role == ROLE_EMPLOYEE)
        .order_by(BankAccount.is_verified.asc(), BankAccount.created_at.desc())
        .all()
    )
    result = []
    for ba in accounts:
        user = ba.user
        result.append({
            "id":                  ba.id,
            "user_id":             ba.user_id,
            "full_name":           user.full_name if user else "—",
            "department":          user.department if user else "—",
            "account_type":        ba.account_type,
            "type_label":          ba.type_label,
            "bank_name":           ba.bank_name,
            "account_number":      ba.account_number,   # FULL NUMBER — untuk verifikasi manual
            "account_name":        ba.account_name,
            "is_primary":          ba.is_primary,
            "is_verified":         ba.is_verified,
            "rejection_note":      ba.rejection_note,
            "verification_status": ba.verification_status,
        })
    return jsonify({"accounts": result})


@manager_bp.route("/bank-accounts/<account_id>/verify", methods=["POST"])
@login_required
@role_required(ROLE_MANAGER)
def bank_account_verify(account_id):
    account = BankAccount.query.filter_by(id=account_id, deleted_at=None).first_or_404()
    account.is_verified    = True
    account.verified_by    = current_user.id
    account.verified_at    = now_wib()
    account.rejection_note = None   # hapus catatan penolakan sebelumnya
    write_audit("bank_account.verify", table="bank_accounts", record_id=account.id)
    # Notifikasi ke karyawan
    db.session.add(Notification(
        id       = str(__import__("uuid").uuid4()),
        user_id  = account.user_id,
        type     = "bank_account_verified",
        title    = "Rekening Diverifikasi ✓",
        body     = (
            f"Rekening {account.type_label}"
            + (f" ({account.bank_name})" if account.bank_name else "")
            + f" •••{account.account_number[-4:]} telah diverifikasi oleh manajer."
        ),
        channel  = "in_app",
        ref_type = "bank_account",
        ref_id   = account.id,
    ))
    db.session.commit()
    return jsonify({"status": "ok", "message": "Rekening berhasil diverifikasi."})


@manager_bp.route("/bank-accounts/<account_id>/unverify", methods=["POST"])
@login_required
@role_required(ROLE_MANAGER)
def bank_account_unverify(account_id):
    account = BankAccount.query.filter_by(id=account_id, deleted_at=None).first_or_404()
    # Sesuai state machine: set is_verified=False saja, JANGAN hapus verified_at
    # (agar sistem tahu ini "perlu reverifikasi", bukan "baru/belum pernah diverif")
    account.is_verified = False
    account.verified_by = None
    # verified_at SENGAJA TIDAK dihapus — ini membedakan "perlu reverifikasi" vs "belum"
    write_audit("bank_account.unverify", table="bank_accounts", record_id=account.id)
    db.session.commit()
    return jsonify({"status": "ok", "message": "Verifikasi rekening dibatalkan."})


@manager_bp.route("/bank-accounts/<account_id>/reject", methods=["POST"])
@login_required
@role_required(ROLE_MANAGER)
def bank_account_reject(account_id):
    """
    Tolak rekening karyawan disertai catatan alasan.
    State: is_verified=False, rejection_note=<note> (verified_at tidak diubah).
    Notifikasi otomatis dikirim ke karyawan beserta alasan penolakan.
    """
    account = BankAccount.query.filter_by(id=account_id, deleted_at=None).first_or_404()
    data    = request.get_json(silent=True) or {}
    note    = (data.get("note") or "").strip()
    if not note:
        return jsonify({"message": "Catatan penolakan wajib diisi."}), 400

    account.is_verified    = False
    account.rejection_note = note
    # verified_at tidak diubah — histori tetap tersimpan
    write_audit("bank_account.reject", table="bank_accounts", record_id=account.id,
                new_data={"note": note})
    # Notifikasi ke karyawan beserta alasan
    db.session.add(Notification(
        id       = str(__import__("uuid").uuid4()),
        user_id  = account.user_id,
        type     = "bank_account_rejected",
        title    = "Rekening Ditolak",
        body     = (
            f"Rekening {account.type_label}"
            + (f" ({account.bank_name})" if account.bank_name else "")
            + f" •••{account.account_number[-4:]} ditolak. Alasan: {note}"
        ),
        channel  = "in_app",
        ref_type = "bank_account",
        ref_id   = account.id,
    ))
    db.session.commit()
    return jsonify({"status": "ok", "message": "Rekening berhasil ditolak."})


# =============================================================================
#  Manager — Equipment & Pico
# =============================================================================

@manager_bp.route("/equipment")
@login_required
@role_required(ROLE_MANAGER)
def equipment():
    picos         = Pico.query.filter_by(deleted_at=None).order_by(Pico.pico_number.asc()).all()
    pico_accounts = PicoAccount.query.filter_by(deleted_at=None).order_by(PicoAccount.pico_username.asc()).all()
    equipments    = Equipment.query.filter_by(deleted_at=None).order_by(Equipment.category.asc(), Equipment.code.asc()).all()
    employees     = User.query.filter_by(role="employee", is_active=True, deleted_at=None).order_by(User.full_name.asc()).all()

    stats = {
        "total_picos":          len(picos),
        "active_picos":         sum(1 for p in picos if p.status == "active"),
        "total_pico_accounts":  len(pico_accounts),
        "active_pico_accounts": sum(1 for pa in pico_accounts if pa.status == "active"),
        "total_equipment":      len(equipments),
        "needs_attention":      sum(1 for p in picos if p.status in ("maintenance", "lost"))
                                + sum(1 for e in equipments if e.status in ("maintenance", "lost")),
    }

    return render_template(
        "manager/equipment.html",
        picos=picos, pico_accounts=pico_accounts,
        equipments=equipments, employees=employees, stats=stats,
    )


@manager_bp.route("/pico/<pico_id>")
@login_required
@role_required(ROLE_MANAGER)
def pico_detail(pico_id):
    pico            = Pico.query.filter_by(id=pico_id, deleted_at=None).first_or_404()
    tracker         = pico.tracker
    current_account = pico.current_account

    return jsonify({
        "id":               pico.id,
        "pico_number":      pico.pico_number,
        "serial_number":    pico.serial_number,
        "model":            pico.model,
        "firmware_version": pico.firmware_version,
        "purchase_date":    pico.purchase_date.isoformat() if pico.purchase_date else None,
        "warranty_until":   pico.warranty_until.isoformat() if pico.warranty_until else None,
        "status":           pico.status,
        "status_label":     pico.status_label,
        "notes":            pico.notes,
        "current_account":  {
            "id":            current_account.id,
            "pico_username": current_account.pico_username,
            "call_name":     current_account.call_name,
            "user_name":     current_account.user.full_name if current_account.user else None,
        } if current_account else None,
        "tracker": {
            "code":         tracker.code,
            "name":         tracker.name,
            "status":       tracker.status,
            "status_label": tracker.status_label,
        } if tracker else None,
    })


@manager_bp.route("/pico/<pico_id>/status", methods=["PATCH"])
@login_required
@role_required(ROLE_MANAGER)
def pico_status(pico_id):
    pico       = Pico.query.filter_by(id=pico_id, deleted_at=None).first_or_404()
    data       = request.get_json(silent=True) or {}
    new_status = data.get("status", "").strip()

    if new_status not in ("active", "maintenance", "retired", "lost"):
        return jsonify({"message": _("Status tidak valid.")}), 400

    old_status  = pico.status
    pico.status = new_status
    write_audit("pico.status_change", table="picos", record_id=pico.id,
                old_data={"status": old_status}, new_data={"status": new_status})
    db.session.commit()

    return jsonify({"status": "ok", "message": _("Status headset diperbarui.")})


@manager_bp.route("/pico/add", methods=["POST"])
@login_required
@role_required(ROLE_MANAGER)
def pico_add():
    data        = request.get_json(silent=True) or {}
    pico_number = (data.get("pico_number") or "").strip()

    if not pico_number:
        return jsonify({"message": _("Nomor inventaris Pico wajib diisi.")}), 400
    if Pico.query.filter_by(pico_number=pico_number, deleted_at=None).first():
        return jsonify({"message": _("Nomor inventaris '%(n)s' sudah terdaftar.", n=pico_number)}), 409

    serial = (data.get("serial_number") or "").strip() or None
    if serial and Pico.query.filter_by(serial_number=serial, deleted_at=None).first():
        return jsonify({"message": _("Serial number sudah terdaftar.")}), 409

    def _parse_date(val):
        return date.fromisoformat(val) if val else None

    status = data.get("pico_status", "active")
    if status not in ("active", "maintenance", "retired", "lost"):
        status = "active"

    pico = Pico(
        pico_number      = pico_number,
        serial_number    = serial,
        model            = (data.get("pico_model") or "").strip() or None,
        firmware_version = (data.get("firmware_version") or "").strip() or None,
        purchase_date    = _parse_date(data.get("pico_purchase_date")),
        warranty_until   = _parse_date(data.get("pico_warranty_until")),
        status           = status,
        notes            = (data.get("pico_notes") or "").strip() or None,
    )
    db.session.add(pico)
    write_audit("pico.create", table="picos", new_data={"pico_number": pico_number})
    db.session.commit()

    return jsonify({"status": "ok", "message": _("Headset Pico berhasil ditambahkan."), "pico_id": pico.id})


@manager_bp.route("/pico/<pico_id>/assign", methods=["PATCH"])
@login_required
@role_required(ROLE_MANAGER)
def pico_assign(pico_id):
    pico            = Pico.query.filter_by(id=pico_id, deleted_at=None).first_or_404()
    data            = request.get_json(silent=True) or {}
    pico_account_id = (data.get("pico_account_id") or "").strip() or None

    if pico_account_id:
        pa = PicoAccount.query.filter_by(id=pico_account_id, deleted_at=None).first()
        if not pa:
            return jsonify({"message": _("Akun Pico tidak ditemukan.")}), 404

        old_pa = PicoAccount.query.filter_by(current_pico_id=pico.id, deleted_at=None).first()
        if old_pa and old_pa.id != pa.id:
            old_pa.current_pico_id = None

        old_pico_id        = pa.current_pico_id
        pa.current_pico_id = pico.id
        write_audit("pico.assign", table="picos", record_id=pico.id,
                    old_data={"pico_account_id": str(old_pico_id) if old_pico_id else None},
                    new_data={"pico_account_id": pa.id})
        db.session.commit()
        return jsonify({"status": "ok", "message": _("Akun ditetapkan ke headset."), "pico_username": pa.pico_username})

    for pa in PicoAccount.query.filter_by(current_pico_id=pico.id, deleted_at=None).all():
        pa.current_pico_id = None
    write_audit("pico.unassign", table="picos", record_id=pico.id)
    db.session.commit()
    return jsonify({"status": "ok", "message": _("Semua akun dilepas dari headset."), "pico_username": None})


@manager_bp.route("/equipment/<equipment_id>")
@login_required
@role_required(ROLE_MANAGER)
def equipment_detail(equipment_id):
    eq = Equipment.query.filter_by(id=equipment_id, deleted_at=None).first_or_404()
    return jsonify({
        "id":                   eq.id,
        "code":                 eq.code,
        "name":                 eq.name,
        "category":             eq.category,
        "category_label":       eq.category_label,
        "brand":                eq.brand,
        "model":                eq.model,
        "serial_number":        eq.serial_number,
        "purchase_date":        eq.purchase_date.isoformat() if eq.purchase_date else None,
        "warranty_until":       eq.warranty_until.isoformat() if eq.warranty_until else None,
        "paired_pico_number":   eq.paired_pico.pico_number if eq.paired_pico else None,
        "holder_name":          eq.holder.full_name if eq.holder else None,
        "status":               eq.status,
        "status_label":         eq.status_label,
        "notes":                eq.notes,
    })


@manager_bp.route("/equipment/<equipment_id>/status", methods=["PATCH"])
@login_required
@role_required(ROLE_MANAGER)
def equipment_status(equipment_id):
    eq         = Equipment.query.filter_by(id=equipment_id, deleted_at=None).first_or_404()
    data       = request.get_json(silent=True) or {}
    new_status = data.get("status", "").strip()

    if new_status not in ("available", "in_use", "maintenance", "retired", "lost"):
        return jsonify({"message": _("Status tidak valid.")}), 400

    old_status = eq.status
    eq.status  = new_status
    write_audit("equipment.status_change", table="equipment", record_id=eq.id,
                old_data={"status": old_status}, new_data={"status": new_status})
    db.session.commit()
    return jsonify({"status": "ok", "message": _("Status peralatan diperbarui.")})


@manager_bp.route("/equipment/<equipment_id>/assign", methods=["PATCH"])
@login_required
@role_required(ROLE_MANAGER)
def equipment_assign(equipment_id):
    eq      = Equipment.query.filter_by(id=equipment_id, deleted_at=None).first_or_404()
    data    = request.get_json(silent=True) or {}
    user_id = (data.get("user_id") or "").strip() or None

    if user_id:
        user = User.query.filter_by(id=user_id, role=ROLE_EMPLOYEE, is_active=True, deleted_at=None).first()
        if not user:
            return jsonify({"message": _("Karyawan tidak ditemukan.")}), 404
        user_name = user.full_name
        if eq.status == "available":
            eq.status = "in_use"
    else:
        user_name = None
        if eq.status == "in_use":
            eq.status = "available"

    old_held_by        = eq.held_by_user_id
    eq.held_by_user_id = user_id
    write_audit("equipment.assign", table="equipment", record_id=eq.id,
                old_data={"held_by_user_id": old_held_by}, new_data={"held_by_user_id": user_id})
    db.session.commit()

    msg = (_("%(name)s ditetapkan sebagai pemegang %(code)s.", name=user_name, code=eq.code)
           if user_name else _("Pemegang %(code)s dilepas.", code=eq.code))
    return jsonify({"status": "ok", "message": msg, "user_name": user_name})


@manager_bp.route("/equipment/add", methods=["POST"])
@login_required
@role_required(ROLE_MANAGER)
def equipment_add():
    data = request.get_json(silent=True) or {}
    code = (data.get("code") or "").strip()
    name = (data.get("name") or "").strip()
    cat  = (data.get("category") or "other").strip()

    if not code:
        return jsonify({"message": _("Kode inventaris wajib diisi.")}), 400
    if not name:
        return jsonify({"message": _("Nama alat wajib diisi.")}), 400
    if cat not in ("tracker", "camera", "cable", "charger", "mount", "storage", "other"):
        cat = "other"
    if Equipment.query.filter_by(code=code, deleted_at=None).first():
        return jsonify({"message": _("Kode '%(c)s' sudah terdaftar.", c=code)}), 409

    def _parse_date(val):
        return date.fromisoformat(val) if val else None

    status = data.get("status", "available")
    if status not in ("available", "in_use", "maintenance", "retired", "lost"):
        status = "available"

    paired_pico_id = (data.get("paired_pico_id") or "").strip() or None
    if paired_pico_id and not Pico.query.filter_by(id=paired_pico_id, deleted_at=None).first():
        return jsonify({"message": _("Device Pico tidak ditemukan.")}), 400

    eq = Equipment(
        code           = code,
        name           = name,
        category       = cat,
        brand          = (data.get("brand") or "").strip() or None,
        model          = (data.get("model") or "").strip() or None,
        serial_number  = (data.get("serial_number") or "").strip() or None,
        purchase_date  = _parse_date(data.get("purchase_date")),
        warranty_until = _parse_date(data.get("warranty_until")),
        paired_pico_id = paired_pico_id,
        status         = status,
        notes          = (data.get("notes") or "").strip() or None,
    )
    db.session.add(eq)
    write_audit("equipment.create", table="equipment", new_data={"code": code, "name": name})
    db.session.commit()

    return jsonify({"status": "ok", "message": _("Peralatan '%(n)s' berhasil ditambahkan.", n=name)})


# =============================================================================
#  Manager — Pico Accounts
# =============================================================================

@manager_bp.route("/pico-accounts")
@login_required
@role_required(ROLE_MANAGER)
def pico_accounts_list():
    accounts = PicoAccount.query.filter_by(deleted_at=None).order_by(PicoAccount.pico_username.asc()).all()
    rows = [
        {
            "id":            pa.id,
            "pico_username": pa.pico_username,
            "call_name":     pa.call_name,
            "user_name":     pa.user.full_name if pa.user else None,
            "user_id":       pa.user_id,
            "current_pico":  pa.current_pico.pico_number if pa.current_pico else None,
            "gender":        pa.gender,
            "gender_label":  pa.gender_label,
            "height_cm":     float(pa.height_cm)     if pa.height_cm     else None,
            "arm_length_cm": float(pa.arm_length_cm) if pa.arm_length_cm else None,
            "leg_length_cm": float(pa.leg_length_cm) if pa.leg_length_cm else None,
            "status":        pa.status,
            "status_label":  pa.status_label,
            "notes":         pa.notes,
        }
        for pa in accounts
    ]
    return jsonify({"accounts": rows})


@manager_bp.route("/pico-accounts/<account_id>")
@login_required
@role_required(ROLE_MANAGER)
def pico_account_detail(account_id):
    pa = PicoAccount.query.filter_by(id=account_id, deleted_at=None).first_or_404()
    return jsonify({
        "id":               pa.id,
        "pico_username":    pa.pico_username,
        "call_name":        pa.call_name,
        "user_id":          pa.user_id,
        "user_name":        pa.user.full_name if pa.user else None,
        "current_pico_id":  pa.current_pico_id,
        "current_pico":     pa.current_pico.pico_number if pa.current_pico else None,
        "gender":           pa.gender,
        "height_cm":        float(pa.height_cm)     if pa.height_cm     else None,
        "arm_length_cm":    float(pa.arm_length_cm) if pa.arm_length_cm else None,
        "leg_length_cm":    float(pa.leg_length_cm) if pa.leg_length_cm else None,
        "status":           pa.status,
        "notes":            pa.notes,
    })


@manager_bp.route("/pico-accounts/add", methods=["POST"])
@login_required
@role_required(ROLE_MANAGER)
def pico_account_add():
    data          = request.get_json(silent=True) or {}
    pico_username = (data.get("pico_username") or "").strip()

    if not pico_username:
        return jsonify({"message": _("Username platform wajib diisi.")}), 400
    if PicoAccount.query.filter_by(pico_username=pico_username).first():
        return jsonify({"message": _("Username '%(u)s' sudah terdaftar.", u=pico_username)}), 409

    user_id = (data.get("user_id") or "").strip() or None
    if user_id:
        if not User.query.filter_by(id=user_id, deleted_at=None).first():
            return jsonify({"message": _("Karyawan tidak ditemukan.")}), 404
        if PicoAccount.query.filter_by(user_id=user_id, deleted_at=None).first():
            return jsonify({"message": _("Karyawan ini sudah memiliki akun Pico.")}), 409

    current_pico_id = (data.get("current_pico_id") or "").strip() or None
    if current_pico_id and not Pico.query.filter_by(id=current_pico_id, deleted_at=None).first():
        return jsonify({"message": _("Device Pico tidak ditemukan.")}), 404

    def _to_decimal(val):
        if val in (None, ""):
            return None
        try:
            return float(val)
        except (ValueError, TypeError):
            return None

    gender = data.get("gender") or None
    if gender not in ("male", "female", "other"):
        gender = None

    status = data.get("status", "active")
    if status not in ("active", "inactive", "resigned"):
        status = "active"

    pa = PicoAccount(
        pico_username   = pico_username,
        call_name       = (data.get("call_name") or "").strip() or None,
        user_id         = user_id,
        current_pico_id = current_pico_id,
        gender          = gender,
        height_cm       = _to_decimal(data.get("height_cm")),
        arm_length_cm   = _to_decimal(data.get("arm_length_cm")),
        leg_length_cm   = _to_decimal(data.get("leg_length_cm")),
        status          = status,
        notes           = (data.get("notes") or "").strip() or None,
    )
    db.session.add(pa)
    write_audit("pico_account.create", table="pico_accounts",
                new_data={"pico_username": pico_username, "user_id": user_id})
    db.session.commit()

    return jsonify({"status": "ok", "message": _("Akun Pico berhasil ditambahkan."), "account_id": pa.id})


@manager_bp.route("/pico-accounts/<account_id>", methods=["PUT"])
@login_required
@role_required(ROLE_MANAGER)
def pico_account_update(account_id):
    pa   = PicoAccount.query.filter_by(id=account_id, deleted_at=None).first_or_404()
    data = request.get_json(silent=True) or {}
    old  = {"call_name": pa.call_name, "user_id": pa.user_id, "status": pa.status}

    if "call_name" in data:
        pa.call_name = (data["call_name"] or "").strip() or None

    if "user_id" in data:
        new_uid = (data["user_id"] or "").strip() or None
        if new_uid and new_uid != pa.user_id:
            if not User.query.filter_by(id=new_uid, deleted_at=None).first():
                return jsonify({"message": _("Karyawan tidak ditemukan.")}), 404
            existing = PicoAccount.query.filter(
                PicoAccount.user_id == new_uid,
                PicoAccount.id      != pa.id,
                PicoAccount.deleted_at.is_(None),
            ).first()
            if existing:
                return jsonify({"message": _("Karyawan ini sudah memiliki akun Pico lain.")}), 409
        pa.user_id = new_uid

    if "current_pico_id" in data:
        new_pid = (data["current_pico_id"] or "").strip() or None
        if new_pid and not Pico.query.filter_by(id=new_pid, deleted_at=None).first():
            return jsonify({"message": _("Device Pico tidak ditemukan.")}), 404
        pa.current_pico_id = new_pid

    VALID_GENDER = ("male", "female", "other")
    if "gender" in data:
        g = data["gender"] or None
        pa.gender = g if g in VALID_GENDER else None

    def _to_decimal(val):
        if val in (None, ""):
            return None
        try:
            return float(val)
        except (ValueError, TypeError):
            return None

    if "height_cm"     in data: pa.height_cm     = _to_decimal(data["height_cm"])
    if "arm_length_cm" in data: pa.arm_length_cm = _to_decimal(data["arm_length_cm"])
    if "leg_length_cm" in data: pa.leg_length_cm = _to_decimal(data["leg_length_cm"])

    if "status" in data and data["status"] in ("active", "inactive", "resigned"):
        pa.status = data["status"]

    if "notes" in data:
        pa.notes = (data["notes"] or "").strip() or None

    write_audit("pico_account.update", table="pico_accounts", record_id=pa.id,
                old_data=old, new_data={"status": pa.status, "user_id": pa.user_id})
    db.session.commit()
    return jsonify({"status": "ok", "message": _("Akun Pico diperbarui.")})


@manager_bp.route("/pico-accounts/<account_id>/assign-device", methods=["PATCH"])
@login_required
@role_required(ROLE_MANAGER)
def pico_account_assign_device(account_id):
    pa      = PicoAccount.query.filter_by(id=account_id, deleted_at=None).first_or_404()
    data    = request.get_json(silent=True) or {}
    pico_id = (data.get("pico_id") or "").strip() or None
    old_pico_id = pa.current_pico_id

    if pico_id:
        pico = Pico.query.filter_by(id=pico_id, deleted_at=None).first()
        if not pico:
            return jsonify({"message": _("Device Pico tidak ditemukan.")}), 404
        pa.current_pico_id = pico_id
        msg = _("Device ditetapkan ke akun %(u)s.", u=pa.pico_username)
    else:
        pa.current_pico_id = None
        msg = _("Device dilepas dari akun %(u)s.", u=pa.pico_username)

    write_audit("pico_account.assign_device", table="pico_accounts", record_id=pa.id,
                old_data={"current_pico_id": str(old_pico_id) if old_pico_id else None},
                new_data={"current_pico_id": pico_id})
    db.session.commit()
    return jsonify({"status": "ok", "message": msg})


@manager_bp.route("/pico-accounts/<account_id>", methods=["DELETE"])
@login_required
@role_required(ROLE_MANAGER)
def pico_account_delete(account_id):
    pa = PicoAccount.query.filter_by(id=account_id, deleted_at=None).first_or_404()
    pa.deleted_at = now_wib()
    pa.status     = "inactive"
    write_audit("pico_account.delete", table="pico_accounts", record_id=pa.id,
                old_data={"pico_username": pa.pico_username})
    db.session.commit()
    return jsonify({"status": "ok", "message": _("Akun Pico '%(u)s' dinonaktifkan.", u=pa.pico_username)})


# =============================================================================
#  Manager — Performance
# =============================================================================

ALLOWED_EXTENSIONS = {"csv"}


def _allowed_file(filename: str) -> bool:
    return "." in filename and filename.rsplit(".", 1)[1].lower() in ALLOWED_EXTENSIONS


INSPECT_RESULT_MAP = {
    "INSPECT_PASSED":  "INSPECT_PASSED",
    "INSPECT_FAILED":  "INSPECT_FAILED",
    "INSPECT_WAITING": "INSPECT_WAITING",
    "INSPECT_SKIPPED": "INSPECT_SKIPPED",
}


def _parse_dt(val) -> datetime | None:
    if pd.isna(val) or not str(val).strip():
        return None
    try:
        return pd.to_datetime(val).to_pydatetime().replace(tzinfo=None)
    except Exception:
        return None


def _import_performance_csv(file_bytes: bytes, filename: str) -> dict:
    try:
        df = pd.read_csv(io.BytesIO(file_bytes))
    except Exception as e:
        return {"inserted": 0, "skipped": 0, "errors": [f"Gagal membaca CSV: {e}"]}

    required_cols = {"project", "producer", "data_name"}
    missing = required_cols - set(df.columns)
    if missing:
        return {"inserted": 0, "skipped": 0, "errors": [f"Kolom wajib tidak ada: {', '.join(missing)}"]}

    inserted = 0
    skipped  = 0
    errors   = []
    now      = now_wib().replace(tzinfo=None)

    pico_map = {
        pa.pico_username: (pa.id, pa.user_id)
        for pa in PicoAccount.query.filter_by(deleted_at=None).all()
    }

    for _, row in df.iterrows():
        project_code  = str(row.get("project",   "") or "").strip()
        pico_username = str(row.get("producer",  "") or "").strip()
        data_name     = str(row.get("data_name", "") or "").strip()

        if not project_code or not pico_username or not data_name:
            skipped += 1
            continue

        proj = ProductionProject.query.filter_by(project_code=project_code).first()
        if not proj:
            proj = ProductionProject(project_code=project_code, project_name=project_code, status="active")
            db.session.add(proj)
            db.session.flush()

        if ProductionPerformance.query.filter_by(project_code=project_code, data_name=data_name).first():
            skipped += 1
            continue

        pico_account_id, user_id = pico_map.get(pico_username, (None, None))

        raw_result     = str(row.get("inspect_result", "") or "").strip().upper()
        inspect_result = INSPECT_RESULT_MAP.get(raw_result)

        try:
            platform_task_id = int(row["platform_task_id"]) if pd.notna(row.get("platform_task_id")) else None
        except (ValueError, TypeError):
            platform_task_id = None

        try:
            perf = ProductionPerformance(
                project_code              = project_code,
                pico_username             = pico_username,
                pico_account_id           = pico_account_id,
                user_id                   = user_id,
                data_name                 = data_name,
                team                      = str(row.get("team", "") or "").strip() or None,
                task_name                 = str(row.get("task_name", "") or "").strip() or None,
                platform_task_id          = platform_task_id,
                start_produce_time        = _parse_dt(row.get("start_produce_time")),
                inspect_time              = _parse_dt(row.get("inspect_time")),
                fps                       = float(row["fps"])            if pd.notna(row.get("fps")) else None,
                video_duration            = float(row["video_duration"]) if pd.notna(row.get("video_duration")) else None,
                inspect_result            = inspect_result,
                inspect_error_type_en     = str(row.get("inspect_error_type_en", "") or "").strip() or None,
                inspect_error_type_cn     = str(row.get("inspect_error_type_cn", "") or "").strip() or None,
                inspect_issue_description = str(row.get("inspect_issue_description", "") or "").strip() or None,
                import_batch              = filename,
                imported_at               = now,
            )
            db.session.add(perf)
            inserted += 1
        except Exception as e:
            errors.append(f"{data_name}: {e}")
            db.session.rollback()
            continue

    try:
        db.session.commit()
    except Exception as e:
        db.session.rollback()
        return {"inserted": 0, "skipped": skipped, "errors": [f"Commit gagal: {e}"]}

    return {"inserted": inserted, "skipped": skipped, "errors": errors}


@manager_bp.route("/performance/upload", methods=["GET"])
@login_required
@role_required(ROLE_MANAGER)
def performance_upload():
    recent_batches = (
        db.session.query(
            ProductionPerformance.import_batch,
            ProductionPerformance.imported_at,
            db.func.count(ProductionPerformance.id).label("total"),
        )
        .group_by(ProductionPerformance.import_batch, ProductionPerformance.imported_at)
        .order_by(ProductionPerformance.imported_at.desc())
        .limit(10)
        .all()
    )
    return render_template("manager/performance_upload.html", recent_batches=recent_batches)


@manager_bp.route("/performance/upload", methods=["POST"])
@login_required
@role_required(ROLE_MANAGER)
def performance_upload_post():
    files = request.files.getlist("csv_files")
    if not files or all(f.filename == "" for f in files):
        return jsonify({"message": "Tidak ada file yang dipilih."}), 400

    results = []
    for f in files:
        if not f or not _allowed_file(f.filename):
            results.append({"filename": f.filename, "inserted": 0, "skipped": 0,
                             "errors": ["Hanya file .csv yang diperbolehkan."]})
            continue
        filename   = secure_filename(f.filename)
        file_bytes = f.read()
        result     = _import_performance_csv(file_bytes, filename)
        result["filename"] = filename
        results.append(result)
        write_audit("performance.import_csv", table="production_performances",
                    new_data={"file": filename, "inserted": result["inserted"], "skipped": result["skipped"]})

    return jsonify({
        "status":  "ok",
        "results": results,
        "total":   {
            "inserted": sum(r["inserted"] for r in results),
            "skipped":  sum(r["skipped"]  for r in results),
        },
        "errors":  [e for r in results for e in r.get("errors", [])][:20],
    })


@manager_bp.route("/performance")
@login_required
@role_required(ROLE_MANAGER)
def performance_dashboard():
    projects = (
        ProductionProject.query
        .filter(ProductionProject.status.in_(["active", "completed"]))
        .order_by(ProductionProject.created_at.desc())
        .all()
    )
    top_producers = (
        db.session.query(
            ProductionPerformance.pico_username,
            db.func.count(ProductionPerformance.id).label("total"),
            db.func.sum(db.case((ProductionPerformance.inspect_result == "INSPECT_PASSED", 1), else_=0)).label("passed"),
            db.func.sum(db.case((ProductionPerformance.inspect_result == "INSPECT_FAILED", 1), else_=0)).label("failed"),
        )
        .group_by(ProductionPerformance.pico_username)
        .order_by(db.text("passed DESC"))
        .limit(10)
        .all()
    )
    return render_template("manager/performance_dashboard.html", projects=projects, top_producers=top_producers)


@manager_bp.route("/performance/data")
@login_required
@role_required(ROLE_MANAGER)
def performance_data():
    project_code  = request.args.get("project_code", "")
    pico_username = request.args.get("pico_username", "")
    result_filter = request.args.get("inspect_result", "")
    page          = max(1, int(request.args.get("page", 1)))
    per_page      = min(100, max(10, int(request.args.get("per_page", 50))))

    q = ProductionPerformance.query
    if project_code:  q = q.filter_by(project_code=project_code)
    if pico_username: q = q.filter_by(pico_username=pico_username)
    if result_filter: q = q.filter_by(inspect_result=result_filter)

    pagination = q.order_by(ProductionPerformance.start_produce_time.desc()).paginate(
        page=page, per_page=per_page, error_out=False
    )

    rows = [
        {
            "id":                r.id,
            "project_code":      r.project_code,
            "pico_username":     r.pico_username,
            "data_name":         r.data_name,
            "task_name":         r.task_name,
            "start_produce":     r.start_produce_time.strftime("%Y-%m-%d %H:%M") if r.start_produce_time else None,
            "inspect_time":      r.inspect_time.strftime("%Y-%m-%d %H:%M")       if r.inspect_time       else None,
            "fps":               float(r.fps)   if r.fps   else None,
            "duration":          r.duration_label,
            "inspect_result":    r.inspect_result,
            "result_label":      r.result_label,
            "error_en":          r.inspect_error_type_en,
            "issue_description": r.inspect_issue_description,
        }
        for r in pagination.items
    ]

    return jsonify({"rows": rows, "page": page, "per_page": per_page,
                    "total": pagination.total, "pages": pagination.pages})

# =============================================================================
#  Blueprint: executive
# =============================================================================

executive_bp = Blueprint("executive", __name__, url_prefix="/executive")


@executive_bp.route("/dashboard")
@login_required
@role_required(ROLE_EXECUTIVE)
def dashboard():
    today   = today_wib()
    offices = Office.query.filter_by(is_active=True).all()

    office_cards = []
    for office in offices:
        employee_ids = [
            uo.user_id for uo in UserOffice.query.filter_by(office_id=office.id, is_primary=True).all()
            if uo.user.role == ROLE_EMPLOYEE and uo.user.is_active
        ]
        total   = len(employee_ids)
        logs    = AttendanceLog.query.filter(
            AttendanceLog.user_id.in_(employee_ids),
            AttendanceLog.work_date == today,
        ).all()
        present = sum(1 for l in logs if l.status in ("present", "late"))
        late    = sum(1 for l in logs if l.status == "late")

        office_cards.append({
            "office":  office,
            "total":   total,
            "present": present,
            "late":    late,
            "pct":     round(present / total * 100) if total else 0,
        })

    return render_template(
        "executive/dashboard.html",
        greeting     = greeting_now(),
        today_label  = today_label(),
        office_cards = office_cards,
        trend_data   = _build_trend(offices, days=30),
    )


@executive_bp.route("/report/download")
@login_required
@role_required(ROLE_EXECUTIVE)
def report_download():
    month_str = request.args.get("month", "")
    try:
        year, month = map(int, month_str.split("-"))
    except ValueError:
        now = today_wib()
        year, month = now.year, now.month

    month_start = date(year, month, 1)
    month_end   = (
        date(year, month + 1, 1) - timedelta(days=1)
        if month < 12 else date(year + 1, 1, 1) - timedelta(days=1)
    )

    employees = User.query.filter_by(role=ROLE_EMPLOYEE, is_active=True, deleted_at=None).order_by(User.full_name).all()

    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(["Nama", "Email", "Departemen", "Kantor", "Shift", "Hadir", "Terlambat",
                     "Absen", "Sakit", "Izin", "Rata-rata Jam Kerja"])

    for emp in employees:
        primary     = UserOffice.query.filter_by(user_id=emp.id, is_primary=True).first()
        office_name = primary.office.name if primary else "-"
        shift       = get_user_shift(emp)
        shift_name  = shift.type_label if shift else "—"
        logs        = AttendanceLog.query.filter(
            AttendanceLog.user_id   == emp.id,
            AttendanceLog.work_date >= month_start,
            AttendanceLog.work_date <= month_end,
        ).all()
        s   = _summarize_logs(logs)
        wm  = [l.working_minutes for l in logs if l.working_minutes]
        avg = round(sum(wm) / len(wm) / 60, 1) if wm else 0
        writer.writerow([
            emp.full_name, emp.email, emp.department or "-", office_name, shift_name,
            s["present"], s["late"], s["absent"], s["sick"],
            s["day_off"] + s["extra_off"], avg,
        ])

    output.seek(0)
    return send_file(
        io.BytesIO(output.getvalue().encode("utf-8-sig")),
        mimetype      = "text/csv",
        as_attachment = True,
        download_name = f"laporan_eksekutif_{year}_{month:02d}.csv",
    )


# =============================================================================
#  Notifications — Employee & Manager
# =============================================================================

def _notifications_payload(user_id: str) -> dict:
    notifs = (
        Notification.query
        .filter_by(user_id=user_id)
        .order_by(Notification.is_read.asc(), Notification.created_at.desc())
        .limit(30)
        .all()
    )
    return {
        "unread": sum(1 for n in notifs if not n.is_read),
        "notifications": [
            {
                "id":         n.id,
                "type":       n.type,
                "title":      n.title,
                "body":       n.body,
                "is_read":    n.is_read,
                "created_at": n.created_at.strftime("%d/%m/%Y %H:%M"),
                "ref_type":   n.ref_type,
                "ref_id":     n.ref_id,
            }
            for n in notifs
        ],
    }


@employee_bp.route("/notifications")
@login_required
def notifications_list():
    return jsonify(_notifications_payload(current_user.id))


@employee_bp.route("/notifications/<notif_id>/read", methods=["POST"])
@login_required
def notification_read(notif_id):
    notif = Notification.query.filter_by(id=notif_id, user_id=current_user.id).first_or_404()
    notif.mark_read()
    db.session.commit()
    return jsonify({"status": "ok"})


@employee_bp.route("/notifications/read-all", methods=["POST"])
@login_required
def notifications_read_all():
    Notification.query.filter_by(user_id=current_user.id, is_read=False).update(
        {"is_read": True, "read_at": now_wib()}
    )
    db.session.commit()
    return jsonify({"status": "ok"})


# =============================================================================
#  DEPARTMENTS — Halaman & REST API  (manager only)
#
#  GET  /manager/departments          → render halaman departments.html
#  GET  /manager/departments/api      → list semua departemen (JSON)
#  POST /manager/departments/api      → buat departemen baru (JSON)
#  PUT  /manager/departments/api/<id> → update departemen (JSON)
#  DELETE /manager/departments/api/<id> → hapus departemen (JSON)
# =============================================================================

# ── Label shift untuk tampilan ────────────────────────────────────────────────
_SHIFT_LABELS = {
    "management": "Kantor",
    "shift_1":    "Produksi 1",
    "shift_2":    "Produksi 2",
    "shift_3":    "Inventaris 1",
    "shift_4":    "Inventaris 2",
    "shift_5":    "Inventaris 3",
    "shift_6":    "Security",
}
_SHIFT_OPTIONS = list(_SHIFT_LABELS.items())  # [(key, label), ...]
 
 
# =============================================================================
#  ROUTE: Halaman departemen
# =============================================================================
 
@manager_bp.route("/departments")
@login_required
@role_required(ROLE_MANAGER)
def departments():
    """Render halaman manajemen departemen."""
    all_depts = Department.query.order_by(Department.name).all()
 
    # Stat: total karyawan & belum di-assign
    total_employees  = User.query.filter_by(
        role=ROLE_EMPLOYEE, is_active=True, deleted_at=None
    ).count()
    unassigned_count = User.query.filter_by(
        role=ROLE_EMPLOYEE, is_active=True, deleted_at=None, department_id=None
    ).count()
 
    return render_template(
        "manager/departments.html",
        departments      = all_depts,
        departments_data = [d.to_dict() for d in all_depts],
        shift_labels     = _SHIFT_LABELS,
        shift_options    = _SHIFT_OPTIONS,
        today_label      = now_wib().strftime("%A, %d %B %Y"),
        total_employees  = total_employees,
        unassigned_count = unassigned_count,
    )
 
 
# =============================================================================
#  ROUTE: CRUD API departemen
# =============================================================================
 
@manager_bp.route("/departments/api", methods=["GET", "POST"])
@login_required
@role_required(ROLE_MANAGER)
def departments_api():
    """GET — list JSON; POST — buat departemen baru."""
    if request.method == "GET":
        depts = Department.query.order_by(Department.name).all()
        return jsonify([d.to_dict() for d in depts])
 
    # ── POST: create ──────────────────────────────────────────────────────────
    data = request.get_json(force=True) or {}
    name = (data.get("name") or "").strip()
 
    if not name:
        return jsonify({"error": _("Nama departemen tidak boleh kosong.")}), 400
    if Department.query.filter_by(name=name).first():
        return jsonify({"error": _("Nama departemen sudah digunakan.")}), 409
 
    rot_en = bool(data.get("rotation_enabled"))
    rot_a  = data.get("rotation_shift_a") or None
    rot_b  = data.get("rotation_shift_b") or None
 
    if rot_en and (not rot_a or not rot_b):
        return jsonify({"error": _("Pilih kedua shift untuk pasangan rotasi.")}), 400
    if rot_en and rot_a == rot_b:
        return jsonify({"error": _("Shift A dan B tidak boleh sama.")}), 400
 
    dept = Department(
        name               = name,
        description        = (data.get("description") or "").strip() or None,
        color              = data.get("color") or "#4f6ef7",
        default_shift_type = data.get("default_shift_type") or None,
        rotation_enabled   = rot_en,
        rotation_shift_a   = rot_a if rot_en else None,
        rotation_shift_b   = rot_b if rot_en else None,
    )
    db.session.add(dept)
    db.session.commit()
    current_app.logger.info(
        f"[departments] Buat departemen baru: {name} (id={dept.id}) "
        f"rotation={rot_en} oleh manager={current_user.id}"
    )
    return jsonify(dept.to_dict()), 201
 
 
@manager_bp.route("/departments/api/<dept_id>", methods=["PUT", "DELETE"])
@login_required
@role_required(ROLE_MANAGER)
def departments_api_detail(dept_id):
    """PUT — update; DELETE — hapus departemen."""
    dept = Department.query.get_or_404(dept_id)
 
    if request.method == "DELETE":
        if dept.employee_count > 0:
            return jsonify({
                "error": _(
                    "Departemen ini masih memiliki %(n)s karyawan. "
                    "Lepas karyawan terlebih dahulu.",
                    n=dept.employee_count,
                )
            }), 409
        db.session.delete(dept)
        db.session.commit()
        current_app.logger.info(
            f"[departments] Hapus departemen: {dept.name} (id={dept_id}) "
            f"oleh manager={current_user.id}"
        )
        return jsonify({"status": "ok", "id": dept_id})
 
    # ── PUT: update ──────────────────────────────────────────────────────────
    data = request.get_json(force=True) or {}
    name = (data.get("name") or "").strip()
 
    if not name:
        return jsonify({"error": _("Nama departemen tidak boleh kosong.")}), 400
    if Department.query.filter(Department.name == name, Department.id != dept_id).first():
        return jsonify({"error": _("Nama departemen sudah digunakan.")}), 409
 
    rot_en = bool(data.get("rotation_enabled"))
    rot_a  = data.get("rotation_shift_a") or None
    rot_b  = data.get("rotation_shift_b") or None
 
    if rot_en and (not rot_a or not rot_b):
        return jsonify({"error": _("Pilih kedua shift untuk pasangan rotasi.")}), 400
    if rot_en and rot_a == rot_b:
        return jsonify({"error": _("Shift A dan B tidak boleh sama.")}), 400
 
    dept.name               = name
    dept.description        = (data.get("description") or "").strip() or None
    dept.color              = data.get("color") or dept.color
    dept.default_shift_type = data.get("default_shift_type") or None
    dept.rotation_enabled   = rot_en
    dept.rotation_shift_a   = rot_a if rot_en else None
    dept.rotation_shift_b   = rot_b if rot_en else None
    db.session.commit()
    current_app.logger.info(
        f"[departments] Update departemen: {name} (id={dept_id}) "
        f"rotation={rot_en} oleh manager={current_user.id}"
    )
    return jsonify(dept.to_dict())
 
 
# =============================================================================
#  ROUTE: List semua karyawan untuk modal members
# =============================================================================
 
@manager_bp.route("/departments/employees")
@login_required
@role_required(ROLE_MANAGER)
def departments_employees_api():
    """
    GET /manager/departments/employees
    Kembalikan semua karyawan aktif dengan info department_id & department_name.
    Dipakai oleh modal "Kelola Anggota" di departments.js.
 
    Query dioptimasi dengan joinedload untuk menghindari N+1 queries.
    """
    employees = (
        User.query
        .options(joinedload(User.department_obj))
        .filter_by(role=ROLE_EMPLOYEE, is_active=True, deleted_at=None)
        .order_by(User.full_name)
        .all()
    )
 
    data = [
        {
            "id":              emp.id,
            "full_name":       emp.full_name,
            "email":           emp.email or "",
            "employee_code":   emp.employee_code or "",
            "department_id":   emp.department_id,
            "department_name": emp.department_obj.name if emp.department_obj else None,
        }
        for emp in employees
    ]
    return jsonify(data)
 
 
# =============================================================================
#  ROUTE: Bulk assign / remove anggota departemen
# =============================================================================
 
@manager_bp.route("/departments/api/<dept_id>/members", methods=["PUT"])
@login_required
@role_required(ROLE_MANAGER)
def departments_members_api(dept_id):
    """
    PUT /manager/departments/api/<dept_id>/members
    Body JSON:
      { "add":    ["user_id_1", "user_id_2", ...] }  — assign ke dept ini
      { "remove": ["user_id_1", "user_id_2", ...] }  — lepas dari dept ini
 
    Kedua key bisa hadir sekaligus dalam satu request.
 
    Kontrol keamanan:
      • Hanya user dengan role 'employee' yang bisa di-assign.
      • Soft-deleted user diabaikan.
      • Jika dept_id tidak ada → 404.
      • Tidak ada rollback partial — semua atau tidak sama sekali (transaksi tunggal).
    """
    dept = Department.query.get_or_404(dept_id)
    data = request.get_json(force=True) or {}
 
    add_ids    = [str(i) for i in (data.get("add")    or [])]
    remove_ids = [str(i) for i in (data.get("remove") or [])]
 
    if not add_ids and not remove_ids:
        return jsonify({"error": _("Tidak ada perubahan yang dikirim.")}), 400
 
    stats = {"added": 0, "removed": 0, "skipped": 0}
 
    try:
        # ── Assign ───────────────────────────────────────────────────────────
        if add_ids:
            users_to_add = User.query.filter(
                User.id.in_(add_ids),
                User.role       == ROLE_EMPLOYEE,
                User.deleted_at == None,     # noqa: E711
            ).all()
 
            for user in users_to_add:
                if user.department_id == dept_id:
                    stats["skipped"] += 1
                    continue
                user.department_id = dept_id
                user.department    = dept.name   # sinkron kolom legacy
                stats["added"]    += 1
 
        # ── Remove ───────────────────────────────────────────────────────────
        if remove_ids:
            users_to_remove = User.query.filter(
                User.id.in_(remove_ids),
                User.department_id == dept_id,
                User.role          == ROLE_EMPLOYEE,
                User.deleted_at    == None,   # noqa: E711
            ).all()
 
            for user in users_to_remove:
                user.department_id = None
                user.department    = None    # sinkron kolom legacy
                stats["removed"]  += 1
 
        db.session.commit()
 
    except Exception as exc:
        db.session.rollback()
        current_app.logger.error(
            f"[departments_members] ERROR dept={dept_id}: {exc}", exc_info=True
        )
        return jsonify({"error": _("Terjadi kesalahan. Coba lagi.")}), 500
 
    current_app.logger.info(
        f"[departments_members] dept={dept.name} ({dept_id}): "
        f"added={stats['added']} removed={stats['removed']} skipped={stats['skipped']} "
        f"oleh manager={current_user.id}"
    )
    return jsonify({"status": "ok", **stats})
 
 
# =============================================================================
#  FUNGSI: auto_rotate_production_shifts  (GANTI fungsi yang lama)
#
#  PERUBAHAN BESAR vs. versi lama:
#    1. Department-driven — membaca konfigurasi rotasi dari tabel departments,
#       bukan hardcode shift_1/shift_2. Ini artinya:
#         • Menambah departemen QC dengan rotation_enabled=True → otomatis ikut rotasi
#         • Menonaktifkan rotation_enabled di dept → stop rotasi tanpa ubah kode
#    2. effective_until = None (open-ended) — FIX bug "balik ke Kantor"
#    3. Idempotency check — aman dijalankan berulang kali
#    4. Savepoint per user + single batch commit
#    5. Return dict dengan detail untuk logging lengkap
# =============================================================================
 
def auto_rotate_production_shifts() -> dict:
    db.session.expire_all()
    """
    Rotasi shift otomatis berbasis konfigurasi Department.
 
    Logika baru (department-driven):
      1. Ambil semua departemen dengan rotation_enabled = True
         dan rotation_shift_a / rotation_shift_b terisi.
      2. Untuk tiap departemen, ambil semua karyawan aktif di departemen itu.
      3. Untuk tiap karyawan, cek WorkSchedule aktifnya:
           • Jika shift_type == rotation_shift_a → ganti ke shift_b
           • Jika shift_type == rotation_shift_b → ganti ke shift_a
           • Lainnya → skip (karyawan di dept ini tapi bukan shift yang dirotasi)
      4. effective_until = None (open-ended) → tidak pernah expired sendiri.
      5. Idempotency: skip jika note "[AUTO-ROTATE] <tanggal>" sudah ada hari ini.
 
    Dipanggil oleh APScheduler setiap Senin 00:01 WIB.
    Aman dipanggil manual / berkali-kali.
 
    Returns:
        dict: rotated, skipped, errors, details
    """
    from sqlalchemy.exc import IntegrityError
 
    now       = now_wib()
    today     = now.date()
    yesterday = today - timedelta(days=1)
 
    result = {"rotated": 0, "skipped": 0, "errors": 0, "details": []}
 
    # ── 1. Ambil semua departemen yang rotation_enabled = True ────────────────
    rotate_depts = Department.query.filter_by(rotation_enabled=True).all()
 
    # Filter departemen yang konfigurasinya valid
    valid_depts = [
        d for d in rotate_depts
        if d.rotation_shift_a and d.rotation_shift_b
        and d.rotation_shift_a != d.rotation_shift_b
    ]
 
    if not valid_depts:
        current_app.logger.info(
            "[auto_rotate] Tidak ada departemen dengan rotasi aktif + konfigurasi valid."
        )
        return result
 
    current_app.logger.info(
        f"[auto_rotate] {len(valid_depts)} departemen akan dirotasi: "
        f"{[d.name for d in valid_depts]}"
    )
 
    # ── 2. Helper: cari shift partner di kantor yang sama ─────────────────────
    def _get_partner_shift(current_shift: "Shift", target_type: str) -> "Shift | None":
        return Shift.query.filter_by(
            office_id  = current_shift.office_id,
            shift_type = target_type,
            is_active  = True,
        ).first()
 
    # ── 3. Idempotency marker ──────────────────────────────────────────────────
    _note_marker = f"[AUTO-ROTATE] Rotasi otomatis {today.isoformat()}"
 
    def _already_rotated(user_id: str) -> bool:
        return WorkSchedule.query.filter(
            WorkSchedule.user_id        == user_id,
            WorkSchedule.effective_from == today,
            WorkSchedule.note           == _note_marker,
        ).first() is not None
 
    # ── 4. Proses per departemen ───────────────────────────────────────────────
    for dept in valid_depts:
        shift_a_type = dept.rotation_shift_a   # e.g. "shift_1"
        shift_b_type = dept.rotation_shift_b   # e.g. "shift_2"
 
        # Ambil karyawan aktif di departemen ini
        dept_employees = User.query.filter_by(
            role          = ROLE_EMPLOYEE,
            is_active     = True,
            deleted_at    = None,
            department_id = dept.id,
        ).all()
 
        if not dept_employees:
            current_app.logger.info(
                f"[auto_rotate] Dept '{dept.name}': tidak ada karyawan aktif — skip."
            )
            continue
 
        current_app.logger.info(
            f"[auto_rotate] Dept '{dept.name}': {len(dept_employees)} kandidat "
            f"({shift_a_type} ↔ {shift_b_type})"
        )
 
        for emp in dept_employees:
            # Idempotency guard
            if _already_rotated(emp.id):
                result["skipped"] += 1
                result["details"].append({
                    "user":   emp.full_name, "dept":   dept.name,
                    "status": "skipped_idempotent",
                })
                continue
 
            # Ambil WorkSchedule aktif
            sched = WorkSchedule.query.filter(
                WorkSchedule.user_id        == emp.id,
                WorkSchedule.effective_from <= today,
                db.or_(
                    WorkSchedule.effective_until == None,    # noqa: E711
                    WorkSchedule.effective_until >= today,
                ),
            ).order_by(WorkSchedule.effective_from.desc()).first()
 
            if not sched or not sched.shift_id:
                result["skipped"] += 1
                result["details"].append({
                    "user": emp.full_name, "dept": dept.name,
                    "status": "skipped_no_schedule",
                })
                continue
 
            current_shift = Shift.query.filter_by(
                id=sched.shift_id, is_active=True
            ).first()
 
            if not current_shift:
                result["skipped"] += 1
                continue
 
            # Tentukan target shift
            if current_shift.shift_type == shift_a_type:
                target_type = shift_b_type
            elif current_shift.shift_type == shift_b_type:
                target_type = shift_a_type
            else:
                # Karyawan di dept ini tapi shiftnya bukan yang dirotasi → skip
                result["skipped"] += 1
                result["details"].append({
                    "user":   emp.full_name, "dept": dept.name,
                    "status": "skipped_shift_not_in_pair",
                    "shift":  current_shift.shift_type,
                })
                continue
 
            # Cari shift partner
            partner_shift = _get_partner_shift(current_shift, target_type)
            if not partner_shift:
                current_app.logger.warning(
                    f"[auto_rotate] SKIP (no partner): {emp.full_name} "
                    f"shift={current_shift.shift_type} office={current_shift.office_id}"
                )
                result["skipped"] += 1
                result["details"].append({
                    "user": emp.full_name, "dept": dept.name,
                    "status": "skipped_no_partner", "shift": current_shift.shift_type,
                })
                continue
 
            # ── Eksekusi dengan savepoint ─────────────────────────────────────
            try:
                with db.session.begin_nested():   # SAVEPOINT
 
                    if sched.effective_from >= today:
                        # Schedule mulai hari ini → update in-place
                        sched.shift_id        = partner_shift.id
                        sched.effective_until = None    # open-ended
                        sched.note            = _note_marker
                    else:
                        # Schedule lama → potong + buat baru open-ended
                        sched.effective_until = yesterday
 
                        db.session.add(WorkSchedule(
                            user_id         = emp.id,
                            office_id       = sched.office_id,
                            shift_id        = partner_shift.id,
                            work_days       = sched.work_days,
                            day_off_day     = sched.day_off_day,
                            effective_from  = today,
                            effective_until = None,        # ← OPEN-ENDED: tidak expired
                            note            = _note_marker,
                            created_by      = None,
                        ))
 
                    db.session.flush()
 
                result["rotated"] += 1
                result["details"].append({
                    "user":       emp.full_name,
                    "dept":       dept.name,
                    "status":     "rotated",
                    "shift_from": current_shift.shift_type,
                    "shift_to":   partner_shift.shift_type,
                    "effective":  today.isoformat(),
                })
                current_app.logger.info(
                    f"[auto_rotate] ✓ {emp.full_name} ({dept.name}): "
                    f"{current_shift.shift_type} → {partner_shift.shift_type} "
                    f"efektif {today.isoformat()} open-ended"
                )
 
            except IntegrityError as exc:
                current_app.logger.warning(
                    f"[auto_rotate] IntegrityError {emp.full_name}: {exc.orig}"
                )
                result["errors"] += 1
                result["details"].append({
                    "user":   emp.full_name, "dept": dept.name,
                    "status": "error_integrity", "error": str(exc.orig),
                })
            except Exception as exc:
                current_app.logger.error(
                    f"[auto_rotate] ERROR {emp.full_name}: {exc}", exc_info=True
                )
                result["errors"] += 1
                result["details"].append({
                    "user":   emp.full_name, "dept": dept.name,
                    "status": "error_unexpected", "error": str(exc),
                })
 
    # ── 5. Single batch commit ─────────────────────────────────────────────────
    try:
        db.session.commit()
    except Exception as exc:
        db.session.rollback()
        current_app.logger.critical(
            f"[auto_rotate] ⚠ CRITICAL: Final commit GAGAL! Error: {exc}",
            exc_info=True,
        )
        raise
 
    current_app.logger.info(
        f"[auto_rotate] Selesai — rotated={result['rotated']} "
        f"skipped={result['skipped']} errors={result['errors']} "
        f"({today.isoformat()})"
    )
    return result


@manager_bp.route("/notifications")
@login_required
@role_required(ROLE_MANAGER)
def manager_notifications_list():
    return jsonify(_notifications_payload(current_user.id))


@manager_bp.route("/notifications/<notif_id>/read", methods=["POST"])
@login_required
@role_required(ROLE_MANAGER)
def manager_notification_read(notif_id):
    notif = Notification.query.filter_by(id=notif_id, user_id=current_user.id).first_or_404()
    notif.mark_read()
    db.session.commit()
    return jsonify({"status": "ok"})


@manager_bp.route("/notifications/read-all", methods=["POST"])
@login_required
@role_required(ROLE_MANAGER)
def manager_notifications_read_all():
    Notification.query.filter_by(user_id=current_user.id, is_read=False).update(
        {"is_read": True, "read_at": now_wib()}
    )
    db.session.commit()
    return jsonify({"status": "ok"})


# =============================================================================
#  Internal / Scheduler
# =============================================================================

@employee_bp.route("/internal/run-absent-cutoff", methods=["POST"])
def internal_absent_cutoff():
    """
    Trigger manual auto-absent per shift via HTTP.
    Header X-Internal-Key wajib cocok dengan INTERNAL_SCHEDULER_KEY di .env

    POST /internal/run-absent-cutoff
    POST /internal/run-absent-cutoff?shift_type=management
    POST /internal/run-absent-cutoff?shift_type=shift_1
    POST /internal/run-absent-cutoff?shift_type=shift_2
    """
    key      = request.headers.get("X-Internal-Key", "")
    expected = current_app.config.get("INTERNAL_SCHEDULER_KEY", "")
    if not expected or key != expected:
        return jsonify({"error": "unauthorized"}), 401

    shift_type = request.args.get("shift_type")  # None = semua shift
    if shift_type and shift_type not in ("management", "shift_1", "shift_2", "shift_3", "shift_4", "shift_5", "shift_6"):
        return jsonify({"error": f"shift_type tidak valid: {shift_type}"}), 400

    count = mark_absent_at_cutoff(shift_type=shift_type)
    return jsonify({
        "status":        "ok",
        "shift_type":    shift_type or "all",
        "marked_absent": count,
    })

@employee_bp.route("/internal/run-rotate", methods=["POST"])
def internal_run_rotate():
    """
    Trigger rotasi shift otomatis via HTTP — dipanggil sistem eksternal/cron.
    Header X-Internal-Key wajib cocok dengan INTERNAL_SCHEDULER_KEY di .env

    POST /internal/run-rotate

    Returns:
        { "status", "rotated", "skipped", "errors" }
    """
    key      = request.headers.get("X-Internal-Key", "")
    expected = current_app.config.get("INTERNAL_SCHEDULER_KEY", "")
    if not expected or key != expected:
        return jsonify({"error": "unauthorized"}), 401

    result = auto_rotate_production_shifts()
    return jsonify({
        "status":  "ok",
        "rotated": result["rotated"],
        "skipped": result["skipped"],
        "errors":  result["errors"],
    })

def mark_absent_at_cutoff(shift_type=None):
    """
    Tandai karyawan yang belum absen sebagai 'absent' setelah cutoff shift-nya.

    v3.1 — 7 Shift (shift_3, shift_1, management, shift_4, shift_2, shift_5, shift_6).
    shift_6: 23:00–08:00 (crosses_midnight=True), cutoff 23:30 WIB.

    Jaminan integritas:
      • TIDAK pernah menimpa data hadir: step 5 cek SEMUA status → skip jika ada.
      • Per-row commit: IntegrityError satu baris tidak membatalkan seluruh batch.
      • shift_date untuk shift malam = tanggal mulai shift (bukan tanggal selesai).
        Scheduler dipanggil saat cutoff (sore/malam hari D), sehingga
        resolve_shift_date() selalu mengembalikan D (benar).
    """
    from sqlalchemy.exc import IntegrityError

    today = today_wib()
    now   = now_wib()
    count = 0

    employees = User.query.filter_by(
        role      = ROLE_EMPLOYEE,
        is_active = True,
        deleted_at = None,
    ).all()

    for emp in employees:
        try:
            # 1. Skip karyawan yang dibuat hari ini
            if emp.created_at:
                emp_created_date = (
                    emp.created_at.date() if not emp.created_at.tzinfo
                    else emp.created_at.astimezone(WIB).date()
                )
            else:
                emp_created_date = today
            if emp_created_date >= today:
                continue

            # 2. Resolve shift aktif karyawan
            shift = get_user_shift(emp, at=now)

            # 3. Filter per shift_type (dari scheduler spesifik job)
            if shift_type is not None:
                if shift is None or shift.shift_type != shift_type:
                    continue

            # 4. Tanggal efektif shift
            # Untuk shift crosses_midnight: scheduler dipanggil di jam cutoff (hari D),
            # sehingga now.time() >= work_start → shift_date = D (benar).
            shift_date = resolve_shift_date(shift, now) if shift else today

            # 5. Sudah ada log (status APAPUN) di tanggal efektif ini? → SKIP.
            # FIX: cek ANY log untuk user+tanggal (bukan hanya shift_id yang sama).
            # Bug terkonfirmasi dari backup: scheduler menembak absent untuk shift_id
            # BERBEDA dari shift aktif user, karena filter lama hanya cek kombinasi
            # (user_id, shift_id, shift_date) — jika shift_id berbeda akan lolos
            # dan menghasilkan duplikat absent+hadir di tanggal yang sama.
            #
            # Fix: cek semua log di shift_date APAPUN shift_id-nya.
            existing = AttendanceLog.query.filter(
                AttendanceLog.user_id == emp.id,
                db.or_(
                    db.and_(
                        AttendanceLog.shift_date != None,         # noqa: E711
                        AttendanceLog.shift_date == shift_date,
                    ),
                    db.and_(
                        AttendanceLog.shift_date == None,         # noqa: E711
                        AttendanceLog.work_date  == shift_date,
                    ),
                ),
            ).first()

            if existing:
                continue

            # 6. Ada izin yang disetujui di shift_date? → SKIP
            if LeaveRequest.query.filter(
                LeaveRequest.user_id    == emp.id,
                LeaveRequest.status     == "approved",
                LeaveRequest.start_date <= shift_date,
                LeaveRequest.end_date   >= shift_date,
            ).first():
                continue

            # 7. Hari libur perusahaan? → buat record day_off, jangan biarkan kosong.
            # Karyawan yang tetap check-in (misal Security) akan override record ini
            # via _do_checkin() yang mencari existing log dan meng-update statusnya.
            emp_office_ids = [
                uo.office_id for uo in UserOffice.query.filter_by(user_id=emp.id).all()
            ]
            company_dayoff = CompanyDayOff.query.filter(
                CompanyDayOff.date == shift_date,
                db.or_(
                    CompanyDayOff.applies_to == "all",
                    CompanyDayOff.office_id.in_(emp_office_ids),
                ),
            ).first()

            if company_dayoff:
                user_office_do = UserOffice.query.filter_by(
                    user_id=emp.id, is_primary=True
                ).first()
                if user_office_do:
                    dayoff_log = AttendanceLog(
                        user_id            = emp.id,
                        office_id          = user_office_do.office_id,
                        shift_id           = shift.id if shift else None,
                        work_date          = shift_date,
                        shift_date         = shift_date,
                        status             = "day_off",
                        source             = "system",
                        company_day_off_id = company_dayoff.id,
                    )
                    db.session.add(dayoff_log)
                    try:
                        db.session.commit()
                    except IntegrityError:
                        db.session.rollback()
                continue

            # 8. Apakah shift_date adalah hari kerja karyawan?
            schedule = WorkSchedule.query.filter(
                WorkSchedule.user_id        == emp.id,
                WorkSchedule.effective_from <= shift_date,
                db.or_(
                    WorkSchedule.effective_until == None,   # noqa: E711
                    WorkSchedule.effective_until >= shift_date,
                ),
            ).order_by(WorkSchedule.effective_from.desc()).first()

            if schedule and schedule.work_days:
                raw_wd = list(schedule.work_days)
                # FIX: Normalisasi data lama yang tersimpan 0-indexed (dari swap lama).
                # isoweekday() adalah 1-indexed (Senin=1 … Sabtu=6 … Minggu=7).
                if 0 in raw_wd:
                    raw_wd = [d + 1 for d in raw_wd]
                work_days = set(raw_wd)
            else:
                # FIX: Default perusahaan Senin–Sabtu, bukan hanya Senin–Jumat.
                work_days = DEFAULT_WORK_DAYS  # {1, 2, 3, 4, 5, 6}

            if shift_date.isoweekday() not in work_days:
                continue

            # 9. Ambil kantor utama
            user_office = UserOffice.query.filter_by(
                user_id=emp.id, is_primary=True
            ).first()
            if not user_office:
                continue

            # 10. INSERT absent — per-row commit (race condition safe)
            absent_log = AttendanceLog(
                user_id    = emp.id,
                office_id  = user_office.office_id,
                shift_id   = shift.id if shift else None,
                work_date  = shift_date,
                shift_date = shift_date,
                status     = "absent",
                source     = "system",
            )
            db.session.add(absent_log)

            try:
                db.session.commit()
                _notify_managers_absent(emp, shift_date, shift)
                count += 1
            except IntegrityError:
                # Race condition: karyawan check-in sedetik sebelum scheduler
                db.session.rollback()
                current_app.logger.warning(
                    f"[mark_absent_at_cutoff] Race condition (IntegrityError) "
                    f"user={emp.id} shift={shift_type} date={shift_date} — diabaikan."
                )

        except Exception as exc:
            db.session.rollback()
            current_app.logger.error(
                f"[mark_absent_at_cutoff] Error user={emp.id}: {exc}"
            )

    current_app.logger.info(
        f"[mark_absent_at_cutoff] shift={shift_type or 'all'} → {count} absent dibuat."
    )
    return count
 
def _notify_managers_absent(
    employee: User,
    work_date: date,
    shift: Shift | None = None,
) -> None:
    """Kirim notifikasi ke semua manager aktif saat karyawan ditandai absent."""
    shift_info = f" [{shift.type_label}]" if shift else ""
    date_str   = work_date.strftime('%d/%m/%Y')
    for mgr in User.query.filter_by(role=ROLE_MANAGER, is_active=True, deleted_at=None).all():
        db.session.add(Notification(
            user_id  = mgr.id,
            type     = "absent_alert",
            title    = _("%(name)s tidak hadir%(shift)s",
                         name=employee.full_name, shift=shift_info),
            body     = _("%(name)s belum absensi pada %(date)s%(shift)s dan ditandai Tidak Hadir.",
                         name=employee.full_name, date=date_str, shift=shift_info),
            channel  = "in_app",
            ref_type = "attendance",
        ))


def _build_trend(offices: list, days: int = 30) -> list[dict]:
    today  = today_wib()
    result = []
    for delta in range(days - 1, -1, -1):
        d = today - timedelta(days=delta)
        for office in offices:
            employee_ids = [
                uo.user_id for uo in UserOffice.query.filter_by(office_id=office.id, is_primary=True).all()
            ]
            if not employee_ids:
                continue
            total   = len(employee_ids)
            # FIX: gunakan shift_date jika ada, fallback ke work_date.
            # Tanpa fix ini, karyawan shift malam tidak terhitung di hari yang benar.
            present = AttendanceLog.query.filter(
                AttendanceLog.user_id.in_(employee_ids),
                db.or_(
                    db.and_(
                        AttendanceLog.shift_date != None,   # noqa: E711
                        AttendanceLog.shift_date == d,
                    ),
                    db.and_(
                        AttendanceLog.shift_date == None,   # noqa: E711
                        AttendanceLog.work_date  == d,
                    ),
                ),
                AttendanceLog.status.in_(["present", "late"]),
            ).count()
            result.append({
                "date":        d.isoformat(),
                "office_name": office.name,
                "pct":         round(present / total * 100) if total else 0,
            })
    return result


# =============================================================================
#  Helpers: Company Day Off attendance sync
# =============================================================================

def _apply_company_dayoff_to_attendance(work_date, applies_to, office_id):
    from .models import db, User, UserOffice, AttendanceLog, CompanyDayOff
 
    for emp in _get_affected_employees(applies_to, office_id):
        # [BUG-3 FIX] Konversi created_at dengan aman
        if emp.created_at:
            if emp.created_at.tzinfo is not None:
                # aware datetime → convert ke WIB
                created_date = emp.created_at.astimezone(WIB).date()
            else:
                # naive datetime → assume sudah WIB (konvensi DB)
                created_date = emp.created_at.date()
 
            # Karyawan yang dibuat SETELAH tanggal libur → skip
            # (mereka belum ada sebagai karyawan saat hari libur itu)
            if created_date > work_date:
                continue
 
        # Cari log yang sudah ada untuk tanggal ini
        log = AttendanceLog.query.filter(
            AttendanceLog.user_id == emp.id,
            db.or_(
                db.and_(
                    AttendanceLog.shift_date != None,
                    AttendanceLog.shift_date == work_date,
                ),
                db.and_(
                    AttendanceLog.shift_date == None,
                    AttendanceLog.work_date  == work_date,
                ),
            ),
        ).order_by(AttendanceLog.created_at.desc()).first()
 
        if log:
            if log.leave_request_id:
                continue  # ada izin resmi → jangan override
            if log.check_in_at:
                continue  # sudah check-in aktual → jangan override
            log.status = "day_off"
        else:
            user_office = UserOffice.query.filter_by(user_id=emp.id, is_primary=True).first()
            if not user_office:
                continue
            shift = get_user_shift(emp)
            db.session.add(AttendanceLog(
                user_id    = emp.id,
                office_id  = user_office.office_id,
                shift_id   = shift.id if shift else None,
                work_date  = work_date,
                shift_date = work_date,
                status     = "day_off",
                source     = "system",
            ))
 

def _revert_company_dayoff_attendance(dayoff: CompanyDayOff) -> None:
    emp_ids = [e.id for e in _get_affected_employees(dayoff.applies_to, dayoff.office_id)]
    # FIX: filter berdasarkan shift_date ATAU work_date agar log shift malam
    # ikut di-revert dengan benar.
    for log in AttendanceLog.query.filter(
        AttendanceLog.user_id.in_(emp_ids),
        db.or_(
            db.and_(
                AttendanceLog.shift_date != None,        # noqa: E711
                AttendanceLog.shift_date == dayoff.date,
            ),
            db.and_(
                AttendanceLog.shift_date == None,        # noqa: E711
                AttendanceLog.work_date  == dayoff.date,
            ),
        ),
        AttendanceLog.status           == "day_off",
        AttendanceLog.leave_request_id == None,          # noqa: E711
        AttendanceLog.source           == "system",
    ).all():
        log.status = "absent"


def _get_affected_employees(applies_to: str, office_id: str | None) -> list[User]:
    query = User.query.filter_by(role=ROLE_EMPLOYEE, is_active=True, deleted_at=None)
    if applies_to == "office" and office_id:
        emp_ids = [
            uo.user_id for uo in
            UserOffice.query.filter_by(office_id=office_id, is_primary=True).all()
        ]
        query = query.filter(User.id.in_(emp_ids))
    return query.all()