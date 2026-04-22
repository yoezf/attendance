-- ============================================================
--  MIGRATION: Multi-Shift Attendance System
--  Database  : attendence (MySQL 8.0+)
--  Versi     : 2.0
--  Tanggal   : 2026-04-22
--
--  3 Shift yang diimplementasikan:
--    management  → Manajemen / Kantor    08:30 – 17:30  cutoff 09:00
--    shift_1     → Produksi / IT / Inv.  07:00 – 15:00  cutoff 07:30
--    shift_2     → Produksi / IT / Inv.  16:00 – 24:00  cutoff 17:00
--
--  Strategi: ADDITIVE + BACKWARD-COMPATIBLE
--    • Tidak ada kolom yang dihapus
--    • Semua kolom baru bersifat nullable (grace period)
--    • Data lama tetap valid — shift_id NULL = era pra-shift
--    • UNIQUE constraint diganti di Fase 2D (perlu maintenance window ±1 detik)
--
--  Urutan eksekusi:
--    FASE 1  → DDL Additive      (zero-downtime, aman kapan saja)
--    FASE 2  → Data & Backfill   (jalankan saat traffic rendah)
--    FASE 2D → Constraint Swap   (maintenance window singkat ±1 detik)
--    FASE 3  → Triggers & Index  (zero-downtime)
--
--  Checklist WAJIB sebelum eksekusi:
--    [ ] mysqldump backup lengkap sudah dilakukan
--    [ ] Fase 1 sudah ditest di staging
--    [ ] Tidak ada duplikat: SELECT user_id, work_date, COUNT(*)
--        FROM attendance_logs GROUP BY 1,2 HAVING COUNT(*)>1;
--    [ ] Konfirmasi shift data seed sesuai dengan offices di produksi
-- ============================================================

SET NAMES utf8mb4;
SET time_zone = '+07:00';
SET FOREIGN_KEY_CHECKS = 0;   -- Dimatikan selama migrasi; AKTIFKAN kembali di akhir


-- ============================================================
--  FASE 1A — Buat tabel shifts (master data shift kerja)
--
--  Satu baris = satu shift di satu kantor.
--  Kantor dengan 3 shift = 3 baris di tabel ini.
--  is_active memungkinkan nonaktifkan shift tanpa hapus history.
-- ============================================================

CREATE TABLE IF NOT EXISTS shifts (
    id                     CHAR(36)     NOT NULL DEFAULT (UUID()),
    office_id              CHAR(36)     NOT NULL             COMMENT 'FK ke offices.id — shift milik kantor ini',
    name                   VARCHAR(80)  NOT NULL             COMMENT 'Nama display, e.g. Shift 1 — Produksi',
    shift_type             ENUM('management','shift_1','shift_2')
                                        NOT NULL             COMMENT 'Tipe shift: management=kantor, shift_1=pagi, shift_2=sore-malam',
    work_start             TIME         NOT NULL             COMMENT 'Jam mulai kerja, e.g. 07:00:00',
    work_end               TIME         NOT NULL             COMMENT 'Jam selesai kerja, e.g. 15:00:00',
    cutoff_time            TIME         NOT NULL             COMMENT 'Batas check-in; lewat ini → otomatis ABSENT oleh scheduler',
    late_tolerance_minutes INT          NOT NULL DEFAULT 15  COMMENT 'Menit toleransi keterlambatan',
    crosses_midnight       TINYINT(1)   NOT NULL DEFAULT 0   COMMENT '1 jika shift melewati tengah malam (Shift 2: 16:00–24:00)',
    is_active              TINYINT(1)   NOT NULL DEFAULT 1   COMMENT 'Soft-disable; 0 = nonaktif tanpa hapus data historis',
    color_hex              CHAR(7)                          COMMENT 'Warna UI opsional, e.g. #1B4F72',
    meta                   JSON                             COMMENT 'Extensible — data tambahan future-proof',
    created_at             DATETIME     NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at             DATETIME     ON UPDATE CURRENT_TIMESTAMP,

    PRIMARY KEY (id),
    CONSTRAINT fk_shift_office
        FOREIGN KEY (office_id) REFERENCES offices(id) ON DELETE RESTRICT,
    INDEX idx_shift_office_type (office_id, shift_type),
    INDEX idx_shift_active      (is_active),
    INDEX idx_shift_type        (shift_type)

) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci
  COMMENT='Master data shift kerja per kantor — mendukung multi-shift';


-- ============================================================
--  FASE 1B — Tambah shift_id ke work_schedules
--
--  Setiap jadwal karyawan kini bisa merujuk ke shift tertentu.
--  NULL = belum di-assign shift (karyawan lama, fallback ke management).
-- ============================================================

ALTER TABLE work_schedules
    ADD COLUMN shift_id CHAR(36) NULL
        COMMENT 'FK ke shifts.id — shift yang berlaku untuk jadwal ini; NULL = fallback management'
        AFTER office_id,
    ADD CONSTRAINT fk_ws_shift
        FOREIGN KEY (shift_id) REFERENCES shifts(id) ON DELETE SET NULL;


-- ============================================================
--  FASE 1C — Tambah shift_id + shift_date ke attendance_logs
--
--  shift_date: tanggal shift aktual (untuk shift malam, ini hari shift MULAI)
--  work_date tetap ada untuk backward-compatibility (tidak dihapus)
-- ============================================================

ALTER TABLE attendance_logs
    ADD COLUMN shift_id   CHAR(36) NULL
        COMMENT 'FK ke shifts.id — shift saat log ini dibuat; NULL = pra-implementasi shift'
        AFTER office_id,
    ADD COLUMN shift_date DATE     NULL
        COMMENT 'Tanggal shift (bukan tanggal selesai untuk shift malam — selalu tanggal shift mulai)'
        AFTER work_date,
    ADD CONSTRAINT fk_al_shift
        FOREIGN KEY (shift_id) REFERENCES shifts(id) ON DELETE SET NULL;


-- ============================================================
--  FASE 2A — Seed data 3 shift untuk setiap kantor aktif
--
--  Script ini idempotent: INSERT IGNORE tidak akan duplikat.
--  Jika ingin re-run: DELETE FROM shifts terlebih dahulu.
--
--  Management : 08:30–17:30  cutoff 09:00  warna navy
--  Shift 1    : 07:00–15:00  cutoff 07:30  warna hijau
--  Shift 2    : 16:00–24:00  cutoff 17:00  warna oranye  crosses_midnight=1
-- ============================================================

INSERT IGNORE INTO shifts
    (id, office_id, name, shift_type, work_start, work_end,
     cutoff_time, late_tolerance_minutes, crosses_midnight, is_active, color_hex)
SELECT
    UUID()                   AS id,
    o.id                     AS office_id,
    'Manajemen / Kantor'     AS name,
    'management'             AS shift_type,
    '08:30:00'               AS work_start,
    '17:30:00'               AS work_end,
    '09:00:00'               AS cutoff_time,
    15                       AS late_tolerance_minutes,
    0                        AS crosses_midnight,
    1                        AS is_active,
    '#1B4F72'                AS color_hex
FROM offices o
WHERE o.is_active = 1

UNION ALL

SELECT
    UUID(), o.id,
    'Shift 1 — Produksi / IT / Inventaris', 'shift_1',
    '07:00:00', '15:00:00',
    '07:30:00', 15, 0, 1, '#1E8449'
FROM offices o
WHERE o.is_active = 1

UNION ALL

SELECT
    UUID(), o.id,
    'Shift 2 — Produksi / IT / Inventaris', 'shift_2',
    '16:00:00', '24:00:00',
    '17:00:00', 15, 1, 1, '#BA4A00'
FROM offices o
WHERE o.is_active = 1;


-- ============================================================
--  FASE 2B — Backfill shift_date dari work_date (data lama)
--
--  Untuk semua log pra-shift: shift_date = work_date
--  Ini memastikan UNIQUE constraint baru tidak gagal.
-- ============================================================

UPDATE attendance_logs
SET shift_date = work_date
WHERE shift_date IS NULL
  AND work_date  IS NOT NULL;


-- ============================================================
--  FASE 2C — Backfill shift_id untuk data lama
--
--  Strategi: assign ke shift 'management' di kantor yang sama.
--  Logika: data lama dibuat saat hanya ada 1 shift (jam kantor),
--          sehingga management adalah fallback yang paling akurat.
--
--  Jalankan ini setelah Fase 2A (shifts sudah ada).
-- ============================================================

UPDATE attendance_logs al
JOIN shifts s
    ON  s.office_id    = al.office_id
    AND s.shift_type   = 'management'
    AND s.is_active    = 1
SET al.shift_id = s.id
WHERE al.shift_id IS NULL;


-- ============================================================
--  FASE 2D — Ganti UNIQUE constraint
--
--  ⚠ PERHATIAN: Langkah ini membutuhkan brief table lock (~1 detik).
--  Jalankan di maintenance window (malam hari, traffic rendah).
--
--  Verifikasi duplikat sebelum eksekusi (HARUS = 0 baris):
--
--  SELECT user_id, shift_id, shift_date, COUNT(*) AS cnt
--  FROM attendance_logs
--  WHERE shift_id IS NOT NULL AND shift_date IS NOT NULL
--  GROUP BY user_id, shift_id, shift_date
--  HAVING cnt > 1;
--
--  LAMA: UNIQUE (user_id, work_date, office_id)
--  BARU: UNIQUE (user_id, shift_id, shift_date)
--        → mendukung 1 user bisa punya record di 2 shift berbeda di hari sama
-- ============================================================

ALTER TABLE attendance_logs
    DROP INDEX  attendance_unique_per_day,
    ADD  CONSTRAINT attendance_unique_per_shift
         UNIQUE (user_id, shift_id, shift_date);


-- ============================================================
--  FASE 3A — Trigger updated_at untuk tabel shifts
-- ============================================================

CREATE TRIGGER trg_shifts_updated_at
    BEFORE UPDATE ON shifts
    FOR EACH ROW
    SET NEW.updated_at = NOW();


-- ============================================================
--  FASE 3B — Index tambahan untuk query performa dashboard
--
--  Queries paling umum di dashboard:
--    1. Rekap absensi per shift per kantor (laporan manager)
--    2. Cari log berdasarkan shift_date range
--    3. Filter shift_type di laporan executive
-- ============================================================

-- Index komposit untuk rekap per shift + tanggal (query laporan utama)
CREATE INDEX idx_attendance_shift_date
    ON attendance_logs (shift_id, shift_date);

-- Index untuk work_schedules per shift (query resolusi shift user)
CREATE INDEX idx_schedule_shift
    ON work_schedules (shift_id, effective_until);


-- ============================================================
--  FASE 3C — Assign shift_id ke work_schedules karyawan lama
--
--  Assign semua work_schedules yang belum punya shift_id
--  ke shift 'management' di kantor yang sama.
--  Manager dapat override via UI setelah ini.
-- ============================================================

UPDATE work_schedules ws
JOIN shifts s
    ON  s.office_id  = ws.office_id
    AND s.shift_type = 'management'
    AND s.is_active  = 1
SET ws.shift_id = s.id
WHERE ws.shift_id IS NULL;


-- ============================================================
--  VERIFIKASI AKHIR — Jalankan setelah semua fase selesai
-- ============================================================

SELECT '=== VERIFIKASI SHIFT SYSTEM ===' AS info;

SELECT
    'shifts'              AS tabel,
    COUNT(*)              AS total_baris,
    SUM(is_active)        AS aktif
FROM shifts
UNION ALL
SELECT
    'work_schedules (shift assigned)',
    COUNT(*),
    SUM(shift_id IS NOT NULL)
FROM work_schedules
UNION ALL
SELECT
    'attendance_logs (shift assigned)',
    COUNT(*),
    SUM(shift_id IS NOT NULL)
FROM attendance_logs;

-- Detail shift per kantor
SELECT
    o.name                           AS kantor,
    s.shift_type,
    s.name                           AS nama_shift,
    TIME_FORMAT(s.work_start, '%H:%i')  AS mulai,
    TIME_FORMAT(s.work_end,   '%H:%i')  AS selesai,
    TIME_FORMAT(s.cutoff_time,'%H:%i')  AS cutoff,
    s.crosses_midnight               AS lintas_tengah_malam,
    s.color_hex                      AS warna_ui
FROM shifts s
JOIN offices o ON o.id = s.office_id
ORDER BY o.name, s.shift_type;

-- Karyawan yang BELUM di-assign shift (perlu diurus manager)
SELECT
    u.full_name,
    u.email,
    u.department,
    o.name AS kantor
FROM work_schedules ws
JOIN users u  ON u.id  = ws.user_id
JOIN offices o ON o.id = ws.office_id
WHERE ws.shift_id IS NULL
  AND u.deleted_at IS NULL
  AND u.is_active  = 1;


-- ============================================================
--  RE-ENABLE FOREIGN KEY CHECKS
-- ============================================================

SET FOREIGN_KEY_CHECKS = 1;

-- ============================================================
--  END OF MIGRATION
--  Lanjutkan dengan:
--    1. Update models.py  → tambah class Shift + relasi
--    2. Update routes.py  → get_user_shift(), is_past_cutoff_for_user()
--    3. Update __init__.py → 3 APScheduler jobs (management, shift_1, shift_2)
--    4. Deploy & test di staging sebelum produksi
-- ============================================================
