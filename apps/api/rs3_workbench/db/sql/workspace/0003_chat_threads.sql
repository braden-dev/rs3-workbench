-- Conversations with the AI. Each belongs to one character, and goes when that character does.
CREATE TABLE chat_threads (
    id TEXT PRIMARY KEY,
    account_id TEXT NOT NULL REFERENCES accounts (id) ON DELETE CASCADE,
    -- The run that was on screen when it was last added to.
    run_id TEXT REFERENCES runs (id) ON DELETE SET NULL,
    title TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX chat_threads_by_account ON chat_threads (account_id, updated_at);
CREATE INDEX chat_threads_by_run ON chat_threads (run_id);

CREATE TABLE chat_messages (
    id TEXT PRIMARY KEY,
    thread_id TEXT NOT NULL REFERENCES chat_threads (id) ON DELETE CASCADE,
    role TEXT NOT NULL CHECK (role IN ('user', 'assistant')),
    -- The question that this answers. Both are added at once, and the answer filled in later, so
    -- that questions which overlap keep their own.
    reply_to_id TEXT UNIQUE REFERENCES chat_messages (id) ON DELETE CASCADE,
    is_pending INTEGER NOT NULL DEFAULT 0 CHECK (is_pending IN (0, 1)),
    -- Of an answer, only what the evidence was found to support.
    content TEXT NOT NULL,
    tool_events_json TEXT NOT NULL DEFAULT '[]',
    cards_json TEXT NOT NULL DEFAULT '[]',
    proposals_json TEXT NOT NULL DEFAULT '[]',
    cited_json TEXT NOT NULL DEFAULT '[]',
    error TEXT,
    created_at TEXT NOT NULL,
    CHECK ((role = 'assistant') = (reply_to_id IS NOT NULL))
);
CREATE INDEX chat_messages_by_thread ON chat_messages (thread_id);
