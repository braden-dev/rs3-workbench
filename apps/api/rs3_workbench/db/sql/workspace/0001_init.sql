-- workspace.db: precious user state. Must stay fully usable with an empty knowledge.db,
-- so anything needed to resume a run is snapshotted here rather than referenced.

CREATE TABLE groups (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    mode TEXT NOT NULL CHECK (mode IN ('group_ironman', 'competitive_gim', 'clan_party')),
    allows_item_transfer INTEGER NOT NULL CHECK (allows_item_transfer IN (0, 1)),
    created_at TEXT NOT NULL,
    CHECK (mode <> 'clan_party' OR allows_item_transfer = 0)
);

CREATE TABLE accounts (
    id TEXT PRIMARY KEY,
    rsn TEXT NOT NULL COLLATE NOCASE UNIQUE,
    account_mode TEXT NOT NULL CHECK (account_mode IN
        ('main', 'ironman', 'hardcore_ironman', 'group_ironman', 'competitive_gim')),
    is_members INTEGER NOT NULL CHECK (is_members IN (0, 1)),
    group_id TEXT REFERENCES groups (id) ON DELETE SET NULL,
    -- NULL until the first successful sync: "unknown", which is not the same as level 1.
    skills_json TEXT,
    quests_json TEXT,
    qp INTEGER,
    qp_max INTEGER,
    synced_at TEXT,
    unlocks_json TEXT NOT NULL DEFAULT '{}',
    preferences_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL
);
CREATE INDEX accounts_by_group ON accounts (group_id);

CREATE TABLE runs (
    id TEXT PRIMARY KEY,
    owner_type TEXT NOT NULL CHECK (owner_type IN ('account', 'group')),
    owner_id TEXT NOT NULL,
    created_by_account_id TEXT REFERENCES accounts (id) ON DELETE SET NULL,
    module_id TEXT NOT NULL,
    module_state_version INTEGER NOT NULL DEFAULT 1,
    title TEXT NOT NULL,
    target_entity TEXT,
    parent_run_id TEXT,
    status TEXT NOT NULL CHECK (status IN ('active', 'paused', 'completed', 'archived')),
    source_page_id INTEGER,
    source_revid INTEGER,
    parser_version INTEGER,
    active_step_id TEXT,
    state_json TEXT NOT NULL DEFAULT '{}',
    version INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE (id, owner_type, owner_id),
    -- The composite key makes a cross-owner parent impossible, not merely discouraged.
    FOREIGN KEY (parent_run_id, owner_type, owner_id) REFERENCES runs (id, owner_type, owner_id)
);
CREATE INDEX runs_by_owner ON runs (owner_type, owner_id, status);
CREATE UNIQUE INDEX one_active_run_per_character ON runs (owner_id)
    WHERE status = 'active' AND owner_type = 'account';
CREATE UNIQUE INDEX one_open_detour_per_run ON runs (parent_run_id)
    WHERE status IN ('active', 'paused') AND parent_run_id IS NOT NULL;

CREATE TABLE run_steps (
    id TEXT PRIMARY KEY,
    run_id TEXT NOT NULL REFERENCES runs (id) ON DELETE CASCADE,
    step_fingerprint TEXT NOT NULL,
    sort_order INTEGER NOT NULL,
    section TEXT NOT NULL DEFAULT '',
    title TEXT NOT NULL,
    detail_json TEXT NOT NULL DEFAULT '{}',
    checked INTEGER NOT NULL DEFAULT 0 CHECK (checked IN (0, 1)),
    checked_at TEXT
);
CREATE INDEX run_steps_by_run ON run_steps (run_id, sort_order);

CREATE TABLE run_pins (
    id TEXT PRIMARY KEY,
    run_id TEXT NOT NULL REFERENCES runs (id) ON DELETE CASCADE,
    trigger_step_id TEXT REFERENCES run_steps (id) ON DELETE SET NULL,
    text TEXT NOT NULL,
    resolved INTEGER NOT NULL DEFAULT 0 CHECK (resolved IN (0, 1)),
    created_at TEXT NOT NULL
);
CREATE INDEX run_pins_by_run ON run_pins (run_id);

CREATE TABLE wishlist_items (
    id TEXT PRIMARY KEY,
    owner_type TEXT NOT NULL CHECK (owner_type IN ('account', 'group')),
    owner_id TEXT NOT NULL,
    created_by_account_id TEXT REFERENCES accounts (id) ON DELETE SET NULL,
    item_name TEXT NOT NULL,
    quantity INTEGER NOT NULL CHECK (quantity > 0),
    note TEXT NOT NULL DEFAULT '',
    claimed_by_account_id TEXT REFERENCES accounts (id) ON DELETE SET NULL,
    claimed_at TEXT,
    completed INTEGER NOT NULL DEFAULT 0 CHECK (completed IN (0, 1)),
    version INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL
);
CREATE INDEX wishlist_by_owner ON wishlist_items (owner_type, owner_id);

-- account_id NULL = built-in definition shared by every character.
CREATE TABLE routine_definitions (
    id TEXT PRIMARY KEY,
    account_id TEXT REFERENCES accounts (id) ON DELETE CASCADE,
    title TEXT NOT NULL,
    cadence TEXT NOT NULL CHECK (cadence IN ('daily', 'weekly')),
    target_count INTEGER NOT NULL DEFAULT 1 CHECK (target_count > 0),
    is_members INTEGER NOT NULL DEFAULT 1,
    allows_ironman INTEGER NOT NULL DEFAULT 1,
    requirement TEXT NOT NULL DEFAULT '',
    note TEXT NOT NULL DEFAULT '',
    sort_order INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE routine_completions (
    routine_id TEXT NOT NULL REFERENCES routine_definitions (id) ON DELETE CASCADE,
    account_id TEXT NOT NULL REFERENCES accounts (id) ON DELETE CASCADE,
    reset_key TEXT NOT NULL,
    count INTEGER NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (routine_id, account_id, reset_key)
) WITHOUT ROWID;

CREATE TABLE llm_profiles (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    adapter_type TEXT NOT NULL CHECK (adapter_type IN
        ('openai_compat', 'anthropic', 'cli_subscription', 'null')),
    base_url TEXT,
    model TEXT NOT NULL DEFAULT '',
    enable_thinking INTEGER NOT NULL DEFAULT 0,
    extra_config_json TEXT NOT NULL DEFAULT '{}',
    is_default INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
);
CREATE UNIQUE INDEX one_default_llm_profile ON llm_profiles (is_default) WHERE is_default = 1;

CREATE TABLE proposal_executions (
    idempotency_key TEXT PRIMARY KEY,
    account_id TEXT NOT NULL REFERENCES accounts (id) ON DELETE CASCADE,
    proposal_type TEXT NOT NULL,
    payload_hash TEXT NOT NULL,
    result_json TEXT NOT NULL,
    executed_at TEXT NOT NULL
) WITHOUT ROWID;
