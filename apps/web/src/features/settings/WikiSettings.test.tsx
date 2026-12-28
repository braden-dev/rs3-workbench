// @vitest-environment jsdom
import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, expect, test, vi } from "vitest";
import { IdentityProvider } from "../../state/identity";
import { SessionProvider } from "../../state/session";
import { WikiSettings } from "./WikiSettings";

// The API client takes these from the environment as soon as it is imported.
const server = vi.hoisted(() => {
  const server = { status: {} as object };
  globalThis.Request = class extends Request {
    constructor(input: string | URL | Request, init?: RequestInit) {
      super(typeof input === "string" ? new URL(input, "http://localhost") : input, init);
    }
  };
  globalThis.fetch = async (request) => {
    const { pathname } = new URL((request as Request).url);
    if (pathname === "/api/session") return Response.json({ principal_id: "me", is_admin: false });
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
  server.status = { ...STATUS, ...status };
  render(
    <IdentityProvider>
      <SessionProvider>
        <WikiSettings />
      </SessionProvider>
    </IdentityProvider>,
  );
  await screen.findByText("Wiki data");
  return screen.queryByText(/Auto-checks/)?.textContent ?? null;
}

afterEach(cleanup);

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
