-- The sign-up list, one row per address. Paste this into the D1 Console; if the console joins the lines into one,
-- run the two statements separately (each ends with a semicolon).
--
-- Columns: email (lower-case); token (secret in that person's confirm and unsubscribe links); status ('pending' =
-- asked but has not confirmed, deleted after 7 days; 'confirmed' = gets the daily report); requested_at and
-- confirmed_at (milliseconds since 1970); confirm_sent (1 once the confirmation email has gone out).
-- Unsubscribing deletes the row, so nothing is kept about someone who leaves.

CREATE TABLE IF NOT EXISTS subscribers (email TEXT PRIMARY KEY, token TEXT NOT NULL UNIQUE, status TEXT NOT NULL DEFAULT 'pending', requested_at INTEGER NOT NULL, confirmed_at INTEGER, confirm_sent INTEGER NOT NULL DEFAULT 0);

CREATE INDEX IF NOT EXISTS subscribers_status ON subscribers (status, confirm_sent);
