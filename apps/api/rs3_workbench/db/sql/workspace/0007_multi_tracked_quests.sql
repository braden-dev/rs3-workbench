-- Tracking is independent of what is visible on any particular device.
DROP INDEX one_active_run_per_character;
DROP INDEX one_open_detour_per_run;
CREATE INDEX runs_by_parent ON runs (parent_run_id, status);
UPDATE runs SET status = 'active' WHERE status = 'paused' AND owner_type = 'account';

-- Only old, untouched guides belong in the collapsed drawer. A deliberate new
-- planning save is visible immediately, even before its first tick.
ALTER TABLE runs ADD COLUMN legacy_unstarted INTEGER NOT NULL DEFAULT 0;
UPDATE runs SET legacy_unstarted = 1
 WHERE module_id = 'quests' AND owner_type = 'account' AND status = 'active'
   AND parent_run_id IS NULL
   AND NOT EXISTS (SELECT 1 FROM runs child WHERE child.parent_run_id = runs.id)
   AND NOT EXISTS (SELECT 1 FROM run_pins WHERE run_id = runs.id)
   AND NOT EXISTS (SELECT 1 FROM run_steps WHERE run_id = runs.id AND checked)
   AND EXISTS (SELECT 1 FROM run_steps WHERE run_id = runs.id AND id = runs.active_step_id AND sort_order = 0);
