-- Module:Questreq/data is refreshed independently of the quest catalogue.
CREATE TABLE quest_prerequisites (
    quest_page TEXT NOT NULL COLLATE NOCASE,
    prereq_kind TEXT NOT NULL CHECK (prereq_kind IN ('quest', 'partial_quest', 'misc')),
    prereq_target TEXT NOT NULL,
    raw_text TEXT NOT NULL,
    position INTEGER NOT NULL CHECK (position >= 0),
    PRIMARY KEY (quest_page, position)
) WITHOUT ROWID;
