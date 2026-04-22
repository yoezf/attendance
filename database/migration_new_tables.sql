-- ============================================================
--  MIGRATION: Tabel Baru — Sistem Internal Perusahaan VR
--  Database  : attendence (MySQL 8.0+)
--  Tanggal   : 2026-04-18  (REVISI BESAR)
--
--  ⚠ BREAKING CHANGE dari versi sebelumnya:
--    Tabel `picos` lama dipecah menjadi dua entitas terpisah:
--
--    pico_accounts  → AKUN platform per karyawan
--                     (username, data tubuh, siapa orangnya)
--    picos          → DEVICE hardware headset
--                     (nomor inventaris, serial, model, dsb.)
--
--  Kenapa dipisah?
--    • 1 device bisa dipakai bergantian oleh beberapa karyawan
--    • 1 karyawan bisa ganti device tanpa kehilangan riwayat
--    • production_performances butuh referensi akun (siapa yg kerja),
--      bukan device (alat apa yg dipakai)
--
--  Urutan eksekusi:
--    1. reset_and_restore.sql
--    2. backup_20260414.sql
--    3. migration_new_tables.sql  ← file ini
--
--  Tabel yang dibuat:
--    picos                  → Hardware headset Pico (device only)
--    pico_accounts          → Akun platform + data fisik karyawan
--    equipment_assignments  → Riwayat assignment alat ke akun/user
--    equipment              → Inventaris alat lain (tracker, kamera, dll)
--    bank_accounts          → Rekening bank & e-wallet karyawan
--    production_projects    → Master project produksi video VR
--    production_performances→ Performa produksi per video (dari CSV)
-- ============================================================

SET NAMES utf8mb4;
SET time_zone = '+07:00';
SET FOREIGN_KEY_CHECKS = 0;


-- ============================================================
--  1. PICOS  (DEVICE / HARDWARE ONLY)
--  Satu baris = satu unit headset Pico fisik milik perusahaan.
--  Tidak ada referensi ke user/akun di sini — relasi dikelola
--  via pico_accounts.current_pico_id dan equipment_assignments.
-- ============================================================

CREATE TABLE IF NOT EXISTS picos (
    id               CHAR(36)     NOT NULL DEFAULT (UUID()),

    pico_number      VARCHAR(20)  UNIQUE    COMMENT 'Nomor inventaris unik, e.g. CCP0020',
    serial_number    VARCHAR(100) UNIQUE    COMMENT 'S/N dari Pico',
    model            VARCHAR(100)           COMMENT 'e.g. Pico 4 Enterprise',
    firmware_version VARCHAR(50),
    purchase_date    DATE,
    warranty_until   DATE,

    status           ENUM('active','maintenance','retired','lost')
                     NOT NULL DEFAULT 'active',
    notes            TEXT,

    created_at       DATETIME     NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at       DATETIME     ON UPDATE CURRENT_TIMESTAMP,
    deleted_at       DATETIME,

    PRIMARY KEY (id),
    INDEX idx_pico_number   (pico_number),
    INDEX idx_pico_status   (status)

) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci
  COMMENT='Hardware headset Pico 4 milik perusahaan';


-- ============================================================
--  2. PICO_ACCOUNTS  (AKUN PLATFORM + DATA FISIK KARYAWAN)
--  Satu baris = satu akun platform yang dipakai di headset.
--  pico_username = identifier di CSV performa & di dashboard Pico.
--  user_id = karyawan pemilik/pengguna akun ini.
--  current_pico_id = device yang SEDANG dipakai akun ini.
-- ============================================================

CREATE TABLE IF NOT EXISTS pico_accounts (
    id               CHAR(36)     NOT NULL DEFAULT (UUID()),

    -- Identitas akun platform
    pico_username    VARCHAR(100) NOT NULL  COMMENT 'Username di platform Pico, e.g. Alfath',
    call_name        VARCHAR(100)           COMMENT 'Nama panggilan harian, e.g. Aulia',
    user_id          CHAR(36)              COMMENT 'FK ke users — karyawan pemilik akun',

    -- Data fisik untuk kalibrasi VR (wajib diisi karyawan)
    gender           ENUM('male','female','other')
                                           COMMENT 'Jenis kelamin untuk kalibrasi avatar',
    height_cm        DECIMAL(5,2)          COMMENT 'Tinggi badan (cm)',
    arm_length_cm    DECIMAL(5,2)          COMMENT 'Panjang lengan (cm), ujung bahu ke pergelangan',
    leg_length_cm    DECIMAL(5,2)          COMMENT 'Panjang kaki (cm), pinggul ke pergelangan kaki',

    -- Device aktif saat ini
    current_pico_id  CHAR(36)              COMMENT 'FK ke picos — device yang sedang dipakai',

    status           ENUM('active','inactive','resigned')
                     NOT NULL DEFAULT 'active',
    notes            TEXT,

    created_at       DATETIME     NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at       DATETIME     ON UPDATE CURRENT_TIMESTAMP,
    deleted_at       DATETIME,

    PRIMARY KEY (id),
    UNIQUE KEY uq_pico_username   (pico_username),
    INDEX idx_pa_user             (user_id),
    INDEX idx_pa_current_pico     (current_pico_id),
    INDEX idx_pa_status           (status),

    CONSTRAINT fk_pa_user
        FOREIGN KEY (user_id)         REFERENCES users(id)  ON DELETE SET NULL,
    CONSTRAINT fk_pa_current_pico
        FOREIGN KEY (current_pico_id) REFERENCES picos(id)  ON DELETE SET NULL

) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci
  COMMENT='Akun platform Pico per karyawan beserta data fisik VR';


-- ============================================================
--  3. EQUIPMENT
--  Inventaris semua alat produksi selain Pico:
--  tracker Rebuff Reality, DJI Action 4, kabel, charger, mount.
--  paired_pico_id  = device Pico yang biasanya berpasangan
--                    dengan alat ini (opsional).
--  held_by_user_id = siapa yang memegang alat saat ini.
-- ============================================================

CREATE TABLE IF NOT EXISTS equipment (
    id               CHAR(36)     NOT NULL DEFAULT (UUID()),
    code             VARCHAR(50)  NOT NULL  COMMENT 'Kode inventaris, e.g. TRK-00015',
    name             VARCHAR(150) NOT NULL  COMMENT 'Nama alat, e.g. Tracker Rebuff No.15',
    category         ENUM('tracker','camera','cable','charger','mount','storage','other')
                     NOT NULL DEFAULT 'other',

    brand            VARCHAR(100)           COMMENT 'e.g. Rebuff Reality, DJI',
    model            VARCHAR(100)           COMMENT 'e.g. Action 4, Vive Tracker 3.0',
    serial_number    VARCHAR(100) UNIQUE,
    purchase_date    DATE,
    warranty_until   DATE,

    -- Relasi ke device Pico (bukan ke akun)
    paired_pico_id   CHAR(36)              COMMENT 'FK ke picos — device pasangan alat ini',
    held_by_user_id  CHAR(36)              COMMENT 'FK ke users — siapa yang pegang alat ini',

    status           ENUM('available','in_use','maintenance','retired','lost')
                     NOT NULL DEFAULT 'available',
    notes            TEXT,
    meta             JSON                  COMMENT 'Data tambahan fleksibel',

    created_at       DATETIME     NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at       DATETIME     ON UPDATE CURRENT_TIMESTAMP,
    deleted_at       DATETIME,

    PRIMARY KEY (id),
    UNIQUE KEY uq_equipment_code  (code),
    INDEX idx_equip_category      (category),
    INDEX idx_equip_status        (status),
    INDEX idx_equip_paired_pico   (paired_pico_id),
    INDEX idx_equip_held_by       (held_by_user_id),

    CONSTRAINT fk_equip_pico
        FOREIGN KEY (paired_pico_id)   REFERENCES picos(id)  ON DELETE SET NULL,
    CONSTRAINT fk_equip_holder
        FOREIGN KEY (held_by_user_id)  REFERENCES users(id)  ON DELETE SET NULL

) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci
  COMMENT='Inventaris peralatan produksi VR (tracker, kamera, dsb.)';


-- ============================================================
--  4. EQUIPMENT_ASSIGNMENTS
--  Riwayat assignment alat (pico device atau equipment lain)
--  ke akun/karyawan. Digunakan untuk audit siapa pakai apa kapan.
--  assigned_type menentukan apakah ini assignment Pico atau equipment.
-- ============================================================

CREATE TABLE IF NOT EXISTS equipment_assignments (
    id               CHAR(36)     NOT NULL DEFAULT (UUID()),

    -- Yang menerima alat: bisa ke pico_account atau langsung ke user
    pico_account_id  CHAR(36)              COMMENT 'FK ke pico_accounts — akun penerima',
    user_id          CHAR(36)              COMMENT 'FK ke users — karyawan penerima langsung',

    -- Alat yang diassign: salah satu diisi
    pico_id          CHAR(36)              COMMENT 'FK ke picos — jika assign headset',
    equipment_id     CHAR(36)              COMMENT 'FK ke equipment — jika assign alat lain',

    assigned_at      DATETIME     NOT NULL DEFAULT CURRENT_TIMESTAMP,
    returned_at      DATETIME               COMMENT 'NULL = masih di tangan',
    assigned_by      CHAR(36)              COMMENT 'FK ke users — admin yang assign',

    notes            TEXT,
    created_at       DATETIME     NOT NULL DEFAULT CURRENT_TIMESTAMP,

    PRIMARY KEY (id),
    INDEX idx_ea_pico_account (pico_account_id),
    INDEX idx_ea_user         (user_id),
    INDEX idx_ea_pico         (pico_id),
    INDEX idx_ea_equipment    (equipment_id),
    INDEX idx_ea_active       (returned_at),

    CONSTRAINT fk_ea_pico_account
        FOREIGN KEY (pico_account_id) REFERENCES pico_accounts(id) ON DELETE SET NULL,
    CONSTRAINT fk_ea_user
        FOREIGN KEY (user_id)         REFERENCES users(id)          ON DELETE SET NULL,
    CONSTRAINT fk_ea_pico
        FOREIGN KEY (pico_id)         REFERENCES picos(id)          ON DELETE SET NULL,
    CONSTRAINT fk_ea_equipment
        FOREIGN KEY (equipment_id)    REFERENCES equipment(id)      ON DELETE SET NULL,
    CONSTRAINT fk_ea_assigner
        FOREIGN KEY (assigned_by)     REFERENCES users(id)          ON DELETE SET NULL

) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci
  COMMENT='Riwayat assignment alat ke akun/karyawan';


-- ============================================================
--  5. BANK_ACCOUNTS
--  Rekening bank & e-wallet karyawan.
-- ============================================================

CREATE TABLE IF NOT EXISTS bank_accounts (
    id             CHAR(36)     NOT NULL DEFAULT (UUID()),
    user_id        CHAR(36)     NOT NULL,

    account_type   ENUM('bank','gopay','ovo','dana','shopepay','bsi_mobile','other_ewallet')
                   NOT NULL DEFAULT 'bank',

    bank_name      VARCHAR(100)          COMMENT 'e.g. BCA, BRI, Mandiri, BNI, BSI',
    bank_branch    VARCHAR(100),
    account_number VARCHAR(50)  NOT NULL  COMMENT 'Nomor rekening / nomor HP e-wallet',
    account_name   VARCHAR(150) NOT NULL  COMMENT 'Nama di rekening — harus sesuai KTP',

    is_primary     BOOLEAN      NOT NULL DEFAULT FALSE,
    is_verified    BOOLEAN      NOT NULL DEFAULT FALSE,
    verified_by    CHAR(36)              COMMENT 'FK ke users — admin yang verifikasi',
    verified_at    DATETIME,

    notes          TEXT,
    created_at     DATETIME     NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at     DATETIME     ON UPDATE CURRENT_TIMESTAMP,
    deleted_at     DATETIME,

    PRIMARY KEY (id),
    INDEX idx_bank_user    (user_id),
    INDEX idx_bank_primary (user_id, is_primary),

    CONSTRAINT fk_bank_user
        FOREIGN KEY (user_id)     REFERENCES users(id)  ON DELETE CASCADE,
    CONSTRAINT fk_bank_verifier
        FOREIGN KEY (verified_by) REFERENCES users(id)  ON DELETE SET NULL

) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci
  COMMENT='Rekening bank dan e-wallet karyawan';


-- ============================================================
--  6. PRODUCTION_PROJECTS
--  Master data project produksi video VR.
-- ============================================================

CREATE TABLE IF NOT EXISTS production_projects (
    id            CHAR(36)     NOT NULL DEFAULT (UUID()),
    project_code  VARCHAR(100) NOT NULL,
    project_name  VARCHAR(200),
    client_name   VARCHAR(150),
    team          VARCHAR(100),
    platform_id   VARCHAR(50),

    start_date    DATE,
    end_date      DATE,
    status        ENUM('active','completed','on_hold','cancelled')
                  NOT NULL DEFAULT 'active',

    target_videos INT UNSIGNED,
    description   TEXT,
    meta          JSON,

    created_at    DATETIME     NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at    DATETIME     ON UPDATE CURRENT_TIMESTAMP,

    PRIMARY KEY (id),
    UNIQUE KEY uq_project_code (project_code),
    INDEX idx_project_status   (status)

) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci
  COMMENT='Master project produksi video VR';


-- ============================================================
--  7. PRODUCTION_PERFORMANCES
--  Data performa per video — dari CSV collect_performance.
--
--  PERUBAHAN dari versi lama:
--    pico_id (device) → diganti pico_account_id (akun)
--    Karena yang produksi video adalah AKUN / ORANG,
--    bukan device. Device bisa berganti, akun tetap.
--
--  UNIQUE (project_code, data_name) cegah duplikat re-upload.
-- ============================================================

CREATE TABLE IF NOT EXISTS production_performances (
    id                        CHAR(36)     NOT NULL DEFAULT (UUID()),

    -- Sumber data dari CSV
    project_code              VARCHAR(100) NOT NULL,
    pico_username             VARCHAR(100) NOT NULL  COMMENT 'Denormalized dari pico_accounts',
    pico_account_id           CHAR(36)              COMMENT 'FK ke pico_accounts',
    user_id                   CHAR(36)              COMMENT 'FK ke users (shortcut via pico_account)',

    -- Data produksi
    data_name                 VARCHAR(200) NOT NULL,
    team                      VARCHAR(100),
    task_name                 VARCHAR(200),
    platform_task_id          INT UNSIGNED,

    start_produce_time        DATETIME,
    inspect_time              DATETIME,
    fps                       DECIMAL(6,2),
    video_duration            DECIMAL(10,2),

    -- Hasil inspeksi
    inspect_result            ENUM('INSPECT_PASSED','INSPECT_FAILED',
                                   'INSPECT_WAITING','INSPECT_SKIPPED'),
    inspect_error_type_en     VARCHAR(200),
    inspect_error_type_cn     VARCHAR(200),
    inspect_issue_description TEXT,

    -- Metadata import
    import_batch              VARCHAR(200),
    imported_at               DATETIME     NOT NULL DEFAULT CURRENT_TIMESTAMP,
    created_at                DATETIME     NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at                DATETIME     ON UPDATE CURRENT_TIMESTAMP,

    PRIMARY KEY (id),
    UNIQUE KEY uq_perf_data        (project_code, data_name),
    INDEX idx_perf_project         (project_code),
    INDEX idx_perf_pico_uname      (pico_username),
    INDEX idx_perf_pico_account    (pico_account_id),
    INDEX idx_perf_user            (user_id),
    INDEX idx_perf_result          (inspect_result),
    INDEX idx_perf_date            (start_produce_time),
    INDEX idx_perf_task            (platform_task_id),

    CONSTRAINT fk_perf_project
        FOREIGN KEY (project_code)    REFERENCES production_projects(project_code)
                                      ON UPDATE CASCADE,
    CONSTRAINT fk_perf_pico_account
        FOREIGN KEY (pico_account_id) REFERENCES pico_accounts(id) ON DELETE SET NULL,
    CONSTRAINT fk_perf_user
        FOREIGN KEY (user_id)         REFERENCES users(id)         ON DELETE SET NULL

) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci
  COMMENT='Performa produksi video per karyawan — dari CSV';


SET FOREIGN_KEY_CHECKS = 1;


-- ============================================================
--  SEED: Data Device Pico (hardware unik — duplikat dilebur)
--  Catatan: CCP0020/0024/0029/0094 sebelumnya duplikat karena
--  2 orang sharing 1 device. Di sini masing-masing jadi 1 baris.
-- ============================================================

INSERT IGNORE INTO picos (id, pico_number) VALUES
    (UUID(), 'CCP0001'),
    (UUID(), 'CCP0002'),
    (UUID(), 'CCP0003'),
    (UUID(), 'CCP0005'),
    (UUID(), 'CCP0006'),
    (UUID(), 'CCP0007'),
    (UUID(), 'CCP0010'),
    (UUID(), 'CCP0011'),
    (UUID(), 'CCP0012'),
    (UUID(), 'CCP0016'),
    (UUID(), 'CCP0017'),
    (UUID(), 'CCP0020'),  -- Shared: Fauzi & Rangga
    (UUID(), 'CCP0021'),
    (UUID(), 'CCP0022'),
    (UUID(), 'CCP0023'),
    (UUID(), 'CCP0024'),  -- Shared: Annis & Tanti
    (UUID(), 'CCP0025'),
    (UUID(), 'CCP0026'),
    (UUID(), 'CCP0028'),
    (UUID(), 'CCP0029'),  -- Shared: Fahru & Fathur
    (UUID(), 'CCP0030'),
    (UUID(), 'CCP0031'),
    (UUID(), 'CCP0032'),
    (UUID(), 'CCP0033'),
    (UUID(), 'CCP0034'),
    (UUID(), 'CCP0035'),
    (UUID(), 'CCP0036'),
    (UUID(), 'CCP0037'),
    (UUID(), 'CCP0038'),
    (UUID(), 'CCP0040'),
    (UUID(), 'CCP0041'),
    (UUID(), 'CCP0042'),
    (UUID(), 'CCP0043'),
    (UUID(), 'CCP0046'),
    (UUID(), 'CCP0048'),
    (UUID(), 'CCP0049'),
    (UUID(), 'CCP0050'),
    (UUID(), 'CCP0051'),
    (UUID(), 'CCP0052'),
    (UUID(), 'CCP0053'),
    (UUID(), 'CCP0054'),
    (UUID(), 'CCP0055'),
    (UUID(), 'CCP0057'),
    (UUID(), 'CCP0058'),
    (UUID(), 'CCP0059'),
    (UUID(), 'CCP0060'),
    (UUID(), 'CCP0061'),
    (UUID(), 'CCP0062'),
    (UUID(), 'CCP0063'),
    (UUID(), 'CCP0064'),
    (UUID(), 'CCP0065'),
    (UUID(), 'CCP0066'),
    (UUID(), 'CCP0067'),
    (UUID(), 'CCP0068'),
    (UUID(), 'CCP0069'),
    (UUID(), 'CCP0070');


-- ============================================================
--  SEED: Akun Pico per karyawan (semua 62 akun, tanpa duplikat)
--  current_pico_id diset ke device yang sesuai pico_number.
--  Untuk akun yang sharing device (Fauzi/Rangga, dll),
--  current_pico_id tetap bisa sama-sama menunjuk ke device itu.
--  Riwayat siapa pakai kapan ada di equipment_assignments.
-- ============================================================

INSERT IGNORE INTO pico_accounts (id, pico_username, call_name, current_pico_id)
SELECT UUID(), src.uname, src.cname,
       (SELECT id FROM picos WHERE pico_number = src.pnum LIMIT 1)
FROM (
    SELECT 'Fauzi'            uname, 'Fauzi'     cname, 'CCP0020' pnum UNION ALL
    SELECT 'A.Feng',               'Apung',       NULL                  UNION ALL
    SELECT 'Alhadid.Azier',        'Hadid',       NULL                  UNION ALL
    SELECT 'Azka',                 'Azka',        'CCP0048'             UNION ALL
    SELECT 'Imas',                 'Imas',        'CCP0032'             UNION ALL
    SELECT 'Desti.luo',            'Desti',       'CCP0036'             UNION ALL
    SELECT 'Fahru',                'Fahru',       'CCP0029'             UNION ALL
    SELECT 'Richard.Bednarski',    'Richard',     'CCP0001'             UNION ALL
    SELECT 'Tazkia.',              'Tazkia',      'CCP0033'             UNION ALL
    SELECT 'M.Luthfi',             'Luthfi',      'CCP0012'             UNION ALL
    SELECT 'Julyana',              'July',        'CCP0017'             UNION ALL
    SELECT 'Rizki',                'Rizki',       NULL                  UNION ALL
    SELECT 'Raneu',                'Raneu',       'CCP0030'             UNION ALL
    SELECT 'Dianissa',             'Dianissa',    'CCP0002'             UNION ALL
    SELECT 'Wa.Fia',               'Fia',         'CCP0011'             UNION ALL
    SELECT 'Rico',                 'Rico',        'CCP0031'             UNION ALL
    SELECT 'Rafi',                 'Rafi',        'CCP0010'             UNION ALL
    SELECT 'Fajri',                'Fajri',       'CCP0034'             UNION ALL
    SELECT 'Zulfikar',             'Zulfikar',    'CCP0038'             UNION ALL
    SELECT 'Tata',                 'Tata',        'CCP0035'             UNION ALL
    SELECT 'Faisal',               'Faisal',      'CCP0021'             UNION ALL
    SELECT 'Annis',                'Annis',       'CCP0024'             UNION ALL
    SELECT 'Fathur',               'Fathur',      'CCP0029'             UNION ALL  -- shared CCP0029
    SELECT 'Melly',                'Melly',       'CCP0003'             UNION ALL
    SELECT 'Denis',                'Denis',       'CCP0026'             UNION ALL
    SELECT 'Intan',                'Intan',       'CCP0007'             UNION ALL
    SELECT 'Flkri',                'Zulfikri',    'CCP0050'             UNION ALL
    SELECT 'Alfian',               'Alfian',      'CCP0043'             UNION ALL
    SELECT 'Retno',                'Retno',       'CCP0046'             UNION ALL
    SELECT 'Lutfi',                'Lutfi',       'CCP0040'             UNION ALL
    SELECT 'Ridwan',               'Ridwan',      'CCP0041'             UNION ALL
    SELECT 'Aziz',                 'Aziz',        'CCP0006'             UNION ALL
    SELECT 'Untung',               'Untung',      'CCP0028'             UNION ALL
    SELECT 'Putri',                'Putri',       'CCP0042'             UNION ALL
    SELECT 'Nisa',                 'Ica',         'CCP0049'             UNION ALL
    SELECT 'Rhauda',               'Rhauda',      'CCP0016'             UNION ALL
    SELECT 'Maharani',             'Rani',        'CCP0025'             UNION ALL
    SELECT 'Revo',                 'Revo',        'CCP0005'             UNION ALL
    SELECT 'Alfath',               'Aulia',       'CCP0070'             UNION ALL
    SELECT 'Andi',                 'Andi',        'CCP0066'             UNION ALL
    SELECT 'Doni',                 'Doni',        'CCP0063'             UNION ALL
    SELECT 'Iwan',                 'Iwan',        'CCP0054'             UNION ALL
    SELECT 'Farrel',               'Farrel',      'CCP0055'             UNION ALL
    SELECT 'Yunita',               'Nita',        'CCP0065'             UNION ALL
    SELECT 'Hudrai',               'Hudrai',      'CCP0061'             UNION ALL
    SELECT 'Andhika',              'Andhika',     'CCP0068'             UNION ALL
    SELECT 'Putri.Nurhaliza',      'Aliza',       'CCP0051'             UNION ALL
    SELECT 'Edwin',                'Edwin',       'CCP0022'             UNION ALL
    SELECT 'Surya',                'Surya',       'CCP0053'             UNION ALL
    SELECT 'Reja',                 'Reja',        'CCP0062'             UNION ALL
    SELECT 'Anwar',                'Acil',        'CCP0064'             UNION ALL
    SELECT 'Galih',                'Galih',       'CCP0058'             UNION ALL
    SELECT 'Axel',                 'Axel',        'CCP0057'             UNION ALL
    SELECT 'Vicky',                'Vicky',       'CCP0069'             UNION ALL
    SELECT 'Rangga',               'Rangga',      'CCP0020'             UNION ALL  -- shared CCP0020
    SELECT 'Ricky',                'Ricky',       'CCP0060'             UNION ALL
    SELECT 'Candra',               'Candra',      'CCP0052'             UNION ALL
    SELECT 'Amdah',                'Amdah',       'CCP0059'             UNION ALL
    SELECT 'Tanti',                'Tanti',       'CCP0024'             UNION ALL  -- shared CCP0024
    SELECT 'FIrman',               'Firman',      'CCP0037'             UNION ALL
    SELECT 'Deva.Octaviana',       'Deva',        'CCP0023'             UNION ALL
    SELECT 'Faris.Hafizhan',       'Faris',       NULL                  -- belum dapat device
) src;


-- ============================================================
--  LINK: user_id di pico_accounts via email karyawan
-- ============================================================

UPDATE pico_accounts pa
JOIN (
    SELECT email, pico_username FROM (VALUES
        ROW('fauzi9mm@gmail.com',           'Fauzi'),
        ROW('rikainsan002@gmail.com',        'A.Feng'),
        ROW('alhadidazier@gmail.com',        'Alhadid.Azier'),
        ROW('kreasikitaanakbangsa@gmail.com','Azka'),
        ROW('imazprayoga@gmail.com',         'Imas'),
        ROW('destinisa743@gmail.com',        'Desti.luo'),
        ROW('fahruu.ar.razi@gmail.com',      'Fahru'),
        ROW('rbednarski8@gmail.com',         'Richard.Bednarski'),
        ROW('tzblqss@gmail.com',             'Tazkia.'),
        ROW('ardiansyahdimas900@gmail.com',  'M.Luthfi'),
        ROW('julyanafayumihidayat@gmail.com','Julyana'),
        ROW('rm.muharram17@gmail.com',       'Rizki'),
        ROW('raneuaprianti01@gmail.com',     'Raneu'),
        ROW('bilanissa.313@gmail.com',       'Dianissa'),
        ROW('fiawin228@gmail.com',           'Wa.Fia'),
        ROW('ricokurniawan3107@gmail.com',   'Rico'),
        ROW('rafy.raditya1@gmail.com',       'Rafi'),
        ROW('fajriy978@gmail.com',           'Fajri'),
        ROW('zulfikaraliansyah40@gmail.com', 'Zulfikar'),
        ROW('ziaziaf777@gmail.com',          'Tata'),
        ROW('ahmadsalz12345@gmail.com',      'Faisal'),
        ROW('annis3840@gmail.com',           'Annis'),
        ROW('baimrahman79@gmail.com',        'Fathur'),
        ROW('mellyanayua@gmail.com',         'Melly'),
        ROW('denisyudistira81@gmail.com',    'Denis'),
        ROW('nurulintan618@gmail.com',       'Intan'),
        ROW('dzulfikrihdayattuloh@gmail.com','Flkri'),
        ROW('alpiajripai14@gmail.com',       'Alfian'),
        ROW('retnowud@gmail.com',            'Retno'),
        ROW('lutfiaf22@gmail.com',           'Lutfi'),
        ROW('rm17050304@gmail.com',          'Ridwan'),
        ROW('aziez1820@gmail.com',           'Aziz'),
        ROW('untungkurniawan246@gmail.com',  'Untung'),
        ROW('putrinurhaliza224@gmail.com',   'Putri'),
        ROW('anisatriana124@gmail.com',      'Nisa'),
        ROW('aanjanighinarauda@gmail.com',   'Rhauda'),
        ROW('maharani13ok@gmail.com',        'Maharani'),
        ROW('revojezap275@gmail.com',        'Revo'),
        ROW('aulialfath1701@gmail.com',      'Alfath'),
        ROW('andifaris0071@gmail.com',       'Andi'),
        ROW('setiawandoni200400@gmail.com',  'Doni'),
        ROW('weeanweean10@gmail.com',        'Iwan'),
        ROW('farrelwijanuartan01@gmail.com', 'Farrel'),
        ROW('nithasanam2903@gmail.com',      'Yunita'),
        ROW('hudrai1102@gmail.com',          'Hudrai'),
        ROW('andikapratama030302@gmail.com', 'Andhika'),
        ROW('putrimaurilla@gmail.com',       'Putri.Nurhaliza'),
        ROW('fathulzalil@gmail.com',         'Edwin'),
        ROW('surya.adelesmana17@gmail.com',  'Surya'),
        ROW('rejasutansah010305@gmail.com',  'Reja'),
        ROW('anwarnasrullahhoer@gmail.com',  'Anwar'),
        ROW('galihwijayakusuma4@gmail.com',  'Galih'),
        ROW('axeladitya0113@gmail.com',      'Axel'),
        ROW('vickyfajarramadhany@gmail.com', 'Vicky'),
        ROW('miranggajakti@gmail.com',       'Rangga'),
        ROW('rickysaputra221290@gmail.com',  'Ricky'),
        ROW('mandram690@gmail.com',          'Candra'),
        ROW('amdahdah2@gmail.com',           'Amdah'),
        ROW('tantiamelia3011@gmail.com',     'Tanti'),
        ROW('firmanfahrizitamajid@gmail.com','FIrman'),
        ROW('devaoctaviana02@gmail.com',     'Deva.Octaviana'),
        ROW('f.hafizhan.r@gmail.com',        'Faris.Hafizhan')
    ) AS t(email, pico_username)
) AS m ON m.pico_username = pa.pico_username
JOIN users u ON u.email = m.email AND u.deleted_at IS NULL
SET pa.user_id = u.id;


-- ============================================================
--  SEED: Tracker dari Excel → tabel equipment
--  paired_pico_id mengacu ke device (picos) via pico_number
--  yang dimiliki akun terkait.
-- ============================================================

INSERT IGNORE INTO equipment (id, code, name, category, brand, paired_pico_id)
SELECT UUID(),
    CONCAT('TRK-', LPAD(TRIM(REPLACE(src.trk, 'Traker No. ', '')), 5, '0')),
    CONCAT('Tracker Rebuff No.', TRIM(REPLACE(src.trk, 'Traker No. ', ''))),
    'tracker', 'Rebuff Reality',
    p.id
FROM (
    SELECT 'Traker No. 00015' trk, 'Desti.luo'          pu UNION ALL
    SELECT 'Traker No. 00095',     'Richard.Bednarski'      UNION ALL
    SELECT 'Traker No. 00007',     'Tazkia.'                UNION ALL
    SELECT 'Traker No. 00008',     'M.Luthfi'               UNION ALL
    SELECT 'Traker No. 00006',     'Rizki'                  UNION ALL
    SELECT 'Traker No. 00096',     'Raneu'                  UNION ALL
    SELECT 'Traker No. 00064',     'Dianissa'               UNION ALL
    SELECT 'Traker No. 00003',     'Wa.Fia'                 UNION ALL
    SELECT 'Traker No. 00012',     'Rafi'                   UNION ALL
    SELECT 'Traker No. 00071',     'Fajri'                  UNION ALL
    SELECT 'Traker No. 00072',     'Zulfikar'               UNION ALL
    SELECT 'Traker No. 00033',     'Tata'                   UNION ALL
    SELECT 'Traker No. 00039',     'Faisal'                 UNION ALL
    SELECT 'Traker No. 00009',     'Annis'                  UNION ALL
    SELECT 'Traker No. 00066',     'Fahru'                  UNION ALL
    SELECT 'Traker No. 00092',     'Melly'                  UNION ALL
    SELECT 'Traker No. 00067',     'Denis'                  UNION ALL
    SELECT 'Traker No. 00073',     'Intan'                  UNION ALL
    SELECT 'Traker No. 00040',     'Flkri'                  UNION ALL
    SELECT 'Traker No. 00016',     'Alfian'                 UNION ALL
    SELECT 'Traker No. 00001',     'Retno'                  UNION ALL
    SELECT 'Traker No. 00094',     'Lutfi'                  UNION ALL
    SELECT 'Traker No. 00065',     'Ridwan'                 UNION ALL
    SELECT 'Traker No. 00010',     'Untung'                 UNION ALL
    SELECT 'Traker No. 00037',     'Putri'                  UNION ALL
    SELECT 'Traker No. 00038',     'Nisa'                   UNION ALL
    SELECT 'Traker No. 00018',     'Rhauda'                 UNION ALL
    SELECT 'Traker No. 00017',     'Maharani'               UNION ALL
    SELECT 'Traker No. 00019',     'Alfath'                 UNION ALL
    SELECT 'Traker No. 00042',     'Andi'                   UNION ALL
    SELECT 'Traker No. 00048',     'Doni'                   UNION ALL
    SELECT 'Traker No. 00044',     'Iwan'                   UNION ALL
    SELECT 'Traker No. 00043',     'Farrel'                 UNION ALL
    SELECT 'Traker No. 00045',     'Yunita'                 UNION ALL
    SELECT 'Traker No. 00049',     'Hudrai'                 UNION ALL
    SELECT 'Traker No. 00027',     'Andhika'                UNION ALL
    SELECT 'Traker No. 00036',     'Edwin'                  UNION ALL
    SELECT 'Traker No. 00026',     'Surya'                  UNION ALL
    SELECT 'Traker No. 00034',     'Reja'                   UNION ALL
    SELECT 'Traker No. 00094',     'Anwar'                  UNION ALL  -- note: duplikat TRK-00094
    SELECT 'Traker No. 00069',     'Galih'                  UNION ALL
    SELECT 'Traker No. 00023',     'Axel'                   UNION ALL
    SELECT 'Traker No. 00020',     'Vicky'                  UNION ALL
    SELECT 'Traker No. 00013',     'Rangga'                 UNION ALL
    SELECT 'Traker No. 00030',     'Ricky'                  UNION ALL
    SELECT 'Traker No. 00029',     'Candra'                 UNION ALL
    SELECT 'Traker No. 00091',     'Amdah'                  UNION ALL
    SELECT 'Traker No. 00070',     'Tanti'                  UNION ALL
    SELECT 'Traker No. 00009',     'FIrman'                 UNION ALL  -- duplikat TRK-00009
    SELECT 'Traker No. 00095',     'Deva.Octaviana'         UNION ALL  -- duplikat TRK-00095
    SELECT 'Traker No. 00011',     'Faris.Hafizhan'
) src
JOIN pico_accounts pa ON pa.pico_username = src.pu
LEFT JOIN picos p ON p.id = pa.current_pico_id;


-- ============================================================
--  Verifikasi akhir
-- ============================================================

SELECT 'picos'                    AS tabel, COUNT(*) AS baris FROM picos
UNION ALL SELECT 'pico_accounts',               COUNT(*) FROM pico_accounts
UNION ALL SELECT 'equipment',                   COUNT(*) FROM equipment
UNION ALL SELECT 'equipment_assignments',        COUNT(*) FROM equipment_assignments
UNION ALL SELECT 'bank_accounts',               COUNT(*) FROM bank_accounts
UNION ALL SELECT 'production_projects',         COUNT(*) FROM production_projects
UNION ALL SELECT 'production_performances',     COUNT(*) FROM production_performances;
