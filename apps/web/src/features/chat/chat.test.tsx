// @vitest-environment jsdom
import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { App } from "../../App";
import type { ChatStreamEvent } from "../../api/client";
import { AccountProvider } from "../../state/account";
import { IdentityProvider } from "../../state/identity";
import { SessionProvider } from "../../state/session";
import { ToastProvider } from "../../state/toasts";
import { arrange, withoutCitations, type Message } from "./conversation";
import { webAddress } from "./MarkdownText";
import { readEvents } from "./stream";

interface Sent {
  key: string;
  query: Record<string, string>;
  body: unknown;
  authorization: string | null;
}

/** An answer that is written piece by piece, by the test. */
interface Live {
  sent: Sent;
  signal: AbortSignal;
  push: (text: string) => void;
  end: () => void;
}

// The API client takes these from the environment as soon as it is imported.
const server = vi.hoisted(() => {
  const server = {
    // By "METHOD path"; anything else is a 404. A function is asked what to say.
    answers: {} as Record<string, unknown>,
    sent: [] as Sent[],
    live: [] as Live[],
    /** What the stream says instead of beginning, as servers do that don't know of it. */
    refusal: null as { status: number; body: unknown } | null,
    /** Keeps that back until it is let go. */
    held: null as Promise<void> | null,
  };
  globalThis.Request = class extends Request {
    constructor(input: string | URL | Request, init?: RequestInit) {
      super(typeof input === "string" ? new URL(input, "http://localhost") : input, init);
    }
  };
  globalThis.fetch = async (input) => {
    const request = input as Request;
    const { pathname, searchParams } = new URL(request.url);
    const key = `${request.method} ${pathname}`;
    const text = await request.text();
    const sent: Sent = {
      key,
      query: Object.fromEntries(searchParams),
      body: text ? JSON.parse(text) : null,
      authorization: request.headers.get("authorization"),
    };
    server.sent.push(sent);
    if (key === "POST /api/chat/stream") {
      await server.held;
      if (server.refusal) {
        return Response.json(server.refusal.body, { status: server.refusal.status });
      }
      const encoder = new TextEncoder();
      let controller!: ReadableStreamDefaultController<Uint8Array>;
      const body = new ReadableStream<Uint8Array>({ start: (c) => void (controller = c) });
      const { signal } = request;
      signal.addEventListener("abort", () => controller.error(signal.reason));
      server.live.push({
        sent,
        signal,
        push: (chunk) => {
          if (!signal.aborted) controller.enqueue(encoder.encode(chunk));
        },
        end: () => controller.close(),
      });
      return new Response(body, { headers: { "content-type": "text/event-stream" } });
    }
    const answer = server.answers[key];
    if (typeof answer === "function") return Response.json(answer(searchParams, sent.body));
    if (key in server.answers) return Response.json(answer);
    return Response.json({ error: { code: "not_found", message: "No such thing" } }, { status: 404 });
  };
  return server;
});

const AT = "2026-12-28T05:00:00Z";
const thread = (id: string, title: string) => ({
  id,
  account_id: "a",
  run_id: null,
  title,
  created_at: AT,
  updated_at: AT,
});
const message = (id: string, role: "user" | "assistant", content: string, more: object = {}) => ({
  id,
  role,
  content,
  tool_events: [],
  cards: [],
  proposals: [],
  cited: [],
  error: null,
  created_at: AT,
  ...more,
});

const asked = (key: string) => server.sent.filter((sent) => sent.key === key);
const latest = () => server.live.at(-1)!;

async function tell(...events: object[]) {
  await act(async () => {
    for (const event of events as ChatStreamEvent[]) {
      latest().push(`event: ${event.type}\ndata: ${JSON.stringify(event)}\n\n`);
    }
    await new Promise((resolve) => setTimeout(resolve));
  });
}
const begun = (answer_id = "m2", id = "t1") => ({
  type: "thread",
  thread: thread(id, "Where is Horvik?"),
  question: message("m1", "user", "Where is Horvik?"),
  answer_id,
});
const says = (text: string) => ({ type: "text_delta", text });
const done = (content: string, more: object = {}, id = "m2") => ({
  type: "done",
  message: message(id, "assistant", content, more),
});

async function show() {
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
  await screen.findByRole("combobox", { name: "Character" });
}
const question = () => screen.findByRole<HTMLTextAreaElement>("textbox", { name: "Question" });
const chat = () => document.querySelector<HTMLElement>(".ask")!;
const button = (name: string | RegExp) => within(chat()).getByRole("button", { name });

async function ask(text: string) {
  const field = await question();
  fireEvent.change(field, { target: { value: text } });
  await waitFor(() => expect(button("Ask")).toHaveProperty("disabled", false));
  const before = server.live.length;
  fireEvent.keyDown(field, { key: "Enter" });
  await waitFor(() => expect(server.live.length + asked("POST /api/ask").length).toBeGreaterThan(before));
  return field;
}

beforeEach(() => {
  localStorage.clear();
  sessionStorage.clear();
  Object.assign(server, { sent: [], live: [], refusal: null, held: null });
  server.answers = {
    "GET /api/session": { principal_id: "me", is_admin: true },
    "GET /api/accounts": [
      { id: "a", rsn: "Lima", account_mode: "main", is_members: true, group_id: "g" },
      { id: "b", rsn: "Mike", account_mode: "main", is_members: true, group_id: null },
    ],
    "GET /api/groups": [{ id: "g", name: "The Bois", mode: "clan_party" }],
    "GET /api/pulse": [],
    "GET /api/runs": [],
    "GET /api/quests": [],
    "GET /api/llm/profiles": [],
    "GET /api/llm/status": {
      is_offline: false,
      health: { ok: true, detail: "" },
      profile: { name: "Local", adapter_type: "openai_compat" },
    },
    "GET /api/chat/threads": [],
  };
});
afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

// ---------------------------------------------------------------------------- on and off

const isAboutAi = ({ key }: Sent) => /\/api\/(llm\/status|chat|ask)/.test(key);

test("without the assistant Lookup has the side panel, and nothing is asked of the AI", async () => {
  localStorage.setItem("rs3wb.ai", "off");
  await show();
  await screen.findByRole("heading", { name: "Lookup" });
  expect(chat()).toBeNull();
  expect(screen.queryByText(/Ask AI/)).toBeNull();
  expect(screen.getByRole("complementary", { name: "Lookup" }).dataset.panel).toBe("lookup");

  // Nor in Settings, which shows whether the provider answers.
  const tabs = screen.getByRole("navigation", { name: "Workspace" });
  fireEvent.click(within(tabs).getByRole("button", { name: "Settings" }));
  const setting = await screen.findByRole<HTMLInputElement>("checkbox", { name: /^Show AI Assistant/ });
  await screen.findByRole("heading", { name: "AI Provider" });
  expect(setting.checked).toBe(false);
  expect(server.sent.filter(isAboutAi)).toEqual([]);

  fireEvent.click(setting);
  expect(localStorage.getItem("rs3wb.ai")).toBe("on");
  await question();
  await waitFor(() => expect(asked("GET /api/llm/status")).not.toEqual([]));
});

const openTab = (name: string) => {
  const tabs = screen.getByRole("navigation", { name: "Workspace" });
  fireEvent.click(within(tabs).getByRole("button", { name }));
};
const setting = () => screen.findByRole<HTMLInputElement>("checkbox", { name: /^Show AI Assistant/ });
const aside = () => document.querySelector<HTMLElement>(".aside")!;
const view = (name: "Lookup" | "Ask AI") =>
  within(screen.getByRole("group", { name: "Side panel" })).getByRole("button", { name });

test("the assistant is there until the settings hide it, also the next time", async () => {
  await show();
  await question();
  fireEvent.click(view("Ask AI"));
  expect(aside().dataset.panel).toBe("ask");
  // Only there. The top bar has no room to spare for what is hardly ever used.
  expect(screen.queryByRole("button", { name: /AI Assistant/ })).toBeNull();
  openTab("Settings");
  fireEvent.click(await setting());
  expect(chat()).toBeNull();
  expect(screen.queryByRole("group", { name: "Side panel" })).toBeNull();
  expect(aside().dataset.panel).toBe("lookup");

  cleanup();
  server.sent = [];
  await show();
  await screen.findByRole("heading", { name: "Lookup" });
  expect(chat()).toBeNull();
  expect(server.sent.filter(isAboutAi)).toEqual([]);
});

test("hiding the assistant calls off its answer, and gives the room back", async () => {
  await show();
  await ask("Where is Horvik?");
  fireEvent.click(button("Expand the chat"));
  expect(document.querySelector<HTMLElement>(".aside")!.dataset.expanded).toBe("true");
  expect(screen.queryByRole("separator")).toBeNull();
  openTab("Settings");
  fireEvent.click(await setting());
  expect(latest().signal.aborted).toBe(true);
  expect(document.querySelector<HTMLElement>(".aside")!.dataset.expanded).toBeUndefined();
  expect(screen.getByRole("separator", { name: "Width of the side panel" })).toBeTruthy();
});

test("a look at Lookup leaves the chat as it was, and the other way round", async () => {
  server.answers["GET /api/items/search"] = [];
  server.answers["GET /api/travel"] = [];
  await show();
  fireEvent.click(view("Ask AI"));
  await ask("Where is Horvik?");
  await tell(begun(), says("In Varrock."), done("In Varrock."));
  const field = await question();
  fireEvent.change(field, { target: { value: "And Lowe?" } });
  fireEvent.click(button("Expand the chat"));
  expect(aside().dataset.expanded).toBe("true");

  fireEvent.click(view("Lookup"));
  expect(aside().dataset.panel).toBe("lookup");
  expect(aside().dataset.expanded).toBeUndefined(); // that was for the chat
  const search = screen.getByRole<HTMLInputElement>("searchbox", { name: /^Find an item/ });
  fireEvent.change(search, { target: { value: "Reldo" } });

  fireEvent.click(view("Ask AI"));
  expect(aside().dataset.panel).toBe("ask");
  expect(aside().dataset.expanded).toBeUndefined();
  expect(await question()).toBe(field);
  expect(field.value).toBe("And Lowe?");
  expect(within(chat()).getByText("In Varrock.")).toBeTruthy();
  expect(asked("POST /api/chat/stream")).toHaveLength(1);
  fireEvent.click(view("Lookup"));
  expect(screen.getByRole("searchbox", { name: /^Find an item/ })).toBe(search);
  expect(search.value).toBe("Reldo");
});

test("putting the side panel away makes the chat its usual size, and keeps it", async () => {
  await show();
  fireEvent.click(view("Ask AI"));
  const field = await question();
  fireEvent.change(field, { target: { value: "And Lowe?" } });
  fireEvent.click(button("Expand the chat"));
  fireEvent.click(screen.getByRole("button", { name: "Hide the side panel" }));
  expect(aside().hidden).toBe(true);
  fireEvent.click(screen.getByRole("button", { name: "Show the side panel" }));
  expect(aside().dataset).toMatchObject({ panel: "ask" });
  expect(aside().dataset.expanded).toBeUndefined();
  expect((await question()).value).toBe("And Lowe?");
});

// ------------------------------------------------------------------------- a conversation

test("a question leaves the field at once, and its answer shows while it is written", async () => {
  await show();
  const field = await question();
  fireEvent.change(field, { target: { value: "Where is\nHorvik?" } });
  fireEvent.keyDown(field, { key: "Enter", shiftKey: true });
  expect(server.live).toEqual([]);
  await ask("Where is Horvik?");
  expect(field.value).toBe("");
  expect(within(chat()).getByText("Where is Horvik?")).toBeTruthy();
  expect(latest().sent).toMatchObject({
    query: { account_id: "a" },
    body: { message: "Where is Horvik?", thread_id: null, run_id: null, lookup_subject: null },
  });
  expect(within(chat()).getByText("Thinking…")).toBeTruthy();

  await tell(begun(), { type: "tool_start", id: "1.0", name: "locate_place", label: "Locating Horvik" });
  expect(within(chat()).getByText("Locating Horvik…")).toBeTruthy();
  await tell({ type: "tool_done", id: "1.0", name: "locate_place", label: "Locating Horvik", is_error: false });
  expect(within(chat()).getByText("Looked up 1 thing")).toBeTruthy();
  await tell(says("In **Var"));
  await tell(says("rock**, 99 steps north."));
  expect(within(chat()).getByText("Varrock").tagName).toBe("STRONG");
  // The next one can be written meanwhile, but not sent yet.
  fireEvent.change(field, { target: { value: "And Lowe?" } });
  fireEvent.keyDown(field, { key: "Enter" });
  expect(server.live).toHaveLength(1);

  // Whatever was shown of it, this is the answer.
  await tell({ type: "replace_text", text: "In **Varrock**." });
  expect(chat().textContent).not.toContain("99 steps");
  await tell(done("In **Varrock**, by the square."));
  expect(chat().textContent).toContain("by the square");
  await waitFor(() => expect(button("Ask")).toHaveProperty("disabled", false));
  fireEvent.keyDown(field, { key: "Enter" });
  await waitFor(() => expect(server.live).toHaveLength(2));
  expect(latest().sent.body).toMatchObject({ message: "And Lowe?", thread_id: "t1" });
});

test("an answer can be stopped, and gives way to what the server has checked of it", async () => {
  server.answers["GET /api/chat/threads/t1"] = {
    thread: thread("t1", "Where is Horvik?"),
    messages: [
      message("m1", "user", "Where is Horvik?"),
      message("m2", "assistant", "In Varrock.", { error: "Stopped before it was finished" }),
    ],
    outcomes: [],
  };
  await show();
  await ask("Where is Horvik?");
  await tell(begun(), says("In Varrock. He sells 700"));
  const live = latest();
  fireEvent.click(button("Stop"));
  expect(live.signal.aborted).toBe(true);
  expect(within(chat()).getByText("Stopped before it was finished")).toBeTruthy();
  expect(within(chat()).getByText(/Nothing above has been checked/)).toBeTruthy();
  expect(document.activeElement).toBe(await question());
  expect(button("Ask")).toBeTruthy();
  await waitFor(() => expect(chat().textContent).not.toContain("700"));
  expect(within(chat()).getByText("In Varrock.")).toBeTruthy();
  expect(within(chat()).queryByText(/Nothing above has been checked/)).toBeNull();
  expect(screen.queryByText(/can't be reached/)).toBeNull();
});

test("the next question need not wait until a stopped answer has been kept", async () => {
  let looks = 0;
  server.answers["GET /api/chat/threads/t1"] = () => ({
    thread: thread("t1", "Where is Horvik?"),
    messages: [
      message("m1", "user", "Where is Horvik?"),
      ++looks === 1
        ? message("m2", "assistant", "", { is_pending: true })
        : message("m2", "assistant", "In Varrock.", { error: "Stopped before it was finished" }),
      message("m3", "user", "And Lowe?"),
      message("m4", "assistant", "", { is_pending: true }),
    ],
    outcomes: [],
  });
  await show();
  await ask("Where is Horvik?");
  await tell(begun(), says("In Varrock. He sells 700"));
  fireEvent.click(button("Stop"));
  await ask("And Lowe?");
  expect(latest().sent.body).toMatchObject({ thread_id: "t1" });
  await tell(begun("m4"), says("Next to him"));
  await waitFor(() => expect(looks).toBe(1));
  expect(chat().textContent).toContain("700"); // its place was kept, but that is all so far
  await waitFor(() => expect(chat().textContent).not.toContain("700"), { timeout: 2000 });
  await tell(done("Next door.", {}, "m4"));
  const said = [...chat().querySelectorAll(".chat-message")].map((one) => one.textContent);
  expect(said).toEqual([
    "Where is Horvik?",
    expect.stringContaining("In Varrock."),
    "And Lowe?",
    expect.stringContaining("Next door."),
  ]);
});

test("Escape stops an answer and leaves the drawer open", async () => {
  vi.stubGlobal("matchMedia", () => ({
    matches: true,
    addEventListener: () => undefined,
    removeEventListener: () => undefined,
  }));
  await show();
  fireEvent.click(screen.getByRole("button", { name: "Lookup & AI" }));
  fireEvent.click(await screen.findByRole("button", { name: "Ask AI" }));
  const field = await ask("Where is Horvik?");
  fireEvent.keyDown(field, { key: "Escape" });
  expect(latest().signal.aborted).toBe(true);
  expect(screen.getByRole("dialog")).toBeTruthy();
  fireEvent.keyDown(field, { key: "Escape" });
  expect(screen.queryByRole("dialog")).toBeNull();
});

test("an answer that is cut off says so, and can be asked for again", async () => {
  await show();
  await ask("Where is Horvik?");
  await act(async () => latest().end());
  await within(chat()).findByText("The connection was lost before the answer was finished");
  fireEvent.click(button("Ask again"));
  await waitFor(() => expect(server.live).toHaveLength(2));
  // The server never got the first one, so this takes its place.
  expect(within(chat()).getAllByText("Where is Horvik?")).toHaveLength(1);
  await tell(begun(), { type: "error", message: "The AI took too long to answer" });
  await tell(done("", { error: "The AI took too long to answer" }));
  expect(within(chat()).getByText("The AI took too long to answer")).toBeTruthy();
});

test("starters go by what is on screen", async () => {
  server.answers["GET /api/runs"] = [{ id: "r", status: "active", title: "Demon Slayer" }];
  server.answers["GET /api/runs/r"] = {
    ...{ id: "r", status: "active", title: "Demon Slayer", steps: [], pins: [], breadcrumbs: [] },
    ...{ steps_checked: 2, steps_total: 9, version: 1, state: {} },
  };
  await show();
  const context = await screen.findByRole("list", { name: "The AI knows about" });
  expect(within(context).queryByText("Demon Slayer · 2 of 9")).toBeNull();
  fireEvent.click(await screen.findByText("Continue"));
  await within(context).findByText("Demon Slayer · 2 of 9");
  expect(within(context).getByText("Lima")).toBeTruthy();
  fireEvent.click(await screen.findByRole("button", { name: "What do I still need for Demon Slayer?" }));
  await waitFor(() => expect(server.live).toHaveLength(1));
  expect(latest().sent.body).toMatchObject({
    message: "What do I still need for Demon Slayer?",
    run_id: "r",
  });
  expect(screen.queryByRole("list", { name: "Questions to start with" })).toBeNull();
  expect(document.activeElement).toBe(await question());
});

test("a finished answer can be copied, without what refers to its cards", async () => {
  const writeText = vi.fn(async () => undefined);
  vi.stubGlobal("navigator", Object.assign(Object.create(navigator), { clipboard: { writeText } }));
  await show();
  await ask("Where is Horvik?");
  await tell(begun(), done("In Varrock [E1, E2]."));
  fireEvent.click(button("Copy this answer"));
  await waitFor(() => expect(writeText).toHaveBeenCalledWith("In Varrock."));
});

// ------------------------------------------------------------------------ what it may show

const HOSTILE = [
  "<img src=x onerror=alert(1)><script>alert(1)</script>",
  "![tracker](https://evil.example/pixel.png)",
  "[a](javascript:alert(1)) [b](data:text/html,x) [c](/api/session) [d](//evil.example)",
  "[e](vbscript:x) [f](JaVaScRiPt:alert(1)) <javascript:alert(1)>",
  "[fine](https://example.com/x) [Horvik](http://runescape.wiki/w/Horvik)",
].join("\n\n");

test("Markdown makes no HTML, no pictures, and links only to the web", async () => {
  server.answers["GET /api/wiki/page"] = (query: URLSearchParams) => ({
    title: query.get("title"),
    page: query.get("title"),
    revid: 1,
    url: "https://runescape.wiki/w/Horvik",
    sections: [],
    html: `<p>All about ${query.get("title")}</p>`,
    fetched_at: AT,
    from_cache: true,
  });
  await show();
  await ask("Where is Horvik?");
  await tell(begun(), says(HOSTILE));
  const text = () => chat().querySelector(".chat-text")!;
  const check = () => {
    expect(text().querySelector("img, script, iframe, [onerror]")).toBeNull();
    const links = [...text().querySelectorAll("a")].map((link) => link.getAttribute("href"));
    expect(links).toEqual(["https://example.com/x", "https://runescape.wiki/w/Horvik"]);
  };
  check();
  await tell(done(HOSTILE));
  check();
  const outside = within(chat()).getByRole("link", { name: "fine" });
  expect(outside.getAttribute("rel")).toBe("noopener noreferrer");
  expect(outside.getAttribute("target")).toBe("_blank");

  // The wiki opens beside the work, and the chat is as it was after that.
  fireEvent.click(within(chat()).getByRole("link", { name: "Horvik" }));
  await screen.findByText("All about Horvik");
  fireEvent.click(screen.getByRole("button", { name: "Close the wiki" }));
  expect(text()).toBeTruthy();
});

test.each([
  ["https://example.com/a?b#c", "https://example.com/a?b#c"],
  ["http://www.runescape.wiki/w/Horvik#Shop", "https://runescape.wiki/w/Horvik#Shop"],
  ["https://runescape.wiki.evil.example/w/A", "https://runescape.wiki.evil.example/w/A"],
  ["javascript:alert(1)", ""],
  ["file:///etc/passwd", ""],
  ["mailto:a@b.c", ""],
  ["tauri://localhost/", ""],
  ["/api/session", ""],
  ["", ""],
])("the address %j becomes %j", (address, expected) => {
  expect(webAddress(address)).toBe(expected);
});

// ------------------------------------------------------------------------------- its cards

const SPOT = {
  ...{ x: 3229, y: 3438, plane: 0, map_id: 28, map_name: "Gielinor Surface", zoom: 2 },
  ...{ label: "Horvik", polygons: [], points: [[3229, 3438]] },
};
const WAY = {
  ...{ id: "varrock", name: "Varrock lodestone", destination: "Varrock", kind: "lodestone" },
  ...{ availability: "available", requirements: [], distance_tiles: 60, direction: "north" },
  ...{ url: "https://runescape.wiki/w/Varrock_lodestone", notes: "", coords: { x: 3214, y: 3376, plane: 0 } },
};
const PLACE = {
  ...{ id: "E1", kind: "place", title: "Where to find Horvik", subject: "Horvik", facts: ["Varrock"] },
  url: "https://runescape.wiki/w/Horvik",
  ui_data: {
    ...{ kind: "place", title: "Horvik", page: "Horvik", url: "https://runescape.wiki/w/Horvik" },
    ...{ summary: "An armourer.", location_text: "Varrock", map_version: "2026-11-30" },
    ...{ image_url: "https://runescape.wiki/images/Horvik.png", image_large_url: null, image_alt: "" },
    ...{ spot: SPOT, travel: WAY },
  },
};
const ITEM = {
  ...{ id: "E2", kind: "item", title: "Ways to get Rune platebody", subject: "Rune platebody" },
  facts: ["Buy it"],
  ui_data: {
    ...{ kind: "item", item: "Rune platebody", quantity: 1 },
    best_route: {
      ...{ method: "shop", title: "Horvik's Armour Shop", status: "met", price_text: "65,000 gp" },
      ...{ total_cost_gp: null, locations: ["Varrock"] },
    },
    teammates: [{ account_id: "z", rsn: "Zulu", status: "met", summary: "99 Smithing" }],
    ...{ teammate_can_craft: true, is_on_wishlist: false, is_on_group_wishlist: false },
  },
};
const WIKI = {
  ...{ id: "E3", kind: "wiki", title: "Wiki: Zaros", subject: "Zaros", facts: ["A god"] },
  url: "https://runescape.wiki/w/Zaros",
  ui_data: {
    ...{ kind: "wiki", title: "Zaros", page: "Zaros", url: "https://runescape.wiki/w/Zaros" },
    ...{ summary: "The Empty Lord.", sections: ["History"] },
  },
};
const FACTS = { id: "E4", kind: "quest", title: "Demon Slayer", facts: ["Start in Varrock"] };
const cards = (...found: object[]) => found.map((card) => ({ type: "card", card }));

test("a place comes with its map and the way there, and opens in Lookup", async () => {
  await show();
  await ask("Where is Horvik?");
  await tell(begun(), ...cards(PLACE));
  const card = within(chat()).getByRole("region", { name: "Horvik" });
  expect(within(card).getByRole("group", { name: "Map of Horvik" })).toBeTruthy();
  expect(within(card).getByText("Varrock lodestone", { selector: "strong" })).toBeTruthy();
  expect(within(card).getByRole("img", { name: "Horvik" }).getAttribute("src")).toContain("Horvik.png");
  await tell(done("In Varrock.", { cards: [PLACE] }));

  fireEvent.click(view("Ask AI"));
  fireEvent.click(button("Expand the chat"));
  fireEvent.click(within(card).getByRole("button", { name: "Open in Lookup" }));
  // Which has to be in view for that.
  expect(aside().dataset.panel).toBe("lookup");
  expect(document.querySelector<HTMLElement>(".aside")!.dataset.expanded).toBeUndefined();
  await waitFor(() => expect(asked("GET /api/places/resolve")[0]!.query.title).toBe("Horvik"));
  expect(within(chat()).getByText("In Varrock.")).toBeTruthy();
  fireEvent.change(await question(), { target: { value: "And now?" } });
  fireEvent.keyDown(await question(), { key: "Enter" });
  await waitFor(() => expect(server.live).toHaveLength(2));
  expect(latest().sent.body).toMatchObject({ lookup_subject: { kind: "place", name: "Horvik" } });
});

test("an item says how to get it and who could make it, and goes on either list", async () => {
  server.answers["POST /api/wishlist"] = (_: unknown, body: { item_name: string }) => body;
  await show();
  await ask("Where do I get a rune platebody?");
  await tell(begun(), ...cards(ITEM), says("From Horvik [E2]."), done("From Horvik [E2].", { cards: [ITEM], cited: ["E2"] }));
  const card = within(chat()).getByRole("region", { name: "Rune platebody" });
  expect(within(card).getByText("Horvik's Armour Shop")).toBeTruthy();
  expect(within(card).getByText("Zulu can make it (99 Smithing)")).toBeTruthy();
  fireEvent.click(within(card).getByRole("button", { name: "Add to wishlist" }));
  await within(card).findByRole("button", { name: "On your wishlist" });
  fireEvent.click(within(card).getByRole("button", { name: "Add to group list" }));
  await within(card).findByRole("button", { name: "On the group list" });
  expect(asked("POST /api/wishlist").map(({ body }) => body)).toMatchObject([
    { item_name: "Rune platebody", owner_type: "account", group_id: null },
    { item_name: "Rune platebody", owner_type: "group", group_id: "g" },
  ]);
  expect(asked("POST /api/wishlist").every(({ query }) => query.account_id === "a")).toBe(true);
  fireEvent.click(within(card).getByRole("button", { name: "Open in Lookup" }));
  await waitFor(() => expect(asked("GET /api/items/acquisition")[0]!.query.item).toBe("Rune platebody"));
});

test("a free pickup comes with the nearest teleport to it", async () => {
  const nearest_travel = {
    ...{ name: "Seers' Village lodestone", status: "met", destination: "Seers' Village" },
    ...{ distance_tiles: 57, direction: "W", wiki_url: "", requirements: [], place: "The wood" },
  };
  const best_route = {
    ...{ method: "spawn", title: "Pick up in The wood (5 spawns)", status: "met" },
    ...{ price_text: null, total_cost_gp: null, locations: ["The wood"], spawn_count: 5 },
    nearest_travel,
  };
  await show();
  await ask("Where are dwellberries?");
  const found = { ...ITEM, ui_data: { ...ITEM.ui_data, best_route } };
  await tell(begun(), ...cards(found), done("In the wood [E2].", { cards: [found], cited: ["E2"] }));
  const card = within(chat()).getByRole("region", { name: "Rune platebody" });
  expect(within(card).getByText("Spawn")).toBeTruthy();
  expect(within(card).getByText("Free pickup")).toBeTruthy();
  const chip = within(card).getByRole("button", { name: "Seers' Village lodestone · 57 tiles W" });
  expect(chip.title).toBe("See The wood on the map");
});

test("a wiki page can be read from its card", async () => {
  server.answers["GET /api/wiki/page"] = {
    ...{ title: "Zaros", page: "Zaros", revid: 1, url: "https://runescape.wiki/w/Zaros", sections: [] },
    ...{ html: "<p>All about Zaros</p>", fetched_at: AT, from_cache: true },
  };
  await show();
  await ask("Who is Zaros?");
  await tell(begun(), ...cards(WIKI), done("A god.", { cards: [WIKI] }));
  const card = within(chat()).getByRole("region", { name: "Zaros" });
  expect(within(card).getByText("The Empty Lord.")).toBeTruthy();
  fireEvent.click(within(card).getByRole("link", { name: "Read in Wiki" }));
  await screen.findByText("All about Zaros");
});

test("the rest of what was found is folded away, unless there is nothing else", async () => {
  await show();
  await ask("Demon Slayer?");
  await tell(begun(), done("Go to Varrock [E4].", { cards: [FACTS], cited: ["E4"] }));
  const more = within(chat()).getByText("Facts it was given (1)").closest("details")!;
  expect(more.open).toBe(false);
  expect(within(chat()).getByTitle("Demon Slayer").textContent).toBe("[E4]");
  await ask("Demon Slayer?");
  await tell(begun("m4"), done("", { cards: [FACTS] }, "m4"));
  expect(within(chat()).getByText("Start in Varrock", { selector: "[open] li" })).toBeTruthy();
});

test("a suggestion is applied by the player alone, and can be taken back", async () => {
  const proposal = {
    ...{ id: "p1", proposal_type: "launch_quest", payload: { quest: "Demon Slayer" } },
    ...{ summary: "Start Demon Slayer", account_id: "a" },
  };
  const outcome = { proposal_id: "p1", message: "Started", run_id: null, post_apply_version: 4 };
  server.answers["POST /api/proposals/apply"] = { ...outcome, operation: "apply" };
  server.answers["POST /api/proposals/undo"] = {
    ...{ ...outcome, operation: "undo", message: "Taken back", post_apply_version: null },
  };
  await show();
  await ask("Start Demon Slayer");
  await tell(begun(), says("Shall I?"), { type: "proposal", proposal });
  await tell(done("Shall I?", { proposals: [proposal] }));
  expect(asked("POST /api/proposals/apply")).toEqual([]);
  fireEvent.click(button("Apply"));
  fireEvent.click(await within(chat()).findByRole("button", { name: "Undo" }));
  await within(chat()).findByText("Undone");
  expect(asked("POST /api/proposals/apply")[0]!.body).toEqual(proposal);
  expect(asked("POST /api/proposals/undo")[0]!.body).toEqual({
    proposal_id: "p1",
    post_apply_version: 4,
  });
});

// ------------------------------------------------------------------------ earlier chats

test("earlier chats can be opened, left for a new one, and deleted", async () => {
  const proposal = { id: "p1", proposal_type: "add_pin", payload: {}, summary: "Pin it", account_id: "a" };
  server.answers["GET /api/chat/threads"] = [thread("t9", "About Zaros"), thread("t8", "Old")];
  server.answers["GET /api/chat/threads/t9"] = {
    thread: thread("t9", "About Zaros"),
    messages: [
      message("m1", "user", "Who is Zaros?"),
      message("m2", "assistant", "A god.", { proposals: [proposal] }),
    ],
    outcomes: [{ proposal_id: "p1", operation: "apply", message: "", post_apply_version: 2 }],
  };
  server.answers["DELETE /api/chat/threads/t9"] = null;
  await show();
  await ask("Where is Horvik?");
  await tell(begun(), says("In Var"));
  const first = latest();
  fireEvent.click(button("Earlier chats"));
  fireEvent.click(await within(chat()).findByRole("button", { name: /^About Zaros/ }));
  expect(first.signal.aborted).toBe(true); // nobody waits for that one any more
  await within(chat()).findByText("A god.");
  expect(chat().textContent).not.toContain("Horvik");
  expect(button("Undo")).toBeTruthy(); // it had been applied before
  await ask("Since when?");
  expect(latest().sent.body).toMatchObject({ thread_id: "t9" });
  await tell(done("Always.", {}, "m4"));

  fireEvent.click(button("New chat"));
  expect(chat().textContent).not.toContain("Zaros");
  await ask("Hello?");
  expect(latest().sent.body).toMatchObject({ thread_id: null });
  await tell(begun("m9", "t10"), done("Hi.", {}, "m9"));

  fireEvent.click(button("Earlier chats"));
  fireEvent.click(await within(chat()).findByRole("button", { name: "Delete “About Zaros”" }));
  expect(asked("DELETE /api/chat/threads/t9")).toEqual([]);
  fireEvent.click(button("Really delete “About Zaros”"));
  await waitFor(() => expect(asked("DELETE /api/chat/threads/t9")).toHaveLength(1));
  expect(asked("DELETE /api/chat/threads/t9")[0]!.query).toEqual({ account_id: "a" });
  expect(within(chat()).getByText("Hi.")).toBeTruthy();
});

test("a chat with an answer still on its way shows that once it is there", async () => {
  let looks = 0;
  server.answers["GET /api/chat/threads"] = [thread("t9", "About Zaros")];
  server.answers["GET /api/chat/threads/t9"] = () => ({
    thread: thread("t9", "About Zaros"),
    messages: [
      message("m1", "user", "Who is Zaros?"),
      ++looks === 1
        ? message("m2", "assistant", "", { is_pending: true })
        : message("m2", "assistant", "A god."),
    ],
    outcomes: [],
  });
  await show();
  await question();
  fireEvent.click(button("Earlier chats"));
  fireEvent.click(await within(chat()).findByRole("button", { name: /^About Zaros/ }));
  await within(chat()).findByText("This answer isn’t finished yet");
  expect(within(chat()).queryByRole("button", { name: "Ask again" })).toBeNull();
  await within(chat()).findByText("A god.");
  expect(chat().textContent).not.toContain("finished yet");
});

// ------------------------------------------------------------------ nobody else's business

test("another character starts afresh, and the answer for the last one is called off", async () => {
  server.answers["GET /api/chat/threads"] = (query: URLSearchParams) =>
    query.get("account_id") === "a" ? [thread("t1", "Lima's secret")] : [];
  await show();
  await ask("Where is Horvik?");
  await tell(begun(), says("In Varrock"));
  const live = latest();
  fireEvent.change(screen.getByRole("combobox", { name: "Character" }), { target: { value: "b" } });
  expect(live.signal.aborted).toBe(true);
  await question();
  expect(chat().textContent).not.toContain("Varrock");
  fireEvent.click(button("Earlier chats"));
  await within(chat()).findByText("No earlier chats with this character.");
  expect(chat().textContent).not.toContain("secret");
  expect(asked("GET /api/chat/threads").at(-1)!.query).toEqual({ account_id: "b" });
  await ask("And for me?");
  expect(latest().sent).toMatchObject({ query: { account_id: "b" }, body: { thread_id: null } });
});

test("another person calls off the answer, and it is not asked for again in their name", async () => {
  await show();
  await ask("Where is Horvik?");
  await tell(begun(), says("In Varrock"));
  const live = latest();
  server.sent = [];
  act(() => {
    localStorage.setItem("rs3wb.token", "theirs");
    window.dispatchEvent(new Event("storage"));
  });
  expect(live.signal.aborted).toBe(true);
  await question();
  expect(chat().textContent).not.toContain("Varrock");
  expect(server.sent.every(({ authorization }) => authorization === "Bearer theirs")).toBe(true);
  expect(server.sent.some(({ key }) => /POST|threads\/t1/.test(key))).toBe(false);
});

test("whoever is refused halfway has to sign in, and sees nothing of the chat", async () => {
  await show();
  await question();
  const refusal = { error: { code: "unauthenticated", message: "Sign in" } };
  server.refusal = { status: 401, body: refusal };
  const field = await question();
  fireEvent.change(field, { target: { value: "Where is Horvik?" } });
  await waitFor(() => expect(button("Ask")).toHaveProperty("disabled", false));
  fireEvent.keyDown(field, { key: "Enter" });
  await waitFor(() => expect(asked("GET /api/session").length).toBeGreaterThan(1));
  await waitFor(() => expect(document.body.textContent).not.toContain("Where is Horvik?"));
});

// --------------------------------------------------------------------- servers before 0.4

test.each([
  ["that serves this page", 405, { detail: "Method Not Allowed" }],
  ["that the desktop app is connected to", 404, { detail: "Not Found" }],
])("an older server %s is asked one question at a time", async (_, status, body) => {
  server.refusal = { status, body };
  server.answers["POST /api/ask"] = {
    ...{ mode: "ai", text: "In Varrock [E4].", evidence: [FACTS], cited: ["E4"], proposals: [] },
    ...{ error: null, tool_rounds: 0, usage: {} },
  };
  await show();
  const field = await ask("Where is Horvik?");
  expect(field.value).toBe("");
  await within(chat()).findByText(/^In Varrock/);
  expect(asked("POST /api/ask")[0]).toMatchObject({
    query: { account_id: "a" },
    body: { question: "Where is Horvik?", run_id: null },
  });
  expect(within(chat()).getByText(/This server is older/)).toBeTruthy();
  expect(within(chat()).queryByRole("button", { name: "Earlier chats" })).toBeNull();
  fireEvent.change(field, { target: { value: "And Lowe?" } });
  await waitFor(() => expect(button("Ask")).toHaveProperty("disabled", false));
  fireEvent.keyDown(field, { key: "Enter" });
  await waitFor(() => expect(asked("POST /api/ask")).toHaveLength(2));
  expect(asked("POST /api/chat/stream")).toHaveLength(1); // it is not tried again
});

test("an older server is not asked again by whoever has taken over", async () => {
  let release = () => {};
  server.held = new Promise((resolve) => (release = resolve));
  server.refusal = { status: 405, body: { detail: "Method Not Allowed" } };
  await show();
  const field = await question();
  fireEvent.change(field, { target: { value: "Where is Horvik?" } });
  await waitFor(() => expect(button("Ask")).toHaveProperty("disabled", false));
  fireEvent.keyDown(field, { key: "Enter" });
  await waitFor(() => expect(asked("POST /api/chat/stream")).toHaveLength(1));
  await act(async () => {
    localStorage.setItem("rs3wb.token", "theirs");
    window.dispatchEvent(new Event("storage"));
    release();
    await new Promise((resolve) => setTimeout(resolve, 50));
  });
  await question();
  expect(asked("POST /api/ask")).toEqual([]);
});

test("a chat that was deleted elsewhere is no reason to take the server for an older one", async () => {
  server.refusal = { status: 404, body: { error: { code: "not_found", message: "No such chat" } } };
  await show();
  const field = await question();
  fireEvent.change(field, { target: { value: "Where is Horvik?" } });
  await waitFor(() => expect(button("Ask")).toHaveProperty("disabled", false));
  fireEvent.keyDown(field, { key: "Enter" });
  await within(chat()).findByText("No such chat");
  expect(asked("POST /api/ask")).toEqual([]);
});

// ------------------------------------------------------------------------------ the parts

test("events are put together however they were cut, and signs of life passed over", async () => {
  const bytes = new TextEncoder().encode(
    ': still here\n\nevent: text_delta\ndata: {"type":"text_delta","text":"Årdougne"}\n\n' +
      'event: text_delta\r\ndata: {"type":"text_delta",\r\ndata: "text":"!"}\r\n\r\ndata: {"cut',
  );
  for (const size of [1, 7, bytes.length]) {
    const stream = new ReadableStream<Uint8Array>({
      start(controller) {
        for (let at = 0; at < bytes.length; at += size) controller.enqueue(bytes.slice(at, at + size));
        controller.close();
      },
    });
    const events: ChatStreamEvent[] = [];
    for await (const event of readEvents(stream)) events.push(event);
    expect(events.map((event) => "text" in event && event.text)).toEqual(["Årdougne", "!"]);
  }
});

test("a wiki page is drawn once, and only if the answer rests on it", () => {
  const page = (id: string, subject: string, title = subject) => ({ ...WIKI, id, subject, ui_data: { ...WIKI.ui_data, title } });
  const search = { id: "E1", kind: "search", title: "Wiki search: zaros", facts: ["Zaros"] };
  const read = [search, page("E2", "Zaros"), page("E3", "Zaros", "Zaros — History"), page("E4", "Sliske")];
  const base = { cards: read, text: "Text.", steps: [] } as unknown as Message;
  const leading = (message: Message) => arrange(message)[0].map((card) => card.id);
  expect(leading({ ...base, cited: ["E1", "E3"] })).toEqual(["E3"]);
  expect(leading({ ...base, cited: ["E2", "E3", "E4"] })).toEqual(["E2", "E4"]);
  // Nothing says which of them matter, or not yet.
  expect(leading({ ...base, cited: [] })).toEqual(["E2", "E4"]);
  expect(leading({ ...base, cited: null, text: "" })).toEqual(["E2", "E4"]);
  // The others are still there to look at.
  expect(arrange({ ...base, cited: ["E3"] })[1].map((card) => card.id)).toEqual(["E1", "E2", "E4"]);
});

test("an item leads only if the answer rests on it", () => {
  const base = { cards: [PLACE, ITEM, FACTS], text: "Text [E4].", steps: [] } as unknown as Message;
  const found = [{ id: "1", name: "get_item_sources", label: "", state: "done" as const }];
  const ids = (message: Message) => arrange(message).map((all) => all.map((card) => card.id));
  expect(ids({ ...base, cited: ["E4"] })).toEqual([["E1"], ["E2", "E4"]]);
  expect(ids({ ...base, cited: null, text: "Text [E2, E4]" })).toEqual([["E1", "E2"], ["E4"]]);
  expect(ids({ ...base, cited: [], text: "Text." })).toEqual([["E1"], ["E2", "E4"]]);
  expect(ids({ ...base, cited: [], text: "Text.", steps: found })).toEqual([["E1", "E2"], ["E4"]]);
  expect(ids({ ...base, cited: [], text: "" })).toEqual([["E1", "E2", "E4"], []]);
  expect(withoutCitations("One [E1], two [E2, E3].")).toBe("One, two.");
});

test.each([["grow", "Farming"], ["gather", "Mining"]])(
  "a teammate can %s it even when the best personal route is a shop", async (action, skill) => {
    await show();
    await ask("Can a teammate help?");
    const teammates = [{ ...ITEM.ui_data.teammates[0], action, summary: "93 " + skill }];
    const found = { ...ITEM, ui_data: { ...ITEM.ui_data, teammates } };
    await tell(begun(), ...cards(found), done("Yes [E2].", { cards: [found], cited: ["E2"] }));
    expect(within(chat()).getByText(`Zulu can ${action} it (93 ${skill})`)).toBeTruthy();
  },
);

test("only clean first mentions become evidence links, including in emphasis", async () => {
  await show();
  await ask("What should I do?");
  const evidence = [PLACE, ITEM, WIKI, { ...FACTS, kind: "quest", subject: "Demon Slayer" }];
  const text = "Horviks `Horvik` **Horvik** Horvik, Rune platebody, Zaros and Demon Slayer [E1].";
  await tell(begun(), done(text, { cards: evidence }));
  const prose = within(chat().querySelector<HTMLElement>(".chat-text")!);
  expect(prose.getAllByRole("button", { name: "Horvik" })).toHaveLength(1);
  expect(prose.getByRole("button", { name: "Rune platebody" })).toBeTruthy();
  expect(prose.getByRole("link", { name: "Zaros" }).getAttribute("href")).toBe("https://runescape.wiki/w/Zaros");
  expect(prose.getByRole("button", { name: "Demon Slayer" })).toBeTruthy();
  fireEvent.click(prose.getByRole("button", { name: "Horvik" }));
  await waitFor(() => expect(server.sent.some(({ key, query }) =>
    key === "GET /api/places/resolve" && query.title === "Horvik")).toBe(true));
});

test("generic wiki section headings never become standalone entity links", async () => {
  await show();
  await ask("Where should I go?");
  const fishing = {
    ...WIKI,
    id: "E1",
    subject: "Fishing Guild",
    url: "https://runescape.wiki/w/Fishing_Guild",
    ui_data: {
      ...WIKI.ui_data,
      page: "Fishing Guild",
      title: "Fishing Guild",
      sections: ["Getting there", "Rewards", "Location"],
    },
  };
  const rellekka = {
    ...WIKI,
    id: "E2",
    subject: "Rellekka Hunter area",
    url: "https://runescape.wiki/w/Rellekka_Hunter_area",
    ui_data: {
      ...WIKI.ui_data,
      page: "Rellekka Hunter area",
      title: "Rellekka Hunter area",
      sections: ["Getting there", "Combat", "Drops"],
    },
  };
  const text = "The Fishing Guild is handy. Getting there is easy, the rewards are good, and raise your combat first.";
  await tell(begun(), done(text, { cards: [fishing, rellekka] }));
  const prose = within(chat().querySelector<HTMLElement>(".chat-text")!);
  expect(prose.getByRole("link", { name: "Fishing Guild" }).getAttribute("href"))
    .toBe("https://runescape.wiki/w/Fishing_Guild");
  expect(prose.queryByRole("link", { name: /getting there/i })).toBeNull();
  expect(prose.queryByRole("link", { name: /rewards/i })).toBeNull();
  expect(prose.queryByRole("link", { name: /combat/i })).toBeNull();
});

test("earlier chats group by date, paginate at 30, and filter by search", async () => {
  const now = Date.now();
  const ago = (days: number) => new Date(now - days * 86_400_000).toISOString();
  server.answers["GET /api/chat/threads"] = Array.from({ length: 35 }, (_, i) => ({
    id: `t-${i}`,
    account_id: "a",
    title: i === 0 ? "Hunter training route" : i === 34 ? "Ancient Tears of Guthix note" : `Chat ${i}`,
    created_at: ago(i < 2 ? 0 : i < 4 ? 1 : i < 10 ? 5 : 40),
    updated_at: ago(i < 2 ? 0 : i < 4 ? 1 : i < 10 ? 5 : 40),
  }));
  await show();
  await question();
  fireEvent.click(button("Earlier chats"));
  const drawer = within(await within(chat()).findByRole("group", { name: "Earlier chats" }));
  expect(drawer.getByText("Today")).toBeTruthy();
  expect(drawer.getByText("Yesterday")).toBeTruthy();
  expect(drawer.getByText("Last 7 days")).toBeTruthy();
  expect(drawer.getByText("Older")).toBeTruthy();
  expect(drawer.queryByText("Ancient Tears of Guthix note")).toBeNull();
  fireEvent.click(drawer.getByRole("button", { name: "Show more (5 older)" }));
  expect(drawer.getByText("Ancient Tears of Guthix note")).toBeTruthy();
  const search = drawer.getByRole("searchbox", { name: "Search earlier chats" });
  fireEvent.change(search, { target: { value: "guthix" } });
  expect(drawer.getByText("Ancient Tears of Guthix note")).toBeTruthy();
  expect(drawer.queryByText("Hunter training route")).toBeNull();
});

test("Ask AI follows a preview link and never borrows another tracked quest", async () => {
  server.answers["GET /api/runs"] = [{
    id: "plague", title: "Plague City", module_id: "quests", target_entity: "Plague City",
    steps_checked: 3, steps_total: 12, status: "active",
  }];
  server.answers["GET /api/quests/guide"] = {
    quest_page: "Biohazard",
    steps: [{ title: "Find Elena", section: "Start", detail: { links: [{ page: "Elena", label: "Elena" }] } }],
  };
  await show();
  await ask("What should I do?");
  expect(latest().sent.body).toMatchObject({ run_id: null });
  const evidence = [{ ...FACTS, subject: "Biohazard", title: "Quest: Biohazard" }];
  await tell(begun(), done("Try Biohazard.", { cards: evidence }));
  fireEvent.click(button("Biohazard"));
  await screen.findByRole("heading", { name: "Biohazard" });
  expect(asked("POST /api/quests/launch")).toHaveLength(0);
  expect(asked("GET /api/runs/plague")).toHaveLength(0);
  await ask("What do I bring?");
  expect(latest().sent.body).toMatchObject({ run_id: null, quest_page: "Biohazard" });
  expect(screen.getByText("In your current step")).toBeTruthy();
});

test("an open note follows chat, with a reviewable rewrite and versioned toast Undo", async () => {
  const note = {
    id: "n1", title: "Mining trip", account_id: "a", body_md: "Original supplies", version: 3,
    done_count: 0, total_count: 0, updated_at: AT, steps: [], backlinks: [], links: [],
  };
  server.answers["GET /api/notes"] = [note];
  server.answers["GET /api/notes/n1"] = note;
  const proposal = {
    id: "p2", proposal_type: "rewrite_note", expected_version: 3, account_id: "a",
    payload: { note_id: "n1", expected_version: 3, body_md: "Updated supplies" },
    summary: "Rewrite Mining trip",
  };
  const outcome = { proposal_id: "p2", note_id: "n1", message: "Note updated" };
  server.answers["POST /api/proposals/apply"] = { ...outcome, operation: "apply", post_apply_version: 4 };
  server.answers["POST /api/proposals/undo"] = { ...outcome, operation: "undo", message: "Taken back" };
  await show();
  fireEvent.click(screen.getByRole("button", { name: "Notes" }));
  fireEvent.click(await screen.findByRole("button", { name: /Mining trip/ }));
  fireEvent.click(await within(screen.getByRole("main")).findByRole("button", { name: "Ask AI" }));
  await within(chat()).findByText("Open note · Mining trip");
  await ask("Rewrite my note");
  expect(latest().sent.body).toMatchObject({ note_id: note.id });
  await tell(begun(), done("", { proposals: [proposal], error: "Answer withheld" }));
  await within(chat()).findByText(/Original supplies/);
  expect(within(chat()).getByText(/Updated supplies/)).toBeTruthy();
  expect(asked("POST /api/proposals/apply")).toEqual([]);
  fireEvent.click(button("Apply"));
  fireEvent.click(await screen.findByRole("button", { name: /Note updated.*Undo/ }));
  await within(chat()).findByText("Undone");
  expect(asked("POST /api/proposals/undo")[0]!.body).toEqual({
    proposal_id: "p2", post_apply_version: 4,
  });
});
