CREATE TABLE IF NOT EXISTS maintenance_plans (
 id VARCHAR(48) PRIMARY KEY, title VARCHAR(160) NOT NULL, region_id VARCHAR(16) NOT NULL,
 store_id VARCHAR(16), category VARCHAR(64), equipment_id VARCHAR(32),
 interval_days INT NOT NULL, first_due DATE NOT NULL, assignee_id VARCHAR(64) NOT NULL,
 created_by VARCHAR(64) NOT NULL, created_at DATETIME NOT NULL,
 CHECK(interval_days BETWEEN 1 AND 365), FOREIGN KEY(region_id) REFERENCES regions(id),
 FOREIGN KEY(assignee_id) REFERENCES accounts(id), FOREIGN KEY(created_by) REFERENCES accounts(id)
) ENGINE=InnoDB;
CREATE TABLE IF NOT EXISTS maintenance_targets (
 plan_id VARCHAR(48) NOT NULL, equipment_id VARCHAR(32) NOT NULL, store_id VARCHAR(16) NOT NULL,
 next_due DATE NOT NULL, PRIMARY KEY(plan_id,equipment_id), INDEX(next_due), INDEX(store_id),
 FOREIGN KEY(plan_id) REFERENCES maintenance_plans(id), FOREIGN KEY(equipment_id) REFERENCES equipment(id),
 FOREIGN KEY(store_id) REFERENCES stores(id)
) ENGINE=InnoDB;
CREATE TABLE IF NOT EXISTS maintenance_tasks (
 id VARCHAR(48) PRIMARY KEY, plan_id VARCHAR(48) NOT NULL, equipment_id VARCHAR(32) NOT NULL,
 store_id VARCHAR(16) NOT NULL, period_date DATE NOT NULL, status VARCHAR(16) NOT NULL DEFAULT 'due',
 version INT NOT NULL DEFAULT 1, note VARCHAR(1000), evidence_id VARCHAR(64),
 submitted_by VARCHAR(64), submitted_at DATETIME, order_id VARCHAR(48), created_at DATETIME NOT NULL,
 UNIQUE(plan_id,equipment_id,period_date), INDEX(store_id,status,period_date), INDEX(equipment_id,period_date),
 FOREIGN KEY(plan_id,equipment_id) REFERENCES maintenance_targets(plan_id,equipment_id),
 FOREIGN KEY(order_id) REFERENCES work_orders(id)
) ENGINE=InnoDB;
