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

test("a name that matches nothing can be looked up, or started as a plain run", async () => {
  show();
  await waitFor(() => expect(listed()).toHaveLength(6));
  search("Clue scroll");
  await screen.findByRole("button", { name: /Look for a .Clue scroll. guide on the wiki/ });
  server.answers["POST /api/runs"] = RUN;
  click(/Start .Clue scroll. as a plain run/);
  await waitFor(() =>
    expect(requests("POST /api/runs").map((r) => r.body)).toEqual([{ title: "Clue scroll", steps: [] }]),
  );
});

test("a run can still be started by name when the quests can't be loaded", async () => {
  show();
  await waitFor(() => expect(listed()).toHaveLength(6));
  cleanup();
  show({ quests: undefined });
  delete server.answers["GET /api/quests"];
  await screen.findByText("No such thing");
  search("Clue scroll");
  await screen.findByRole("button", { name: /as a plain run/ });
});

test("with a run going, quests are a tap away and one can be a detour from it", async () => {
  show({ runs: [RUN] });
  await screen.findByRole("heading", { name: "Plague City" });
  expect(button("Active Run").getAttribute("aria-pressed")).toBe("true");
  expect(listed()).toEqual([]);
  click("Browse Quests");
  await waitFor(() => expect(listed()).toHaveLength(6));
  fireEvent.click(screen.getByRole("checkbox", { name: /As detour from Plague City/ }));
  server.answers["POST /api/quests/launch"] = RUN;
  click(/A Soul's Bane/);
  await waitFor(() =>
    expect(requests("POST /api/quests/launch").map((r) => r.body)).toEqual([
      { quest: "A Soul's Bane", parent_run_id: "run-1", expected_version: 7 },
    ]),
  );
  await screen.findByRole("heading", { name: "Plague City" }); // back at the run it answered with
  expect(button("Active Run").getAttribute("aria-pressed")).toBe("true");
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

test("a quest that is only subquests offers those, below its own row", async () => {
  server.answers["POST /api/quests/launch"] = HUB;
  show({ quests: WITH_HUB });
  await waitFor(() => expect(listed()).toHaveLength(9));
  fireEvent.click(row());
  await screen.findByRole("region", { name: `Subquests of ${DOD}` });
  expect(picker().closest("li")!.contains(row())).toBe(true);
  expect(row().getAttribute("aria-expanded")).toBe("true");
  expect(document.querySelector(".toast")).toBeNull();
  const parts = within(picker()).getAllByRole("listitem").map((item) => item.textContent);
  expect(parts).toEqual([
    "Coin of the RealmDoneStart run",
    "Demon SlayerLockedStart run",
    "Curse of ArravStart run", // not in the catalogue, so nothing is known of it
  ]);
  const overview = within(picker()).getByRole<HTMLAnchorElement>("link", { name: "Wiki overview" });
  expect(overview.href).toBe(HUB.url);
  click("Start run: Coin of the Realm");
  expect(within(picker()).getByText("Start guide run anyway")).toBeTruthy();
  expect(launches()).toHaveLength(1);

  // Pressing the row again folds it, and asks nobody anything.
  fireEvent.click(row());
  expect(screen.queryByRole("region", { name: /^Subquests/ })).toBeNull();
  expect(row().getAttribute("aria-expanded")).toBeNull();
  expect(launches()).toHaveLength(1);
});

test("a subquest is started with one click, as a detour if that is asked for", async () => {
  server.answers["POST /api/quests/launch"] = HUB;
  show({ quests: WITH_HUB, runs: [RUN] });
  await screen.findByRole("heading", { name: "Plague City" });
  click("Browse Quests");
  await waitFor(() => expect(listed()).toHaveLength(9));
  fireEvent.click(row());
  await screen.findByRole("region", { name: `Subquests of ${DOD}` });
  fireEvent.click(screen.getByRole("checkbox", { name: /As detour from Plague City/ }));
  server.answers["POST /api/quests/launch"] = RUN;
  click("Start run: Curse of Arrav");
  await screen.findByRole("heading", { name: "Plague City" });
  expect(launches()).toEqual([
    { quest: DOD, parent_run_id: null, expected_version: null },
    { quest: `${DOD}: Curse of Arrav`, parent_run_id: "run-1", expected_version: 7 },
  ]);
  expect(button("Active Run").getAttribute("aria-pressed")).toBe("true");
});

test("a quest looked up by name can turn out to be only subquests too", async () => {
  server.answers["POST /api/quests/launch"] = HUB;
  show();
  await waitFor(() => expect(listed()).toHaveLength(6));
  search("dimension of disaster");
  fireEvent.click(await screen.findByRole("button", { name: /guide on the wiki/ }));
  await screen.findByRole("region", { name: `Subquests of ${DOD}` });
  click("Close subquests");
  expect(screen.queryByRole("region", { name: /^Subquests/ })).toBeNull();
});

test("the five workspace tabs keep the quest filters when switching", async () => {
  show();
  await waitFor(() => expect(listed()).toHaveLength(6));
  const tabs = screen.getByRole("navigation", { name: "Workspace" });
  expect([...tabs.querySelectorAll("[data-tab]:not(.aside-toggle)")].map((el) => el.textContent))
    .toEqual(["Quests & Run", "Skilling", "Items", "Routines", "Settings"]);
  const open = (name: string) => fireEvent.click(within(tabs).getByRole("button", { name }));
  const current = () => tabs.querySelector("[aria-current=page]")?.textContent;
  expect(current()).toBe("Quests & Run");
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

  open("Quests & Run");
  await waitFor(() => expect(listed()).toHaveLength(5)); // filtered as it was left
});

test("leaving the quest browser while completed-quest options are open survives Promise-returning scrollIntoView", async () => {
  const original = Element.prototype.scrollIntoView;
  Element.prototype.scrollIntoView = (() => Promise.resolve()) as unknown as typeof original;
  try {
    show();
    await waitFor(() => expect(listed()).toHaveLength(6));
    fireEvent.click(button(/Cook's Assistant/));
    expect(screen.getByText(/Already completed on/)).toBeTruthy();
    const tabs = screen.getByRole("navigation", { name: "Workspace" });
    fireEvent.click(within(tabs).getByRole("button", { name: "Routines" }));
    await screen.findByRole("heading", { name: "Daily" });
  } finally {
    Element.prototype.scrollIntoView = original;
  }
});

test("an unmet prerequisite opens its Wiki page in Quest Browser without starting a run", async () => {
  const run = { ...RUN, title: "Biohazard", module_id: "quests" };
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
  show({ runs: [run], run, quests: [target, quest("Biohazard")] });
  const find = await screen.findByRole("button", { name: "Find Plague City (in progress) in Quest Browser" });
  expect(screen.queryByRole("button", { name: "Find Bar Crawl in Quest Browser" })).toBeNull();
  fireEvent.click(find);
  await waitFor(() => expect(listed()).toEqual(["Plague City"]));
  expect(screen.getByRole("checkbox", { name: /As detour from Biohazard/ })).toBeTruthy();
  expect(launches()).toEqual([]);
});
