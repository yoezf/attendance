"""
seed.py — Buat akun user langsung ke database tanpa halaman CRUD.

Cara pakai:
    python seed.py                        → buat semua akun default
    python seed.py --list                 → lihat semua user di DB
    python seed.py --add                  → tambah user baru interaktif
    python seed.py --reset-password EMAIL → reset password user tertentu
    python seed.py --delete EMAIL         → hapus (soft-delete) user

Jalankan dari root folder project (direktori yang sama dengan run.py).
"""

import sys
import os
import argparse
from getpass import getpass

# Tambahkan folder app ke path agar bisa import
sys.path.insert(0, os.path.dirname(__file__))

import config
from flask import Flask
from app.models import db, User, Office, UserOffice
from werkzeug.security import generate_password_hash as _gen_hash

def generate_password_hash(password):
    """Paksa pbkdf2:sha256 agar kompatibel lintas versi Werkzeug."""
    return _gen_hash(password, method="pbkdf2:sha256")
from datetime import datetime
from zoneinfo import ZoneInfo

WIB = ZoneInfo("Asia/Jakarta")

# ── Setup Flask app minimal (tanpa blueprint) ─────────────────────────────────
app = Flask(__name__)
app.config["SQLALCHEMY_DATABASE_URI"]        = config.DATABASE_URL
app.config["SQLALCHEMY_TRACK_MODIFICATIONS"] = False
app.config["SECRET_KEY"]                     = config.SECRET_KEY
db.init_app(app)


# ── Akun default yang akan dibuat oleh seed ───────────────────────────────────
DEFAULT_ACCOUNTS = [
    
    {
        "full_name": "Maulana",
        "email":     "maul@perusahaan.com",
        "password":  "password",
        "role":      "employee",
        "department": "Operations",
    },
]


# ── Helper ────────────────────────────────────────────────────────────────────

def get_primary_office():
    """Ambil kantor pertama yang aktif, untuk di-assign ke user baru."""
    return Office.query.filter_by(is_active=True).first()


def create_user(full_name, email, password, role, department=None, assign_office=True):
    """Buat satu user baru. Return (user, created: bool)."""
    existing = User.query.filter_by(email=email.strip().lower()).first()
    if existing:
        return existing, False

    user = User(
        full_name     = full_name.strip(),
        email         = email.strip().lower(),
        password_hash = generate_password_hash(password),
        role          = role,
        department    = department,
        is_active     = True,
    )
    db.session.add(user)
    db.session.flush()  # agar user.id tersedia sebelum commit

    # Assign ke kantor utama jika ada
    if assign_office:
        office = get_primary_office()
        if office:
            uo = UserOffice(
                user_id    = user.id,
                office_id  = office.id,
                is_primary = True,
            )
            db.session.add(uo)

    db.session.commit()
    return user, True


# ── Command: seed default accounts ───────────────────────────────────────────

def cmd_seed():
    print("\n📦 Membuat akun default...\n")
    for acc in DEFAULT_ACCOUNTS:
        user, created = create_user(
            full_name  = acc["full_name"],
            email      = acc["email"],
            password   = acc["password"],
            role       = acc["role"],
            department = acc.get("department"),
        )
        status = "✅ Dibuat" if created else "⏭️  Sudah ada"
        print(f"  {status}: {user.email} [{user.role}]")

    print("\n✅ Selesai. Akun bisa dipakai login dengan password: 'password'")
    print("⚠️  Segera ganti password setelah login pertama!\n")


# ── Command: list users ───────────────────────────────────────────────────────

def cmd_list():
    users = User.query.filter_by(deleted_at=None).order_by(User.role, User.full_name).all()
    if not users:
        print("\n⚠️  Belum ada user di database.\n")
        return

    print(f"\n{'No':<4} {'Nama':<25} {'Email':<35} {'Role':<12} {'Aktif'}")
    print("-" * 85)
    for i, u in enumerate(users, 1):
        aktif = "✅" if u.is_active else "❌"
        print(f"{i:<4} {u.full_name:<25} {u.email:<35} {u.role:<12} {aktif}")
    print(f"\nTotal: {len(users)} user\n")


# ── Command: add user interaktif ──────────────────────────────────────────────

def cmd_add():
    print("\n➕ Tambah user baru\n")

    full_name = input("  Nama lengkap : ").strip()
    if not full_name:
        print("❌ Nama tidak boleh kosong.")
        return

    email = input("  Email        : ").strip().lower()
    if not email or "@" not in email:
        print("❌ Email tidak valid.")
        return

    print("  Role         : 1) employee  2) manager  3) executive")
    role_choice = input("  Pilih (1/2/3) : ").strip()
    role_map = {"1": "employee", "2": "manager", "3": "executive"}
    role = role_map.get(role_choice)
    if not role:
        print("❌ Pilihan role tidak valid.")
        return

    department = input("  Departemen (opsional, Enter untuk skip): ").strip() or None

    password = getpass("  Password     : ")
    if len(password) < 6:
        print("❌ Password minimal 6 karakter.")
        return
    password_confirm = getpass("  Konfirmasi   : ")
    if password != password_confirm:
        print("❌ Password tidak cocok.")
        return

    user, created = create_user(full_name, email, password, role, department)
    if created:
        office = get_primary_office()
        office_info = f" → di-assign ke kantor: {office.name}" if office else " (belum ada kantor di DB)"
        print(f"\n✅ User '{user.full_name}' ({user.email}) berhasil dibuat{office_info}\n")
    else:
        print(f"\n⚠️  Email '{email}' sudah terdaftar.\n")


# ── Command: reset password ───────────────────────────────────────────────────

def cmd_reset_password(email):
    user = User.query.filter_by(email=email.strip().lower(), deleted_at=None).first()
    if not user:
        print(f"\n❌ User dengan email '{email}' tidak ditemukan.\n")
        return

    new_pw = getpass(f"  Password baru untuk {user.email}: ")
    if len(new_pw) < 6:
        print("❌ Password minimal 6 karakter.")
        return
    confirm = getpass("  Konfirmasi password baru: ")
    if new_pw != confirm:
        print("❌ Password tidak cocok.")
        return

    user.password_hash       = generate_password_hash(new_pw)
    user.password_changed_at = datetime.now(WIB)
    db.session.commit()
    print(f"\n✅ Password '{user.full_name}' berhasil direset.\n")


# ── Command: delete user ──────────────────────────────────────────────────────

def cmd_delete(email):
    user = User.query.filter_by(email=email.strip().lower(), deleted_at=None).first()
    if not user:
        print(f"\n❌ User '{email}' tidak ditemukan.\n")
        return

    confirm = input(f"  Yakin hapus '{user.full_name}' ({user.email})? (y/N): ").strip().lower()
    if confirm != "y":
        print("  Dibatalkan.\n")
        return

    user.deleted_at = datetime.now(WIB)
    user.is_active  = False
    db.session.commit()
    print(f"\n✅ User '{user.full_name}' berhasil dihapus (soft delete).\n")


# ── Entry point ───────────────────────────────────────────────────────────────

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Manajemen user Attendence App")
    parser.add_argument("--list",           action="store_true",  help="Tampilkan semua user")
    parser.add_argument("--add",            action="store_true",  help="Tambah user baru")
    parser.add_argument("--reset-password", metavar="EMAIL",      help="Reset password user")
    parser.add_argument("--delete",         metavar="EMAIL",      help="Hapus user (soft delete)")
    args = parser.parse_args()

    with app.app_context():
        if args.list:
            cmd_list()
        elif args.add:
            cmd_add()
        elif args.reset_password:
            cmd_reset_password(args.reset_password)
        elif args.delete:
            cmd_delete(args.delete)
        else:
            # Default: jalankan seed
            cmd_seed()