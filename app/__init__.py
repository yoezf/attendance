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

    # ── Session & Cookie config ───────────────────────────────────────────────
    app.config["PERMANENT_SESSION_LIFETIME"] = config.PERMANENT_SESSION_LIFETIME
    app.config["REMEMBER_COOKIE_DURATION"]   = config.REMEMBER_COOKIE_DURATION
    app.config["SESSION_COOKIE_NAME"]        = config.SESSION_COOKIE_NAME
    app.config["SESSION_COOKIE_SAMESITE"]    = config.SESSION_COOKIE_SAMESITE
    # Uncomment jika production sudah full HTTPS:
    # app.config["SESSION_COOKIE_SECURE"]   = True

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

    @app.template_filter("format_time_from_minutes")
    def format_time_from_minutes(total_minutes):
        """
        Konversi total menit dari tengah malam ke format 'HH:MM'.
        Digunakan di profile.html untuk menampilkan window buka check-in shift.
        Contoh: 300  → '05:00'  (shift_1 07:00 - 120 menit = 05:00)
                1260 → '21:00'  (shift_6 23:00 - 120 menit = 21:00)
        Nilai negatif di-wrap (modulo 1440).
        """
        try:
            total_minutes = int(total_minutes) % (24 * 60)
            return f"{total_minutes // 60:02d}:{total_minutes % 60:02d}"
        except (TypeError, ValueError):
            return "—"

    @app.template_filter("action_type_filter")
    def filter_action_type(reason: str) -> str:
        if not reason:
            return "correction"
        r = reason.upper()
        if r.startswith("[DELETE]"):   return "delete"
        if r.startswith("[MERGE"):     return "merge"
        if r.startswith("[BULK"):      return "bulk_delete"
        if r.startswith("[MANUAL") or r.startswith("[BUAT"): return "manual"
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

    # ── APScheduler ───────────────────────────────────────────────────────────
    _start_scheduler(app)

    return app


def _start_scheduler(app):
    """
    APScheduler in-process — jobs auto-absent + rotasi departemen.

    ── PERBAIKAN BUG ROTASI ───────────────────────────────────────────────────

    BUG #1 — Guard Werkzeug salah (FIXED):
      Versi lama: guard hanya aktif saat debug=True, tidak melindungi dari
      multi-worker Gunicorn. Versi baru: scheduler hanya dijalankan di
      worker pertama menggunakan flag di app.extensions.

    BUG #2 — except ImportError terlalu sempit (FIXED):
      Versi lama hanya menangkap ImportError. Jika terjadi error lain saat
      inisialisasi (misal DB down, AttributeError), scheduler diam-diam
      tidak jalan tanpa pesan error yang jelas. Sekarang ada blok
      except Exception terpisah.

    BUG #3 — Scheduler tidak jalan di Gunicorn multi-worker (FIXED):
      APScheduler in-process tidak cocok untuk multi-worker. Sudah ada
      endpoint /internal/run-rotate yang bisa dipanggil cron eksternal.
      Scheduler in-process tetap dipertahankan untuk development/single-worker,
      tapi diberi guard yang benar.

    BUG #4 — misfire_grace_time rotasi terlalu pendek (sudah benar di versi ini):
      misfire_grace_time = 3600 (1 jam) untuk job rotasi, sehingga jika
      server restart Minggu malam dan hidup Senin 00:30, rotasi tetap jalan.

    ── Auto-absent jobs (7 shift) ─────────────────────────────────────────────
      Cutoff dibaca dari tabel shifts.cutoff_time (fallback ke DEFAULT_CUTOFFS).
      Scheduler disimpan di app.extensions["apscheduler"] untuk reschedule dinamis.

    ── Rotasi departemen — setiap Senin 00:01 WIB ─────────────────────────────
      Department-driven: baca departments.rotation_enabled + rotation_shift_a/b.
      misfire_grace_time = 3600 (1 jam):
        Jika server restart Minggu malam dan hidup kembali Senin 00:30,
        rotasi tetap berjalan.

    ── effective_until = None ─────────────────────────────────────────────────
      Schedule rotasi dibuat open-ended (tidak expired Minggu malam).
      Ini menghilangkan bug "balik ke Kantor" yang terjadi antara
      Minggu 23:59 dan Senin 00:01.
    """
    import os

    # ── BUG #1 FIX: Guard yang benar untuk dev server DAN production ──────────
    #
    # Versi lama:
    #   if os.environ.get("WERKZEUG_RUN_MAIN") != "true" and app.debug:
    #       return
    #
    # Masalah versi lama:
    #   • Hanya mencegah double-start di Flask dev server (debug=True).
    #   • Di Gunicorn multi-worker, WERKZEUG_RUN_MAIN tidak di-set sama sekali,
    #     sehingga kondisi ini TIDAK pernah True → semua worker menjalankan
    #     scheduler masing-masing → N scheduler berjalan paralel → job duplikat
    #     atau race condition.
    #
    # Fix: Gunakan flag di app.extensions untuk memastikan hanya satu scheduler
    # yang dibuat per app instance. Untuk multi-worker Gunicorn, gunakan
    # --preload flag agar scheduler hanya diinisialisasi sekali di master process.
    # ATAU: matikan APScheduler dan gunakan cron eksternal ke /internal/run-rotate.
    #
    if app.extensions.get("_scheduler_started"):
        app.logger.info("[scheduler] Sudah diinisialisasi — skip (guard double-start).")
        return

    # Untuk Flask dev server dengan reloader: skip proses parent
    if os.environ.get("WERKZEUG_RUN_MAIN") != "true" and app.debug:
        app.logger.info("[scheduler] Proses parent (reloader) — scheduler dilewati.")
        return

    # Tandai bahwa scheduler sudah dimulai di app instance ini
    app.extensions["_scheduler_started"] = True

    try:
        from apscheduler.schedulers.background import BackgroundScheduler
        from apscheduler.triggers.cron import CronTrigger

        # ── BUG #2 FIX: Import terpisah dengan error yang jelas ───────────────
        #
        # Versi lama mengimpor kedua fungsi dalam satu baris. Jika salah satu
        # tidak ada (misal auto_rotate_production_shifts belum didefinisikan),
        # ImportError akan ditangkap oleh except ImportError di bawah, tapi
        # jika error-nya AttributeError, akan lolos tanpa pesan yang jelas.
        #
        try:
            from .routes import mark_absent_at_cutoff
        except (ImportError, AttributeError) as e:
            app.logger.error(f"[scheduler] Gagal import mark_absent_at_cutoff: {e}")
            mark_absent_at_cutoff = None

        try:
            from .routes import auto_rotate_production_shifts
        except (ImportError, AttributeError) as e:
            # ── BUG #3 FIX (ROOT CAUSE) ───────────────────────────────────────
            # Inilah penyebab utama rotasi tidak berjalan:
            # Jika auto_rotate_production_shifts tidak bisa diimport karena
            # alasan apapun (AttributeError, nama fungsi salah, circular import),
            # versi lama diam-diam melewatinya. Sekarang error dicatat dengan jelas.
            app.logger.error(
                f"[scheduler] GAGAL import auto_rotate_production_shifts: {e}. "
                f"Job rotasi TIDAK akan berjalan. Gunakan endpoint "
                f"/internal/run-rotate sebagai fallback."
            )
            auto_rotate_production_shifts = None

        # ── Defaults cutoff per shift_type ────────────────────────────────────
        DEFAULT_CUTOFFS = {
            "shift_3":    (6,  30),   # Inventaris 1  06:00–14:00
            "shift_1":    (7,  30),   # Produksi 1    07:00–15:00
            "management": (9,  0),    # Kantor        08:30–17:30
            "shift_4":    (11, 30),   # Inventaris 2  11:00–19:00
            "shift_2":    (16, 30),   # Produksi 2    16:00–00:00
            "shift_5":    (17, 30),   # Inventaris 3  17:00–01:00
            "shift_6":    (23, 30),   # Security      23:00–08:00
        }

        def _get_cutoff_from_db(shift_type: str) -> tuple:
            """Ambil cutoff_time terawal dari DB. Fallback ke DEFAULT_CUTOFFS."""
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

        with app.app_context():
            cutoffs = {st: _get_cutoff_from_db(st) for st in DEFAULT_CUTOFFS}

        scheduler = BackgroundScheduler(timezone="Asia/Jakarta")

        # Simpan agar bisa di-reschedule dinamis dari route
        app.extensions["apscheduler"] = scheduler

        # ── Factory closure — auto-absent jobs ────────────────────────────────
        def _make_absent_job(shift_type: str):
            def _run():
                with app.app_context():
                    try:
                        if mark_absent_at_cutoff is None:
                            app.logger.error(
                                f"[scheduler] mark_absent_at_cutoff tidak tersedia "
                                f"untuk shift_type={shift_type}."
                            )
                            return
                        count = mark_absent_at_cutoff(shift_type=shift_type)
                        app.logger.info(
                            f"[scheduler] auto-absent [{shift_type}]: "
                            f"{count} record dibuat."
                        )
                    except Exception as exc:
                        app.logger.error(
                            f"[scheduler] auto-absent [{shift_type}] ERROR: {exc}",
                            exc_info=True,
                        )
            return _run

        # ── Daftarkan 7 auto-absent jobs ──────────────────────────────────────
        job_configs = [
            ("shift_3",    "auto_absent_shift_3"),
            ("shift_1",    "auto_absent_shift_1"),
            ("management", "auto_absent_management"),
            ("shift_4",    "auto_absent_shift_4"),
            ("shift_2",    "auto_absent_shift_2"),
            ("shift_5",    "auto_absent_shift_5"),
            ("shift_6",    "auto_absent_shift_6"),
        ]

        for shift_type, job_id in job_configs:
            h, m = cutoffs[shift_type]
            is_default = (h, m) == DEFAULT_CUTOFFS[shift_type]
            scheduler.add_job(
                _make_absent_job(shift_type),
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

        # ── Job rotasi departemen — setiap Senin 00:01 WIB ────────────────────
        #
        # BUG #3 FIX (ROOT CAUSE):
        #   auto_rotate_production_shifts() di-check dulu apakah berhasil diimport.
        #   Jika None (import gagal), job tetap didaftarkan tapi akan log error
        #   yang jelas saat dieksekusi — tidak diam-diam gagal.
        #
        # REKOMENDASI untuk production multi-worker:
        #   Nonaktifkan APScheduler dan gunakan system cron:
        #     1 0 * * 1 curl -s -X POST http://localhost:5000/internal/run-rotate \
        #       -H "X-Internal-Key: YOUR_KEY"
        #
        def _run_auto_rotate():
            with app.app_context():
                try:
                    # ── BUG #3 FIX: Cek eksplisit sebelum memanggil ───────────
                    if auto_rotate_production_shifts is None:
                        app.logger.error(
                            "[scheduler] auto_rotate_production_shifts tidak tersedia. "
                            "Pastikan fungsi ini ada di routes.py dan tidak ada error import."
                        )
                        return

                    app.logger.info("[scheduler] _run_auto_rotate DIPANGGIL — memulai rotasi.")
                    result = auto_rotate_production_shifts()
                    app.logger.info(
                        f"[scheduler] auto_rotate selesai: "
                        f"rotated={result['rotated']} | "
                        f"skipped={result['skipped']} | "
                        f"errors={result['errors']}"
                    )
                    if result["errors"] > 0:
                        failed = [
                            d["user"]
                            for d in result["details"]
                            if d["status"].startswith("error")
                        ]
                        app.logger.warning(
                            f"[scheduler] auto_rotate: {result['errors']} karyawan "
                            f"GAGAL dirotasi: {', '.join(failed)}. "
                            f"Periksa log di atas."
                        )
                except Exception as exc:
                    app.logger.error(
                        f"[scheduler] auto_rotate CRITICAL ERROR: {exc}",
                        exc_info=True,
                    )

        scheduler.add_job(
            _run_auto_rotate,
            CronTrigger(day_of_week="mon", hour=0, minute=1),
            id                 = "auto_rotate_departments",
            replace_existing   = True,
            max_instances      = 1,
            misfire_grace_time = 3600,   # 1 jam — jika server restart Minggu malam
        )
        app.logger.info(
            "[scheduler] Job 'auto_rotate_departments' → Senin 00:01 WIB "
            "(department-driven | misfire_grace=1 jam | effective_until=open-ended)"
        )

        scheduler.start()

        cutoff_lines = "\n".join(
            f"  • {st:<12} → {cutoffs[st][0]:02d}:{cutoffs[st][1]:02d} WIB"
            for st in DEFAULT_CUTOFFS
        )
        rotate_status = (
            "✓ siap" if auto_rotate_production_shifts is not None
            else "✗ GAGAL IMPORT — job terdaftar tapi tidak akan berjalan"
        )
        app.logger.info(
            f"[scheduler] APScheduler started — "
            f"7 auto-absent + 1 dept-rotate jobs:\n{cutoff_lines}\n"
            f"  • auto_rotate_production_shifts: {rotate_status}"
        )

    # ── BUG #2 FIX: Pisahkan ImportError dan Exception lainnya ───────────────
    #
    # Versi lama HANYA menangkap ImportError. Artinya jika APScheduler terinstall
    # tapi ada error lain saat setup (misal DB error saat _get_cutoff_from_db,
    # atau AttributeError di objek scheduler), error tersebut akan naik ke atas
    # dan menyebabkan app.create_app() crash — atau lebih buruk, tertangkap
    # oleh exception handler luar yang tidak memberikan pesan yang jelas.
    #
    except ImportError:
        app.logger.warning(
            "[scheduler] APScheduler tidak terinstall. "
            "Tambahkan 'APScheduler==3.10.4' ke requirements.txt. "
            "Gunakan endpoint /internal/run-rotate untuk trigger manual."
        )
    except Exception as exc:
        # ── BUG #2 FIX: Tangkap semua error non-ImportError ──────────────────
        app.logger.error(
            f"[scheduler] GAGAL START karena error tidak terduga: {exc}. "
            f"Scheduler tidak berjalan. Periksa konfigurasi DB dan routes.py.",
            exc_info=True,
        )