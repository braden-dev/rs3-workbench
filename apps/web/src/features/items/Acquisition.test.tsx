// @vitest-environment jsdom
import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { StrictMode, useState } from "react";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { AccountProvider, useAccounts } from "../../state/account";
import { IdentityProvider } from "../../state/identity";
import { SessionProvider } from "../../state/session";
import { ToastProvider } from "../../state/toasts";
import { WorkspaceProvider } from "../../state/workspace";
import { Acquisition } from "./Acquisition";

interface Asked {
  account: string;
  item: string;
  quantity: number;
  ancestors: string[];
}

// The API client takes these from the environment as soon as it is imported.
const server = vi.hoisted(() => {
  const server = {
    answers: {} as Record<string, unknown>, // by path; anything else is a 404
    asked: [] as Asked[],
    wishes: [] as { item_name: string; quantity: number }[],
    /** Answers to these wait until they are let go. */
    isHeld: (_: Asked) => false,
    isBroken: false,
    letGo: [] as (() => void)[],
  };
  globalThis.Request = class extends Request {
    constructor(input: string | URL | Request, init?: RequestInit) {
      super(typeof input === "string" ? new URL(input, "http://localhost") : input, init);
    }
  };
  const failure = (status: number, message: string) =>
    Response.json({ error: { code: "failed", message } }, { status });
  globalThis.fetch = async (input) => {
    const request = input as Request;
    const { pathname, searchParams } = new URL(request.url);
    if (request.method === "POST" && pathname === "/api/wishlist") {
      const wish = await request.json();
      server.wishes.push(wish);
      return Response.json(wish);
    }
    if (pathname in server.answers) return Response.json(server.answers[pathname]);
    if (pathname !== "/api/items/acquisition") return failure(404, "No such thing");
    const asked = {
      account: searchParams.get("account_id")!,
      item: searchParams.get("item")!,
      quantity: Number(searchParams.get("quantity")),
      ancestors: searchParams.getAll("ancestors"),
    };
    server.asked.push(asked);
    if (server.isHeld(asked)) await new Promise<void>((resolve) => server.letGo.push(resolve));
    if (server.isBroken) return failure(500, "The server is out of runes");
    return Response.json(answerTo(asked));
  };
  const answerTo = ({ account, item, quantity }: Asked) => ({
    coverage: { complete: [], missing: [], partial: [] },
    craft_vs_buy: null,
    nodes_used: 1,
    suppressed: [`${quantity} of ${item} for ${account}`],
    teammate_can_craft: false,
    truncated: false,
    root: {
      item,
      page: item,
      quantity,
      state: "resolved",
      status: "met",
      tradeable: true,
      best_cost_gp: null,
      hidden_routes: 0,
      blocked_routes: [],
      routes: [],
    },
  });
  return server;
});

const field = () => screen.getByLabelText<HTMLInputElement>("Quantity");
const button = (name: string) => screen.getByRole<HTMLButtonElement>("button", { name });
const type = (value: string) => fireEvent.change(field(), { target: { value } });
const quantities = () => server.asked.map((asked) => asked.quantity);
const result = () => document.querySelector(".acquisition-result");
const indicator = () => document.querySelector(".updating")!.textContent;
/** Longer than it waits for more to be typed. */
const settle = () => act(() => new Promise((resolve) => setTimeout(resolve, 250)));
const letGo = () => act(async () => server.letGo.splice(0).forEach((resolve) => resolve()));

/** One component throughout, whatever it is told to show, unlike the panels that use it. */
function Harness() {
  const { account, select } = useAccounts();
  const [shown, setShown] = useState<{ item: string; ancestors?: string[] }>({ item: "Rune bar" });
  if (!account) return null;
  return (
    <>
      <button onClick={() => select("b")}>Other character</button>
      <button onClick={() => setShown({ item: "Coal" })}>Other item</button>
      <button onClick={() => setShown({ item: "Rune bar", ancestors: ["Rune helm"] })}>
        As an ingredient
      </button>
      <Acquisition {...shown} />
    </>
  );
}

async function show() {
  render(
    <StrictMode>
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
      </IdentityProvider>
    </StrictMode>,
  );
  await screen.findByText("1 of Rune bar for a");
  await settle();
  expect(quantities()).toEqual([1]);
}

beforeEach(() => {
  localStorage.clear();
  sessionStorage.clear();
  Object.assign(server, { asked: [], wishes: [], letGo: [], isBroken: false, isHeld: () => false });
  const account = { account_mode: "main", is_members: true };
  server.answers = {
    "/api/session": { principal_id: "me", is_admin: true },
    "/api/accounts": [
      { id: "a", rsn: "Lima", ...account },
      { id: "b", rsn: "Mike", ...account },
    ],
    "/api/groups": [],
    "/api/runs": [],
  };
});
afterEach(cleanup);

test("another quantity leaves the field in place, focused, while it is on its way", async () => {
  await show();
  const before = field();
  before.focus();
  server.isHeld = () => true;
  type("5");
  expect(result()!.getAttribute("aria-busy")).toBe("true");
  await waitFor(() => expect(quantities()).toEqual([1, 5]));

  expect(field()).toBe(before);
  expect(document.activeElement).toBe(before);
  expect(before.value).toBe("5");
  expect(screen.getByText("1 of Rune bar for a")).toBeTruthy();
  expect(indicator()).toBe("Updating…");
  expect(result()!.getAttribute("aria-busy")).toBe("true");
  expect(screen.queryByText("Loading…")).toBeNull();

  await letGo();
  await screen.findByText("5 of Rune bar for a");
  expect(screen.queryByText("1 of Rune bar for a")).toBeNull();
  expect(indicator()).toBe("");
  expect(result()!.getAttribute("aria-busy")).toBe("false");
  expect(field()).toBe(before);
  expect(document.activeElement).toBe(before);
});

test("the field can be cleared, and only the finished number is asked about", async () => {
  await show();
  const before = field();
  before.focus();
  const seen = ["", "2", "25", "250"].map((text) => {
    type(text);
    return field().value;
  });
  expect(seen).toEqual(["", "2", "25", "250"]);
  await screen.findByText("250 of Rune bar for a");
  expect(quantities()).toEqual([1, 250]);
  expect(field()).toBe(before);
  expect(document.activeElement).toBe(before);
  expect(before.value).toBe("250");
});

test("an empty field stays empty until it is left, and is then 1", async () => {
  await show();
  type("7");
  await screen.findByText("7 of Rune bar for a");
  type("");
  await settle();
  expect(field().value).toBe("");
  expect(quantities()).toEqual([1, 7]);
  fireEvent.blur(field());
  expect(field().value).toBe("1");
  await screen.findByText("1 of Rune bar for a");
});

test.each([
  ["0", "1", 1],
  ["007", "7", 7],
  ["1,500", "1500", 1500],
  ["99999999", "1000000", 1_000_000],
])("%s becomes %s once the field is left", async (text, shown, quantity) => {
  await show();
  type(text);
  fireEvent.blur(field());
  expect(field().value).toBe(shown);
  await screen.findByText(`${quantity} of Rune bar for a`);
  expect(quantities().at(-1)).toBe(quantity);
});

test("it is no number field, whose arrows crash WebKitGTK", async () => {
  await show();
  expect([field().type, field().inputMode]).toEqual(["text", "numeric"]);
  expect(document.querySelector('input[type="number"]')).toBeNull();
});

test("the buttons can be pressed quickly, and end at 1", async () => {
  await show();
  const [less, more] = [button("Decrease quantity"), button("Increase quantity")];
  server.isHeld = () => true;
  more.focus();
  for (let i = 0; i < 20; i++) fireEvent.click(more);
  expect(field().value).toBe("21");
  await waitFor(() => expect(quantities()).toEqual([1, 21]));
  // Also while the answer is on its way.
  fireEvent.click(more);
  expect([button("Increase quantity"), document.activeElement]).toEqual([more, more]);
  await letGo();

  for (let i = 0; i < 30; i++) fireEvent.click(less);
  expect(field().value).toBe("1");
  expect(less.getAttribute("aria-disabled")).toBe("true");
  expect(less.disabled).toBe(false); // which would lose the focus
});

test("the arrow keys go up and down from what was typed, within bounds", async () => {
  await show();
  const press = (key: string) => {
    fireEvent.keyDown(field(), { key });
    return field().value;
  };
  type("9");
  expect([press("ArrowUp"), press("ArrowUp"), press("ArrowDown")]).toEqual(["10", "11", "10"]);
  type("1");
  expect(press("ArrowDown")).toBe("1");
  type("1000000");
  expect(press("ArrowUp")).toBe("1000000");
  expect(button("Increase quantity").getAttribute("aria-disabled")).toBe("true");
});

test("what is in the field counts at once for what is done with it", async () => {
  await show();
  type("40");
  fireEvent.click(button("Increase quantity"));
  fireEvent.click(button("Add to wishlist"));
  await waitFor(() => expect(server.wishes).toMatchObject([{ item_name: "Rune bar", quantity: 41 }]));
});

test("a quantity that can't be had says why, and the field is there to change it", async () => {
  await show();
  const before = field();
  before.focus();
  server.isBroken = true;
  type("5");
  await screen.findByText("The server is out of runes");
  expect(result()).toBeNull(); // nothing that could pass for the answer
  expect([field(), document.activeElement]).toEqual([before, before]);
  expect(before.value).toBe("5");

  server.isBroken = false;
  fireEvent.click(button("Try again"));
  await screen.findByText("5 of Rune bar for a");
  expect(screen.queryByText("The server is out of runes")).toBeNull();
  expect(field()).toBe(before);
});

test.each([
  ["Other item", "1 of Coal for a"],
  ["Other character", "1 of Rune bar for b"],
  ["As an ingredient", "1 of Rune bar for a"],
])("nothing is kept for another question: %s", async (change, answer) => {
  await show();
  server.isHeld = () => true;
  fireEvent.click(button(change));
  expect(result()).toBeNull();
  expect(screen.getByText("Loading…")).toBeTruthy();
  // Nor once a quantity is changed before that has been answered.
  type("3");
  await waitFor(() => expect(quantities().at(-1)).toBe(3));
  expect(result()).toBeNull();
  type("1");
  await settle();
  await letGo();
  await screen.findByText(answer);
});
