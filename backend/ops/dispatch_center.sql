CREATE TABLE IF NOT EXISTS dispatch_policies (
 region_id VARCHAR(16) PRIMARY KEY, enabled BOOLEAN NOT NULL, authorized_by VARCHAR(64) NOT NULL,
 account_version INT NOT NULL, revision INT NOT NULL, changed_at DATETIME(6) NOT NULL,
 scan_after VARCHAR(48) NOT NULL DEFAULT '',
 FOREIGN KEY(region_id) REFERENCES regions(id), FOREIGN KEY(authorized_by) REFERENCES accounts(id)
) ENGINE=InnoDB;
CREATE TABLE IF NOT EXISTS dispatch_policy_history (
 region_id VARCHAR(16) NOT NULL, revision INT NOT NULL, enabled BOOLEAN NOT NULL,
 actor_id VARCHAR(64) NOT NULL, account_version INT NOT NULL, changed_at DATETIME(6) NOT NULL,
 PRIMARY KEY(region_id, revision), FOREIGN KEY(region_id) REFERENCES dispatch_policies(region_id)
) ENGINE=InnoDB;
CREATE TABLE IF NOT EXISTS dispatch_runs (
 id BIGINT AUTO_INCREMENT PRIMARY KEY, order_id VARCHAR(48) NOT NULL, order_version INT NOT NULL,
 region_id VARCHAR(16) NOT NULL, rule_revision INT NOT NULL, actor_id VARCHAR(64) NOT NULL,
 action VARCHAR(16) NOT NULL, outcome VARCHAR(16) NOT NULL, reason VARCHAR(240) NOT NULL,
 receipt_id VARCHAR(64) UNIQUE, created_at DATETIME(6) NOT NULL,
 UNIQUE(order_id,order_version,action,outcome), INDEX(region_id,created_at),
 FOREIGN KEY(order_id) REFERENCES work_orders(id), FOREIGN KEY(receipt_id) REFERENCES receipts(id),
 FOREIGN KEY(region_id,rule_revision) REFERENCES dispatch_policy_history(region_id,revision)
) ENGINE=InnoDB;
CREATE TABLE IF NOT EXISTS dispatch_recipients (
 run_id BIGINT NOT NULL, account_id VARCHAR(64) NOT NULL, read_at DATETIME(6),
 PRIMARY KEY(run_id,account_id), INDEX(account_id,read_at),
 FOREIGN KEY(run_id) REFERENCES dispatch_runs(id), FOREIGN KEY(account_id) REFERENCES accounts(id)
) ENGINE=InnoDB;
