-- Step 1: Tambah rejection_note (jalankan dulu, cek hasilnya)
ALTER TABLE bank_accounts
  ADD COLUMN rejection_note TEXT NULL
    COMMENT 'Catatan penolakan dari manajer. NULL = belum/sudah diterima.'
  AFTER verified_at;
 
-- Step 2: Tambah notes (jalankan setelah step 1 berhasil)
ALTER TABLE bank_accounts
  ADD COLUMN notes TEXT NULL
    COMMENT 'Catatan tambahan rekening'
  AFTER rejection_note;
 
-- Step 3: Verifikasi — pastikan kedua kolom sudah ada
SELECT
  COLUMN_NAME,
  COLUMN_TYPE,
  IS_NULLABLE,
  ORDINAL_POSITION
FROM INFORMATION_SCHEMA.COLUMNS
WHERE TABLE_SCHEMA = DATABASE()
  AND TABLE_NAME   = 'bank_accounts'
ORDER BY ORDINAL_POSITION;