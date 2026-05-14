-- =============================================================================
--  migration_shift_swap.sql
--  Fitur Tukar Shift Antar Karyawan (Shift Swap)
--
--  Jalankan sekali di database produksi:
--    mysql -u <user> -p <db_name> < migration_shift_swap.sql
--
--  Tabel baru:
--    shift_swap_requests  — pengajuan tukar shift dari A ke B
--
--  Mekanisme swap saat di-accept:
--    Sistem membuat dua entri WorkSchedule override dengan
--    effective_from = effective_until = tanggal swap masing-masing.
--    get_user_shift() sudah order by effective_from DESC, sehingga
--    override ini otomatis menang tanpa perlu ubah logika checkin.
-- =============================================================================

CREATE TABLE IF NOT EXISTS shift_swap_requests (
    id                  VARCHAR(36)  NOT NULL PRIMARY KEY,

    -- Pihak A: yang mengajukan tukar
    requester_id        VARCHAR(36)  NOT NULL,
    -- Shift A di tanggal swap_date (di-resolve saat pengajuan dibuat)
    requester_shift_id  VARCHAR(36)  NULL,
    -- Tanggal yang ingin ditukar dari sisi A
    swap_date           DATE         NOT NULL,

    -- Pihak B: yang diminta tukar
    target_id           VARCHAR(36)  NOT NULL,
    -- Shift B di tanggal target_date (di-resolve saat pengajuan dibuat)
    target_shift_id     VARCHAR(36)  NULL,
    -- Tanggal dari sisi B (bisa sama atau berbeda dengan swap_date)
    target_date         DATE         NOT NULL,

    -- Status alur pengajuan
    -- pending   → menunggu B merespons
    -- accepted  → B setuju, WorkSchedule override sudah dibuat
    -- rejected  → B menolak
    -- cancelled → A membatalkan sebelum B merespons
    -- expired   → tidak direspons dalam batas waktu (opsional, ditangani scheduler)
    status              ENUM('pending','accepted','rejected','cancelled','expired')
                        NOT NULL DEFAULT 'pending',

    -- Catatan opsional
    requester_note      TEXT,
    target_note         TEXT,

    -- WorkSchedule override yang dibuat saat accepted (untuk audit/rollback)
    req_override_ws_id  VARCHAR(36)  NULL   COMMENT 'WorkSchedule override milik A',
    tgt_override_ws_id  VARCHAR(36)  NULL   COMMENT 'WorkSchedule override milik B',

    -- Notifikasi ke manajer
    manager_notif_id    VARCHAR(36)  NULL,

    -- Timestamps
    created_at          DATETIME     NOT NULL DEFAULT CURRENT_TIMESTAMP,
    resolved_at         DATETIME     NULL,
    updated_at          DATETIME     NULL     ON UPDATE CURRENT_TIMESTAMP,

    -- FK
    CONSTRAINT fk_swap_requester  FOREIGN KEY (requester_id)       REFERENCES users(id)  ON DELETE CASCADE,
    CONSTRAINT fk_swap_target     FOREIGN KEY (target_id)          REFERENCES users(id)  ON DELETE CASCADE,
    CONSTRAINT fk_swap_req_shift  FOREIGN KEY (requester_shift_id) REFERENCES shifts(id) ON DELETE SET NULL,
    CONSTRAINT fk_swap_tgt_shift  FOREIGN KEY (target_shift_id)    REFERENCES shifts(id) ON DELETE SET NULL,

    -- Index untuk query umum
    INDEX idx_swap_requester (requester_id, status),
    INDEX idx_swap_target    (target_id,    status),
    INDEX idx_swap_date      (swap_date),
    INDEX idx_swap_status    (status)

) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci
  COMMENT='Pengajuan tukar shift antar karyawan. Satu baris = satu pengajuan A → B.';

ALTER TABLE shift_swap_requests
  ADD COLUMN duration_days INT NOT NULL DEFAULT 1
    COMMENT 'Durasi tukar shift dalam hari kerja (1-7)';

-- ============================================================
-- migration_kalender.sql
-- Tambah kolom dayoff_type ke tabel company_day_offs
-- Jalankan SEKALI di database production sebelum deploy.
-- ============================================================

ALTER TABLE company_day_offs
  ADD COLUMN dayoff_type VARCHAR(20) NOT NULL DEFAULT 'perusahaan'
  CHECK (dayoff_type IN ('nasional', 'bersama', 'mingguan', 'perusahaan'));

-- Jika database-mu adalah MySQL / MariaDB (tidak support inline CHECK):
-- ALTER TABLE company_day_offs
--   ADD COLUMN dayoff_type VARCHAR(20) NOT NULL DEFAULT 'perusahaan';
-- ALTER TABLE company_day_offs
--   ADD CONSTRAINT ck_company_day_off_type
--   CHECK (dayoff_type IN ('nasional', 'bersama', 'mingguan', 'perusahaan'));

-- Verifikasi
SELECT id, date, name, dayoff_type FROM company_day_offs LIMIT 5;