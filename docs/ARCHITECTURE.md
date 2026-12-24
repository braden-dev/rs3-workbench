# RS3 Workbench — Architecture & Implementation Blueprint

## 1. Goals & Non-Goals

### Goals
1. **Eliminate the "5-tab loop" for RuneScape 3** across quests, item acquisition, skilling milestones, minigames/D&Ds, and daily routines.
2. **Account-Mode-Agnostic Core with First-Class Account Policies:**
   - Supports multiple characters in one workspace: **Main**, **Ironman**, **Hardcore Ironman (HCIM)**, and **Group Ironman (GIM / CGIM)**.
   - Core engines adapt via an explicit `AccountPolicy` (`can_use_ge`, `has_group`, `warn_dangerous`) rather than hardcoding a single play mode:
     - **Main:** Leads with live GE buy/sell prices & craft-vs-buy comparisons while still surfacing cheaper shops, recipes, disassembly, and drops.
     - **Ironman / HCIM:** Suppresses GE buy routes, ranks Shops → Craft/Gather Trees → Disassembly → Drops, and surfaces safety/Wilderness caveats for HCIM.
     - **Group Ironman (optional Group layer):** Layers teammate capability checks (*"You're 68 Smithing, Teammate Alex is 82"*) and a shared Group Wishlist cleanly on top of the exact same core primitives.
3. **Transportable Dual-Mode Deployment:**
   - **Home-server mode (primary):** Single Docker container (`FastAPI` serving API + built React PWA, mounted SQLite data volume) reachable over LAN or Tailscale from Linux (Wayland), Windows, and mobile.
   - **Standalone local mode:** Identical codebase runs locally with zero external services (no Postgres, Redis, or task broker—just Python + SQLite WAL). Ready for a future Tauri desktop shell with zero UI rewrite.
4. **Pluggable Activity Modules:** One shared core engine (`Entity`, `Run` + Detour Stack, `AcquisitionResolver`, `TravelResolver`) extended by clean, isolated domain modules (`quests`, `items`, `routines`, and later `skilling`, `minigames`, `pvm`).
5. **Hexagonal LLM Architecture:** Clean `LLMPort` boundary so models, providers, SDKs, and transports can be swapped in config/UI:
   - First-class local PC models via OpenAI-compatible HTTP (`llama-swap` / Qwen 4 35B-A3B, `llama.cpp`, Ollama, vLLM, LM Studio) with live `/v1/models` discovery and `enable_thinking` toggle.
   - Direct cloud APIs (Anthropic, OpenAI, OpenRouter).
   - Optional official local CLI subscription adapters (`claude` CLI / `codex` CLI via safe subprocess invocation reusing the user's already-authenticated local session—never scraping or spoofing tokens).
   - `NullLLMAdapter` so the entire deterministic workbench runs cleanly at <100 ms when AI is off or unreachable.
6. **Incremental Wiki Freshness (No Full Re-Scrapes):** Targeted structured Bucket API sync + on-demand page caching kept fresh via MediaWiki `recentchanges` watermarks and batched `revid` / `content_hash` checks.

### Non-Goals (MVP)
- No game-client memory reading, packet sniffing, screen capture/OCR dependency (Wayland-safe by design), or automated game input.
- No naive full-wiki scrape or vector database until real query misses justify embeddings.
- No silent LLM mutations of user state or LLM-invented numbers (all facts come from SQLite/APIs; all LLM state edits are typed `ActionProposal`s).

---

## 2. Three-Plane Data Architecture (Dual SQLite Files)

Separate data by lifecycle into **two SQLite files** (both in WAL mode) under `./data/`:

### Plane 1 & 2: `data/knowledge.db` (Disposable, Rebuildable, Versioned)
Can be rebuilt or atomically swapped without ever risking user progress.

- **Structured Bucket Catalog** (synced politely from `runescape.wiki/api.php?action=bucket`):
  - `items` (`Bucket:Infobox item` — `page_name`, `item_name`, `item_id` JSON list, `is_members_only`, `tradeable`, `stackable`, `bankable`, `disassembleable`, `examine`, `value`)
  - `recipes` (`Bucket:Recipe` — `page_name`, `sequence`, `production_output`, `production_main_output`, `uses_material`, `uses_tool`, `uses_skill`, `uses_facility`, `is_boostable`, `production_json`)
  - `store_lines` (`Bucket:Storeline` — `page_name` [shop], `sold_item`, `store_buy_price`, `store_currency`, `store_stock`, `stock_limitation`, `store_location`, `is_historical`, `is_members_only`, `store_notes`)
  - `disassembly` (`Bucket:Disassembly` — `page_name`, `name`, `category`, `level`, `normal_materials`, `special_materials`, `required_quantity`, `json`)
  - `monsters` (`Bucket:Infobox monster` — `page_name`, `name`, `combat_level`, `life_points`, `weakness`, `attack_style`, `is_members_only`)
  - `drops` (`Bucket:Dropsline` — `page_name` [monster], `item_name`, `drop_json`, `rare_drop_table`)
  - `quests` (`Bucket:Infobox quest` — `page_name`, `name`, `id`, `official_difficulty`, `official_series`, `start_area`, `quest_type`, `subquest_of`, `is_members_only`)
  - `artefacts` (`Bucket:Infobox artefact` — `page_name`, `name`, `culture`, `dig_site`, `excavation_hotspot`, `chronotes`)
- **Parsed Guides & On-Demand Wiki Cache:**
  - `quest_quick_guides` (`quest_page`, `source_page_id`, `source_revid`, `content_hash`, `parser_version`, `sections_json`, `steps_json`, `fetched_at`)
  - `wiki_pages` (on-demand cached pages for long-tail guides/minigames/bosses: `page_name`, `page_id`, `revid`, `content_hash`, `extract_text`, `sections_json`, `source_url`, `fetched_at`)
- **Curated Travel Data:**
  - `teleports` (loaded from version-controlled `docs/teleports.yaml`: lodestones + ~50 common RS3 teleports with unlock prerequisites, destination area/tags, and notes).
- **Search Index:**
  - `entities_fts` (SQLite FTS5 virtual table over canonical entity names, aliases, item examines, quest titles, shop names, and cached section headings).
- **Live World Short-TTL Cache (`live_cache` table):**
  - Keyed by `(namespace, key)` with `payload_json`, `fetched_at`, `ttl_seconds` for Voice of Seren, RS3 Prices v2, and Jagex Platform Player Data responses.
- **Sync Metadata (`sync_state` table):**
  - Stores `last_rc_timestamp`, `last_rc_id`, per-bucket sync timestamps, row counts, and `parser_version`.

### Plane 3: `data/workspace.db` (Precious User, Character & Optional Group State)
Small, cleanly migrated with Alembic, backed up independently.

- `accounts` (`id`, `rsn`, `account_mode` [`main`, `ironman`, `hardcore_ironman`, `group_ironman`, `competitive_gim`], `group_id` [nullable FK → `groups.id`], `is_active`, `skills_json`, `quests_json`, `qp`, `synced_at`, `unlocks_json` [lodestones, fairy rings, spirit trees, key teleports], `preferences_json`)
- `groups` (`id`, `name`, `mode` [`group_ironman`, `competitive_gim`, `clan_party`], `created_at`) — optional! Any solo Main or Ironman has `group_id = NULL`; GIM accounts (or friends doing group PvM!) link to a shared `group_id`.
- `runs` (`id`, `account_id`, `group_id` [optional shared run], `module_id`, `title`, `target_entity`, `parent_run_id` [for Detour Stack], `status` [`active`, `paused`, `completed`, `archived`], `state_json`, `created_at`, `updated_at`)
- `run_steps` (`id`, `run_id`, `step_fingerprint`, `sort_order`, `section`, `title`, `detail_json`, `checked`, `checked_at`)
- `run_pins` (`id`, `run_id`, `trigger_step_fingerprint`, `text`, `resolved`, `created_at`)
- `wishlist_items` (`id`, `account_id`, `group_id` [nullable — personal shopping/goal list when solo, shared Group Wishlist when linked to a group], `item_name`, `quantity`, `note`, `requested_by`, `claimed_by`, `completed`, `created_at`)
- `routine_definitions` & `routine_completions` (scoped by `account_id`, daily/weekly shop runs & D&Ds keyed by UTC reset bucket `YYYY-MM-DD` or `YYYY-Www`)
- `llm_profiles` (configured provider adapters, active model, endpoint URL, `enable_thinking` preference; secrets loaded via env vars or local untracked config, never committed)

---

## 3. Incremental Wiki Freshness Strategy

We **do not** blindly scrape or re-download all ~96,000 RS3 wiki articles:

1. **Polite Upstream Client (`adapters/wiki_http.py`):**
   - Descriptive `User-Agent` (`rs3-workbench/<version> (personal RS3 companion)`).
   - Strict concurrency limit (1 in-flight request per host), polite pacing, exponential backoff on `429`/`503`, `Retry-After` support, and conditional headers where supported.
2. **Initial Seed (Targeted, Not Full-Wiki):**
   - Pull only structured **Bucket** tables needed for gameplay resolution (`infobox_item`, `recipe`, `storeline`, `disassembly`, `infobox_quest`, `infobox_monster`, `dropsline`, `infobox_artefact`) plus on-demand (or optional batch) **quest quick guides** (~374 pages, ~1.7 MB total).
   - Allow importing a user-supplied JSON/SQLite snapshot or single-page fetch if an upstream endpoint is temporarily rate-limited.
3. **Lightweight Incremental Updates (`sync/incremental.py`):**
   - **Step A — `recentchanges` Watermark:** Query `action=query&list=recentchanges&rcnamespace=0&rcstart=<now>&rcend=<last_rc_timestamp>&rcprop=title|ids|timestamp`. Collect the set of edited titles since the last sync.
   - **Step B — Intersect & Update Only What Changed:** Intersect edited titles with our tracked quick guides, cached `wiki_pages`, and tracked Bucket source pages. Only re-fetch those specific pages (typically 0–30 pages/day instead of 96,000!).
   - **Step C — Batched `revid` Verification:** For any active/pinned Run or cached page not covered by the RC window (e.g. server was offline >30 days), batch up to 50 titles in one `action=query&prop=revisions&rvprop=ids|timestamp` call, compare `revid` against `source_revid`, and skip unchanged pages.
   - **Step D — Template/Lua Drift Guard:** Compare SHA-256 `content_hash` of parsed output when re-fetching; re-anchor user progress via `step_fingerprint` so checking off steps survives minor wiki edits.

---

## 4. Core Domain Engine & Pluggable Activity Modules

### Core Engine (`rs3_workbench/core/`)
- **`AccountPolicy`:** Pure domain policy derived from `account_mode` (`can_use_ge`, `has_group`, `warn_dangerous`, `prefer_self_sufficient`), injected into resolvers and UI so zero business logic hardcodes a single account mode.
- **`EntityResolver`:** Exact match → normalized alias → SQLite FTS5 BM25 ranking. Never confuses OSRS vs RS3 or retired/historical shop entries (`is_historical = true` excluded by default).
- **`RunEngine`:** Manages the active `Run` and **Detour Stack** (`parent_run_id`). Pushing a detour pauses the parent at its exact step; completing/popping restores the parent cleanly.
- **`AcquisitionResolver` (Policy-Driven DAG):**
  - Input: `item_name`, `quantity`, `AccountContext` (active account's policy, skills, quests, unlocks + optional group teammates).
  - Evaluates all valid acquisition paths (`ge_buy`, `shop`, `recipe` [recursively expandable with cycle detection, depth cap, quantity aggregation], `disassembly`, `monster_drop`, and `teammate_capability` when `account.group_id` is set).
  - **Policy-driven ranking:**
    - **Main:** Ranks live GE instant buy/sell & craft-vs-buy value at the top, followed by cheaper shops, recipes, disassembly, and drops.
    - **Ironman / HCIM:** Filters out `ge_buy`, ranks Shops → Craft/Gather → Disassembly → Drops (tagging Wilderness/dangerous sources for HCIM).
    - **Group Ironman:** Same self-sufficient ranking plus **Teammate Capability** badges/options when a group member has the required level or quest unlock.
- **`TravelResolver`:** Matches destination tags/area against `docs/teleports.yaml` filtered by `unlocks_json` and synced quest completions; returns best unlocked route, fallback, and one locked faster upgrade hint.

### Pluggable Module Interface (`rs3_workbench/modules/base.py`)
```python
class ActivityModule(Protocol):
    module_id: str
    display_name: str
    description: str

    def register_routes(self, router: APIRouter) -> None: ...
    def register_tools(self, registry: ToolRegistry) -> None: ...
    def get_pulse_cards(self, ctx: WorkspaceContext) -> list[PulseCard]: ...
```
- **V1 Modules:**
  - `modules/items`: Universal Account-Aware Acquisition Inspector + recursive tree + Personal/Group Wishlist.
  - `modules/quests`: On-demand & cached RS3 Quick Guide parser (checklist steps, dialogue numbers, section requirements, Account-Aware Prep compiler, lookahead, and Run launcher).
  - `modules/routines`: Daily/Weekly shop runs & D&Ds (UTC reset keys) + Live World Pulse (Voice of Seren, deterministic Wilderness Flash Event & Guthixian Cache UTC countdowns).
- **V2 Drop-in Modules:** `modules/skilling` (Archaeology artefacts/materials, Necromancy rituals, Invention), `modules/minigames` (on-demand cheat cards), `modules/pvm` (Slayer & group bossing prep).

---

## 5. Hexagonal LLM Architecture (`rs3_workbench/llm/`)

Strict port-and-adapter separation so zero provider SDKs leak outside `llm/adapters/`:

```text
Domain / Modules / API
        │
        ▼
  AgentOrchestrator  ──►  ToolRegistry (read-only SQLite + Wiki tools)
        │
        ▼  (depends ONLY on LLMPort Protocol + canonical DTOs)
   ProviderRegistry
     ├── OpenAICompatibleAdapter  (llama-swap / Qwen 4 35B-A3B, llama.cpp, Ollama, vLLM, OpenAI, OpenRouter)
     ├── AnthropicAPIAdapter      (Direct Anthropic Messages API)
     ├── CLISubscriptionAdapter   (Optional: official local `claude` / `codex` CLI via safe subprocess_exec)
     └── NullLLMAdapter           (Clean deterministic-only fallback when offline)
```

### Guardrails
- **Read-only tool execution:** Max 2 tool rounds on the fast path; all tool arguments validated via Pydantic; no arbitrary SQL or external URLs from untrusted wiki text.
- **Typed `ActionProposal`:** When the model suggests pinning a reminder, pushing a detour, jumping to a step, or adding a wishlist item, it emits a validated `ActionProposal` returned alongside its text answer. The UI renders a 1-click Apply button (with Undo).
- **Compact Context Packaging:** Keep prompts compact (~800–1,200 tokens: stable system instructions + active account policy/mode + active Run step/lookahead + compact stats delta + retrieved SQLite facts) with `enable_thinking=false` by default for fast local Qwen replies.
- **CLI Subscription Adapter Safety:** Disabled by default; explicitly opt-in via config. Invokes `claude` or `codex` strictly via `asyncio.create_subprocess_exec` with fixed argument arrays (never `shell=True`), configurable timeout, read-only prompt framing, and no credential extraction or token spoofing.

---

## 6. Monorepo Structure & Tech Stack

```text
rs3-workbench/
├── apps/
│   ├── api/                        # Python 3.12+ (uv), FastAPI, Pydantic v2, SQLite WAL + FTS5
│   │   ├── pyproject.toml
│   │   ├── rs3_workbench/
│   │   │   ├── main.py             # App factory, static SPA serving, dual-mode entrypoint
│   │   │   ├── config.py           # Pydantic Settings (env + local config)
│   │   │   ├── db/                 # knowledge.db & workspace.db connections + migrations
│   │   │   ├── adapters/           # wiki_http, wiki_bucket, wiki_pages, jagex_platform, weird_gloop
│   │   │   ├── sync/               # targeted Bucket sync + incremental recentchanges/revid engine
│   │   │   ├── core/               # policy, entities, runs, acquisition, travel
│   │   │   ├── llm/                # ports, schemas, registry, tool_registry, orchestrator, adapters/
│   │   │   └── modules/            # base, items/, quests/, routines/
│   │   └── tests/                  # pytest + golden wiki fixtures + deterministic planner & LLM tests
│   └── web/                        # React 19 + TypeScript + Vite + TanStack Query (PWA)
│       ├── package.json
│       └── src/
├── docs/
│   ├── ARCHITECTURE.md
│   └── teleports.yaml              # Curated RS3 lodestones + common teleports
├── docker-compose.yml              # Home-server 1-command deployment
├── Dockerfile                      # Multi-stage build (web static + FastAPI runtime)
└── README.md
```

---

## 7. Phased Delivery Plan

- **Phase 1 (Foundation & Core Vertical Slice):**
  - Repo scaffolding (`apps/api`, `apps/web`, `Dockerfile`, `docker-compose.yml`, `docs/teleports.yaml`).
  - Dual SQLite (`knowledge.db` + `workspace.db`) schema + migrations + FTS5 search.
  - Verified adapters (`JagexPlatformAdapter`, `WikiBucketAdapter`, `WikiPageAdapter`, `WeirdGloopAdapter`) + `recentchanges`/batched-`revid` incremental sync engine.
  - Core engines (`AccountPolicy` for Main/Ironman/HCIM/GIM + optional `Group` layer, `RunEngine` with Detour Stack, policy-driven `AcquisitionResolver`, `TravelResolver`).
  - Hexagonal `llm/` subsystem (`LLMPort`, `ProviderRegistry`, `OpenAICompatibleAdapter`, `AnthropicAPIAdapter`, `CLISubscriptionAdapter`, `NullLLMAdapter`, read-only `ToolRegistry`, `ActionProposal`).
  - V1 Pluggable Modules (`items`, `quests`, `routines`) + working thin React PWA frontend (with account/mode switcher!) + full `pytest` + typecheck/build verification.
- **Phase 2 (Daily Driver):** Full 374 quick-guide sync + offline Qwen step-tagging, richer Archaeology/Necromancy/Invention calculators, Travelling Merchant & Wildy Flash Event polish, optional Tauri desktop packaging.
- **Phase 3 (Expansion):** `modules/skilling`, `modules/minigames`, `modules/pvm`, and Official RS3 Plugin Hub read-only state sensor.
