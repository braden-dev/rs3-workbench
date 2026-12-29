// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { App } from "../../App";
import { AccountProvider } from "../../state/account";
import { IdentityProvider } from "../../state/identity";
import { SessionProvider } from "../../state/session";
import { ToastProvider } from "../../state/toasts";
import { shownSkills, type Detail, type Skill } from "./skillingHelpers";

const server = vi.hoisted(() => {
  const server = {
    answers: {} as Record<string, unknown>,
    requests: [] as URL[],
    saveUnlocks: vi.fn<(answers: Record<string, boolean>) => void>(),
  };
  globalThis.Request = class extends Request {
    constructor(input: string | URL | Request, init?: RequestInit) {
      super(typeof input === "string" ? new URL(input, "http://localhost") : input, init);
    }
  };
  globalThis.fetch = async (request) => {
    const url = new URL((request as Request).url);
    server.requests.push(url);
    if ((request as Request).method === "PUT" && url.pathname === "/api/accounts/One/unlocks") {
      const unlocks = await (request as Request).json();
      server.saveUnlocks(unlocks);
      return Response.json({ id: "One", unlocks });
    }
    if (url.pathname in server.answers) return Response.json(server.answers[url.pathname]);
    return Response.json({ error: { code: "not_found", message: "Nothing here" } }, { status: 404 });
  };
  return server;
});

const guide = {
  label: "Ironman",
  page: "Ironman Mode/Guide/Farming",
  url: "https://runescape.wiki/w/Ironman_Mode/Guide/Farming",
};
const skills: Skill[] = ["Mining", "Farming", "Attack", "Invention"].map((skill, i) => ({
  skill,
  level: [40, 20, 50][i] ?? null,
  is_members_skill: i % 2 === 1,
  is_elite: i === 3,
  is_lowest: i === 1,
  ready_quest_xp_count: i === 1 ? 1 : 0,
  ready_quest_xp_total: i === 1 ? 1000 : 0,
  close_unlocks_count: 0,
  primary_guide: guide,
}));
const reward = {
  quest: "Fairy Tale",
  page: "Fairy Tale",
  url: "https://runescape.wiki/w/Fairy_Tale",
  status: "started",
  xp: 1000,
  is_lamp: false,
  note: "",
  missing_requirements: [],
};
const method = {
  level: 10,
  name: "Copper ore",
  detail: "3 rocks",
  location: "North mine",
  place_name: "Varrock",
  other_places: [{ location: "East mine", place_name: "Falador" }],
  wiki_url: "https://runescape.wiki/w/Copper_rocks",
  levels_away: 0,
  missing_requirements: [],
  risk: { level: "dangerous", reasons: ["In the Wilderness"], warn: true },
  nearest_travel: { name: "Varrock lodestone", status: "met", place: "Varrock" },
};

beforeEach(() => {
  localStorage.clear();
  sessionStorage.clear();
  localStorage.setItem("rs3wb.ai", "off");
  server.requests = [];
  server.saveUnlocks.mockReset();
  server.answers = {
    "/api/session": { principal_id: "test", is_admin: true },
    "/api/accounts": ["One", "Two"].map((id) => ({
      id,
      rsn: id,
      account_mode: "group_ironman",
      is_members: true,
    })),
    "/api/groups": [],
    "/api/pulse": [],
    "/api/runs": [],
    "/api/chat/threads": [],
    "/api/quests": [{ name: "Fairy Tale", page: "Fairy Tale", progress: "STARTED" }],
    "/api/skilling/overview": { skills, is_synced: true, lowest_skills: ["Farming"], total_level: 110 },
  };
  for (const { skill, level } of skills) {
    server.answers[`/api/skilling/${skill}`] = {
      skill,
      level,
      guides: [guide, { label: "Overview", url: "https://runescape.wiki/w/Farming", page: "Farming" }],
      key_unlocks: ["close", "unlocked", "later"].map((status) => ({
        title: status + " milestone",
        status,
        why: "Better crops",
        url: guide.url,
        missing: status === "close" ? ["25 Farming"] : [],
      })),
      quest_xp: {
        ready_now: [reward],
        is_missing: false,
        close_to_unlock: [
          { ...reward, quest: "Distant", status: "locked", missing_requirements: ["60 Magic"] },
        ],
        more_locked: [{ ...reward, quest: "Payoff", status: "locked", xp: 50000 }],
        choice_lamps: [{ ...reward, quest: "Choose", xp: 500, is_lamp: true }],
      },
      methods: {
        available_now: [method],
        upcoming_soon: [{ ...method, level: 23, levels_away: 3 }],
        worth_unlocking: [{ ...method, missing_requirements: ["Heroes' Quest"] }],
      },
    };
  }
});
afterEach(cleanup);

const click = (name: string | RegExp) => fireEvent.click(screen.getByRole("button", { name }));
async function open(skill = "Farming") {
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
  fireEvent.click(await screen.findByRole("button", { name: "Skilling" }));
  return screen.findByRole("region", { name: `${skill} training` });
}

test("sorts leave the original grid intact and keep unknown levels last", () => {
  const names = (rows: Skill[]) => rows.map((s) => s.skill);
  expect(names(shownSkills(skills, "Lowest first", "All", ""))).toEqual([
    "Farming",
    "Mining",
    "Attack",
    "Invention",
  ]);
  expect(names(shownSkills(skills, "Highest first", "All", ""))).toEqual([
    "Attack",
    "Mining",
    "Farming",
    "Invention",
  ]);
  expect(names(shownSkills(skills, "A–Z", "F2P", ""))).toEqual(["Attack", "Mining"]);
  expect(names(shownSkills(skills, "RS3 order", "All", ""))).toEqual([
    "Mining",
    "Farming",
    "Attack",
    "Invention",
  ]);
});

test("filters and searches locally, keeps the selected skill for each character", async () => {
  await open();
  const grid = within(screen.getByRole("region", { name: "Skills overview" }));
  expect(grid.getByText("1,000 quest XP")).toBeTruthy();
  click("Ready quest XP");
  expect(grid.queryByRole("button", { name: /^Mining/ })).toBeNull();
  click("F2P");
  fireEvent.change(grid.getByRole("searchbox"), { target: { value: "  MIN " } });
  expect(grid.queryByRole("button", { name: /^Attack/ })).toBeNull();
  click(/^Mining/);
  await screen.findByRole("region", { name: "Mining training" });
  const switchTo = (value: string) =>
    fireEvent.change(screen.getByRole("combobox", { name: "Character" }), { target: { value } });
  switchTo("Two");
  click("Skilling");
  await screen.findByRole("region", { name: "Farming training" });
  switchTo("One");
  click("Skilling");
  await screen.findByRole("region", { name: "Mining training" });
  const accounts = server.requests
    .filter((url) => url.pathname.startsWith("/api/skilling/"))
    .map((url) => url.searchParams.get("account_id"));
  expect(new Set(accounts)).toEqual(new Set(["One", "Two"]));
});

test("all milestones, gated methods, lamp choices and a jump to the Quest Browser", async () => {
  const hub = within(await open());
  expect(hub.queryByText("Ask AI: optimal path")).toBeNull();
  expect(hub.getByText("Close — worth unlocking first")).toBeTruthy();
  expect(hub.getByText("Unlocked")).toBeTruthy();
  expect(hub.getByText("Later milestones")).toBeTruthy();
  expect(hub.getByText(/25 Farming/)).toBeTruthy();
  expect(hub.getByText(/60 Magic/)).toBeTruthy();
  expect(hub.getByText("50,000 XP")).toBeTruthy();
  expect(hub.getByText(/Heroes' Quest/)).toBeTruthy();
  expect(hub.getByText("3 levels away")).toBeTruthy();
  expect(hub.getAllByText(/Hardcore Ironman warning/)).toHaveLength(3);
  expect(hub.getAllByText(/Varrock lodestone/)).toHaveLength(3);
  const lamps = hub.getByText(/Choice XP lamps/);
  expect(lamps.closest("details")?.open).toBe(false);
  expect(hub.queryByText("500 XP lamp")).toBeNull();
  fireEvent.click(lamps);
  expect(await hub.findByText("500 XP lamp")).toBeTruthy();
  click("Find Fairy Tale in Quest Browser");
  expect(
    ((await screen.findByRole("searchbox", { name: /Search quests/ })) as HTMLInputElement).value,
  ).toBe("Fairy Tale");
  expect(server.requests.some((url) => url.pathname.startsWith("/api/chat"))).toBe(false);
});

test("guides use the reader and a place brings back Lookup with the map request", async () => {
  const hub = within(await open());
  const first = hub.getAllByRole("link")[0]!;
  expect(first.textContent).toBe("Ironman");
  fireEvent.click(first);
  const param = (path: string) =>
    server.requests.find((url) => url.pathname === path)?.searchParams.get("title");
  await waitFor(() => expect(param("/api/wiki/page")).toBe(guide.page));
  fireEvent.click(hub.getAllByRole("button", { name: "North mine" })[0]!);
  await waitFor(() => expect(param("/api/places/resolve")).toBe("Varrock"));
});

test("Ask AI opens and focuses an editable question without sending it", async () => {
  localStorage.setItem("rs3wb.ai", "on");
  localStorage.setItem("rs3wb.aside", "collapsed");
  await open();
  click("Ask AI: optimal path");
  const input = await screen.findByRole("textbox", { name: "Question" });
  await waitFor(() => expect(document.activeElement).toBe(input));
  expect((input as HTMLTextAreaElement).value).toContain("train Farming from level 20 for my account");
  fireEvent.change(input, { target: { value: "Keep my draft" } });
  click("Ask AI: optimal path");
  await waitFor(() => expect((input as HTMLTextAreaElement).value).toMatch(/^Keep my draft\nWhat is/));
  expect(
    server.requests.some((url) => url.pathname === "/api/chat/stream" || url.pathname === "/api/ask"),
  ).toBe(false);
});

test("an unsynced character can still read guides and see how to load data", async () => {
  server.answers["/api/skilling/overview"] = {
    skills,
    is_synced: false,
    lowest_skills: [],
    total_level: 0,
  };
  server.answers["/api/skilling/Mining"] = {
    skill: "Mining",
    level: null,
    guides: [guide],
    key_unlocks: [],
    quest_xp: { ready_now: [], close_to_unlock: [], more_locked: [], choice_lamps: [], is_missing: true },
    methods: { available_now: [], upcoming_soon: [], worth_unlocking: [] },
  };
  await open("Mining");
  expect(screen.getByText(/Sync stats to match/)).toBeTruthy();
  expect(screen.getByText(/Sync Wiki data/)).toBeTruthy();
  expect(screen.queryByText("Training spots & crops")).toBeNull();
});

test("only mounts the extra training methods when expanded, including alternate map links", async () => {
  const detail = server.answers["/api/skilling/Farming"] as Detail;
  detail.methods.available_now = Array.from({ length: 15 }, (_, i) => ({
    ...detail.methods.available_now[0]!,
    name: "Crop " + (i + 1),
  }));
  const hub = within(await open());
  expect(hub.getByText("Crop 12")).toBeTruthy();
  expect(hub.queryByText("Crop 13")).toBeNull();
  const more = hub.getByText("Show 3 more");
  fireEvent.click(more);
  expect(await hub.findByText("Crop 15")).toBeTruthy();
  fireEvent.click(more);
  await waitFor(() => expect(hub.queryByText("Crop 15")).toBeNull());
  fireEvent.click(hub.getAllByRole("button", { name: "East mine" })[0]!);
  await waitFor(() =>
    expect(
      server.requests.some(
        (url) => url.pathname === "/api/places/resolve" && url.searchParams.get("title") === "Falador",
      ),
    ).toBe(true),
  );
});

test("manual boosts save on the selected character and move between milestone groups", async () => {
  const key = "skilling:research-teams";
  const detail = server.answers["/api/skilling/Farming"] as Detail;
  const entry = detail.key_unlocks[0]!;
  entry.title = "Research teams";
  entry.unlock_key = key;
  entry.unlock_state = "unknown";
  entry.missing = ["Earn the Assistant qualification"];
  server.saveUnlocks.mockImplementation((answers) => {
    entry.unlock_state = answers[key] ? "yes" : "no";
    entry.status = answers[key] ? "unlocked" : "close";
    entry.missing = answers[key] ? [] : ["Earn the Assistant qualification"];
  });
  const hub = within(await open());
  const group = (name: string) => within(hub.getByText(name).closest("section")!);
  expect(group("Close — worth unlocking first").getByText("Research teams")).toBeTruthy();
  click("I have this");
  await waitFor(() => expect(group("Unlocked").getByText("Research teams")).toBeTruthy());
  expect(server.saveUnlocks).toHaveBeenCalledWith({ [key]: true });
  expect(hub.getByRole("button", { name: "I have this", pressed: true })).toBeTruthy();
  expect(hub.queryByText(/Earn the Assistant/)).toBeNull();
  click("Don't have");
  await waitFor(() =>
    expect(group("Close — worth unlocking first").getByText("Research teams")).toBeTruthy(),
  );
  expect(server.saveUnlocks).toHaveBeenLastCalledWith({ [key]: false });
  expect(hub.getByRole("button", { name: "Don't have", pressed: true })).toBeTruthy();
  expect(hub.getByText(/Earn the Assistant/)).toBeTruthy();
});
