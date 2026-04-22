-- ============================================================
--  RESET & RESTORE — Hapus data dummy, gunakan data real VPS
--  Database: attendence (MySQL 8.0+)
--
--  PERHATIAN: Script ini MENGHAPUS SEMUA DATA di database lokal,
--  lalu mengisi ulang dari backup_20260414.sql.
--
--  CARA PAKAI (jalankan di terminal):
--
--    Langkah 1 — Jalankan file ini (hapus semua data):
--      mysql -u root -p attendence < reset_and_restore.sql
--
--    Langkah 2 — Restore backup real dari VPS:
--      mysql -u root -p attendence < backup_20260414.sql
--
--    Langkah 3 — Buat tabel baru & isi seed:
--      mysql -u root -p attendence < migration_new_tables.sql
--
--  ATAU sekaligus dalam satu perintah:
--    mysql -u root -p attendence < reset_and_restore.sql && \
--    mysql -u root -p attendence < backup_20260414.sql   && \
--    mysql -u root -p attendence < migration_new_tables.sql
-- ============================================================

SET NAMES utf8mb4;
SET time_zone = '+07:00';

-- Matikan foreign key checks agar bisa hapus dalam urutan bebas
SET FOREIGN_KEY_CHECKS = 0;

-- ============================================================
--  HAPUS SEMUA DATA (TRUNCATE lebih cepat dari DELETE *)
--  Urutan tidak penting karena FK checks dimatikan.
-- ============================================================

-- Tabel inti attendance
TRUNCATE TABLE audit_logs;
TRUNCATE TABLE notifications;
TRUNCATE TABLE attendance_corrections;
TRUNCATE TABLE attendance_logs;
TRUNCATE TABLE leave_requests;
TRUNCATE TABLE company_day_offs;
TRUNCATE TABLE work_schedules;
TRUNCATE TABLE user_offices;
TRUNCATE TABLE users;
TRUNCATE TABLE offices;

-- Tabel produksi & inventaris (jika sudah ada)
TRUNCATE TABLE IF EXISTS production_performances;
TRUNCATE TABLE IF EXISTS equipment_assignments;
TRUNCATE TABLE IF EXISTS equipment;
TRUNCATE TABLE IF EXISTS pico_accounts;
TRUNCATE TABLE IF EXISTS picos;
TRUNCATE TABLE IF EXISTS bank_accounts;
TRUNCATE TABLE IF EXISTS production_projects;

-- Aktifkan kembali foreign key checks
SET FOREIGN_KEY_CHECKS = 1;

-- ============================================================
--  VERIFIKASI — Pastikan semua tabel kosong
-- ============================================================

SELECT 'offices'              AS tabel, COUNT(*) AS jumlah_baris FROM offices
UNION ALL SELECT 'users',                          COUNT(*) FROM users
UNION ALL SELECT 'user_offices',                   COUNT(*) FROM user_offices
UNION ALL SELECT 'work_schedules',                 COUNT(*) FROM work_schedules
UNION ALL SELECT 'company_day_offs',               COUNT(*) FROM company_day_offs
UNION ALL SELECT 'leave_requests',                 COUNT(*) FROM leave_requests
UNION ALL SELECT 'attendance_logs',                COUNT(*) FROM attendance_logs
UNION ALL SELECT 'attendance_corrections',         COUNT(*) FROM attendance_corrections
UNION ALL SELECT 'notifications',                  COUNT(*) FROM notifications
UNION ALL SELECT 'audit_logs',                     COUNT(*) FROM audit_logs;

-- ============================================================
--  SELESAI — Lanjutkan dengan menjalankan backup_20260414.sql
-- ============================================================
