CREATE TABLE IF NOT EXISTS contract_authorizations (
 contract_id VARCHAR(48) PRIMARY KEY, revision_no INT NOT NULL, approved_by VARCHAR(64) NOT NULL,
 approved_at DATETIME NOT NULL, FOREIGN KEY(contract_id) REFERENCES contracts(id)
) ENGINE=InnoDB;
CREATE TABLE IF NOT EXISTS technician_skills (
 technician_id VARCHAR(64) NOT NULL, category VARCHAR(64) NOT NULL, PRIMARY KEY(technician_id,category),
 FOREIGN KEY(technician_id) REFERENCES accounts(id)
) ENGINE=InnoDB;
INSERT INTO contract_authorizations(contract_id,revision_no,approved_by,approved_at)
 SELECT c.id,1,'regional',c.valid_from FROM contracts c JOIN installation i ON i.id=1 AND i.instance_mode='demo'
 WHERE c.id IN ('CT-R01-V01','CT-R01-V02','CT-R02-V01','CT-R02-V02','CT-R03-V01','CT-R03-V02')
 ON DUPLICATE KEY UPDATE contract_id=contract_authorizations.contract_id;
INSERT INTO technician_skills(technician_id,category)
 SELECT DISTINCT a.id,e.category FROM accounts a JOIN installation i ON i.id=1 AND i.instance_mode='demo'
 JOIN equipment e ON e.category IN ('制冷','空调','收银','用电') WHERE a.id='technician'
 ON DUPLICATE KEY UPDATE category=technician_skills.category;
