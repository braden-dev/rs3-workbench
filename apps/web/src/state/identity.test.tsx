// @vitest-environment jsdom
import { focusManager } from "@tanstack/react-query";
import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { StrictMode } from "react";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { useRuns } from "../api/hooks";
import { accessToken } from "../api/token";
import { AccountProvider, useAccount, useAccounts } from "./account";
import { IdentityProvider } from "./identity";
import { SessionProvider, useSession, useSignOut } from "./session";
import { ToastProvider } from "./toasts";

// The API client takes these from the environment as soon as it is imported.
const network = vi.hoisted(() => {
  const network = { answer: null as ((request: Request) => Promise<Response>) | null };
  globalThis.Request = class extends Request {
    constructor(input: string | URL | Request, init?: RequestInit) {
      super(typeof input === "string" ? new URL(input, "http://localhost") : input, init);
    }
  };
  globalThis.fetch = (request) => network.answer!(request as Request);
  return network;
});

/** Two people on one server. Each has a character, and a run that is nobody else's business. */
const PEOPLE = {
  a: { principal_id: "person-a", is_admin: false, character: "Alpha", run: "Alpha's secret run" },
  b: { principal_id: "person-b", is_admin: false, character: "Bravo", run: "Bravo's own run" },
};
type Person = (typeof PEOPLE)[keyof typeof PEOPLE];

const server = {
  people: {} as Record<string, Person>, // by access token
  proxied: null as Person | null, // whom a sign-in proxy names, whatever the token
  log: [] as { path: string; token: string | null }[],
  hold: null as Promise<void> | null, // keeps the answers about runs back
};

async function answer(request: Request): Promise<Response> {
  const { pathname, searchParams } = new URL(request.url);
  const token = request.headers.get("Authorization")?.replace("Bearer ", "") ?? null;
  server.log.push({ path: pathname, token });
  const person = server.proxied ?? server.people[token ?? ""];
  const json = (body: unknown, status = 200) => Response.json(body, { status });
  if (!person) return json({ error: { code: "unauthenticated", message: "Sign in" } }, 401);
  const { principal_id, is_admin, character } = person;
  if (pathname === "/api/session") return json({ principal_id, is_admin });
  if (pathname === "/api/accounts") return json([{ id: `id-${character}`, rsn: character }]);
  if (pathname === "/api/runs") {
    if (server.hold) await server.hold;
    const isTheirs = searchParams.get("account_id") === `id-${character}`;
    if (isTheirs) return json([{ id: `run-${character}`, title: person.run }]);
  }
  return json({ error: { code: "not_found", message: "No such thing" } }, 404);
}

function Screen() {
  const { account } = useAccounts();
  return account ? <Character /> : <p>No character</p>;
}

function Character() {
  const { principal_id } = useSession();
  const { select } = useAccounts();
  const account = useAccount();
  const runs = useRuns();
  const signOut = useSignOut();
  return (
    <>
      <p>{`${principal_id} plays ${account.rsn}`}</p>
      <ul>{runs.data?.map((run) => <li key={run.id}>{run.title}</li>)}</ul>
      <button onClick={() => select(account.id)}>Choose</button>
      <button onClick={() => void runs.refetch()}>Reload</button>
      {signOut && <button onClick={signOut}>Sign out</button>}
    </>
  );
}

const show = () =>
  render(
    <StrictMode>
      <IdentityProvider>
        <ToastProvider>
          <SessionProvider>
            <AccountProvider>
              <Screen />
            </AccountProvider>
          </SessionProvider>
        </ToastProvider>
      </IdentityProvider>
    </StrictMode>,
  );

const click = (name: string) => fireEvent.click(screen.getByRole("button", { name }));

async function signIn(token: string) {
  fireEvent.change(await screen.findByLabelText(/Access token/), { target: { value: token } });
  click("Sign in");
}

/** Records whatever of A's is on screen at any moment from now on, however briefly. */
function watchForA(): string[] {
  const seen: string[] = [];
  const look = () => {
    const text = document.body.textContent ?? "";
    if (/Alpha|person-a/.test(text)) seen.push(text);
  };
  look();
  new MutationObserver(look).observe(document.body, {
    childList: true,
    subtree: true,
    characterData: true,
  });
  return seen;
}

/** B sees their own things, which were fetched for them and not found lying around. */
async function expectOnlyB(token: string | null) {
  await screen.findByText("Bravo's own run");
  expect(screen.getByText("person-b plays Bravo")).toBeTruthy();
  expect(document.body.textContent).not.toMatch(/Alpha|person-a/);
  for (const path of ["/api/session", "/api/accounts", "/api/runs"]) {
    expect(server.log.some((r) => r.path === path && r.token === token), path).toBe(true);
  }
  for (const storage of [localStorage, sessionStorage]) {
    expect(storage.getItem("rs3wb.account")).toBeNull();
  }
}

async function startAsA() {
  accessToken.set("token-a");
  show();
  await screen.findByText("Alpha's secret run");
  click("Choose");
  expect(sessionStorage.getItem("rs3wb.account")).toBe("id-Alpha");
}

beforeEach(() => {
  localStorage.clear();
  sessionStorage.clear();
  server.people = { "token-a": PEOPLE.a, "token-b": PEOPLE.b };
  server.proxied = null;
  server.hold = null;
  server.log = [];
  network.answer = answer;
});

afterEach(() => {
  cleanup();
  focusManager.setFocused(undefined);
});

test("A, then a 401, then B within 30 seconds: B gets nothing of A's", async () => {
  const started = Date.now();
  await startAsA();
  delete server.people["token-a"]; // access withdrawn while the page is open
  click("Reload");
  await screen.findByLabelText(/Access token/);
  expect(document.body.textContent).not.toMatch(/Alpha|person-a/);
  expect(sessionStorage.getItem("rs3wb.account")).toBeNull();

  server.log = [];
  const seen = watchForA();
  await signIn("token-b");
  await expectOnlyB("token-b");
  expect(seen).toEqual([]);
  expect(Date.now() - started).toBeLessThan(30_000); // well within what counts as fresh
});

test("signing out leaves nothing for the next person", async () => {
  await startAsA();
  click("Sign out");
  await screen.findByLabelText(/Access token/);
  server.log = [];
  const seen = watchForA();
  await signIn("token-b");
  await expectOnlyB("token-b");
  expect(seen).toEqual([]);
});

test("another tab signing in as B replaces A here too", async () => {
  await startAsA();
  server.log = [];
  accessToken.set("token-b");
  act(() => {
    window.dispatchEvent(new StorageEvent("storage", { key: "rs3wb.token" }));
  });
  const seen = watchForA();
  await expectOnlyB("token-b");
  expect(seen).toEqual([]);
});

test("another tab changing something else changes nothing here", async () => {
  await startAsA();
  server.log = [];
  localStorage.setItem("rs3wb.account", "id-Somebody");
  act(() => {
    window.dispatchEvent(new StorageEvent("storage", { key: "rs3wb.account" }));
  });
  expect(screen.getByText("Alpha's secret run")).toBeTruthy();
  expect(server.log).toEqual([]);
});

test("a proxy naming somebody else replaces A when the page is next looked at", async () => {
  server.proxied = PEOPLE.a;
  show();
  await screen.findByText("Alpha's secret run");
  click("Choose");
  server.proxied = PEOPLE.b;
  server.log = [];
  act(() => {
    focusManager.setFocused(false);
    focusManager.setFocused(true);
  });
  await expectOnlyB(null);
});

test("an answer meant for A that arrives late never reaches B", async () => {
  await startAsA();
  let release = () => {};
  server.hold = new Promise((resolve) => (release = resolve));
  click("Reload"); // A's request is under way...
  accessToken.set("token-b");
  act(() => {
    window.dispatchEvent(new StorageEvent("storage", { key: "rs3wb.token" }));
  });
  await screen.findByText("person-b plays Bravo");
  const seen = watchForA();
  server.log = server.log.filter((request) => request.token === "token-b");
  release(); // ...and is answered once B is here
  await expectOnlyB("token-b");
  await waitFor(() => expect(seen).toEqual([]));
});

test("a refusal meant for A that arrives late doesn't sign B out", async () => {
  await startAsA();
  let release = () => {};
  const held = new Promise<void>((resolve) => (release = resolve));
  network.answer = async (request) => {
    if (!request.headers.get("Authorization")?.endsWith("token-a")) return answer(request);
    await held;
    return Response.json({}, { status: 401 });
  };
  click("Reload");
  accessToken.set("token-b");
  act(() => {
    window.dispatchEvent(new StorageEvent("storage", { key: "rs3wb.token" }));
  });
  await expectOnlyB("token-b");
  await act(async () => {
    release();
    await new Promise((resolve) => setTimeout(resolve, 20));
  });
  expect(screen.getByText("person-b plays Bravo")).toBeTruthy();
});

test("in a browser, being offline still makes requests wait", async () => {
  await startAsA();
  server.log = [];
  act(() => void window.dispatchEvent(new Event("offline")));
  click("Reload");
  await act(() => new Promise((resolve) => setTimeout(resolve, 20)));
  expect(server.log).toEqual([]);
  act(() => void window.dispatchEvent(new Event("online")));
  await waitFor(() => expect(server.log.some((r) => r.path === "/api/runs")).toBe(true));
});
