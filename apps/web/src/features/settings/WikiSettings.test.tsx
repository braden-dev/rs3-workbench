// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, expect, test, vi } from "vitest";
import { IdentityProvider } from "../../state/identity";
import { SessionProvider } from "../../state/session";
import { WikiSettings } from "./WikiSettings";

// The API client takes these from the environment as soon as it is imported.
const server = vi.hoisted(() => {
  const server = { status: {} as object, isAdmin: false, asked: [] as unknown[] };
  globalThis.Request = class extends Request {
    constructor(input: string | URL | Request, init?: RequestInit) {
      super(typeof input === "string" ? new URL(input, "http://localhost") : input, init);
    }
  };
  globalThis.fetch = async (request) => {
    const { pathname } = new URL((request as Request).url);
    if (pathname === "/api/session") return Response.json({ principal_id: "me", is_admin: server.isAdmin });
    if (pathname === "/api/sync/buckets") {
      server.asked.push(await (request as Request).json());
      return Response.json({ status: "started" }, { status: 202 });
    }
    return Response.json(server.status);
  };
  return server;
});

const STATUS = {
  running: false,
  watermark: null,
  last_sync: null,
  auto_sync_hours: 24,
  next_auto_sync_at: null as string | null,
  buckets: {},
  guides: 0,
  pages: 0,
  teleports: 0,
};
const inHours = (hours: number) => new Date(Date.now() + hours * 3_600_000).toISOString();

/** The line about automatic checks, if there is one. */
async function autoLine(status: Partial<typeof STATUS>): Promise<string | null> {
  await show(status);
  return screen.queryByText(/Auto-checks/)?.textContent ?? null;
}

async function show(status: Partial<typeof STATUS>) {
  server.status = { ...STATUS, ...status };
  render(
    <IdentityProvider>
      <SessionProvider>
        <WikiSettings />
      </SessionProvider>
    </IdentityProvider>,
  );
  await screen.findByText("Wiki data");
}

afterEach(() => {
  cleanup();
  Object.assign(server, { isAdmin: false, asked: [] });
});

test("says nothing about automatic checks when they are off", async () => {
  expect(await autoLine({ auto_sync_hours: 0 })).toBeNull();
});

test("says how often it checks and when it will next", async () => {
  expect(await autoLine({ next_auto_sync_at: inHours(5) })).toMatch(
    /^Auto-checks for wiki changes every 24 h\. Next: \w{3},? \d+ \w+,? \d\d:\d\d\.$/,
  );
});

test("says what it is waiting for", async () => {
  expect(await autoLine({})).toMatch(/every 24 h, once there has been a first sync\.$/);
  cleanup();
  expect(await autoLine({ next_auto_sync_at: inHours(-0.01) })).toMatch(/about to start\.$/);
  cleanup();
  const running = { running: true, next_auto_sync_at: inHours(-0.01) };
  expect(await autoLine(running)).toMatch(/every 24 h\.$/);
});

const bucket = (coverage: string, rows = 0, is_stale = false) => ({
  ...{ coverage, rows, is_stale, origin: null, synced_at: null },
});
const row = (label: string) => within(screen.getByText(label).closest("li")!);

test("an upgraded workbench asks for the catalogues that are new, and gets only those", async () => {
  server.isAdmin = true;
  await show({
    buckets: {
      ...{ infobox_item: bucket("full", 34_260), recipe: bucket("full", 16_200, true) },
      ...{ item_spawns: bucket("missing"), farming_crops: bucket("missing") },
      ...{ shops: bucket("missing"), locations: bucket("missing") },
      ...{ resource_nodes: bucket("missing"), quest_rewards: bucket("missing") },
    },
  });
  for (const label of ["Item spawns", "Farming crops", "Shop locations", "Places", "Quest rewards"]) {
    expect(row(label).getByText("None")).toBeTruthy();
  }
  expect(row("Mining, fishing & hotspots").getByText("None")).toBeTruthy();
  expect(row("Recipes").getByText("Out of date")).toBeTruthy();
  expect(screen.getByText(/^7 catalogues are missing or out of date\./)).toBeTruthy();
  fireEvent.click(await screen.findByRole("button", { name: "Sync Wiki Data" }));
  const names = ["recipe", "item_spawns", "farming_crops", "shops", "locations", "resource_nodes"];
  await waitFor(() => expect(server.asked).toEqual([{ buckets: [...names, "quest_rewards"] }]));
});

test("with everything there, all of it is downloaded again", async () => {
  server.isAdmin = true;
  // A name from a newer server is shown as it is.
  await show({ buckets: { item_spawns: bucket("full", 574), brand_new: bucket("full", 1) } });
  expect(row("Item spawns").getByText("574")).toBeTruthy();
  expect(row("brand_new").getByText("Complete")).toBeTruthy();
  expect(screen.queryByText(/missing or out of date/)).toBeNull();
  fireEvent.click(await screen.findByRole("button", { name: "Sync Wiki Data" }));
  await waitFor(() => expect(server.asked).toEqual([{ buckets: [] }]));
});

test("who can't start a download is told who can", async () => {
  await show({ buckets: { item_spawns: bucket("missing") } });
  expect(screen.getByText(/^1 catalogue is missing or out of date\. Whoever runs/)).toBeTruthy();
  expect(screen.queryByRole("button", { name: "Sync Wiki Data" })).toBeNull();
});
