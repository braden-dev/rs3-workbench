// @vitest-environment jsdom
import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { App } from "./App";
import * as screenshot from "./features/feedback/screenshot";
import { AccountProvider } from "./state/account";
import { IdentityProvider } from "./state/identity";
import { SessionProvider } from "./state/session";
import { ToastProvider } from "./state/toasts";

// The API client takes these from the environment as soon as it is imported.
const server = vi.hoisted(() => {
  const server = {
    // By "METHOD path"; anything else is a 404. A function is asked what to say.
    answers: {} as Record<string, unknown>,
    sent: [] as string[],
  };
  globalThis.Request = class extends Request {
    constructor(input: string | URL | Request, init?: RequestInit) {
      super(typeof input === "string" ? new URL(input, "http://localhost") : input, init);
    }
  };
  globalThis.fetch = async (input) => {
    const request = input as Request;
    const { pathname, searchParams } = new URL(request.url);
    const key = `${request.method} ${pathname}`;
    server.sent.push(key);
    const answer = server.answers[key];
    if (answer instanceof Response) return answer.clone();
    if (typeof answer === "function") {
      const body = request.body ? await request.json() : null;
      return Response.json(answer(searchParams, body));
    }
    if (key in server.answers) return Response.json(answer);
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

async function show(ready = "Cook's Assistant") {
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
  await screen.findByText(ready);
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
  vi.restoreAllMocks();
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
  fireEvent.click(await screen.findByRole("button", { name: "Sync Wiki Data" }));
  await screen.findByText("Syncing…");
  openTab("Quests");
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
const toggle = () => screen.getByRole("button", { name: "Lookup & AI" });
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
  const drawer = screen.getByRole("dialog", { name: "Lookup and Ask AI" });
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

// ------------------------------------------------------------- the side panel, out of the way

const hide = () => screen.getByRole("button", { name: "Hide the side panel" });
const restore = () => screen.queryByRole("button", { name: "Show the side panel" });
const workspace = () => document.querySelector<HTMLElement>(".workspace")!;

test("the side panel can be put away for more room, also for the next time", async () => {
  setWidth(false);
  await show();
  expect(restore()).toBeNull();
  hide().focus();
  fireEvent.click(hide());
  expect(aside().hidden).toBe(true);
  expect(screen.queryByRole("separator")).toBeNull();
  expect(workspace().className).toBe("workspace workspace-alone");
  expect(restore()!.closest(".topbar")).not.toBeNull();
  expect(document.activeElement).toBe(restore());

  cleanup();
  await show();
  expect(aside().hidden).toBe(true);
  expect(document.activeElement).toBe(document.body); // nobody asked for it this time
  restore()!.focus();
  fireEvent.click(restore()!);
  expect(aside().hidden).toBe(false);
  expect(restore()).toBeNull();
  expect(edge()).toBeTruthy();
  expect(document.activeElement).toBe(aside());
  expect(localStorage.getItem("rs3wb.aside")).toBeNull();
});

test("Escape is for the drawer, and doesn't put away what is beside the work", async () => {
  setWidth(false);
  await show();
  fireEvent.click(hide());
  fireEvent.click(restore()!);
  fireEvent.keyDown(document.body, { key: "Escape" });
  expect(aside().hidden).toBe(false);
});

test("what is put away on a wide screen is a drawer like any other on a narrow one", async () => {
  const resize = resizable(false);
  await show();
  fireEvent.click(hide());
  resize(true);
  expect(restore()).toBeNull();
  expect(screen.queryByRole("dialog")).toBeNull(); // nor does it come up by itself
  fireEvent.click(toggle());
  expect(screen.getByRole("dialog", { name: "Lookup and Ask AI" }).hidden).toBe(false);
  fireEvent.click(screen.getByRole("button", { name: "Close" }));
  resize(false);
  expect(aside().hidden).toBe(true);
  expect(restore()).not.toBeNull();
});

test("looking something up brings the side panel back, with Lookup in front", async () => {
  server.answers["GET /api/items/acquisition"] = acquisition;
  server.answers["GET /api/items/search"] = [];
  server.answers["GET /api/travel"] = [];
  await show();
  openTab("Items");
  await openItem("Coal");
  await screen.findByText("Goblin");
  fireEvent.click(screen.getByRole("button", { name: "Ask AI" }));
  expect(aside().dataset.panel).toBe("ask");
  fireEvent.click(hide());
  const mine = screen.getByRole("button", { name: "Al Kharid mine" });
  mine.focus();
  fireEvent.click(mine);
  expect(aside().hidden).toBe(false);
  expect(aside().dataset.panel).toBe("lookup");
  expect(document.activeElement).toBe(mine);
  const goTo = await within(aside()).findByRole<HTMLInputElement>("searchbox", { name: "Go to" });
  expect(goTo.value).toBe("Al Kharid mine");
  expect(localStorage.getItem("rs3wb.aside")).toBeNull();
});

// ----------------------------------------------------------------- the wiki beside the work

const HUB = {
  quest_page: "Cook's Assistant",
  url: "https://runescape.wiki/w/Cook%27s_Assistant",
  subquests: [{ title: "Part", page: "Part", url: "https://runescape.wiki/w/Part" }],
};
const article = (query: URLSearchParams) => ({
  title: query.get("title"),
  page: query.get("title"),
  revid: 1,
  url: "https://runescape.wiki/w/Page",
  sections: [],
  html: `<p>All about ${query.get("title")}</p>`,
  fetched_at: new Date().toISOString(),
  from_cache: false,
});
const reader = () => screen.queryByRole("region", { name: /on the RuneScape Wiki$/ });
const aside = () => document.querySelector<HTMLElement>(".aside")!;

/** With a link to the wiki on screen, and followed. */
async function readBesideTheWork() {
  server.answers["GET /api/quests/guide"] = { ...HUB, steps: [] };
  server.answers["GET /api/wiki/page"] = article;
  await show();
  fireEvent.click(screen.getByRole("button", { name: /^Cook's Assistant/ }));
  fireEvent.click(await screen.findByRole("link", { name: "Wiki overview" }));
  await screen.findByText("All about Cook's Assistant");
}

test("the wiki takes the place of the side panel, and gives it back as it was", async () => {
  server.answers["GET /api/items/search"] = [];
  await readBesideTheWork();
  expect(reader()!.parentElement).toBe(document.querySelector(".workspace"));
  expect(aside().hidden).toBe(true);
  expect(isInert(".wiki-behind")).toBe(false);

  fireEvent.click(screen.getByRole("button", { name: "Lookup & AI", description: /aside/ }));
  expect(reader()).toBeNull();
  expect(aside().hidden).toBe(false);
  const reopen = () => within(aside()).getByRole("button", { name: "Wiki (1)" });
  expect(document.activeElement).toBe(reopen());
  const question = within(aside()).getAllByRole("textbox").at(-1)!;
  fireEvent.change(question, { target: { value: "Where to?" } });

  fireEvent.click(reopen());
  expect(reader()!.textContent).toContain("All about Cook's Assistant");
  expect(aside().hidden).toBe(true);
  expect(document.activeElement).toBe(reader());
  fireEvent.keyDown(reader()!, { key: "Escape" });
  expect((question as HTMLInputElement).value).toBe("Where to?");
  expect(document.activeElement).toBe(reopen());

  fireEvent.click(reopen());
  fireEvent.click(within(reader()!).getByRole("button", { name: "Close the wiki" }));
  expect(aside().hidden).toBe(false);
  expect(screen.queryByRole("button", { name: /^Wiki \(/ })).toBeNull();
});

test.each([false, true])("minimize and resume Wiki tabs (narrow: %s)", async (narrow) => {
  setWidth(narrow);
  await readBesideTheWork();
  // Open another article via the reader, keeping the first tab in the background.
  const input = screen.getByLabelText("Search RS3 Wiki");
  server.answers["GET /api/wiki/search"] = [{ title: "Bank", snippet: "Storage" }];
  fireEvent.change(input, { target: { value: "Bank" } });
  fireEvent.click(await screen.findByLabelText("Open Bank in new tab"));
  fireEvent.click(screen.getByRole("tab", { name: "Bank" }));
  await screen.findByText("All about Bank");
  const minimize = screen.getByLabelText("Minimize wiki");
  minimize.focus();
  fireEvent.click(minimize);
  expect(screen.queryByLabelText("Search RS3 Wiki")).toBeNull();
  expect(isInert(".wiki-behind")).toBe(false);
  if (narrow) {
    expect(localStorage.getItem("rs3wb.aside")).toBeNull();
  } else {
    expect(workspace().className).toBe("workspace workspace-alone");
    expect(aside().hidden).toBe(true);
    expect(screen.queryByRole("separator")).toBeNull();
    expect(restore()).toBeTruthy();
  }
  const resume = screen.getByLabelText("Resume Wiki (2 open tabs)");
  expect(resume.textContent).toBe("2");
  expect(document.activeElement).toBe(resume);
  fireEvent.click(resume);
  expect(screen.getByRole(narrow ? "dialog" : "region", { name: "Bank, on the RuneScape Wiki" })).toBeTruthy();
  expect(screen.getByRole("tab", { selected: true }).textContent).toBe("Bank");
  expect(screen.getByRole("tab", { name: "Cook's Assistant" })).toBeTruthy();
  expect(resume.querySelector("small")).toBeNull();
  fireEvent.click(screen.getByLabelText("Close the wiki"));
  expect(screen.getByLabelText("Open Wiki")).toBe(resume);
  fireEvent.click(resume);
  expect(screen.queryByRole("tab")).toBeNull();
  expect(screen.getByText(/Search for an item, quest or activity/)).toBeTruthy();
});

test("the top bar toggles the docked wiki and browser history restores each view", async () => {
  await readBesideTheWork();
  fireEvent.click(screen.getByLabelText("Hide the wiki"));
  expect(workspace().className).toBe("workspace workspace-alone");
  fireEvent.click(screen.getByLabelText("Resume Wiki (1 open tab)"));
  expect(reader()!.textContent).toContain("All about Cook's Assistant");
  history.back();
  await screen.findByLabelText("Resume Wiki (1 open tab)");
  expect(workspace().className).toBe("workspace workspace-alone");
  history.forward();
  await screen.findByText("All about Cook's Assistant");
  expect(workspace().className).toBe("workspace workspace-wiki");
});

test("the wiki has its place also where the side panel was put away", async () => {
  localStorage.setItem("rs3wb.aside", "collapsed");
  await readBesideTheWork();
  expect(workspace().className).toBe("workspace workspace-wiki");
  expect(screen.getAllByRole("separator")).toHaveLength(1);
  expect(restore()).toBeNull(); // its own button does that
  fireEvent.keyDown(reader()!, { key: "Escape" });
  expect(workspace().className).toBe("workspace workspace-alone");

  fireEvent.click(restore()!);
  fireEvent.click(within(aside()).getByRole("button", { name: "Wiki (1)" }));
  fireEvent.click(within(reader()!).getByRole("button", { name: "Lookup & AI" }));
  expect(aside().hidden).toBe(false);
  expect(document.activeElement).toBe(within(aside()).getByRole("button", { name: "Wiki (1)" }));
  fireEvent.click(hide());
  expect(aside().hidden).toBe(true);
});

test("without the assistant there are no tabs, but still a way to put Lookup away", async () => {
  localStorage.setItem("rs3wb.ai", "off");
  await readBesideTheWork();
  fireEvent.click(screen.getByRole("button", { name: "Lookup", description: /aside/ }));
  expect(screen.queryByRole("group", { name: "Side panel" })).toBeNull();
  expect(within(aside()).getByRole("button", { name: "Wiki (1)" })).toBeTruthy();
  fireEvent.click(hide());
  expect(restore()!.title).toBe("Show Lookup");
});

test("on a narrow screen the wiki can be put aside for the drawer, and brought back", async () => {
  setWidth(true);
  await readBesideTheWork();
  const modal = () => screen.getByRole("dialog", { name: /on the RuneScape Wiki$/ });
  expect(isInert(".wiki-behind")).toBe(true);
  fireEvent.click(within(modal()).getByRole("button", { name: "Lookup & AI" }));
  const drawer = screen.getByRole("dialog", { name: "Lookup and Ask AI" });
  expect(document.activeElement).toBe(drawer);
  fireEvent.click(within(drawer).getByRole("button", { name: "Wiki (1)" }));
  expect(modal().textContent).toContain("All about Cook's Assistant");
  fireEvent.keyDown(modal(), { key: "Escape" });
  expect(screen.getByRole("dialog")).toBe(drawer); // one at a time
  fireEvent.click(within(drawer).getByRole("button", { name: "Close" }));
  expect(document.activeElement).toBe(toggle());
});

const edge = () => screen.queryByRole("separator", { name: "Width of the side panel" });
const asideWidth = () =>
  document.querySelector<HTMLElement>(".workspace")!.style.getPropertyValue("--aside-width");

test("the side panel can be made wider and narrower, within limits, and stays so", async () => {
  // In jsdom, 1024px and 16px to a rem.
  await show();
  expect(asideWidth()).toBe("21.8rem");
  const workspace = document.querySelector<HTMLElement>(".workspace")!;
  workspace.getBoundingClientRect = () => new DOMRect(0, 0, 1024, 800);
  edge()!.setPointerCapture = vi.fn();
  fireEvent.pointerMove(edge()!, { clientX: 600 }); // only passing by
  expect(asideWidth()).toBe("21.8rem");
  fireEvent.pointerDown(edge()!, { button: 0, pointerId: 7 });
  fireEvent.pointerMove(edge()!, { clientX: 604 });
  expect(asideWidth()).toBe("26.3rem");
  fireEvent.pointerMove(edge()!, { clientX: 5 });
  expect(asideWidth()).toBe("33.3rem"); // 52% of the window
  fireEvent.pointerMove(edge()!, { clientX: 1020 });
  expect(asideWidth()).toBe("20rem");
  fireEvent.pointerUp(edge()!);
  fireEvent.keyDown(edge()!, { key: "ArrowLeft" });
  expect(asideWidth()).toBe("22rem");
  expect(edge()!.getAttribute("aria-valuenow")).toBe("22");
  expect(edge()!.nextElementSibling).toBe(aside());

  cleanup();
  await show();
  expect(asideWidth()).toBe("22rem");
  fireEvent.doubleClick(edge()!);
  expect(asideWidth()).toBe("21.8rem");
  expect(localStorage.getItem("rs3wb.asideWidth")).toBeNull();
});

test("a width chosen on a larger window gives way, and is back with it", async () => {
  localStorage.setItem("rs3wb.asideWidth", "50");
  await show();
  expect(asideWidth()).toBe("33.3rem");
  vi.stubGlobal("innerWidth", 1920);
  fireEvent(window, new Event("resize"));
  expect(asideWidth()).toBe("50rem");
});

test("there is one line to drag beside the work, and none on a narrow screen", async () => {
  await readBesideTheWork();
  expect(screen.getAllByRole("separator")).toHaveLength(1);
  expect(edge()).toBeNull();
  fireEvent.click(within(reader()!).getByRole("button", { name: "Close the wiki" }));
  expect(edge()).toBeTruthy();
  cleanup();
  setWidth(true);
  await show();
  expect(screen.queryByRole("separator")).toBeNull();
});

test("the two halves of the side panel say what they are for", async () => {
  setWidth(true);
  await show();
  fireEvent.click(toggle());
  const views = within(screen.getByRole("group", { name: "Side panel" }));
  expect(views.getByRole("button", { name: "Lookup", pressed: true })).toBeTruthy();
  fireEvent.click(views.getByRole("button", { name: "Ask AI" }));
  expect(aside().dataset.panel).toBe("ask");
  expect(screen.getByRole("heading", { name: "Ask AI" })).toBeTruthy();
  const question = screen.getByRole<HTMLInputElement>("textbox", { name: "Question" });
  expect(question.placeholder).toBe(
    "Ask AI about any quest, your stats, or what to do next…",
  );
  expect(document.body.textContent).not.toContain("Get & Go");
});

test.each([
  ["wider", true],
  ["narrower", false],
])("the wiki stays open and keeps the focus when the window gets %s", async (_, wasNarrow) => {
  const resize = resizable(wasNarrow);
  await readBesideTheWork();
  const find = () => screen.getByLabelText(/on the RuneScape Wiki$/);
  expect(document.activeElement).toBe(find());
  resize(!wasNarrow);
  expect(find().getAttribute("role")).toBe(wasNarrow ? "region" : "dialog");
  expect(isInert(".wiki-behind")).toBe(!wasNarrow);
  expect(document.activeElement).toBe(find());
});

// --------------------------------------------------------------------------------- items

const routeTo = (item: string) => ({
  method: "gather",
  title: `Mine ${item}`,
  status: "met",
  requirements: [],
  tools: [],
  facility: null,
  locations: ["Al Kharid mine", "Mining Guild (60 Mining)"],
  output_name: null,
  conversion: null,
  batch_yield: null,
  batches: null,
  is_probabilistic: false,
  drop_kind: null,
  chance: null,
  price: null,
  unit_cost: null,
  price_text: null,
  total_cost_gp: null,
  inputs: [],
  teammates: [],
  notes: [],
  blocked_by: [],
  risk: { level: "none_known", reasons: [], warn: false },
  evidence: { source: "Curated", page: item, url: "https://runescape.wiki/w/Rock" },
});
const acquisition = (query: URLSearchParams) => {
  const item = query.get("item")!;
  const drop = (title: string, drop_kind: string | null) => ({
    ...routeTo(item),
    ...{ method: "drop", title, drop_kind, locations: [] },
  });
  return {
    coverage: { complete: [], missing: [], partial: [] },
    craft_vs_buy: null,
    nodes_used: 1,
    suppressed: [],
    teammate_can_craft: false,
    truncated: false,
    root: {
      ...{ item, page: item, quantity: 1, state: "resolved", status: "met", tradeable: true },
      ...{ best_cost_gp: null, hidden_routes: 0, blocked_routes: [] },
      routes: [
        routeTo(item),
        drop("Divine rock", "gathering"),
        drop("Old chest", "loot"),
        drop("Goblin", "combat"),
        drop("Stranger", null),
      ],
    },
  };
};
const itemSearch = () => screen.getByRole<HTMLInputElement>("searchbox", { name: "Find an item" });
const openItem = async (name: string) => {
  fireEvent.change(itemSearch(), { target: { value: name } });
  fireEvent.submit(itemSearch().closest("form")!);
  await screen.findByRole("heading", { name });
};
const recent = () => {
  const list = screen.queryByRole("list", { name: "Recent items" });
  return list ? within(list).getAllByRole("button").map((button) => button.textContent) : [];
};

test("the item and the search stay while another tab is looked at", async () => {
  server.answers["GET /api/items/acquisition"] = acquisition;
  server.answers["GET /api/items/search"] = [];
  server.answers["GET /api/wishlist"] = [];
  await show();
  openTab("Items");
  await openItem("Coal");
  expect(recent()).toEqual([]); // it is on screen already
  await openItem("Iron ore");
  expect(recent()).toEqual(["Coal"]);
  fireEvent.change(itemSearch(), { target: { value: "rune b" } });

  openTab("Quests");
  await screen.findByText("Cook's Assistant");
  openTab("Items");
  await screen.findByRole("heading", { name: "Iron ore" });
  expect(itemSearch().value).toBe("rune b");
  fireEvent.click(screen.getByRole("button", { name: "Coal" }));
  await screen.findByRole("heading", { name: "Coal" });
  expect(recent()).toEqual(["Iron ore"]);
  expect(itemSearch().value).toBe("");
});

test("an item can be opened on a server from before 0.2, which says less of it", async () => {
  const oldRoute = (title: string, changes: object = {}) => {
    const { locations: _where, drop_kind: _kind, ...route } = routeTo(title);
    return { ...route, title, ...changes };
  };
  const part = {
    ...{ item: "Limestone", page: "Limestone", quantity: 1, state: "resolved", status: "met" },
    ...{ tradeable: true, best_cost_gp: null, hidden_routes: 0 },
    routes: [oldRoute("Old quarry")],
    blocked_routes: [oldRoute("Guarded quarry", { status: "unmet" })],
  };
  server.answers["GET /api/items/acquisition"] = (query: URLSearchParams) => {
    const result = acquisition(query);
    const drop = oldRoute("Old foe", { method: "drop" });
    const routes = [oldRoute("Old mine", { inputs: [part] }), drop];
    const blocked_routes = [oldRoute("Locked mine", { status: "unmet" })];
    return { ...result, root: { ...result.root, routes, blocked_routes } };
  };
  server.answers["GET /api/items/search"] = [];
  await show();
  openTab("Items");
  await openItem("Coal");
  for (const title of ["Old mine", "Old foe", "Locked mine", "Old quarry", "Guarded quarry"]) {
    expect(await screen.findByText(title)).toBeTruthy();
  }
  expect(screen.queryByRole("list", { name: "Where" })).toBeNull();
  openTab("Settings");
  expect(await screen.findByRole("button", { name: "Sync Wiki Data" })).toBeTruthy();
});

test("the last eight items are kept, each once", async () => {
  server.answers["GET /api/items/acquisition"] = acquisition;
  server.answers["GET /api/items/search"] = [];
  await show();
  openTab("Items");
  for (let n = 1; n <= 9; n++) await openItem(`Item ${n}`);
  expect(recent()).toEqual([8, 7, 6, 5, 4, 3, 2].map((n) => `Item ${n}`));
  await openItem("item 3");
  expect(recent()).toEqual([9, 8, 7, 6, 5, 4, 2].map((n) => `Item ${n}`));
});

test("another character starts without the items and articles of the last one", async () => {
  server.answers["GET /api/items/acquisition"] = acquisition;
  server.answers["GET /api/items/search"] = [];
  server.answers["GET /api/wiki/page"] = article;
  server.answers["GET /api/accounts"] = [
    { id: "a", rsn: "Lima", account_mode: "main", is_members: true },
    { id: "b", rsn: "Kilo", account_mode: "main", is_members: true },
  ];
  await show();
  openTab("Items");
  await openItem("Coal");
  await openItem("Iron ore");
  fireEvent.click(await screen.findByRole("link", { name: "Goblin on the wiki" }));
  expect(reader()).not.toBeNull();
  fireEvent.change(screen.getByRole("combobox", { name: "Character" }), { target: { value: "b" } });
  await screen.findByText("Cook's Assistant");
  expect(reader()).toBeNull();
  expect(screen.queryByRole("button", { name: /^Wiki \(/ })).toBeNull();
  openTab("Items");
  expect(recent()).toEqual([]);
  expect(screen.queryByRole("heading", { name: "Iron ore" })).toBeNull();
  expect(itemSearch().value).toBe("");
});

test("a place to gather leads to the ways there, also from behind the wiki", async () => {
  server.answers["GET /api/items/acquisition"] = acquisition;
  server.answers["GET /api/items/search"] = [];
  server.answers["GET /api/wiki/page"] = article;
  server.answers["GET /api/travel"] = [];
  await show();
  openTab("Items");
  await openItem("Coal");
  await screen.findByText("Goblin");
  const methods = [...document.querySelectorAll(".method")].map((method) => method.textContent);
  expect(methods).toEqual(["Gather", "Gather", "Loot", "Drop", "Drop"]);
  expect(screen.queryByText(/Risk unknown/)).toBeNull();

  fireEvent.click(screen.getByRole("link", { name: "Goblin on the wiki" }));
  expect(aside().hidden).toBe(true);
  const places = screen.getByRole("list", { name: "Where" });
  expect(within(places).getAllByRole("button").map((place) => place.textContent)).toEqual([
    "Al Kharid mine",
    "Mining Guild (60 Mining)",
  ]);
  fireEvent.click(within(places).getByRole("button", { name: "Al Kharid mine" }));
  expect(aside().hidden).toBe(false);
  // This server is one from before 0.3, which has no maps.
  const goTo = await within(aside()).findByRole<HTMLInputElement>("searchbox", { name: "Go to" });
  expect(goTo.value).toBe("Al Kharid mine");
  expect(within(aside()).getByRole("button", { name: "Wiki (1)" })).toBeTruthy();
});

const landing = { x: 3213, y: 3376, plane: 0, map_id: 28 };
const place = {
  ...{ title: "Reldo", page: "Reldo", kind: "place", summary: "", location_text: "Library" },
  ...{ image_url: null, image_large_url: null, image_alt: "", choices: [], from_cache: false },
  ...{ map_version: "2026-12-14", url: "https://runescape.wiki/w/Reldo" },
  fetched_at: "2026-12-28T00:00:00Z",
  spots: [
    { ...landing, y: 3495, label: "Reldo", map_name: "Surface", zoom: 2, points: [], polygons: [] },
  ],
  travel: [
    {
      ...{ id: "varrock", name: "Varrock lodestone", kind: "lodestone", destination: "Varrock" },
      ...{ areas: [], tags: [], notes: "", url: "https://runescape.wiki/w/Varrock_lodestone" },
      ...{ availability: "available", requirements: [], matched_on: "", coords: landing },
      ...{ distance_tiles: 119, direction: "N", walk_seconds: 36 },
    },
  ],
};

const middleClick = () =>
  new MouseEvent("auxclick", { button: 1, bubbles: true, cancelable: true });

test.each([
  ["a click", false, (link: Element) => fireEvent.click(link)],
  ["a click", true, (link: Element) => fireEvent.click(link)],
  ["Ctrl and a click", false, (link: Element) => fireEvent.click(link, { ctrlKey: true })],
  ["Ctrl and a click", true, (link: Element) => fireEvent.click(link, { ctrlKey: true })],
  ["the middle button", false, (link: Element) => fireEvent(link, middleClick())],
  ["the middle button", true, (link: Element) => fireEvent(link, middleClick())],
])("%s on a link in the large map (narrow: %s) leaves it for the wiki", async (_, narrow, press) => {
  setWidth(narrow);
  server.answers["GET /api/items/search"] = [];
  server.answers["GET /api/places/resolve"] = place;
  server.answers["GET /api/wiki/page"] = article;
  await show();
  if (narrow) fireEvent.click(toggle());
  const field = screen.getByRole("searchbox", { name: "Find an item, person or place" });
  fireEvent.change(field, { target: { value: "Reldo" } });
  fireEvent.submit(field.closest("form")!);
  const expand = await screen.findByRole("button", { name: "Expand the map" });
  fireEvent.click(expand);
  const dialog = document.querySelector("dialog")!;
  press(within(dialog).getByRole("link", { name: "Varrock lodestone on the wiki" }));
  const reader = document.querySelector<HTMLElement>(".wiki-reader")!;
  expect(document.querySelector("dialog")).toBeNull();
  expect(reader.contains(document.activeElement)).toBe(true);

  fireEvent.keyDown(document.activeElement!, { key: "Escape" });
  expect(document.querySelector(".wiki-reader")).toBeNull();
  // It was still there to go back to: the link was gone with the dialog, before the wiki opened.
  expect(document.activeElement).toBe(expand);
  expect(aside().hidden).toBe(false);
  if (narrow) expect(aside().className).toContain("aside-open");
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

test("Previous and Next keep ticks, and only the current step loads a reference", async () => {
  const run = {
    id: "r", title: "A puzzle", version: 1, status: "active", module_id: "core",
    active_step_id: "b", open_detour_id: null, parent_run_id: null, pins: [], breadcrumbs: [],
    steps_checked: 1, steps_total: 2, steps: [
      { id: "a", section: "Puzzle", title: "Find the gate.", checked: true, detail: { images: [
        { file: "Gate map.png", caption: "The gate", url: "https://example.org", thumb_url: "https://example.org" },
        { file: "../bad.png" },
      ] } },
      { id: "b", section: "Puzzle", title: "Open it.", checked: false, detail: {} },
    ],
  };
  server.answers["GET /api/runs"] = [run];
  server.answers["GET /api/runs/r"] = run;
  const cursor = vi.fn((_: unknown, body: { step_id: string }) => ({
    ...run, active_step_id: body.step_id, version: ++run.version,
  }));
  server.answers["PUT /api/runs/r/active-step"] = cursor;
  const toggle = vi.fn(() => ({ ...run, active_step_id: "a", steps_checked: 0,
    steps: run.steps.map((step) => ({ ...step, checked: false })) }));
  server.answers["PUT /api/runs/r/steps/a"] = toggle;
  await show("A puzzle");
  fireEvent.click(screen.getByText("Continue"));
  await screen.findByRole("heading", { name: "A puzzle" });
  expect(screen.getByLabelText("Reference image")).toBeTruthy();
  expect(screen.queryByRole("button", { name: /Enlarge/ })).toBeNull();
  fireEvent.click(screen.getByText("Previous"));
  await screen.findByText("Mark incomplete");
  expect(screen.getByText("Previous").hasAttribute("disabled")).toBe(true);
  const image = screen.getByRole("button", { name: "Enlarge The gate" });
  const url = "https://runescape.wiki/w/Special:FilePath/Gate%20map.png";
  expect(image.querySelector("img")?.src).toBe(url + "?width=640");
  fireEvent.click(image);
  const dialog = screen.getByRole("dialog", { name: "Step reference" });
  expect(dialog.querySelector("img")?.src).toBe(url);
  fireEvent.keyDown(dialog, { key: "Escape" });
  fireEvent.click(screen.getByText("Next step"));
  await screen.findByText("Done, next step");
  await waitFor(() => expect(cursor).toHaveBeenCalledTimes(2));
  expect(cursor.mock.calls.map(([, body]) => body.step_id)).toEqual(["a", "b"]);
  expect(toggle).not.toHaveBeenCalled();
  fireEvent.click(screen.getByText("Previous"));
  fireEvent.click(await screen.findByText("Mark incomplete"));
  await waitFor(() => expect(toggle).toHaveBeenCalledWith(expect.anything(), expect.objectContaining({ checked: false })));
});

const feedback = {
  id: "f", kind: "bug", status: "open", message: "The gate is missing.",
  principal_id: "me", rsn: "Lima", created_at: "2026-12-29T00:00:00Z",
  context: { app_version: "0.6.0", tab: "run" }, has_screenshot: true, admin_note: "",
};

test("any player can review, replace or omit a screenshot and see their own reports", async () => {
  server.answers["GET /api/session"] = { principal_id: "me", is_admin: false };
  const submit = vi.fn(() => feedback);
  server.answers["POST /api/feedback"] = submit;
  server.answers["GET /api/feedback"] = { reports: [feedback], open_count: 1 };
  vi.spyOn(screenshot, "captureView").mockResolvedValue("data:image/jpeg;base64,YQ==");
  vi.spyOn(screenshot, "readScreenshot").mockResolvedValue("data:image/jpeg;base64,Yg==");
  await show();
  fireEvent.click(screen.getByLabelText("Send feedback or report a bug"));
  const dialog = await screen.findByRole("dialog", { name: "Send feedback" });
  const form = within(dialog);
  expect(form.getByText("Send report").hasAttribute("disabled")).toBe(true);
  expect(form.getByRole("img").getAttribute("src")).toContain("YQ==");
  fireEvent.click(form.getByText("Feedback / idea"));
  expect(form.queryByRole("img")).toBeNull();
  const file = new File(["custom"], "custom.png", { type: "image/png" });
  fireEvent.paste(dialog, { clipboardData: { files: [file] } });
  expect((await form.findByRole("img")).getAttribute("src")).toContain("Yg==");
  fireEvent.click(form.getByText("Remove"));
  expect(form.queryByRole("img")).toBeNull();
  fireEvent.change(form.getByLabelText("Upload screenshot"), { target: { files: [file] } });
  await form.findByRole("img");
  fireEvent.click(form.getByLabelText("Include screenshot"));
  fireEvent.change(form.getByLabelText("Details"), { target: { value: " More maps " } });
  fireEvent.click(form.getByText("Send report"));
  await waitFor(() => expect(submit).toHaveBeenCalledWith(expect.anything(), {
    kind: "feedback", account_id: "a", message: "More maps", screenshot_data_url: null,
    context: { app_version: import.meta.env.VITE_APP_VERSION, web_build: import.meta.env.VITE_WEB_BUILD,
      tab: "run", mode: "web", viewport: expect.any(String) },
  }));
  openTab("Settings");
  expect(await screen.findByText(feedback.message)).toBeTruthy();
  expect(screen.getByText("My feedback & bug reports")).toBeTruthy();
  expect(screen.queryByLabelText("Admin note")).toBeNull();
  fireEvent.click(screen.getByText("View changelog"));
  expect(screen.getByText("v0.2.0")).toBeTruthy();
});

test("admins can filter, inspect a data URL and resolve a report", async () => {
  const filter = vi.fn(() => ({ reports: [feedback], open_count: 1 }));
  server.answers["GET /api/feedback"] = filter;
  const save = vi.fn(() => feedback);
  server.answers["PATCH /api/feedback/f"] = save;
  server.answers["GET /api/feedback/f/screenshot"] = (query: URLSearchParams) => {
    expect(query.get("format")).toBe("data_url");
    return { mime_type: "image/png", data_url: "data:image/png;base64,YQ==" };
  };
  await show();
  openTab("Settings");
  await screen.findByText("1 open");
  fireEvent.change(screen.getByLabelText("Filter reports"), { target: { value: "all" } });
  fireEvent.click(await screen.findByText("View screenshot"));
  expect((await screen.findByAltText("Attached screenshot")).getAttribute("src")).toContain("data:image/png;");
  fireEvent.change(screen.getByLabelText("Report status"), { target: { value: "resolved" } });
  fireEvent.change(screen.getByLabelText("Admin note"), { target: { value: "Fixed" } });
  fireEvent.click(screen.getByText("Save changes"));
  await waitFor(() => expect(save).toHaveBeenCalledWith(expect.anything(), { status: "resolved", admin_note: "Fixed" }));
});

test("a completed quest offers reading or an explicit replay, then flags the open run", async () => {
  const page = "Cook's Assistant";
  const run = {
    id: "r", title: page, version: 1, status: "active", module_id: "quests", target_entity: page,
    open_detour_id: null, parent_run_id: null, pins: [], breadcrumbs: [], steps_checked: 0,
    steps_total: 1, active_step_id: "a",
    steps: [{ id: "a", section: "Start", title: "Talk to the cook.", checked: false, detail: {} }],
  };
  server.answers["GET /api/quests"] = [{ ...quest(page), progress: "COMPLETED" }];
  server.answers["GET /api/wiki/page"] = article;
  server.answers["GET /api/runs/r"] = run;
  server.answers["POST /api/quests/launch"] = () => {
    server.answers["GET /api/runs"] = [run];
    return run;
  };
  server.answers["GET /api/quests/guide"] = { quest_page: page, steps: run.steps };
  await show();
  fireEvent.click(screen.getByRole("button", { name: /Cook's Assistant.*Completed/ }));
  await screen.findByText("Completed in-game");
  expect(screen.getByText("Track again")).toBeTruthy();
  expect(screen.queryByText("Start guide run anyway")).toBeNull();
  fireEvent.click(screen.getByText("Read on Wiki"));
  await screen.findByText("All about Cook's Assistant");
  expect(asked("POST /api/quests/launch")).toBe(0);
  fireEvent.click(screen.getByText("Track again"));
  await screen.findByRole("button", { name: "Guide options" });
  expect(screen.getByText("Completed in-game")).toBeTruthy();
  expect(asked("POST /api/quests/launch")).toBe(1);
});

test("routines open wiki articles and save optional details alongside the name", async () => {
  const routine = { title: "Sinkholes", wiki_page: "Sinkhole", target_count: 2, count: 0, id: "s" };
  server.answers["GET /api/routines"] = [{
    cadence: "daily", reset_key: "day", resets_at: "2026-12-31T00:00:00Z", routines: [routine],
  }];
  const submit = vi.fn(() => routine);
  server.answers["POST /api/routines"] = submit;
  server.answers["GET /api/wiki/page"] = article;
  await show();
  openTab("Routines");
  fireEvent.click(await screen.findByLabelText("Sinkholes on the wiki"));
  await screen.findByText("All about Sinkhole");
  const name = screen.getByLabelText("New daily routine");
  const form = within(name.closest("form")!);
  fireEvent.change(name, { target: { value: "Tree run" } });
  fireEvent.click(form.getByText("Details"));
  fireEvent.change(form.getByLabelText("Note"), { target: { value: "Bring seeds" } });
  fireEvent.change(form.getByLabelText("Wiki page"), { target: { value: "https://runescape.wiki/w/Tree_patch" } });
  fireEvent.change(form.getByLabelText("Target count"), { target: { value: "4" } });
  fireEvent.click(form.getByText("Add"));
  await waitFor(() => expect(submit).toHaveBeenCalledWith(expect.anything(), {
    title: "Tree run", cadence: "daily", note: "Bring seeds", target_count: 4,
    wiki_page: "https://runescape.wiki/w/Tree_patch",
  }));
  await waitFor(() => expect(form.getByText("Details").getAttribute("aria-expanded")).toBe("false"));
  fireEvent.change(name, { target: { value: "Bank" } });
  fireEvent.click(form.getByText("Add"));
  await waitFor(() => expect(submit).toHaveBeenLastCalledWith(expect.anything(), {
    title: "Bank", cadence: "daily", note: "", target_count: 1, wiki_page: "",
  }));
});

test("the Wiki button opens search, keeps tabs and supports a direct title", async () => {
  const search = vi.fn(() => [
    { title: "Light sources", snippet: "Lamps and candles", url: "https://runescape.wiki/w/Light_sources" },
    { title: "Candle", snippet: "A light source", url: "https://runescape.wiki/w/Candle" },
  ]);
  server.answers["GET /api/wiki/search"] = search;
  server.answers["GET /api/wiki/page"] = article;
  await show();
  const open = screen.getByLabelText("Open Wiki");
  fireEvent.click(open);
  const input = () => screen.getByLabelText("Search RS3 Wiki");
  expect(document.activeElement).toBe(input());
  expect(asked("GET /api/wiki/page")).toBe(0);
  fireEvent.change(input(), { target: { value: "li" } });
  fireEvent.change(input(), { target: { value: "light" } });
  fireEvent.click(await screen.findByText("Lamps and candles"));
  expect(search).toHaveBeenCalledTimes(1);
  await screen.findByText("All about Light sources");
  fireEvent.change(input(), { target: { value: "light" } });
  fireEvent.click(await screen.findByLabelText("Open Candle in new tab"));
  expect(screen.getByText("All about Light sources")).toBeTruthy();
  fireEvent.click(screen.getByRole("tab", { name: "Candle" }));
  await screen.findByText("All about Candle");
  fireEvent.change(input(), { target: { value: "Bank" } });
  fireEvent.submit(input().closest("form")!);
  await screen.findByText("All about Bank");
  fireEvent.click(screen.getByTitle("Put the wiki aside for now"));
  fireEvent.click(open);
  expect(screen.getByText("All about Bank")).toBeTruthy();
  expect(screen.getAllByRole("tab")).toHaveLength(2);
  fireEvent.change(input(), { target: { value: "light" } });
  const result = await screen.findByText("A light source");
  fireEvent(result, new MouseEvent("auxclick", { button: 1, bubbles: true }));
  expect(screen.getAllByRole("tab")).toHaveLength(3);
  expect(screen.getByText("All about Bank")).toBeTruthy();
  fireEvent.click(screen.getByLabelText("Close the wiki"));
  expect(screen.queryByLabelText("Search RS3 Wiki")).toBeNull();
});

test("a server without feedback explains how to enable it in both views", async () => {
  const missing = Response.json({ detail: "Not Found" }, { status: 404 });
  server.answers["GET /api/feedback"] = missing;
  server.answers["POST /api/feedback"] = missing;
  vi.spyOn(screenshot, "captureView").mockResolvedValue(null);
  await show();
  openTab("Settings");
  const hint = /Update the workbench server/;
  await screen.findByText(hint);
  fireEvent.click(screen.getByLabelText("Send feedback or report a bug"));
  const form = within(await screen.findByRole("dialog", { name: "Send feedback" }));
  fireEvent.change(form.getByLabelText("Details"), { target: { value: "Try this" } });
  fireEvent.click(form.getByText("Send report"));
  expect(await form.findByText(hint)).toBeTruthy();
});
