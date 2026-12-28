// @vitest-environment jsdom
import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import type { TravelUnlock, UnlockAnswers } from "../../api/client";
import { accessToken, activeTarget } from "../../api/token";
import { AccountProvider, useAccounts } from "../../state/account";
import { IdentityProvider } from "../../state/identity";
import { ToastProvider } from "../../state/toasts";
import { WorkspaceProvider } from "../../state/workspace";
import { TravelPanel } from "../aside/Travel";
import { TravelUnlocks } from "./TravelUnlocks";

// The API client takes these from the environment as soon as it is imported.
const server = vi.hoisted(() => {
  const server = {
    /** Null is a server that doesn't know of them. */
    unlocks: null as TravelUnlock[] | null,
    sent: [] as UnlockAnswers[],
    /** How it was asked to change any, whether or not it did. */
    methods: [] as string[],
    /** What answers have to wait for before they are recorded. */
    held: undefined as Promise<void> | undefined,
    /** And the list, before it is told. */
    heldList: undefined as Promise<void> | undefined,
    isBroken: false,
    /** How it refuses to take many at once, if it does. */
    refusal: null as number | null,
  };
  const refuse = (status: number) =>
    Response.json({ error: { code: "not_found", message: "No such thing" } }, { status });
  /** Records those that are as expected, and tells which there were before. */
  const change = (updates: UnlockAnswers, expected?: UnlockAnswers) => {
    const before = new Map(server.unlocks!.map(({ key, answer }) => [key, answer]));
    const keys = Object.keys(updates);
    const applied = keys.filter((key) => !expected || before.get(key) === expected[key]);
    server.unlocks = server.unlocks!.map((unlock) =>
      applied.includes(unlock.key) ? { ...unlock, answer: updates[unlock.key]! } : unlock,
    );
    const known = server.unlocks.filter(({ answer }) => answer !== null);
    return {
      account: { ...lima, unlocks: Object.fromEntries(known.map((one) => [one.key, one.answer])) },
      previous: Object.fromEntries(keys.map((key) => [key, before.get(key)])),
      applied: applied.length,
      skipped: keys.length - applied.length,
    };
  };
  const lima = { id: "a", rsn: "Lima", account_mode: "main", is_members: true };
  /** The way that the lodestone in Ardougne is, as Lookup shows it. */
  const way = ({ key, label, answer }: TravelUnlock) => ({
    ...{ id: key, name: label, kind: "lodestone", destination: "Market", areas: [], tags: [] },
    ...{ notes: "", url: "https://runescape.wiki/w/X", matched_on: "" },
    availability: answer === null ? "unknown" : answer ? "available" : "locked",
    requirements: [
      {
        ...{ kind: "manual", label, unlock_key: key, boostable: false },
        status: answer === null ? "unknown" : answer ? "met" : "unmet",
      },
    ],
  });
  globalThis.Request = class extends Request {
    constructor(input: string | URL | Request, init?: RequestInit) {
      super(typeof input === "string" ? new URL(input, "http://localhost") : input, init);
    }
  };
  globalThis.fetch = async (input) => {
    const request = input as Request;
    const { pathname } = new URL(request.url);
    if (pathname === "/api/accounts") return Response.json([lima]);
    if (pathname === "/api/travel/unlocks" && server.unlocks) {
      await server.heldList;
      return Response.json(server.unlocks);
    }
    if (pathname === "/api/travel") return Response.json((server.unlocks ?? []).slice(0, 1).map(way));
    const isBulk = pathname === "/api/accounts/a/unlocks/bulk";
    if (isBulk || pathname === "/api/accounts/a/unlocks") {
      server.methods.push(request.method);
      if (isBulk && server.refusal) {
        await server.held;
        return refuse(server.refusal);
      }
      const body = await request.json();
      const { updates, expected } = isBulk ? body : { updates: body, expected: undefined };
      server.sent.push(updates);
      await server.held;
      if (server.isBroken) return Response.json({ error: { message: "Out" } }, { status: 500 });
      const done = change(updates, expected);
      return Response.json(isBulk ? done : done.account);
    }
    return refuse(404);
  };
  return server;
});

const unlock = (key: string, label: string, more: Partial<TravelUnlock> = {}): TravelUnlock => ({
  ...{ key, label, group: "lodestone", answer: null, reachable: "met", requirements: [] },
  ...more,
});
const needs = (label: string, status: "unmet" | "unknown"): Partial<TravelUnlock> => ({
  reachable: status,
  requirements: [{ kind: "quest", label, status, boostable: false }],
});

function Harness() {
  if (!useAccounts().account) return null;
  return (
    <WorkspaceProvider>
      <TravelUnlocks />
      <section aria-label="Lookup">
        <TravelPanel initialPlace="Ardougne" />
      </section>
    </WorkspaceProvider>
  );
}

async function show() {
  render(
    <IdentityProvider>
      <ToastProvider>
        <AccountProvider>
          <Harness />
        </AccountProvider>
      </ToastProvider>
    </IdentityProvider>,
  );
  await screen.findByRole("heading", { name: "Lodestones & Travel Unlocks" });
}

const press = (name: string | RegExp) => fireEvent.click(screen.getByRole("button", { name }));
const marked = () =>
  screen.queryAllByRole("button", { pressed: true }).map((chip) => chip.textContent.trim());
const MARK_ALL = "Mark reachable lodestones unlocked";

/** As recorded, for the three that matter most. */
const recorded = () => server.unlocks!.slice(0, 3).map(({ answer }) => answer);
/** Somebody answers for one of them, and this page isn't told. */
const answerElsewhere = (index: number, answer: boolean | null) => {
  server.unlocks = server.unlocks!.map((one, at) => (at === index ? { ...one, answer } : one));
};
const button = (name: string) => screen.getByRole<HTMLButtonElement>("button", { name });
const inLookup = (name: string) =>
  within(screen.getByRole("region", { name: "Lookup" })).findByRole<HTMLButtonElement>("button", {
    name,
  });
/** Nothing is recorded from here on, until the result is called. */
function hold() {
  let letGo = () => {};
  server.held = new Promise((resolve) => (letGo = resolve));
  return letGo;
}
/** In another tab of the same browser. */
function signInAs(token: string) {
  accessToken.set(token);
  window.dispatchEvent(new StorageEvent("storage", { key: "rs3wb.token" }));
}

beforeEach(() => {
  server.sent = [];
  server.methods = [];
  server.held = server.heldList = undefined;
  server.refusal = null;
  server.isBroken = false;
  server.unlocks = [
    unlock("lodestone:ardougne", "Ardougne lodestone"),
    unlock("lodestone:yanille", "Yanille lodestone", { answer: false }),
    unlock("lodestone:falador", "Falador lodestone", { answer: true }),
    unlock("lodestone:prifddinas", "Prifddinas lodestone", needs("Completed: Plague's End", "unmet")),
    unlock("item:ring-of-duelling", "A charged ring of duelling", { group: "item" }),
  ];
});
afterEach(cleanup);

test("one press marks the lodestones this character can have, and no others", async () => {
  await show();
  await screen.findByText("1 of 4 lodestones");
  press(MARK_ALL);
  await screen.findByText("3 of 4 lodestones");
  expect(server.sent).toEqual([{ "lodestone:ardougne": true, "lodestone:yanille": true }]);
  expect(marked()).toEqual(["✓Ardougne", "✓Yanille", "✓Falador"]);
  expect(screen.getByRole<HTMLButtonElement>("button", { name: MARK_ALL }).disabled).toBe(true);
  expect(screen.getByRole("button", { name: /^Prifddinas Plague's End/ })).toBeTruthy();

  press("Undo");
  await screen.findByText("1 of 4 lodestones");
  expect(server.sent.at(-1)).toEqual({ "lodestone:ardougne": null, "lodestone:yanille": false });
  expect(screen.queryByRole("button", { name: "Undo" })).toBeNull();
});

test("everything can be taken back at once, and that as well", async () => {
  await show();
  await screen.findByText("1 of 4 lodestones");
  press("Reset all");
  await screen.findByText("0 of 4 lodestones");
  expect(server.sent).toEqual([{ "lodestone:yanille": null, "lodestone:falador": null }]);
  expect(screen.getByRole<HTMLButtonElement>("button", { name: "Reset all" }).disabled).toBe(true);
  press("Undo");
  await screen.findByText("1 of 4 lodestones");
});

test("each of them is a switch of its own", async () => {
  await show();
  const items = within(await screen.findByRole("list", { name: "Items & Networks" }));
  const ring = () => items.getByRole("button", { name: "A charged ring of duelling" });
  expect(ring().title).toBe("Unconfirmed");
  fireEvent.click(ring());
  await waitFor(() => expect(ring().getAttribute("aria-pressed")).toBe("true"));
  fireEvent.click(ring());
  await waitFor(() => expect(ring().title).toBe("You don’t have this"));
  expect(server.sent).toEqual([
    { "item:ring-of-duelling": true },
    { "item:ring-of-duelling": false },
  ]);
});

test("while all of them are being changed, neither place can change one", async () => {
  await show();
  const have = await inLookup("I have this");
  const letGo = hold();
  press("Reset all");
  await waitFor(() => expect(have.disabled).toBe(true));
  for (const name of ["Ardougne", "Falador", "Reset all", MARK_ALL]) {
    expect(button(name).disabled, name).toBe(true);
    fireEvent.click(button(name));
  }
  fireEvent.click(have);
  letGo();
  await waitFor(() => expect(button("Undo").disabled).toBe(false));
  expect(server.sent).toEqual([{ "lodestone:yanille": null, "lodestone:falador": null }]);
  press("Undo");
  await screen.findByText("1 of 4 lodestones");
  await waitFor(() =>
    expect(server.sent.at(-1)).toEqual({ "lodestone:yanille": false, "lodestone:falador": true }),
  );
});

test.each([
  ["in Lookup", async () => fireEvent.click(await inLookup("Don’t have"))],
  ["in Settings", async () => press("Ardougne")],
])("an answer given %s after that is not undone with it", async (_, answer) => {
  server.unlocks![0]!.answer = true;
  await show();
  await screen.findByText("2 of 4 lodestones");
  press("Reset all");
  await waitFor(() => expect(button("Undo").disabled).toBe(false));
  await inLookup("I have this"); // which it offers again by now
  await answer();
  await waitFor(() => expect(screen.queryByRole("button", { name: "Undo" })).toBeNull());
  expect(server.sent).toHaveLength(2);
  expect(server.unlocks![0]!.answer).not.toBeNull();
});

test("single answers show at once and are sent in turn, and the rest waits for them", async () => {
  await show();
  await screen.findByText("1 of 4 lodestones");
  const letGo = hold();
  press("Ardougne");
  press("Yanille");
  await screen.findByText("3 of 4 lodestones");
  expect(server.sent).toEqual([{ "lodestone:ardougne": true }]);
  expect(button("Reset all").disabled).toBe(true);
  letGo();
  await waitFor(() => expect(button("Reset all").disabled).toBe(false));
  expect(server.sent).toEqual([{ "lodestone:ardougne": true }, { "lodestone:yanille": true }]);
  expect(marked()).toEqual(["✓Ardougne", "✓Yanille", "✓Falador"]);
});

test("one that fails is taken back at once, and the last Undo is still there", async () => {
  await show();
  await screen.findByText("1 of 4 lodestones");
  press("Reset all");
  await waitFor(() => expect(button("Undo").disabled).toBe(false));
  server.isBroken = true;
  server.heldList = new Promise(() => {});
  const letGo = hold();
  press("Ardougne");
  await screen.findByText("1 of 4 lodestones");
  letGo();
  await screen.findByText("0 of 4 lodestones");
  server.isBroken = false;
  press("Undo");
  await screen.findByText("1 of 4 lodestones");
  expect(recorded()).toEqual([null, false, true]);
});

test("a Reset that fails isn't what the next Undo goes back to", async () => {
  answerElsewhere(0, true);
  await show();
  await screen.findByText("2 of 4 lodestones");
  let tell = () => {};
  server.heldList = new Promise((resolve) => (tell = resolve));
  server.isBroken = true;
  const letGo = hold();
  press("Reset all");
  await screen.findByText("0 of 4 lodestones");
  letGo();
  await waitFor(() => expect(button("Reset all").disabled).toBe(false));
  // Nobody has said how it is now, but neither has anybody confirmed the change.
  expect(marked()).toEqual(["✓Ardougne", "✓Falador"]);
  expect(screen.queryByRole("button", { name: "Undo" })).toBeNull();
  server.isBroken = false;
  press(MARK_ALL);
  await waitFor(() => expect(button("Undo").disabled).toBe(false));
  expect(server.sent.at(-1)).toEqual({ "lodestone:yanille": true });
  press("Undo");
  await waitFor(() => expect(recorded()).toEqual([true, false, true]));
  tell();
  await screen.findByText("2 of 4 lodestones");
});

test("Undo goes back to what was recorded, whatever this page took it for", async () => {
  await show();
  await screen.findByText("1 of 4 lodestones");
  answerElsewhere(0, false);
  press(MARK_ALL);
  await waitFor(() => expect(button("Undo").disabled).toBe(false));
  press("Undo");
  await waitFor(() => expect(recorded()).toEqual([false, false, true]));
});

test("an answer from another tab is not undone, though this one doesn't know of it", async () => {
  await show();
  await screen.findByText("1 of 4 lodestones");
  press("Reset all");
  await waitFor(() => expect(button("Undo").disabled).toBe(false));
  answerElsewhere(2, false);
  press("Undo");
  await screen.findByText("Changed since, and left as they are: 1");
  expect(recorded()).toEqual([null, false, false]);
  await waitFor(() => expect(button("Falador").title).toBe("You don’t have this"));
  expect(screen.queryByRole("button", { name: "Undo" })).toBeNull();
});

test.each([404, 405])("a server that can't undo (%i) isn't said to", async (refusal) => {
  server.refusal = refusal;
  await show();
  await screen.findByText("1 of 4 lodestones");
  press(MARK_ALL);
  await screen.findByText("3 of 4 lodestones");
  await waitFor(() => expect(button("Reset all").disabled).toBe(false));
  expect(recorded()).toEqual([true, true, true]);
  expect(screen.queryByRole("button", { name: "Undo" })).toBeNull();
});

test.each([
  ["somebody else signing in", 404, () => signInAs("somebody-else")],
  ["somebody else signing in", 405, () => signInAs("yet-somebody-else")],
  ["a switch to another server", 404, () => activeTarget.set("elsewhere")],
  ["a switch to another server", 405, () => activeTarget.set("elsewhere-again")],
])("after %s, a late %i has nothing sent again", async (_, refusal, change) => {
  server.refusal = refusal;
  await show();
  await screen.findByText("1 of 4 lodestones");
  const letGo = hold();
  press("Reset all");
  await waitFor(() => expect(server.methods).toEqual(["POST"]));
  act(change);
  await screen.findByText("1 of 4 lodestones"); // theirs, which no reset is under way for
  await act(async () => {
    letGo();
    await new Promise((resolve) => setTimeout(resolve, 50));
  });
  expect(server.methods).toEqual(["POST"]);
  expect(recorded()).toEqual([null, false, true]);
});

test("a quest that nobody knows about is no reason to mark its lodestone", async () => {
  server.unlocks = [
    unlock("lodestone:menaphos", "Menaphos lodestone", needs("Started: The Jack of Spades", "unknown")),
  ];
  await show();
  await screen.findByText(/^Some lodestones need a quest. Sync your stats/);
  expect(screen.getByRole<HTMLButtonElement>("button", { name: MARK_ALL }).disabled).toBe(true);
});

test("a server from before it had a list says so", async () => {
  server.unlocks = null;
  await show();
  expect(await screen.findByText(/^This server is from before 0\.3\.1/)).toBeTruthy();
  expect(document.querySelector(".notice-error")).toBeNull();
});
