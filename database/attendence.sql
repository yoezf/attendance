-- ============================================================
--  ATTENDANCE APP — MySQL 8.0+ Schema
--  Converted from PostgreSQL
--
--  Perubahan utama vs versi PostgreSQL:
--    • UUID         → CHAR(36)  (disimpan sebagai string UUID standar)
--    • TIMESTAMPTZ  → DATETIME  (simpan semua waktu dalam WIB di aplikasi)
--    • JSONB        → JSON
--    • INET         → VARCHAR(45)
--    • INTEGER[]    → JSON      (tidak ada native array di MySQL)
--    • BIGSERIAL    → BIGINT AUTO_INCREMENT
--    • CREATE TYPE ENUM  → kolom ENUM langsung di definisi tabel
--    • Partial index (WHERE ...) → index biasa (MySQL tidak support)
--    • gen_random_uuid() → UUID() bawaan MySQL 8
--    • BOOLEAN      → TINYINT(1) / BOOLEAN (alias di MySQL)
-- ============================================================

SET NAMES utf8mb4;
SET time_zone = '+07:00';    -- WIB

-- ============================================================
--  1. OFFICES
-- ============================================================

CREATE TABLE offices (
    id                      CHAR(36)        NOT NULL DEFAULT (UUID()),
    name                    VARCHAR(100)    NOT NULL,
    address                 TEXT,
    latitude                DECIMAL(10,7)   NOT NULL,
    longitude               DECIMAL(10,7)   NOT NULL,
    radius_meters           INT             NOT NULL DEFAULT 150,
    timezone                VARCHAR(50)     NOT NULL DEFAULT 'Asia/Jakarta',
    work_start              TIME            NOT NULL DEFAULT '08:00:00',
    work_end                TIME            NOT NULL DEFAULT '17:00:00',
    late_tolerance_minutes  INT             NOT NULL DEFAULT 15,
    is_active               BOOLEAN         NOT NULL DEFAULT TRUE,
    meta                    JSON,
    created_at              DATETIME        NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at              DATETIME        ON UPDATE CURRENT_TIMESTAMP,

    PRIMARY KEY (id),
    INDEX idx_offices_active (is_active)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;


-- ============================================================
--  2. USERS
-- ============================================================

CREATE TABLE users (
    id                   CHAR(36)        NOT NULL DEFAULT (UUID()),
    full_name            VARCHAR(150)    NOT NULL,
    email                VARCHAR(200)    NOT NULL,
    password_hash        VARCHAR(255)    NOT NULL,
    role                 ENUM('employee','manager','executive') NOT NULL DEFAULT 'employee',
    employee_code        VARCHAR(50),
    department           VARCHAR(100),
    phone                VARCHAR(20),
    avatar_url           TEXT,
    is_active            BOOLEAN         NOT NULL DEFAULT TRUE,
    last_login_at        DATETIME,
    password_changed_at  DATETIME,
    meta                 JSON,
    deleted_at           DATETIME,
    created_at           DATETIME        NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at           DATETIME        ON UPDATE CURRENT_TIMESTAMP,

    PRIMARY KEY (id),
    CONSTRAINT users_email_unique UNIQUE (email),
    INDEX idx_users_active  (is_active),
    INDEX idx_users_role    (role),
    INDEX idx_users_deleted (deleted_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;


-- ============================================================
--  3. USER_OFFICES  (many-to-many)
-- ============================================================

CREATE TABLE user_offices (
    user_id      CHAR(36)    NOT NULL,
    office_id    CHAR(36)    NOT NULL,
    is_primary   BOOLEAN     NOT NULL DEFAULT TRUE,
    assigned_at  DATETIME    NOT NULL DEFAULT CURRENT_TIMESTAMP,
    assigned_by  CHAR(36),

    PRIMARY KEY (user_id, office_id),
    CONSTRAINT fk_uo_user   FOREIGN KEY (user_id)     REFERENCES users(id)   ON DELETE CASCADE,
    CONSTRAINT fk_uo_office FOREIGN KEY (office_id)   REFERENCES offices(id) ON DELETE CASCADE,
    CONSTRAINT fk_uo_assigner FOREIGN KEY (assigned_by) REFERENCES users(id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;


-- ============================================================
--  4. WORK_SCHEDULES
--  work_days & day_off_day disimpan sebagai JSON array
--  Contoh: [1,2,3,4,5,6] = Senin-Sabtu, [0] = libur Minggu
-- ============================================================

CREATE TABLE work_schedules (
    id              CHAR(36)    NOT NULL DEFAULT (UUID()),
    user_id         CHAR(36)    NOT NULL,
    office_id       CHAR(36)    NOT NULL,
    work_days       JSON        NOT NULL,   -- misal: [1,2,3,4,5,6]
    day_off_day     JSON        NOT NULL,   -- misal: [0]
    effective_from  DATE        NOT NULL,
    effective_until DATE,                   -- NULL = jadwal masih berlaku
    note            TEXT,
    created_by      CHAR(36),
    created_at      DATETIME    NOT NULL DEFAULT CURRENT_TIMESTAMP,

    PRIMARY KEY (id),
    CONSTRAINT fk_ws_user     FOREIGN KEY (user_id)   REFERENCES users(id)   ON DELETE CASCADE,
    CONSTRAINT fk_ws_office   FOREIGN KEY (office_id) REFERENCES offices(id) ON DELETE CASCADE,
    CONSTRAINT fk_ws_creator  FOREIGN KEY (created_by) REFERENCES users(id),
    INDEX idx_schedule_user_active (user_id, effective_until)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;


-- ============================================================
--  5. COMPANY_DAY_OFFS
-- ============================================================

CREATE TABLE company_day_offs (
    id           CHAR(36)        NOT NULL DEFAULT (UUID()),
    office_id    CHAR(36),                  -- NULL = semua kantor
    date         DATE            NOT NULL,
    name         VARCHAR(150)    NOT NULL,
    applies_to   VARCHAR(20)     NOT NULL DEFAULT 'all',
    declared_by  CHAR(36)        NOT NULL,
    note         TEXT,
    created_at   DATETIME        NOT NULL DEFAULT CURRENT_TIMESTAMP,

    PRIMARY KEY (id),
    CONSTRAINT ck_company_day_off_applies_to CHECK (applies_to IN ('all', 'office')),
    CONSTRAINT fk_cdo_office   FOREIGN KEY (office_id)   REFERENCES offices(id),
    CONSTRAINT fk_cdo_declarer FOREIGN KEY (declared_by) REFERENCES users(id),
    INDEX idx_company_dayoff_date (date)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;


-- ============================================================
--  6. LEAVE_REQUESTS
-- ============================================================

CREATE TABLE leave_requests (
    id             CHAR(36)    NOT NULL DEFAULT (UUID()),
    user_id        CHAR(36)    NOT NULL,
    reviewed_by    CHAR(36),
    leave_type     ENUM('day_off','extra_off','sick') NOT NULL,
    start_date     DATE        NOT NULL,
    end_date       DATE        NOT NULL,
    total_days     INT         NOT NULL,
    reason         TEXT,
    attachment_url TEXT,
    status         ENUM('pending','approved','rejected','cancelled') NOT NULL DEFAULT 'pending',
    manager_note   TEXT,
    reviewed_at    DATETIME,
    created_at     DATETIME    NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at     DATETIME    ON UPDATE CURRENT_TIMESTAMP,

    PRIMARY KEY (id),
    CONSTRAINT ck_leave_total_days_positive CHECK (total_days > 0),
    CONSTRAINT leave_dates_valid            CHECK (end_date >= start_date),
    CONSTRAINT fk_lr_user     FOREIGN KEY (user_id)     REFERENCES users(id) ON DELETE CASCADE,
    CONSTRAINT fk_lr_reviewer FOREIGN KEY (reviewed_by) REFERENCES users(id),
    INDEX idx_leave_user   (user_id, created_at),
    INDEX idx_leave_status (status),
    INDEX idx_leave_dates  (start_date, end_date)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;


-- ============================================================
--  7. ATTENDANCE_LOGS
-- ============================================================

CREATE TABLE attendance_logs (
    id                   CHAR(36)        NOT NULL DEFAULT (UUID()),
    user_id              CHAR(36)        NOT NULL,
    office_id            CHAR(36)        NOT NULL,
    work_date            DATE            NOT NULL,
    check_in_at          DATETIME,
    check_out_at         DATETIME,
    check_in_lat         DECIMAL(10,7),
    check_in_lng         DECIMAL(10,7),
    check_out_lat        DECIMAL(10,7),
    check_out_lng        DECIMAL(10,7),
    gps_accuracy_meters  DECIMAL(8,2),
    distance_meters      DECIMAL(8,2),
    status               ENUM('present','late','absent','day_off','extra_off','sick','remote') NOT NULL,
    late_minutes         INT             DEFAULT 0,
    working_minutes      INT,
    leave_request_id     CHAR(36),
    company_day_off_id   CHAR(36),
    is_flagged           BOOLEAN         NOT NULL DEFAULT FALSE,
    flag_reason          VARCHAR(200),
    source               VARCHAR(20)     NOT NULL DEFAULT 'gps',
    meta                 JSON,
    created_at           DATETIME        NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at           DATETIME        ON UPDATE CURRENT_TIMESTAMP,

    PRIMARY KEY (id),
    CONSTRAINT attendance_unique_per_day UNIQUE (user_id, work_date, office_id),
    CONSTRAINT fk_al_user        FOREIGN KEY (user_id)           REFERENCES users(id),
    CONSTRAINT fk_al_office      FOREIGN KEY (office_id)         REFERENCES offices(id),
    CONSTRAINT fk_al_leave       FOREIGN KEY (leave_request_id)  REFERENCES leave_requests(id),
    CONSTRAINT fk_al_dayoff      FOREIGN KEY (company_day_off_id) REFERENCES company_day_offs(id),
    INDEX idx_attendance_user_date   (user_id,   work_date),
    INDEX idx_attendance_office_date (office_id, work_date),
    INDEX idx_attendance_work_date   (work_date),
    INDEX idx_attendance_status      (status),
    INDEX idx_attendance_flagged     (is_flagged)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;


-- ============================================================
--  8. ATTENDANCE_CORRECTIONS
-- ============================================================

CREATE TABLE attendance_corrections (
    id               CHAR(36)    NOT NULL DEFAULT (UUID()),
    attendance_id    CHAR(36)    NOT NULL,
    corrected_by     CHAR(36)    NOT NULL,
    old_check_in_at  DATETIME,
    old_check_out_at DATETIME,
    old_status       ENUM('present','late','absent','day_off','extra_off','sick','remote'),
    new_check_in_at  DATETIME,
    new_check_out_at DATETIME,
    new_status       ENUM('present','late','absent','day_off','extra_off','sick','remote'),
    reason           TEXT        NOT NULL,
    created_at       DATETIME    NOT NULL DEFAULT CURRENT_TIMESTAMP,

    PRIMARY KEY (id),
    CONSTRAINT fk_ac_attendance FOREIGN KEY (attendance_id) REFERENCES attendance_logs(id),
    CONSTRAINT fk_ac_corrector  FOREIGN KEY (corrected_by)  REFERENCES users(id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;


-- ============================================================
--  9. NOTIFICATIONS
-- ============================================================

CREATE TABLE notifications (
    id         CHAR(36)        NOT NULL DEFAULT (UUID()),
    user_id    CHAR(36)        NOT NULL,
    type       VARCHAR(50)     NOT NULL,
    title      VARCHAR(200)    NOT NULL,
    body       TEXT,
    channel    VARCHAR(20)     NOT NULL DEFAULT 'in_app',
    ref_type   VARCHAR(50),
    ref_id     CHAR(36),
    is_read    BOOLEAN         NOT NULL DEFAULT FALSE,
    read_at    DATETIME,
    created_at DATETIME        NOT NULL DEFAULT CURRENT_TIMESTAMP,

    PRIMARY KEY (id),
    CONSTRAINT fk_notif_user FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE,
    INDEX idx_notif_user_unread (user_id, is_read)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;


-- ============================================================
--  10. AUDIT_LOGS
-- ============================================================

CREATE TABLE audit_logs (
    id          BIGINT          NOT NULL AUTO_INCREMENT,
    actor_id    CHAR(36),
    actor_role  VARCHAR(20),
    action      VARCHAR(100)    NOT NULL,
    table_name  VARCHAR(50),
    record_id   CHAR(36),
    old_data    JSON,
    new_data    JSON,
    ip_address  VARCHAR(45),                -- cukup untuk IPv4 & IPv6
    user_agent  TEXT,
    created_at  DATETIME        NOT NULL DEFAULT CURRENT_TIMESTAMP,

    PRIMARY KEY (id),
    CONSTRAINT fk_al_actor FOREIGN KEY (actor_id) REFERENCES users(id),
    INDEX idx_audit_actor  (actor_id, created_at),
    INDEX idx_audit_record (table_name, record_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;


-- ============================================================
--  TRIGGER: auto-update updated_at
--  Jalankan satu per satu (highlight → execute).
--  Karena body hanya 1 statement SET, tidak perlu BEGIN...END
--  dan tidak perlu DELIMITER sama sekali.
-- ============================================================

CREATE TRIGGER trg_offices_updated_at
    BEFORE UPDATE ON offices
    FOR EACH ROW
    SET NEW.updated_at = NOW();

CREATE TRIGGER trg_users_updated_at
    BEFORE UPDATE ON users
    FOR EACH ROW
    SET NEW.updated_at = NOW();

CREATE TRIGGER trg_leave_requests_updated_at
    BEFORE UPDATE ON leave_requests
    FOR EACH ROW
    SET NEW.updated_at = NOW();

CREATE TRIGGER trg_attendance_logs_updated_at
    BEFORE UPDATE ON attendance_logs
    FOR EACH ROW
    SET NEW.updated_at = NOW();


-- ============================================================
--  SEED DATA — untuk development & testing
-- ============================================================

-- Kantor 1
INSERT INTO offices (id, name, address, latitude, longitude, radius_meters, timezone, work_start, work_end, late_tolerance_minutes)
VALUES (
    'a1a1a1a1-0000-0000-0000-000000000001',
    'Kantor Pusat',
    'LPK Asia Budaya Center',
    -6.1530189,
    106.6404759,
    50,
    'Asia/Jakarta',
    '08:00:00',
    '17:00:00',
    20
);

-- Kantor 2
INSERT INTO offices (id, name, address, latitude, longitude, radius_meters, timezone, work_start, work_end, late_tolerance_minutes)
VALUES (
    'a2a2a2a2-0000-0000-0000-000000000002',
    'Kantor Vivo 9',
    'Vivo Bussines Park',
    -6.152440,
    106.640998,
    40,
    'Asia/Jakarta',
    '08:00:00',
    '17:00:00',
    20
);

-- User: Bos / Executive
INSERT INTO users (id, full_name, email, password_hash, role)
VALUES (
    'b0000000-0000-0000-0000-000000000001',
    'Ye Yang',
    'bos@perusahaan.com',
    '$2b$12$placeholderhashreplacebeforerunning',
    'executive'
);

-- User: Manajer
INSERT INTO users (id, full_name, email, password_hash, role, department)
VALUES (
    'b0000000-0000-0000-0000-000000000002',
    'Muhamad Fahrurrozi',
    'manajer@perusahaan.com',
    '$2b$12$placeholderhashreplacebeforerunning',
    'manager',
    'IT'
);

-- User: Karyawan
INSERT INTO users (id, full_name, email, password_hash, role, department)
VALUES (
    'b0000000-0000-0000-0000-000000000003',
    'Rafiyus',
    'rafiyus@perusahaan.com',
    '$2b$12$placeholderhashreplacebeforerunning',
    'employee',
    '0092'
);

-- Assign karyawan ke kantor
INSERT INTO user_offices (user_id, office_id, is_primary)
VALUES
    ('b0000000-0000-0000-0000-000000000002', 'a1a1a1a1-0000-0000-0000-000000000001', TRUE),
    ('b0000000-0000-0000-0000-000000000003', 'a1a1a1a1-0000-0000-0000-000000000001', TRUE);

-- Jadwal kerja karyawan: Senin-Sabtu, libur Minggu
-- MySQL: JSON array literal, bukan ARRAY[...]
INSERT INTO work_schedules (id, user_id, office_id, work_days, day_off_day, effective_from, created_by)
VALUES (
    UUID(),
    'b0000000-0000-0000-0000-000000000003',
    'a1a1a1a1-0000-0000-0000-000000000001',
    '[1,2,3,4,5,6]',   -- Senin sampai Sabtu
    '[0]',             -- libur Minggu
    CURDATE(),
    'b0000000-0000-0000-0000-000000000002'
);