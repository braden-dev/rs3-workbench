-- Personal ownership is inherited by both steps and references.
CREATE TABLE notes (
    id TEXT PRIMARY KEY,
    account_id TEXT NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
    title TEXT NOT NULL,
    body_md TEXT NOT NULL DEFAULT '',
    pinned INTEGER NOT NULL DEFAULT 0 CHECK (pinned IN (0,1)),
    archived INTEGER NOT NULL DEFAULT 0 CHECK (archived IN (0,1)),
    version INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX notes_library ON notes(account_id, pinned DESC, updated_at DESC);

CREATE TABLE note_steps (
    id TEXT PRIMARY KEY,
    note_id TEXT NOT NULL REFERENCES notes(id) ON DELETE CASCADE,
    position INTEGER NOT NULL,
    kind TEXT NOT NULL CHECK(kind IN ('quest','skill','item','note','wiki','place','text')),
    label TEXT NOT NULL,
    target_key TEXT NOT NULL DEFAULT '',
    target_level INTEGER,
    target_xp INTEGER,
    wishlist_item_id TEXT REFERENCES wishlist_items(id) ON DELETE SET NULL,
    checked INTEGER NOT NULL DEFAULT 0 CHECK (checked IN (0,1)),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE(note_id, position)
);
CREATE TABLE note_links (
    source_note_id TEXT NOT NULL REFERENCES notes(id) ON DELETE CASCADE,
    target_kind TEXT NOT NULL,
    target_key TEXT NOT NULL,
    label TEXT NOT NULL,
    PRIMARY KEY(source_note_id, target_kind, target_key)
) WITHOUT ROWID;
CREATE INDEX note_backlinks ON note_links(target_kind, target_key, source_note_id);
