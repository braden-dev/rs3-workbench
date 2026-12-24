# RS3 Workbench — Architecture & Implementation Blueprint (Rev 2 — Post-Architecture Review)

## 1. Goals & Non-Goals

### Goals
1. **Eliminate the "5-tab loop" for RuneScape 3** across quests, item acquisition, skilling milestones, minigames/D&Ds, and daily routines.
2. **Account-Mode-Agnostic Core with Explicit Policies & Ownership:**
   - Supports multiple characters in one workspace: **Main (`main`)**, **Ironman (`ironman`)**, **Hardcore Ironman (`hardcore_ironman`)**, **Group Ironman (`group_ironman`)**, and **Competitive Group Ironman (`competitive_gim`)**.
   - **Per-client character selection (never global `is_active`):** Each client selects its active `account_id` locally and passes it explicitly on API requests and cache keys so a phone or second browser tab never hijacks a desktop session.
   - **Explicit `is_members` flag** per account (mode never implies membership).
   - **Optional `groups` layer** with explicit `allows_item_transfer: bool` (e.g. `true` for `group_ironman` / `competitive_gim`, `false` for `clan_party`). An unlinked GIM (`group_id = NULL`) stays strictly self-sufficient.
   - **Single-owner scoping:** Every Run and Wishlist item has exactly one owner (`owner_type: 'account' | 'group'`, `owner_id`), plus separate `created_by_account_id` and `claimed_by_account_id` fields. Joining a group never exposes personal runs or private wishlists; wishlist claiming is atomic (`UPDATE ... WHERE claimed_by_account_id IS NULL`) with `409 Conflict` on race.
3. **Transportable Dual-Mode Deployment:**
   - **Home-server mode (primary):** Single Docker container (`FastAPI` serving API + built React PWA, single API/sync process owning a writable `./data` volume) reachable over LAN or Tailscale from Linux (Wayland), Windows, and mobile.
   - **Standalone local mode:** Identical codebase runs locally bound to `127.0.0.1` by default with zero external services (no Postgres, Redis, or broker). Remote teammate access uses authenticated HTTPS (reverse proxy / Tailscale HTTPS — also required for remote PWA service workers). Ready for a future Tauri shell with zero UI rewrite.
4. **Pluggable Activity Modules:** One shared core engine (`Entity`, `Run` + Detour Stack, `AcquisitionResolver`, `TravelResolver`) extended by clean, isolated domain modules (`items`, `quests`, `routines`, and later `skilling`, `minigames`, `pvm`).
5. **Hexagonal LLM Architecture:** Strict `LLMPort` single-turn boundary (`complete_turn(request: TurnRequest) -> TurnResponse`) so models, providers, SDKs, and transports swap cleanly:
   - First-class local PC models via `OpenAICompatibleAdapter` (`llama-swap` / Qwen 4 35B-A3B, `llama.cpp`, Ollama, vLLM, LM Studio) with live `/v1/models` discovery and configurable `enable_thinking`.
   - Direct cloud APIs (`AnthropicAPIAdapter` preserving strict Anthropic tool block ordering, plus OpenAI/OpenRouter via `OpenAICompatibleAdapter`).
   - Guarded, local-only opt-in `CLISubscriptionAdapter` (`claude` / `codex` CLI — disabled by default, never enabled for multi-user/teammate relay, isolated env/cwd, single-shot stdin, no tools/hooks/MCP, capped streams, process-group reaping on timeout/cancel, separate Claude JSON vs Codex JSONL parsers).
   - `NullLLMAdapter` so every deterministic feature runs cleanly with AI off.
6. **Incremental Wiki Freshness (No Full Re-Scrapes):** Targeted structured Bucket API sync + on-demand page caching kept fresh via MediaWiki `recentchanges` hints (watermarked, overlapped, `rcid`-deduplicated) + batched `revid` & `content_hash` verification.

### Non-Goals (MVP)
- No game-client memory reading, packet sniffing, screen capture/OCR dependency (Wayland-safe), or automated game input.
- No naive full-wiki scrape or vector database until measured query misses justify embeddings.
- No silent LLM writes or LLM-invented numbers (all facts render from SQLite/APIs; all LLM state edits are versioned, idempotent `ActionProposal`s).

---

## 2. Three-Plane Data Architecture & Storage Lifecycle

Two separate SQLite files under `./data/` (both in WAL mode, managed by **one** API/sync process; **no cross-file atomic commits** and **never** replacing an open DB file on disk):

- Every connection executes `PRAGMA foreign_keys = ON; PRAGMA journal_mode = WAL; PRAGMA busy_timeout = 5000;` and verifies SQLite `fts5` support on startup.
- Migrations run serialized on startup; workspace DB backs up cleanly via SQLite Online Backup API before schema upgrades.
- **`workspace.db` must remain 100% readable and resumable even when `knowledge.db` is empty, missing, or mid-sync.**

### Plane 1 & 2: `data/knowledge.db` (Disposable, Rebuildable, Transactional Stage-and-Publish)
Updated in place via transactional replacement of complete per-source row sets (only after pagination succeeds—never leaving half-populated tables):

- **Structured Bucket Catalog** (from `runescape.wiki/api.php?action=bucket`, checking JSON `"error"` even on HTTP 200, paginating with ordered `limit(500).offset(...)`):
  - `items` (`page_name`, `item_name`, `item_ids_json`, `is_members_only`, `tradeable`, `stackable`, `bankable`, `disassembleable`, `examine`, `value`, `source_hash`)
  - `recipes` (`page_name`, `sequence`, `production_output_json`, `production_main_output_json`, `uses_material_json`, `uses_tool_json`, `uses_skill_json`, `uses_facility_json`, `is_boostable_json`, `is_members_only`, `production_json`, `source_hash`)
  - `store_lines` (`page_name`, `sold_item`, `store_buy_price`, `store_currency_json`, `store_stock`, `stock_limitation`, `store_location`, `is_historical`, `is_members_only`, `store_notes`, `source_hash`)
  - `disassembly` (`page_name`, `name`, `category`, `level`, `normal_materials_json`, `special_materials_json`, `required_quantity`, `payload_json`, `source_hash`)
  - `monsters` (`page_name`, `name`, `combat_level`, `life_points`, `weakness_json`, `attack_style_json`, `is_members_only`, `source_hash`)
  - `drops` (`page_name`, `item_name`, `drop_json`, `rare_drop_table`, `source_hash`)
  - `quests` (`page_name`, `name`, `quest_id`, `official_difficulty`, `official_series`, `start_area`, `quest_type`, `subquest_of`, `is_members_only`, `source_hash`)
  - `artefacts` (`page_name`, `name`, `culture`, `dig_site`, `excavation_hotspot`, `chronotes`, `source_hash`)
- **Parsed Guides & On-Demand Wiki Cache:**
  - `quest_quick_guides` (`quest_page`, `source_page_id`, `source_revid`, `content_hash`, `parser_version`, `sections_json`, `steps_json`, `fetched_at`)
  - `wiki_pages` (`page_name`, `page_id`, `revid`, `content_hash`, `extract_text`, `sections_json`, `source_url`, `fetched_at`)
- **Curated Travel Data:**
  - `teleports` (synced from `docs/teleports.yaml`: lodestones + ~50 common RS3 teleports with unlock prerequisites, destination areas/tags, and notes).
- **Search Index:**
  - `entities_fts` (SQLite FTS5 virtual table over canonical names, aliases, item examines, quest titles, shop names, and cached section headings).
- **Live World Short-TTL Cache (`live_cache`):**
  - `(namespace, cache_key, payload_json, fetched_at, ttl_seconds)` for Voice of Seren, RS3 Prices v2 (preserving nullable `high`/`low` + independent timestamps, distinct from guide values—never defaulting missing prices to `0`), and Jagex Platform Player Data.
- **Sync Metadata (`sync_state`):**
  - Stores frozen server start timestamp, `last_rc_timestamp`, `last_rc_id`, per-bucket watermarks, `parser_version`, and last sync status/error.

### Plane 3: `data/workspace.db` (Precious User, Character & Optional Group State)
- `groups` (`id`, `name`, `mode` [`group_ironman`, `competitive_gim`, `clan_party`], `allows_item_transfer` [bool], `created_at`)
- `accounts` (`id`, `rsn`, `account_mode` [`main`, `ironman`, `hardcore_ironman`, `group_ironman`, `competitive_gim`], `is_members` [bool], `group_id` [nullable FK → `groups.id`], `skills_json`, `quests_json`, `qp`, `synced_at`, `unlocks_json`, `preferences_json`, `created_at`)
- `runs` (`id`, `owner_type` [`account` | `group`], `owner_id`, `created_by_account_id`, `module_id`, `module_state_version`, `title`, `target_entity`, `parent_run_id` [same-owner FK], `status` [`active`, `paused`, `completed`, `archived`], `source_page_id`, `source_revid`, `parser_version`, `active_step_id` [stable local step ID], `state_json`, `version` [optimistic lock int], `created_at`, `updated_at`)
- `run_steps` (`id` [stable UUID], `run_id`, `step_fingerprint`, `sort_order`, `section`, `title`, `detail_json`, `checked`, `checked_at`) — **snapshotted at run creation/reconciliation so `workspace.db` resumes cleanly even if `knowledge.db` is empty or refreshed**.
- `run_pins` (`id`, `run_id`, `trigger_step_id` [nullable FK → `run_steps.id`], `text`, `resolved`, `created_at`)
- `wishlist_items` (`id`, `owner_type` [`account` | `group`], `owner_id`, `created_by_account_id`, `item_name`, `quantity`, `note`, `claimed_by_account_id` [nullable], `claimed_at`, `completed`, `version`, `created_at`)
- `routine_definitions` & `routine_completions` (scoped by `account_id`, keyed by UTC reset bucket `YYYY-MM-DD` / `YYYY-Www`)
- `llm_profiles` (`id`, `name`, `adapter_type` [`openai_compat`, `anthropic`, `cli_subscription`, `null`], `base_url`, `model`, `enable_thinking`, `extra_config_json`, `is_default`, `created_at`)
- `proposal_executions` (`idempotency_key` PK, `account_id`, `proposal_type`, `result_json`, `executed_at`) — ensures idempotent Apply/Undo.

---

## 3. Incremental Wiki Freshness Strategy

Treat `recentchanges` as a **change hint**, not an infallible sole truth (since template/Lua edits can change rendered pages without bumping a page's `revid`):

1. **Polite Upstream Client (`adapters/wiki_http.py`):**
   - Descriptive contactable `User-Agent`, strict serial pacing (1 in-flight request per host), bounded retries with exponential backoff and `Retry-After` handling, explicit JSON error checking even on HTTP 200.
   - Always support **local snapshot / fixture import** so development, tests, and offline use never require hammering `runescape.wiki`.
2. **Watermarked Incremental Sync (`sync/incremental.py`):**
   - Freeze server time before seeding; query `recentchanges` (`rcdir=older`, slight overlap window), follow all `continue` tokens, deduplicate by `rcid`, and advance watermark **only after durable commit**.
   - Track edits, moves, and deletions via `page_id` and aliases; intersect changed titles with tracked guides, cached `wiki_pages`, and tracked Bucket pages; re-fetch only affected records.
   - For active/pinned guides or after retention gaps (>30 days offline), batch up to 50 titles per `prop=revisions&rvprop=ids|timestamp` call, compare `revid` + `content_hash`, and periodically refresh hot guides to catch template/Lua drift.
   - Reconciling a refreshed guide against an in-progress `Run` preserves checked states by matching `step_fingerprint` when unique and flags ambiguous edits for user confirmation rather than silently overwriting progress.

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
- **`AcquisitionResolver` (Eligibility-First DAG):**
  - Evaluates **eligibility at every recipe depth** (`is_members`, `ge_policy`, skill & quest prerequisites, `has_transfer_group`) **before** ranking.
  - Path-local cycle detection + hard total node budget (`max_nodes`) + separate modeling of **reusable tools**, **batch yields**, and **probabilistic drops** (never turning drop rates into guaranteed kill counts).
  - Missing GE prices remain `None` (never treated as `0 gp` free routes!).
  - Ranks eligible paths by active `AccountPolicy`:
    - **Main:** Live GE instant buy/sell (showing trade age & null-safe) + craft-vs-buy comparison first, then shops, recipes, disassembly, drops.
    - **Ironman / HCIM:** Shops → Craft/Gather Tree → Disassembly → Drops (highlighting HCIM risk / unknown risk).
    - **Linked Transfer Group (GIM / CGIM):** Same self-sufficient ranking + **Teammate Capability** annotations (`teammate_can_craft`, noting transferability without assuming delivery).
- **`TravelResolver`:** Shared prerequisite checker against `docs/teleports.yaml` + `unlocks_json` + synced quests; explicitly preserves `unknown` unlocks rather than falsely claiming unavailable or unlocked.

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
- **V2 Drop-in Modules:** `modules/skilling` (Archaeology, Necromancy, Invention), `modules/minigames`, `modules/pvm`.

---

## 5. Hexagonal LLM Architecture (`rs3_workbench/llm/`)

Clean single-turn port boundary (`LLMPort`) with all orchestration owned by `AgentOrchestrator`:

```python
class LLMPort(Protocol):
    provider_id: str
    async def complete_turn(self, request: TurnRequest) -> TurnResponse: ...
    async def list_models(self) -> list[ModelInfo]: ...
    async def health(self) -> ProviderHealth: ...
```

- **Canonical DTOs (`llm/schemas.py`):** `ChatMessage`, `ToolSpec`, `ToolCall(id, name, arguments)`, `ToolResult(call_id, name, content, is_error)`, `TurnRequest(messages, tools, model, enable_thinking, deadline_s)`, `TurnResponse(text, tool_calls, stop_reason, error, usage)`, and `ActionProposal(id, proposal_type, payload, summary, account_id, expected_version)`.
- **Adapters (`llm/adapters/`):**
  1. `OpenAICompatibleAdapter` — First-class local PC support (`llama-swap` / Qwen 4 35B-A3B, `llama.cpp`, Ollama, vLLM, LM Studio) + OpenAI/OpenRouter. Probes `/v1/models`, passes `chat_template_kwargs.enable_thinking` when configured.
  2. `AnthropicAPIAdapter` — Direct Anthropic Messages API preserving exact `tool_use` / `tool_result` block ordering.
  3. `CLISubscriptionAdapter` — **Local-only, explicitly opt-in, disabled by default** (refuses to execute if `allow_local_cli_adapter` is false or request is a shared-server teammate relay). Single-shot stdin, isolated temp working dir & stripped env, tools/hooks/MCP disabled, capped stdout/stderr, process-group kill on timeout/cancel, separate parsers for Claude JSON vs Codex JSONL.
  4. `NullLLMAdapter` — Clean deterministic fallback when offline.
- **Orchestrator & Guardrails (`llm/orchestrator.py`):**
  - Owns bounded read-only tool loop (max 2 rounds, deadline enforced, Pydantic-validated tool args, authorized to the request's `account_id`).
  - Renders numeric/factual cards from cited SQLite evidence; binds `ActionProposal` Apply/Undo to `(account_id, owner scope, expected_version, idempotency_key)`.

---

## 6. Phase 1 Acceptance Gate

Phase 1 is complete when automated tests and a live local run verify the entire vertical slice end-to-end (from golden fixtures, with **AI off** AND with mocked tool-calling LLM turns):
1. Seed `knowledge.db` from golden RS3 wiki fixtures (items, recipes, shops, disassembly, drops, monsters, quest quick guide, teleports).
2. Sync/create accounts across **all 5 modes** (`main`, `ironman`, `hardcore_ironman`, `group_ironman` linked & unlinked, `competitive_gim`) + optional `clan_party` group; verify `AcquisitionResolver` eligibility & ranking differences (including `is_members`, nullable GE prices, HCIM risk visibility, cycle detection, and transfer vs non-transfer groups).
3. Launch a quest Run (snapshotting steps), check off steps, inspect an item & travel route, push a Detour sub-run, pop back to the exact quest step, and verify stale-version writes return `409 Conflict`.
4. Switch characters per client without mutating another client's active character; claim a shared Group Wishlist item concurrently and prove atomic single-winner (`409` for the loser).
5. Restart the app (reopen DBs) AND verify resumption even if `knowledge.db` is empty or upstream sync fails.
6. Verify hexagonal `llm/` adapters (`NullLLMAdapter`, `OpenAICompatibleAdapter`, `AnthropicAPIAdapter`, guarded `CLISubscriptionAdapter`), bounded tool loop, and idempotent `ActionProposal` apply.
7. Frontend (`apps/web`) builds cleanly (`pnpm typecheck && pnpm build`), backend passes `pytest` + `ruff`, and `docker-compose.yml` + standalone local launch both work cleanly.
