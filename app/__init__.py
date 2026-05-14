from flask import Flask, session, request
from flask_login import LoginManager, current_user
from .models import db, User
from flask_babel import Babel, get_locale as babel_get_locale
import config


# Bahasa yang didukung
LANGUAGES = {
    "id": "Bahasa Indonesia",
    "en": "English (US)",
    "zh": "中文",
}


def get_locale():
    """
    Prioritas:
    1. Pilihan user yang tersimpan di session ('lang')
    2. Accept-Language header dari browser
    3. Default: 'id'
    """
    lang = session.get("lang")
    if lang in LANGUAGES:
        return lang
    return request.accept_languages.best_match(LANGUAGES.keys(), default="id")


def create_app():
    app = Flask(__name__)
    app.config["SQLALCHEMY_DATABASE_URI"]        = config.DATABASE_URL
    app.config["SQLALCHEMY_TRACK_MODIFICATIONS"] = False
    app.config["SECRET_KEY"]                     = config.SECRET_KEY
    app.config["LANGUAGES"]                      = LANGUAGES
    app.config["BABEL_DEFAULT_LOCALE"]           = "id"
    app.config["BABEL_DEFAULT_TIMEZONE"]         = "Asia/Jakarta"

    # ── Session & Cookie config (fix login intermittent di banyak perangkat) ─
    app.config["PERMANENT_SESSION_LIFETIME"] = config.PERMANENT_SESSION_LIFETIME
    app.config["REMEMBER_COOKIE_DURATION"]   = config.REMEMBER_COOKIE_DURATION
    app.config["SESSION_COOKIE_NAME"]        = config.SESSION_COOKIE_NAME
    app.config["SESSION_COOKIE_SAMESITE"]    = config.SESSION_COOKIE_SAMESITE
    # Uncomment baris berikut jika production sudah full HTTPS:
    # app.config["SESSION_COOKIE_SECURE"]   = True

    # Key untuk endpoint internal scheduler (isi di .env: INTERNAL_SCHEDULER_KEY=...)
    import os
    app.config["INTERNAL_SCHEDULER_KEY"] = os.environ.get("INTERNAL_SCHEDULER_KEY", "")

    db.init_app(app)

    # ── Flask-Babel ───────────────────────────────────────────────────────────
    babel = Babel(app, locale_selector=get_locale)

    # ── Template filters ──────────────────────────────────────────────────────
    @app.template_filter("format_time")
    def format_time(dt):
        return dt.strftime("%H:%M") if dt else "—"

    @app.template_filter("format_date")
    def format_date(d):
        if not d:
            return "—"
        MONTHS = ["","Januari","Februari","Maret","April","Mei","Juni",
                  "Juli","Agustus","September","Oktober","November","Desember"]
        return f"{d.day} {MONTHS[d.month]} {d.year}"

    @app.template_filter("float")
    def filter_float(val):
        try: return float(val)
        except (TypeError, ValueError): return 0.0

    @app.template_filter("int")
    def filter_int(val):
        try: return int(val)
        except (TypeError, ValueError): return 0

    @app.template_filter("action_type_filter")
    def filter_action_type(reason: str) -> str:
        """
        Klasifikasi tipe aksi koreksi berdasarkan prefix reason string.
        Digunakan di corrections.html: {{ c.reason | action_type_filter }}
        Harus sinkron dengan _classify_action() di routes.py.
        """
        if not reason:
            return "correction"
        r = reason.upper()
        if r.startswith("[DELETE]"):
            return "delete"
        if r.startswith("[MERGE"):
            return "merge"
        if r.startswith("[BULK"):
            return "bulk_delete"
        if r.startswith("[MANUAL") or r.startswith("[BUAT"):
            return "manual"
        return "correction"

    # ── Global context ────────────────────────────────────────────────────────
    try:
        from flask_wtf.csrf import CSRFProtect, generate_csrf
        CSRFProtect(app)

        @app.context_processor
        def inject_globals():
            from datetime import datetime
            from zoneinfo import ZoneInfo
            return dict(
                csrf_token = generate_csrf,
                now        = datetime.now(ZoneInfo("Asia/Jakarta")),
                get_locale = get_locale,
                LANGUAGES  = LANGUAGES,
            )
    except ImportError:
        import secrets

        @app.context_processor
        def inject_globals():
            from datetime import datetime
            from zoneinfo import ZoneInfo
            return dict(
                csrf_token = lambda: secrets.token_hex(16),
                now        = datetime.now(ZoneInfo("Asia/Jakarta")),
                get_locale = get_locale,
                LANGUAGES  = LANGUAGES,
            )

    # ── Login manager ─────────────────────────────────────────────────────────
    login_manager = LoginManager(app)
    login_manager.login_view = "auth.login"
    # Durasi remember-me cookie — sinkron dengan config.REMEMBER_COOKIE_DURATION
    login_manager.remember_cookie_duration = config.REMEMBER_COOKIE_DURATION

    @login_manager.user_loader
    def load_user(user_id):
        try:
            return User.query.filter_by(id=str(user_id), deleted_at=None).first()
        except Exception:
            return None

    # ── Blueprints ────────────────────────────────────────────────────────────
    from .routes import auth_bp, employee_bp, manager_bp, executive_bp
    app.register_blueprint(auth_bp)
    app.register_blueprint(employee_bp)
    app.register_blueprint(manager_bp)
    app.register_blueprint(executive_bp)

    # ── Route: ganti bahasa ───────────────────────────────────────────────────
    from flask import redirect
    @app.route("/lang/<lang>")
    def set_language(lang):
        if lang in LANGUAGES:
            session["lang"] = lang
        return redirect(request.referrer or "/")

    # ── APScheduler: 3 jobs untuk 3 shift ────────────────────────────────────
    _start_scheduler(app)

    return app


def _start_scheduler(app):
    """
    Jalankan APScheduler in-process dengan 6 jobs auto-absent (satu per tipe shift).

    PERUBAHAN v3.1 — 7 Shift:
      • 7 tipe shift: management, shift_1, shift_2, shift_3, shift_4, shift_5, shift_6
      • shift_6: 23:00–08:00 (crosses_midnight=True), cutoff 23:30 WIB
      • Jam trigger dibaca dari tabel `shifts` (cutoff_time), bukan hardcoded.
      • Scheduler instance disimpan di app.extensions["apscheduler"] agar
        bisa di-reschedule dinamis saat manager mengubah jam shift lewat UI.
      • Fallback ke jam default jika DB belum memiliki data shift.

    Default fallback (jika shifts belum ada di DB):
      Inventaris 1 (shift_3)    → 06:30 WIB  (06:00–14:00)
      Produksi 1   (shift_1)    → 07:30 WIB  (07:00–15:00)
      Kantor       (management) → 09:00 WIB  (08:30–17:30)
      Inventaris 2 (shift_4)    → 11:30 WIB  (11:00–19:00)
      Produksi 2   (shift_2)    → 16:30 WIB  (16:00–00:00, crosses_midnight)
      Inventaris 3 (shift_5)    → 17:30 WIB  (17:00–01:00, crosses_midnight)
      Security     (shift_6)    → 23:30 WIB  (23:00–08:00, crosses_midnight)
    """
    import os
    
    if os.environ.get("WERKZEUG_RUN_MAIN") != "true" and app.debug:
        app.logger.info("[scheduler] Proses parent (reloader) — scheduler dilewati.")
        return
    
    try:
        from apscheduler.schedulers.background import BackgroundScheduler
        from apscheduler.triggers.cron import CronTrigger
        from .routes import mark_absent_at_cutoff, auto_rotate_production_shifts

        # ── Defaults — dipakai jika DB belum punya data shift ────────────────
        # Cutoff default = 30 menit setelah work_start masing-masing shift
        DEFAULT_CUTOFFS = {
            "shift_3":    (6,  30),   # 06:00–14:00
            "shift_1":    (7,  30),   # 07:00–15:00
            "management": (9,  0),    # 08:30–17:30
            "shift_4":    (11, 30),   # 11:00–19:00
            "shift_2":    (16, 30),   # 16:00–00:00
            "shift_5":    (17, 30),   # 17:00–01:00
            "shift_6":    (23, 30),   # 23:00–08:00 (crosses_midnight)
        }

        # ── Baca cutoff dari DB ───────────────────────────────────────────────
        def _get_cutoff_from_db(shift_type: str) -> tuple[int, int]:
            """
            Ambil cutoff_time terawal dari DB untuk shift_type tertentu.
            Fallback ke DEFAULT_CUTOFFS jika tidak ada data.
            Menggunakan cutoff paling awal agar tidak ada karyawan yang terlewat.
            """
            try:
                from .models import Shift
                shifts = Shift.query.filter_by(
                    shift_type=shift_type, is_active=True
                ).all()
                if not shifts:
                    return DEFAULT_CUTOFFS[shift_type]
                earliest = min(shifts, key=lambda s: s.cutoff_time)
                return (earliest.cutoff_time.hour, earliest.cutoff_time.minute)
            except Exception:
                return DEFAULT_CUTOFFS.get(shift_type, (9, 0))

        # ── Baca cutoff dari DB di dalam app context ──────────────────────────
        with app.app_context():
            cutoffs = {
                st: _get_cutoff_from_db(st)
                for st in DEFAULT_CUTOFFS
            }

        scheduler = BackgroundScheduler(timezone="Asia/Jakarta")

        # ── Simpan di app.extensions agar bisa diakses dari route ────────────
        # PENTING: ini yang memungkinkan reschedule_absent_jobs() bekerja
        app.extensions["apscheduler"] = scheduler

        # ── Factory closure ───────────────────────────────────────────────────
        def _make_job(shift_type: str):
            def _run():
                with app.app_context():
                    try:
                        count = mark_absent_at_cutoff(shift_type=shift_type)
                        app.logger.info(
                            f"[scheduler] auto-absent [{shift_type}]: "
                            f"{count} record dibuat."
                        )
                    except Exception as exc:
                        app.logger.error(
                            f"[scheduler] auto-absent [{shift_type}] error: {exc}"
                        )
            return _run

        # ── Daftarkan 6 jobs (urutan cutoff dari pagi ke malam) ──────────────
        job_configs = [
            ("shift_3",    "auto_absent_shift_3"),
            ("shift_1",    "auto_absent_shift_1"),
            ("management", "auto_absent_management"),
            ("shift_4",    "auto_absent_shift_4"),
            ("shift_2",    "auto_absent_shift_2"),
            ("shift_5",    "auto_absent_shift_5"),
            ("shift_6",    "auto_absent_shift_6"),   # 23:00–08:00, crosses_midnight
        ]

        for shift_type, job_id in job_configs:
            h, m = cutoffs[shift_type]
            is_default = (h, m) == DEFAULT_CUTOFFS[shift_type]
            scheduler.add_job(
                _make_job(shift_type),
                CronTrigger(hour=h, minute=m),
                id                 = job_id,
                replace_existing   = True,
                max_instances      = 1,
                misfire_grace_time = 300,
            )
            app.logger.info(
                f"[scheduler] Job '{job_id}' → {h:02d}:{m:02d} WIB "
                f"({'default' if is_default else 'dari DB'})"
            )

        # ── Job rotasi otomatis shift_1 ↔ shift_2 — setiap Senin 00:01 WIB ──
        def _run_auto_rotate():
            with app.app_context():
                try:
                    count = auto_rotate_production_shifts()
                    app.logger.info(
                        f"[scheduler] auto_rotate_production: {count} karyawan dirotasi."
                    )
                except Exception as exc:
                    app.logger.error(
                        f"[scheduler] auto_rotate_production error: {exc}"
                    )

        scheduler.add_job(
            _run_auto_rotate,
            CronTrigger(day_of_week="mon", hour=0, minute=1),
            id                 = "auto_rotate_production",
            replace_existing   = True,
            max_instances      = 1,
            misfire_grace_time = 300,
        )
        app.logger.info(
            "[scheduler] Job 'auto_rotate_production' → Senin 00:01 WIB "
            "(rotasi shift_1 ↔ shift_2 otomatis)"
        )

        scheduler.start()

        lines = "\n".join(
            f"  • {st:<12} → {cutoffs[st][0]:02d}:{cutoffs[st][1]:02d} WIB"
            for st in DEFAULT_CUTOFFS
        )
        app.logger.info(
            f"[scheduler] APScheduler started — 6 auto-absent jobs aktif:\n{lines}"
        )

    except ImportError:
        app.logger.warning(
            "[scheduler] APScheduler tidak terinstall. "
            "Tambahkan 'APScheduler==3.10.4' ke requirements.txt."
        )