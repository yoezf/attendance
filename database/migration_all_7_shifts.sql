-- =============================================================================
--  migration_all_7_shifts.sql
--  Seed / migrasi lengkap untuk semua 7 tipe shift ke tabel `shifts`.
--
--  AMAN dijalankan berulang kali: setiap INSERT dibungkus NOT EXISTS
--  sehingga tidak akan membuat duplikat jika shift sudah ada.
--
--  Pemetaan shift ke kebutuhan perusahaan:
--    shift_3     → Inventaris 1   : 06:00–14:00  (normal)
--    shift_1     → Produksi 1     : 07:00–15:00  (normal)
--    management  → Kantor         : 08:30–17:30  (normal)
--    shift_4     → Inventaris 2   : 11:00–19:00  (normal)
--    shift_2     → Produksi 2     : 16:00–00:00  (crosses_midnight)
--    shift_5     → Inventaris 3   : 17:00–01:00  (crosses_midnight)
--    shift_6     → Security       : 23:00–08:00  (crosses_midnight)
--
--  PRASYARAT:
--    • Jalankan dulu untuk lihat daftar office yang aktif:
--        SELECT id, name FROM offices WHERE is_active = 1;
--    • Pastikan ENUM shift_type di MySQL sudah berisi semua 7 nilai
--      (Step 0 di bawah).
--
--  URUTAN EKSEKUSI:
--    Step 0 → Pastikan ENUM MySQL sudah diperbarui
--    Step 1 → Insert shift_3    (Inventaris 1,  06:00–14:00)
--    Step 2 → Insert shift_1    (Produksi 1,    07:00–15:00)
--    Step 3 → Insert management (Kantor,        08:30–17:30)
--    Step 4 → Insert shift_4    (Inventaris 2,  11:00–19:00)
--    Step 5 → Insert shift_2    (Produksi 2,    16:00–00:00, crosses_midnight)
--    Step 6 → Insert shift_5    (Inventaris 3,  17:00–01:00, crosses_midnight)
--    Step 7 → Insert shift_6    (Security,      23:00–08:00, crosses_midnight)
--    Step 8 → Verifikasi hasil
-- =============================================================================


-- =============================================================================
--  Step 0 — Perbarui ENUM shift_type (KHUSUS MySQL / MariaDB)
--           Skip langkah ini jika kolom shift_type bertipe VARCHAR atau PostgreSQL.
-- =============================================================================

ALTER TABLE shifts
  MODIFY COLUMN shift_type
  ENUM('management','shift_1','shift_2','shift_3','shift_4','shift_5','shift_6')
  NOT NULL
  COMMENT 'Tipe shift: management=kantor, shift_1-6=operasional';


-- =============================================================================
--  Step 1 — shift_3 : Inventaris 1 (06:00–14:00, cutoff 06:30)
-- =============================================================================

INSERT INTO shifts (
    id, office_id, name, shift_type,
    work_start, work_end, cutoff_time,
    late_tolerance_minutes, crosses_midnight,
    checkin_open_before_minutes, checkout_grace_minutes,
    is_active, color_hex, created_at
)
SELECT
    UUID(),
    o.id,
    CONCAT('Inventaris 1 — ', o.name),
    'shift_3',
    '06:00:00',
    '14:00:00',
    '06:30:00',
    30,
    FALSE,
    120,
    120,
    TRUE,
    '#0891b2',
    NOW()
FROM offices o
WHERE o.is_active = 1
  AND NOT EXISTS (
      SELECT 1 FROM shifts s
      WHERE s.office_id = o.id
        AND s.shift_type = 'shift_3'
  );


-- =============================================================================
--  Step 2 — shift_1 : Produksi 1 (07:00–15:00, cutoff 07:30)
-- =============================================================================

INSERT INTO shifts (
    id, office_id, name, shift_type,
    work_start, work_end, cutoff_time,
    late_tolerance_minutes, crosses_midnight,
    checkin_open_before_minutes, checkout_grace_minutes,
    is_active, color_hex, created_at
)
SELECT
    UUID(),
    o.id,
    CONCAT('Produksi 1 — ', o.name),
    'shift_1',
    '07:00:00',
    '15:00:00',
    '07:30:00',
    30,
    FALSE,
    120,
    120,
    TRUE,
    '#16a34a',
    NOW()
FROM offices o
WHERE o.is_active = 1
  AND NOT EXISTS (
      SELECT 1 FROM shifts s
      WHERE s.office_id = o.id
        AND s.shift_type = 'shift_1'
  );


-- =============================================================================
--  Step 3 — management : Kantor (08:30–17:30, cutoff 09:00)
-- =============================================================================

INSERT INTO shifts (
    id, office_id, name, shift_type,
    work_start, work_end, cutoff_time,
    late_tolerance_minutes, crosses_midnight,
    checkin_open_before_minutes, checkout_grace_minutes,
    is_active, color_hex, created_at
)
SELECT
    UUID(),
    o.id,
    CONCAT('Kantor — ', o.name),
    'management',
    '08:30:00',
    '17:30:00',
    '09:00:00',
    30,
    FALSE,
    120,
    120,
    TRUE,
    '#2563eb',
    NOW()
FROM offices o
WHERE o.is_active = 1
  AND NOT EXISTS (
      SELECT 1 FROM shifts s
      WHERE s.office_id = o.id
        AND s.shift_type = 'management'
  );


-- =============================================================================
--  Step 4 — shift_4 : Inventaris 2 (11:00–19:00, cutoff 11:30)
-- =============================================================================

INSERT INTO shifts (
    id, office_id, name, shift_type,
    work_start, work_end, cutoff_time,
    late_tolerance_minutes, crosses_midnight,
    checkin_open_before_minutes, checkout_grace_minutes,
    is_active, color_hex, created_at
)
SELECT
    UUID(),
    o.id,
    CONCAT('Inventaris 2 — ', o.name),
    'shift_4',
    '11:00:00',
    '19:00:00',
    '11:30:00',
    30,
    FALSE,
    120,
    120,
    TRUE,
    '#d97706',
    NOW()
FROM offices o
WHERE o.is_active = 1
  AND NOT EXISTS (
      SELECT 1 FROM shifts s
      WHERE s.office_id = o.id
        AND s.shift_type = 'shift_4'
  );


-- =============================================================================
--  Step 5 — shift_2 : Produksi 2 (16:00–00:00, cutoff 16:30, crosses_midnight)
--
--  work_end = '00:00:00' = tengah malam (awal hari berikutnya).
--  crosses_midnight = TRUE karena shift berakhir di luar hari kalender yang sama.
--  checkout_grace: 120 menit → window checkout sampai 02:00 hari berikutnya.
-- =============================================================================

INSERT INTO shifts (
    id, office_id, name, shift_type,
    work_start, work_end, cutoff_time,
    late_tolerance_minutes, crosses_midnight,
    checkin_open_before_minutes, checkout_grace_minutes,
    is_active, color_hex, created_at
)
SELECT
    UUID(),
    o.id,
    CONCAT('Produksi 2 — ', o.name),
    'shift_2',
    '16:00:00',
    '00:00:00',
    '16:30:00',
    30,
    TRUE,
    120,
    120,
    TRUE,
    '#9333ea',
    NOW()
FROM offices o
WHERE o.is_active = 1
  AND NOT EXISTS (
      SELECT 1 FROM shifts s
      WHERE s.office_id = o.id
        AND s.shift_type = 'shift_2'
  );


-- =============================================================================
--  Step 6 — shift_5 : Inventaris 3 (17:00–01:00, cutoff 17:30, crosses_midnight)
--
--  checkout_grace: 120 menit → window checkout sampai 03:00 hari berikutnya.
-- =============================================================================

INSERT INTO shifts (
    id, office_id, name, shift_type,
    work_start, work_end, cutoff_time,
    late_tolerance_minutes, crosses_midnight,
    checkin_open_before_minutes, checkout_grace_minutes,
    is_active, color_hex, created_at
)
SELECT
    UUID(),
    o.id,
    CONCAT('Inventaris 3 — ', o.name),
    'shift_5',
    '17:00:00',
    '01:00:00',
    '17:30:00',
    30,
    TRUE,
    120,
    120,
    TRUE,
    '#db2777',
    NOW()
FROM offices o
WHERE o.is_active = 1
  AND NOT EXISTS (
      SELECT 1 FROM shifts s
      WHERE s.office_id = o.id
        AND s.shift_type = 'shift_5'
  );


-- =============================================================================
--  Step 7 — shift_6 : Security (23:00–08:00, cutoff 23:30, crosses_midnight)
--
--  Scheduler dipanggil 23:30 WIB (hari D).
--  window check-in : 21:00–23:30 WIB (2 jam sebelum work_start).
--  window checkout : 23:00 hari D s/d 10:00 hari D+1 (grace 120 menit).
--  shift_date selalu tanggal MULAI shift (= hari D), bukan hari selesai.
-- =============================================================================

INSERT INTO shifts (
    id, office_id, name, shift_type,
    work_start, work_end, cutoff_time,
    late_tolerance_minutes, crosses_midnight,
    checkin_open_before_minutes, checkout_grace_minutes,
    is_active, color_hex, created_at
)
SELECT
    UUID(),
    o.id,
    CONCAT('Security — ', o.name),
    'shift_6',
    '23:00:00',
    '08:00:00',
    '23:30:00',
    30,
    TRUE,
    120,
    120,
    TRUE,
    '#0f172a',
    NOW()
FROM offices o
WHERE o.is_active = 1
  AND NOT EXISTS (
      SELECT 1 FROM shifts s
      WHERE s.office_id = o.id
        AND s.shift_type = 'shift_6'
  );


-- =============================================================================
--  Step 8 — Verifikasi hasil
--  Seharusnya muncul 7 baris per kantor aktif.
-- =============================================================================

SELECT
    s.shift_type,
    s.name                                  AS shift_name,
    TIME_FORMAT(s.work_start,  '%H:%i')     AS mulai,
    TIME_FORMAT(s.work_end,    '%H:%i')     AS selesai,
    TIME_FORMAT(s.cutoff_time, '%H:%i')     AS cutoff,
    s.crosses_midnight,
    s.is_active,
    o.name                                  AS office_name
FROM shifts s
JOIN offices o ON s.office_id = o.id
ORDER BY
    o.name,
    FIELD(s.shift_type,
        'shift_3', 'shift_1', 'management',
        'shift_4', 'shift_2', 'shift_5', 'shift_6'
    );


-- =============================================================================
--  RINGKASAN PARAMETER PER SHIFT
--
--  shift_type  │ Nama         │ Mulai │ Selesai│ Cutoff│ Lewat TM │ Warna
--  ────────────┼──────────────┼───────┼────────┼───────┼──────────┼────────
--  shift_3     │ Inventaris 1 │ 06:00 │ 14:00  │ 06:30 │ FALSE    │ #0891b2
--  shift_1     │ Produksi 1   │ 07:00 │ 15:00  │ 07:30 │ FALSE    │ #16a34a
--  management  │ Kantor       │ 08:30 │ 17:30  │ 09:00 │ FALSE    │ #2563eb
--  shift_4     │ Inventaris 2 │ 11:00 │ 19:00  │ 11:30 │ FALSE    │ #d97706
--  shift_2     │ Produksi 2   │ 16:00 │ 00:00  │ 16:30 │ TRUE     │ #9333ea
--  shift_5     │ Inventaris 3 │ 17:00 │ 01:00  │ 17:30 │ TRUE     │ #db2777
--  shift_6     │ Security     │ 23:00 │ 08:00  │ 23:30 │ TRUE     │ #0f172a
-- =============================================================================
