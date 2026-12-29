/**
 * The desktop app around this page (`apps/desktop`). In a browser nothing here does anything.
 *
 * The page there can't reach the network. It hands its API requests to the app, which alone
 * knows the address of the workbench in use and sends them only to that.
 */
import { Channel, invoke, isTauri } from "@tauri-apps/api/core";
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

/** `UpdateProgress` in `src-tauri/src/updates.rs`. */
export type UpdateProgress =
  | { stage: "checking" }
  /** In bytes. Not every server says how many there will be. */
  | { stage: "downloading"; downloaded: number; total: number | null }
  | { stage: "installing" }
  | { stage: "restarting" };

export class DesktopError extends Error {
  constructor(
    message: string,
    readonly code: string,
  ) {
    super(message);
    this.name = "DesktopError";
  }
}

/** Our commands fail with a code and a message; Tauri itself does with a string. */
function asDesktopError(error: unknown): DesktopError {
  const { code = "desktop", message = String(error) } = Object(error) as Partial<DesktopError>;
  return new DesktopError(message, code);
}

async function call<T>(command: string, args?: Record<string, unknown>): Promise<T> {
  try {
    return await invoke<T>(command, args);
  } catch (error) {
    throw asDesktopError(error);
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
  installUpdate: (onProgress?: (progress: UpdateProgress) => void) =>
    call<void>("install_update_and_restart", {
      onProgress: new Channel<UpdateProgress>(onProgress),
    }),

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
  const sent = {
    expectedTarget,
    method: request.method,
    pathAndQuery: pathname + search,
    headers,
    body: (await request.text()) || null,
  };
  if (headers.accept === EVENT_STREAM) return streamed(sent, request.signal);
  try {
    const { status, content_type, body } = await call<{
      status: number;
      content_type: string | null;
      body: string;
    }>("desktop_api_request", sent);
    return responseOf(status, content_type, body);
  } catch (error) {
    catchUp(error);
    throw error;
  }
}

const responseOf = (status: number, type: string | null, body: BodyInit) =>
  new Response([204, 205, 304].includes(status) ? null : body, {
    status,
    headers: type ? { "content-type": type } : {},
  });

/** Either way the page has missed something. Catching up replaces what is on screen. */
function catchUp(error: unknown): void {
  const isOutdated =
    error instanceof DesktopError && ["local_failed", "target_changed"].includes(error.code);
  if (isOutdated) void desktop.refresh();
}

/** What a request accepts to have its answer passed on as it comes. */
export const EVENT_STREAM = "text/event-stream";

/** `StreamChunk` in `src-tauri/src/http.rs`. */
type StreamChunk =
  | { kind: "head"; status: number; content_type: string | null }
  | { kind: "data"; text: string }
  | { kind: "end" };

let streams = 0;

/**
 * An answer that can be read while it is still being written. As with `fetch`, this has it as soon
 * as its headers are there, and what goes wrong after that is met with while reading. Aborting the
 * request, or no longer reading, has the app close the connection to the server.
 */
function streamed(args: Record<string, unknown>, signal: AbortSignal): Promise<Response> {
  const streamId = `${Date.now()}-${++streams}`;
  const encoder = new TextEncoder();
  return new Promise((resolve, reject) => {
    let isOver = false;
    let reader!: ReadableStreamDefaultController<Uint8Array>;
    const end = (error?: unknown) => {
      if (isOver) return;
      isOver = true;
      signal.removeEventListener("abort", abort);
      if (error === undefined) return reader.close();
      reject(error as Error); // which does nothing once there was an answer
      reader.error(error);
    };
    const cancel = () => {
      void call("cancel_desktop_api_stream", { streamId }).catch(console.error);
    };
    const abort = () => {
      cancel();
      end(signal.reason);
    };
    const body = new ReadableStream<Uint8Array>({
      start: (controller) => {
        reader = controller;
      },
      cancel: () => {
        if (isOver) return;
        isOver = true;
        signal.removeEventListener("abort", abort);
        cancel();
      },
    });
    const onChunk = new Channel<StreamChunk>((chunk) => {
      if (isOver) return;
      if (chunk.kind === "head") resolve(responseOf(chunk.status, chunk.content_type, body));
      else if (chunk.kind === "data") reader.enqueue(encoder.encode(chunk.text));
      else end();
    });
    if (signal.aborted) return end(signal.reason);
    signal.addEventListener("abort", abort);
    // That it is over is said by its last chunk: the command itself can be done before the page
    // has been given all of them.
    call("desktop_api_stream", { ...args, streamId, onChunk }).catch((error: unknown) => {
      if (!isOver) catchUp(error);
      end(error);
    });
  });
}
