"""
run.py — Entry point Sistem Absensi Digital

Cara pakai:
    python run.py          → jalankan server
    Buka: http://localhost:5000/auth/login
"""

from app import create_app

app = create_app()

if __name__ == "__main__":
    print("\n" + "=" * 52)
    print("  Sistem Absensi Digital")
    print("=" * 52)
    print("  Buka: http://localhost:5000/auth/login")
    print("=" * 52 + "\n")
    app.run(debug=True, port=5000)