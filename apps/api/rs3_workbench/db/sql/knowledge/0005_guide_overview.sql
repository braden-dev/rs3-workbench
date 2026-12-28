-- The page that a quest's own title leads to. For a subquest that can be the quest it is part of,
-- which is not to be taken for it. NULL if there is none, or it isn't known yet.
ALTER TABLE quest_quick_guides ADD COLUMN overview_page TEXT;
