-- ===============================================================
-- schema.sql — IoT Patient Monitoring System (iot_project)
-- Target: MySQL 5.7+ / MariaDB 10.3+
-- ===============================================================

-- ---------------------------------------------------------------
-- Database
-- ---------------------------------------------------------------
CREATE DATABASE iot_project
    DEFAULT CHARACTER SET utf8mb4
    DEFAULT COLLATE utf8mb4_unicode_ci;

USE iot_project;

-- ---------------------------------------------------------------
-- patients
-- ---------------------------------------------------------------
CREATE TABLE patients (
    patient_id   INT          NOT NULL AUTO_INCREMENT,
    full_name    VARCHAR(120) NULL,
    room_number  VARCHAR(32)  NOT NULL,
    bed_number   VARCHAR(32)  NOT NULL,
    PRIMARY KEY (patient_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- ---------------------------------------------------------------
-- devices
-- ---------------------------------------------------------------
CREATE TABLE devices (
    device_id         VARCHAR(64) NOT NULL,
    patient_id        INT         NULL,
    room_number       VARCHAR(32) NOT NULL,
    bed_number        VARCHAR(32) NOT NULL,
    status            ENUM('online','offline','maintenance') NOT NULL DEFAULT 'offline',
    last_seen         DATETIME    NULL,
    firmware_version  VARCHAR(32) NULL,
    PRIMARY KEY (device_id),
    KEY idx_devices_patient (patient_id),
    CONSTRAINT fk_devices_patient
        FOREIGN KEY (patient_id) REFERENCES patients (patient_id)
        ON DELETE SET NULL ON UPDATE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- ---------------------------------------------------------------
-- sensor_readings  (referenced by alerts.reading_id)
-- ---------------------------------------------------------------
CREATE TABLE sensor_readings (
    reading_id      BIGINT       NOT NULL AUTO_INCREMENT,
    device_id       VARCHAR(64)  NOT NULL,
    patient_id      INT          NULL,
    heart_rate      INT          NULL,
    spo2            DECIMAL(5,2) NULL,
    body_temp       DECIMAL(5,2) NULL,
    bp_systolic     INT          NULL,
    bp_diastolic    INT          NULL,
    bed_occupied    TINYINT(1)   NOT NULL DEFAULT 0,
    recorded_at     DATETIME     NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (reading_id),
    KEY idx_readings_device (device_id),
    KEY idx_readings_patient (patient_id),
    KEY idx_readings_recorded_at (recorded_at),
    CONSTRAINT fk_readings_device
        FOREIGN KEY (device_id) REFERENCES devices (device_id)
        ON DELETE CASCADE ON UPDATE CASCADE,
    CONSTRAINT fk_readings_patient
        FOREIGN KEY (patient_id) REFERENCES patients (patient_id)
        ON DELETE SET NULL ON UPDATE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- ---------------------------------------------------------------
-- alerts
-- ---------------------------------------------------------------
CREATE TABLE alerts (
    alert_id       BIGINT       NOT NULL AUTO_INCREMENT,
    patient_id     INT          NULL,
    device_id      VARCHAR(64)  NULL,
    reading_id     BIGINT       NULL,
    alert_type     ENUM('heart_rate','spo2','temperature','blood_pressure','fall','other') NOT NULL,
    message        VARCHAR(255) NOT NULL,
    is_resolved    TINYINT(1)   NOT NULL DEFAULT 0,
    resolved_at    DATETIME     NULL,
    created_at     DATETIME     NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (alert_id),
    KEY idx_alerts_patient (patient_id),
    KEY idx_alerts_device  (device_id),
    KEY idx_alerts_reading (reading_id),
    KEY idx_alerts_resolved (is_resolved),
    CONSTRAINT fk_alerts_patient
        FOREIGN KEY (patient_id) REFERENCES patients (patient_id)
        ON DELETE SET NULL ON UPDATE CASCADE,
    CONSTRAINT fk_alerts_device
        FOREIGN KEY (device_id) REFERENCES devices (device_id)
        ON DELETE SET NULL ON UPDATE CASCADE,
    CONSTRAINT fk_alerts_reading
        FOREIGN KEY (reading_id) REFERENCES sensor_readings (reading_id)
        ON DELETE SET NULL ON UPDATE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- ---------------------------------------------------------------
-- alert_acknowledgements
-- ---------------------------------------------------------------
CREATE TABLE alert_acknowledgements (
    acknowledgement_id  BIGINT       NOT NULL AUTO_INCREMENT,
    alert_id            BIGINT       NOT NULL,
    nurse_id            VARCHAR(64)  NOT NULL,
    notes               VARCHAR(255) NULL,
    acknowledgement_time DATETIME    NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (acknowledgement_id),
    KEY idx_ack_alert (alert_id),
    CONSTRAINT fk_ack_alert
        FOREIGN KEY (alert_id) REFERENCES alerts (alert_id)
        ON DELETE CASCADE ON UPDATE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;