// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import type { Run } from "../../api/client";
import { AccountProvider, useAccounts } from "../../state/account";
import { IdentityProvider } from "../../state/identity";
import { SessionProvider } from "../../state/session";
import { ToastProvider } from "../../state/toasts";
import { useWorkspace, WorkspaceProvider, type Subject } from "../../state/workspace";
import { Inspector } from "../aside/Inspector";
import { Prep } from "../run/Prep";

// The API client takes these from the environment as soon as it is imported.
const server = vi.hoisted(() => {
  const server = {
    // By path; anything else is a 404. A function is asked what to say.
    answers: {} as Record<string, unknown>,
    asked: [] as URL[],
    /** What was sent along, by path. */
    bodies: {} as Record<string, unknown[]>,
  };
  globalThis.Request = class extends Request {
    constructor(input: string | URL | Request, init?: RequestInit) {
      super(typeof input === "string" ? new URL(input, "http://localhost") : input, init);
    }
  };
  globalThis.fetch = async (input) => {
    const request = input as Request;
    const url = new URL(request.url);
    server.asked.push(url);
    if (request.method !== "GET") (server.bodies[url.pathname] ??= []).push(await request.json());
    const answer = server.answers[url.pathname];
    const body = typeof answer === "function" ? answer(url.searchParams) : answer;
    if (body instanceof Response) return body;
    if (body !== undefined) return Response.json(body);
    return Response.json({ error: { code: "not_found", message: "No such thing" } }, { status: 404 });
  };
  return server;
});

const IMAGE = "https://runescape.wiki/images/Reldo.png";

const teleport = (name: string, tiles: number | null, more: object = {}) => ({
  id: name,
  name,
  kind: "lodestone",
  destination: `Near ${name}`,
  areas: [],
  tags: [],
  notes: "",
  url: `https://runescape.wiki/w/${name}`,
  availability: "available",
  requirements: [],
  matched_on: "",
  coords: tiles === null ? null : { x: 3209, y: 3495 - tiles, plane: 0, map_id: 28 },
  distance_tiles: tiles,
  direction: tiles === null ? null : "N",
  walk_seconds: tiles === null ? null : Math.round(tiles * 0.3),
  ...more,
});

const spot = (label: string, more: object = {}) => ({
  ...{ label, x: 3209, y: 3495, plane: 0, map_id: 28, map_name: "RuneScape Surface", zoom: 2 },
  ...{ points: [], polygons: [] },
  ...more,
});

const card = (more: object = {}) => ({
  title: "Reldo",
  page: "Reldo",
  page_id: 1,
  revid: 1,
  kind: "place",
  summary: "Reldo is the librarian.",
  image_url: IMAGE,
  image_large_url: `${IMAGE}?large`,
  image_alt: "Reldo in his library",
  location_text: "Varrock Palace library",
  map_version: "2026-12-14",
  spots: [spot("Reldo")],
  choices: [],
  url: "https://runescape.wiki/w/Reldo",
  fetched_at: "2026-12-28T00:00:00Z",
  from_cache: false,
  travel: [teleport("Varrock", 119), teleport("Edgeville", 143)],
  ...more,
});

const run = { id: "r", title: "Cook's Assistant", steps_checked: 0 } as Run;

function Harness({ subject }: { subject?: Subject }) {
  const { account } = useAccounts();
  const { inspect } = useWorkspace();
  if (!account) return null;
  return (
    <>
      {subject && <button onClick={() => inspect(subject)}>Show it</button>}
      {server.answers["/api/quests/runs/r/prep"] !== undefined && <Prep run={run} />}
      <Inspector />
    </>
  );
}

async function show(subject?: Subject) {
  render(
    <IdentityProvider>
      <ToastProvider>
        <SessionProvider>
          <AccountProvider>
            <WorkspaceProvider>
              <Harness subject={subject} />
            </WorkspaceProvider>
          </AccountProvider>
        </SessionProvider>
      </ToastProvider>
    </IdentityProvider>,
  );
  if (subject) fireEvent.click(await screen.findByRole("button", { name: "Show it" }));
}

const RELDO: Subject = { kind: "place", name: "Reldo" };
const askedFor = (path: string, name: string) =>
  server.asked.filter((url) => url.pathname === path).map((url) => url.searchParams.get(name));
const places = () => askedFor("/api/places/resolve", "title");
const press = (name: string | RegExp) => fireEvent.click(screen.getByRole("button", { name }));
const ways = () =>
  within(screen.getByRole("list", { name: "Nearby teleports" }))
    .getAllByRole("button", { pressed: undefined })
    .filter((button) => button.className === "way")
    .map((button) => button.querySelector("strong")!.textContent);
const banner = () => document.querySelector(".place-route")!.textContent;
const pins = () => [...document.querySelectorAll(".map-pin text")].map((text) => text.textContent);

beforeEach(() => {
  localStorage.clear();
  sessionStorage.clear();
  server.asked = [];
  server.bodies = {};
  server.answers = {
    "/api/session": { principal_id: "me", is_admin: true },
    "/api/accounts": [{ id: "a", rsn: "Lima", account_mode: "main", is_members: true }],
    "/api/groups": [],
    "/api/runs": [],
    "/api/items/search": [],
    "/api/travel": [teleport("Varrock", null)],
    "/api/places/resolve": card(),
  };
});
afterEach(cleanup);

test("a person: who it is, where, and the way there", async () => {
  await show(RELDO);
  await screen.findByRole("heading", { name: /^Reldo/ });
  expect(screen.getByText("Varrock Palace library · RuneScape Surface")).toBeTruthy();
  expect(screen.getByText("Reldo is the librarian.")).toBeTruthy();
  expect(screen.getByRole("link", { name: "Reldo on the wiki" })).toBeTruthy();
  expect(banner()).toBe("Best routeVarrock · 119 tiles N (~36s)You have this");
  expect(pins()).toEqual(["Varrock", "Reldo"]);
  expect(ways()).toEqual(["Varrock", "Edgeville"]);
  expect(askedFor("/api/places/resolve", "account_id")).toEqual(["a"]);
});

test("the picture opens larger, and closes to where one was", async () => {
  await show(RELDO);
  const small = await screen.findByRole("button", { name: "Enlarge the picture of Reldo" });
  expect(small.querySelector("img")!.src).toBe(IMAGE);
  expect(small.querySelector("img")!.getAttribute("referrerpolicy")).toBe("no-referrer");
  fireEvent.click(small);
  const dialog = screen.getByRole("dialog", { name: "Reldo" });
  const large = within(dialog).getByRole<HTMLImageElement>("img", { name: "Reldo in his library" });
  expect(large.src).toBe(`${IMAGE}?large`);
  fireEvent.keyDown(dialog, { key: "Escape" });
  expect(screen.queryByRole("dialog")).toBeNull();
  expect(document.activeElement).toBe(small);
});

test("a picture from anywhere else is not shown", async () => {
  const image_url = "https://evil.example/x.png";
  server.answers["/api/places/resolve"] = card({ image_url, image_large_url: image_url });
  await show(RELDO);
  await screen.findByRole("heading", { name: /^Reldo/ });
  expect(document.querySelector(".place-picture")).toBeNull();
  expect(document.body.innerHTML).not.toContain("evil.example");
});

test("another teleport that is picked is the one on the map", async () => {
  await show(RELDO);
  await screen.findByRole("list", { name: "Nearby teleports" });
  press(/^Edgeville/);
  expect(pins()).toEqual(["Edgeville", "Reldo"]);
  expect(banner()).toMatch(/^Your pickEdgeville · 143 tiles N/);
  expect(document.querySelector(".map-walk")!.textContent).toBe("143 tiles N (~43s)");
  // In the larger one as well, where they can also be picked.
  press("Expand the map");
  const dialog = screen.getByRole("dialog");
  fireEvent.click(within(dialog).getByRole("button", { name: /^Varrock/ }));
  expect([...dialog.querySelectorAll(".map-pin text")].map((t) => t.textContent)).toEqual([
    "Varrock",
    "Reldo",
  ]);
});

test("the few that are listed are the best, and a shortcut worth unlocking", async () => {
  const mine = [1, 2, 3, 4, 5, 6].map((n) => teleport(`Mine ${n}`, 100 + n));
  const tree = teleport("Tree", 60, { availability: "unknown" });
  const ring = teleport("Ring", 30, { availability: "locked" });
  server.answers["/api/places/resolve"] = card({ travel: [tree, ...mine, ring] });
  await show(RELDO);
  await screen.findByRole("list", { name: "Nearby teleports" });
  expect(ways()).toEqual(["Tree", "Mine 1", "Mine 2", "Mine 3", "Ring"]);
  expect(banner()).toMatch(/^Best routeTree · 60 tiles N/);
  expect(screen.getByText(/^Unlockable shortcut · 30 tiles N/)).toBeTruthy();
  press("Expand the map");
  expect(within(screen.getByRole("dialog")).getAllByRole("listitem")).toHaveLength(8);
});

test("only what is known to be closer is called a shortcut", async () => {
  const locked = { availability: "locked" };
  const ring = teleport("Ring", 60);
  const others = [1, 2, 3].map((n) => teleport(`By name ${n}`, null));
  server.answers["/api/places/resolve"] = card({
    travel: [ring, ...others, teleport("Fire cape", null, locked), teleport("Far", 80, locked)],
  });
  await show(RELDO);
  await screen.findByRole("list", { name: "Nearby teleports" });
  // Nor does it take the place of anything that can be used.
  expect(ways()).toEqual(["Ring", "By name 1", "By name 2", "By name 3", "Fire cape"]);
  expect(screen.getAllByText("Locked")).toHaveLength(1);
  expect(screen.queryByText(/Unlockable shortcut/)).toBeNull();
  cleanup();
  server.answers["/api/places/resolve"] = card({
    travel: [teleport("By name", null), teleport("Close", 20, locked)],
  });
  await show(RELDO);
  await screen.findByRole("list", { name: "Nearby teleports" });
  expect(screen.queryByText(/Unlockable shortcut/)).toBeNull();
});

const ardougne = (availability: string) =>
  teleport("Ardougne lodestone", 67, {
    availability,
    requirements: [
      {
        ...{ kind: "manual", label: "Ardougne lodestone activated", boostable: false },
        status: availability === "available" ? "met" : "unknown",
        unlock_key: "lodestone:ardougne",
      },
    ],
  });

test("one press confirms a teleport, and the list and the map follow", async () => {
  const tree = teleport("Tree", 75);
  server.answers["/api/places/resolve"] = card({ travel: [tree, ardougne("unknown")] });
  server.answers["/api/accounts/a/unlocks"] = {};
  await show(RELDO);
  await waitFor(() => expect(pins()).toEqual(["Tree", "Reldo"]));
  const row = screen.getByRole("button", { name: /^Ardougne lodestone/ });
  expect(screen.getByRole("button", { name: "Don’t have" })).toBeTruthy();
  server.answers["/api/places/resolve"] = card({ travel: [ardougne("available"), tree] });
  press("I have this");
  expect(document.activeElement).toBe(row);
  await waitFor(() => expect(pins()).toEqual(["Ardougne lodestone", "Reldo"]));
  expect(banner()).toMatch(/^Best routeArdougne lodestone · 67 tiles N .*You have this$/);
  expect(ways()).toEqual(["Ardougne lodestone", "Tree"]);
  expect(server.bodies["/api/accounts/a/unlocks"]).toEqual([{ "lodestone:ardougne": true }]);
});

test("without directions there is only the place, and that is remembered", async () => {
  server.answers["/api/places/resolve"] = card({ travel: [ardougne("available")] });
  await show(RELDO);
  const toggle = await screen.findByRole("button", { name: "Directions", pressed: true });
  const isOn = (name: string) =>
    screen.getByRole("button", { name }).getAttribute("aria-pressed") === "true";
  expect(isOn("Route")).toBe(true);
  expect(document.querySelector(".map-route")).toBeTruthy();

  const without = () => {
    expect(pins()).toEqual(["Reldo"]);
    expect(document.querySelector(".map-route, .map-walk, .place-route, .ways")).toBeNull();
    expect(isOn("Building")).toBe(true);
    expect(isOn("Show directions (Ardougne lodestone · 67 tiles)")).toBe(false);
  };
  toggle.focus();
  fireEvent.click(toggle);
  without();
  expect(document.activeElement).toBe(toggle);
  cleanup();
  await show(RELDO);
  await screen.findByRole("group", { name: "Map of Reldo" });
  without();

  press("Show directions (Ardougne lodestone · 67 tiles)");
  expect(pins()).toEqual(["Ardougne lodestone", "Reldo"]);
  expect(isOn("Route")).toBe(true);
  expect(ways()).toEqual(["Ardougne lodestone"]);
  press("Building"); // which is only another look at the same
  expect(isOn("Directions")).toBe(true);
  expect(pins()).toEqual(["Ardougne lodestone", "Reldo"]);
});

test("the route brings the directions back, however far it is", async () => {
  localStorage.setItem("rs3wb.directions", "off");
  server.answers["/api/places/resolve"] = card({ travel: [teleport("Far away", 900)] });
  await show(RELDO);
  await screen.findByRole("group", { name: "Map of Reldo" });
  press("Route");
  expect(pins()).toEqual(["Far away", "Reldo"]);
  expect(screen.getByRole("button", { name: "Route", pressed: true })).toBeTruthy();
  expect(banner()).toMatch(/^Best routeFar away/);
  expect(localStorage.getItem("rs3wb.directions")).toBe("on");
});

test("the large map has the same switch", async () => {
  localStorage.setItem("rs3wb.directions", "off");
  await show(RELDO);
  await screen.findByRole("group", { name: "Map of Reldo" });
  press("Expand the map");
  const dialog = within(screen.getByRole("dialog"));
  expect(dialog.queryByRole("list")).toBeNull();
  fireEvent.click(dialog.getByRole("button", { name: "Directions", pressed: false }));
  expect(dialog.getByRole("list", { name: "Nearby teleports" })).toBeTruthy();
  fireEvent.click(dialog.getByRole("button", { name: "Directions", pressed: true }));
  expect(dialog.queryByRole("list")).toBeNull();
});

test("each of several spots has its own map and ways", async () => {
  const guild = { x: 3045, y: 9746, map_id: 18, map_name: "Dwarven Mines" };
  server.answers["/api/places/resolve"] = card({
    title: "Runite rock",
    spots: [spot("Wilderness"), spot("Mining Guild", guild)],
  });
  server.answers["/api/travel/near"] = [teleport("Skills necklace", null)];
  await show(RELDO);
  await screen.findByRole("group", { name: "Where" });
  expect(askedFor("/api/travel/near", "x")).toEqual([]); // the first comes with its own
  press("Mining Guild");
  expect(document.querySelector<HTMLImageElement>(".map-tiles img")!.src).toContain("/18/2/0_");
  await waitFor(() => expect(ways()).toEqual(["Skills necklace"]));
  expect(banner()).toContain("Skills necklace · Near Skills necklace");
  expect(document.querySelector(".map-route")).toBeNull();
  const [asked] = server.asked.filter((url) => url.pathname === "/api/travel/near");
  expect(Object.fromEntries(asked!.searchParams)).toEqual({
    account_id: "a",
    x: "3045",
    y: "9746",
    plane: "0",
    map_id: "18",
    text: "Mining Guild. Varrock Palace library. Runite rock. Dwarven Mines",
  });
  press("Wilderness");
  expect(ways()).toEqual(["Varrock", "Edgeville"]);
});

test("a name that several share leads to the one that was meant", async () => {
  server.answers["/api/places/resolve"] = (query: URLSearchParams) =>
    query.get("title") === "Cook"
      ? card({
          ...{ title: "Cook", page: "Cook", kind: "disambiguation", spots: [], travel: [] },
          choices: [{ title: "Cook", page: "Cook (Lumbridge)", description: "the Duke's own" }],
        })
      : card({ title: "Cook", page: "Cook (Lumbridge)" });
  await show({ kind: "place", name: "Cook" });
  fireEvent.click(await screen.findByRole("button", { name: /^Cook \(Lumbridge\)/ }));
  await waitFor(() => expect(pins()).toEqual(["Varrock", "Reldo"]));
  expect(places()).toEqual(["Cook", "Cook (Lumbridge)"]);
  press("Back");
  expect(await screen.findByText("Which “Cook”?")).toBeTruthy();
});

test.each([
  ["a server from before 0.3 has no maps", undefined, null],
  ["the wiki has no such page", card({ kind: "not_found", summary: "", spots: [] }), /no page called/],
  ["the page has no map", card({ spots: [], travel: [] }), "The wiki has no map of this."],
  [
    "the wiki can't be reached",
    () => Response.json({ error: { code: "upstream_error", message: "Out" } }, { status: 502 }),
    "Out",
  ],
])("if %s, there still are the teleports by name", async (_, answer, message) => {
  server.answers["/api/places/resolve"] = answer;
  await show(RELDO);
  const field = await screen.findByRole<HTMLInputElement>("searchbox", { name: "Go to" });
  expect(field.value).toBe("Reldo");
  expect(await screen.findByText("Varrock")).toBeTruthy();
  if (message) expect(screen.getByText(message)).toBeTruthy();
  else expect(document.querySelector(".notice-error")).toBeNull();
  expect(document.querySelector(".map")).toBeNull();
});

// As JSON has it: it knows no NaN, but this is too large for a number, which makes it infinite.
const sent = (value: object) => JSON.stringify(value).replaceAll('"too far"', "1e999");
const answerWith = (value: object) => () =>
  new Response(sent(value), { headers: { "Content-Type": "application/json" } });

test.each([
  ["x", 1e20],
  ["x", "too far"],
  ["x", null],
  ["y", -5],
  ["y", 1e20],
  ["plane", 7],
  ["plane", 0.5],
])("a server that says %s is %s gets no map, but the ways there are listed", async (key, value) => {
  const nowhere = spot("Nowhere", { [key]: value });
  server.answers["/api/places/resolve"] = answerWith(card({ spots: [nowhere, nowhere] }));
  await show(RELDO);
  expect(await screen.findByText("The wiki has no map of this.")).toBeTruthy();
  expect(screen.getByText("Varrock Palace library")).toBeTruthy();
  expect(screen.getByText("Near Varrock")).toBeTruthy();
  expect(document.querySelector(".map")).toBeNull();
});

test("a spot that can't be is passed over for one that can", async () => {
  server.answers["/api/places/resolve"] = card({
    spots: [spot("Nowhere", { x: 1e20 }), spot("Library")],
  });
  server.answers["/api/travel/near"] = [teleport("Edgeville", 143)];
  await show(RELDO);
  await screen.findByRole("group", { name: "Map of Library" });
  // Those that came with the card are for the other one.
  await waitFor(() => expect(ways()).toEqual(["Edgeville"]));
  expect(screen.queryByRole("group", { name: "Where" })).toBeNull();
});

test("a teleport that can't lead there is listed, but not drawn", async () => {
  const coords = { x: 1e20, y: 3376, plane: 0, map_id: 28 };
  server.answers["/api/places/resolve"] = card({ travel: [teleport("Varrock", 119, { coords })] });
  await show(RELDO);
  await screen.findByRole("group", { name: "Map of Reldo" });
  expect(pins()).toEqual(["Reldo"]);
  expect(ways()).toEqual(["Varrock"]);
});

test("a link in a guide that isn't to an item opens on the map", async () => {
  await show({ kind: "link", name: "Reldo" });
  await screen.findByRole("group", { name: "Map of Reldo" });
});

test("anything can be looked up on the map", async () => {
  await show();
  await screen.findByRole("heading", { name: "Lookup" });
  expect(screen.getByText(/^Click any highlighted person, place, or item in a quest/)).toBeTruthy();
  const field = await screen.findByRole("searchbox", { name: "Find an item, person or place" });
  fireEvent.change(field, { target: { value: "Reldo" } });
  fireEvent.click(await screen.findByRole("button", { name: "Find “Reldo” on the map" }));
  await screen.findByRole("group", { name: "Map of Reldo" });
  press("Clear");
  const again = screen.getByRole("searchbox", { name: "Find an item, person or place" });
  fireEvent.change(again, { target: { value: "bank" } });
  fireEvent.click(await screen.findByRole("button", { name: "Teleports for “bank”" }));
  const goTo = screen.getByRole("searchbox", { name: "Go to" });
  fireEvent.change(goTo, { target: { value: "Reldo" } });
  fireEvent.click(await screen.findByRole("button", { name: "See “Reldo” on the map" }));
  await screen.findByRole("group", { name: "Map of Reldo" });
});

test("where a quest starts is one press away", async () => {
  server.answers["/api/quests/runs/r/prep"] = {
    ...{ quest: "Cook's Assistant", start: "Speak to the Cook", difficulty: "Novice" },
    ...{ length: "Short", url: "https://runescape.wiki/w/Cook%27s_Assistant", status: "met" },
    ...{ requirements: [], items: [], kills: [], recommended: [], sections: [] },
    warn_combat: false,
  };
  await show();
  fireEvent.click(await screen.findByRole("button", { name: "Locate start" }));
  await screen.findByRole("group", { name: "Map of Reldo" });
  expect(places()).toEqual(["Cook's Assistant"]);
});

test("a shop that sells something is one press away too", async () => {
  const shop = {
    ...{ method: "shop", title: "Horvik's Armour Shop, Varrock", status: "met", locations: [] },
    ...{ requirements: [], blocked_by: [], teammates: [], inputs: [], notes: [], tools: [] },
    ...{ risk: { level: "none_known", reasons: [], warn: false }, total_cost_gp: null },
    ...{ price: null, price_text: null, chance: null, batches: null, batch_yield: null },
    ...{ drop_kind: null, facility: null },
    evidence: { url: "https://runescape.wiki/w/Horvik%27s_Armour_Shop" },
  };
  server.answers["/api/items/acquisition"] = {
    ...{ coverage: { complete: [], missing: [], partial: [] }, craft_vs_buy: null },
    ...{ nodes_used: 1, suppressed: [], teammate_can_craft: false, truncated: false },
    root: {
      ...{ item: "Iron platebody", page: "Iron platebody", quantity: 1, state: "resolved" },
      ...{ status: "met", best_cost_gp: null, hidden_routes: 0, blocked_routes: [] },
      routes: [shop],
    },
  };
  await show({ kind: "item", name: "Iron platebody" });
  fireEvent.click(await screen.findByRole("button", { name: "Horvik's Armour Shop" }));
  await screen.findByRole("group", { name: "Map of Reldo" });
  expect(places()).toEqual(["Horvik's Armour Shop"]);
});
