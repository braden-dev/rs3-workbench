// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { AccountProvider, useAccounts } from "../../state/account";
import { IdentityProvider } from "../../state/identity";
import { SessionProvider } from "../../state/session";
import { ToastProvider } from "../../state/toasts";
import { useWorkspace, WorkspaceProvider } from "../../state/workspace";
import { Acquisition } from "./Acquisition";

// The API client takes these from the environment as soon as it is imported.
const server = vi.hoisted(() => {
  const server = { answers: {} as Record<string, unknown> }; // by path; anything else is a 404
  globalThis.Request = class extends Request {
    constructor(input: string | URL | Request, init?: RequestInit) {
      super(typeof input === "string" ? new URL(input, "http://localhost") : input, init);
    }
  };
  globalThis.fetch = async (request) => {
    const { pathname } = new URL((request as Request).url);
    if (pathname in server.answers) return Response.json(server.answers[pathname]);
    return Response.json({ error: { code: "failed", message: "No such thing" } }, { status: 404 });
  };
  return server;
});

/** What every server since the first has said of a route. */
const route = (method: string, title: string, about: object = {}) => ({
  ...{ method, title, status: "met", requirements: [], blocked_by: [], inputs: [], tools: [] },
  ...{ facility: null, output_name: null, conversion: null, batch_yield: null, batches: null },
  ...{ is_probabilistic: false, chance: null, price: null, unit_cost: null, price_text: null },
  ...{ total_cost_gp: null, risk: { level: "none_known", reasons: [], warn: false } },
  ...{ teammates: [], notes: [] },
  evidence: { source: "Wiki", page: "X", url: "https://runescape.wiki/w/X" },
  ...about,
});
const travel = (name: string, about: object = {}) => ({
  ...{ name, status: "met", destination: "There", distance_tiles: null, direction: null },
  ...{ wiki_url: "https://runescape.wiki/w/Y", requirements: [], place: null },
  ...about,
});
const WOOD = "McGrubor's Wood";
const spawn = route("spawn", `Pick up in ${WOOD} (5 spawns)`, {
  ...{ locations: [WOOD], spawn_count: 5, coords: { x: 2633, y: 3496, plane: 0, map_id: 28 } },
  nearest_travel: travel("Seers' Village lodestone", {
    ...{ distance_tiles: 57, direction: "W", place: WOOD },
  }),
});
const shop = route("shop", "Funch's Fine Groceries, Grand Tree", {
  ...{ price_text: "4 coins", unit_cost: 4, total_cost_gp: 4 },
  nearest_travel: travel("Spirit tree – Tree Gnome Stronghold", { place: "Grand Tree" }),
});
const grow = route("gather", "Grow Dwellberries (Farming)", {
  ...{ status: "unmet", blocked_by: ["36 Farming (you have 20)"], facility: "Bush patch" },
});
const ferns = route("shop", "Fern's Finds, Amberfell", {
  ...{ status: "unmet", blocked_by: ["Partial completion of Secrets of Amberfell"] },
  nearest_travel: travel("Wendlewick lodestone", {
    ...{ status: "unknown", requirements: ["Wendlewick lodestone activated"], place: "Amberfell" },
  }),
});

/** With what Lookup would show next. */
function Harness() {
  const { account } = useAccounts();
  const { subject } = useWorkspace();
  if (!account) return null;
  return (
    <>
      <Acquisition item="Dwellberries" />
      <output>{subject && `${subject.kind}: ${"name" in subject ? subject.name : ""}`}</output>
    </>
  );
}

async function show(routes: object[], blocked_routes: object[] = [], coverage: object = {}) {
  server.answers["/api/items/acquisition"] = {
    coverage: { complete: [], missing: [], partial: [], ...coverage },
    ...{ craft_vs_buy: null, nodes_used: 1, suppressed: [], teammate_can_craft: false },
    truncated: false,
    root: {
      ...{ item: "Dwellberries", page: "Dwellberries", quantity: 1, state: "resolved" },
      ...{ status: "met", tradeable: true, best_cost_gp: null, hidden_routes: 0 },
      ...{ routes, blocked_routes },
    },
  };
  render(
    <IdentityProvider>
      <ToastProvider>
        <SessionProvider>
          <AccountProvider>
            <WorkspaceProvider>
              <Harness />
            </WorkspaceProvider>
          </AccountProvider>
        </SessionProvider>
      </ToastProvider>
    </IdentityProvider>,
  );
  await screen.findByRole("button", { name: "Add to wishlist" });
}
const card = (title: string) => screen.getByText(title, { selector: "strong" }).closest("li")!;

beforeEach(() => {
  server.answers = {
    "/api/session": { principal_id: "me", is_admin: true },
    "/api/accounts": [{ id: "a", rsn: "Lima", account_mode: "ironman", is_members: true }],
    "/api/groups": [],
    "/api/runs": [],
  };
});
afterEach(cleanup);

test("what lies on the ground is free, and says how many there are and where", async () => {
  await show([spawn, shop]);
  const first = within(card(spawn.title));
  expect(first.getByText("Spawn").classList).toContain("method-spawn");
  expect(first.getByText("5 free spawns")).toBeTruthy();
  expect(first.getByText("(2633, 3496)")).toBeTruthy();
  expect(first.getByText("Best for you")).toBeTruthy();
  expect(screen.getAllByText("Best for you")).toHaveLength(1);
});

test("a single one is just a free pickup", async () => {
  await show([route("spawn", "Pick up in Karamja (1 spawn)", { spawn_count: 1, coords: null })]);
  expect(screen.getByText("Free pickup")).toBeTruthy();
});

test("the nearest teleport opens the place on the map", async () => {
  await show([spawn, shop], [ferns]);
  fireEvent.click(screen.getByRole("button", { name: "Seers' Village lodestone · 57 tiles W" }));
  expect(document.querySelector("output")!.textContent).toBe(`place: ${WOOD}`);
  // Without a distance there is still whether one has it.
  fireEvent.click(
    screen.getByRole("button", { name: "Spirit tree – Tree Gnome Stronghold · You have this" }),
  );
  expect(document.querySelector("output")!.textContent).toBe("place: Grand Tree");
  const unsure = screen.getByRole("button", { name: "Wendlewick lodestone · Unconfirmed" });
  expect(unsure.title).toBe("Needs Wendlewick lodestone activated. See Amberfell on the map");
});

test("a distance doesn't hide that the teleport is locked", async () => {
  const locked = travel("Ectophial", {
    status: "unmet", distance_tiles: 1234, direction: "NE", requirements: ["Completed: Ghosts Ahoy"],
  });
  await show([{ ...spawn, nearest_travel: locked }]);
  const chip = screen.getByRole("button", { name: "Ectophial · 1,234 tiles NE · Locked" });
  expect(screen.getByText("Needs Ghosts Ahoy")).toBeTruthy();
  fireEvent.click(chip);
  expect(document.querySelector("output")!.textContent).toBe(`place: ${WOOD}`); // the route's own
});

test("what needs an unlock is in sight, but never recommended", async () => {
  await show([], [ferns, grow]);
  const summary = screen.getByText("Needs unlocks (2)");
  expect(summary.closest("details")!.open).toBe(true);
  expect(within(card(ferns.title)).getByText("Partial completion of Secrets of Amberfell")).toBeTruthy();
  expect(within(card(grow.title)).getByText("36 Farming (you have 20)")).toBeTruthy();
  expect(within(card(grow.title)).getByText("Bush patch")).toBeTruthy();
  expect(screen.getAllByText("Locked")).toHaveLength(2);
  expect(screen.queryByText("Best for you")).toBeNull();
  expect(screen.queryByText(/No source is on record/)).toBeNull();
});

test("a server from before 0.5 has nothing on teleports or spawns", async () => {
  await show([route("shop", "Old shop")], [route("craft", "Old recipe", { status: "unmet" })]);
  expect(card("Old shop")).toBeTruthy();
  expect(card("Old recipe")).toBeTruthy();
  expect(screen.queryByText("Nearest teleport")).toBeNull();
  expect(document.querySelector(".metric-free")).toBeNull();
});

test("a newer server can have ways that this client doesn't know", async () => {
  await show([route("beachcombing", "Comb the beach")]);
  expect(within(card("Comb the beach")).getByText("beachcombing")).toBeTruthy();
});

test("says how to get the catalogues that only come as a whole", async () => {
  await show([shop], [], { missing: ["item_spawns", "recipe"] });
  expect(screen.getByText(/Sync Wiki Data in Settings gets them/)).toBeTruthy();
  cleanup();
  await show([shop], [], { missing: ["recipe"] });
  expect(screen.getByRole("button", { name: "Look it up on the wiki" })).toBeTruthy();
  expect(screen.queryByText(/Sync Wiki Data/)).toBeNull();
});
