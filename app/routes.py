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
import json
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
from flask_babel import lazy_gettext as _l, gettext as _
from werkzeug.security import check_password_hash
from werkzeug.security import generate_password_hash as _gen_hash

def generate_password_hash(password):
    """Paksa pbkdf2:sha256 agar kompatibel lintas versi Werkzeug (2.x vs 3.x)."""
    return _gen_hash(password, method="pbkdf2:sha256")

# ---------------------------------------------------------------------------
# Import models — sesuaikan nama modul dengan struktur project Anda.
# Diasumsikan models.py berada di folder yang sama (app/models.py).
# ---------------------------------------------------------------------------
from sqlalchemy.orm import joinedload

from .models import (
    AttendanceCorrection,
    AttendanceLog,
    AuditLog,
    CompanyDayOff,
    LeaveRequest,
    Notification,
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
    dphi = math.radians(lat2 - lat1)
    dlambda = math.radians(lng2 - lng1)
    a = math.sin(dphi / 2) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(dlambda / 2) ** 2
    return R * 2 * math.atan2(math.sqrt(a), math.sqrt(1 - a))


def write_audit(action: str, table: str = None, record_id=None,
                old_data: dict = None, new_data: dict = None) -> None:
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
    except Exception:
        pass


# =============================================================================
#  Dekorator role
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

    remember = bool(data.get("remember", False))
    user = User.query.filter_by(email=email, deleted_at=None).first()
    if not user or not check_password_hash(user.password_hash, password):
        return jsonify({"message": _("Email atau kata sandi salah.")}), 401
    if not user.is_active:
        return jsonify({"message": _("Akun Anda dinonaktifkan. Hubungi manajer.")}), 401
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
    today = today_wib()

    user_office_rows = UserOffice.query.filter_by(user_id=current_user.id).all()
    offices = [uo.office for uo in user_office_rows]
    primary_uo = next((uo for uo in user_office_rows if uo.is_primary), None)
    office = primary_uo.office if primary_uo else (offices[0] if offices else None)

    today_log = AttendanceLog.query.filter(
        AttendanceLog.user_id   == current_user.id,
        AttendanceLog.work_date == today,
    ).order_by(AttendanceLog.check_in_at.desc()).first() if offices else None

    month_start = today.replace(day=1)
    logs_month = AttendanceLog.query.filter(
        AttendanceLog.user_id   == current_user.id,
        AttendanceLog.work_date >= month_start,
        AttendanceLog.work_date <= today,
    ).all()

    month_stats = _summarize_logs(logs_month)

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
    data = request.get_json(silent=True) or {}
    lat  = data.get("lat")
    lng  = data.get("lng")

    if lat is None or lng is None:
        return jsonify({"status": "error", "message": _("Koordinat GPS tidak diterima.")}), 400

    today = today_wib()
    now   = now_wib()

    user_offices = UserOffice.query.filter_by(user_id=current_user.id).all()
    if not user_offices:
        return jsonify({"status": "error", "message": _("Anda belum di-assign ke kantor.")}), 400

    office = None
    distance = None
    nearest_distance = None

    for uo in user_offices:
        d = haversine(lat, lng, float(uo.office.latitude), float(uo.office.longitude))
        if nearest_distance is None or d < nearest_distance:
            nearest_distance = d
        if d <= uo.office.radius_meters:
            office = uo.office
            distance = d
            break

    if not office:
        return jsonify({
            "status":  "outside",
            "message": _("Anda di luar radius semua kantor. Jarak terdekat %(dist)s m.", dist=int(nearest_distance)),
        }), 200

    existing_today = AttendanceLog.query.filter(
        AttendanceLog.user_id     == current_user.id,
        AttendanceLog.work_date   == today,
        AttendanceLog.check_in_at != None,
    ).first()
    if existing_today:
        return jsonify({"status": "error", "message": _("Anda sudah check-in hari ini.")}), 409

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

    if late_minutes:
        msg = _("Check-in berhasil. Terlambat %(menit)s menit.", menit=late_minutes)
    else:
        msg = _("Check-in berhasil.")

    return jsonify({
        "status":        "ok",
        "attend_status": status,
        "late_minutes":  late_minutes,
        "check_in_at":   now.strftime("%H:%M"),
        "message":       msg,
    })


@employee_bp.route("/checkout", methods=["POST"])
@login_required
@role_required(ROLE_EMPLOYEE)
def checkout():
    data = request.get_json(silent=True) or {}
    lat  = data.get("lat")
    lng  = data.get("lng")

    if lat is None or lng is None:
        return jsonify({"status": "error", "message": _("Koordinat GPS tidak diterima.")}), 400

    today = today_wib()
    now   = now_wib()

    if not UserOffice.query.filter_by(user_id=current_user.id).first():
        return jsonify({"status": "error", "message": _("Anda belum di-assign ke kantor.")}), 400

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
            return jsonify({"status": "error", "message": _("Anda sudah check-out hari ini.")}), 409
        return jsonify({"status": "error", "message": _("Anda belum check-in hari ini.")}), 400

    # MySQL menyimpan DATETIME tanpa timezone (naive). Pastikan keduanya naive
    # sebelum dikurangi agar tidak crash "can't subtract offset-naive and offset-aware".
    check_in_naive = log.check_in_at.replace(tzinfo=None) if log.check_in_at.tzinfo else log.check_in_at
    now_naive      = now.replace(tzinfo=None)
    working_minutes = max(0, int((now_naive - check_in_naive).total_seconds() / 60))

    log.check_out_at     = now_naive
    log.check_out_lat    = lat
    log.check_out_lng    = lng
    log.working_minutes  = working_minutes

    write_audit("attendance.checkout", table="attendance_logs", record_id=log.id,
                new_data={"check_out_at": now_naive.isoformat(), "working_minutes": working_minutes})
    db.session.commit()

    hours, mins = divmod(working_minutes, 60)
    return jsonify({
        "status":          "ok",
        "check_out_at":    now_naive.strftime("%H:%M"),
        "working_minutes": working_minutes,
        "message":         _("Check-out berhasil. Durasi kerja %(jam)sj %(menit)sm.", jam=hours, menit=mins),
    })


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
    data = request.get_json(silent=True) or {}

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

    req.status     = "cancelled"
    req.updated_at = now_wib()
    write_audit("leave.cancel", table="leave_requests", record_id=req.id)
    db.session.commit()

    return jsonify({"status": "ok", "message": _("Pengajuan dibatalkan.")})


@employee_bp.route("/offices.json")
@login_required
@role_required(ROLE_EMPLOYEE)
def employee_offices_json():
    """Return current user's assigned offices as fresh JSON (used by GPS.js)."""
    user_office_rows = UserOffice.query.filter_by(user_id=current_user.id).all()
    offices = []
    for uo in user_office_rows:
        o = uo.office
        if o and o.is_active:
            offices.append({
                "id":            str(o.id),
                "name":          o.name,
                "lat":           float(o.latitude),
                "lng":           float(o.longitude),
                "radius_meters": int(o.radius_meters),
            })
    return jsonify({"offices": offices})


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
    offices = [uo.office for uo in mgr_office_rows]
    primary_uo = next((uo for uo in mgr_office_rows if uo.is_primary), None)
    office = primary_uo.office if primary_uo else (offices[0] if offices else None)

    today_log = AttendanceLog.query.filter(
        AttendanceLog.user_id   == current_user.id,
        AttendanceLog.work_date == today,
    ).order_by(AttendanceLog.check_in_at.desc()).first() if offices else None

    employees = User.query.filter_by(
        role=ROLE_EMPLOYEE, is_active=True, deleted_at=None
    ).all()
    employee_ids = [e.id for e in employees]

    logs_today = AttendanceLog.query.filter(
        AttendanceLog.user_id.in_(employee_ids),
        AttendanceLog.work_date == today,
    ).all()
    logs_by_uid = {str(l.user_id): l for l in logs_today}

    primary_offices = {
        str(uo.user_id): uo.office
        for uo in UserOffice.query.filter(
            UserOffice.user_id.in_(employee_ids),
            UserOffice.is_primary == True,  # noqa: E712
        ).all()
    }

    filter_office_id = request.args.get("office_id")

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
    pending_leaves = [
        {
            "id":         leave.id,
            "name":       leave.user.full_name,
            "type_label": leave.type_label,
            "date_label": leave.date_label,
        }
        for leave in pending_leave_objs
    ]

    all_offices = Office.query.filter_by(is_active=True).all()

    return render_template(
        "manager/dashboard.html",
        greeting          = greeting_now(),
        today_label       = today_label(),
        office            = office,
        offices           = offices,
        today_log         = today_log,
        team_stats        = team_stats,
        today_attendance  = today_attendance,
        pending_leaves    = pending_leaves,
        all_offices       = all_offices,
        filter_office_id  = filter_office_id,
    )


@manager_bp.route("/employees")
@login_required
@role_required(ROLE_MANAGER)
def employees():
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
    data = request.get_json(silent=True) or {}

    required = ["full_name", "email", "password", "office_id"]
    missing  = [k for k in required if not data.get(k)]
    if missing:
        return jsonify({"message": _("Field wajib: %(fields)s", fields=', '.join(missing))}), 400

    email = data["email"].strip().lower()
    if User.query.filter_by(email=email).first():
        return jsonify({"message": _("Email sudah terdaftar.")}), 409

    primary_office = Office.query.get(data["office_id"])
    if not primary_office:
        return jsonify({"message": _("Kantor tidak ditemukan.")}), 400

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
    db.session.flush()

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

    return jsonify({"status": "ok", "message": _("Karyawan %(name)s berhasil ditambahkan.", name=user.full_name)})


@manager_bp.route("/employees/<user_id>", methods=["PUT"])
@login_required
@role_required(ROLE_MANAGER)
def employee_update(user_id):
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
    return jsonify({"status": "ok", "message": _("Data karyawan diperbarui.")})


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
    user = User.query.filter_by(id=user_id, deleted_at=None).first_or_404()
    data = request.get_json(silent=True) or {}
    new_pw = data.get("new_password", "").strip()

    if len(new_pw) < 6:
        return jsonify({"message": _("Password minimal 6 karakter.")}), 400

    user.password_hash       = generate_password_hash(new_pw)
    user.password_changed_at = now_wib()
    write_audit("user.reset_password", table="users", record_id=user.id)
    db.session.commit()
    return jsonify({"status": "ok", "message": _("Password berhasil direset.")})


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

    write_audit("leave.reject", table="leave_requests", record_id=req.id,
                new_data={"note": note})
    db.session.commit()
    return jsonify({"status": "ok", "message": _("Pengajuan izin ditolak.")})


@manager_bp.route("/leaves", methods=["POST"])
@login_required
@role_required(ROLE_MANAGER)
def manager_leave_submit():
    data = request.get_json(silent=True) or {}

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
    write_audit(
        "leave.submit",
        table     = "leave_requests",
        record_id = req.id,
        new_data  = {"leave_type": leave_type, "start_date": str(start),
                     "end_date": str(end), "role": "manager"},
    )
    db.session.commit()

    return jsonify({
        "status":  "ok",
        "message": _("Pengajuan izin berhasil dikirim. Menunggu persetujuan manajer lain."),
    })


@manager_bp.route("/leaves/<leave_id>/cancel", methods=["POST"])
@login_required
@role_required(ROLE_MANAGER)
def manager_leave_cancel(leave_id):
    req = LeaveRequest.query.filter_by(
        id      = leave_id,
        user_id = current_user.id,
        status  = "pending",
    ).first_or_404()

    req.status     = "cancelled"
    req.updated_at = now_wib()
    write_audit("leave.cancel", table="leave_requests", record_id=req.id,
                new_data={"role": "manager"})
    db.session.commit()

    return jsonify({"status": "ok", "message": _("Pengajuan dibatalkan.")})


@manager_bp.route("/corrections")
@login_required
@role_required(ROLE_MANAGER)
def corrections():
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
    data = request.get_json(silent=True) or {}

    attendance_id = data.get("attendance_id")
    reason        = (data.get("reason") or "").strip()

    if not attendance_id:
        return jsonify({"message": _("attendance_id wajib diisi.")}), 400
    if not reason:
        return jsonify({"message": _("Alasan koreksi wajib diisi.")}), 400

    log = AttendanceLog.query.get(attendance_id)
    if not log:
        return jsonify({"message": _("Data absensi tidak ditemukan.")}), 404

    correction = AttendanceCorrection(
        attendance_id    = log.id,
        corrected_by     = current_user.id,
        old_check_in_at  = log.check_in_at,
        old_check_out_at = log.check_out_at,
        old_status       = log.status,
        reason           = reason,
    )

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
            return jsonify({"message": _("Status tidak valid.")}), 400
        log.status           = data["new_status"]
        correction.new_status = log.status

    if log.check_in_at and log.check_out_at:
        log.working_minutes = int((log.check_out_at - log.check_in_at).total_seconds() / 60)

    log.source = "correction"

    db.session.add(correction)
    write_audit("attendance.correction", table="attendance_logs", record_id=log.id,
                old_data={"status": correction.old_status},
                new_data={"status": log.status, "reason": reason})
    db.session.commit()

    return jsonify({"status": "ok", "message": _("Koreksi absensi berhasil disimpan.")})


@manager_bp.route("/attendance-log")
@login_required
@role_required(ROLE_MANAGER)
def attendance_log_lookup():
    user_id_str = request.args.get("user_id", "").strip()
    date_str    = request.args.get("date",    "").strip()

    if not user_id_str or not date_str:
        return jsonify({"message": _("Parameter user_id dan date wajib diisi.")}), 400

    try:
        work_date = date.fromisoformat(date_str)
    except ValueError:
        return jsonify({"message": _("Format tanggal tidak valid. Gunakan YYYY-MM-DD.")}), 400

    user = User.query.filter_by(
        id=user_id_str, role=ROLE_EMPLOYEE, deleted_at=None
    ).first()
    if not user:
        return jsonify({"message": _("Karyawan tidak ditemukan.")}), 404

    user_office = UserOffice.query.filter_by(
        user_id=user_id_str, is_primary=True
    ).first()

    office_data = {}
    if user_office and user_office.office:
        office = user_office.office
        office_data = {
            "work_start":     office.work_start.strftime("%H:%M"),
            "late_tolerance": office.late_tolerance_minutes,
            "office_name":    office.name,
        }
    else:
        office_data = {"work_start": None, "late_tolerance": 0, "office_name": None}

    log = AttendanceLog.query.filter_by(
        user_id=user_id_str, work_date=work_date
    ).first()

    if not log:
        return jsonify({
            "message": _("Data absensi %(name)s pada %(date)s tidak ditemukan.",
                         name=user.full_name,
                         date=work_date.strftime('%d/%m/%Y')),
            "no_log":  True,
            **office_data,
        }), 404

    return jsonify({
        "id":           log.id,
        "check_in":     log.check_in_at.strftime("%H:%M")  if log.check_in_at  else None,
        "check_out":    log.check_out_at.strftime("%H:%M") if log.check_out_at else None,
        "status":       log.status,
        "status_label": log.status_label,
        "work_date":    str(log.work_date),
        **office_data,
    })


@manager_bp.route("/corrections/create-log", methods=["POST"])
@login_required
@role_required(ROLE_MANAGER)
def correction_create_log():
    data      = request.get_json(silent=True) or {}
    user_id   = (data.get("user_id")   or "").strip()
    date_str  = (data.get("work_date") or "").strip()
    check_in  = (data.get("check_in")  or "").strip()
    reason    = (data.get("reason")    or "").strip()

    if not user_id:
        return jsonify({"message": _("user_id wajib diisi.")}), 400
    if not date_str:
        return jsonify({"message": _("work_date wajib diisi.")}), 400
    if not check_in:
        return jsonify({"message": _("Jam check-in wajib diisi.")}), 400
    if not reason:
        return jsonify({"message": _("Alasan wajib diisi.")}), 400

    try:
        work_date = date.fromisoformat(date_str)
    except ValueError:
        return jsonify({"message": _("Format tanggal tidak valid.")}), 400

    new_status = data.get("status", "present")
    valid_statuses = ["present", "late", "absent", "day_off", "extra_off", "sick", "remote"]
    if new_status not in valid_statuses:
        return jsonify({"message": _("Status tidak valid.")}), 400

    user = User.query.filter_by(
        id=user_id, role=ROLE_EMPLOYEE, deleted_at=None
    ).first()
    if not user:
        return jsonify({"message": _("Karyawan tidak ditemukan.")}), 404

    existing = AttendanceLog.query.filter_by(
        user_id=user_id, work_date=work_date
    ).first()
    if existing:
        return jsonify({
            "message": _("Data absensi sudah ada untuk tanggal tersebut. Gunakan fitur Koreksi biasa.")
        }), 409

    user_office = UserOffice.query.filter_by(
        user_id=user_id, is_primary=True
    ).first()
    if not user_office:
        return jsonify({"message": _("Karyawan belum di-assign ke kantor.")}), 400

    tz = ZoneInfo(user_office.office.timezone if user_office.office else "Asia/Jakarta")

    h_in, m_in  = map(int, check_in.split(":"))
    check_in_dt = datetime.combine(work_date, __import__("datetime").time(h_in, m_in)).replace(tzinfo=tz)

    check_out_dt    = None
    working_minutes = None
    check_out_str   = (data.get("check_out") or "").strip()
    if check_out_str:
        h_out, m_out = map(int, check_out_str.split(":"))
        check_out_dt = datetime.combine(work_date, __import__("datetime").time(h_out, m_out)).replace(tzinfo=tz)
        if check_out_dt > check_in_dt:
            working_minutes = int((check_out_dt - check_in_dt).total_seconds() / 60)

    late_minutes = 0
    if new_status == "late" and user_office.office:
        office      = user_office.office
        work_start  = datetime.combine(work_date, office.work_start).replace(tzinfo=tz)
        late_minutes = max(0, int((check_in_dt - work_start).total_seconds() / 60))

    log = AttendanceLog(
        user_id         = user_id,
        office_id       = user_office.office_id,
        work_date       = work_date,
        check_in_at     = check_in_dt,
        check_out_at    = check_out_dt,
        status          = new_status,
        late_minutes    = late_minutes,
        working_minutes = working_minutes,
        source          = "correction",
    )
    db.session.add(log)
    db.session.flush()

    correction = AttendanceCorrection(
        attendance_id    = log.id,
        corrected_by     = current_user.id,
        old_check_in_at  = None,
        old_check_out_at = None,
        old_status       = None,
        new_check_in_at  = check_in_dt,
        new_check_out_at = check_out_dt,
        new_status       = new_status,
        reason           = reason,
    )
    db.session.add(correction)

    write_audit(
        "attendance.create_manual",
        table    = "attendance_logs",
        record_id = log.id,
        new_data = {
            "user_id":   user_id,
            "work_date": date_str,
            "status":    new_status,
            "reason":    reason,
        },
    )
    db.session.commit()

    return jsonify({
        "status":  "ok",
        "message": _("Absensi manual untuk %(name)s pada %(date)s berhasil dibuat.",
                     name=user.full_name, date=date_str),
    })


@manager_bp.route("/reports")
@login_required
@role_required(ROLE_MANAGER)
def reports():
    filter_office_id = request.args.get("office_id", "")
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
        range_end   = (date(year, month + 1, 1) - timedelta(days=1)
                       if month < 12 else date(year + 1, 1, 1) - timedelta(days=1))

    year  = range_start.year
    month = range_start.month

    all_offices      = Office.query.filter_by(is_active=True).all()
    available_months = _last_n_months(12)

    log_query = (
        AttendanceLog.query
        .join(User, AttendanceLog.user_id == User.id)
        .filter(
            User.deleted_at == None,  # noqa: E711
            User.is_active  == True,
            User.role.in_(["employee", "manager"]),
            AttendanceLog.work_date >= range_start,
            AttendanceLog.work_date <= range_end,
        )
        .options(joinedload(AttendanceLog.user))
        .order_by(User.full_name, AttendanceLog.work_date)
    )

    if filter_office_id:
        log_query = log_query.join(
            UserOffice,
            (UserOffice.user_id == AttendanceLog.user_id) & (UserOffice.is_primary == True),  # noqa: E712
        ).filter(UserOffice.office_id == filter_office_id)

    all_logs = log_query.all()

    log_ids = [lg.id for lg in all_logs]
    corrections_map: dict = {}
    if log_ids:
        corr_rows = (
            db.session.query(
                AttendanceCorrection.attendance_id,
                User.full_name,
            )
            .join(User, AttendanceCorrection.corrected_by == User.id, isouter=True)
            .filter(AttendanceCorrection.attendance_id.in_(log_ids))
            .order_by(
                AttendanceCorrection.attendance_id,
                AttendanceCorrection.created_at.desc(),
            )
            .all()
        )
        for log_id, corrector_name in corr_rows:
            if log_id not in corrections_map:
                corrections_map[log_id] = corrector_name or ""

    for lg in all_logs:
        lg.corrector_name = corrections_map.get(lg.id, "")

    from itertools import groupby
    report_rows = []
    for _emp_id, group in groupby(all_logs, key=lambda lg: lg.user_id):
        logs = list(group)
        emp  = logs[0].user
        stats = _summarize_logs(logs)
        report_rows.append({"user": emp, "stats": stats, "logs": logs})

    # ── Hitung hari kerja per karyawan (termasuk Sabtu/Minggu jika jadwal kerja) ──
    # Ambil semua libur perusahaan dalam rentang sekali query
    all_company_dayoffs = CompanyDayOff.query.filter(
        CompanyDayOff.date >= range_start,
        CompanyDayOff.date <= range_end,
    ).all()

    # Cache office_id per user agar tidak query berulang
    all_user_ids = [row["user"].id for row in report_rows]
    user_office_map: dict = {}
    for uo in UserOffice.query.filter(UserOffice.user_id.in_(all_user_ids)).all():
        user_office_map.setdefault(str(uo.user_id), set()).add(str(uo.office_id))

    for row in report_rows:
        emp_office_ids = user_office_map.get(str(row["user"].id), set())
        # Libur yang berlaku untuk karyawan ini
        dayoff_dates = {
            do.date for do in all_company_dayoffs
            if do.applies_to == "all"
            or (do.office_id and str(do.office_id) in emp_office_ids)
        }
        row["working_days"] = _count_working_days(
            row["user"], range_start, range_end, dayoff_dates
        )

    if range_start.month == range_end.month and range_start.year == range_end.year:
        period_label = f"{MONTHS_ID[range_start.month]} {range_start.year}"
    else:
        period_label = (f"{range_start.day} {MONTHS_ID[range_start.month]} {range_start.year}"
                        f" – {range_end.day} {MONTHS_ID[range_end.month]} {range_end.year}")

    return render_template(
        "manager/reports.html",
        report_rows      = report_rows,
        all_offices      = all_offices,
        available_months = available_months,
        selected_year    = year,
        selected_month   = month,
        month_label      = period_label,
        filter_office_id = filter_office_id,
        date_from_str    = range_start.isoformat(),
        date_to_str      = range_end.isoformat(),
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
        io.BytesIO(output.getvalue().encode("utf-8-sig")),
        mimetype       = "text/csv",
        as_attachment  = True,
        download_name  = filename,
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

    today = today_wib()
    now   = now_wib()

    # Fix 2: cek semua kantor aktif, bukan hanya kantor yang di-assign via UserOffice.
    # Manager harus bisa check-in dari kantor manapun yang aktif.
    all_active_offices = Office.query.filter_by(is_active=True).all()
    if not all_active_offices:
        return jsonify({"status": "error", "message": _("Belum ada kantor aktif yang terdaftar.")}), 400

    office = None
    distance = None
    nearest_distance = None

    for o in all_active_offices:
        d = haversine(lat, lng, float(o.latitude), float(o.longitude))
        if nearest_distance is None or d < nearest_distance:
            nearest_distance = d
        if d <= o.radius_meters:
            office = o
            distance = d
            break

    if not office:
        return jsonify({
            "status":  "outside",
            "message": _("Anda di luar radius semua kantor. Jarak terdekat %(dist)s m.", dist=int(nearest_distance)),
        }), 200

    existing_today = AttendanceLog.query.filter(
        AttendanceLog.user_id     == current_user.id,
        AttendanceLog.work_date   == today,
        AttendanceLog.check_in_at != None,
    ).first()
    if existing_today:
        return jsonify({"status": "error", "message": _("Anda sudah check-in hari ini.")}), 409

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

    if late_minutes:
        msg = _("Check-in berhasil. Terlambat %(menit)s menit.", menit=late_minutes)
    else:
        msg = _("Check-in berhasil.")

    return jsonify({
        "status":        "ok",
        "attend_status": status,
        "late_minutes":  late_minutes,
        "check_in_at":   now.strftime("%H:%M"),
        "message":       msg,
    })


@manager_bp.route("/checkout", methods=["POST"])
@login_required
@role_required(ROLE_MANAGER)
def manager_checkout():
    data = request.get_json(silent=True) or {}
    lat  = data.get("lat")
    lng  = data.get("lng")

    if lat is None or lng is None:
        return jsonify({"status": "error", "message": _("Koordinat GPS tidak diterima.")}), 400

    today = today_wib()
    now   = now_wib()

    # Fix 4: Guard UserOffice dihapus — checkout tidak butuh proximity check,
    # cukup pastikan ada log check-in hari ini yang belum checkout.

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
            return jsonify({"status": "error", "message": _("Anda sudah check-out hari ini.")}), 409
        return jsonify({"status": "error", "message": _("Anda belum check-in hari ini.")}), 400

    check_in_naive  = log.check_in_at.replace(tzinfo=None) if log.check_in_at.tzinfo else log.check_in_at
    now_naive       = now.replace(tzinfo=None)
    working_minutes = max(0, int((now_naive - check_in_naive).total_seconds() / 60))

    log.check_out_at    = now_naive
    log.check_out_lat   = lat
    log.check_out_lng   = lng
    log.working_minutes = working_minutes

    write_audit("attendance.checkout", table="attendance_logs", record_id=log.id,
                new_data={"check_out_at": now_naive.isoformat(), "working_minutes": working_minutes, "role": "manager"})
    db.session.commit()

    hours, mins = divmod(working_minutes, 60)
    return jsonify({
        "status":          "ok",
        "check_out_at":    now_naive.strftime("%H:%M"),
        "working_minutes": working_minutes,
        "message":         _("Check-out berhasil. Durasi kerja %(jam)sj %(menit)sm.", jam=hours, menit=mins),
    })


# =============================================================================
#  Manager Blueprint — /manager/offices
# =============================================================================

@manager_bp.route("/offices")
@login_required
@role_required("manager")
def offices():
    all_offices = Office.query.order_by(Office.created_at.asc()).all()

    from sqlalchemy import func
    office_stats = {}
    for office in all_offices:
        emp_count = (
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
        office_stats[office.id] = emp_count

    return render_template(
        "manager/offices.html",
        offices=all_offices,
        office_stats=office_stats,
    )


@manager_bp.route("/offices", methods=["POST"])
@login_required
@role_required("manager")
def offices_create():
    data = request.get_json(silent=True) or request.form

    name     = (data.get("name") or "").strip()
    address  = (data.get("address") or "").strip()
    lat_raw  = data.get("latitude")
    lng_raw  = data.get("longitude")
    radius   = data.get("radius_meters", 150)
    w_start  = data.get("work_start", "08:00")
    w_end    = data.get("work_end", "17:00")
    tol      = data.get("late_tolerance_minutes", 15)

    if not name:
        return jsonify(ok=False, error=_("Nama kantor wajib diisi.")), 400
    try:
        lat = float(lat_raw)
        lng = float(lng_raw)
    except (TypeError, ValueError):
        return jsonify(ok=False, error=_("Koordinat tidak valid.")), 400

    try:
        from datetime import time as dtime
        ws_h, ws_m = map(int, str(w_start).split(":"))
        we_h, we_m = map(int, str(w_end).split(":"))
        office = Office(
            name                   = name,
            address                = address or None,
            latitude               = lat,
            longitude              = lng,
            radius_meters          = int(radius),
            work_start             = dtime(ws_h, ws_m),
            work_end               = dtime(we_h, we_m),
            late_tolerance_minutes = int(tol),
            is_active              = True,
        )
        db.session.add(office)
        db.session.flush()  # Dapatkan office.id sebelum commit

        # Fix 3: Auto-assign semua user aktif (employee & manager) ke kantor baru.
        # Ini memastikan UserOffice selalu sinkron ketika kantor baru dibuat.
        all_active_users = User.query.filter(
            User.deleted_at == None,  # noqa: E711
            User.is_active  == True,
            User.role.in_([ROLE_EMPLOYEE, ROLE_MANAGER]),
        ).all()
        for u in all_active_users:
            already = UserOffice.query.filter_by(
                user_id=u.id, office_id=office.id
            ).first()
            if not already:
                has_primary = UserOffice.query.filter_by(
                    user_id=u.id, is_primary=True
                ).first()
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
@role_required("manager")
def offices_update(office_id):
    office = Office.query.get_or_404(office_id)
    data   = request.get_json(silent=True) or {}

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
        from datetime import time as dtime
        w_start = data.get("work_start", "08:00")
        w_end   = data.get("work_end",   "17:00")
        ws_h, ws_m = map(int, str(w_start).split(":"))
        we_h, we_m = map(int, str(w_end).split(":"))

        office.name                   = name
        office.address                = address or None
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
@role_required("manager")
def offices_toggle(office_id):
    office = Office.query.get_or_404(office_id)
    office.is_active = not office.is_active
    db.session.commit()
    if office.is_active:
        flash(_("Kantor '%(name)s' berhasil diaktifkan.", name=office.name), "success")
    else:
        flash(_("Kantor '%(name)s' berhasil dinonaktifkan.", name=office.name), "success")
    return jsonify(ok=True, is_active=office.is_active)


@manager_bp.route("/offices/<office_id>/detail")
@login_required
@role_required("manager")
def offices_detail(office_id):
    office = Office.query.get_or_404(office_id)

    assigned = (
        UserOffice.query
        .join(User, User.id == UserOffice.user_id)
        .filter(
            UserOffice.office_id == office_id,
            User.deleted_at.is_(None),
        )
        .order_by(User.full_name)
        .all()
    )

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
        for uo in assigned
    ]
    return jsonify(ok=True, office={
        "id":      str(office.id),
        "name":    office.name,
        "address": office.address or "",
    }, employees=employees)


@manager_bp.route("/offices.json")
@login_required
@role_required("manager")
def manager_offices_json():
    """Return ALL active offices as fresh JSON (used by GPS.js).
    Manager boleh check-in dari kantor manapun yang aktif — bukan hanya
    kantor yang di-assign via UserOffice.
    """
    all_active = Office.query.filter_by(is_active=True).all()
    offices = [
        {
            "id":            str(o.id),
            "name":          o.name,
            "lat":           float(o.latitude),
            "lng":           float(o.longitude),
            "radius_meters": int(o.radius_meters),
        }
        for o in all_active
    ]
    return jsonify({"offices": offices})


# =============================================================================
#  Blueprint: executive
# =============================================================================

executive_bp = Blueprint("executive", __name__, url_prefix="/executive")


@executive_bp.route("/dashboard")
@login_required
@role_required(ROLE_EXECUTIVE)
def dashboard():
    today  = today_wib()
    offices = Office.query.filter_by(is_active=True).all()

    office_cards = []
    for office in offices:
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
    result = {"present": 0, "late": 0, "absent": 0,
              "sick": 0, "day_off": 0, "extra_off": 0, "remote": 0}
    for log in logs:
        key = log.status if log.status in result else "absent"
        result[key] += 1
    return result


def _count_working_days(user: "User",
                        date_from: date,
                        date_to: date,
                        company_dayoff_dates: set) -> int:
    """
    Hitung jumlah hari kerja yang diharapkan untuk user dalam rentang
    [date_from, date_to] (inklusif).

    Hari yang DIKECUALIKAN:
      • Hari libur mingguan — hari yang tidak ada dalam work_days pada
        WorkSchedule aktif karyawan. Jika tidak ada schedule, default
        Senin–Jumat (isoweekday 1–5).
      • Hari libur perusahaan (CompanyDayOff) yang berlaku untuk karyawan
        ini — diteruskan sebagai company_dayoff_dates.
    """
    # Ambil jadwal aktif
    schedule = WorkSchedule.query.filter(
        WorkSchedule.user_id        == user.id,
        WorkSchedule.effective_from <= date_to,
        db.or_(
            WorkSchedule.effective_until == None,   # noqa: E711
            WorkSchedule.effective_until >= date_from,
        ),
    ).order_by(WorkSchedule.effective_from.desc()).first()

    # work_days: list of ISO weekday int, 1=Senin … 7=Minggu
    if schedule and schedule.work_days:
        work_days_set = set(schedule.work_days)
    else:
        work_days_set = {1, 2, 3, 4, 5}   # default Senin–Jumat

    count  = 0
    cursor = date_from
    one_day = timedelta(days=1)
    while cursor <= date_to:
        if cursor.isoweekday() in work_days_set and cursor not in company_dayoff_dates:
            count += 1
        cursor += one_day
    return count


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


def mark_absent_at_cutoff() -> int:
    """
    Dipanggil oleh scheduler setiap hari pukul 09:00 WIB.
    Untuk setiap karyawan aktif yang belum punya AttendanceLog hari ini
    (dan bukan hari libur/izin), buat record status='absent'.
    Mengembalikan jumlah record yang dibuat.
    """
    today  = today_wib()
    cutoff = WIB  # timezone saja, waktu sudah 09:00 saat dipanggil scheduler
    count  = 0

    employees = User.query.filter_by(
        role=ROLE_EMPLOYEE, is_active=True, deleted_at=None
    ).all()

    for emp in employees:
        # ── Perlindungan karyawan baru ──────────────────────────────────────
        # Jangan buat record absent untuk hari di mana akun belum ada.
        # Scheduler berjalan jam 09:00 WIB untuk hari 'today'. Karyawan yang
        # baru dibuat HARI INI (created_at.date() == today) tidak boleh di-absent
        # karena mereka baru saja di-onboarding dan belum mengenal sistem.
        # Absent hanya dibuat untuk karyawan yang akunnya dibuat SEBELUM today.
        if emp.created_at:
            emp_created_date = (
                emp.created_at.date()
                if not emp.created_at.tzinfo
                else emp.created_at.astimezone(WIB).date()
            )
        else:
            emp_created_date = today

        if emp_created_date >= today:
            continue  # akun baru dibuat hari ini atau lebih baru → skip, tidak absent

        # Sudah ada log hari ini? lewati
        existing = AttendanceLog.query.filter_by(
            user_id=emp.id, work_date=today
        ).first()
        if existing:
            continue

        # Cek apakah ada izin/libur yang disetujui untuk hari ini
        approved_leave = LeaveRequest.query.filter(
            LeaveRequest.user_id    == emp.id,
            LeaveRequest.status     == "approved",
            LeaveRequest.start_date <= today,
            LeaveRequest.end_date   >= today,
        ).first()
        if approved_leave:
            continue

        # Cek libur perusahaan (CompanyDayOff)
        company_off = CompanyDayOff.query.filter(
            CompanyDayOff.date == today,
            (CompanyDayOff.applies_to == "all") |
            (CompanyDayOff.office_id.in_([
                uo.office_id for uo in UserOffice.query.filter_by(user_id=emp.id).all()
            ]))
        ).first()
        if company_off:
            continue

        # Cek jadwal kerja — apakah hari ini hari libur mingguan karyawan
        schedule = WorkSchedule.query.filter(
            WorkSchedule.user_id        == emp.id,
            WorkSchedule.effective_from <= today,
            (WorkSchedule.effective_until == None) | (WorkSchedule.effective_until >= today),
        ).order_by(WorkSchedule.effective_from.desc()).first()

        if schedule:
            # work_days: list int, 1=Senin…7=Minggu (ISO weekday)
            work_days = schedule.work_days or []
            if today.isoweekday() not in work_days:
                continue  # hari libur mingguan, jangan buat absent

        # Ambil kantor utama
        user_office = UserOffice.query.filter_by(
            user_id=emp.id, is_primary=True
        ).first()
        if not user_office:
            continue

        log = AttendanceLog(
            user_id   = emp.id,
            office_id = user_office.office_id,
            work_date = today,
            status    = "absent",
            source    = "system",
        )
        db.session.add(log)

        # Kirim notifikasi in-app ke manager
        _notify_managers_absent(emp, today)
        count += 1

    if count:
        db.session.commit()
    return count


def _notify_managers_absent(employee: "User", work_date: date) -> None:
    """Buat notifikasi in-app untuk semua manager aktif bahwa employee tidak hadir."""
    managers = User.query.filter_by(
        role=ROLE_MANAGER, is_active=True, deleted_at=None
    ).all()
    for mgr in managers:
        notif = Notification(
            user_id  = mgr.id,
            type     = "absent_alert",
            title    = f"{employee.full_name} tidak hadir",
            body     = f"{employee.full_name} belum melakukan absensi pada {work_date.strftime('%d/%m/%Y')} dan telah ditandai Tidak Hadir.",
            channel  = "in_app",
            ref_type = "attendance",
        )
        db.session.add(notif)


def _build_trend(offices, days: int = 30) -> list[dict]:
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


# =============================================================================
#  Push Notification Endpoints
# =============================================================================

@employee_bp.route("/notifications")
@login_required
def notifications_list():
    """Ambil notifikasi in-app untuk user yang sedang login (max 30, unread dulu)."""
    notifs = (
        Notification.query
        .filter_by(user_id=current_user.id)
        .order_by(Notification.is_read.asc(), Notification.created_at.desc())
        .limit(30)
        .all()
    )
    return jsonify({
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
    })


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


# Manager juga bisa akses endpoint notifikasi yang sama lewat manager_bp
@manager_bp.route("/notifications")
@login_required
@role_required(ROLE_MANAGER)
def manager_notifications_list():
    notifs = (
        Notification.query
        .filter_by(user_id=current_user.id)
        .order_by(Notification.is_read.asc(), Notification.created_at.desc())
        .limit(30)
        .all()
    )
    return jsonify({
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
    })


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


# ── Internal endpoint dipanggil oleh scheduler (dilindungi secret key) ────────
@employee_bp.route("/internal/run-absent-cutoff", methods=["POST"])
def internal_absent_cutoff():
    """
    Dipanggil oleh APScheduler (atau cron eksternal) setiap hari 09:00 WIB.
    Dilindungi header X-Internal-Key agar tidak bisa dipanggil sembarang orang.
    """
    from flask import current_app
    key = request.headers.get("X-Internal-Key", "")
    expected = current_app.config.get("INTERNAL_SCHEDULER_KEY", "")
    if not expected or key != expected:
        return jsonify({"error": "unauthorized"}), 401

    count = mark_absent_at_cutoff()
    return jsonify({"status": "ok", "marked_absent": count})    

# =============================================================================
#  Manager Blueprint — /manager/company-dayoffs
#  Libur perusahaan yang berlaku untuk seluruh karyawan (atau per-kantor)
# =============================================================================

@manager_bp.route("/company-dayoffs")
@login_required
@role_required(ROLE_MANAGER)
def company_dayoffs():
    """Halaman daftar & kelola libur perusahaan."""
    year_str = request.args.get("year", "")
    try:
        year = int(year_str)
    except ValueError:
        year = today_wib().year

    all_offices  = Office.query.filter_by(is_active=True).order_by(Office.name).all()
    dayoffs = (
        CompanyDayOff.query
        .filter(
            db.extract("year", CompanyDayOff.date) == year
        )
        .order_by(CompanyDayOff.date.asc())
        .all()
    )

    # Tahun tersedia (untuk dropdown navigasi)
    current_year = today_wib().year
    available_years = list(range(current_year - 1, current_year + 3))

    return render_template(
        "manager/company_dayoffs.html",
        dayoffs         = dayoffs,
        all_offices     = all_offices,
        selected_year   = year,
        available_years = available_years,
    )


@manager_bp.route("/company-dayoffs", methods=["POST"])
@login_required
@role_required(ROLE_MANAGER)
def company_dayoffs_create():
    """Buat satu atau lebih hari libur perusahaan."""
    data = request.get_json(silent=True) or {}

    name       = (data.get("name") or "").strip()
    dates_raw  = data.get("dates") or []       # list string ISO: ["2026-08-17"]
    applies_to = data.get("applies_to", "all") # "all" atau "office"
    office_id  = (data.get("office_id") or "").strip() or None
    note       = (data.get("note") or "").strip() or None

    if not name:
        return jsonify({"message": _("Nama hari libur wajib diisi.")}), 400
    if not dates_raw:
        return jsonify({"message": _("Pilih minimal satu tanggal.")}), 400
    if applies_to not in ("all", "office"):
        return jsonify({"message": _("applies_to tidak valid.")}), 400
    if applies_to == "office" and not office_id:
        return jsonify({"message": _("Pilih kantor untuk libur per-kantor.")}), 400
    if applies_to == "office":
        if not Office.query.get(office_id):
            return jsonify({"message": _("Kantor tidak ditemukan.")}), 400

    created = []
    skipped = []
    for ds in dates_raw:
        try:
            d = date.fromisoformat(ds)
        except ValueError:
            continue

        # Cegah duplikat di tanggal + scope yang sama
        existing = CompanyDayOff.query.filter(
            CompanyDayOff.date       == d,
            CompanyDayOff.applies_to == applies_to,
            CompanyDayOff.office_id  == office_id,
        ).first()
        if existing:
            skipped.append(ds)
            continue

        dayoff = CompanyDayOff(
            date        = d,
            name        = name,
            applies_to  = applies_to,
            office_id   = office_id if applies_to == "office" else None,
            declared_by = current_user.id,
            note        = note,
        )
        db.session.add(dayoff)
        created.append(ds)

    if not created:
        return jsonify({
            "message": _("Semua tanggal yang dipilih sudah terdaftar sebagai libur.")
        }), 409

    # Untuk setiap tanggal yang dibuat, tandai attendance_log karyawan
    # yang belum punya log hari itu sebagai day_off (supaya absen otomatis
    # tidak akan menimpa mereka).
    for ds in created:
        d = date.fromisoformat(ds)
        _apply_company_dayoff_to_attendance(d, applies_to, office_id)

    write_audit(
        "company_dayoff.create",
        table    = "company_day_offs",
        new_data = {"name": name, "dates": created, "applies_to": applies_to},
    )
    db.session.commit()

    msg = _("%(n)s hari libur berhasil ditambahkan.", n=len(created))
    if skipped:
        msg += " " + _("%(n)s tanggal dilewati (sudah ada).", n=len(skipped))
    return jsonify({"status": "ok", "message": msg, "created": created})


@manager_bp.route("/company-dayoffs/<dayoff_id>", methods=["DELETE"])
@login_required
@role_required(ROLE_MANAGER)
def company_dayoffs_delete(dayoff_id):
    """Hapus hari libur perusahaan."""
    dayoff = CompanyDayOff.query.get_or_404(dayoff_id)

    # Kembalikan attendance_log yang di-set day_off oleh libur ini
    _revert_company_dayoff_attendance(dayoff)

    write_audit(
        "company_dayoff.delete",
        table     = "company_day_offs",
        record_id = dayoff.id,
        old_data  = {"name": dayoff.name, "date": str(dayoff.date)},
    )
    db.session.delete(dayoff)
    db.session.commit()
    return jsonify({"status": "ok", "message": _("Hari libur berhasil dihapus.")})


@manager_bp.route("/company-dayoffs/<dayoff_id>", methods=["PUT"])
@login_required
@role_required(ROLE_MANAGER)
def company_dayoffs_update(dayoff_id):
    """Edit nama / catatan hari libur (tanggal tidak bisa diubah)."""
    dayoff = CompanyDayOff.query.get_or_404(dayoff_id)
    data   = request.get_json(silent=True) or {}

    name = (data.get("name") or "").strip()
    if not name:
        return jsonify({"message": _("Nama hari libur wajib diisi.")}), 400

    dayoff.name = name
    dayoff.note = (data.get("note") or "").strip() or None
    write_audit(
        "company_dayoff.update",
        table     = "company_day_offs",
        record_id = dayoff.id,
        new_data  = {"name": dayoff.name},
    )
    db.session.commit()
    return jsonify({"status": "ok", "message": _("Hari libur diperbarui.")})


# ── Private helpers untuk sinkronisasi attendance ─────────────────────────────

def _apply_company_dayoff_to_attendance(work_date: date,
                                         applies_to: str,
                                         office_id: str | None) -> None:
    """
    Untuk semua karyawan aktif yang tercakup libur ini:
    - Kalau sudah ada log (hadir/terlambat/absent), update status-nya ke 'day_off'
    - Kalau belum ada log, buat baru dengan status 'day_off'
    Tidak menyentuh log yang sudah approved leave (sick/day_off/extra_off dari request).
    """
    employees = _get_affected_employees(applies_to, office_id)

    for emp in employees:
        log = AttendanceLog.query.filter_by(
            user_id=emp.id, work_date=work_date
        ).first()

        if log:
            # Jangan timpa jika sudah ada izin yang disetujui
            if log.leave_request_id:
                continue
            log.status            = "day_off"
            log.company_day_off_id = None   # field opsional, simpan referensi jika ada
        else:
            user_office = UserOffice.query.filter_by(
                user_id=emp.id, is_primary=True
            ).first()
            if not user_office:
                continue
            new_log = AttendanceLog(
                user_id   = emp.id,
                office_id = user_office.office_id,
                work_date = work_date,
                status    = "day_off",
                source    = "system",
            )
            db.session.add(new_log)


def _revert_company_dayoff_attendance(dayoff: "CompanyDayOff") -> None:
    """
    Saat libur dihapus: kembalikan log karyawan yang status-nya 'day_off'
    (karena libur ini, bukan izin pribadi) ke status 'absent',
    agar scheduler / manajer bisa mengoreksi.
    Hanya log dengan source='system' dan tanpa leave_request_id yang dibalik.
    """
    employees = _get_affected_employees(dayoff.applies_to, dayoff.office_id)
    emp_ids   = [e.id for e in employees]

    logs = AttendanceLog.query.filter(
        AttendanceLog.user_id.in_(emp_ids),
        AttendanceLog.work_date        == dayoff.date,
        AttendanceLog.status           == "day_off",
        AttendanceLog.leave_request_id == None,   # noqa: E711
        AttendanceLog.source           == "system",
    ).all()

    for log in logs:
        log.status = "absent"


def _get_affected_employees(applies_to: str, office_id: str | None):
    """Kembalikan list User karyawan aktif yang terdampak libur."""
    query = User.query.filter_by(
        role=ROLE_EMPLOYEE, is_active=True, deleted_at=None
    )
    if applies_to == "office" and office_id:
        emp_ids_in_office = [
            uo.user_id for uo in
            UserOffice.query.filter_by(office_id=office_id, is_primary=True).all()
        ]
        query = query.filter(User.id.in_(emp_ids_in_office))
    return query.all()