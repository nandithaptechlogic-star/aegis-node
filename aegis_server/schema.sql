-- Reference PostgreSQL / TimescaleDB DDL (SQLAlchemy creates the equivalent automatically).
CREATE TABLE users (
  id SERIAL PRIMARY KEY,
  username VARCHAR(64) UNIQUE NOT NULL,
  password_hash VARCHAR(255) NOT NULL,
  role VARCHAR(16) NOT NULL DEFAULT 'viewer',
  is_active BOOLEAN NOT NULL DEFAULT TRUE,
  created_at TIMESTAMPTZ DEFAULT now()
);

CREATE TABLE refresh_tokens (
  jti VARCHAR(36) PRIMARY KEY,
  user_id INT REFERENCES users(id) ON DELETE CASCADE,
  expires_at TIMESTAMPTZ NOT NULL,
  revoked BOOLEAN NOT NULL DEFAULT FALSE
);

CREATE TABLE nodes (
  id VARCHAR(36) PRIMARY KEY,
  name VARCHAR(128) NOT NULL,
  hostname VARCHAR(128),
  machine_id VARCHAR(128) UNIQUE,
  os_platform VARCHAR(32),
  capabilities JSONB,
  owner_id INT REFERENCES users(id) ON DELETE SET NULL,
  api_key_hash CHAR(64) NOT NULL,
  created_at TIMESTAMPTZ DEFAULT now(),
  last_seen TIMESTAMPTZ,
  status VARCHAR(10) DEFAULT 'Normal',
  score DOUBLE PRECISION,
  ema DOUBLE PRECISION,
  pw DOUBLE PRECISION,
  explanation JSONB
);

CREATE TABLE telemetry (
  id BIGSERIAL,
  node_id VARCHAR(36) REFERENCES nodes(id) ON DELETE CASCADE,
  rid VARCHAR(64) NOT NULL,
  ts_us BIGINT NOT NULL,
  ts TIMESTAMPTZ GENERATED ALWAYS AS (to_timestamp(ts_us / 1e6)) STORED,
  metrics JSONB NOT NULL,
  derived JSONB,
  drift_score DOUBLE PRECISION,
  is_stable BOOLEAN DEFAULT TRUE,
  score DOUBLE PRECISION,
  ema DOUBLE PRECISION,
  pw DOUBLE PRECISION,
  status VARCHAR(10),
  PRIMARY KEY (id, ts),
  UNIQUE (node_id, rid, ts)
);
CREATE INDEX ix_tel_node_ts ON telemetry (node_id, ts_us DESC);

CREATE TABLE incidents (
  id BIGSERIAL PRIMARY KEY,
  node_id VARCHAR(36) REFERENCES nodes(id) ON DELETE CASCADE,
  severity VARCHAR(16) NOT NULL,
  status VARCHAR(16) NOT NULL DEFAULT 'Active',
  score DOUBLE PRECISION NOT NULL,
  ema DOUBLE PRECISION NOT NULL,
  pw DOUBLE PRECISION NOT NULL,
  primary_cause VARCHAR(64),
  explanation JSONB NOT NULL,
  started_at TIMESTAMPTZ DEFAULT now(),
  resolved_at TIMESTAMPTZ
);
-- TimescaleDB (optional): SELECT create_hypertable('telemetry', 'ts');  + retention: add_retention_policy('telemetry', INTERVAL '30 days');
