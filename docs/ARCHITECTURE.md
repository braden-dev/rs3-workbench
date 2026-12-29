# RS3 Workbench — Architecture & Implementation Blueprint (Rev 3 — Post-Phase 1 Review)

## 1. Goals & Non-Goals

### Goals
1. **Eliminate the "5-tab loop" for RuneScape 3** across quests, item acquisition, skilling milestones, minigames/D&Ds, and daily routines.
2. **Account-Mode-Agnostic Core with Explicit Policies & Ownership:**
   - Supports multiple characters in one workspace: **Main (`main`)**, **Ironman (`ironman`)**, **Hardcore Ironman (`hardcore_ironman`)**, **Group Ironman (`group_ironman`)**, and **Competitive Group Ironman (`competitive_gim`)**.
   - **Per-client character selection (never global `is_active`):** Each client selects its active `account_id` locally and passes it explicitly on API requests and cache keys so a phone or second browser tab never hijacks a desktop session. **Naming an `account_id` selects a character; it never grants access to it.** The authenticated principal must be permitted to use it (see *Principals* below).
   - **Explicit `is_members` flag** per account (mode never implies membership).
   - **Optional `groups` layer** with explicit `allows_item_transfer: bool` (e.g. `true` for `group_ironman` / `competitive_gim`, `false` for `clan_party`). An unlinked GIM (`group_id = NULL`) stays strictly self-sufficient.
   - **Single-owner scoping:** Every Run and Wishlist item has exactly one owner (`owner_type`, `owner_id`), plus separate `created_by_account_id` and `claimed_by_account_id` fields. Joining a group never exposes personal runs or private wishlists; wishlist claiming is atomic (`UPDATE ... WHERE claimed_by_account_id IS NULL`) with `409 Conflict` on race.
   - **Runs are personal; shared run editing is deferred.** Only wishlist items may be group-owned. One shared run row would mean one cursor and one detour stack for the whole group, so one player's detour would pause everyone. Sharing runs needs per-participant cursors first. The `owner_type` column on `runs` stays for that; the API rejects `owner_type` when starting a run and doesn't show group-owned rows. The Group Wishlist and Teammate Capability checks are live.
   - **Membership is decided inside the write transaction.** Every write reloads the account and its group under the write lock; the context a request arrived with only says who is asking. Creates and proposals carry the `group_id` they were meant for, and `409` if the player has since left or switched. Leaving a group releases all of the player's claims there, completed items included. Letting a character into a group is judged against the group it is in *at that moment*, so repeating a former `group_id` can't restore it, and the wishlist is read in the same snapshot as the membership that allows it.
3. **Transportable Dual-Mode Deployment:**
   - **Home-server mode (primary):** Single Docker container (`FastAPI` serving API + built React PWA, single API/sync process owning a writable `./data` volume) published on `127.0.0.1` by default. Opening it to a LAN or tailnet, for Linux (Wayland), Windows and mobile clients, is an explicit opt-in that requires a principals file.
   - **Standalone local mode:** Identical codebase runs locally bound to `127.0.0.1` by default with zero external services (no Postgres, Redis, or broker). Remote teammate access uses authenticated HTTPS (reverse proxy / Tailscale HTTPS — also required for remote PWA service workers), with each person mapped to a principal. Ready for a future Tauri shell with zero UI rewrite.
   - **Principals (`core/principal.py`, `api/auth.py`):** every request except `/api/health` and `/releases/…` resolves to a `Principal(principal_id, is_admin, permitted_accounts)`.
     - *Standalone* (reachable from its own machine only): one implicit local administrator, for connections from loopback or, in a container, from the one address configured as the host's gateway (`RS3WB_HOST_GATEWAY`, pinned by `docker-compose.yml`). Forwarded requests and all other peers, such as neighbouring containers, are refused.
     - *Shared* (anything else): `RS3WB_PRINCIPALS_FILE` maps each person to permitted characters. They prove who they are with a bearer token (only its SHA-256 is stored), or by an identity header that is believed only from `RS3WB_TRUSTED_PROXIES`.
     - The app **refuses to start** if it is exposed without a principals file, or if any proxy setting is there without the rest (header, trusted proxies, principals file, allowed hosts). This is checked before standalone mode is considered, so half a sign-in setup never becomes an implicit administrator.
     - **The web client keeps nothing from one principal to the next (`state/identity.tsx`).** On a `401`, a sign-in or sign-out, a token change in another tab, or another `principal_id` from `/api/session`, the query client is cleared and *replaced*, the selected character forgotten and the whole tree remounted. Late answers land in the discarded client.
     - A character the principal may not use is `404`, exactly like one that doesn't exist. Creating and deleting characters, creating groups, admitting characters to groups, provider configuration and wiki syncs are for administrators (`403`). Anyone may leave a group.
   - **Desktop app (`apps/desktop`, Tauri v2):** the same web client in a native window. It runs either mode, one at a time: its own standalone API, frozen with PyInstaller, or a home server's.
     - *One Rust-owned target.* The page can't use the network: its CSP allows only IPC, and images from `runescape.wiki` for the wiki reader. It can't be led to another page either (`navigation_guard`). `desktop_api_request` takes a method, an `/api/...` path, headers and a body, never an address. Rust adds the origin: the sidecar's port, or the saved and validated server. It passes on only `authorization`, `content-type` and `accept`, follows no redirects, ignores proxy variables, and limits time and size. Without an `Origin` header the server's `SameOriginWrites` sees a native client, so nothing about CORS or allowed hosts is relaxed.
     - *Streams go the same way (`desktop_api_stream`, `streams.rs`).* A Tauri `Channel` carries the head, the text up to each last line break, and an explicit end, without which the page counts the answer as cut off. The checks on the way out are the same function as for every other request. An answer may take 300 seconds and 8 MiB in all, and may be silent for 45 seconds; the server gives a sign of life every ten. The page makes up an id for each, and `cancel_desktop_api_stream` ends it by dropping the connection, which is how the server learns of it. Cancelling may overtake the start. A switch of target ends all of them. The page still has no network, so the content security policy is what it was.
     - *Tokens are bound to their target.* The page stores them per origin, and sends with each request the target it was made for. Rust compares it with the one in use, under the same lock that a switch takes, and refuses a mismatch. A token read just before a switch therefore can't reach the next server.
     - *A switch is a change of identity.* It goes through the same `startOver()` as a change of principal, even if neither side needs a token. What was started before it has no say after it: `useWorkbenchMutation` neither sends nor calls back for an earlier identity, and a callback that awaits something asks `useIsCurrent()` again before it sends or stores more.
     - *The model server chosen in the app isn't `LLM_BASE_URL`.* It is passed as `RS3WB_DESKTOP_LLM_URL`, or `RS3WB_DESKTOP_LLM_DISABLED=1` for none. `LLM_BASE_URL` goes on saying whose key `LLM_API_KEY` is, so the key can't follow a change of server.
     - *The sidecar can't outlive the app (`sidecar.py`, `sidecar.rs`).* It binds `127.0.0.1:0`, serves from that same socket, and reports the port in one JSON line on stdout. End of file on its stdin, which a crash of the app causes too, makes it close its databases and release their locks. Connecting to a server stops it.
     - *The live wiki gets a window that can ask for nothing (`wiki.rs`).* `open_wiki_window` takes only `https://runescape.wiki` addresses and reuses one window, `wiki`. No capability names it, so every command is refused there; a test calls them all through the real access rules. Every page it goes to, each step of a redirect included, must be on exactly `https://runescape.wiki`: no subdomains, no challenge pages, no `about:`. WebKitGTK asks the same question about frames without saying so, so they get no exception either. Pages can't open windows (`on_new_window`), and it closes with the main window.
     - *An update is only ever what the build trusts (`updates.rs`).* Where to look and whose signature to accept are compiled in. `install_update_and_restart` takes no arguments and looks for the release itself, so the page can't choose what is installed. The signature must name the version it was made for (`requireSignedVersion`): the `latest.json` that announces it isn't signed, and could otherwise offer an old release as a new one. The release's description, its package and every redirect on the way to them must be on HTTPS, whatever the configuration allows. Every build knows the public key, also one made at home; `createUpdaterArtifacts` is off in the configuration, so that only a release needs the private one. Only an AppImage, and the installers on Windows, replace themselves; an RPM is left to `dnf`.
     - *GitHub Releases are where updates come from.* The app looks at `https://github.com/braden-dev/rs3-workbench/releases/latest/download/latest.json`, which GitHub redirects to the newest release that is published, never to a draft or a pre-release. `latest.json` names the packages under `/releases/download/<tag>/`. The updater can't sign in, so the repository has to be public. The workflow only drafts a release; publishing it is what tells installed copies, all at once.
     - *A home server can hand them out as well (`api/routes/releases.py`).* That is an optional mirror, and what copies up to 0.3.1 look at. For the same reason `/releases/` is open to everyone, and what it answers to is all the narrower: `latest.json`, never cached, and `<tag>/<package>`, cached for good. An address has to match one of these two patterns as it stands; nothing is cleaned up first. The file must be a regular one exactly there, so links lead nowhere. All else is the same `404`, and never the web client. Without `RS3WB_RELEASES_DIR` there is nothing.
     - *A release is checked like the app would, and announced last (`apps/desktop/scripts`).* `signatures.py` verifies a package's bytes against the key in `tauri.conf.json`, then the signature over the trusted comment, and only then reads the version in it. `collect_release.py` does that to the copies it makes and writes `latest.json`. By default all systems must be there; `--allow-partial` is for a build on one computer, and names the installer-independent `windows-x86_64` only if both Windows installers are there. `publish_homelab.py` does it all again, and accepts only the `latest.json` that belongs to exactly these packages (and an `.rpm`, which has no signature).
     - *What is published under a tag never changes.* Packages are cached for good, so a tag is written once. An attempt sends everything to hidden files of its own, which no public address can name. One script on the server then takes a lock (`.publish.lock`), compares SHA-256 sums, renames the folder to the tag, and renames the new `latest.json` over the old one. If the tag exists, it must hold the very same files, which lets an interrupted attempt be finished; otherwise nothing is touched. A failed attempt removes only its own files, under the same lock.
     - *Nothing runs while the app is replaced (`DesktopState::while_stopped`).* Once the package is verified, no switch may begin, the one under way is waited for, and the local workbench is stopped, all before the installer starts. That holds until the app has ended, so the next version finds the databases and the program free. If installing fails, the workbench is started again and, on Windows, the hidden windows come back.
     - *The app looks for updates by itself (`updating.ts`).* In both modes, at the start and every two hours, also while the game covers its window. A failure is kept for the settings and never announced, since nobody asked. The button in the top bar installs what this copy can install, and otherwise (an RPM) leads to the settings.
     - *The app notices a newer server by its build.* `GET /api/health` has `version` and `web_build`, a hash of the web client's sources that `vite.config.ts` puts into both the script and `index.html`. (A hash of `index.html` itself couldn't be in the script, whose own hash is in `index.html`.) If the server's version is higher, or the same with another build, the app looks for an update at once. The answer is checked first (`readBuild`): one that makes no sense means only that the build is unknown, since the settings, and with them the way back to local mode, have to work with any server.
4. **Pluggable Activity Modules:** One shared core engine (`Entity`, `Run` + Detour Stack, `AcquisitionResolver`, `TravelResolver`) extended by clean, isolated domain modules (`items`, `quests`, `routines`, and later `skilling`, `minigames`, `pvm`).
5. **Hexagonal LLM Architecture:** Strict `LLMPort` single-turn boundary (`complete_turn(request: TurnRequest) -> TurnResponse`, or the same turn in pieces with `complete_stream`) so models, providers, SDKs, and transports swap cleanly:
   - First-class local PC models via `OpenAICompatibleAdapter` (`llama-swap` / Qwen 4 35B-A3B, `llama.cpp`, Ollama, vLLM, LM Studio) with live `/v1/models` discovery and configurable `enable_thinking`.
   - Direct cloud APIs (`AnthropicAPIAdapter` preserving strict Anthropic tool block ordering, plus OpenAI/OpenRouter via `OpenAICompatibleAdapter`).
   - Guarded, local-only opt-in `CLISubscriptionAdapter` (`claude` only — disabled by default, fails closed; see section 5).
   - `NullLLMAdapter` so every deterministic feature runs cleanly with AI off.
6. **Incremental Wiki Freshness (No Full Re-Scrapes):** Targeted structured Bucket API sync + on-demand page caching kept fresh via MediaWiki `recentchanges` hints (watermarked, overlapped, `rcid`-deduplicated) + batched `revid` & `content_hash` verification.

### Non-Goals (MVP)
- No game-client memory reading, packet sniffing, screen capture/OCR dependency (Wayland-safe), or automated game input.
- No naive full-wiki scrape or vector database until measured query misses justify embeddings.
- No silent LLM writes or LLM-invented numbers (all facts render from SQLite/APIs, and a figure in an AI answer is shown only if the evidence it cites contains it; all LLM state edits are versioned, idempotent `ActionProposal`s).

---

## 2. Three-Plane Data Architecture & Storage Lifecycle

Two separate SQLite files under `./data/` (both in WAL mode, managed by **one** API/sync process; **no cross-file atomic commits** and **never** replacing an open DB file on disk):

- Every connection sets `foreign_keys = ON` and `busy_timeout = 5000`. Startup verifies `fts5`, and that `PRAGMA journal_mode = WAL` *returned* `wal`: SQLite reports the mode it ended up in instead of failing.
- **Single-writer serialization (`db/connection.py`):** each database has exactly one connection that writes or checkpoints, behind a process-wide lock. Readers are separate, `query_only`, and never checkpoint. An OS file lock (`db/instance_lock.py`) stops a second process from opening the same files. This is a correctness rule, not a tuning choice: SQLite before 3.51.3 (and the 3.50.7 / 3.44.6 backports) can corrupt a WAL database when two connections write or checkpoint at the same instant ([the WAL-reset bug](https://sqlite.org/wal.html#the_wal_reset_bug)), and Python often ships an older one. The linked `sqlite3.sqlite_version` is checked and logged at startup.
- **The Docker image builds a fixed SQLite** from a checksummed release, and the build fails unless Python actually loads it.
- Migrations run serialized on startup; workspace DB backs up cleanly via SQLite Online Backup API before schema upgrades.
- **`workspace.db` must remain 100% readable and resumable even when `knowledge.db` is empty, missing, or mid-sync.**

### Plane 1 & 2: `data/knowledge.db` (Disposable, Rebuildable, Transactional Stage-and-Publish)
Updated in place via transactional replacement of complete per-source row sets (only after pagination succeeds—never leaving half-populated tables):

- **Structured Bucket Catalog** (from `runescape.wiki/api.php?action=bucket`, checking JSON `"error"` even on HTTP 200, paginating by page name; see section 3):
  - `items` (`page_name`, `item_name`, `item_ids_json`, `is_members_only`, `tradeable`, `stackable`, `bankable`, `disassembleable`, `examine`, `value`, `source_hash`)
  - `recipes` (`page_name`, `sequence`, `production_output_json`, `production_main_output_json`, `uses_material_json`, `uses_tool_json`, `uses_skill_json`, `uses_facility_json`, `is_boostable_json`, `is_members_only`, `production_json`, `source_hash`)
  - `store_lines` (`page_name`, `sold_item`, `store_buy_price`, `store_currency_json`, `store_stock`, `stock_limitation`, `store_location`, `is_historical`, `is_members_only`, `store_notes`, `source_hash`)
  - `disassembly` (`page_name`, `name`, `category`, `level`, `normal_materials_json`, `special_materials_json`, `required_quantity`, `payload_json`, `source_hash`)
  - `monsters` (`page_name`, `name`, `combat_level`, `life_points`, `weakness_json`, `attack_style_json`, `is_members_only`, `source_hash`)
  - `drops` (`page_name`, `item_name`, `drop_json`, `rare_drop_table`, `source_hash`)
  - `quests` (`page_name`, `name`, `quest_id`, `official_difficulty`, `official_series`, `start_area`, `quest_type`, `subquest_of`, `is_members_only`, `official_age`, `official_timeline`, `official_nth_in_series`, `release_date`, `removal_date`, `source_hash`)
  - `quest_order` (the wiki's optimal order, parsed from *Quests/Progression guide*; one that came from the wiki is never replaced by the bundled snapshot, nor by a page that has lost more than a tenth of the quests)
  - `artefacts` (`page_name`, `name`, `culture`, `dig_site`, `excavation_hotspot`, `chronotes`, `source_hash`)
- **Parsed Guides & On-Demand Wiki Cache:**
  - `quest_quick_guides` (`quest_page`, `guide_title`, `overview_page`, `source_page_id`, `source_revid`, `content_hash`, `parser_version`, `sections_json`, `steps_json`, `subquests_json`, `fetched_at`); a guide has steps or, for a quest that is only the sum of its subquests, those
  - `wiki_pages` (`page_name`, `page_id`, `revid`, `content_hash`, `extract_text`, `sections_json`, `source_url`, `fetched_at`)
  - `wiki_articles` (whole pages for the in-app reader, already sanitised, with the `sanitiser_version` that did it; the 400 newest) and `wiki_article_redirects` (the other names they were asked for by)
  - `place_cards` (what a page says of where its subject is: spots, outlines, a picture's address and a line of text, with the `place_version` that extracted it; the 500 last used) and `place_card_redirects`
- **Curated Travel Data:**
  - `teleports` (synced from `docs/teleports.yaml`: lodestones + ~50 common RS3 teleports with unlock prerequisites, destination areas/tags, notes, and the `coords` of their landing spots). `docs/maps.json` names the wiki's 787 maps, and is read at the start.
- **Search Index:**
  - `entities_fts` (SQLite FTS5 virtual table over canonical names, aliases, item examines, quest titles, shop names, and cached section headings).
- **Live World Short-TTL Cache (`live_cache`):**
  - `(namespace, cache_key, payload_json, fetched_at, ttl_seconds)` for Voice of Seren, RS3 Prices v2 (preserving nullable `high`/`low` + independent timestamps, distinct from guide values—never defaulting missing prices to `0`), and Jagex Platform Player Data.
- **Sync Metadata (`sync_state`):**
  - Stores frozen server start timestamp, `last_rc_timestamp`, `last_rc_id`, per-bucket watermarks, `parser_version`, and last sync status/error.

### Plane 3: `data/workspace.db` (Precious User, Character & Optional Group State)
- `groups` (`id`, `name`, `mode` [`group_ironman`, `competitive_gim`, `clan_party`], `allows_item_transfer` [bool], `created_at`)
- `accounts` (`id`, `rsn`, `account_mode` [`main`, `ironman`, `hardcore_ironman`, `group_ironman`, `competitive_gim`], `is_members` [bool], `group_id` [nullable FK → `groups.id`], `skills_json`, `quests_json`, `qp`, `synced_at`, `unlocks_json`, `preferences_json`, `created_at`)
- `runs` (`id`, `owner_type` [`account` | `group` (reserved; see 1.2)], `owner_id`, `created_by_account_id`, `module_id`, `module_state_version`, `title`, `target_entity`, `parent_run_id` [same-owner FK], `status` [`active`, `paused`, `completed`, `archived`], `source_page_id`, `source_revid`, `parser_version`, `active_step_id` [stable local step ID], `state_json`, `version` [optimistic lock int], `created_at`, `updated_at`)
- `run_steps` (`id` [stable UUID], `run_id`, `step_fingerprint`, `sort_order`, `section`, `title`, `detail_json`, `checked`, `checked_at`) — **snapshotted at run creation/reconciliation so `workspace.db` resumes cleanly even if `knowledge.db` is empty or refreshed**.
- `run_pins` (`id`, `run_id`, `trigger_step_id` [nullable FK → `run_steps.id`], `text`, `resolved`, `created_at`)
- `wishlist_items` (`id`, `owner_type` [`account` | `group`], `owner_id`, `created_by_account_id`, `item_name`, `quantity`, `note`, `claimed_by_account_id` [nullable], `claimed_at`, `completed`, `version`, `created_at`)
- `routine_definitions` & `routine_completions` (scoped by `account_id`, keyed by UTC reset bucket `YYYY-MM-DD` / `YYYY-Www`)
- `llm_profiles` (`id`, `name`, `adapter_type` [`openai_compat`, `anthropic`, `cli_subscription`, `null`], `base_url`, `model`, `enable_thinking`, `extra_config_json`, `is_default`, `created_at`)
- `chat_threads` (`id`, `account_id` [FK, cascades], `run_id` [nullable, the run last on screen], `title`, `created_at`, `updated_at`) & `chat_messages` (`id`, `thread_id` [FK, cascades], `role` [`user`, `assistant`], `reply_to_id` [the question that an answer belongs to, unique, cascades], `is_pending`, `content`, `tool_events_json`, `cards_json`, `proposals_json`, `cited_json`, `error`, `created_at`): added by `0003_chat_threads.sql`. A thread belongs to one character and is private to it, also within its group.
- `proposal_executions` (PK (`actor_account_id`, `proposal_id`, `operation` [`apply`, `undo`]), `proposal_type`, `request_hash`, `result_json`, `executed_at`) — idempotent Apply/Undo, private to the character that acted. `result_json` keeps the state that was replaced (whether a step was already checked, and when; the prior cursor) and `post_apply_version`.

---

## 3. Incremental Wiki Freshness Strategy

Treat `recentchanges` as a **change hint**, not an infallible sole truth (since template/Lua edits can change rendered pages without bumping a page's `revid`):

1. **Polite Upstream Client (`adapters/wiki_http.py`):**
   - Descriptive contactable `User-Agent`, strict serial pacing (1 in-flight request per host), bounded retries with exponential backoff and `Retry-After` handling, explicit JSON error checking even on HTTP 200.
   - **Bucket pagination continues from a page name, not an offset.** Buckets have no unique row key, and rows of one wiki page tie in the sort, so offsets can repeat one and skip another. Each request restarts at the first name that may have been cut off, and takes whole groups. The rows already seen of a cut-off page must all come back, in any order. A repeated, skipping, lossy or malformed page fails the sync, and nothing of it is published.
   - **A repeated row, or two versions of one item variant, also fails the sync.** `page_name_sub` is fetched because it is all that distinguishes some variants. The exceptions are `storeline`, `dropsline` and `infobox_monster`, where the wiki itself lists hundreds of lines twice, word for word: those are published once.
   - Always support **local snapshot / fixture import** so development, tests, and offline use never require hammering `runescape.wiki`.
2. **Watermarked Incremental Sync (`sync/incremental.py`):**
   - Freeze server time before seeding; query `recentchanges` (`rcdir=older`, slight overlap window), follow all `continue` tokens, deduplicate by `rcid`, and advance watermark **only after durable commit**.
   - **A page is deleted only if the wiki says `"missing": true`.** One that an answer leaves out, or a revision without its row, fails the sync and leaves the data and watermark as they were.
   - Moved pages are re-fetched by `page_id`, whether or not the move left a redirect, and partially cached buckets follow them too.
   - Track edits, moves, and deletions via `page_id` and aliases; intersect changed titles with tracked guides, cached `wiki_pages`, and tracked Bucket pages; re-fetch only affected records.
   - For active/pinned guides or after retention gaps (>30 days offline), batch up to 50 titles per `prop=revisions&rvprop=ids|timestamp` call, compare `revid` + `content_hash`, and periodically refresh hot guides to catch template/Lua drift.
   - Reconciling a refreshed guide against an in-progress `Run` preserves checked states by matching `step_fingerprint` when unique and flags ambiguous edits for user confirmation rather than silently overwriting progress. Repeated wording is always ambiguous, never paired up by order (unless the whole list is unchanged).
   - **Confirmation covers exactly one preview.** It carries `expected_version`, `parser_version` and a `preview_hash` over the run, the guide's contents and what would be kept and lost. If the wiki or the run has changed since, the answer is `409 stale_preview` or `stale_version`, and the player looks again.
   - **A guide is validated before it is saved.** One without steps never replaces, or becomes, the cached copy.
3. **Automatic checks (`sync/scheduler.py`):** with `RS3WB_AUTO_SYNC_HOURS` above 0 (24 in Docker, off otherwise), a background task started and cancelled by the app's lifespan runs the incremental sync.
   - **When it is due follows from the recorded `last_sync`,** not from uptime, so a restart never causes a sync and one run by hand puts the next off.
   - **It never makes the first contact.** Without a watermark, which only a sync started by an administrator sets, it sends nothing.
   - It steps aside for a running sync. A failed one is retried after an hour, or the interval if that is shorter.
4. **On-demand items (`WikiSync.fetch_item`):** one item's rows, from the catalogues that aren't complete, or from all of them if the item is newer than they are. They are merged in as a scope, so a complete catalogue stays complete.
   - **What is deleted covers what is inserted.** The wiki ignores case, so asking for *NOVA* may bring all of *Nova* too. Every key in the answer is replaced as a whole.
5. **Syncs and item fetches never overlap (`WikiSync.reserve`, `_publishing`).**
   - A sync reserves the only slot before anything is awaited. `POST /api/sync/buckets` does so before it answers `202`, so an accepted download can't lose its turn to an automatic check; if the slot is taken the answer is `409`.
   - A generation number changes when a sync begins and when it ends, and is compared inside the write transaction. Item rows that were read before a sync began are discarded (`409`; in Ask, a gap), because the sync may have published newer ones and used up the change that said so. The same check stops the thread of a cancelled sync.
   - An incremental sync takes stock of what is held under the write lock, so it sees every item published before it began.
6. **Articles for the in-app reader (`GET /api/wiki/page`, `adapters/wiki_html.py`):** any signed-in principal may read one. A title or a `https://runescape.wiki/w/...` address is accepted, and only ever becomes the `page` of an `action=parse` request to the wiki.
   - **The wiki's HTML is never passed on, only rewritten.** It is parsed, and what is on the list of allowed tags, attributes and classes is written out from scratch. Scripts, styles, frames, forms, event handlers and `style` have no way through. Links to articles carry `data-wiki-page` and `data-wiki-anchor`; other links must be `http(s)`; images must come from `https://runescape.wiki` or a subdomain. Every `id` starts with `wiki-sec-`, so none can stand in for one of the app's own.
   - **The web client doesn't take the server's word for it (`features/wiki/sanitise.ts`).** The desktop app connects to servers over plain HTTP too, and its main window may do more than a server should. So the client reads the HTML with a parser that runs and loads nothing, and makes every element itself, by the same lists of tags and classes (a test compares them). An article link's address is worked out from its title. HTML from a server is never inserted as such.
   - **A saved article is served only if the current `SANITISER_VERSION` made it.** Raise that number with every change to the rules, or old copies outlive them.
   - **`recentchanges` drops what changed, under any name,** including templates' own pages and both ends of a move. A full sync drops them all. Since an edited template changes articles that aren't in the list, a copy is also fetched again after 24 hours. If the wiki can't be reached then, the old one is served, with its `fetched_at`.
   - An article that was fetched while a sync began or ended is shown but not kept, for the same reason as item rows. So is one that was asked for during a sync, but before that let go of what had changed: `_invalidations` goes up under the write lock as it does, and is compared under it too. By then there is no later revision left to compare an old one with.
   - **A slow read never undoes a newer one.** Two can be under way at once, and the first answer can be the last to be ready. Under the write lock, each looks at what was saved since it began, for the page or any title that led to it: the higher revision of a page wins, and otherwise the later request.
   - **Nor does a wiki server that is behind.** Before anything is deleted, the page is looked up by `page_id` among what is saved. If a later revision is there, it stays, the title isn't recorded as leading to it, and that revision is the answer. The web client is as careful with its own cache: an answer to another name is stored under the article's own only if nothing newer is there or on its way.
   - **In the client, the reader is part of the workspace.** On wide screens it is docked beside the work in the place of the side panel, which stays mounted but hidden (`WikiSplit`). The line in front of either is dragged to resize it, and both widths are kept in `localStorage`. On narrow ones it is a dialog, and all behind it is `inert`. Its tabs, each with a history of its own, are kept in `WikiReaderProvider`, so they outlast both a change of width and being put aside, but not a change of character.
   - **Scrolling has to be cheap.** On Linux the desktop app draws without the graphics card (`choose_display_backend`), and WebKitGTK then draws every blurred shadow in view again for each frame that anything scrolls: about 30 ms of it, against 7 ms for all the rest. So `--shadow`, for whatever stays on screen, isn't blurred. In an article only the tables that don't fit scroll by themselves (`watchTables`), and WebKit's own smooth scrolling, which there only trails behind the wheel, is off in both windows (`scrolling.rs`).
7. **Places on the map (`GET /api/places/resolve`, `adapters/wiki_places.py`):** where the subject of a page is, and this character's ways there.
   - **No HTML comes out of it,** only plain text, numbers within bounds and addresses of the wiki's own pictures, and only so many of each. Spots come from the maps on the page, from the links that open one, and from the points and outlines in `wgKartographerLiveData`. An outline around the whole world, which the wiki uses to darken all but a building, is left out.
   - `kind` says if there is no such page or several that it could be, with `choices`. A quest is where it starts, and what was removed from the game is nowhere.
   - It is cached like the articles, by the same `PageCache` and with the same care for slow reads, late servers and syncs. What was extracted by another `PLACE_VERSION` is never served. A card is good for a week, since `recentchanges` drops those of edited pages.
   - `map_version`, the date in the addresses of map tiles, is the newest that was seen on any page. One in the future isn't believed, as nothing would ever replace it.

---

## 4. Core Domain Engine & Pluggable Activity Modules

### Core Engine (`rs3_workbench/core/`)
- **`AccountPolicy`:** Pure policy derived from `(account_mode, is_members, group)`:
  - Separates **eligibility** from **ranking**!
  - `ge_policy`: `'full'` (Main), `'ironman_exceptions_only'` (Ironman/HCIM/GIM — suppresses standard GE buy routes while noting known Ironman GE exceptions like Bonds/cosmetics), `'none'`.
  - `has_transfer_group`: `bool` (`True` only when `group` exists AND `group.allows_item_transfer` is `True`).
  - `warn_dangerous`: `bool` (`True` for HCIM; keeps risk visible even when risk is `unknown`).
- **`EntityResolver`:** Exact match → normalized alias → SQLite FTS5 BM25 ranking with typed entity references (`EntityRef(kind, page_name, variant)`).
- **`RunEngine`:**
  - Enforces single owner, same-owner `parent_run_id`, and one active leaf per character in a version-checked transaction (`409 Conflict` on stale `expected_version`).
  - Pushing a detour pauses the parent at its exact `active_step_id`; popping/completing restores the parent cleanly.
  - **While a detour is open, the parent's steps and cursor are frozen:** ticking, moving the cursor and reconciling the guide are `409`, from the API and from AI proposals alike.
  - In the client, one selector (`features/run/displayedRun.ts`) decides which run is on screen, and the Run tab, the chat and item detours all use it.
- **`AcquisitionResolver` (Eligibility-First DAG):**
  - Evaluates **eligibility at every recipe depth** (`is_members`, `ge_policy`, skill & quest prerequisites, `has_transfer_group`) **before** ranking.
  - Path-local cycle detection + hard total node budget (`max_nodes`) + separate modeling of **reusable tools**, **batch yields**, and **probabilistic drops** (never turning drop rates into guaranteed kill counts).
  - **Not every drop is a fight.** The wiki's drop tables also cover rocks, trees, stalls and chests, and say what kind each row is (`drop_kind`). Combat without a monster on record is `unknown` risk, and so is a kind that isn't on the list of those without a fight (`LOOT_DROPS`, `GATHERING_SKILLS`); the rest is `none_known`, unless it is in the Wilderness. Sources marked historical are left out, and so is a drop from the very page that a curated gathering source is about.
  - **Gathering sources say where** (`locations` in `docs/gathering.yaml`), in words that `TravelResolver` finds a way to; a test checks every one.
  - Missing GE prices remain `None` (never treated as `0 gp` free routes!).
  - **Variants are exact.** A recipe for *Super restore (3)* is not a recipe for *Super restore (4)*. Potions may bridge the two with an explicit `DoseConversion` (decanting), which rounds the doses up to whole batches *before* pricing: 3 × (4) is twelve doses, so four batches of (3). It applies only to Herblore potions on the same page; jewellery charges don't convert. A mismatched variant never counts towards craft-vs-buy or a teammate's capability.
  - Ranks eligible paths by active `AccountPolicy`:
    - **Main:** Live GE instant buy/sell (showing trade age & null-safe) + craft-vs-buy comparison first, then shops, recipes, disassembly, drops.
    - **Ironman / HCIM:** Shops → Craft/Gather Tree → Disassembly → Drops (highlighting HCIM risk / unknown risk).
    - **Linked Transfer Group (GIM / CGIM):** Same self-sufficient ranking + **Teammate Capability** annotations (`teammate_can_craft`, noting transferability without assuming delivery).
- **`TravelResolver`:** Shared prerequisite checker against `docs/teleports.yaml` + `unlocks_json` + synced quests; explicitly preserves `unknown` unlocks rather than falsely claiming unavailable or unlocked.
  - **For a spot on a map it measures (`for_spot`).** The nearest comes first, whether anybody has confirmed it or not: in a straight line, which walls and water can make longer. What the character has for certain counts as 45 tiles closer than what is `unknown`, and a lodestone, or an item that never runs out, as 20 tiles closer than one that uses something up. What is `locked` comes last, and only up to two that are less than 0.75 times as far as the closest of the others. With one within 200 tiles, those beyond 300 are left out, unless fewer than three are nearer than that.
  - **What only the player knows** (`unlocks`, `GET /api/travel/unlocks`) is each `manual` key once, with its answer and whether the character's membership and quests allow it. One answer is a `PUT /api/accounts/{id}/unlocks`. Many at once, as in Settings, are a `POST` to `…/unlocks/bulk`, which says what it replaced from within the same transaction. Undo sends that back with what it `expected` to find, and any key that has another answer by then, from another tab for instance, is skipped. The client shows what is on its way on top of the last confirmed list, and never stores it there.
  - **The same square can be on several maps (`core/maps.py`).** Prifddinas is on its own and on the surface, and Anachronia is drawn in on the surface map away from where it is in the world. Distances are only given between squares that are on one map, and `coords` are answered on the map that was asked about. Underground, where there are none, it goes by the names in the text.
- **The map in the client (`features/map/`)** is the wiki's own tiles, moved with `translate3d`, below an SVG. There is no map library, and nothing new in the content security policy. Addresses are only made from a version, map, floor and zoom that can be. Squares, floors and landings that can't be are left out before anything is measured or counted, since the server can be somebody else's. The small map leaves the wheel to the panel it is in, unless `Ctrl` or `Meta` is held; a click with `Ctrl` or `Shift` is a step in or out, if the map wasn't dragged with it. And the large one is gone before a link in it opens the wiki, which couldn't be used behind a dialog.

### Pluggable Module Interface (`rs3_workbench/modules/base.py`)
```python
class ActivityModule(Protocol):
    module_id: str
    display_name: str
    description: str

    def register_routes(self, router: APIRouter) -> None: ...
    def register_tools(self, registry: ToolRegistry) -> None: ...
    def get_pulse_cards(self, ctx: RequestContext) -> list[PulseCard]: ...
```
- **V1 Modules:** `modules/items`, `modules/quests`, `modules/routines` (lean UTC daily/weekly tracker + VoS/Wildy Flash/Cache World Pulse).
- **Quest browser:** `GET /api/quests` returns the whole catalogue by default, each quest with its place in the optimal order and what is known to be in this character's way. The client fetches it once per character, then sorts and filters it itself (`features/run/quests.ts`). An unsynced character's `eligible` is `null`, never a guess. Quests that were removed from the game are left out of the catalogue, the Ask evidence and new launches; runs already started from one stay readable. A quest counts as removed by any of its names on the wiki: what was asked for, and where its overview and its quick guide lead (`QuickGuide.titles`). That is checked before a guide is saved, each time a saved one is used, and in each sync, also if the new guide has nothing to follow and the old checklist would otherwise be kept. A sync looks at a saved guide again if any of the titles it depends on has changed: those it is asked for by, whether or not there was a page, and those they led to (`_Tracked.guides`).
- **Quests that are only subquests** (Recipe for Disaster, Dimension of Disaster): their quick guide has no checklist, only links to other guides. `parse_subquests` reads those in order, and `POST /api/quests/launch` then answers `200` with a `QuestHub` instead of `201` with a `Run`. The client shows them below the quest, and each is launched by its own page like any other. A saved checklist is never replaced by such links. The page about a subquest may only redirect to the whole quest. As long as its quick guide is its own, it is still saved, refreshed and run under its own name, without the requirements of the whole (`parse_quick_guide`).
- **V2 Drop-in Modules:** `modules/skilling` (Archaeology, Necromancy, Invention), `modules/minigames`, `modules/pvm`.

---

## 5. Hexagonal LLM Architecture (`rs3_workbench/llm/`)

Clean single-turn port boundary (`LLMPort`) with all orchestration owned by `AgentOrchestrator`:

```python
class LLMPort(Protocol):
    provider_id: str
    async def complete_turn(self, request: TurnRequest) -> TurnResponse: ...
    async def complete_stream(self, request: TurnRequest) -> AsyncIterator[str | TurnResponse]: ...
    async def list_models(self) -> list[ModelInfo]: ...
    async def health(self) -> ProviderHealth: ...
```

- **`complete_stream` is `complete_turn` in pieces.** It gives text as the model writes it and, last, the same `TurnResponse`. Only that one counts. Reasoning that a local server leaves in the text goes through one filter, whether it is streamed or not; if the answer was cut off before the reasoning ended, there is no answer. `OpenAICompatibleAdapter` and `AnthropicAPIAdapter` read the provider's server-sent events; an adapter that inherits the default gives all of its text at the end.
- **Canonical DTOs (`llm/schemas.py`):** `ChatMessage`, `ToolSpec`, `ToolCall(id, name, arguments)`, `ToolResult(call_id, name, content, is_error)`, `TurnRequest(messages, tools, model, enable_thinking, deadline_s)`, `TurnResponse(text, tool_calls, stop_reason, error, usage)`, and `ActionProposal(id, proposal_type, payload, summary, account_id, expected_version)`.
- **Adapters (`llm/adapters/`):**
  1. `OpenAICompatibleAdapter` — First-class local PC support (`llama-swap` / Qwen 4 35B-A3B, `llama.cpp`, Ollama, vLLM, LM Studio) + OpenAI/OpenRouter. Probes `/v1/models`, passes `chat_template_kwargs.enable_thinking` when configured.
  2. `AnthropicAPIAdapter` — Direct Anthropic Messages API preserving exact `tool_use` / `tool_result` block ordering.
  3. `CLISubscriptionAdapter` — **Local-only, explicitly opt-in, disabled by default, and fails closed.** It refuses unless the workbench is standalone in local mode, the request comes directly from this machine, and the character is in no group (`is_shared_context`; loopback alone doesn't make a request personal). It also refuses any CLI that can't be shown to be isolated: `claude` must *document*, in its installed `--help`, every flag used, and in the entry for `--safe-mode` the plain statement that managed hooks and plugins are disabled. Silence, a qualified statement, or any other sentence about managed settings that isn't recognised counts against it. No managed settings may be installed; `codex` is always refused. Current `claude` versions state that managed hooks still apply, so they are refused. When it does run: empty temporary home and working dir, stripped env plus `CLAUDE_CODE_OAUTH_TOKEN`, single-shot stdin, tools/hooks/MCP off, capped stdout/stderr, process-group kill on timeout/cancel.
  4. `NullLLMAdapter` — Clean deterministic fallback when offline.
- **Approved destinations (`llm/destinations.py`):** the server makes provider requests from inside the home network, so base URLs, `/v1/models` discovery included, are limited to `LLM_BASE_URL`, `RS3WB_LLM_ALLOWED_URLS` and the official APIs. That list comes from the environment only, is checked again on every use, and redirects are not followed.
- **Orchestrator & Guardrails (`llm/orchestrator.py`):**
  - Owns bounded read-only tool loop (max 2 rounds, deadline enforced, Pydantic-validated tool args, authorized to the request's `account_id`).
  - **`get_item_sources` may ask the wiki, but only about an item with no local record.** Then `fetch_item` runs with a time limit, and not after a failure or while a sync is running. Only a plain name is sent. The answer still comes from `AcquisitionResolver` reading `knowledge.db`, under the account's policy; if the wiki can't help, it is "No source on record". Tools never write to `workspace.db`.
  - **`locate_place` and `read_wiki_summary` (`llm/wiki_tools.py`)** answer from what is saved, and otherwise ask the wiki. Places come from the same `PlaceResolver` as in Lookup.
  - **One answer may send the wiki two requests, and four more for one item that it turns out to have.** `PoliteClient` counts each just before it goes out (`counting_wiki_requests`), whatever comes of it:
    - The two are shared by all tools. Pages, places, another try after an error or under a shorter name, bringing an outdated copy up to date, and finding out whether an item exists all use them up. An unknown item takes both.
    - Once the wiki has confirmed that an item exists, up to four further requests, retries included, may get the rest of it: recipes, shops, disassembly and drops. They are for that item alone, and for one item per answer. So no answer sends more than six.
    - When there are none left, an outdated copy of a page will do, and an item is not saved at all rather than in part.
    - A counted request doesn't follow HTTP redirects, which would take requests of their own. It fails instead.
    - Only the AI's tools are counted. What the player opens, and syncs, are not.
  - **A card can carry `ui_data` (`llm/ui_data.py`)**, a `place`, `item` or `wiki`, for the client to draw as more than a list. The model isn't shown it: whatever it may repeat has to be among the card's facts, where figures are checked.
  - Renders numeric/factual cards from cited SQLite evidence.
  - **Grounds every figure (`llm/grounding.py`):** each number in an answer, spelled out or not, must appear in a card that its sentence cites, as the same kind of quantity (coins, level, percentage, odds, or a count of the same thing: a 14 gp price doesn't support "14 ore"). Sentences that fail, or cite a card that doesn't exist, are withheld, not just their citation, and the answer says so. If nothing is left, the deterministic cards are the answer.
  - Binds `ActionProposal` Apply to `(actor, owner scope and group_id, expected_version)`, and Undo to the `post_apply_version` that Apply returned. Clients send that stored version, never the latest one, so an edit made in between is a `409` and is not overwritten. Applying `launch_quest` is a `409` if the quest was started by hand since, which is checked in the same transaction. Undoing it archives the run, if nothing has been done in it, and goes on with the one it had paused.
- **Conversations (`llm/chat.py`, `llm/threads.py`, `api/routes/chat.py`):**
  - `GET /api/chat/threads`, `GET` and `DELETE /api/chat/threads/{thread_id}`, and `POST /api/chat/stream`, all with `account_id`. They go through `AccountDep`, so a character the principal may not use is `404`, and so is another character's thread, exactly like one that doesn't exist.
  - The stream is server-sent events: `thread` first, with the id the answer will have; then `tool_start`, `tool_done`, `card`, `text_delta`, `replace_text` and `proposal` as they happen; `error` if something went wrong; and always `done` last, with the answer as it was stored. Whatever is wrong with the request itself is an ordinary error status instead.
  - **What is streamed hasn't been checked; what is stored has.** Text is sent on as the model writes it. Once it is complete it is grounded, and if anything was withheld, `replace_text` takes the place of all of it. `done` has the last word.
  - **A question and the place for its answer are stored in one transaction, before the model is asked.** The answer is filled in later, by its id, and says which question it belongs to. So two tabs can ask at once, and nobody has to wait until a stopped answer has been kept: each question keeps its own, on screen and in what the model is told of the conversation. Until then the answer `is_pending`, and one that a crash left that way is given up when the server starts. Closing the connection cancels the model. What it had written is grounded without its last word, which may be half a figure, and stored as stopped.
  - The model is given the last three exchanges, without their citations, since those cards are gone: every figure has to come from the evidence of this answer. It is also told what is open in Lookup and who is in the group.
  - `POST /api/ask` is still there, for one question that nothing is kept of.
- **The chat in the client (`features/chat/`):**
  - It is optional (`enabled.ts`, `rs3wb.ai` in `localStorage`, on by default). When it is off, neither `/api/llm/status` nor `/api/chat/*` is asked for anything, and its code isn't even loaded.
  - `@assistant-ui/react` provides the behaviour, not the looks: composer, scrolling, copying, all as unstyled primitives on an external store, with our own state (`useChat.ts`, `conversation.ts`) as the only truth. It works with React 19 and Vite 8 as it is. It is large, so the chat is a chunk of its own: 514 kB (154 kB gzipped), next to 396 kB (123 kB) for all the rest. Without the library, that chunk would be some 350 kB smaller.
  - `react-markdown` with `remark-gfm` draws the answers. HTML in them is dropped and so are images, only `http` and `https` links are links, and those to the wiki open in the reader.
  - The conversation belongs to its component, which is remounted for another character, principal or server: that aborts the stream and drops what was on screen.
  - A server before 0.4.0 doesn't know `/api/chat/stream` and says so with `404` or `405`. The client then uses `/api/ask`, which keeps nothing.

---

## 6. Phase 1 Acceptance Gate

Phase 1 is complete when automated tests and a live local run verify the entire vertical slice end-to-end (from golden fixtures, with **AI off** AND with mocked tool-calling LLM turns):
1. Seed `knowledge.db` from golden RS3 wiki fixtures (items, recipes, shops, disassembly, drops, monsters, quest quick guide, teleports).
2. Sync/create accounts across **all 5 modes** (`main`, `ironman`, `hardcore_ironman`, `group_ironman` linked & unlinked, `competitive_gim`) + optional `clan_party` group; verify `AcquisitionResolver` eligibility & ranking differences (including `is_members`, nullable GE prices, HCIM risk visibility, cycle detection, and transfer vs non-transfer groups).
3. Launch a quest Run (snapshotting steps), check off steps, inspect an item & travel route, push a Detour sub-run, pop back to the exact quest step, and verify stale-version writes return `409 Conflict`.
4. Switch characters per client without mutating another client's active character; claim a shared Group Wishlist item concurrently and prove atomic single-winner (`409` for the loser).
5. Restart the app (reopen DBs) AND verify resumption even if `knowledge.db` is empty or upstream sync fails.
6. Verify hexagonal `llm/` adapters (`NullLLMAdapter`, `OpenAICompatibleAdapter`, `AnthropicAPIAdapter`, guarded `CLISubscriptionAdapter`), bounded tool loop, grounded figures, and idempotent `ActionProposal` apply.
7. Frontend (`apps/web`) builds cleanly (`pnpm typecheck && pnpm test && pnpm build`), backend passes `pytest` + `ruff`, and `docker-compose.yml` + standalone local launch both work cleanly.
8. With two distinct principals, neither can read, write or delete the other's characters or configure providers, and an exposed server without a principals file refuses to start. In one browser, `A → 401 → B` within 30 seconds shows B nothing of A's.
9. `apps/api/tests/blockers/` passes: one module for each blocking finding of the Phase 1 review.
