-- Where things lie, grow, are sold, mined and fished, what it takes to get into those places, and
-- what quests give. Read by `adapters/wiki_catalogues.py` and always replaced as a whole.
--
-- `*_key` is normalise_name() of the name beside it, or quest_key() for quests. `needs_json` is a
-- list of core/requirements.py `Need`: what the wiki asks of anybody, not whether somebody has it.
-- `is_inside` is 0 where the text only says that it is near `location_page`: "North of [[X]]".

-- One row for each {{ItemSpawnLine}}: what lies on the ground, to be picked up for nothing.
CREATE TABLE item_spawns (
    id INTEGER PRIMARY KEY,
    page_name TEXT NOT NULL COLLATE NOCASE,
    item_name TEXT NOT NULL,
    item_key TEXT NOT NULL,
    location TEXT NOT NULL,
    location_page TEXT,
    is_inside INTEGER NOT NULL,
    league_region TEXT,
    is_members_only INTEGER,
    requirements TEXT,
    needs_json TEXT NOT NULL DEFAULT '[]',
    map_id INTEGER NOT NULL,
    plane INTEGER NOT NULL,
    -- The first of `coords_json`, [[x, y], ...]. NULL if none are given.
    x REAL,
    y REAL,
    spawn_count INTEGER NOT NULL,
    coords_json TEXT NOT NULL DEFAULT '[]',
    note TEXT
);
CREATE INDEX item_spawns_by_page ON item_spawns (page_name);
CREATE INDEX item_spawns_by_item ON item_spawns (item_key);

CREATE TABLE farming_crops (
    id INTEGER PRIMARY KEY,
    -- The seed's page.
    page_name TEXT NOT NULL,
    crop_name TEXT NOT NULL,
    crop_key TEXT NOT NULL,
    seed_name TEXT NOT NULL,
    seed_key TEXT NOT NULL,
    level INTEGER,
    patch_type TEXT,
    yield_text TEXT
);
CREATE INDEX farming_crops_by_crop ON farming_crops (crop_key);

CREATE TABLE shops (
    id INTEGER PRIMARY KEY,
    page_name TEXT NOT NULL,
    shop_name TEXT NOT NULL,
    shop_key TEXT NOT NULL,
    location_text TEXT NOT NULL,
    location_page TEXT,
    is_inside INTEGER NOT NULL,
    owner TEXT,
    is_members_only INTEGER,
    league_region TEXT
);
CREATE INDEX shops_by_key ON shops (shop_key);

CREATE TABLE locations (
    id INTEGER PRIMARY KEY,
    page_name TEXT NOT NULL,
    location_name TEXT NOT NULL,
    location_key TEXT NOT NULL,
    -- What it is a part of, in the wiki's words, and the page that these link to.
    parent_location TEXT NOT NULL,
    parent_page TEXT,
    is_inside INTEGER NOT NULL,
    league_region TEXT,
    teleports_text TEXT,
    is_members_only INTEGER
);
CREATE INDEX locations_by_key ON locations (location_key);

CREATE TABLE resource_nodes (
    id INTEGER PRIMARY KEY,
    -- The rock, fishing spot or excavation hotspot.
    source_page TEXT NOT NULL,
    -- What it gives. For a fishing spot its own name, as its fish are among its `drops`.
    item_name TEXT NOT NULL,
    item_key TEXT NOT NULL,
    skill TEXT NOT NULL,
    level INTEGER,
    location TEXT NOT NULL,
    location_page TEXT,
    is_inside INTEGER NOT NULL,
    league_region TEXT,
    is_members_only INTEGER,
    requirements TEXT,
    needs_json TEXT NOT NULL DEFAULT '[]',
    map_id INTEGER NOT NULL,
    plane INTEGER NOT NULL,
    x REAL,
    y REAL,
    notes TEXT
);
CREATE INDEX resource_nodes_by_item ON resource_nodes (item_key);
CREATE INDEX resource_nodes_by_source ON resource_nodes (source_page);

CREATE TABLE quest_rewards (
    id INTEGER PRIMARY KEY,
    page_name TEXT NOT NULL,
    quest_key TEXT NOT NULL,
    quest_name TEXT NOT NULL,
    quest_points INTEGER,
    -- The whole list, as plain text.
    summary TEXT NOT NULL
);
CREATE INDEX quest_rewards_by_key ON quest_rewards (quest_key);
CREATE TABLE quest_xp_rewards (
    id INTEGER PRIMARY KEY,
    page_name TEXT NOT NULL,
    quest_key TEXT NOT NULL,
    quest_name TEXT NOT NULL,
    -- A skill, or "Combat" or "Any" where the player picks one.
    skill TEXT NOT NULL,
    xp REAL NOT NULL,
    is_lamp INTEGER NOT NULL,
    -- The wiki's line about it: that can say what a lamp may be used on, or how often.
    notes TEXT
);
CREATE INDEX quest_xp_rewards_by_skill ON quest_xp_rewards (skill);

-- Curated in docs/region_gates.yaml; replaced wholesale on startup. A row for every name it has.
CREATE TABLE region_gates (
    region_key TEXT PRIMARY KEY,
    payload_json TEXT NOT NULL
) WITHOUT ROWID;
