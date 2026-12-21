CREATE TABLE IF NOT EXISTS chat_threads (
  id CHAR(32) PRIMARY KEY,
  owner_id VARCHAR(96) NOT NULL,
  created_at DATETIME(6) NOT NULL,
  updated_at DATETIME(6) NOT NULL,
  INDEX ix_threads_owner_updated (owner_id, updated_at)
) ENGINE=InnoDB;

CREATE TABLE IF NOT EXISTS chat_batches (
  seq BIGINT AUTO_INCREMENT PRIMARY KEY,
  id CHAR(32) NOT NULL UNIQUE,
  thread_id CHAR(32) NOT NULL,
  owner_id VARCHAR(96) NOT NULL,
  request_id VARCHAR(96) NOT NULL,
  user_text TEXT NOT NULL,
  scope_json JSON NOT NULL,
  state VARCHAR(24) NOT NULL,
  reply_text TEXT NULL,
  created_at DATETIME(6) NOT NULL,
  UNIQUE KEY uq_chat_client_request (owner_id, request_id),
  INDEX ix_chat_thread_seq (thread_id, seq),
  FOREIGN KEY (thread_id) REFERENCES chat_threads(id)
) ENGINE=InnoDB;

CREATE TABLE IF NOT EXISTS chat_subtasks (
  id CHAR(32) PRIMARY KEY,
  batch_id CHAR(32) NOT NULL,
  last_batch_id CHAR(32) NOT NULL,
  thread_id CHAR(32) NOT NULL,
  position INT NOT NULL,
  agent VARCHAR(24) NOT NULL,
  action VARCHAR(40) NOT NULL,
  target VARCHAR(96) NOT NULL,
  target_version INT NOT NULL DEFAULT 0,
  params_json JSON NOT NULL,
  status VARCHAR(28) NOT NULL,
  receipt_id VARCHAR(96) NULL,
  result_text TEXT NULL,
  UNIQUE KEY uq_chat_task_position (batch_id, position),
  INDEX ix_chat_pending (thread_id, status),
  FOREIGN KEY (batch_id) REFERENCES chat_batches(id),
  FOREIGN KEY (last_batch_id) REFERENCES chat_batches(id)
) ENGINE=InnoDB;

CREATE TABLE IF NOT EXISTS chat_metrics (
  id BIGINT AUTO_INCREMENT PRIMARY KEY,
  batch_id CHAR(32) NOT NULL,
  agent VARCHAR(24) NOT NULL,
  mode VARCHAR(20) NOT NULL,
  elapsed_ms INT NOT NULL,
  status VARCHAR(32) NOT NULL,
  created_at DATETIME(6) NOT NULL,
  FOREIGN KEY (batch_id) REFERENCES chat_batches(id)
) ENGINE=InnoDB;
