CREATE TABLE IF NOT EXISTS contracts (
 id VARCHAR(48) PRIMARY KEY, name VARCHAR(128) NOT NULL,
 region_id VARCHAR(16) NOT NULL, vendor_id VARCHAR(32) NOT NULL, category VARCHAR(64) NOT NULL,
 ceiling DECIMAL(14,2) NOT NULL, unit_limit DECIMAL(14,2) NOT NULL,
 reserved_amount DECIMAL(14,2) NOT NULL DEFAULT 0, spent_amount DECIMAL(14,2) NOT NULL DEFAULT 0,
 valid_from DATE NOT NULL, valid_until DATE NOT NULL,
 CHECK (reserved_amount >= 0 AND spent_amount >= 0 AND reserved_amount + spent_amount <= ceiling)
) ENGINE=InnoDB;
CREATE TABLE IF NOT EXISTS work_orders (
 id VARCHAR(48) PRIMARY KEY, store_id VARCHAR(16) NOT NULL, equipment_id VARCHAR(32) NOT NULL,
 title VARCHAR(240) NOT NULL, priority VARCHAR(16) NOT NULL, status VARCHAR(32) NOT NULL,
 financial_status VARCHAR(16) NOT NULL DEFAULT 'none', settlement_status VARCHAR(16) NOT NULL DEFAULT 'none',
 version INT NOT NULL DEFAULT 1, round_no INT NOT NULL DEFAULT 1,
 reporter_id VARCHAR(64) NOT NULL, assignee_id VARCHAR(64), contract_id VARCHAR(48), vendor_id VARCHAR(32),
 created_at DATETIME NOT NULL, updated_at DATETIME NOT NULL, due_at DATETIME NOT NULL,
 escalated_at DATETIME, accepted_at DATETIME,
 active_fault CHAR(64) UNIQUE,
 INDEX(store_id,status), INDEX(vendor_id,status), INDEX(status,due_at),
 FOREIGN KEY (contract_id) REFERENCES contracts(id)
) ENGINE=InnoDB;
CREATE TABLE IF NOT EXISTS repair_rounds (
 order_id VARCHAR(48) NOT NULL, round_no INT NOT NULL,
 status VARCHAR(32) NOT NULL, vendor_id VARCHAR(32), technician_id VARCHAR(64),
 work_note VARCHAR(1000), evidence_id VARCHAR(64), completed_by VARCHAR(64), completed_at DATETIME,
 decision VARCHAR(16), decision_by VARCHAR(64), decision_at DATETIME, decision_note VARCHAR(1000),
 PRIMARY KEY(order_id,round_no), FOREIGN KEY(order_id) REFERENCES work_orders(id)
) ENGINE=InnoDB;
CREATE TABLE IF NOT EXISTS quotes (
 id VARCHAR(48) PRIMARY KEY, order_id VARCHAR(48) NOT NULL, round_no INT NOT NULL, revision_no INT NOT NULL,
 contract_id VARCHAR(48) NOT NULL, vendor_id VARCHAR(32) NOT NULL, kind VARCHAR(24) NOT NULL,
 amount DECIMAL(14,2) NOT NULL, note VARCHAR(1000) NOT NULL, status VARCHAR(24) NOT NULL,
 submitted_by VARCHAR(64) NOT NULL, created_at DATETIME NOT NULL, decision_by VARCHAR(64),
 decision_at DATETIME, decision_note VARCHAR(1000),
 UNIQUE(order_id,revision_no), FOREIGN KEY(order_id) REFERENCES work_orders(id),
 FOREIGN KEY(contract_id) REFERENCES contracts(id), CHECK(amount > 0)
) ENGINE=InnoDB;
CREATE TABLE IF NOT EXISTS cost_items (
 id VARCHAR(48) PRIMARY KEY, order_id VARCHAR(48) NOT NULL, round_no INT NOT NULL, kind VARCHAR(24) NOT NULL,
 quote_id VARCHAR(48) UNIQUE, contract_id VARCHAR(48) NOT NULL, vendor_id VARCHAR(32) NOT NULL,
 amount DECIMAL(14,2) NOT NULL, status VARCHAR(16) NOT NULL, version INT NOT NULL DEFAULT 1,
 approved_by VARCHAR(64) NOT NULL, approval_version INT NOT NULL, accepted_round INT,
 created_at DATETIME NOT NULL, FOREIGN KEY(order_id) REFERENCES work_orders(id),
 FOREIGN KEY(contract_id) REFERENCES contracts(id), FOREIGN KEY(quote_id) REFERENCES quotes(id),
 CHECK(amount > 0), INDEX(order_id,status)
) ENGINE=InnoDB;
CREATE TABLE IF NOT EXISTS funding_entries (
 id VARCHAR(48) PRIMARY KEY, contract_id VARCHAR(48) NOT NULL, cost_item_id VARCHAR(48) NOT NULL,
 kind VARCHAR(16) NOT NULL, amount DECIMAL(14,2) NOT NULL, actor_id VARCHAR(64) NOT NULL, created_at DATETIME NOT NULL,
 UNIQUE(cost_item_id,kind), FOREIGN KEY(contract_id) REFERENCES contracts(id), FOREIGN KEY(cost_item_id) REFERENCES cost_items(id)
) ENGINE=InnoDB;
CREATE TABLE IF NOT EXISTS settlement_lines (
 id VARCHAR(48) PRIMARY KEY, cost_item_id VARCHAR(48) NOT NULL UNIQUE, amount DECIMAL(14,2) NOT NULL,
 approved_version INT NOT NULL, acceptance_round INT NOT NULL, finance_id VARCHAR(64) NOT NULL, created_at DATETIME NOT NULL,
 FOREIGN KEY(cost_item_id) REFERENCES cost_items(id)
) ENGINE=InnoDB;
CREATE TABLE IF NOT EXISTS inspection_templates (
 id VARCHAR(48) PRIMARY KEY, store_id VARCHAR(16) NOT NULL, equipment_id VARCHAR(32) NOT NULL,
 title VARCHAR(160) NOT NULL, frequency_days INT NOT NULL, limit_value DECIMAL(10,2) NOT NULL,
 anchor_date DATE NOT NULL, created_by VARCHAR(64) NOT NULL
) ENGINE=InnoDB;
CREATE TABLE IF NOT EXISTS inspections (
 id VARCHAR(48) PRIMARY KEY, template_id VARCHAR(48) NOT NULL, store_id VARCHAR(16) NOT NULL,
 equipment_id VARCHAR(32) NOT NULL, title VARCHAR(160) NOT NULL, period_key DATE NOT NULL,
 limit_value DECIMAL(10,2) NOT NULL, due_at DATETIME NOT NULL, status VARCHAR(16) NOT NULL,
 reading DECIMAL(10,2), note VARCHAR(1000), evidence_id VARCHAR(64), inspector_id VARCHAR(64), inspected_at DATETIME,
 recheck_value DECIMAL(10,2), recheck_note VARCHAR(1000), reviewer_id VARCHAR(64), reviewed_at DATETIME,
 order_id VARCHAR(48), escalated_at DATETIME, version INT NOT NULL DEFAULT 1,
 UNIQUE(template_id,store_id,period_key), INDEX(store_id,status), INDEX(order_id),
 FOREIGN KEY(template_id) REFERENCES inspection_templates(id), FOREIGN KEY(order_id) REFERENCES work_orders(id)
) ENGINE=InnoDB;
CREATE TABLE IF NOT EXISTS service_events (
 id BIGINT NOT NULL AUTO_INCREMENT PRIMARY KEY, object_id VARCHAR(48) NOT NULL, store_id VARCHAR(16) NOT NULL,
 action VARCHAR(48) NOT NULL, actor_id VARCHAR(64) NOT NULL, is_agent BOOLEAN NOT NULL,
 message VARCHAR(1000) NOT NULL, round_no INT, vendor_id VARCHAR(32), created_at DATETIME NOT NULL,
 INDEX(object_id,id), INDEX(store_id,created_at)
) ENGINE=InnoDB;
CREATE TABLE IF NOT EXISTS inspection_readings (
 id BIGINT NOT NULL AUTO_INCREMENT PRIMARY KEY, inspection_id VARCHAR(48) NOT NULL,
 kind VARCHAR(16) NOT NULL, reading DECIMAL(10,2) NOT NULL, note VARCHAR(1000) NOT NULL,
 evidence_id VARCHAR(64), actor_id VARCHAR(64) NOT NULL, created_at DATETIME NOT NULL, order_id VARCHAR(48),
 FOREIGN KEY(inspection_id) REFERENCES inspections(id), FOREIGN KEY(order_id) REFERENCES work_orders(id)
) ENGINE=InnoDB;
