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
# =============================================================================

from __future__ import annotations

import csv
import io
import math
import uuid
from datetime import date, datetime, timedelta
from functools import wraps
from zoneinfo import ZoneInfo

from flask import (
    Blueprint, abort, current_app, flash, jsonify,
    redirect, render_template, request, send_file,
    session, url_for,
)
from flask_login import (
    LoginManager, current_user, login_required,
    login_user, logout_user,
)
from werkzeug.security import check_password_hash
from werkzeug.security import generate_password_hash as _gen_hash

def generate_password_hash(password):
    """Paksa pbkdf2:sha256 agar kompatibel lintas versi Werkzeug (2.x vs 3.x)."""
    return _gen_hash(password, method="pbkdf2:sha256")

# ---------------------------------------------------------------------------
# Import models — sesuaikan nama modul dengan struktur project Anda.
# Diasumsikan models.py berada di folder yang sama (app/models.py).
# ---------------------------------------------------------------------------
from .models import (
    AttendanceCorrection,
    AttendanceLog,
    AuditLog,
    CompanyDayOff,
    LeaveRequest,
    Office,
    User,
    UserOffice,
    WorkSchedule,
    db,
)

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
#  Helpers umum
# =============================================================================

def now_wib() -> datetime:
    return datetime.now(WIB)


def today_wib() -> date:
    return now_wib().date()


def format_date_id(d: date) -> str:
    """Contoh: '24 Maret 2026'"""
    return f"{d.day} {MONTHS_ID[d.month]} {d.year}"


def greeting_now() -> str:
    hour = now_wib().hour
    if hour < 11:
        return "Selamat pagi"
    if hour < 15:
        return "Selamat siang"
    return "Selamat sore"


def today_label() -> str:
    now = now_wib()
    return f"{DAYS_ID[now.weekday()]}, {now.day} {MONTHS_ID[now.month]} {now.year}"


def haversine(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    """
    Jarak antara dua titik koordinat dalam meter.
    Dipakai untuk memvalidasi apakah posisi GPS karyawan berada
    di dalam radius kantor — seluruh kalkulasi terjadi di server.
    """
    R = 6_371_000  # radius bumi dalam meter
    phi1, phi2 = math.radians(lat1), math.radians(lat2)
    dphi = math.radians(lat2 - lat1)
    dlambda = math.radians(lng2 - lng1)
    a = math.sin(dphi / 2) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(dlambda / 2) ** 2
    return R * 2 * math.atan2(math.sqrt(a), math.sqrt(1 - a))


def write_audit(action: str, table: str = None, record_id=None,
                old_data: dict = None, new_data: dict = None) -> None:
    """Tulis satu baris ke audit_logs — fire-and-forget, tidak raise exception."""
    try:
        entry = AuditLog(
            actor_id   = current_user.id if current_user.is_authenticated else None,
            actor_role = current_user.role if current_user.is_authenticated else None,
            action     = action,
            table_name = table,
            record_id  = record_id,
            old_data   = old_data,
            new_data   = new_data,
            ip_address = request.remote_addr,
            user_agent = request.user_agent.string[:200] if request.user_agent else None,
        )
        db.session.add(entry)
        # Tidak commit di sini — caller bertanggung jawab
    except Exception:
        pass  # Audit tidak boleh membatalkan transaksi utama


# =============================================================================
#  Dekorator role
# =============================================================================

def role_required(*roles: str):
    """
    Gunakan di atas @login_required.
    Contoh:
        @manager_bp.route("/employees")
        @login_required
        @role_required("manager")
        def employees(): ...
    """
    def decorator(f):
        @wraps(f)
        def wrapped(*args, **kwargs):
            if current_user.role not in roles:
                abort(403)
            return f(*args, **kwargs)
        return wrapped
    return decorator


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
    """
    Terima JSON dari login.js:
        { "email": "...", "password": "...", "remember": true }

    Kembalikan JSON:
        200  { "redirect": "/employee/dashboard" }
        401  { "message": "..." }

    # -------------------------------------------------------------------------
    # MOCK LOGIN — aktif selama belum konek database.
    # Hapus blok MOCK di bawah dan uncomment blok DB saat database sudah siap.
    # -------------------------------------------------------------------------
    """
    data     = request.get_json(silent=True) or {}
    email    = (data.get("email") or "").strip().lower()
    password = data.get("password") or ""

    if not email or not password:
        return jsonify({"message": "Email dan kata sandi wajib diisi."}), 401

    # ── Login via database ────────────────────────────────────────────────────
    remember = bool(data.get("remember", False))
    user = User.query.filter_by(email=email, deleted_at=None).first()
    if not user or not check_password_hash(user.password_hash, password):
        return jsonify({"message": "Email atau kata sandi salah."}), 401
    if not user.is_active:
        return jsonify({"message": "Akun Anda dinonaktifkan. Hubungi manajer."}), 401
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
    flash("Anda telah keluar.", "info")
    return redirect(url_for("auth.login"))


@auth_bp.route("/forgot-password")
def forgot_password():
    # Placeholder — implementasi reset password via email di sprint berikutnya
    return render_template("auth/login.html")


def _home_url(role: str) -> str:
    destinations = {
        ROLE_EMPLOYEE:  url_for("employee.dashboard"),
        ROLE_MANAGER:   url_for("manager.dashboard"),
        ROLE_EXECUTIVE: url_for("executive.dashboard"),
    }
    return destinations.get(role, url_for("auth.login"))


def _redirect_home():
    return redirect(_home_url(current_user.role))


def _home_url_mock(role: str) -> str:
    """Dipakai saat mock login (belum ada DB/Flask-Login session)."""
    destinations = {
        ROLE_EMPLOYEE:  "/employee/dashboard",
        ROLE_MANAGER:   "/manager/dashboard",
        ROLE_EXECUTIVE: "/executive/dashboard",
    }
    return destinations.get(role, "/auth/login")


# =============================================================================
#  Blueprint: employee
# =============================================================================

employee_bp = Blueprint("employee", __name__, url_prefix="/employee")


@employee_bp.route("/dashboard")
@login_required
@role_required(ROLE_EMPLOYEE)
def dashboard():
    """
    Halaman utama karyawan:
    - Tampilkan status GPS dan tombol check-in / check-out
    - Ringkasan bulan berjalan (hadir, telat, izin, sakit)
    - Data kantor untuk validasi radius di frontend
    """
    today = today_wib()

    # Semua kantor karyawan (untuk multi-kantor GPS)
    user_office_rows = UserOffice.query.filter_by(user_id=current_user.id).all()
    offices = [uo.office for uo in user_office_rows]
    # Kantor primary untuk tampilan nama & jam kerja
    primary_uo = next((uo for uo in user_office_rows if uo.is_primary), None)
    office = primary_uo.office if primary_uo else (offices[0] if offices else None)

    # Log absensi hari ini — dari kantor manapun (1 per hari)
    today_log = AttendanceLog.query.filter(
        AttendanceLog.user_id   == current_user.id,
        AttendanceLog.work_date == today,
    ).order_by(AttendanceLog.check_in_at.desc()).first() if offices else None

    # Ringkasan bulan ini
    month_start = today.replace(day=1)
    logs_month = AttendanceLog.query.filter(
        AttendanceLog.user_id   == current_user.id,
        AttendanceLog.work_date >= month_start,
        AttendanceLog.work_date <= today,
    ).all()

    month_stats = _summarize_logs(logs_month)

    # Ada pengajuan izin yang pending?
    pending_leave = LeaveRequest.query.filter_by(
        user_id = current_user.id,
        status  = "pending",
    ).first()

    return render_template(
        "employee/dashboard.html",
        greeting      = greeting_now(),
        today_label   = today_label(),
        office        = office,
        offices       = offices,
        today_log     = today_log,
        month_stats   = month_stats,
        pending_leave = bool(pending_leave),
    )


@employee_bp.route("/checkin", methods=["POST"])
@login_required
@role_required(ROLE_EMPLOYEE)
def checkin():
    """
    Terima JSON: { "lat": float, "lng": float, "accuracy": float }
    Validasi koordinat di server menggunakan haversine.
    Kembalikan JSON status.
    """
    data = request.get_json(silent=True) or {}
    lat  = data.get("lat")
    lng  = data.get("lng")

    if lat is None or lng is None:
        return jsonify({"status": "error", "message": "Koordinat GPS tidak diterima."}), 400

    today = today_wib()
    now   = now_wib()

    # Ambil semua kantor user, cari yang dalam radius
    user_offices = UserOffice.query.filter_by(user_id=current_user.id).all()
    if not user_offices:
        return jsonify({"status": "error", "message": "Anda belum di-assign ke kantor."}), 400

    office = None
    distance = None
    nearest_distance = None

    for uo in user_offices:
        d = haversine(lat, lng, uo.office.lat, uo.office.lng)
        # Simpan kantor terdekat untuk pesan error yang informatif
        if nearest_distance is None or d < nearest_distance:
            nearest_distance = d
        if d <= uo.office.radius_meters:
            office = uo.office
            distance = d
            break

    if not office:
        return jsonify({
            "status":  "outside",
            "message": f"Anda di luar radius semua kantor. Jarak terdekat {int(nearest_distance)} m.",
        }), 200

    # Cek apakah sudah check-in hari ini di kantor MANAPUN (1 hari = 1 kantor)
    existing_today = AttendanceLog.query.filter(
        AttendanceLog.user_id     == current_user.id,
        AttendanceLog.work_date   == today,
        AttendanceLog.check_in_at != None,
    ).first()
    if existing_today:
        return jsonify({"status": "error", "message": "Anda sudah check-in hari ini."}), 409

    # Cek apakah ada row kosong (izin/libur) untuk kantor ini hari ini
    existing = AttendanceLog.query.filter_by(
        user_id=current_user.id, work_date=today, office_id=office.id
    ).first()

    # Hitung status: tepat waktu atau telat
    work_start_dt = now.replace(
        hour=office.work_start.hour, minute=office.work_start.minute, second=0, microsecond=0
    )
    tolerance = timedelta(minutes=office.late_tolerance_minutes)
    if now > work_start_dt + tolerance:
        late_minutes = int((now - work_start_dt).total_seconds() / 60)
        status = "late"
    else:
        late_minutes = 0
        status = "present"

    # Simpan atau update log
    if existing:
        existing.check_in_at      = now
        existing.check_in_lat     = lat
        existing.check_in_lng     = lng
        existing.gps_accuracy_meters = data.get("accuracy")
        existing.distance_meters  = round(distance, 2)
        existing.status           = status
        existing.late_minutes     = late_minutes
        existing.source           = "gps"
        log = existing
    else:
        log = AttendanceLog(
            user_id              = current_user.id,
            office_id            = office.id,
            work_date            = today,
            check_in_at          = now,
            check_in_lat         = lat,
            check_in_lng         = lng,
            gps_accuracy_meters  = data.get("accuracy"),
            distance_meters      = round(distance, 2),
            status               = status,
            late_minutes         = late_minutes,
            source               = "gps",
        )
        db.session.add(log)

    write_audit("attendance.checkin", table="attendance_logs", record_id=log.id,
                new_data={"status": status, "late_minutes": late_minutes})
    db.session.commit()

    return jsonify({
        "status":       "ok",
        "attend_status": status,
        "late_minutes": late_minutes,
        "check_in_at":  now.strftime("%H:%M"),
        "message":      "Check-in berhasil." + (f" Terlambat {late_minutes} menit." if late_minutes else ""),
    })


@employee_bp.route("/checkout", methods=["POST"])
@login_required
@role_required(ROLE_EMPLOYEE)
def checkout():
    """
    Terima JSON: { "lat": float, "lng": float }
    Hitung working_minutes dan simpan check_out_at.
    """
    data = request.get_json(silent=True) or {}
    lat  = data.get("lat")
    lng  = data.get("lng")

    if lat is None or lng is None:
        return jsonify({"status": "error", "message": "Koordinat GPS tidak diterima."}), 400

    today = today_wib()
    now   = now_wib()

    # Checkout: cari log aktif (sudah check-in, belum check-out) hari ini
    if not UserOffice.query.filter_by(user_id=current_user.id).first():
        return jsonify({"status": "error", "message": "Anda belum di-assign ke kantor."}), 400

    log = AttendanceLog.query.filter(
        AttendanceLog.user_id      == current_user.id,
        AttendanceLog.work_date    == today,
        AttendanceLog.check_in_at  != None,
        AttendanceLog.check_out_at == None,
    ).first()

    if not log:
        already_out = AttendanceLog.query.filter(
            AttendanceLog.user_id    == current_user.id,
            AttendanceLog.work_date  == today,
            AttendanceLog.check_out_at != None,
        ).first()
        if already_out:
            return jsonify({"status": "error", "message": "Anda sudah check-out hari ini."}), 409
        return jsonify({"status": "error", "message": "Anda belum check-in hari ini."}), 400

    working_minutes = int((now - log.check_in_at).total_seconds() / 60)

    log.check_out_at     = now
    log.check_out_lat    = lat
    log.check_out_lng    = lng
    log.working_minutes  = working_minutes

    write_audit("attendance.checkout", table="attendance_logs", record_id=log.id,
                new_data={"check_out_at": now.isoformat(), "working_minutes": working_minutes})
    db.session.commit()

    hours, mins = divmod(working_minutes, 60)
    return jsonify({
        "status":          "ok",
        "check_out_at":    now.strftime("%H:%M"),
        "working_minutes": working_minutes,
        "message":         f"Check-out berhasil. Durasi kerja {hours}j {mins}m.",
    })


@employee_bp.route("/history")
@login_required
@role_required(ROLE_EMPLOYEE)
def history():
    """
    Riwayat absensi bulanan karyawan.
    Query param: ?month=YYYY-MM  (default: bulan ini)
    """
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
    # Akhir bulan
    if month == 12:
        month_end = date(year + 1, 1, 1) - timedelta(days=1)
    else:
        month_end = date(year, month + 1, 1) - timedelta(days=1)

    logs = (
        AttendanceLog.query
        .filter(
            AttendanceLog.user_id   == current_user.id,
            AttendanceLog.work_date >= month_start,
            AttendanceLog.work_date <= month_end,
        )
        .order_by(AttendanceLog.work_date.desc())
        .all()
    )

    month_stats = _summarize_logs(logs)

    # Daftar bulan tersedia untuk dropdown (12 bulan ke belakang)
    available_months = _last_n_months(12)

    return render_template(
        "employee/history.html",
        logs             = logs,
        month_stats      = month_stats,
        selected_year    = year,
        selected_month   = month,
        month_label      = f"{MONTHS_ID[month]} {year}",
        available_months = available_months,
        today_label      = today_label(),
    )


@employee_bp.route("/history/data")
@login_required
@role_required(ROLE_EMPLOYEE)
def history_data():
    """
    API JSON untuk history.js — kembalikan records bulan tertentu.
    Query param: ?year=YYYY&month=M
    Response: { "records": [ { id, work_date, status, check_in_at, check_out_at,
                                late_minutes, working_minutes, office, note, source } ] }
    """
    try:
        year  = int(request.args.get("year",  today_wib().year))
        month = int(request.args.get("month", today_wib().month))
    except (ValueError, TypeError):
        year  = today_wib().year
        month = today_wib().month

    month_start = date(year, month, 1)
    month_end   = (date(year, month + 1, 1) - timedelta(days=1)
                   if month < 12 else date(year + 1, 1, 1) - timedelta(days=1))

    logs = (
        AttendanceLog.query
        .filter(
            AttendanceLog.user_id   == current_user.id,
            AttendanceLog.work_date >= month_start,
            AttendanceLog.work_date <= month_end,
        )
        .order_by(AttendanceLog.work_date.desc())
        .all()
    )

    records = []
    for log in logs:
        records.append({
            "id":              log.id,
            "work_date":       log.work_date.isoformat(),
            "status":          log.status,
            # Kirim HH:MM string, atau None jika belum ada (termasuk yang belum check-out)
            "check_in_at":     log.check_in_at.strftime("%H:%M")  if log.check_in_at  else None,
            "check_out_at":    log.check_out_at.strftime("%H:%M") if log.check_out_at else None,
            "late_minutes":    log.late_minutes or 0,
            "working_minutes": log.working_minutes,
            "office":          log.office.name if log.office else None,
            "note":            log.flag_reason or None,
            "source":          log.source,
        })

    return jsonify({"records": records})


@employee_bp.route("/leave", methods=["GET"])
@login_required
@role_required(ROLE_EMPLOYEE)
def leave():
    """Halaman pengajuan izin + riwayat pengajuan milik karyawan."""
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
    """
    Terima JSON:
        { "leave_type": "sick|day_off|extra_off",
          "start_date": "YYYY-MM-DD",
          "end_date":   "YYYY-MM-DD",
          "reason":     "..." }
    """
    data = request.get_json(silent=True) or {}

    leave_type = data.get("leave_type", "")
    if leave_type not in ("sick", "day_off", "extra_off"):
        return jsonify({"message": "Jenis izin tidak valid."}), 400

    try:
        start = date.fromisoformat(data["start_date"])
        end   = date.fromisoformat(data["end_date"])
    except (KeyError, ValueError):
        return jsonify({"message": "Tanggal tidak valid."}), 400

    if end < start:
        return jsonify({"message": "Tanggal selesai harus setelah tanggal mulai."}), 400

    # Cek duplikat pengajuan di rentang yang sama
    overlap = LeaveRequest.query.filter(
        LeaveRequest.user_id    == current_user.id,
        LeaveRequest.status.in_(["pending", "approved"]),
        LeaveRequest.start_date <= end,
        LeaveRequest.end_date   >= start,
    ).first()
    if overlap:
        return jsonify({"message": "Sudah ada pengajuan izin di tanggal tersebut."}), 409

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

    return jsonify({"status": "ok", "message": "Pengajuan izin berhasil dikirim."})


@employee_bp.route("/leave/<leave_id>/cancel", methods=["POST"])
@login_required
@role_required(ROLE_EMPLOYEE)
def leave_cancel(leave_id):
    """Batalkan pengajuan izin yang masih pending."""
    req = LeaveRequest.query.filter_by(
        id=leave_id, user_id=current_user.id, status="pending"
    ).first_or_404()

    req.status     = "cancelled"
    req.updated_at = now_wib()
    write_audit("leave.cancel", table="leave_requests", record_id=req.id)
    db.session.commit()

    return jsonify({"status": "ok", "message": "Pengajuan dibatalkan."})


# =============================================================================
#  Blueprint: manager
# =============================================================================

manager_bp = Blueprint("manager", __name__, url_prefix="/manager")


@manager_bp.route("/dashboard")
@login_required
@role_required(ROLE_MANAGER)
def dashboard():
    """
    Dashboard manajer:
    - Absensi manajer sendiri hari ini
    - Ringkasan tim (hadir, telat, belum absen)
    - Tabel absensi hari ini (semua karyawan)
    - Pengajuan izin yang pending
    """
    today = today_wib()

    # Semua kantor manajer (untuk multi-kantor GPS)
    mgr_office_rows = UserOffice.query.filter_by(user_id=current_user.id).all()
    offices = [uo.office for uo in mgr_office_rows]
    primary_uo = next((uo for uo in mgr_office_rows if uo.is_primary), None)
    office = primary_uo.office if primary_uo else (offices[0] if offices else None)

    # Log absensi manajer hari ini — ambil yang terbaru (seharusnya hanya 1 per hari)
    today_log = AttendanceLog.query.filter(
        AttendanceLog.user_id   == current_user.id,
        AttendanceLog.work_date == today,
    ).order_by(AttendanceLog.check_in_at.desc()).first() if offices else None

    # Semua karyawan (bukan manajer/eksekutif) yang aktif
    employees = User.query.filter_by(
        role=ROLE_EMPLOYEE, is_active=True, deleted_at=None
    ).all()
    employee_ids = [e.id for e in employees]

    # Log absensi semua karyawan hari ini
    logs_today = AttendanceLog.query.filter(
        AttendanceLog.user_id.in_(employee_ids),
        AttendanceLog.work_date == today,
    ).all()
    logs_by_uid = {str(l.user_id): l for l in logs_today}

    # Kantor primary semua karyawan — satu query, hindari N+1
    primary_offices = {
        str(uo.user_id): uo.office
        for uo in UserOffice.query.filter(
            UserOffice.user_id.in_(employee_ids),
            UserOffice.is_primary == True,  # noqa: E712
        ).all()
    }

    # Filter berdasarkan kantor (query param ?office_id=)
    filter_office_id = request.args.get("office_id")

    # Bangun baris tabel — field name sesuai dengan yang dibaca dashboard.html
    today_attendance = []
    for emp in employees:
        emp_office = primary_offices.get(str(emp.id))

        if filter_office_id:
            if not emp_office or str(emp_office.id) != filter_office_id:
                continue

        log = logs_by_uid.get(str(emp.id))
        today_attendance.append({
            "name":       emp.full_name,
            "department": emp.department or "—",
            "office":     emp_office.name if emp_office else "—",
            "status":     log.status if log else "absent",
            "check_in":   log.check_in_at.strftime("%H:%M") if log and log.check_in_at else None,
            "check_out":  log.check_out_at.strftime("%H:%M") if log and log.check_out_at else None,
        })

    team_stats = {
        "total":   len(today_attendance),
        "present": sum(1 for r in today_attendance if r["status"] == "present"),
        "late":    sum(1 for r in today_attendance if r["status"] == "late"),
        "absent":  sum(1 for r in today_attendance if r["status"] == "absent"),
    }

    # Pengajuan izin pending — serialisasi ke dict agar template bisa akses
    pending_leave_objs = (
        LeaveRequest.query
        .filter_by(status="pending")
        .order_by(LeaveRequest.created_at.asc())
        .limit(10)
        .all()
    )
    pending_leaves = [
        {
            "id":         leave.id,
            "name":       leave.user.full_name,
            "type_label": leave.type_label,
            "date_label": leave.date_label,
        }
        for leave in pending_leave_objs
    ]

    # Daftar kantor untuk filter tab
    all_offices = Office.query.filter_by(is_active=True).all()

    return render_template(
        "manager/dashboard.html",
        greeting          = greeting_now(),
        today_label       = today_label(),
        office            = office,
        offices           = offices,
        today_log         = today_log,
        team_stats        = team_stats,
        today_attendance  = today_attendance,   # nama sesuai dashboard.html
        pending_leaves    = pending_leaves,
        all_offices       = all_offices,
        filter_office_id  = filter_office_id,
    )


@manager_bp.route("/employees")
@login_required
@role_required(ROLE_MANAGER)
def employees():
    """Daftar semua karyawan aktif dengan pencarian."""
    q = request.args.get("q", "").strip()
    query = User.query.filter(
        User.deleted_at == None,  # noqa: E711
        User.role == ROLE_EMPLOYEE,
    )
    if q:
        query = query.filter(
            (User.full_name.ilike(f"%{q}%")) |
            (User.email.ilike(f"%{q}%")) |
            (User.department.ilike(f"%{q}%"))
        )
    users = query.order_by(User.full_name).all()
    all_offices = Office.query.filter_by(is_active=True).all()

    return render_template(
        "manager/employees.html",
        users       = users,
        all_offices = all_offices,
        search_q    = q,
    )


@manager_bp.route("/employees", methods=["POST"])
@login_required
@role_required(ROLE_MANAGER)
def employee_create():
    """
    Tambah karyawan baru.
    JSON: { full_name, email, password, department, phone, office_id }
    """
    data = request.get_json(silent=True) or {}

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

    user = User(
        full_name     = data["full_name"].strip(),
        email         = email,
        password_hash = generate_password_hash(data["password"]),
        role          = ROLE_EMPLOYEE,
        department    = (data.get("department") or "").strip() or None,
        phone         = (data.get("phone") or "").strip() or None,
        is_active     = True,
    )
    db.session.add(user)
    db.session.flush()  # Dapat id sebelum commit

    # Assign ke semua kantor aktif — kantor yang dipilih jadi primary
    all_active_offices = Office.query.filter_by(is_active=True).all()
    for off in all_active_offices:
        uo = UserOffice(
            user_id     = user.id,
            office_id   = off.id,
            is_primary  = (off.id == primary_office.id),
            assigned_by = current_user.id,
        )
        db.session.add(uo)

    write_audit("user.create", table="users", record_id=user.id,
                new_data={"email": email, "role": ROLE_EMPLOYEE,
                          "offices_assigned": len(all_active_offices)})
    db.session.commit()

    return jsonify({"status": "ok", "message": f"Karyawan {user.full_name} berhasil ditambahkan."})


@manager_bp.route("/employees/<user_id>", methods=["PUT"])
@login_required
@role_required(ROLE_MANAGER)
def employee_update(user_id):
    """Update data karyawan (nama, departemen, telepon, status aktif)."""
    user = User.query.filter_by(id=user_id, deleted_at=None).first_or_404()
    data = request.get_json(silent=True) or {}

    old = {"full_name": user.full_name, "department": user.department,
           "phone": user.phone, "is_active": user.is_active}

    if "full_name"  in data: user.full_name  = data["full_name"].strip()
    if "department" in data: user.department = data["department"].strip() or None
    if "phone"      in data: user.phone      = data["phone"].strip() or None
    if "is_active"  in data: user.is_active  = bool(data["is_active"])

    write_audit("user.update", table="users", record_id=user.id, old_data=old,
                new_data={"full_name": user.full_name, "is_active": user.is_active})
    db.session.commit()
    return jsonify({"status": "ok", "message": "Data karyawan diperbarui."})


@manager_bp.route("/employees/<user_id>", methods=["DELETE"])
@login_required
@role_required(ROLE_MANAGER)
def employee_delete(user_id):
    """Soft-delete karyawan (set deleted_at, tidak hapus data absensi)."""
    user = User.query.filter_by(id=user_id, deleted_at=None).first_or_404()
    user.deleted_at = now_wib()
    user.is_active  = False
    write_audit("user.delete", table="users", record_id=user.id)
    db.session.commit()
    return jsonify({"status": "ok", "message": f"{user.full_name} telah dinonaktifkan."})


@manager_bp.route("/employees/<user_id>/reset-password", methods=["POST"])
@login_required
@role_required(ROLE_MANAGER)
def employee_reset_password(user_id):
    """Reset password karyawan. JSON: { "new_password": "..." }"""
    user = User.query.filter_by(id=user_id, deleted_at=None).first_or_404()
    data = request.get_json(silent=True) or {}
    new_pw = data.get("new_password", "").strip()

    if len(new_pw) < 6:
        return jsonify({"message": "Password minimal 6 karakter."}), 400

    user.password_hash       = generate_password_hash(new_pw)
    user.password_changed_at = now_wib()
    write_audit("user.reset_password", table="users", record_id=user.id)
    db.session.commit()
    return jsonify({"status": "ok", "message": "Password berhasil direset."})


@manager_bp.route("/leaves")
@login_required
@role_required(ROLE_MANAGER)
def leaves():
    """Halaman approval pengajuan izin."""
    status_filter = request.args.get("status", "pending")
    query = LeaveRequest.query
    if status_filter in ("pending", "approved", "rejected", "cancelled"):
        query = query.filter_by(status=status_filter)

    leave_list = query.order_by(LeaveRequest.created_at.desc()).all()
    return render_template(
        "manager/leaves.html",
        leave_list    = leave_list,
        status_filter = status_filter,
    )


@manager_bp.route("/leaves/<leave_id>/approve", methods=["POST"])
@login_required
@role_required(ROLE_MANAGER)
def leave_approve(leave_id):
    """Setujui pengajuan izin. JSON: { "note": "..." }"""
    req  = LeaveRequest.query.filter_by(id=leave_id, status="pending").first_or_404()
    data = request.get_json(silent=True) or {}

    req.status      = "approved"
    req.reviewed_by = current_user.id
    req.reviewed_at = now_wib()
    req.manager_note = (data.get("note") or "").strip() or None

    # Update atau buat attendance_log dengan status sesuai leave_type
    attend_status_map = {"sick": "sick", "day_off": "day_off", "extra_off": "extra_off"}
    attend_status = attend_status_map.get(req.leave_type, "day_off")

    for delta in range(req.total_days):
        work_date = req.start_date + timedelta(days=delta)
        existing = AttendanceLog.query.filter_by(
            user_id=req.user_id, work_date=work_date
        ).first()
        if existing:
            existing.status           = attend_status
            existing.leave_request_id = req.id
        else:
            # Cari kantor utama user
            user_office = UserOffice.query.filter_by(
                user_id=req.user_id, is_primary=True
            ).first()
            if user_office:
                log = AttendanceLog(
                    user_id          = req.user_id,
                    office_id        = user_office.office_id,
                    work_date        = work_date,
                    status           = attend_status,
                    leave_request_id = req.id,
                    source           = "system",
                )
                db.session.add(log)

    write_audit("leave.approve", table="leave_requests", record_id=req.id)
    db.session.commit()
    return jsonify({"status": "ok", "message": "Pengajuan izin disetujui."})


@manager_bp.route("/leaves/<leave_id>/reject", methods=["POST"])
@login_required
@role_required(ROLE_MANAGER)
def leave_reject(leave_id):
    """Tolak pengajuan izin. JSON: { "note": "..." }"""
    req  = LeaveRequest.query.filter_by(id=leave_id, status="pending").first_or_404()
    data = request.get_json(silent=True) or {}
    note = (data.get("note") or "").strip()

    if not note:
        return jsonify({"message": "Alasan penolakan wajib diisi."}), 400

    req.status       = "rejected"
    req.reviewed_by  = current_user.id
    req.reviewed_at  = now_wib()
    req.manager_note = note

    write_audit("leave.reject", table="leave_requests", record_id=req.id,
                new_data={"note": note})
    db.session.commit()
    return jsonify({"status": "ok", "message": "Pengajuan izin ditolak."})


@manager_bp.route("/corrections")
@login_required
@role_required(ROLE_MANAGER)
def corrections():
    """Halaman koreksi absensi — tampilkan riwayat koreksi + form."""
    history = (
        AttendanceCorrection.query
        .order_by(AttendanceCorrection.created_at.desc())
        .limit(50)
        .all()
    )
    employees = User.query.filter_by(
        role=ROLE_EMPLOYEE, is_active=True, deleted_at=None
    ).order_by(User.full_name).all()

    return render_template(
        "manager/corrections.html",
        corrections = history,
        employees   = employees,
    )


@manager_bp.route("/corrections", methods=["POST"])
@login_required
@role_required(ROLE_MANAGER)
def correction_submit():
    """
    Koreksi absensi karyawan.
    JSON: {
        "attendance_id":   "uuid",
        "new_check_in":    "HH:MM" | null,
        "new_check_out":   "HH:MM" | null,
        "new_status":      "present|late|absent|...",
        "reason":          "teks wajib"
    }
    Nilai lama disimpan di attendance_corrections — tidak pernah dihapus.
    """
    data = request.get_json(silent=True) or {}

    attendance_id = data.get("attendance_id")
    reason        = (data.get("reason") or "").strip()

    if not attendance_id:
        return jsonify({"message": "attendance_id wajib diisi."}), 400
    if not reason:
        return jsonify({"message": "Alasan koreksi wajib diisi."}), 400

    log = AttendanceLog.query.get(attendance_id)
    if not log:
        return jsonify({"message": "Data absensi tidak ditemukan."}), 404

    # Simpan nilai lama
    correction = AttendanceCorrection(
        attendance_id    = log.id,
        corrected_by     = current_user.id,
        old_check_in_at  = log.check_in_at,
        old_check_out_at = log.check_out_at,
        old_status       = log.status,
        reason           = reason,
    )

    # Terapkan perubahan
    tz = ZoneInfo(log.office.timezone if log.office else "Asia/Jakarta")

    if data.get("new_check_in"):
        h, m = map(int, data["new_check_in"].split(":"))
        log.check_in_at = datetime.combine(log.work_date, __import__("datetime").time(h, m)).replace(tzinfo=tz)
        correction.new_check_in_at = log.check_in_at

    if data.get("new_check_out"):
        h, m = map(int, data["new_check_out"].split(":"))
        log.check_out_at = datetime.combine(log.work_date, __import__("datetime").time(h, m)).replace(tzinfo=tz)
        correction.new_check_out_at = log.check_out_at

    if data.get("new_status"):
        valid_statuses = ["present","late","absent","day_off","extra_off","sick","remote"]
        if data["new_status"] not in valid_statuses:
            return jsonify({"message": "Status tidak valid."}), 400
        log.status           = data["new_status"]
        correction.new_status = log.status

    # Recalculate working_minutes jika kedua timestamp ada
    if log.check_in_at and log.check_out_at:
        log.working_minutes = int((log.check_out_at - log.check_in_at).total_seconds() / 60)

    log.source = "correction"

    db.session.add(correction)
    write_audit("attendance.correction", table="attendance_logs", record_id=log.id,
                old_data={"status": correction.old_status},
                new_data={"status": log.status, "reason": reason})
    db.session.commit()

    return jsonify({"status": "ok", "message": "Koreksi absensi berhasil disimpan."})


@manager_bp.route("/reports")
@login_required
@role_required(ROLE_MANAGER)
def reports():
    """
    Halaman laporan bulanan per karyawan.
    Query params: ?month=YYYY-MM  &office_id=uuid
    """
    month_str        = request.args.get("month", "")
    filter_office_id = request.args.get("office_id", "")

    try:
        year, month = map(int, month_str.split("-"))
    except ValueError:
        now   = today_wib()
        year, month = now.year, now.month

    month_start = date(year, month, 1)
    month_end   = date(year, month + 1, 1) - timedelta(days=1) if month < 12 \
                  else date(year + 1, 1, 1) - timedelta(days=1)

    # Semua karyawan aktif
    emp_query = User.query.filter_by(role=ROLE_EMPLOYEE, is_active=True, deleted_at=None)
    employees = emp_query.all()

    all_offices      = Office.query.filter_by(is_active=True).all()
    available_months = _last_n_months(12)

    # Bangun summary per karyawan
    report_rows = []
    for emp in employees:
        if filter_office_id:
            primary = UserOffice.query.filter_by(user_id=emp.id, is_primary=True).first()
            if not primary or str(primary.office_id) != filter_office_id:
                continue
        logs = AttendanceLog.query.filter(
            AttendanceLog.user_id   == emp.id,
            AttendanceLog.work_date >= month_start,
            AttendanceLog.work_date <= month_end,
        ).all()
        stats = _summarize_logs(logs)
        report_rows.append({"user": emp, "stats": stats, "logs": logs})

    return render_template(
        "manager/reports.html",
        report_rows      = report_rows,
        all_offices      = all_offices,
        available_months = available_months,
        selected_year    = year,
        selected_month   = month,
        month_label      = f"{MONTHS_ID[month]} {year}",
        filter_office_id = filter_office_id,
    )


@manager_bp.route("/reports/download")
@login_required
@role_required(ROLE_MANAGER)
def reports_download():
    """
    Unduh laporan bulanan sebagai CSV.
    Menggunakan modul csv bawaan Python — tidak perlu library tambahan.
    """
    month_str        = request.args.get("month", "")
    filter_office_id = request.args.get("office_id", "")

    try:
        year, month = map(int, month_str.split("-"))
    except ValueError:
        now   = today_wib()
        year, month = now.year, now.month

    month_start = date(year, month, 1)
    month_end   = date(year, month + 1, 1) - timedelta(days=1) if month < 12 \
                  else date(year + 1, 1, 1) - timedelta(days=1)

    employees = User.query.filter_by(role=ROLE_EMPLOYEE, is_active=True, deleted_at=None).all()

    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow([
        "Nama", "Email", "Departemen",
        "Hadir", "Terlambat", "Absen", "Sakit", "Izin",
        "Total Hari Kerja", "Rata-rata Jam Kerja",
    ])

    for emp in employees:
        if filter_office_id:
            primary = UserOffice.query.filter_by(user_id=emp.id, is_primary=True).first()
            if not primary or str(primary.office_id) != filter_office_id:
                continue
        logs = AttendanceLog.query.filter(
            AttendanceLog.user_id   == emp.id,
            AttendanceLog.work_date >= month_start,
            AttendanceLog.work_date <= month_end,
        ).all()
        s = _summarize_logs(logs)
        working_minutes_list = [l.working_minutes for l in logs if l.working_minutes]
        avg_hours = (
            round(sum(working_minutes_list) / len(working_minutes_list) / 60, 1)
            if working_minutes_list else 0
        )
        writer.writerow([
            emp.full_name, emp.email, emp.department or "-",
            s["present"], s["late"], s["absent"], s["sick"], s["day_off"] + s["extra_off"],
            len(logs), avg_hours,
        ])

    output.seek(0)
    filename = f"laporan_{year}_{month:02d}.csv"
    return send_file(
        io.BytesIO(output.getvalue().encode("utf-8-sig")),  # utf-8-sig agar Excel bisa buka
        mimetype       = "text/csv",
        as_attachment  = True,
        download_name  = filename,
    )


@manager_bp.route("/offices")
@login_required
@role_required(ROLE_MANAGER)
def offices():
    """Halaman pengaturan kantor (GPS, jam kerja, radius)."""
    all_offices = Office.query.filter_by(is_active=True).all()
    return render_template("manager/offices.html", offices=all_offices)


@manager_bp.route("/offices/<office_id>", methods=["PUT"])
@login_required
@role_required(ROLE_MANAGER)
def office_update(office_id):
    """
    Update konfigurasi kantor.
    JSON: { latitude, longitude, radius_meters, work_start, work_end,
            late_tolerance_minutes, name, address }
    """
    office = Office.query.get_or_404(office_id)
    data   = request.get_json(silent=True) or {}

    old = {
        "latitude": float(office.latitude), "longitude": float(office.longitude),
        "radius_meters": office.radius_meters,
    }

    if "name"                   in data: office.name                   = data["name"].strip()
    if "address"                in data: office.address                = data["address"].strip()
    if "latitude"               in data: office.latitude               = float(data["latitude"])
    if "longitude"              in data: office.longitude              = float(data["longitude"])
    if "radius_meters"          in data: office.radius_meters          = int(data["radius_meters"])
    if "late_tolerance_minutes" in data: office.late_tolerance_minutes = int(data["late_tolerance_minutes"])

    # work_start / work_end dikirim sebagai "HH:MM"
    if "work_start" in data:
        h, m = map(int, data["work_start"].split(":"))
        office.work_start = __import__("datetime").time(h, m)
    if "work_end" in data:
        h, m = map(int, data["work_end"].split(":"))
        office.work_end = __import__("datetime").time(h, m)

    write_audit("office.update", table="offices", record_id=office.id,
                old_data=old,
                new_data={"latitude": float(office.latitude), "longitude": float(office.longitude)})
    db.session.commit()
    return jsonify({"status": "ok", "message": f"Pengaturan {office.name} diperbarui."})



@manager_bp.route("/checkin", methods=["POST"])
@login_required
@role_required(ROLE_MANAGER)
def manager_checkin():
    """
    Check-in manajer — logika sama dengan employee.
    JSON: { lat, lng, accuracy }
    """
    data = request.get_json(silent=True) or {}
    lat  = data.get("lat")
    lng  = data.get("lng")

    if lat is None or lng is None:
        return jsonify({"status": "error", "message": "Koordinat GPS tidak diterima."}), 400

    today = today_wib()
    now   = now_wib()

    # Ambil semua kantor manager, cari yang dalam radius
    user_offices = UserOffice.query.filter_by(user_id=current_user.id).all()
    if not user_offices:
        return jsonify({"status": "error", "message": "Anda belum di-assign ke kantor."}), 400

    office = None
    distance = None
    nearest_distance = None

    for uo in user_offices:
        d = haversine(lat, lng, uo.office.lat, uo.office.lng)
        if nearest_distance is None or d < nearest_distance:
            nearest_distance = d
        if d <= uo.office.radius_meters:
            office = uo.office
            distance = d
            break

    if not office:
        return jsonify({
            "status":  "outside",
            "message": f"Anda di luar radius semua kantor. Jarak terdekat {int(nearest_distance)} m.",
        }), 200

    # Cek apakah sudah check-in hari ini di kantor MANAPUN (1 hari = 1 kantor)
    existing_today = AttendanceLog.query.filter(
        AttendanceLog.user_id     == current_user.id,
        AttendanceLog.work_date   == today,
        AttendanceLog.check_in_at != None,
    ).first()
    if existing_today:
        return jsonify({"status": "error", "message": "Anda sudah check-in hari ini."}), 409

    # Cek apakah ada row kosong (izin/libur) untuk kantor ini hari ini
    existing = AttendanceLog.query.filter_by(
        user_id=current_user.id, work_date=today, office_id=office.id
    ).first()

    work_start_dt = now.replace(
        hour=office.work_start.hour, minute=office.work_start.minute, second=0, microsecond=0
    )
    tolerance = timedelta(minutes=office.late_tolerance_minutes)
    if now > work_start_dt + tolerance:
        late_minutes = int((now - work_start_dt).total_seconds() / 60)
        status = "late"
    else:
        late_minutes = 0
        status = "present"

    if existing:
        existing.check_in_at         = now
        existing.check_in_lat        = lat
        existing.check_in_lng        = lng
        existing.gps_accuracy_meters = data.get("accuracy")
        existing.distance_meters     = round(distance, 2)
        existing.status              = status
        existing.late_minutes        = late_minutes
        existing.source              = "gps"
        log = existing
    else:
        log = AttendanceLog(
            user_id              = current_user.id,
            office_id            = office.id,
            work_date            = today,
            check_in_at          = now,
            check_in_lat         = lat,
            check_in_lng         = lng,
            gps_accuracy_meters  = data.get("accuracy"),
            distance_meters      = round(distance, 2),
            status               = status,
            late_minutes         = late_minutes,
            source               = "gps",
        )
        db.session.add(log)

    write_audit("attendance.checkin", table="attendance_logs", record_id=log.id,
                new_data={"status": status, "late_minutes": late_minutes, "role": "manager"})
    db.session.commit()

    return jsonify({
        "status":        "ok",
        "attend_status": status,
        "late_minutes":  late_minutes,
        "check_in_at":   now.strftime("%H:%M"),
        "message":       "Check-in berhasil." + (f" Terlambat {late_minutes} menit." if late_minutes else ""),
    })


@manager_bp.route("/checkout", methods=["POST"])
@login_required
@role_required(ROLE_MANAGER)
def manager_checkout():
    """
    Check-out manajer — logika sama dengan employee.
    JSON: { lat, lng, accuracy }
    """
    data = request.get_json(silent=True) or {}
    lat  = data.get("lat")
    lng  = data.get("lng")

    if lat is None or lng is None:
        return jsonify({"status": "error", "message": "Koordinat GPS tidak diterima."}), 400

    today = today_wib()
    now   = now_wib()

    # Checkout manager: cari log aktif (sudah check-in, belum check-out) hari ini
    if not UserOffice.query.filter_by(user_id=current_user.id).first():
        return jsonify({"status": "error", "message": "Anda belum di-assign ke kantor."}), 400

    log = AttendanceLog.query.filter(
        AttendanceLog.user_id      == current_user.id,
        AttendanceLog.work_date    == today,
        AttendanceLog.check_in_at  != None,
        AttendanceLog.check_out_at == None,
    ).first()

    if not log:
        already_out = AttendanceLog.query.filter(
            AttendanceLog.user_id    == current_user.id,
            AttendanceLog.work_date  == today,
            AttendanceLog.check_out_at != None,
        ).first()
        if already_out:
            return jsonify({"status": "error", "message": "Anda sudah check-out hari ini."}), 409
        return jsonify({"status": "error", "message": "Anda belum check-in hari ini."}), 400

    working_minutes = int((now - log.check_in_at).total_seconds() / 60)

    log.check_out_at    = now
    log.check_out_lat   = lat
    log.check_out_lng   = lng
    log.working_minutes = working_minutes

    write_audit("attendance.checkout", table="attendance_logs", record_id=log.id,
                new_data={"check_out_at": now.isoformat(), "working_minutes": working_minutes, "role": "manager"})
    db.session.commit()

    hours, mins = divmod(working_minutes, 60)
    return jsonify({
        "status":          "ok",
        "check_out_at":    now.strftime("%H:%M"),
        "working_minutes": working_minutes,
        "message":         f"Check-out berhasil. Durasi kerja {hours}j {mins}m.",
    })


# =============================================================================
#  Blueprint: executive
# =============================================================================

executive_bp = Blueprint("executive", __name__, url_prefix="/executive")


@executive_bp.route("/dashboard")
@login_required
@role_required(ROLE_EXECUTIVE)
def dashboard():
    """
    Dashboard eksekutif (read-only):
    - Kartu ringkasan per kantor (% kehadiran, telat, headcount aktif)
    - Data tren 30 hari untuk Chart.js
    """
    today  = today_wib()
    offices = Office.query.filter_by(is_active=True).all()

    office_cards = []
    for office in offices:
        # Semua karyawan di kantor ini
        employee_ids = [
            uo.user_id for uo in UserOffice.query.filter_by(
                office_id=office.id, is_primary=True
            ).all()
            if uo.user.role == ROLE_EMPLOYEE and uo.user.is_active
        ]
        total = len(employee_ids)

        logs_today = AttendanceLog.query.filter(
            AttendanceLog.user_id.in_(employee_ids),
            AttendanceLog.work_date == today,
        ).all()

        present = sum(1 for l in logs_today if l.status in ("present", "late"))
        late    = sum(1 for l in logs_today if l.status == "late")
        pct     = round(present / total * 100) if total else 0

        office_cards.append({
            "office":  office,
            "total":   total,
            "present": present,
            "late":    late,
            "pct":     pct,
        })

    # Tren 30 hari — satu titik per hari per kantor (untuk Chart.js)
    trend_data = _build_trend(offices, days=30)

    return render_template(
        "executive/dashboard.html",
        greeting      = greeting_now(),
        today_label   = today_label(),
        office_cards  = office_cards,
        trend_data    = trend_data,
    )


@executive_bp.route("/report/download")
@login_required
@role_required(ROLE_EXECUTIVE)
def report_download():
    """
    Eksekutif mengunduh laporan bulanan gabungan semua kantor sebagai CSV.
    Query param: ?month=YYYY-MM
    """
    month_str = request.args.get("month", "")
    try:
        year, month = map(int, month_str.split("-"))
    except ValueError:
        now   = today_wib()
        year, month = now.year, now.month

    month_start = date(year, month, 1)
    month_end   = date(year, month + 1, 1) - timedelta(days=1) if month < 12 \
                  else date(year + 1, 1, 1) - timedelta(days=1)

    employees = User.query.filter_by(
        role=ROLE_EMPLOYEE, is_active=True, deleted_at=None
    ).order_by(User.full_name).all()

    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow([
        "Nama", "Email", "Departemen", "Kantor",
        "Hadir", "Terlambat", "Absen", "Sakit", "Izin",
        "Rata-rata Jam Kerja",
    ])

    for emp in employees:
        primary = UserOffice.query.filter_by(user_id=emp.id, is_primary=True).first()
        office_name = primary.office.name if primary else "-"

        logs = AttendanceLog.query.filter(
            AttendanceLog.user_id   == emp.id,
            AttendanceLog.work_date >= month_start,
            AttendanceLog.work_date <= month_end,
        ).all()
        s = _summarize_logs(logs)
        wm = [l.working_minutes for l in logs if l.working_minutes]
        avg = round(sum(wm) / len(wm) / 60, 1) if wm else 0

        writer.writerow([
            emp.full_name, emp.email, emp.department or "-", office_name,
            s["present"], s["late"], s["absent"], s["sick"],
            s["day_off"] + s["extra_off"], avg,
        ])

    output.seek(0)
    filename = f"laporan_eksekutif_{year}_{month:02d}.csv"
    return send_file(
        io.BytesIO(output.getvalue().encode("utf-8-sig")),
        mimetype      = "text/csv",
        as_attachment = True,
        download_name = filename,
    )


# =============================================================================
#  Private helpers
# =============================================================================

def _summarize_logs(logs) -> dict:
    """Hitung ringkasan dari list AttendanceLog."""
    result = {"present": 0, "late": 0, "absent": 0,
              "sick": 0, "day_off": 0, "extra_off": 0, "remote": 0}
    for log in logs:
        key = log.status if log.status in result else "absent"
        result[key] += 1
    return result


def _last_n_months(n: int) -> list[dict]:
    """
    Kembalikan list dict {year, month, label} untuk n bulan ke belakang.
    Dipakai untuk dropdown filter bulan di halaman history dan reports.
    """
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


def _build_trend(offices, days: int = 30) -> list[dict]:
    """
    Bangun data tren kehadiran untuk Chart.js.
    Kembalikan list of { date, office_name, pct }.
    """
    today = today_wib()
    result = []
    for delta in range(days - 1, -1, -1):
        d = today - timedelta(days=delta)
        for office in offices:
            employee_ids = [
                uo.user_id for uo in UserOffice.query.filter_by(
                    office_id=office.id, is_primary=True
                ).all()
            ]
            if not employee_ids:
                continue
            total = len(employee_ids)
            present = AttendanceLog.query.filter(
                AttendanceLog.user_id.in_(employee_ids),
                AttendanceLog.work_date == d,
                AttendanceLog.status.in_(["present", "late"]),
            ).count()
            result.append({
                "date":        d.isoformat(),
                "office_name": office.name,
                "pct":         round(present / total * 100) if total else 0,
            })
    return result