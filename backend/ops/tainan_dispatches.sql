CREATE TABLE IF NOT EXISTS tainan_sources (
 source_month CHAR(7) CHARACTER SET ascii PRIMARY KEY,
 sha256 CHAR(64) CHARACTER SET ascii NOT NULL,
 source_url VARCHAR(255) NOT NULL,
 source_page VARCHAR(255) NOT NULL,
 min_received_on DATE NOT NULL,
 max_received_on DATE NOT NULL,
 raw_rows INT UNSIGNED NOT NULL,
 empty_rows INT UNSIGNED NOT NULL,
 detail_rows INT UNSIGNED NOT NULL,
 distinct_cases INT UNSIGNED NOT NULL,
 imported_at DATETIME(6) NOT NULL
) ENGINE=InnoDB;
CREATE TABLE IF NOT EXISTS tainan_dispatches (
 source_month CHAR(7) CHARACTER SET ascii NOT NULL,
 source_row INT UNSIGNED NOT NULL,
 case_no VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
 agency VARCHAR(160) NOT NULL,
 received_on DATE NOT NULL,
 closed_on DATE NULL,
 category VARCHAR(80) NOT NULL,
 item VARCHAR(160) NOT NULL,
 district VARCHAR(16) NULL,
 facility VARCHAR(24) CHARACTER SET ascii NULL,
 PRIMARY KEY (source_month, source_row),
 FOREIGN KEY (source_month) REFERENCES tainan_sources(source_month),
 INDEX ix_tainan_case (case_no),
 INDEX ix_tainan_received (received_on, case_no),
 INDEX ix_tainan_facility_date (facility, received_on, case_no),
 INDEX ix_tainan_district_facility (district, facility, received_on, case_no)
) ENGINE=InnoDB;
