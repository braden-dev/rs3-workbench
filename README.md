# RS3 Workbench

A cross-platform (Linux Wayland, Windows, mobile PWA) companion workbench for **RuneScape 3** across **all account types** (Main, Ironman, Hardcore Ironman, and Group Ironman), combining structured `runescape.wiki` data, Jagex Platform API character sync, and a swappable local/cloud LLM copilot.

## Key Ideas

- **One stateful workspace instead of 5 browser tabs:** Active Runs, a resumable Detour Stack, inline "Get" acquisition cards, "Go" teleport cards, and live World Pulse / daily routines.
- **Account-mode-aware (with first-class GIM niceties):** Switch effortlessly between Main, Ironman, HCIM, and Group Ironman characters. Mains see GE instant buy/sell & craft-vs-buy insights first; Ironmen get ranked shop/craft/disassembly/drop trees; Group Ironman accounts layer on teammate capability checks (*"Teammate has 82 Smithing"*) and a shared Group Wishlist.
- **Dual-mode transportability:** Runs as a single Docker container on a home server (syncing across Linux, Windows, and teammates) **or** standalone locally with zero external databases or brokers.
- **Pluggable activity modules:** Shared core primitives (`Entity`, `Run`, `AcquisitionResolver`, `TravelResolver`) extended by self-contained modules (`quests`, `items`, `routines`, and later `skilling`, `minigames`, `pvm`).
- **Hexagonal LLM architecture:** Clean `LLMPort` boundary supporting local OpenAI-compatible servers (`llama-swap` / Qwen 4 35B-A3B, `llama.cpp`, Ollama, LM Studio), cloud APIs (Anthropic, OpenAI, OpenRouter), optional authenticated local CLI adapters (`claude` / `codex`), and a `NullLLMAdapter` fallback so every deterministic feature works with AI off.
- **Incremental wiki freshness:** Structured Bucket API sync + on-demand page caching updated via MediaWiki `recentchanges` watermarks and batched revision-ID checks—never blindly re-downloading the entire wiki.

See [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) for the full design.
