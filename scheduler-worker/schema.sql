CREATE TABLE IF NOT EXISTS scheduled_calls (
  id TEXT PRIMARY KEY,
  target_name TEXT NOT NULL,
  target_phone_e164 TEXT NOT NULL,
  call_at_iso TEXT NOT NULL,
  call_at_epoch_ms INTEGER NOT NULL,
  objective TEXT NOT NULL,
  payload_json TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'pending',
  dispatch_id TEXT,
  last_error TEXT,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_scheduled_calls_due
  ON scheduled_calls (status, call_at_epoch_ms);
