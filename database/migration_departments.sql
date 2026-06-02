-- =============================================================================
--  migration_departments.sql
--  Tambah tabel `departments` + kolom `department_id` di `users`
--
--  Cara pakai:
--    mysql -u <user> -p <dbname> < migration_departments.sql
--
--  Rollback:
--    ALTER TABLE users DROP FOREIGN KEY fk_users_department_id;
--    ALTER TABLE users DROP INDEX idx_users_department;
--    ALTER TABLE users DROP COLUMN department_id;
--    DROP TABLE IF EXISTS departments;
-- =============================================================================

-- ── 1. Buat tabel departments ─────────────────────────────────────────────────
CREATE TABLE IF NOT EXISTS departments (
    id                  VARCHAR(36)   NOT NULL,
    name                VARCHAR(100)  NOT NULL,
    description         VARCHAR(255)  NULL,
    color               VARCHAR(7)    NOT NULL DEFAULT '#4f6ef7',
    default_shift_type  ENUM(
                            'management','shift_1','shift_2',
                            'shift_3','shift_4','shift_5','shift_6'
                        ) NULL,
    rotation_enabled    TINYINT(1)    NOT NULL DEFAULT 0,
    rotation_shift_a    ENUM(
                            'management','shift_1','shift_2',
                            'shift_3','shift_4','shift_5','shift_6'
                        ) NULL,
    rotation_shift_b    ENUM(
                            'management','shift_1','shift_2',
                            'shift_3','shift_4','shift_5','shift_6'
                        ) NULL,
    created_at          DATETIME      NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at          DATETIME      NULL     ON UPDATE CURRENT_TIMESTAMP,

    PRIMARY KEY (id),
    UNIQUE KEY uq_department_name (name),
    KEY idx_dept_rotation (rotation_enabled)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;


-- ── 2. Tambah kolom department_id ke users ────────────────────────────────────
-- MySQL tidak mendukung ADD COLUMN IF NOT EXISTS di versi lama.
-- Periksa dulu apakah kolom sudah ada sebelum menjalankan ALTER ini:
--
--   SELECT COUNT(*) FROM INFORMATION_SCHEMA.COLUMNS
--   WHERE TABLE_SCHEMA = DATABASE()
--     AND TABLE_NAME   = 'users'
--     AND COLUMN_NAME  = 'department_id';
--
-- Jika hasilnya 0 (kolom belum ada), jalankan perintah di bawah ini:

ALTER TABLE users
    ADD COLUMN department_id VARCHAR(36) NULL
        AFTER employee_code;


-- ── 3. Index pada department_id ───────────────────────────────────────────────
ALTER TABLE users
    ADD INDEX idx_users_department (department_id);


-- ── 4. Foreign key constraint ─────────────────────────────────────────────────
-- ON DELETE SET NULL: hapus dept maka department_id di user jadi NULL (aman)
ALTER TABLE users
    ADD CONSTRAINT fk_users_department_id
        FOREIGN KEY (department_id)
        REFERENCES departments (id)
        ON DELETE SET NULL
        ON UPDATE CASCADE;


UPDATE work_schedules ws
JOIN shifts s ON s.id = ws.shift_id
SET ws.effective_until = NULL
WHERE ws.effective_until IS NOT NULL
  AND ws.effective_from  <= CURDATE()
  AND ws.effective_until >= CURDATE()
  AND s.shift_type IN ('shift_1', 'shift_2');