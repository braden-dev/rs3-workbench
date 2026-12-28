// @vitest-environment jsdom
import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { App } from "./App";
import { AccountProvider } from "./state/account";
import { IdentityProvider } from "./state/identity";
import { SessionProvider } from "./state/session";
import { ToastProvider } from "./state/toasts";

// The API client takes these from the environment as soon as it is imported.
const server = vi.hoisted(() => {
  const server = {
    answers: {} as Record<string, unknown>, // by "METHOD path"; anything else is a 404
    sent: [] as string[],
  };
  globalThis.Request = class extends Request {
    constructor(input: string | URL | Request, init?: RequestInit) {
      super(typeof input === "string" ? new URL(input, "http://localhost") : input, init);
    }
  };
  globalThis.fetch = async (input) => {
    const request = input as Request;
    const key = `${request.method} ${new URL(request.url).pathname}`;
    server.sent.push(key);
    if (key in server.answers) return Response.json(server.answers[key]);
    return Response.json({ error: { code: "not_found", message: "No such thing" } }, { status: 404 });
  };
  return server;
});

const quest = (name: string) => ({
  name,
  page: name,
  has_guide: true,
  eligibility_source: "unknown",
  quest_type: "quest",
});

const report = (finished_at: string, status = "ok") => ({ status, finished_at, warnings: [] });
const syncStatus = (changes: object = {}) => ({
  running: false,
  watermark: null,
  last_sync: report("2026-12-28T05:00:00Z"),
  auto_sync_hours: 0,
  next_auto_sync_at: null,
  buckets: { infobox_quest: { coverage: "partial", is_stale: false, rows: 1, synced_at: null } },
  guides: 1,
  pages: 0,
  teleports: 0,
  ...changes,
});

async function show() {
  render(
    <IdentityProvider>
      <ToastProvider>
        <SessionProvider>
          <AccountProvider>
            <App />
          </AccountProvider>
        </SessionProvider>
      </ToastProvider>
    </IdentityProvider>,
  );
  await screen.findByText("Cook's Assistant");
}

const openTab = (name: string) => {
  const tabs = screen.getByRole("navigation", { name: "Workspace" });
  fireEvent.click(within(tabs).getByRole("button", { name }));
};
const asked = (request: string) => server.sent.filter((sent) => sent === request).length;

beforeEach(() => {
  localStorage.clear();
  sessionStorage.clear();
  server.sent = [];
  server.answers = {
    "GET /api/session": { principal_id: "me", is_admin: true },
    "GET /api/accounts": [{ id: "a", rsn: "Lima", account_mode: "main", is_members: true }],
    "GET /api/groups": [],
    "GET /api/pulse": [],
    "GET /api/runs": [],
    "GET /api/quests": [quest("Cook's Assistant")],
    "GET /api/sync/status": syncStatus(),
  };
});
afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

// ------------------------------------------------------------------------- background syncs

/** Longer than the three seconds between looks at a sync that is running. */
const SOON = { timeout: 6000 };

test.each([
  ["succeeds", { last_sync: report("2026-12-28T06:00:00Z") }],
  ["fails halfway", { last_sync: report("2026-12-28T06:00:00Z", "failed") }],
  ["stops without a report", {}],
])("a download that %s after Settings was left refreshes the quests", async (_, outcome) => {
  await show();
  openTab("Settings");
  server.answers["POST /api/sync/buckets"] = { started: true };
  server.answers["GET /api/sync/status"] = syncStatus({ running: true });
  fireEvent.click(await screen.findByRole("button", { name: "Download everything" }));
  await screen.findByText("Syncing…");
  openTab("Quests & Run");
  await screen.findByText("Cook's Assistant");
  await waitFor(() => expect(asked("GET /api/quests")).toBe(2)); // after the button itself
  const runsAsked = asked("GET /api/runs");

  server.answers["GET /api/quests"] = [quest("Cook's Assistant"), quest("Demon Slayer")];
  server.answers["GET /api/sync/status"] = syncStatus(outcome);
  await screen.findByText("Demon Slayer", undefined, SOON);
  expect(asked("GET /api/quests")).toBe(3);
  expect(asked("GET /api/runs")).toBe(runsAsked);
}, 15_000);

test("each part of a download shows up as soon as it is saved", async () => {
  server.answers["GET /api/sync/status"] = syncStatus({ running: true });
  await show();
  const saved = { coverage: "full", is_stale: false, rows: 2, synced_at: "2026-12-28T06:00:00Z" };
  server.answers["GET /api/quests"] = [quest("Cook's Assistant"), quest("Demon Slayer")];
  server.answers["GET /api/sync/status"] = syncStatus({
    running: true,
    buckets: { infobox_quest: saved },
  });
  await screen.findByText("Demon Slayer", undefined, SOON);
}, 15_000);

// ------------------------------------------------------------------------------ the drawer

const setWidth = (isNarrow: boolean) =>
  vi.stubGlobal("matchMedia", () => ({
    matches: isNarrow,
    addEventListener: () => undefined,
    removeEventListener: () => undefined,
  }));
const toggle = () => screen.getByRole("button", { name: "Get & Go / Ask" });
const isInert = (selector: string) => document.querySelector(selector)?.hasAttribute("inert");

test("on a narrow screen the drawer takes the focus, and gives it back", async () => {
  setWidth(true);
  const changes_at = new Date(Date.now() + 3_600_000).toISOString();
  server.answers["GET /api/pulse"] = [card("Daily reset", "countdown", { changes_at })];
  await show();
  await screen.findByText("Daily reset");
  expect(isInert(".primary")).toBe(false);
  toggle().focus();
  fireEvent.click(toggle());
  const drawer = screen.getByRole("dialog", { name: "Get & Go and Ask" });
  expect(document.activeElement).toBe(drawer);
  expect(isInert(".primary")).toBe(true);
  expect(isInert(".topbar")).toBe(true);
  expect(isInert(".pulse")).toBe(true);
  expect(drawer.closest("[inert]")).toBeNull();

  fireEvent.keyDown(document.activeElement!, { key: "Escape" });
  expect(screen.queryByRole("dialog")).toBeNull();
  expect(isInert(".primary")).toBe(false);
  expect(isInert(".topbar")).toBe(false);
  expect(document.activeElement).toBe(toggle());
});

test("the focus goes to the button for the drawer when nothing had it before", async () => {
  setWidth(true);
  await show();
  fireEvent.click(toggle()); // which doesn't focus it here, as in Safari
  fireEvent.click(screen.getByRole("button", { name: "Close" }));
  expect(document.activeElement).toBe(toggle());
});

test("beside the work, the side panel leaves the focus and the rest alone", async () => {
  setWidth(false);
  await show();
  toggle().focus();
  fireEvent.click(toggle());
  expect(screen.queryByRole("dialog")).toBeNull();
  expect(isInert(".primary")).toBe(false);
  expect(document.activeElement).toBe(toggle());
});

// ----------------------------------------------------------------------------- the top bar

test.each([
  ["narrow", true, ".primary"],
  ["wide", false, ".topbar"],
])("on a %s screen there is one set of tabs, in its place", async (_, isNarrow, place) => {
  setWidth(isNarrow);
  await show();
  const tabs = screen.getByRole("navigation", { name: "Workspace" });
  expect(tabs.closest(place)).not.toBeNull();
  openTab("Items");
  expect(within(tabs).getByRole("button", { name: "Items" }).getAttribute("aria-current")).toBe("page");
});

/** A window that can be resized while the app is in it. */
function resizable(isNarrow: boolean) {
  const listeners = new Set<() => void>();
  const query = {
    matches: isNarrow,
    addEventListener: (_: string, listener: () => void) => listeners.add(listener),
    removeEventListener: (_: string, listener: () => void) => listeners.delete(listener),
  };
  vi.stubGlobal("matchMedia", () => query);
  return (isNowNarrow: boolean) => {
    query.matches = isNowNarrow;
    // Browsers tell one listener at a time, and React can commit in between.
    for (const listener of [...listeners]) act(listener);
  };
}

test.each([
  ["narrower", false, ".topbar", ".primary"],
  ["wider", true, ".primary", ".topbar"],
])("a tab keeps the focus when the window gets %s", async (_, wasNarrow, from, to) => {
  const resize = resizable(wasNarrow);
  await show();
  const routines = () => screen.getByRole("button", { name: "Routines" });
  routines().focus();
  expect(routines().closest(from)).not.toBeNull();
  resize(!wasNarrow);
  expect(routines().closest(to)).not.toBeNull();
  expect(document.activeElement).toBe(routines());
  resize(wasNarrow);
  expect(routines().closest(from)).not.toBeNull();
  expect(document.activeElement).toBe(routines());
});

test("resizing the window leaves the focus alone when it isn't on a tab", async () => {
  const resize = resizable(false);
  await show();
  const search = screen.getByRole("searchbox", { name: /^Search quests/ });
  search.focus();
  resize(true);
  expect(document.activeElement).toBe(search);
  search.blur();
  resize(false);
  expect(document.activeElement).toBe(document.body);
});

const card = (id: string, state: string, rest: object = {}) => ({
  id,
  title: id,
  state,
  value: "",
  detail: "",
  changes_at: null,
  url: null,
  ...rest,
});

test("the World Pulse lists only what can be acted on", async () => {
  const changes_at = new Date(Date.now() + 90 * 60_000).toISOString();
  server.answers["GET /api/pulse"] = [
    card("Voice of Seren", "live", { value: "Trahaearn & Iorwerth", changes_at }),
    card("Daily reset", "countdown", { changes_at }),
    card("Wilderness Flash Event", "retired", { value: "Removed" }),
    card("Guthixian Cache", "on_demand", { value: "On demand" }),
  ];
  await show();
  const pulse = await screen.findByRole("list", { name: "World Pulse" });
  const shown = within(pulse).getAllByRole("listitem").map((item) => item.textContent);
  expect(shown).toEqual([
    "Voice of SerenTrahaearn & Iorwerth",
    expect.stringMatching(/^Daily reset1h (29|30)m$/),
  ]);
});

test("a World Pulse with nothing to act on takes no room, until there is something", async () => {
  const voice = (state: string, value: string, minutes: number) =>
    card("Voice of Seren", state, {
      value,
      changes_at: new Date(Date.now() + minutes * 60_000).toISOString(),
    });
  server.answers["GET /api/pulse"] = [voice("unavailable", "Not reported yet", 0.02)];
  await show();
  await waitFor(() => expect(asked("GET /api/pulse")).toBe(1));
  expect(screen.queryByRole("list", { name: "World Pulse" })).toBeNull();
  // It isn't on screen, but still says when to look again.
  server.answers["GET /api/pulse"] = [voice("live", "Hefin", 60)];
  await screen.findByText("Hefin", undefined, SOON);
}, 15_000);
