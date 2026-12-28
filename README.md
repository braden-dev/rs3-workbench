# RS3 Workbench

A cross-platform (Linux Wayland, Windows, mobile PWA) companion workbench for **RuneScape 3** across **all account types** (Main, Ironman, Hardcore Ironman, and Group Ironman), combining structured `runescape.wiki` data, Jagex Platform API character sync, and a swappable local/cloud LLM copilot.

## Key Ideas

- **One stateful workspace instead of 5 browser tabs:** Active Runs, a resumable Detour Stack, inline "Get" acquisition cards, "Go" teleport cards, and live World Pulse / daily routines.
- **Account-mode-aware (with first-class GIM niceties):** Switch effortlessly between Main, Ironman, HCIM, and Group Ironman characters. Mains see GE instant buy/sell & craft-vs-buy insights first; Ironmen get ranked shop/craft/disassembly/drop trees; Group Ironman accounts layer on teammate capability checks (*"Teammate has 82 Smithing"*) and a shared Group Wishlist.
- **Dual-mode transportability:** Runs as a single Docker container on a home server (syncing across Linux, Windows, and teammates) **or** standalone locally with zero external databases or brokers. The desktop app does both: it runs its own workbench, or connects to the one on your server.
- **The wiki, inside the app:** Links to the RuneScape Wiki open the article next to what you are doing, with Back, Forward and a table of contents. `Esc` closes it, and **Live wiki** opens the real page.
- **Pluggable activity modules:** Shared core primitives (`Entity`, `Run`, `AcquisitionResolver`, `TravelResolver`) extended by self-contained modules (`quests`, `items`, `routines`, and later `skilling`, `minigames`, `pvm`).
- **Hexagonal LLM architecture:** Clean `LLMPort` boundary supporting local OpenAI-compatible servers (`llama-swap` / Qwen 4 35B-A3B, `llama.cpp`, Ollama, LM Studio), cloud APIs (Anthropic, OpenAI, OpenRouter), an optional, fail-closed local `claude` CLI adapter, and a `NullLLMAdapter` fallback so every deterministic feature works with AI off.
- **Incremental wiki freshness:** Structured Bucket API sync + on-demand page caching updated via MediaWiki `recentchanges` watermarks and batched revision-ID checks—never blindly re-downloading the entire wiki.

See [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) for the full design.

## Desktop app

For Linux (`.rpm`, `.AppImage`) and Windows (`.exe` installer, `.msi`). It needs no Python, Docker or
terminal. Get a package from the **Desktop app** workflow under GitHub Actions, or
[build it](#building-the-desktop-app).

```sh
sudo dnf install ./"RS3 Workbench-0.1.0-1.x86_64.rpm"                          # Fedora
chmod +x RS3*.AppImage && ./"RS3 Workbench_0.1.0_amd64.AppImage"               # any other Linux
```

On Windows, run `RS3 Workbench_0.1.0_x64-setup.exe`. The packages aren't signed, so SmartScreen warns
you the first time.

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
| Local data: back up `workspace.db` | `~/.local/share/rs3-workbench` | `%APPDATA%\rs3-workbench` |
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

**Settings › Desktop & Connection** shows the app's version and has **Check for update**. When you are
connected to a server that is newer than the app, the top bar offers **Update vX.Y.Z** if there is a
release to install: one click downloads it, checks its signature, installs it and restarts the app.
If there is none, the settings say **Server updated**, and **Open web app** opens the server's own page,
which is always up to date.

| | Updates itself |
| --- | --- |
| AppImage, Windows `.exe` and `.msi` | Yes, if it is from a [signed release](#releases-that-update-themselves) |
| `.rpm` | No. Install the new one with `dnf`, or switch to the AppImage. |
| Anything built at home | No: it has no key to check an update with. |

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
- **Download everything** fetches the structured data from the wiki, at one request a second.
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
by itself can miss recent changes.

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
| `RS3WB_DATA_DIR` | `./data` | Holds `workspace.db` (yours: back it up) and `knowledge.db` (rebuildable) |
| `RS3WB_MODE` | `local` | `server` when it runs in a container. Docker sets it. |
| `RS3WB_ALLOWED_HOSTS` | loopback only; any once there is a principals file | Names it answers to, comma-separated. Loopback always works. Set it: it stops other websites from reaching the app through your browser. |
| `RS3WB_CORS_ORIGINS` | none | Other origins whose pages may call the API |
| `RS3WB_UPSTREAM_CONTACT` | none | Added to the User-Agent sent to the wiki and Jagex |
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

The app only installs updates signed with your key. Set that up once:

1. Make a key pair, and choose a password when it asks:

   ```sh
   cd apps/desktop && pnpm tauri signer generate -w ~/.tauri/rs3-workbench.key
   ```

   **Back up the private key and its password.** Without them, no copy that is already installed can ever
   be updated again. Never commit them.
2. Store them as secrets of the repository. The last command asks for the password:

   ```sh
   gh secret set TAURI_SIGNING_PRIVATE_KEY < ~/.tauri/rs3-workbench.key
   gh secret set TAURI_UPDATER_PUBKEY < ~/.tauri/rs3-workbench.key.pub
   gh secret set TAURI_SIGNING_PRIVATE_KEY_PASSWORD
   ```

3. **Make the releases readable without signing in.** The app looks for
   `https://github.com/braden-dev/rs3-workbench/releases/latest/download/latest.json`, which GitHub
   doesn't show to anyone else while the repository is private. Make it public, or change the address in
   `src-tauri/tauri.conf.json` and in `scripts/collect_release.py` to one that is.

Then, for each release:

1. Raise the version everywhere it stands. A test fails if one was missed: `apps/api/pyproject.toml`,
   `apps/api/rs3_workbench/__init__.py`, `package.json` in `apps/web` and `apps/desktop`, and
   `Cargo.toml` and `tauri.conf.json` in `apps/desktop/src-tauri`. Then run `uv lock` in `apps/api` and
   `cargo check` in `apps/desktop/src-tauri`, which put it in their lock files.
2. Push a tag with that version, such as `v0.2.0`. The workflow builds and signs the packages, and drafts
   a release with them and `latest.json`.
3. Look at the draft and publish it. Until then, no installed copy sees it.

Copies from before you added the key have to be replaced by hand, once. Without the secrets, the workflow
builds the same packages as at home and drafts nothing.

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

`docs/teleports.yaml` and `docs/gathering.yaml` are hand-curated. Edit them and restart.

## Credits

Game data comes from the [RuneScape Wiki](https://runescape.wiki), under
[CC BY-NC-SA 3.0](https://creativecommons.org/licenses/by-nc-sa/3.0/). That includes the sample data
in `apps/api/rs3_workbench/fixtures/`. RuneScape is a trademark of Jagex Ltd. This project is not
affiliated with or endorsed by Jagex or the RuneScape Wiki.
