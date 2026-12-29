-- A report follows its author even when the character on screen goes away.
CREATE TABLE feedback_reports (
    id TEXT PRIMARY KEY,
    principal_id TEXT NOT NULL,
    account_id TEXT REFERENCES accounts (id) ON DELETE SET NULL,
    rsn TEXT,
    kind TEXT NOT NULL CHECK (kind IN ('bug', 'feedback')),
    message TEXT NOT NULL,
    context_json TEXT NOT NULL,
    screenshot_path TEXT,
    screenshot_mime TEXT,
    status TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'resolved', 'dismissed')),
    admin_note TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX feedback_by_author ON feedback_reports (principal_id, created_at);
CREATE INDEX feedback_by_status ON feedback_reports (status, created_at);
