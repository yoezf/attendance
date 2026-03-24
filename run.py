from flask import Flask, Blueprint, render_template, redirect, url_for, request, session, jsonify
from datetime import datetime, time
from zoneinfo import ZoneInfo

app = Flask(__name__, template_folder="app/templates", static_folder="app/static")
app.secret_key = "preview-secret-key"

WIB = ZoneInfo("Asia/Jakarta")

auth_bp      = Blueprint("auth",      __name__)
employee_bp  = Blueprint("employee",  __name__, url_prefix="/employee")
manager_bp   = Blueprint("manager",   __name__, url_prefix="/manager")
executive_bp = Blueprint("executive", __name__, url_prefix="/executive")


@app.template_filter("format_time")
def format_time(dt):
    if not dt:
        return "-"
    return dt.strftime("%H:%M")


class MockOffice:
    name          = "Kantor Pusat"
    latitude      = -6.2088
    longitude     = 106.8456
    radius_meters = 150
    work_start    = time(8, 0)
    work_end      = time(17, 0)


class MockUser:
    def __init__(self, role="employee", name="Siti Rahayu"):
        self.full_name        = name
        self.role             = role
        self.is_authenticated = True
        self.email            = role + "@perusahaan.com"


class MockLog:
    def __init__(self, state="in"):
        now = datetime.now(WIB)
        if state == "out":
            self.check_in_at     = None
            self.check_out_at    = None
            self.late_minutes    = 0
            self.working_minutes = None
        elif state == "in":
            self.check_in_at     = now.replace(hour=8, minute=12)
            self.check_out_at    = None
            self.late_minutes    = 12
            self.working_minutes = None
        else:
            self.check_in_at     = now.replace(hour=8, minute=5)
            self.check_out_at    = now.replace(hour=17, minute=3)
            self.late_minutes    = 0
            self.working_minutes = 538


class MockMonthStats:
    present = 18
    late    = 2
    day_off = 1
    sick    = 0
    absent  = 0


@app.context_processor
def inject_globals():
    role  = session.get("role", "employee")
    names = {
        "employee":  "Siti Rahayu",
        "manager":   "Andi Wijaya",
        "executive": "Budi Santoso",
    }
    user = MockUser(role=role, name=names.get(role, "User"))
    app.jinja_env.globals["csrf_token"] = lambda: "preview-token"
    return dict(current_user=user, request=request)


def get_greeting_and_date():
    now  = datetime.now(WIB)
    hour = now.hour
    if hour < 11:
        greeting = "Selamat pagi"
    elif hour < 15:
        greeting = "Selamat siang"
    else:
        greeting = "Selamat sore"
    DAYS   = ["Senin", "Selasa", "Rabu", "Kamis", "Jumat", "Sabtu", "Minggu"]
    MONTHS = ["", "Januari", "Februari", "Maret", "April", "Mei", "Juni",
              "Juli", "Agustus", "September", "Oktober", "November", "Desember"]
    today_label = DAYS[now.weekday()] + ", " + str(now.day) + " " + MONTHS[now.month] + " " + str(now.year)
    return greeting, today_label


@app.route("/")
def index():
    role = session.get("role", "employee")
    if role == "manager":
        return redirect(url_for("manager.dashboard"))
    if role == "executive":
        return redirect(url_for("executive.dashboard"))
    return redirect(url_for("employee.dashboard"))


@app.route("/set-role/<role>")
def set_role(role):
    if role in ("employee", "manager", "executive"):
        session["role"] = role
    return redirect(url_for("index"))


@app.route("/preview")
def preview_index():
    role = session.get("role", "employee")
    return render_template("preview.html", role=role)


@auth_bp.route("/login")
def login():
    return render_template("auth/login.html")


@auth_bp.route("/logout")
def logout():
    session.clear()
    return redirect(url_for("auth.login"))


@employee_bp.route("/dashboard")
def dashboard():
    greeting, today_label = get_greeting_and_date()
    log_state = request.args.get("log", "in")
    return render_template(
        "employee/dashboard.html",
        greeting      = greeting,
        today_label   = today_label,
        office        = MockOffice(),
        today_log     = MockLog(state=log_state),
        month_stats   = MockMonthStats(),
        pending_leave = request.args.get("pending") == "1",
    )


@employee_bp.route("/history")
def history():
    return render_template("employee/history.html")


@employee_bp.route("/leave")
def leave():
    return render_template("employee/leave.html")


@employee_bp.route("/checkin", methods=["POST"])
def checkin():
    return jsonify({"status": "ok", "message": "Preview mode - absensi tidak disimpan"})


@manager_bp.route("/dashboard")
def dashboard():
    greeting, today_label = get_greeting_and_date()

    now = datetime.now(WIB)
    today = now.date()

    # =========================
    # OFFICE (sesuai tabel offices)
    # =========================
    office = {
        "id": "a1",
        "name": "Kantor Pusat",
        "latitude": -6.2088,
        "longitude": 106.8456,
        "radius_meters": 150,
        "work_start": time(8, 0),
        "work_end": time(17, 0)
    }

    # =========================
    # TODAY LOG (attendance_logs)
    # =========================
    today_log = {
        "user_id": "u1",
        "office_id": "a1",
        "work_date": today,
        "check_in_at": now.replace(hour=8, minute=12),
        "check_out_at": None,
        "status": "late",
        "late_minutes": 12,
        "working_minutes": None
    }

    # =========================
    # TEAM STATS (aggregate attendance_logs)
    # =========================
    team_stats = {
        "total": 12,
        "present": 8,
        "late": 2,
        "absent": 2
    }

    # =========================
    # TODAY ATTENDANCE (JOIN users + attendance_logs + offices)
    # =========================
    today_attendance = [
        {
            "name": "Siti Rahayu",          # users.full_name
            "department": "HR",             # users.department
            "office": "Kantor Pusat",       # offices.name
            "check_in": "08:05",            # attendance_logs.check_in_at
            "check_out": None,              # attendance_logs.check_out_at
            "status": "present"             # attendance_logs.status
        },
        {
            "name": "Budi Santoso",
            "department": "Produksi",
            "office": "Kantor Vivo",
            "check_in": "08:20",
            "check_out": None,
            "status": "late"
        },
        {
            "name": "Andi Wijaya",
            "department": "Produksi",
            "office": "Kantor Pusat",
            "check_in": None,
            "check_out": None,
            "status": "absent"
        }
    ]

    # =========================
    # PENDING LEAVES (leave_requests + users)
    # =========================
    pending_leaves = [
        {
            "id": "l1",
            "name": "Dewi Lestari",        # users.full_name
            "leave_type": "extra_off",     # leave_requests.leave_type
            "type_label": "Izin",          # mapping UI
            "date_label": "25 Mar - 26 Mar"
        },
        {
            "id": "l2",
            "name": "Rudi Hartono",
            "leave_type": "sick",
            "type_label": "Sakit",
            "date_label": "24 Mar"
        }
    ]

    return render_template(
        "manager/dashboard.html",
        greeting=greeting,
        today_label=today_label,
        today_log=today_log,
        office=office,
        team_stats=team_stats,
        today_attendance=today_attendance,
        pending_leaves=pending_leaves
    )


@manager_bp.route("/employees")
def employees():
    return render_template("manager/employees.html")


@manager_bp.route("/leaves")
def leaves():
    return render_template("manager/leaves.html")


@manager_bp.route("/corrections")
def corrections():
    return render_template("manager/corrections.html")


@manager_bp.route("/reports")
def reports():
    return render_template("manager/reports.html")


@manager_bp.route("/offices")
def offices():
    return render_template("manager/offices.html")


@executive_bp.route("/dashboard")
def dashboard():
    return render_template("executive/dashboard.html")


app.register_blueprint(auth_bp)
app.register_blueprint(employee_bp)
app.register_blueprint(manager_bp)
app.register_blueprint(executive_bp)


if __name__ == "__main__":
    print("Buka browser: http://localhost:5000/preview")
    app.run(debug=True, port=5000)