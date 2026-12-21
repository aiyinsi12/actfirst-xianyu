CREATE TABLE IF NOT EXISTS dispatch_advisory_scans (
 region_id VARCHAR(16) PRIMARY KEY, last_scanned_at DATETIME(6),
 FOREIGN KEY(region_id) REFERENCES regions(id)
) ENGINE=InnoDB;
CREATE TABLE IF NOT EXISTS dispatch_advisories (
 id VARCHAR(40) PRIMARY KEY, region_id VARCHAR(16) NOT NULL,
 kind VARCHAR(24) NOT NULL, subject_id VARCHAR(48) NOT NULL,
 status VARCHAR(12) NOT NULL, fingerprint CHAR(64) NOT NULL, version INT NOT NULL,
 first_seen_at DATETIME(6) NOT NULL, last_seen_at DATETIME(6) NOT NULL, updated_at DATETIME(6) NOT NULL,
 title VARCHAR(280) NOT NULL, summary TEXT NOT NULL, recommendation TEXT NOT NULL,
 sources_json JSON NOT NULL, order_ids_json JSON NOT NULL,
 UNIQUE(region_id,kind,subject_id), INDEX(region_id,status,updated_at),
 FOREIGN KEY(region_id) REFERENCES regions(id)
) ENGINE=InnoDB;
