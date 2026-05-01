"""
fix_duplicate_attendance.py
===========================
Script satu kali untuk membersihkan duplikat di tabel attendance_logs.

CARA PAKAI:
    python fix_duplicate_attendance.py          # dry-run (tidak ada perubahan)
    python fix_duplicate_attendance.py --apply  # terapkan perubahan

LOGIKA:
    Duplikat = dua atau lebih baris untuk (user_id, tanggal_kerja) yang sama.
    Prioritas SIMPAN: present > late > sick > extra_off > day_off > absent
    Untuk status sama: pilih yang punya check_in_at (bukan NULL).
    Yang lain: hapus (DELETE), bukan soft-delete.

AMAN:
    - Dry-run default, perlu --apply eksplisit.
    - Setiap penghapusan di-log ke konsol.
    - Dibungkus satu transaksi → rollback otomatis jika ada error.
"""

from __future__ import annotations

import sys
import os

# ── Setup path agar bisa import app ──────────────────────────────────────────
# Jalankan dari root project (folder yang berisi app/)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

try:
    from app import create_app
    from app.models import db, AttendanceLog, AttendanceCorrection
except ImportError as e:
    print(f"[ERROR] Gagal import app: {e}")
    print("Pastikan script dijalankan dari root project.")
    sys.exit(1)

from sqlalchemy import text

DRY_RUN = "--apply" not in sys.argv

# Prioritas status: lebih tinggi = lebih penting, DIPERTAHANKAN
STATUS_PRIORITY: dict[str, int] = {
    "present":   6,
    "late":      5,
    "sick":      4,
    "remote":    3,
    "extra_off": 2,
    "day_off":   1,
    "absent":    0,
}


def pick_winner(logs: list[AttendanceLog]) -> AttendanceLog:
    """
    Pilih satu log yang akan DIPERTAHANKAN dari sekumpulan duplikat.

    Kriteria (berurutan):
    1. Status dengan prioritas tertinggi (present > late > ... > absent)
    2. Jika prioritas sama: pilih yang punya check_in_at
    3. Jika masih sama: pilih yang punya check_out_at
    4. Jika masih sama: pilih yang paling baru (created_at terbesar)
    5. Terakhir: pilih berdasarkan source (gps > manual > correction > system)
    """
    SOURCE_PRIO = {"gps": 4, "manual": 3, "correction": 2, "system": 1}

    def score(log: AttendanceLog) -> tuple:
        return (
            STATUS_PRIORITY.get(log.status or "absent", 0),
            1 if log.check_in_at  else 0,
            1 if log.check_out_at else 0,
            log.created_at.timestamp() if log.created_at else 0,
            SOURCE_PRIO.get(log.source or "system", 0),
        )

    return max(logs, key=score)


def effective_date(log: AttendanceLog):
    """Tanggal efektif log — shift_date jika ada, fallback ke work_date."""
    return log.shift_date or log.work_date


def find_duplicates() -> dict[tuple, list[AttendanceLog]]:
    """
    Cari semua grup duplikat: (user_id, tanggal_kerja) dengan > 1 baris.
    Tanggal kerja = shift_date jika ada, else work_date.
    """
    all_logs = AttendanceLog.query.order_by(
        AttendanceLog.user_id,
        AttendanceLog.shift_date,
        AttendanceLog.work_date,
        AttendanceLog.created_at,
    ).all()

    groups: dict[tuple, list[AttendanceLog]] = {}
    for log in all_logs:
        key = (str(log.user_id), effective_date(log).isoformat())
        groups.setdefault(key, []).append(log)

    return {k: v for k, v in groups.items() if len(v) > 1}


def merge_corrections(loser: AttendanceLog, winner: AttendanceLog) -> None:
    """
    Pindahkan AttendanceCorrection dari log yang akan dihapus ke winner.
    """
    AttendanceCorrection.query.filter_by(
        attendance_log_id=loser.id
    ).update({"attendance_log_id": winner.id}, synchronize_session=False)


def run():
    app = create_app()

    with app.app_context():
        print("=" * 65)
        print("  Absensi Duplicate Cleaner")
        print(f"  Mode: {'DRY-RUN (tidak ada perubahan)' if DRY_RUN else '⚠️  APPLY — perubahan AKTIF'}")
        print("=" * 65)

        dupes = find_duplicates()

        if not dupes:
            print("\n✅ Tidak ada duplikat ditemukan. Database bersih.")
            return

        print(f"\nDitemukan {len(dupes)} grup duplikat:\n")

        total_deleted = 0
        errors        = 0

        for (user_id, date_str), logs in sorted(dupes.items()):
            winner  = pick_winner(logs)
            losers  = [l for l in logs if l.id != winner.id]

            status_list = ", ".join(
                f"{l.status}({l.source})" for l in logs
            )
            print(
                f"  user={user_id[:8]}… date={date_str} "
                f"[{len(logs)} baris: {status_list}]"
            )
            print(
                f"    → PERTAHANKAN: id={winner.id[:8]}… "
                f"status={winner.status} source={winner.source} "
                f"check_in={winner.check_in_at}"
            )

            for loser in losers:
                print(
                    f"    → HAPUS:       id={loser.id[:8]}… "
                    f"status={loser.status} source={loser.source} "
                    f"check_in={loser.check_in_at}"
                )

                if not DRY_RUN:
                    try:
                        # Pindahkan koreksi ke winner agar tidak orphan
                        merge_corrections(loser, winner)

                        # Jika winner belum punya check_in tapi loser punya → migrate
                        if not winner.check_in_at and loser.check_in_at:
                            winner.check_in_at         = loser.check_in_at
                            winner.check_in_lat        = loser.check_in_lat
                            winner.check_in_lng        = loser.check_in_lng
                            winner.gps_accuracy_meters = loser.gps_accuracy_meters
                            winner.distance_meters     = loser.distance_meters
                            winner.late_minutes        = loser.late_minutes
                            # Jangan timpa status jika winner lebih baik
                            if STATUS_PRIORITY.get(loser.status, 0) > STATUS_PRIORITY.get(winner.status, 0):
                                winner.status = loser.status
                                winner.source = loser.source
                            print(f"      (check_in migrated dari loser ke winner)")

                        # Jika winner belum punya check_out tapi loser punya → migrate
                        if not winner.check_out_at and loser.check_out_at:
                            winner.check_out_at      = loser.check_out_at
                            winner.check_out_lat     = loser.check_out_lat
                            winner.check_out_lng     = loser.check_out_lng
                            winner.working_minutes   = loser.working_minutes
                            print(f"      (check_out migrated dari loser ke winner)")

                        db.session.delete(loser)
                        total_deleted += 1

                    except Exception as exc:
                        print(f"    [ERROR] Gagal hapus {loser.id}: {exc}")
                        errors += 1
                        db.session.rollback()
                        continue
                else:
                    total_deleted += 1  # dry-run count

        print("\n" + "=" * 65)
        if DRY_RUN:
            print(f"  DRY-RUN: {total_deleted} baris akan dihapus dari {len(dupes)} grup.")
            print("  Jalankan dengan --apply untuk menerapkan perubahan.")
        else:
            if errors == 0:
                try:
                    db.session.commit()
                    print(f"  ✅ Selesai: {total_deleted} baris duplikat dihapus.")
                except Exception as exc:
                    db.session.rollback()
                    print(f"  ❌ Commit gagal: {exc}")
            else:
                db.session.rollback()
                print(f"  ❌ Ada {errors} error — semua perubahan dibatalkan (rollback).")
        print("=" * 65)


if __name__ == "__main__":
    run()