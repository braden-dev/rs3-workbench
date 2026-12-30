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
  current_xp: i === 1 ? 4700 : null,
  xp_to_next: i === 1 ? 318 : null,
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
    "/api/quests/guide": { quest_page: "Fairy Tale", steps: [{ title: "Find the fairy.", section: "Start" }] },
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

test("all milestones, gated methods, lamp choices and a jump to a quest page", async () => {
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
  click("Open Fairy Tale");
  await screen.findByRole("heading", { name: "Fairy Tale" });
  expect(server.requests.some((url) => url.pathname === "/api/quests/launch")).toBe(false);
  expect(server.requests.some((url) => url.pathname.startsWith("/api/chat"))).toBe(false);
});

test("guides use the reader and a place brings back Lookup with the map request", async () => {
  const hub = within(await open());
  expect(hub.queryByText(/No separate Ironman guide/)).toBeNull();
  expect(hub.queryByText("All Ironman guides")).toBeNull();
  const first = hub.getAllByRole("link")[0]!;
  expect(first.textContent).toBe("Ironman");
  fireEvent.click(first);
  const param = (path: string) =>
    server.requests.find((url) => url.pathname === path)?.searchParams.get("title");
  await waitFor(() => expect(param("/api/wiki/page")).toBe(guide.page));
  fireEvent.click(hub.getAllByRole("button", { name: "North mine" })[0]!);
  await waitFor(() => expect(param("/api/places/resolve")).toBe("Varrock"));
});

function standardTraining(skill: string) {
  const page = ["Constitution", "Dungeoneering"].includes(skill)
    ? `Pay-to-play ${skill} training` : `${skill} training`;
  const primary = { label: "P2P", page, url: "https://runescape.wiki/w/" + page.replaceAll(" ", "_") };
  server.answers["/api/skilling/overview"] = {
    skills: [{ ...skills[0], skill, primary_guide: primary }],
    is_synced: true, lowest_skills: [skill], total_level: 40,
  };
  server.answers[`/api/skilling/${skill}`] = {
    ...(server.answers["/api/skilling/Mining"] as Detail), skill, guides: [primary],
  };
  return primary.url;
}

test.each(["Hunter", "Agility", "Constitution", "Dungeoneering"])(
  "%s training comes first and the Ironman hub is a separate link", async (skill) => {
    const url = standardTraining(skill);
    const hub = within(await open(skill));
    const first = hub.getAllByRole("link")[0]!;
    expect(first.textContent).toBe("P2P");
    expect(first.getAttribute("href")).toBe(url);
    expect(hub.queryByText("Ironman basics")).toBeNull();
    const all = hub.getByRole("link", { name: "All Ironman guides" });
    expect(all.closest(".skill-pills")).toBeNull();
    expect(all.parentElement?.textContent).toContain(
      `No separate Ironman guide on the wiki for ${skill} — the standard training guide applies.`,
    );
    expect(all.getAttribute("href")).toBe("https://runescape.wiki/w/Ironman_Mode/Guide");
  },
);

test("the generic Ironman link from an older server appears only below the pills", async () => {
  standardTraining("Hunter");
  const detail = server.answers["/api/skilling/Hunter"] as Detail;
  detail.guides.unshift({
    label: "Ironman basics", page: "Ironman Mode/Guide", url: "https://runescape.wiki/w/Ironman_Mode/Guide",
  });
  const hub = within(await open("Hunter"));
  expect(hub.getAllByRole("link")[0]!.textContent).toBe("P2P");
  expect(hub.queryByText("Ironman basics")).toBeNull();
  expect(hub.getByRole("link", { name: "All Ironman guides" })).toBeTruthy();
});

test("a main sees only the standard Hunter guides", async () => {
  server.answers["/api/accounts"] = [{ id: "One", rsn: "One", account_mode: "main", is_members: true }];
  standardTraining("Hunter");
  const hub = within(await open("Hunter"));
  expect(hub.getByText("P2P")).toBeTruthy();
  expect(hub.queryByText(/No separate Ironman guide/)).toBeNull();
  expect(hub.queryByText("All Ironman guides")).toBeNull();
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

test("chart, skill menus and tooltips share the current skill and exact XP", async () => {
  server.answers["/api/skilling/history"] = {
    points: [{ label: "30 Dec", bucket_start: "2026-12-30T00:00:00Z", xp_gained: 123.5,
      cumulative_xp: 123.5, total_xp: 4700, levels_gained: 1 }],
    total_xp_gained: 123.5, levels_gained: 1, avg_xp_per_bucket: 123.5,
    by_skill: [{ skill: "Mining", xp_gained: 123.5, levels_gained: 1 }],
  };
  await open();
  const tile = within(screen.getByLabelText("Skills overview")).getByRole("button", { name: /^Farming/ });
  expect(tile.querySelector("img")?.src).toBe("https://runescape.wiki/images/Farming-icon.png");
  fireEvent.focus(tile);
  expect(screen.getByRole("tooltip").textContent).toContain("318 XP to next level");
  fireEvent.contextMenu(tile);
  fireEvent.keyDown(window, { key: "Escape" });
  expect(screen.queryByText("Show in XP chart")).toBeNull();
  expect(document.activeElement).toBe(tile);
  fireEvent.contextMenu(tile);
  click("Show in XP chart");
  const selector = screen.getByRole<HTMLSelectElement>("combobox", { name: "Chart skill" });
  expect(selector.value).toBe("Farming");
  click(/^24h/);
  await waitFor(() => expect(server.requests.some((url) =>
    url.searchParams.get("skill") === "Farming" && url.searchParams.get("range") === "24h")).toBe(true));
  fireEvent.mouseEnter(await screen.findByRole("button", { name: /2026-12-30/ }));
  expect(screen.getByRole("tooltip").textContent).toContain("123.5 cumulative XP");
  click("Cumulative");
  fireEvent.focus(screen.getByRole("button", { name: /2026-12-30/ }));
  expect(screen.getByRole("tooltip").textContent).toContain("1 level gained");
  fireEvent.click(within(screen.getByLabelText("XP over time")).getByRole("button", { name: /Mining/ }));
  expect(selector.value).toBe("Mining");
});

test("right click opens a character-scoped XP goal editor", async () => {
  await open();
  const tile = screen.getByRole("button", { name: /^Farming/ });
  fireEvent.contextMenu(tile);
  fireEvent.click(document.body);
  expect(screen.queryByText("Set XP goal")).toBeNull();
  fireEvent.contextMenu(tile);
  click("Set XP goal");
  const dialog = within(screen.getByRole("dialog"));
  const target = dialog.getByRole<HTMLInputElement>("textbox", { name: "Target XP" });
  for (const value of ["0", "200000001", "1.5", "1e3"]) {
    fireEvent.change(target, { target: { value } });
    expect(target.checkValidity()).toBe(false);
  }
  fireEvent.change(target, { target: { value: "12345" } });
  fireEvent.change(dialog.getByRole("textbox", { name: /Note/ }), { target: { value: "Trees" } });
  server.answers["/api/skilling/Farming/goal"] = {};
  click("Save goal");
  await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
  const url = server.requests.find((url) => url.pathname === "/api/skilling/Farming/goal");
  expect(url?.searchParams.get("account_id")).toBe("One");
});

test("workspace arrows, Alt and mouse navigation restore the quest page and skill", async () => {
  await open();
  const before = history.state;
  click(/^Farming/);
  expect(history.state).toEqual(before);
  click(/^Mining/);
  await screen.findByRole("region", { name: "Mining training" });
  click("Open Fairy Tale");
  await screen.findByRole("heading", { name: "Fairy Tale" });
  fireEvent.keyDown(window, { key: "ArrowLeft", altKey: true });
  await screen.findByRole("region", { name: "Mining training" });
  fireEvent.mouseUp(window, { button: 4 });
  await screen.findByRole("heading", { name: "Fairy Tale" });
  fireEvent.mouseUp(window, { button: 3 });
  await screen.findByRole("region", { name: "Mining training" });
  click("Workspace back");
  await screen.findByRole("region", { name: "Farming training" });
  click("Items");
  expect(screen.getByRole<HTMLButtonElement>("button", { name: "Workspace forward" }).disabled).toBe(true);
  const input = screen.getByRole("searchbox", { name: "Find an item" });
  fireEvent.change(input, { target: { value: "Rune bar" } });
  // Alt+Left while focused inside an input must not navigate away.
  fireEvent.keyDown(input, { key: "ArrowLeft", altKey: true });
  expect(screen.getByRole("searchbox", { name: "Find an item" })).toBeTruthy();
  fireEvent.submit(input.closest("form")!);
  click("Quests");
  fireEvent.keyDown(window, { key: "ArrowLeft", altKey: true });
  await screen.findByRole("region", { name: "How to get Rune bar" });
  const previous = history.state;
  fireEvent.change(screen.getByRole("combobox", { name: "Character" }), { target: { value: "Two" } });
  fireEvent(window, new PopStateEvent("popstate", { state: previous }));
  expect(screen.getByRole<HTMLButtonElement>("button", { name: "Workspace back" }).disabled).toBe(true);
  expect(screen.queryByRole("region", { name: "Mining training" })).toBeNull();
});

test("goals stay compact and include progress and ETA on focus", async () => {
  const goals = ["Mining", "Farming", "Attack", "Invention", "Archaeology"].map((skill, index) => ({
    skill, target_type: "level", target_value: 99, note: "", progress_pct: 50 + index,
    current_xp: 500, xp_remaining: 500, eta_hours: 3, is_complete: false,
  }));
  Object.assign(server.answers["/api/skilling/overview"]!, { goals });
  await open();
  const strip = within(screen.getByLabelText("Skill goals"));
  expect(strip.getAllByText(/XP remaining/)).toHaveLength(4);
  expect(strip.queryByText("Mining")).toBeNull();
  click("Show all goals (5)");
  expect(strip.getAllByText(/XP remaining/)).toHaveLength(5);
  const tile = within(screen.getByLabelText("Skills overview")).getByRole("button", { name: /^Mining/ });
  fireEvent.focus(tile);
  const tooltip = screen.getByRole("tooltip");
  expect(tooltip.textContent).toContain("500 XP remaining · 50%");
  expect(tooltip.textContent).toContain("ETA 3 h");
  fireEvent.contextMenu(tile);
  expect(screen.getAllByText("Edit goal")).toHaveLength(2);
  expect(screen.getByRole("button", { name: "Clear goal" })).toBeTruthy();
});
