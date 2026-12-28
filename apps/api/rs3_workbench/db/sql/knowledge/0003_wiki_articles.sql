-- Articles as the player reads them: the wiki's rendered page after `adapters/wiki_html.py`.
CREATE TABLE wiki_articles (
    -- Case matters, unlike elsewhere: the wiki can have both "Nova" and "NOVA".
    page_name TEXT PRIMARY KEY,
    page_id INTEGER,
    revid INTEGER,
    title TEXT NOT NULL,
    sections_json TEXT NOT NULL,
    html TEXT NOT NULL,
    -- Which version of the sanitiser it has been through. No other is ever served.
    sanitiser_version INTEGER NOT NULL,
    fetched_at TEXT NOT NULL
);
CREATE INDEX wiki_articles_by_age ON wiki_articles (fetched_at);

-- Other titles that were asked for, and led to one of them.
CREATE TABLE wiki_article_redirects (
    title TEXT PRIMARY KEY,
    page_name TEXT NOT NULL REFERENCES wiki_articles (page_name) ON DELETE CASCADE
);
CREATE INDEX wiki_article_redirects_by_page ON wiki_article_redirects (page_name);
