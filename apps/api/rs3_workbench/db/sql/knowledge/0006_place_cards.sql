-- What `adapters/wiki_places.py` found out about a wiki page: where its subject is, and a picture.
CREATE TABLE place_cards (
    -- Case matters, as in wiki_articles.
    page_name TEXT PRIMARY KEY,
    page_id INTEGER,
    revid INTEGER,
    card_json TEXT NOT NULL,
    -- Which version of the extraction it is from. No other is ever served.
    place_version INTEGER NOT NULL,
    fetched_at TEXT NOT NULL,
    -- For letting go of the ones that nobody has looked at for longest.
    used_at TEXT NOT NULL
);
CREATE INDEX place_cards_by_use ON place_cards (used_at);

-- Other titles that were asked for, and led to one of them.
CREATE TABLE place_card_redirects (
    title TEXT PRIMARY KEY,
    page_name TEXT NOT NULL REFERENCES place_cards (page_name) ON DELETE CASCADE
);
CREATE INDEX place_card_redirects_by_page ON place_card_redirects (page_name);
