-- The sign-up list. One row per address.
--   pending   = asked to subscribe, has not confirmed yet (removed after 7 days)
--   confirmed = clicked the link in the confirmation email: gets the daily report
-- Unsubscribing deletes the row, so nothing is kept about someone who leaves.
CREATE TABLE IF NOT EXISTS subscribers (
  email        TEXT PRIMARY KEY,                -- lower-case
  token        TEXT NOT NULL UNIQUE,            -- secret in that person's confirm / unsubscribe links
  status       TEXT NOT NULL DEFAULT 'pending',
  requested_at INTEGER NOT NULL,                -- milliseconds since 1970
  confirmed_at INTEGER,
  confirm_sent INTEGER NOT NULL DEFAULT 0       -- 1 once the confirmation email has gone out
);
CREATE INDEX IF NOT EXISTS subscribers_status ON subscribers (status, confirm_sent);
