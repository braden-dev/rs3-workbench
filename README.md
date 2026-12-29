# RS3 Workbench

A cross-platform (Linux Wayland, Windows, mobile PWA) companion workbench for **RuneScape 3** across **all account types** (Main, Ironman, Hardcore Ironman, and Group Ironman), combining structured `runescape.wiki` data, Jagex Platform API character sync, and a swappable local/cloud LLM copilot.

## Key Ideas

- **Open any quest freely.** Preview its checklist and supplies, even after completing it in RuneScape. Tick a step, choose **I’m here**, pin a reminder or click **Track quest** to save your place in **My quests**. Switch between guides and custom checklists at any time. Open a prerequisite and keep working on either quest.
- **Keep your place.** Use **Mark earlier steps done** when starting partway through. **Finish guide** closes a checklist. **Stop tracking** archives it with all its notes and ticks. Select **Undo** or find it under **Archived** to bring it back.
- **Account-mode-aware (with first-class GIM niceties):** Switch effortlessly between Main, Ironman, HCIM, and Group Ironman characters. Mains see GE instant buy/sell & craft-vs-buy insights first; Ironmen get ranked shop/craft/disassembly/drop trees; Group Ironman accounts layer on teammate capability checks (*"Teammate has 82 Smithing"*) and a shared Group Wishlist.
- **Dual-mode transportability:** Runs as a single Docker container on a home server (syncing across Linux, Windows, and teammates) **or** standalone locally with zero external databases or brokers. The desktop app does both: it runs its own workbench, or connects to the one on your server.
- **The wiki, inside the app:** Links to the RuneScape Wiki open the article next to what you are doing, with Back, Forward and a table of contents. Drag the line between them to resize. A middle click, or `Ctrl`+click, opens a tab of its own, up to eight. **Lookup & AI** or `Esc` puts the wiki aside, **Wiki (2)** brings its tabs back, and **Live wiki** opens the real page. Drag or zoom a map inside an article and use **Directions / Lookup** to find a way there.
- **Where it is, and the way there:** People, buildings, shops, quest starts and rocks open in **Lookup** with their picture and a map of the game to drag and zoom: **Building** shows the very spot, **Route** the way from the best teleport this character has. `Ctrl`+scroll zooms at the pointer, `Ctrl`+click and `Shift`+click zoom in and out there. `⤢` makes it large, with every teleport nearby to compare. **Directions** switches the way there off and on again, for when you are in town already. Drag the edge of the side panel to make it and its map wider; a double-click resets it.
- **Skilling** covers all 29 skills. Sort by level or filter for ready quest XP, then pick a skill to see training guides, useful unlocks and quests you can do now. Choice lamps have their own list. Use **I have this** or **Don't have** to record unlocks that character sync can’t check. Farming shows crops, while Mining, Fishing and Archaeology show spots with map links, nearby teleports and Wilderness warnings. **Sync stats** personalizes the suggestions. **Sync Wiki Data** in Settings fills in the rewards and resources.
- **Track XP and goals.** Right-click a skill or use **+ Add goal** for a level or XP target. Hover or focus a skill to check XP remaining and the estimated time at your recent pace. **XP over time** shows changes from synced stats, from hourly gains to monthly totals. Pick a skill from **Top gains** to chart it. Home servers refresh characters hourly by default. Standalone players can use **Sync stats**.
- **Return to what you were doing.** Use the header arrows, mouse side buttons or Alt + ← / → to revisit tabs, guides, skills, items and quest searches. Switching characters resets this trail.
- **Every way to get an item, for this character:** free spawns on the ground, shops, crops, rocks, fishing spots, recipes and drops, best first. Each says where it is and which teleport ends nearest, and opens on the map. What still needs a quest or a level is listed below that under **Needs unlocks**, with what is missing. A shop in a town that a quest opens is never suggested before you can get in.
- **What you have unlocked:** Jagex doesn't publish which lodestones are active or which travel items you own. **Settings → Lodestones & Travel Unlocks** marks every lodestone this character can have in one click, and **I have this** next to any unconfirmed teleport does it for that one. Until then they are still suggested if they are close, marked **Unconfirmed**.
- **An AI copilot, if you want one:** Ask about anything on screen. The answer appears while it is being written, with what it looked up below it: a map and the way there, the best source of an item, a wiki page that opens in the app. It searches the wiki and reads the parts that matter, and it knows your levels, your quests and whom your account may trade with, so it can tell what you can do already. Select a highlighted item or place in an answer to open Lookup, or a quest to open its guide. **Stop** ends it, and earlier chats are kept for each character. What it suggests, such as starting a quest or adding to the wishlist, happens only when you click **Apply**, and **Undo** takes it back. Figures are checked against the facts it was given once the answer is complete, so it can still change then. **Settings → AI Assistant → Show AI Assistant** turns it off, on this device only: the app then asks nothing of the AI. All else works the same without it.
- **One side panel, as tall as the window:** **Lookup** and **Ask AI** are its two tabs, and each stays as you left it while you look at the other. The button next to them puts the panel away, so that your quests, skills, items or routines have the full width. The same button at the end of the top bar brings it back, and so does clicking anything that opens in Lookup.
- **Pluggable activity modules:** Shared core primitives (`Entity`, `Run`, `AcquisitionResolver`, `TravelResolver`) extended by self-contained modules (`quests`, `skilling`, `items`, `routines`, and later `minigames`, `pvm`).
- **Hexagonal LLM architecture:** Clean `LLMPort` boundary supporting local OpenAI-compatible servers (`llama-swap` / Qwen 4 35B-A3B, `llama.cpp`, Ollama, LM Studio), cloud APIs (Anthropic, OpenAI, OpenRouter), an optional, fail-closed local `claude` CLI adapter, and a `NullLLMAdapter` fallback so every deterministic feature works with AI off.
- **Incremental wiki freshness:** Structured Bucket API sync + on-demand page caching updated via MediaWiki `recentchanges` watermarks and batched revision-ID checks—never blindly re-downloading the entire wiki.

See [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) for the full design.

## Notes & Goal Plans

Choose **Notes → + New note** for a private Markdown note, or **Plan from quest / milestone** to start with saved requirements. **Save to note…** adds a step from a quest, skill, milestone, item or Wiki page. Pin plans you use often. **Do next** skips locked steps. Character sync updates quest and skill progress. Each skill step has its own level or XP target. **Set skill goal** copies that target to Skilling.

Type `[[` to search locally. Try `[[quest:Chef's Assistant]]`, `[[skill:Cooking]]`, `[[item:Bucket of milk]]`, `[[place:Varrock]]` or `[[wiki:Cooking]]`. Pick a note to insert its permanent ID as `[[note:<id>|Title]]`. **Mentioned in** shows the notes that link here. A sub-note with steps completes when all its steps do. Check empty sub-notes and ordinary tasks yourself. Item steps stay manual until you choose **+ Wishlist**.

Notes belong to one character, including on Group Ironman. When you use Ask AI, the configured provider can read relevant notes for this character, including archived ones. Review proposed changes before choosing **Apply**. **Undo** protects later edits. Workspace migration `0008` adds these tables automatically and leaves existing quest checklists alone.

## Desktop app

For Linux (`.rpm`, `.AppImage`) and Windows (`.exe` installer, `.msi`). It needs no Python, Docker or
terminal. Get a package from the [newest release](https://github.com/braden-dev/rs3-workbench/releases/latest), or
[build it](#building-the-desktop-app).

```sh
sudo dnf install ./RS3-Workbench-0.11.0-1.x86_64.rpm                            # Fedora
chmod +x RS3*.AppImage && ./RS3-Workbench_0.11.0_amd64.AppImage                 # any other Linux
```

On Windows, run `RS3-Workbench_0.11.0_x64-setup.exe`. It has no certificate that Windows knows, so
SmartScreen warns you the first time: **More info**, then **Run anyway**.

It has two modes. Switch under **Settings › Desktop & Connection**, or with the connection
button in the top bar:

- **Run locally (standalone)** is what it starts with. The app runs its own workbench, which only this
  computer can reach, and stops it when you close the window or connect to a server. For AI, enter your
  model server's address, such as `http://127.0.0.1:8888/v1`.
- **Connect to server** uses the workbench on your [home server](#quickstart-on-a-home-server). Enter
  its address, such as `http://192.168.1.20:8000` or `https://rs3.example.ts.net`. If it asks who you
  are, sign in with your access token. The server must list that name or address in
  `RS3WB_ALLOWED_HOSTS`. Nothing runs on this computer then.

The two don't share data. Access tokens are kept for each server and never sent to another.

| | Linux | Windows |
| --- | --- | --- |
| Local data: back up `workspace.db` and `feedback/` | `~/.local/share/rs3-workbench` | `%APPDATA%\rs3-workbench` |
| Which mode, server and model server | `~/.config/dev.braden.rs3workbench` | `%APPDATA%\dev.braden.rs3workbench` |
| Log of the local workbench | `~/.local/share/dev.braden.rs3workbench/logs` | `%LOCALAPPDATA%\dev.braden.rs3workbench\logs` |

A `.env` file in the local data folder can hold other [settings](#settings), such as
`ANTHROPIC_API_KEY`. The local workbench reads it when it starts. The model server you enter in the app
is used instead of `LLM_BASE_URL`, and leaving it empty turns that off. If your model server needs a
key, put both `LLM_BASE_URL` and `LLM_API_KEY` in that file: the key is only sent to the server it's
listed with, never to a different one entered in the app.

**Pin on top** keeps the window above the game. Wayland has no way for an app to do that, so on Linux the
app runs through XWayland. Setting `GDK_BACKEND=wayland` turns that off, and the button with it.

### Updates

The app looks for a newer release on GitHub when it starts and every two hours, and at once when the
server it is connected to turns out to be newer. If there is one, the top bar offers **Update vX.Y.Z**:
one click downloads it, checks its signature, installs it and restarts the app, and the button shows how
far that has got. Without internet nothing happens.

**Settings › Desktop & Connection** shows the app's version and what came of the last look, and has
**Check for update**. While an update is being downloaded it has the exact figures. If the server is newer
but there is no release yet, it says **Server updated**, and the app looks again every five minutes until
there is one. **Open web app** opens the server's own page, which is always up to date.

| | Updates itself |
| --- | --- |
| AppImage, Windows `.exe` and `.msi` | Yes, to a newer [signed release](#releases-that-update-themselves) |
| `.rpm` | No. An icon in the top bar tells you, and leads to the settings. Install the new one from [the releases](https://github.com/braden-dev/rs3-workbench/releases/latest) with `dnf`, or switch to the AppImage. |

## Quickstart: on this computer

Needs [uv](https://docs.astral.sh/uv/), Node 22 and pnpm 9.

```sh
cd apps/web && pnpm install && pnpm build
cd ../api && uv run rs3-workbench
```

Open <http://127.0.0.1:8000>. Only this computer can reach it. Your data is in `apps/api/data/`
(`./data` wherever you start it, or set `RS3WB_DATA_DIR`).

Add a character, then load some game data under **Settings › Wiki data**:

- **Load sample data** is instant and works offline. It has a few quests and items to try things with.
- **Sync Wiki Data** downloads the structured data from the wiki, at one request a second. That takes a
  while the first time. It only gets the catalogues that are missing or out of date, and all of them
  again if none are. After an update that brings new ones, as 0.5.0 did with item spawns, crops, shops,
  places, resources and quest rewards, click it once more.
- **Check for changes** later updates only what has changed on the wiki. Set `RS3WB_AUTO_SYNC_HOURS` to
  have that done for you.

## Quickstart: on a home server

```sh
mkdir -p data          # the container runs as you, so you should own this
docker compose up -d --build
```

Open <http://127.0.0.1:8000> on that machine. Nothing else can reach it yet: see
[Who can reach it](#who-can-reach-it) to open it up. If your user isn't `1000:1000`, put `PUID` and
`PGID` in `.env`. To change the port, set `RS3WB_PORT`.

Once you have downloaded the wiki data, or checked for changes, it checks again by itself every 24 hours.
`RS3WB_AUTO_SYNC_HOURS` in `.env` changes that; `0` turns it off.

To use a model, say where it is in `.env`, as seen from the container:

```sh
LLM_BASE_URL=http://192.168.1.50:8888/v1          # a GPU box on your network
LLM_BASE_URL=http://host.docker.internal:8888/v1  # or this same machine
LLM_MODEL=your-model                              # optional: the first one listed is used
```

The model server must listen on its network address, not just `127.0.0.1`. Administrators can add
and switch providers in the app, but only at addresses you have approved: `LLM_BASE_URL`, the official
Anthropic, OpenAI and OpenRouter APIs, and whatever you list in `RS3WB_LLM_ALLOWED_URLS`. The server
makes those requests from inside your network, so the list can't be changed from the app.

### Who can reach it

**By default, only the machine it runs on.** There is no sign-in then, and whoever uses that machine
is the administrator. Requests that arrive through a proxy, or from another container, are refused.

In Docker, connections from the machine itself come from the gateway of the container's network, so
`docker-compose.yml` gives that network a fixed range and tells the app its gateway. If `10.213.83.0/24`
is taken where you are, set both `RS3WB_SUBNET` and `RS3WB_HOST_GATEWAY` in `.env`. If the app turns
away your own browser, its log says which address you came from.

To let anyone else in, first say who they are in a principals file, such as `data/principals.json`:

```json
{
  "principals": [
    { "id": "me", "is_admin": true, "token_sha256": "…" },
    { "id": "sam@example.com", "accounts": ["Sam RS"], "token_sha256": "…" }
  ]
}
```

- `accounts` lists the characters someone may use, by name or id. All others look as if they didn't
  exist. Claims on a shared wishlist still show teammates' names.
- An administrator may use every character, and is the only one who can add or delete characters,
  create groups and let characters into them, set up AI providers, and start wiki syncs.
- The file is read at startup, so restart after changing it.

Then choose how people prove who they are. You can use both ways at once.

**Access tokens.** Make one for each person. This prints the token to give them, and the hash for
the file:

```sh
python3 -c "import secrets, hashlib; t = secrets.token_urlsafe(32); print(t, hashlib.sha256(t.encode()).hexdigest())"
```

The app asks for the token once and keeps it in that browser. In `.env`:

```sh
RS3WB_PRINCIPALS_FILE=/data/principals.json   # as seen from the container
RS3WB_BIND=192.168.1.20                       # this server's LAN or tailnet address
RS3WB_ALLOWED_HOSTS=192.168.1.20,rs3.example.ts.net
```

Tokens and everything else travel unencrypted over plain HTTP. Beyond a network you trust, use HTTPS;
phones also need it to install the app.

**A proxy that signs people in**, such as Tailscale Serve or a reverse proxy with authentication.
Leave `RS3WB_BIND` alone if the proxy is on the same machine, and name the header it puts the person in
(`id` in the file must match its value) and the address it connects from:

```sh
RS3WB_PRINCIPALS_FILE=/data/principals.json
RS3WB_IDENTITY_HEADER=Tailscale-User-Login
RS3WB_TRUSTED_PROXIES=10.213.83.1             # see below
RS3WB_ALLOWED_HOSTS=rs3.example.ts.net
```

- The header is believed only from `RS3WB_TRUSTED_PROXIES`. For a proxy on the Docker host, that is the
  gateway of the container's network, `RS3WB_HOST_GATEWAY`.
- The proxy must overwrite that header, never pass on one that a visitor sent.
- **While you trust the gateway, keep `RS3WB_BIND` on `127.0.0.1`.** Depending on how Docker is set
  up, direct connections to a published port can also seem to come from the gateway. Programs on the
  server itself always do, so they can claim to be anyone.

The app refuses to start if it would be reachable without a principals file, or if only some of the
proxy settings are there. Never forward its port to the internet. Docker's published ports can bypass host
firewalls such as `ufw`.

### One process per data directory

The app holds a lock on its database files, and a second copy using the same directory refuses to
start. Keep the directory on a local disk, not a network share. To back up while it runs, use the
copies in `data/backups`, made before each upgrade, or SQLite's own `.backup`; copying `workspace.db`
by itself can miss recent changes. Back up `data/feedback/` alongside the database to keep report
screenshots. Keep both private and restore them together.

### Using your Claude subscription

In local mode, for characters in no group, the app can send questions through your own `claude` login.
It starts the program only if the installed version's `--help` promises, in words the app recognises,
that `--safe-mode` disables managed hooks and plugins along with everything else. **Current versions don't promise that, so they
are refused**, and the provider settings say why. If yours qualifies, set
`RS3WB_ALLOW_LOCAL_CLI_ADAPTER=true` and `CLAUDE_CODE_OAUTH_TOKEN` (from `claude setup-token`). `codex`
is always refused, for want of a documented way to isolate it.

## Settings

Set these in the environment, or in a `.env` file where you start the app. All are optional.

| Variable | Default | What it does |
| --- | --- | --- |
| `RS3WB_HOST`, `RS3WB_PORT` | `127.0.0.1`, `8000` | Where it listens. In Docker, use `RS3WB_BIND` for the address on the host; the port is the one on the host. |
| `RS3WB_BIND` | `127.0.0.1` | Docker only: the host address it is published on |
| `RS3WB_PRINCIPALS_FILE` | none | Who may use it. Required unless only this machine can reach it. |
| `RS3WB_IDENTITY_HEADER`, `RS3WB_TRUSTED_PROXIES` | none | A header naming the signed-in person, and the proxies (addresses or CIDRs) it is believed from |
| `RS3WB_HOST_GATEWAY`, `RS3WB_SUBNET` | `10.213.83.1`, `10.213.83.0/24` | Docker only: the address this machine's connections come from, and the range it is in |
| `RS3WB_DATA_DIR` | `./data` | Holds `workspace.db` and `feedback/` (back up both) and `knowledge.db` (rebuildable) |
| `RS3WB_RELEASES_DIR` | none | A folder with the desktop app's releases, to hand out under `/releases/` without a sign-in. See [below](#releases-that-update-themselves). |
| `RS3WB_MODE` | `local` | `server` when it runs in a container. Docker sets it. |
| `RS3WB_ALLOWED_HOSTS` | loopback only; any once there is a principals file | Names it answers to, comma-separated. Loopback always works. Set it: it stops other websites from reaching the app through your browser. |
| `RS3WB_CORS_ORIGINS` | none | Other origins whose pages may call the API |
| `RS3WB_UPSTREAM_CONTACT` | none | Added to the User-Agent sent to the wiki and Jagex |
| `RS3WB_PLAYER_SYNC_MINUTES` | `60` in server mode | Minutes between background Jagex stats refreshes. Set to `0` to disable them. Each character name is sent to Jagex. Only changes to total XP or total level add history rows. |
| `RS3WB_AUTO_SYNC_HOURS` | `0` (off); `24` in Docker | How often to check the wiki for changes by itself, in hours, up to 672 (28 days). Counts from the last sync, so restarting doesn't cause one, and waits until an administrator has synced for the first time. After a failure it tries again within the hour. |
| `LLM_BASE_URL`, `LLM_MODEL` | AI off | An OpenAI-compatible server |
| `RS3WB_LLM_ALLOWED_URLS` | none | Other model servers that administrators may add, comma-separated. A path limits it to that path. |
| `LLM_API_KEY` | none | Key for `LLM_BASE_URL` |
| `ANTHROPIC_API_KEY`, `OPENAI_API_KEY`, `OPENROUTER_API_KEY` | none | Each is sent only to its own service. Never stored or shown. |
| `RS3WB_ALLOW_LOCAL_CLI_ADAPTER` | `false` | Lets the app run your own `claude`. See [above](#using-your-claude-subscription). |

## Development

```sh
cd apps/api && uv run rs3-workbench   # API
cd apps/web && pnpm dev             # web client with reload, proxies /api
```

Checks:

```sh
cd apps/api && uv run pytest -v && uv run ruff check .
cd apps/web && pnpm typecheck && pnpm test && pnpm build
```

### Building the desktop app

Besides uv, Node 22 and pnpm 9 this needs [Rust](https://rustup.rs) 1.92 or later and
[Tauri's prerequisites](https://v2.tauri.app/start/prerequisites/). On Fedora:

```sh
sudo dnf install gcc webkit2gtk4.1-devel rpm-build
```

```sh
cd apps/desktop && pnpm install
pnpm tauri build --bundles rpm        # or appimage; on Windows: nsis (.exe) or msi
```

That builds the web client, then the API as a single program (`apps/api/scripts/build_sidecar.py`, with
PyInstaller), and packages both into `src-tauri/target/release/bundle/`. An AppImage runs only on systems
with the same or a newer glibc, so the workflow builds it on an old one. Neither PyInstaller nor Tauri
can build for another system, so the Windows packages come from Windows or from the workflow
(`.github/workflows/desktop-build.yml`), which runs by hand and for `v*` tags.

### Releases that update themselves

Every desktop app, also one built at home, looks for updates at
`https://github.com/braden-dev/rs3-workbench/releases/latest/download/latest.json`, and installs only what
is signed with the key whose public half is in `src-tauri/tauri.conf.json`. That needs no account, but **the
repository has to be public**: the updater can't sign in. Your own server can [hand releases
out](#optional-hand-them-out-yourself) as well.

For releases of your own, make a key pair (`pnpm tauri signer generate`) and change `pubkey` and
`endpoints` there and `BASE_URL` in `scripts/collect_release.py`.

**Back up the private key and its password** (`~/.tauri/rs3-workbench.key` and `.key.pass`). Without them,
no copy that is already installed can ever be updated again. Never commit them.

#### For each release

Raise the version everywhere it stands. A test fails if one was missed: `apps/api/pyproject.toml`,
`apps/api/rs3_workbench/__init__.py`, `package.json` in `apps/web` and `apps/desktop`, and `Cargo.toml` and
`tauri.conf.json` in `apps/desktop/src-tauri`. Then run `uv lock` in `apps/api` and `cargo check` in
`apps/desktop/src-tauri`, which put it in their lock files.

Always raise it, even for a small fix. Copies that have a version don't look at it again, and packages may
be cached for a year, so never replace what is published under a tag, or add to it later.

**Linux and Windows, with GitHub Actions.** Push a tag with that version. The workflow runs full API,
Web, Windows filename-collision, and OpenAPI verification first, then builds and signs the packages
(`.AppImage`, `.rpm`, `-setup.exe` and `.msi`), runs sidecar and Rust tests on both OSes, verifies every
signature, and publishes the release automatically as Latest with `latest.json`:

```sh
git tag v0.11.0 && git push origin v0.11.0
```

The workflow needs the secrets `TAURI_SIGNING_PRIVATE_KEY` and `TAURI_SIGNING_PRIVATE_KEY_PASSWORD`. It
stops if `TAURI_UPDATER_PUBKEY`, which is optional, isn't the key in `tauri.conf.json`, or if a package
was signed with another one. Without the secrets it builds unsigned packages and publishes nothing.

**Linux alone, on this computer.** The key is only given to the second command, which packages what the
first one built:

```sh
cd apps/desktop
rm -rf src-tauri/target/release/bundle
signed='{"bundle":{"createUpdaterArtifacts":true}}'
pnpm tauri build --no-bundle --config "$signed"
TAURI_SIGNING_PRIVATE_KEY="$HOME/.tauri/rs3-workbench.key" \
TAURI_SIGNING_PRIVATE_KEY_PASSWORD="$(cat ~/.tauri/rs3-workbench.key.pass)" \
  pnpm tauri bundle --bundles rpm,appimage --config "$signed"
cd ../..
uv run --project apps/api python apps/desktop/scripts/collect_release.py --allow-partial \
  v0.11.0 apps/desktop/src-tauri/target/release/bundle release
gh release create v0.11.0 release/* --verify-tag --title "RS3 Workbench v0.11.0"
```

Such a release has nothing for Windows: copies there say so until there is one that does. And an AppImage
built here needs a glibc as new as this computer's, so use the workflow for older systems.

**Only the AppImage, the `.exe` and the `.msi` carry a signature**, which the app checks before it installs
them. The `.rpm` has none, since no copy updates itself to it. `collect_release.py` checks the three against
the key in `tauri.conf.json`, as the app will. The folder `release` has to be gone before
the next one (`rm -r release`).

Copies from before the app knew the key have to be replaced by hand, once.

#### Optional: hand them out yourself

A home server can be a mirror, or the only place there is. It is also how copies up to 0.3.1 hear of a
newer version, since they look at `https://rs3.bradenk.dev/releases/latest.json`.

On the server, next to `docker-compose.yml`:

1. `mkdir -p data releases`
2. In `.env`, set `RS3WB_RELEASES_DIR=/releases`.
3. Mount the folder, in a `docker-compose.override.yml`:

   ```yaml
   services:
     workbench:
       volumes:
         - ./releases:/releases:ro,Z
   ```

4. `docker compose up -d --build`

`/releases/` needs no sign-in, because the updater can't sign in: **whoever can reach the server can
download the app.** Only `latest.json` and the packages in folders such as `v0.11.0` are handed out,
whatever else is in there. If a proxy in front of the server signs people in, it has to let `/releases/`
through, and `RS3WB_ALLOWED_HOSTS` has to list the name the app uses, such as `rs3.bradenk.dev`.

Then, for each release, once it is published on GitHub:

```sh
gh release download v0.11.0 --dir release
uv run --project apps/api python apps/desktop/scripts/publish_homelab.py v0.11.0 release
```

The server then has the packages too, but its `latest.json` still names those on GitHub. For one that
needs nothing from GitHub, give `collect_release.py` and `publish_homelab.py` the same
`--base-url https://rs3.bradenk.dev/releases`, and build the app with `endpoints` that lead there.

`publish_homelab.py` checks the release again and sends it over `ssh`, compares what arrived by its
SHA-256, puts it in place, and only then replaces `latest.json`, so installed copies never hear of half
a release. If it is interrupted, run it again. It publishes to `/opt/rs3-workbench/releases` on the host
`rs3`; `--host` and `--remote-dir` change that, and `--check` only looks for problems.

### Working on the desktop app

```sh
cd apps/desktop
pnpm parts                             # once, and after changing the API
pnpm tauri dev
cd src-tauri && cargo test             # also needs the parts
```

`apps/api/scripts/smoke_sidecar.py` checks a built sidecar by itself.

### Tests

The tests need no network. `tests/blockers/` has one module for each blocking finding of the Phase 1
review. The web client's types come from the API: after changing an endpoint or
schema, run `pnpm gen:api` in `apps/web` (a test fails if you forget).

The `skilling` module reads [docs/skilling_unlocks.yaml](docs/skilling_unlocks.yaml) at startup.
Each entry links to its Wiki source. Use `level_req` for the selected skill, `skills` for other skills
and `quest_req` for completed quests. Put requirements that sync cannot verify in `other_req`
and give the milestone a stable `unlock_key` such as `skilling:research-teams`. Keep this key
when editing the title or instructions so players retain their answers.

`docs/teleports.yaml`, `docs/gathering.yaml` and `docs/region_gates.yaml` are hand-curated. Edit them
and restart. The last has the places that a quest or a level keeps people out of, which the wiki's data
doesn't say: what is inside them, such as a shop, is locked along with them. A teleport's
`coords` are those of its landing spot on the wiki's maps. Leave them out if it doesn't always lead to
the same place. `docs/maps.json` has the names and bounds of those maps, from the wiki's own
`https://maps.runescape.wiki/rs/versions/<version>/basemaps.json`.

## Credits

Game data comes from the [RuneScape Wiki](https://runescape.wiki), under
[CC BY-NC-SA 3.0](https://creativecommons.org/licenses/by-nc-sa/3.0/). That includes the sample data
in `apps/api/rs3_workbench/fixtures/`. Maps and pictures are loaded from the wiki as they are looked
at. RuneScape is a trademark of Jagex Ltd. This project is not
affiliated with or endorsed by Jagex or the RuneScape Wiki.
