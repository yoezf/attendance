-- =============================================================================
--  migration_shift_window.sql
--  Tambah kolom window check-in dan toleransi check-out ke tabel `shifts`
--
--  Jalankan sekali saja di database produksi:
--    mysql -u <user> -p <dbname> < migration_shift_window.sql
-- =============================================================================

ALTER TABLE shifts
  ADD COLUMN checkin_open_before_minutes INT NOT NULL DEFAULT 120
    COMMENT 'Menit sebelum work_start karyawan sudah bisa check-in (default 120 = 2 jam)'
    AFTER crosses_midnight,
  ADD COLUMN checkout_grace_minutes INT NOT NULL DEFAULT 120
    COMMENT 'Menit toleransi check-out setelah work_end (default 120 = 2 jam)'
    AFTER checkin_open_before_minutes;

-- Verifikasi
SELECT id, name, shift_type,
       TIME_FORMAT(work_start, '%H:%i')   AS work_start,
       TIME_FORMAT(work_end,   '%H:%i')   AS work_end,
       TIME_FORMAT(cutoff_time,'%H:%i')   AS cutoff,
       checkin_open_before_minutes,
       checkout_grace_minutes
FROM shifts
ORDER BY office_id, shift_type;
