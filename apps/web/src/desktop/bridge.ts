/**
 * The desktop app around this page (`apps/desktop`). In a browser nothing here does anything.
 *
 * The page there can't reach the network. It hands its API requests to the app, which alone
 * knows the address of the workbench in use and sends them only to that.
 */
import { invoke, isTauri } from "@tauri-apps/api/core";
import { useSyncExternalStore } from "react";
import { accessToken, activeTarget } from "../api/token";

export const isDesktop = isTauri();

export type ConnectionMode = "local" | "remote";

/** `StateView` in `src-tauri/src/state.rs`. */
export interface DesktopState {
  mode: ConnectionMode;
  /** "local" or the server's origin. */
  target: string;
  target_label: string;
  remote_url: string | null;
  llm_base_url: string;
  always_on_top: boolean;
  can_stay_on_top: boolean;
  local_status: "stopped" | "starting" | "running" | "failed";
  local_error: string | null;
  data_dir: string;
}

export interface ServerInfo {
  url: string;
  version: string;
}

/** `UpdateInfo` in `src-tauri/src/updates.rs`. */
export interface UpdateInfo {
  available: boolean;
  current_version: string;
  latest_version: string | null;
  notes: string | null;
  configured: boolean;
  supported: boolean;
  reason: string | null;
}

export class DesktopError extends Error {
  constructor(
    message: string,
    readonly code: string,
  ) {
    super(message);
    this.name = "DesktopError";
  }
}

async function call<T>(command: string, args?: Record<string, unknown>): Promise<T> {
  try {
    return await invoke<T>(command, args);
  } catch (error) {
    // Our commands fail with a code and a message; Tauri itself does with a string.
    const { code = "desktop", message = String(error) } = Object(error) as Partial<DesktopError>;
    throw new DesktopError(message, code);
  }
}

let state: DesktopState | null = null;
const listeners = new Set<() => void>();

function accept(next: DesktopState): void {
  state = next;
  // Whoever is listening drops everything that came from the previous one.
  activeTarget.set(next.target);
  for (const listener of listeners) listener();
}

export const desktop = {
  refresh: async () => accept(await call("get_desktop_state")),

  /** Switches to another workbench, or restarts the local one with other settings. */
  async connect(
    mode: ConnectionMode,
    options: { remoteUrl?: string; llmBaseUrl?: string } = {},
  ): Promise<void> {
    try {
      accept(await call("set_connection_mode", { mode, ...options }));
    } catch (error) {
      await desktop.refresh(); // the local one may have been stopped to try this
      throw error;
    }
  },

  testServer: (url: string) => call<ServerInfo>("test_remote_server", { url }),

  /** The wiki as it is, in a window that can't reach anything of this app. */
  openWikiWindow: (url: string) => call<void>("open_wiki_window", { url }),

  /** The server in use, in the browser. */
  openWebApp: () => call<void>("open_web_app"),

  checkForUpdate: () => call<UpdateInfo>("check_for_update"),

  /** Ends with the app restarting, or an error. */
  installUpdate: () => call<void>("install_update_and_restart"),

  setAlwaysOnTop: async (enabled: boolean) => accept(await call("set_always_on_top", { enabled })),
};

/** What the desktop app is connected to. Null in a browser. */
export function useDesktop(): DesktopState | null {
  return useSyncExternalStore(subscribe, () => state);
}

function subscribe(listener: () => void): () => void {
  listeners.add(listener);
  return () => listeners.delete(listener);
}

/** Stands in for `fetch` in the API client, which therefore works the same in both places. */
export async function desktopFetch(request: Request): Promise<Response> {
  // Read together, with nothing in between: the app refuses the request if its target is no
  // longer this one, so the token can't end up anywhere else.
  const expectedTarget = activeTarget.get();
  const token = accessToken.get();

  const headers = Object.fromEntries(request.headers);
  if (token) headers.authorization = `Bearer ${token}`;
  const { pathname, search } = new URL(request.url);
  try {
    const { status, content_type, body } = await call<{
      status: number;
      content_type: string | null;
      body: string;
    }>("desktop_api_request", {
      expectedTarget,
      method: request.method,
      pathAndQuery: pathname + search,
      headers,
      body: (await request.text()) || null,
    });
    return new Response([204, 205, 304].includes(status) ? null : body, {
      status,
      headers: content_type ? { "content-type": content_type } : {},
    });
  } catch (error) {
    // Either way the page has missed something. Catching up replaces what is on screen.
    const isOutdated =
      error instanceof DesktopError && ["local_failed", "target_changed"].includes(error.code);
    if (isOutdated) void desktop.refresh();
    throw error;
  }
}
