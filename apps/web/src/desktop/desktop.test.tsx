// @vitest-environment jsdom
import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { StrictMode, type ReactNode } from "react";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { App } from "../App";
import { useRuns } from "../api/hooks";
import { AccountSettings } from "../features/settings/AccountSettings";
import { AccountProvider, useAccount, useAccounts } from "../state/account";
import { IdentityProvider, useWorkbenchMutation } from "../state/identity";
import { SessionProvider, useSession } from "../state/session";
import { ToastProvider } from "../state/toasts";
import { desktop, type DesktopState } from "./bridge";
import { ConnectionSettings } from "./ConnectionSettings";
import { DesktopGate } from "./DesktopGate";

// Everything that decides whether this is the desktop app does so when it is imported.
const tauri = vi.hoisted(() => {
  const tauri = { invoke: null as ((command: string, args: never) => Promise<unknown>) | null };
  Object.assign(globalThis, {
    isTauri: true,
    __TAURI_INTERNALS__: { invoke: (command: string, args: never) => tauri.invoke!(command, args) },
    fetch: () => Promise.reject(new Error("the page went to the network by itself")),
    Request: class extends Request {
      constructor(input: string | URL | Request, init?: RequestInit) {
        super(typeof input === "string" ? new URL(input, "tauri://localhost") : input, init);
      }
    },
  });
  return tauri;
});

const A = "http://192.168.1.20:8000";
const B = "https://rs3.tailnet.ts.net";

interface Workbench {
  token: string | null; // what it wants, or null if it asks nothing
  principal: string;
  character: string;
}

/** The app: what `src-tauri/src/state.rs` does, with three workbenches to choose from. */
const app = {
  workbenches: {} as Record<string, Workbench>,
  state: {} as DesktopState,
  log: [] as { target: string; method: string; path: string; authorization: string | null }[],
  held: {} as Record<string, Promise<void>>, // keeps answers back, by "target method path"
  probes: {} as Record<string, Promise<void>>, // and those of health checks, by address
  switches: [] as string[], // every one that the page asked for
  localProblem: null as string | null,
};

function initialState(): DesktopState {
  return {
    mode: "local",
    target: "local",
    target_label: "Local",
    remote_url: null,
    llm_base_url: "http://127.0.0.1:8888/v1",
    always_on_top: false,
    can_stay_on_top: true,
    local_status: "running",
    local_error: null,
    data_dir: "/home/me/.local/share/rs3-workbench",
  };
}

const refuse = (code: string, message: string) => Promise.reject({ code, message });

const commands = {
  get_desktop_state: async () => ({ ...app.state }),

  test_remote_server: async ({ url }: { url: string }) => {
    await app.probes[url];
    return app.workbenches[url]
      ? { url, version: "0.1.0" }
      : refuse("offline", "Can't be reached");
  },

  set_connection_mode: async (args: {
    mode: "local" | "remote";
    remoteUrl?: string;
    llmBaseUrl?: string;
  }) => {
    app.switches.push(args.remoteUrl ?? args.mode);
    if (args.mode === "local" && app.localProblem) {
      return refuse("local_failed", app.localProblem);
    }
    const remote_url = args.remoteUrl ?? app.state.remote_url;
    const isLocal = args.mode === "local";
    app.state = {
      ...app.state,
      mode: args.mode,
      remote_url,
      target: isLocal ? "local" : remote_url!,
      target_label: isLocal ? "Local" : new URL(remote_url!).host,
      llm_base_url: args.llmBaseUrl ?? app.state.llm_base_url,
      local_status: isLocal ? "running" : "stopped",
      local_error: null,
    };
    return { ...app.state };
  },

  desktop_api_request: async (args: {
    expectedTarget: string;
    method: string;
    pathAndQuery: string;
    headers: Record<string, string>;
  }) => {
    if (args.expectedTarget !== app.state.target) return refuse("target_changed", "Switched");
    const { target, local_status } = app.state;
    if (target === "local" && local_status !== "running") return refuse("local_failed", "Gone");
    const authorization = args.headers.authorization ?? null;
    const { pathname, searchParams } = new URL(args.pathAndQuery, "http://x");
    const { method } = args;
    app.log.push({ target, method, path: pathname, authorization });
    await app.held[`${target} ${method} ${pathname}`];

    const { token, principal, character } = app.workbenches[target]!;
    const json = (body: unknown, status = 200) => ({
      status,
      content_type: "application/json",
      body: JSON.stringify(body),
    });
    if (token && authorization !== `Bearer ${token}`) {
      return json({ error: { code: "unauthenticated", message: `Sign in to ${target}` } }, 401);
    }
    if (method === "POST" && pathname === "/api/accounts") return json({ id: `new-${character}` });
    if (method === "POST" && pathname === "/api/groups") {
      return json({ id: `group-${character}`, name: "The Bois", mode: "clan_party" });
    }
    if (method === "PATCH") return json({});
    if (pathname === "/api/groups") return json([]);
    if (pathname === "/api/session") return json({ principal_id: principal, is_admin: true });
    if (pathname === "/api/accounts") {
      if (!character) return json([]);
      return json([{ id: `id-${character}`, rsn: character, account_mode: "main" }]);
    }
    if (pathname === "/api/runs") {
      expect(searchParams.get("account_id")).toBe(`id-${character}`);
      return json([{ id: `run-${character}`, title: `${character}'s run` }]);
    }
    return json({ error: { code: "not_found", message: "No such thing" } }, 404);
  },
};

function Character() {
  const { principal_id } = useSession();
  const { select } = useAccounts();
  const account = useAccount();
  const runs = useRuns();
  return (
    <>
      <p>{`${principal_id} plays ${account.rsn}`}</p>
      <ul>{runs.data?.map((run) => <li key={run.id}>{run.title}</li>)}</ul>
      <button onClick={() => select(account.id)}>Choose</button>
      <button onClick={() => void runs.refetch()}>Reload</button>
      <ConnectionSettings />
    </>
  );
}

function Screen({ children }: { children?: ReactNode }) {
  if (!useAccounts().account) return null;
  return (
    <>
      <Character />
      {children}
    </>
  );
}

async function show(content: ReactNode = <Screen />) {
  await desktop.refresh(); // as main.tsx does
  render(
    <StrictMode>
      <IdentityProvider>
        <ToastProvider>
          <DesktopGate>
            <SessionProvider>
              <AccountProvider>
                {content}
              </AccountProvider>
            </SessionProvider>
          </DesktopGate>
        </ToastProvider>
      </IdentityProvider>
    </StrictMode>,
  );
}

const click = (name: string) => fireEvent.click(screen.getByRole("button", { name }));
const choose = (name: RegExp) => fireEvent.click(screen.getByRole("radio", { name }));
const type = (label: RegExp, value: string) =>
  fireEvent.change(screen.getByLabelText(label), { target: { value } });

function connectTo(url: string) {
  choose(/Connect to server/);
  type(/Server address/, url);
  click("Connect");
}

function runLocally() {
  choose(/Run locally/);
  click("Run locally");
}

async function signIn(server: string, token: string) {
  await screen.findByText(`Sign in to ${server}.`);
  type(/Access token/, token);
  click("Sign in");
}

/** Records every moment from now on at which this is on screen. */
function watchFor(text: RegExp): string[] {
  const seen: string[] = [];
  const look = () => {
    const content = document.body.textContent ?? "";
    if (text.test(content)) seen.push(content);
  };
  new MutationObserver(look).observe(document.body, {
    childList: true,
    subtree: true,
    characterData: true,
  });
  return seen;
}

/** Something to wait for, and what ends the wait. */
function signal(): { until: Promise<void>; release: () => void } {
  let release = () => {};
  const until = new Promise<void>((resolve) => (release = resolve));
  return { until, release };
}

/** Long enough for everything that a late answer sets off. */
async function settle(release: () => void) {
  await act(async () => {
    release();
    await new Promise((resolve) => setTimeout(resolve, 50));
  });
}

const requests = (target: string, method: string) =>
  app.log.filter((r) => r.target === target && r.method === method).map((r) => r.path);

/** Connected to A and signed in to both, with whatever is given below the character. */
async function showA(content: ReactNode) {
  localStorage.setItem(`rs3wb.token:${A}`, "token-a");
  localStorage.setItem(`rs3wb.token:${B}`, "token-b");
  app.state = { ...initialState(), mode: "remote", target: A, remote_url: A };
  await show(content);
  await screen.findByText("Alpha's run");
}

/** The browser's own idea of being offline, which TanStack Query listens for. */
function setOnline(isOnline: boolean) {
  act(() => void window.dispatchEvent(new Event(isOnline ? "online" : "offline")));
}

const tokensSentTo = (target: string) => [
  ...new Set(app.log.filter((r) => r.target === target).map((r) => r.authorization)),
];

beforeEach(async () => {
  localStorage.clear();
  sessionStorage.clear();
  app.workbenches = {
    local: { token: null, principal: "local", character: "Lima" },
    [A]: { token: "token-a", principal: "person-a", character: "Alpha" },
    [B]: { token: "token-b", principal: "person-b", character: "Bravo" },
  };
  app.state = initialState();
  app.log = [];
  app.held = {};
  app.probes = {};
  app.switches = [];
  app.localProblem = null;
  tauri.invoke = (command, args) => commands[command as keyof typeof commands](args);
});

afterEach(() => {
  setOnline(true);
  cleanup();
});

test("each server gets its own access token, and the local workbench gets none", async () => {
  await show();
  await screen.findByText("Lima's run");

  connectTo(A);
  await signIn(A, "token-a");
  await screen.findByText("Alpha's run");

  connectTo(B);
  await signIn(B, "token-b"); // asked for again: A's was not tried here
  await screen.findByText("Bravo's run");

  runLocally();
  await screen.findByText("Lima's run");

  connectTo(A);
  await screen.findByText("Alpha's run"); // remembered, for this server only

  expect(tokensSentTo("local")).toEqual([null]);
  expect(tokensSentTo(A)).toEqual([null, "Bearer token-a"]);
  expect(tokensSentTo(B)).toEqual([null, "Bearer token-b"]);
});

test("a token from another server or from the browser version is never picked up", async () => {
  localStorage.setItem("rs3wb.token", "browser-token");
  localStorage.setItem(`rs3wb.token:${B}`, "token-b");
  app.state = { ...initialState(), mode: "remote", target: A, remote_url: A };
  await show();
  await screen.findByText(`Sign in to ${A}.`);
  expect(tokensSentTo(A)).toEqual([null]);
});

test("switching drops everything fetched and the selected character", async () => {
  // Neither asks for a token and both know the player by the same name, so that nothing but
  // the switch itself says that this is another workbench.
  app.workbenches[A] = { token: null, principal: "local", character: "Alpha" };
  await show();
  await screen.findByText("Lima's run");
  click("Choose");
  expect(localStorage.getItem("rs3wb.account")).toBe("id-Lima");

  app.log = [];
  connectTo(A);
  await screen.findByText("local plays Alpha");
  const seen = watchFor(/Lima/);
  await screen.findByText("Alpha's run");
  for (const storage of [localStorage, sessionStorage]) {
    expect(storage.getItem("rs3wb.account")).toBeNull();
  }
  for (const path of ["/api/session", "/api/accounts", "/api/runs"]) {
    expect(app.log.some((r) => r.target === A && r.path === path), path).toBe(true);
  }
  expect(seen).toEqual([]);
});

test("an answer from the previous workbench that arrives late is not shown", async () => {
  app.workbenches[A]!.token = null;
  await show();
  await screen.findByText("Lima's run");
  const { until, release } = signal();
  app.held["local GET /api/runs"] = until;
  click("Reload");
  await waitFor(() => expect(app.log.filter((r) => r.path === "/api/runs")).toHaveLength(2));
  connectTo(A);
  await screen.findByText("person-a plays Alpha");
  const seen = watchFor(/Lima/);
  release();
  await screen.findByText("Alpha's run");
  expect(seen).toEqual([]);
});

test("a request made just before a switch can't take its token to the next server", async () => {
  localStorage.setItem(`rs3wb.token:${A}`, "token-a");
  app.state = { ...initialState(), mode: "remote", target: A, remote_url: A };
  await show();
  await screen.findByText("Alpha's run");
  app.log = [];
  app.state = { ...app.state, target: B, remote_url: B }; // the page hasn't heard yet
  click("Reload");
  await screen.findByText(`Sign in to ${B}.`); // refused by the app, which made the page catch up
  expect(tokensSentTo(B)).toEqual([null]);
  expect(tokensSentTo(A)).toEqual([]);
});

test("restarting the local workbench keeps the character and fetches again", async () => {
  await show();
  await screen.findByText("Lima's run");
  click("Choose");
  app.log = [];
  type(/Model server/, "http://127.0.0.1:9999/v1");
  click("Save and restart");
  await waitFor(() => expect(app.log.some((r) => r.path === "/api/runs")).toBe(true));
  expect(app.state.llm_base_url).toBe("http://127.0.0.1:9999/v1");
  expect(localStorage.getItem("rs3wb.account")).toBe("id-Lima");
});

test("waits for the local workbench to start", async () => {
  app.state.local_status = "starting";
  await show();
  expect(screen.getByText(/Starting your workbench/)).toBeTruthy();
  expect(app.log).toEqual([]);
  app.state = { ...app.state, local_status: "running" };
  await screen.findByText("Lima's run");
});

test("a local workbench that fails leaves a way to a server", async () => {
  app.state = { ...initialState(), local_status: "failed", local_error: "Already open" };
  app.localProblem = "Still already open";
  await show();
  expect(screen.getByText("Already open")).toBeTruthy();
  click("Run locally");
  await screen.findByText("Still already open");
  connectTo(A);
  await signIn(A, "token-a");
  await screen.findByText("Alpha's run");
});

test("a local workbench that dies while in use is noticed", async () => {
  await show();
  await screen.findByText("Lima's run");
  app.state = { ...app.state, local_status: "failed", local_error: "Stopped unexpectedly" };
  click("Reload");
  await screen.findByText("Stopped unexpectedly");
  click("Run locally");
  await screen.findByText("Lima's run");
});

test("a server that doesn't answer isn't switched to", async () => {
  await show();
  await screen.findByText("Lima's run");
  connectTo("http://typo.example");
  await screen.findByText("Can't be reached");
  expect(app.state.target).toBe("local");
  expect(screen.getByText("Lima's run")).toBeTruthy();
});

const settings = (
  <Screen>
    <AccountSettings />
  </Screen>
);

// The follow-up can be overtaken twice: before the answer, and while the list is fetched again.
test.each(["POST", "GET"])("a group made on A changes nothing on B (%s is late)", async (method) => {
  await showA(settings);
  click("Create a group");
  type(/Group name/, "The Bois");
  const { until, release } = signal();
  app.held[`${A} ${method} /api/groups`] = until;
  app.log = [];
  click("Create group");
  await waitFor(() => expect(requests(A, method)).toContain("/api/groups"));

  connectTo(B);
  await screen.findByText("Bravo's run");
  await settle(release);
  expect(requests(B, "PATCH")).toEqual([]);
  expect(requests(A, "PATCH")).toEqual([]);
});

test("a group made without switching is joined", async () => {
  await showA(settings);
  click("Create a group");
  type(/Group name/, "The Bois");
  click("Create group");
  await waitFor(() => expect(requests(A, "PATCH")).toEqual(["/api/accounts/id-Alpha"]));
});

test.each(["POST", "GET"])(
  "a character made on A is not selected on B (%s is late)",
  async (method) => {
    await showA(settings);
    click("Add a character");
    type(/RuneScape name/, "Another");
    const { until, release } = signal();
    app.held[`${A} ${method} /api/accounts`] = until;
    app.log = [];
    click("Add character");
    await waitFor(() => expect(requests(A, method)).toContain("/api/accounts"));

    connectTo(B);
    await screen.findByText("Bravo's run");
    expect(localStorage.getItem("rs3wb.account")).toBeNull(); // the switch ends a refetch early
    click("Choose");
    await settle(release);
    for (const storage of [localStorage, sessionStorage]) {
      expect(storage.getItem("rs3wb.account")).toBe("id-Bravo");
    }
  },
);

test("a character made without switching is selected", async () => {
  await showA(settings);
  click("Add a character");
  type(/RuneScape name/, "Another");
  click("Add character");
  await waitFor(() => expect(localStorage.getItem("rs3wb.account")).toBe("new-Alpha"));
});

test("a change that was still waiting on A is never sent, nor calls anything back", async () => {
  const { until, release } = signal();
  const called = vi.fn();
  let change = () => {};
  function Changer() {
    const { mutate } = useWorkbenchMutation({
      onMutate: () => until,
      mutationFn: async () => called("sent"),
      onSuccess: () => called("succeeded"),
      onError: () => called("failed"),
      onSettled: () => called("settled"),
    });
    const { rsn } = useAccount();
    if (rsn === "Alpha") change = mutate;
    return null;
  }
  await showA(
    <Screen>
      <Changer />
    </Screen>,
  );
  change();
  connectTo(B);
  await screen.findByText("Bravo's run");
  change(); // by something that outlived A's screen
  await settle(release);
  expect(called).not.toHaveBeenCalled();
});

test("being offline doesn't keep anyone from their local workbench", async () => {
  app.state = { ...initialState(), mode: "remote", target: A, remote_url: A };
  await show();
  await screen.findByText(`Sign in to ${A}.`);
  setOnline(false);
  runLocally();
  await waitFor(() => expect(app.switches).toEqual(["local"]));
  await screen.findByText("Lima's run"); // and everything in it loads
  click("Reload");
  await waitFor(() => expect(requests("local", "GET").filter((p) => p === "/api/runs")).toHaveLength(2));
});

test.each(["/api/session", "/api/accounts"])(
  "a server that never answers %s can be left",
  async (path) => {
    localStorage.setItem(`rs3wb.token:${A}`, "token-a");
    app.state = { ...initialState(), mode: "remote", target: A, remote_url: A };
    app.held[`${A} GET ${path}`] = new Promise(() => {});
    await show(<App />);
    await waitFor(() => expect(requests(A, "GET")).toContain(path));
    expect(await screen.findByText("Loading…")).toBeTruthy();
    runLocally();
    await screen.findByRole("option", { name: "Lima" });
  },
);

test("a server chosen while waiting for another survives its answer", async () => {
  app.state = { ...initialState(), mode: "remote", target: A, remote_url: A };
  const session = signal();
  const probe = signal();
  app.held[`${A} GET /api/session`] = session.until;
  app.probes[B] = probe.until;
  await show();
  connectTo(B);
  await settle(session.release);
  expect(screen.getByText(`Sign in to ${A}.`)).toBeTruthy();
  await settle(probe.release);
  expect(app.state.target).toBe(B);
});

test("a server that answers late doesn't replace the one chosen since", async () => {
  await show();
  await screen.findByText("Lima's run");
  const { until, release } = signal();
  app.probes[A] = until;
  connectTo(A);
  connectTo(B);
  await screen.findByText(`Sign in to ${B}.`);
  await settle(release);
  expect(app.switches).toEqual([B]);
  expect(app.state.target).toBe(B);
});

test.each<[string, () => void]>([
  ["editing the address", () => type(/Server address/, "http://192.168.1.2")],
  ["choosing the other mode", () => choose(/Run locally/)],
  ["leaving the screen", () => cleanup()],
])("%s withdraws an attempt to connect", async (_, withdraw) => {
  await show();
  await screen.findByText("Lima's run");
  const { until, release } = signal();
  app.probes[A] = until;
  connectTo(A);
  withdraw();
  await settle(release);
  expect(app.switches).toEqual([]);
  expect(app.state.target).toBe("local");
});

test("the connection in the top bar leads to its settings", async () => {
  await show(<App />);
  fireEvent.click(await screen.findByRole("button", { name: "Local" }));
  expect(screen.getByRole("button", { name: "Settings" }).getAttribute("aria-current")).toBe("page");
  expect(screen.getAllByRole("heading", { level: 2 })[0]?.textContent).toBe("Desktop & Connection");
});

test("a new desktop can connect to a home server before adding a character", async () => {
  app.workbenches.local!.character = "";
  await show(<App />);
  await screen.findByText(/Add a character to start/);
  expect(screen.getByRole("heading", { name: "Desktop & Connection" })).toBeTruthy();
  expect(screen.getByRole("radio", { name: "Connect to server" })).toBeTruthy();
});
