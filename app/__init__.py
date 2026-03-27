from flask import Flask, session, request
from flask_login import LoginManager,  current_user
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
                csrf_token    = generate_csrf,
                now           = datetime.now(ZoneInfo("Asia/Jakarta")),
                get_locale    = get_locale,
                LANGUAGES     = LANGUAGES,
            )
    except ImportError:
        import secrets
        @app.context_processor
        def inject_globals():
            from datetime import datetime
            from zoneinfo import ZoneInfo
            return dict(
                csrf_token    = lambda: secrets.token_hex(16),
                now           = datetime.now(ZoneInfo("Asia/Jakarta")),
                get_locale    = get_locale,
                LANGUAGES     = LANGUAGES,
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
    from flask import redirect, url_for
    @app.route("/lang/<lang>")
    def set_language(lang):
        if lang in LANGUAGES:
            session["lang"] = lang
        return redirect(request.referrer or "/")

    return app


def create_app():
    app = Flask(__name__)
    app.config["SQLALCHEMY_DATABASE_URI"]        = config.DATABASE_URL
    app.config["SQLALCHEMY_TRACK_MODIFICATIONS"] = False
    app.config["SECRET_KEY"]                     = config.SECRET_KEY

    db.init_app(app)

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

    # ── Global context (now, csrf_token) ──────────────────────────────────────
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

    return app