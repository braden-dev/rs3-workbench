CREATE TABLE skill_goals (
    account_id TEXT NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
    skill TEXT NOT NULL,
    target_type TEXT NOT NULL CHECK (target_type IN ('level', 'xp')),
    target_value INTEGER NOT NULL,
    note TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (account_id, skill)
);

CREATE TABLE skill_snapshots (
    id TEXT PRIMARY KEY,
    account_id TEXT NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
    captured_at TEXT NOT NULL,
    last_seen_at TEXT NOT NULL,
    total_level INTEGER NOT NULL,
    total_xp INTEGER NOT NULL,
    skills_json TEXT NOT NULL
);
CREATE INDEX skill_snapshots_by_time ON skill_snapshots(account_id, captured_at);

-- Preserve the last known stats before the first post-upgrade sync.
INSERT INTO skill_snapshots
SELECT lower(hex(randomblob(16))), a.id, a.synced_at, a.synced_at,
       sum(json_extract(s.value, '$.level')),
       cast(sum(round(json_extract(s.value, '$.xp') * 10)) as integer) / 10,
       a.skills_json
FROM accounts a, json_each(a.skills_json) s
WHERE a.synced_at IS NOT NULL
GROUP BY a.id;
