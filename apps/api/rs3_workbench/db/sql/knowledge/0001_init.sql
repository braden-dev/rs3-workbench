-- knowledge.db: disposable and rebuildable. Never holds anything the user typed.
-- Booleans are nullable on purpose: NULL means "the wiki does not say".

CREATE TABLE items (
    id INTEGER PRIMARY KEY,
    page_name TEXT NOT NULL,
    variant TEXT,
    item_name TEXT NOT NULL COLLATE NOCASE,
    item_ids_json TEXT NOT NULL DEFAULT '[]',
    is_members_only INTEGER,
    tradeable INTEGER,
    stackable INTEGER,
    bankable INTEGER,
    disassembleable INTEGER,
    examine TEXT,
    value INTEGER,
    source_hash TEXT NOT NULL
);
CREATE INDEX items_by_page ON items (page_name COLLATE NOCASE);
CREATE INDEX items_by_name ON items (item_name);

CREATE TABLE recipes (
    id INTEGER PRIMARY KEY,
    page_name TEXT NOT NULL,
    sequence INTEGER,
    production_output_json TEXT NOT NULL DEFAULT '[]',
    production_main_output_json TEXT NOT NULL DEFAULT '[]',
    uses_material_json TEXT NOT NULL DEFAULT '[]',
    uses_tool_json TEXT NOT NULL DEFAULT '[]',
    uses_skill_json TEXT NOT NULL DEFAULT '[]',
    uses_facility_json TEXT NOT NULL DEFAULT '[]',
    is_boostable_json TEXT NOT NULL DEFAULT '[]',
    is_members_only INTEGER,
    production_json TEXT NOT NULL DEFAULT '{}',
    source_hash TEXT NOT NULL
);
CREATE INDEX recipes_by_page ON recipes (page_name);
CREATE TABLE recipe_outputs (
    recipe_id INTEGER NOT NULL REFERENCES recipes (id) ON DELETE CASCADE,
    output_name TEXT NOT NULL COLLATE NOCASE,
    PRIMARY KEY (output_name, recipe_id)
) WITHOUT ROWID;
CREATE INDEX recipe_outputs_by_recipe ON recipe_outputs (recipe_id);

CREATE TABLE store_lines (
    id INTEGER PRIMARY KEY,
    page_name TEXT NOT NULL,
    sold_item TEXT NOT NULL COLLATE NOCASE,
    -- The wiki names these from the shop's side: it sells to players at `sell`, and pays
    -- them `buy`. Only store_sell_price is ever what an item costs.
    store_sell_price TEXT,
    store_buy_price TEXT,
    store_currency_json TEXT NOT NULL DEFAULT '[]',
    store_stock TEXT,
    stock_limitation TEXT,
    store_location TEXT,
    is_historical INTEGER,
    is_members_only INTEGER,
    store_notes TEXT,
    source_hash TEXT NOT NULL
);
CREATE INDEX store_lines_by_page ON store_lines (page_name);
CREATE INDEX store_lines_by_item ON store_lines (sold_item);

CREATE TABLE disassembly (
    id INTEGER PRIMARY KEY,
    page_name TEXT NOT NULL,
    name TEXT NOT NULL,
    category TEXT,
    level INTEGER,
    normal_materials_json TEXT NOT NULL DEFAULT '[]',
    special_materials_json TEXT NOT NULL DEFAULT '[]',
    required_quantity INTEGER,
    payload_json TEXT NOT NULL DEFAULT '{}',
    source_hash TEXT NOT NULL
);
CREATE INDEX disassembly_by_page ON disassembly (page_name);
CREATE TABLE disassembly_materials (
    disassembly_id INTEGER NOT NULL REFERENCES disassembly (id) ON DELETE CASCADE,
    material TEXT NOT NULL COLLATE NOCASE,
    is_special INTEGER NOT NULL,
    -- Share of one material roll before junk; NULL when the wiki lists no weights.
    share REAL,
    PRIMARY KEY (material, disassembly_id)
) WITHOUT ROWID;
CREATE INDEX disassembly_materials_by_source ON disassembly_materials (disassembly_id);

CREATE TABLE monsters (
    id INTEGER PRIMARY KEY,
    page_name TEXT NOT NULL,
    variant TEXT,
    name TEXT NOT NULL,
    combat_level INTEGER,
    life_points INTEGER,
    slayer_level INTEGER,
    weakness_json TEXT NOT NULL DEFAULT '[]',
    attack_style_json TEXT NOT NULL DEFAULT '[]',
    is_members_only INTEGER,
    source_hash TEXT NOT NULL
);
CREATE INDEX monsters_by_page ON monsters (page_name);

CREATE TABLE drops (
    id INTEGER PRIMARY KEY,
    page_name TEXT NOT NULL,
    item_name TEXT NOT NULL COLLATE NOCASE,
    drop_json TEXT NOT NULL DEFAULT '{}',
    rare_drop_table INTEGER,
    source_hash TEXT NOT NULL
);
CREATE INDEX drops_by_page ON drops (page_name);
CREATE INDEX drops_by_item ON drops (item_name);

CREATE TABLE quests (
    id INTEGER PRIMARY KEY,
    page_name TEXT NOT NULL,
    name TEXT NOT NULL COLLATE NOCASE,
    quest_id INTEGER,
    official_difficulty TEXT,
    official_series TEXT,
    start_area TEXT,
    quest_type TEXT,
    subquest_of TEXT,
    is_members_only INTEGER,
    source_hash TEXT NOT NULL
);
CREATE INDEX quests_by_page ON quests (page_name COLLATE NOCASE);

CREATE TABLE artefacts (
    id INTEGER PRIMARY KEY,
    page_name TEXT NOT NULL,
    name TEXT NOT NULL,
    culture TEXT,
    dig_site TEXT,
    excavation_hotspot TEXT,
    chronotes INTEGER,
    source_hash TEXT NOT NULL
);
CREATE INDEX artefacts_by_page ON artefacts (page_name);

CREATE TABLE quest_quick_guides (
    quest_page TEXT PRIMARY KEY COLLATE NOCASE,
    guide_title TEXT NOT NULL,
    source_page_id INTEGER,
    source_revid INTEGER,
    -- The quest article supplies requirements, so its revision is tracked as well.
    quest_revid INTEGER,
    content_hash TEXT NOT NULL,
    parser_version INTEGER NOT NULL,
    requirements_json TEXT NOT NULL DEFAULT '{}',
    sections_json TEXT NOT NULL,
    steps_json TEXT NOT NULL,
    origin TEXT NOT NULL,
    fetched_at TEXT NOT NULL
);

CREATE TABLE wiki_pages (
    page_name TEXT PRIMARY KEY COLLATE NOCASE,
    page_id INTEGER,
    revid INTEGER,
    content_hash TEXT NOT NULL,
    extract_text TEXT NOT NULL,
    sections_json TEXT NOT NULL,
    source_url TEXT NOT NULL,
    fetched_at TEXT NOT NULL
);

-- Curated in docs/teleports.yaml and docs/gathering.yaml; replaced wholesale on startup.
CREATE TABLE teleports (
    id TEXT PRIMARY KEY,
    sort_order INTEGER NOT NULL,
    payload_json TEXT NOT NULL
);
CREATE TABLE gather_sources (
    id INTEGER PRIMARY KEY,
    item_name TEXT NOT NULL COLLATE NOCASE,
    payload_json TEXT NOT NULL
);
CREATE INDEX gather_sources_by_item ON gather_sources (item_name);

-- Search index. `source` + `page_name` identify which rows a republish replaces.
CREATE TABLE entities (
    id INTEGER PRIMARY KEY,
    kind TEXT NOT NULL,
    page_name TEXT NOT NULL,
    variant TEXT,
    name TEXT NOT NULL,
    norm_name TEXT NOT NULL,
    body TEXT NOT NULL DEFAULT '',
    source TEXT NOT NULL
);
CREATE INDEX entities_by_norm ON entities (norm_name);
CREATE INDEX entities_by_source ON entities (source, page_name);
CREATE TABLE entity_aliases (
    norm_alias TEXT NOT NULL,
    alias TEXT NOT NULL,
    page_name TEXT NOT NULL,
    source TEXT NOT NULL,
    PRIMARY KEY (norm_alias, page_name)
) WITHOUT ROWID;

CREATE VIRTUAL TABLE entities_fts USING fts5 (
    name, body, content = 'entities', content_rowid = 'id',
    tokenize = "unicode61 remove_diacritics 2"
);
CREATE TRIGGER entities_fts_insert AFTER INSERT ON entities BEGIN
    INSERT INTO entities_fts (rowid, name, body) VALUES (new.id, new.name, new.body);
END;
CREATE TRIGGER entities_fts_delete AFTER DELETE ON entities BEGIN
    INSERT INTO entities_fts (entities_fts, rowid, name, body)
    VALUES ('delete', old.id, old.name, old.body);
END;

CREATE TABLE live_cache (
    namespace TEXT NOT NULL,
    cache_key TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    fetched_at TEXT NOT NULL,
    ttl_seconds INTEGER NOT NULL,
    PRIMARY KEY (namespace, cache_key)
) WITHOUT ROWID;

CREATE TABLE sync_state (
    key TEXT PRIMARY KEY,
    value_json TEXT NOT NULL,
    updated_at TEXT NOT NULL
) WITHOUT ROWID;
-- rcids already applied, so the deliberate overlap between syncs is not re-fetched.
CREATE TABLE sync_seen_changes (
    rcid INTEGER PRIMARY KEY,
    changed_at TEXT NOT NULL
);
