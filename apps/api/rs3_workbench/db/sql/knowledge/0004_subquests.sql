-- For a quest such as Recipe for Disaster, whose guide has no steps of its own and leads to those
-- of its parts instead.
ALTER TABLE quest_quick_guides ADD COLUMN subquests_json TEXT NOT NULL DEFAULT '[]';
