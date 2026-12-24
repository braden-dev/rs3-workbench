-- Executions are keyed by who acted, on which proposal, and whether they applied or undid it.
-- The old single text key mixed all three, so one character's undo could be answered with
-- another's result. Its rows can't be told apart reliably and only serve to recognise a
-- repeated click, so they are dropped; the changes they recorded are untouched.
DROP TABLE proposal_executions;

CREATE TABLE proposal_executions (
    actor_account_id TEXT NOT NULL REFERENCES accounts (id) ON DELETE CASCADE,
    proposal_id TEXT NOT NULL,
    operation TEXT NOT NULL CHECK (operation IN ('apply', 'undo')),
    proposal_type TEXT NOT NULL,
    request_hash TEXT NOT NULL,
    -- What was done and, for 'apply', the state it replaced and the version it left behind.
    result_json TEXT NOT NULL,
    executed_at TEXT NOT NULL,
    PRIMARY KEY (actor_account_id, proposal_id, operation)
) WITHOUT ROWID;

-- Claims on completed items used to outlive the claimant's membership.
UPDATE wishlist_items
SET claimed_by_account_id = NULL, claimed_at = NULL, version = version + 1
WHERE owner_type = 'group' AND claimed_by_account_id IS NOT NULL
  AND NOT EXISTS (
      SELECT 1 FROM accounts a
      WHERE a.id = wishlist_items.claimed_by_account_id AND a.group_id = wishlist_items.owner_id
  );
