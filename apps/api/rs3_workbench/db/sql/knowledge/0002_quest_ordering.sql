-- Everything the wiki says about when a quest is set, came out and was taken away again.
ALTER TABLE quests ADD COLUMN official_age TEXT;
ALTER TABLE quests ADD COLUMN official_timeline TEXT;
ALTER TABLE quests ADD COLUMN official_nth_in_series TEXT;
ALTER TABLE quests ADD COLUMN release_date TEXT;
-- Set on quests that can't be played any more. Some share their name with the one that replaced
-- them, so they must never be matched by it.
ALTER TABLE quests ADD COLUMN removal_date TEXT;

-- Recommended orders, read from guide pages. Apart from `quests`, which is replaced wholesale
-- whenever the catalogue is downloaded.
CREATE TABLE quest_order (
    track TEXT NOT NULL,
    rank INTEGER NOT NULL,
    quest_page TEXT NOT NULL COLLATE NOCASE,
    length TEXT,
    qp INTEGER,
    note TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (track, rank),
    UNIQUE (track, quest_page)
);
CREATE INDEX quest_order_by_page ON quest_order (quest_page COLLATE NOCASE);

-- A catalogue downloaded before now lacks the new columns, so removed quests look current in it.
-- Say that it is out of date: only another download can fill them in.
UPDATE sync_state SET value_json = json_set(value_json, '$.is_stale', json('true'))
WHERE key = 'bucket:infobox_quest' AND json_extract(value_json, '$.coverage') = 'full';
