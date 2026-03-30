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

    # ── APScheduler: tandai absent jam 09:00 WIB setiap hari ─────────────────
    _start_scheduler(app)

    return app


def _start_scheduler(app):
    """
    Jalankan APScheduler in-process.
    Setiap hari pukul 09:00 WIB, panggil mark_absent_at_cutoff() di dalam
    application context agar bisa mengakses DB.

    Tambahkan ke requirements.txt:
        APScheduler==3.10.4
    """
    try:
        from apscheduler.schedulers.background import BackgroundScheduler
        from apscheduler.triggers.cron import CronTrigger
        from .routes import mark_absent_at_cutoff

        scheduler = BackgroundScheduler(timezone="Asia/Jakarta")

        def _run_job():
            with app.app_context():
                try:
                    count = mark_absent_at_cutoff()
                    app.logger.info(f"[scheduler] auto-absent: {count} record dibuat.")
                except Exception as exc:
                    app.logger.error(f"[scheduler] auto-absent error: {exc}")

        # Setiap hari pukul 09:00 WIB (timezone sudah diset ke Asia/Jakarta)
        scheduler.add_job(
            _run_job,
            CronTrigger(hour=9, minute=0),
            id="auto_absent",
            replace_existing=True,
            max_instances=1,
            misfire_grace_time=300,  # 5 menit toleransi jika server lambat start
        )
        scheduler.start()
        app.logger.info("[scheduler] APScheduler started — auto-absent aktif pukul 09:00 WIB.")

    except ImportError:
        app.logger.warning(
            "[scheduler] APScheduler tidak terinstall. "
            "Tambahkan 'APScheduler==3.10.4' ke requirements.txt. "
            "Auto-absent tidak akan berjalan otomatis."
        )