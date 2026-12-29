// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, test, vi } from "vitest";
import { App } from "../../App";
import type { Account, Quest } from "../../api/client";
import { AccountProvider } from "../../state/account";
import { IdentityProvider } from "../../state/identity";
import { SessionProvider } from "../../state/session";
import { ToastProvider } from "../../state/toasts";
import { filterQuests, groupQuests, INITIAL_VIEW, searchQuests, sortQuests, type QuestSort } from "./quests";

// The API client takes these from the environment as soon as it is imported.
const server = vi.hoisted(() => {
  const server = {
    answers: {} as Record<string, unknown>, // by "METHOD path"; anything else is a 404
    sent: [] as { request: string; body: unknown }[],
  };
  globalThis.Request = class extends Request {
    constructor(input: string | URL | Request, init?: RequestInit) {
      super(typeof input === "string" ? new URL(input, "http://localhost") : input, init);
    }
  };
  globalThis.fetch = async (input) => {
    const request = input as Request;
    const key = `${request.method} ${new URL(request.url).pathname}`;
    const text = await request.text();
    server.sent.push({ request: key, body: text ? JSON.parse(text) : null });
    const response = server.answers[key];
    if (response instanceof Response) return response.clone();
    if (key in server.answers) return Response.json(server.answers[key]);
    return Response.json({ error: { code: "not_found", message: "No such thing" } }, { status: 404 });
  };
  return server;
});

const quest = (name: string, facts: Partial<Quest> = {}): Quest => ({
  name,
  page: name,
  has_guide: true,
  eligibility_source: "unknown",
  is_members: true,
  quest_type: "quest",
  ...facts,
});

/** For a synced character, in no useful order. */
const QUESTS = [
  quest("Plague's End", {
    optimal_rank: 263,
    difficulty: "Grandmaster",
    series: "Elf (Prifddinas)",
    nth_in_series: "9",
    start_area: "Tirannwn",
    official_timeline: "World Guardian",
    qp: 2,
    progress: "NOT_STARTED",
    eligible: false,
    locked_reasons: ["Needs 75 Agility (have 33)"],
  }),
  quest("A Soul's Bane", {
    optimal_rank: 53,
    difficulty: "Novice",
    official_timeline: "Legendary",
    qp: 1,
    is_members: false,
    progress: "NOT_STARTED",
    eligible: true,
  }),
  quest("Bar Crawl", {
    quest_type: "miniquest",
    difficulty: "Intermediate",
    progress: "NOT_STARTED",
    eligible: true,
  }),
  quest("Cook's Assistant", {
    optimal_rank: 3,
    difficulty: "Novice",
    start_area: "Lumbridge",
    official_timeline: "Pathfinder",
    qp: 1,
    is_members: false,
    progress: "COMPLETED",
    eligible: false,
  }),
  quest("Another Cook's Quest", {
    optimal_rank: 70,
    quest_type: "subquest",
    subquest_of: "Recipe for Disaster",
    difficulty: "Special",
    qp: 1,
    progress: "STARTED",
    eligible: true,
  }),
  quest("Plague City", {
    optimal_rank: 34,
    difficulty: "Novice",
    series: "Elf (Prifddinas)",
    nth_in_series: "1",
    start_area: "Ardougne",
    official_timeline: "Heroic",
    qp: 1,
    progress: "NOT_STARTED",
    eligible: true,
  }),
];

/** What the server says of the same quests before the first sync. */
const UNSYNCED = QUESTS.map((q) => ({ ...q, progress: null, eligible: null, locked_reasons: [] }));

const names = (quests: Quest[]) => quests.map((q) => q.name);

describe("sorting", () => {
  test.each<[QuestSort, string[]]>([
    ["optimal", ["Cook's Assistant", "Plague City", "A Soul's Bane", "Another Cook's Quest", "Plague's End", "Bar Crawl"]],
    ["name", ["A Soul's Bane", "Another Cook's Quest", "Bar Crawl", "Cook's Assistant", "Plague City", "Plague's End"]],
    ["difficulty", ["Cook's Assistant", "Plague City", "A Soul's Bane", "Bar Crawl", "Plague's End", "Another Cook's Quest"]],
    ["timeline", ["Cook's Assistant", "Plague City", "A Soul's Bane", "Plague's End", "Another Cook's Quest", "Bar Crawl"]],
    ["status", ["Another Cook's Quest", "Plague City", "A Soul's Bane", "Bar Crawl", "Plague's End", "Cook's Assistant"]],
    ["series", ["Plague City", "Plague's End", "Cook's Assistant", "A Soul's Bane", "Another Cook's Quest", "Bar Crawl"]],
    ["qp", ["Plague's End", "Cook's Assistant", "Plague City", "A Soul's Bane", "Another Cook's Quest", "Bar Crawl"]],
  ])("by %s, with ties in optimal order and the unknown last", (sort, expected) => {
    expect(names(sortQuests(QUESTS, sort))).toEqual(expected);
  });

  test("puts a series together under its name", () => {
    const groups = groupQuests(sortQuests(QUESTS, "series"), "series");
    expect(groups.map((g) => [g.title, g.quests.length])).toEqual([
      ["Elf (Prifddinas)", 2],
      ["Not part of a series", 4],
    ]);
  });
});

describe("filtering", () => {
  const filtered = (changes: object, quests = QUESTS, isSynced = true) =>
    names(filterQuests(quests, { ...INITIAL_VIEW, ...changes }, isSynced)).sort();

  test("ready to start is neither done, begun nor locked", () => {
    expect(filtered({ ready: true })).toEqual(["A Soul's Bane", "Bar Crawl", "Plague City"]);
  });

  test("ready and in progress together mean either", () => {
    expect(filtered({ ready: true, inProgress: true })).toEqual([
      "A Soul's Bane",
      "Another Cook's Quest",
      "Bar Crawl",
      "Plague City",
    ]);
  });

  test("completed quests can be hidden", () => {
    expect(filtered({ hideCompleted: true })).not.toContain("Cook's Assistant");
    expect(filtered({ hideCompleted: true })).toHaveLength(5);
  });

  test("playable leaves out only what is locked", () => {
    expect(filtered({ playable: true })).not.toContain("Plague's End");
    expect(filtered({ playable: true })).toHaveLength(5);
  });

  test("a members' quest begun earlier isn't playable for a free player", () => {
    const [plague, ...rest] = QUESTS;
    const begun = { ...plague!, progress: "STARTED", locked_reasons: ["Members only"] } as Quest;
    expect(filtered({ inProgress: true }, [begun, ...rest])).toContain("Plague's End");
    expect(filtered({ playable: true }, [begun, ...rest])).not.toContain("Plague's End");
  });

  test("a quest that may be for members only isn't ready, nor known to be locked", () => {
    const unsure = quest("New Quest", { progress: "NOT_STARTED", eligible: null, is_members: null });
    expect(filtered({ ready: true }, [unsure])).toEqual([]);
    expect(filtered({ playable: true }, [unsure])).toEqual(["New Quest"]);
  });

  test("without miniquests, subquests stay", () => {
    const shown = filtered({ miniquests: false });
    expect(shown).not.toContain("Bar Crawl");
    expect(shown).toContain("Another Cook's Quest");
  });

  test("by membership", () => {
    expect(filtered({ members: "f2p" })).toEqual(["A Soul's Bane", "Cook's Assistant"]);
    expect(filtered({ members: "members" })).toHaveLength(4);
  });

  test("before a sync, filters on progress hide nothing they aren't sure of", () => {
    const view = { ready: true, inProgress: true, hideCompleted: true };
    expect(filtered(view, UNSYNCED, false)).toHaveLength(QUESTS.length);
    // Known without a sync, such as a members' quest for a free player.
    const [first, ...rest] = UNSYNCED;
    expect(filtered(view, [{ ...first!, eligible: false }, ...rest], false)).toHaveLength(5);
  });

  test("the search covers names, series and start areas, and doesn't mind punctuation", () => {
    expect(names(searchQuests(QUESTS, "plagues end"))).toEqual(["Plague's End"]);
    expect(names(searchQuests(QUESTS, "PRIFDDINAS"))).toEqual(["Plague's End", "Plague City"]);
    expect(names(searchQuests(QUESTS, "lumbridge"))).toEqual(["Cook's Assistant"]);
    expect(searchQuests(QUESTS, "  ")).toHaveLength(QUESTS.length);
  });
});

// ------------------------------------------------------------------------- on screen

const SYNCED_ACCOUNT: Partial<Account> = { qp: 123, qp_max: 477, synced_at: "2026-12-28T05:00:00Z" };
const RUN = {
  id: "run-1",
  title: "Plague City",
  status: "active",
  version: 7,
  parent_run_id: null,
  open_detour_id: null,
  breadcrumbs: [],
  pins: [],
  module_id: "core",
  active_step_id: "s1",
  steps_checked: 0,
  steps_total: 2,
  steps: [
    { id: "s1", title: "Talk to Edmond", section: "Start", checked: false, detail: {} },
    { id: "s2", title: "Dig a tunnel", section: "Start", checked: false, detail: {} },
  ],
};

function show({ quests = QUESTS, account = SYNCED_ACCOUNT, runs = [] as object[], run = RUN } = {}) {
  server.answers = {
    ...server.answers,
    "GET /api/session": { principal_id: "me", is_admin: true },
    "GET /api/accounts": [{ id: "a", rsn: "Lima", account_mode: "main", is_members: true, ...account }],
    "GET /api/groups": [],
    "GET /api/pulse": [],
    "GET /api/runs": runs,
    "GET /api/runs/run-1": run,
    "GET /api/quests": quests,
    "GET /api/routines": [
      { cadence: "daily", resets_at: "2099-01-01T00:00:00Z", reset_key: "d", routines: [] },
    ],
  };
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
}

const button = (name: string | RegExp) => screen.getByRole("button", { name });
const click = (name: string | RegExp) => fireEvent.click(button(name));
const search = (text: string) =>
  fireEvent.change(screen.getByRole("searchbox", { name: /Search quests/ }), { target: { value: text } });
/** The names of the quests listed, from top to bottom. */
const listed = () =>
  [...document.querySelectorAll(".quest-name strong")].map((name) => name.textContent);
const requests = (request: string) => server.sent.filter((r) => r.request === request);
const stat = (label: string) =>
  screen.getAllByText(label).find((e) => e.tagName === "DT")?.nextElementSibling?.textContent;

beforeEach(() => {
  localStorage.clear();
  sessionStorage.clear();
  server.answers = {};
  server.sent = [];
});
afterEach(cleanup);

test("with no run, the quest browser opens, in optimal order", async () => {
  show();
  await waitFor(() => expect(listed()).toHaveLength(6));
  expect(listed()[0]).toBe("Cook's Assistant");
  expect(screen.queryByRole("button", { name: "Browse Quests" })).toBeNull();
  expect(stat("Quest Points")).toBe("123 / 477");
  expect(stat("Completed")).toBe("1 16%");
  expect(stat("Ready to start")).toBe("3");
  expect(stat("In progress")).toBe("1");
  expect(screen.getByText("Needs 75 Agility (have 33)")).toBeTruthy();
});

test("a quest begun as a member says why a free player can't go on with it", async () => {
  const begun = quest("Plague City", {
    progress: "STARTED",
    eligible: false,
    locked_reasons: ["Members only"],
  });
  const unsure = quest("New Quest", { progress: "NOT_STARTED", eligible: null, is_members: null });
  show({ quests: [begun, unsure], account: { ...SYNCED_ACCOUNT, is_members: false } });
  await waitFor(() => expect(listed()).toHaveLength(2));
  expect(button(/Plague City/).textContent).toMatch(/Members only.*In progress/);
  expect(button(/New Quest/).textContent).not.toMatch(/Ready|Locked/);
  expect(stat("Ready to start")).toBe("0");
  click(/^Playable/);
  await waitFor(() => expect(listed()).toEqual(["New Quest"]));
});

test("sorting, filtering and searching ask the server nothing more", async () => {
  show();
  await waitFor(() => expect(listed()).toHaveLength(6));
  fireEvent.change(screen.getByRole("combobox", { name: "Sort by" }), { target: { value: "name" } });
  await waitFor(() => expect(listed()[0]).toBe("A Soul's Bane"));
  click("Ready to start");
  expect(button("Ready to start").getAttribute("aria-pressed")).toBe("true");
  await waitFor(() => expect(listed()).toEqual(["A Soul's Bane", "Bar Crawl", "Plague City"]));
  search("plague");
  await waitFor(() => expect(listed()).toEqual(["Plague City"]));
  expect(screen.queryByRole("button", { name: /on the wiki/ })).toBeNull();
  click("Show all"); // the filter hid one that matches
  await waitFor(() => expect(listed()).toEqual(["Plague City", "Plague's End"]));
  click("Clear search");
  await waitFor(() => expect(listed()).toHaveLength(6));
  expect(requests("GET /api/quests")).toHaveLength(1);
});

test("a character that isn't synced sees every quest, and how to change that", async () => {
  show({ quests: UNSYNCED, account: {} });
  await waitFor(() => expect(listed()).toHaveLength(6));
  expect(stat("Ready to start")).toBe("–");
  expect(button("Sync for QP")).toBeTruthy();
  expect(screen.queryByText(/Sync stats to filter/)).toBeNull();
  click("Ready to start");
  await screen.findByText(/Sync stats to filter by progress & eligibility/);
  expect(listed()).toHaveLength(6);
  click("Sync now");
  await waitFor(() => expect(requests("POST /api/accounts/a/sync")).toHaveLength(1));
});

test("the order's blind spot is mentioned to ironmen only", async () => {
  show({ account: { ...SYNCED_ACCOUNT, account_mode: "ironman" } });
  await screen.findByText(/no Grand Exchange/);
  cleanup();
  show();
  await waitFor(() => expect(listed()).toHaveLength(6));
  expect(screen.queryByText(/no Grand Exchange/)).toBeNull();
});

test("custom checklists accept a name and steps independently of the catalogue", async () => {
  show();
  await waitFor(() => expect(listed()).toHaveLength(6));
  search("Clue scroll");
  await screen.findByRole("button", { name: /Look for a .Clue scroll. guide on the wiki/ });
  server.answers["POST /api/runs"] = RUN;
  click("+ Custom checklist");
  fireEvent.change(screen.getByLabelText(/Steps, one per line/), { target: { value: "Bank\nDig" } });
  click("Create checklist");
  await waitFor(() =>
    expect(requests("POST /api/runs").map((r) => r.body)).toEqual([{ title: "Clue scroll", steps: ["Bank", "Dig"] }]),
  );
});

test("the catalogue and tracked guides are both available without a selection", async () => {
  const run = { ...RUN, module_id: "quests", target_entity: RUN.title, current_step_title: "Talk to Edmond" };
  const old = { ...run, id: "old", legacy_unstarted: true, title: "Untouched", target_entity: "Untouched" };
  show({ runs: [run, old], run });
  await waitFor(() => expect(listed()).toHaveLength(6));
  expect(screen.getByText("Not started (1)").closest("details")?.open).toBe(false);
  expect(screen.getByText("Tracked · 0/2")).toBeTruthy();
  expect(requests("GET /api/runs/run-1")).toHaveLength(0);
  click(/Plague City.*Ready/);
  await screen.findByRole("heading", { name: "Plague City" });
  expect(requests("GET /api/quests/guide")).toHaveLength(0);
  expect(launches()).toEqual([]);
  expect(button("Guide options")).toBeTruthy();
  click("All quests");
  await screen.findByText("My quests");
});

// ---------------------------------------------------------- quests that are only subquests

const DOD = "Dimension of Disaster";
const part = (title: string) => ({
  title,
  page: `${DOD}: ${title}`,
  url: `https://runescape.wiki/w/Dimension_of_Disaster:_${title.replaceAll(" ", "_")}`,
});
const HUB = {
  quest_page: DOD,
  url: "https://runescape.wiki/w/Dimension_of_Disaster",
  subquests: [part("Coin of the Realm"), part("Demon Slayer"), part("Curse of Arrav")],
};
const WITH_HUB = [
  ...QUESTS,
  quest(DOD),
  quest(`${DOD}: Coin of the Realm`, { quest_type: "subquest", progress: "COMPLETED" }),
  quest(`${DOD}: Demon Slayer`, {
    quest_type: "subquest",
    progress: "NOT_STARTED",
    eligible: false,
    locked_reasons: ["Needs 1,000 pieces of eight"],
  }),
];
const picker = () => screen.getByRole("region", { name: `Subquests of ${DOD}` });
const row = () => screen.getByRole("button", { name: /^Dimension of Disaster(?!:)/ });
const launches = () => requests("POST /api/quests/launch").map((r) => r.body);

test("a multipart page shows status and tracking and opens a completed part read-only", async () => {
  server.answers["GET /api/quests/guide"] = { ...HUB, steps: [] };
  const demon = { ...RUN, module_id: "quests", target_entity: DOD + ": Demon Slayer", title: "Demon Slayer" };
  show({ quests: WITH_HUB, runs: [demon] });
  await waitFor(() => expect(listed()).toHaveLength(9));
  fireEvent.click(row());
  await screen.findByRole("region", { name: `Subquests of ${DOD}` });
  expect(within(picker()).getByText("Tracked · 0/2")).toBeTruthy();
  expect(within(picker()).getByText("Needs 1,000 pieces of eight")).toBeTruthy();
  expect(within(picker()).getByText("Completed")).toBeTruthy();
  const page = DOD + ": Coin of the Realm";
  server.answers["GET /api/quests/guide"] = { quest_page: page, steps: RUN.steps };
  click(/Coin of the Realm/);
  await screen.findByText("Completed in-game");
  expect(launches()).toEqual([]);
  click("Demon Slayer 0/2");
  await screen.findByRole("button", { name: "Guide options" });
  expect(requests("GET /api/runs/run-1")).toHaveLength(1);
});

test("the six workspace tabs keep the quest filters when switching", async () => {
  show();
  await waitFor(() => expect(listed()).toHaveLength(6));
  const tabs = screen.getByRole("navigation", { name: "Workspace" });
  expect([...tabs.querySelectorAll("[data-tab]:not(.aside-toggle)")].map((el) => el.textContent))
    .toEqual(["Quests", "Skilling", "Items", "Routines", "Notes", "Settings"]);
  const open = (name: string) => fireEvent.click(within(tabs).getByRole("button", { name }));
  const current = () => tabs.querySelector("[aria-current=page]")?.textContent;
  expect(current()).toBe("Quests");
  click("Hide completed");

  open("Items");
  await screen.findByRole("searchbox", { name: "Find an item" });
  open("Routines");
  await screen.findByRole("heading", { name: "Daily" });
  expect(screen.queryByRole("heading", { name: "Character & Group" })).toBeNull();
  open("Settings");
  await screen.findByRole("heading", { name: "Character & Group" });
  expect(screen.queryByRole("heading", { name: "Daily" })).toBeNull();
  expect(current()).toBe("Settings");

  open("Quests");
  await waitFor(() => expect(listed()).toHaveLength(5)); // filtered as it was left
});

test("a prerequisite preview points back and saves only on the first interaction", async () => {
  const run = { ...RUN, title: "Biohazard", target_entity: "Biohazard", module_id: "quests" };
  server.answers["GET /api/quests/runs/run-1/prep"] = {
    quest_page: run.title, start: "", difficulty: "Novice", length: "Short",
    url: "https://runescape.wiki/w/Biohazard", status: "unmet",
    requirements: [
      { kind: "quest", label: "Plague City (in progress)", quest: "Plague City (quest)", status: "unmet" },
      { kind: "quest", label: "Bar Crawl", quest: "Bar Crawl", status: "met" },
    ],
    items: [], kills: [], recommended: [], sections: [],
  };
  const target = quest("Plague City", { page: "Plague City (quest)", progress: "STARTED" });
  server.answers["GET /api/quests/guide"] = { quest_page: target.page, steps: RUN.steps };
  show({ runs: [run], run, quests: [target, quest("Biohazard")] });
  fireEvent.click(await screen.findByText("Continue"));
  const find = await screen.findByRole("button", { name: "Open Plague City (in progress)" });
  expect(screen.queryByRole("button", { name: "Open Bar Crawl" })).toBeNull();
  fireEvent.click(find);
  await screen.findByRole("heading", { name: target.page });
  expect(button(/Back to Biohazard/)).toBeTruthy();
  expect(launches()).toEqual([]);
  expect(requests("GET /api/quests/prep")).toHaveLength(1);
  const child = {
    ...RUN, id: "child", title: target.page, target_entity: target.page, module_id: "quests",
    parent_run_id: run.id, parent_title: run.title, active_step_id: "s2", steps_checked: 1,
    steps: RUN.steps.map((step) => ({ ...step, checked: step.id === "s1" })),
  };
  server.answers["GET /api/runs/child"] = child;
  server.answers["GET /api/runs"] = [child, run];
  server.answers["POST /api/quests/launch"] = Response.json(child, { status: 201 });
  click("Done, next step");
  await screen.findByText("Step 2 of 2");
  await waitFor(() => expect(launches()).toEqual([{
    quest: target.page, parent_run_id: run.id, expected_version: run.version, allow_duplicate: false,
    initial_action: { kind: "check", step: { index: 0, section: "Start", title: "Talk to Edmond" } },
  }]));
  click(/Back to Biohazard/);
  await screen.findByRole("heading", { name: run.title });
});

test.each(["Track quest", "I’m here", "Pin a reminder", "check"])("a preview saves once on %s", async (action) => {
  const run = { ...RUN, module_id: "quests", target_entity: RUN.title, active_step_id: "s2" };
  server.answers["GET /api/quests/guide"] = { quest_page: run.title, steps: run.steps };
  server.answers["POST /api/quests/launch"] = new Response(JSON.stringify(run), {
    status: 201, headers: { "Content-Type": "application/json" },
  });
  show({ run });
  await waitFor(() => expect(listed()).toHaveLength(6));
  click(/Plague City/);
  await screen.findByRole("button", { name: "Track quest" });
  expect(launches()).toEqual([]);
  server.answers["GET /api/runs"] = [run];
  if (action === "check") fireEvent.click(screen.getByRole("checkbox", { name: "Talk to Edmond" }));
  else click(action);
  if (action === "Pin a reminder") {
    expect(launches()).toEqual([]);
    fireEvent.change(screen.getByLabelText("Reminder"), { target: { value: "Buy rope" } });
    click("Pin it");
  }
  await screen.findByRole("button", { name: "Guide options" });
  expect(launches()).toHaveLength(1);
  if (action === "I’m here") expect(launches()[0]).toMatchObject({ initial_action: { kind: "activate", step: { index: 1 } } });
  if (action === "Pin a reminder") expect(launches()[0]).toMatchObject({ initial_action: { kind: "pin", text: "Buy rope" } });
  expect(button("Mark earlier steps done")).toBeTruthy();
  server.answers["GET /api/runs"] = [];
  server.answers["POST /api/runs/run-1/finish"] = { ...run, version: 8, status: "archived" };
  click("Undo");
  await screen.findByRole("button", { name: "Track quest" });
  await waitFor(() => expect(requests("POST /api/runs/run-1/finish")[0]?.body).toEqual({
    expected_version: run.version, outcome: "archived", return_closed: true,
  }));
});

test("stop tracking can be undone at the archived version after returning to the list", async () => {
  show({ runs: [RUN] });
  fireEvent.click(await screen.findByText("Continue"));
  fireEvent.click(await screen.findByRole("button", { name: "Guide options" }));
  server.answers["POST /api/runs/run-1/finish"] = { ...RUN, status: "archived", version: 8 };
  server.answers["GET /api/runs"] = [];
  click("Stop tracking");
  await screen.findByRole("heading", { name: "All quests" });
  server.answers["POST /api/runs/run-1/restore"] = { ...RUN, version: 9 };
  server.answers["GET /api/runs"] = [RUN];
  click("Undo");
  await screen.findByText("Continue");
  expect(requests("POST /api/runs/run-1/restore")[0]?.body).toEqual({ expected_version: 8 });
});

test("a concurrent save opens the existing guide without offering to archive it", async () => {
  const run = { ...RUN, module_id: "quests", target_entity: RUN.title };
  server.answers["GET /api/quests/guide"] = { quest_page: run.title, steps: run.steps };
  show({ run });
  await waitFor(() => expect(listed()).toHaveLength(6));
  click(/Plague City/);
  await screen.findByRole("button", { name: "Track quest" });
  server.answers["GET /api/runs"] = [run];
  server.answers["POST /api/quests/launch"] = Response.json(run, { status: 200 });
  click("Track quest");
  await screen.findByRole("button", { name: "Guide options" });
  expect(screen.queryByRole("button", { name: "Undo" })).toBeNull();
  expect(launches()).toHaveLength(1);
});

test("double-submitting Add side task sends only one detour and Escape closes Guide options", async () => {
  show({ runs: [RUN] });
  fireEvent.click(await screen.findByRole("button", { name: /Continue/ }));
  const opts = await screen.findByRole("button", { name: "Guide options" });
  fireEvent.click(opts);
  expect(screen.getByRole("group", { name: "Guide actions" })).toBeTruthy();
  fireEvent.keyDown(window, { key: "Escape" });
  expect(screen.queryByRole("group", { name: "Guide actions" })).toBeNull();
  expect(document.activeElement).toBe(opts);

  fireEvent.click(screen.getByRole("button", { name: "Add side task" }));
  fireEvent.change(screen.getByLabelText(/^Side task/), { target: { value: "Bank" } });
  server.answers["POST /api/runs/run-1/detours"] = { ...RUN, id: "detour-1", title: "Bank", parent_run_id: "run-1" };
  const submit = screen.getAllByRole("button", { name: "Add side task" }).at(-1)!;
  fireEvent.click(submit);
  fireEvent.click(submit);
  await waitFor(() => expect(requests("POST /api/runs/run-1/detours")).toHaveLength(1));
});
