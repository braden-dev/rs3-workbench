// @vitest-environment jsdom
import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, expect, test, vi } from "vitest";
import { IdentityProvider } from "../../state/identity";
import { ToastProvider } from "../../state/toasts";
import type { Note, Step } from "./hooks";
import Notes from "./Notes";
import { SaveToNote } from "./SaveToNote";
import { Body } from "./Steps";

const server = vi.hoisted(() => {
  const write = vi.fn();
  const openQuest = vi.fn();
  const view = { detail: null as Note | null };
  globalThis.Request = class extends Request {
    constructor(input: string | URL | Request, init?: RequestInit) {
      super(typeof input === "string" ? new URL(input, "http://localhost") : input, init);
    }
  };
  globalThis.fetch = async (input) => {
    const req = input as Request;
    if (view.detail) {
      if (req.method !== "GET") {
        const url = new URL(req.url);
        const body =
          req.method === "DELETE"
            ? { expected_version: Number(url.searchParams.get("expected_version")) }
            : await req.json();
        const result = await write(url.pathname, body);
        if (result) return result;
      }
      return Response.json(view.detail);
    }
    const note = { id: "one", title: "Plan", version: 1 };
    if (req.method === "POST") {
      write(new URL(req.url).pathname);
      return Response.json(note);
    }
    return Response.json([note]);
  };
  return { write, openQuest, inspect: vi.fn(), view };
});
vi.mock("../../state/account", () => ({ useAccount: () => ({ id: "a" }) }));
vi.mock("../../state/workspace", () => ({
  useWorkspace: () => ({
    noteId: server.view.detail?.id,
    openQuest: server.openQuest,
    inspect: server.inspect,
    openNote: vi.fn(),
  }),
}));
vi.mock("../wiki/WikiReader", () => ({ useWiki: () => ({}) }));
afterEach(() => {
  cleanup();
  server.view.detail = null;
  server.write.mockReset();
  vi.clearAllMocks();
});

test("emoji and code samples do not shift Markdown chips or change literal examples", () => {
  const emojis = "🍳".repeat(128);
  const literal = "[[quest:Biohazard]]";
  const quest = "[[quest:Chef's Assistant]]";
  const defaults = {
    current_level: null,
    current_xp: null,
    guide_done: null,
    guide_total: null,
    manual: false,
    percent: null,
    remaining_xp: null,
  };
  const note = {
    body_md: emojis + " `" + literal + "` **" + quest + "**\n\n~~~\n" + quest + "\n~~~",
    links: [
      {
        ...defaults,
        token: quest,
        kind: "quest",
        target_key: "Chef's Assistant",
        label: "Chef's Assistant",
        reasons: ["Needs 32 Cooking", "Needs a quest"],
        status: "locked",
      },
      {
        ...defaults,
        token: literal,
        kind: "quest",
        target_key: "Biohazard",
        label: "Biohazard",
        reasons: [],
        status: "unknown",
      },
    ],
  } satisfies Pick<Note, "body_md" | "links">;
  const view = render(<Body note={note} />);
  expect(view.container.textContent).toContain(emojis);
  expect(Array.from(view.container.querySelectorAll("code"), (e) => e.textContent?.trim())).toEqual(
    [literal, quest],
  );
  const chip = screen.getByRole("button");
  expect(chip.textContent).toContain("Chef's Assistant");
  expect(chip.textContent).not.toContain("Needs");
  expect(chip.title).toContain("Needs 32 Cooking · Needs a quest");
  fireEvent.click(chip);
  expect(server.openQuest).toHaveBeenCalledWith("Chef's Assistant");
});

test.each(["Create note", "Save step"])(
  "two immediate submissions of %s write once",
  async (action) => {
    HTMLDialogElement.prototype.showModal = vi.fn();
    HTMLDialogElement.prototype.close = vi.fn();
    const create = action === "Create note";
    render(
      <IdentityProvider>
        {create ? <Notes /> : <SaveToNote kind="quest" name="Biohazard" />}
      </IdentityProvider>,
    );
    fireEvent.click(screen.getByText(create ? "+ New note" : "Save to note…"));
    if (create)
      fireEvent.change(screen.getByLabelText("Note title"), { target: { value: "New plan" } });
    else {
      await screen.findByText("Plan");
      fireEvent.change(screen.getByLabelText("Destination note"), { target: { value: "one" } });
    }
    const form = screen.getByText(action).closest("form")!;
    await act(async () => {
      fireEvent.submit(form);
      fireEvent.submit(form);
    });
    await waitFor(() =>
      expect(server.write.mock.calls).toEqual([[create ? "/api/notes" : "/api/notes/one/steps"]]),
    );
  },
);

const button = (name: string | RegExp) => screen.getByRole("button", { name });
async function detail(rows: (Partial<Step> & Pick<Step, "label" | "kind">)[], body_md = "") {
  const steps: Step[] = rows.map((row, position) => ({
    position,
    id: "s" + position,
    status: "manual",
    manual: row.kind === "text" || row.status === "manual",
    checked: row.status === "completed",
    target_key: row.label,
    reasons: [],
    target_level: null,
    target_xp: null,
    remaining_xp: null,
    current_level: null,
    current_xp: null,
    guide_done: null,
    guide_total: null,
    percent: null,
    wishlist_item_id: null,
    ...row,
  }));
  server.view.detail = {
    id: "one",
    account_id: "a",
    version: 4,
    title: "Plan",
    body_md,
    steps,
    total_count: steps.length,
    done_count: steps.filter((s) => s.status === "completed").length,
    do_next: steps.find((s) => !["completed", "locked"].includes(s.status)) ?? null,
    unknown_count: 0,
    archived: false,
    pinned: false,
    links: [],
    backlinks: [{ id: "other", title: "Another plan" }],
    backlink_count: 1,
    created_at: "",
    updated_at: "",
  };
  render(
    <IdentityProvider>
      <ToastProvider>
        <Notes />
      </ToastProvider>
    </IdentityProvider>,
  );
  await screen.findByText("Edit");
}

test("plain notes can start writing or add a plan, and options dismiss on Escape and outside", async () => {
  await detail([]);
  expect(screen.queryByLabelText("Plan steps")).toBeNull();
  expect(button("Pin").getAttribute("aria-pressed")).toBe("false");
  expect(button("Ask AI")).toBeTruthy();
  const options = button("Note options");
  fireEvent.click(options);
  expect(button("Archive")).toBeTruthy();
  expect(button("Delete")).toBeTruthy();
  expect(screen.getAllByText("+ Add steps")).toHaveLength(2);
  fireEvent.keyDown(document, { key: "Escape" });
  expect(screen.queryByText("Delete")).toBeNull();
  expect(document.activeElement).toBe(options);
  fireEvent.click(options);
  fireEvent.pointerDown(document.body);
  expect(options.getAttribute("aria-expanded")).toBe("false");
  fireEvent.click(button(/Start writing/));
  expect(document.activeElement).toBe(screen.getByLabelText("Note body"));
  fireEvent.click(button("+ Add steps"));
  expect(screen.getByLabelText("Step name")).toBeTruthy();
  expect(button("Steps · 0/0").getAttribute("aria-pressed")).toBe("true");
  fireEvent.click(button("Cancel"));
  expect(screen.queryByLabelText("Plan steps")).toBeNull();
  fireEvent.click(button("Done"));
  expect(button("Edit")).toBeTruthy();
});

test("Edit selects Notes, focuses the editor and leaves plan actions alive", async () => {
  await detail(
    [
      { kind: "quest", label: "Biohazard", status: "ready" },
      { kind: "text", label: "Bring food" },
    ],
    "## First stop",
  );
  const card = screen.getByRole("region", { name: "Notes" });
  expect(card.contains(screen.getByText("First stop"))).toBe(true);
  expect(card.contains(button("Another plan"))).toBe(true);
  expect(button("Open quest").closest(".note-next")).toBeTruthy();
  expect(screen.getByText("Ready to start")).toBeTruthy();
  const check = screen.getByLabelText("Bring food");
  fireEvent.click(button("Steps · 0/2"));
  fireEvent.click(button("Edit"));
  expect(button("Notes").getAttribute("aria-pressed")).toBe("true");
  expect(document.activeElement).toBe(screen.getByLabelText("Note body"));
  expect(screen.getByLabelText("Bring food")).toBe(check);
  fireEvent.click(button("Biohazard"));
  expect(server.openQuest).toHaveBeenCalledWith("Biohazard");
  fireEvent.click(check);
  await waitFor(() =>
    expect(server.write).toHaveBeenCalledWith(
      "/api/notes/one/steps/s1",
      expect.objectContaining({ expected_version: 4, checked: true }),
    ),
  );
  expect(screen.getByDisplayValue("## First stop")).toBeTruthy();
});

test("item quantities stay in the label while Lookup opens the item and Wishlist links the step", async () => {
  await detail([{ kind: "item", label: "10 magic logs", target_key: "Magic logs", status: "manual" }]);
  fireEvent.click(button("10 magic logs"));
  fireEvent.click(button("Lookup"));
  expect(server.inspect.mock.calls).toEqual([
    [{ kind: "item", name: "Magic logs" }],
    [{ kind: "item", name: "Magic logs" }],
  ]);
  fireEvent.click(button("+ Wishlist"));
  await waitFor(() =>
    expect(server.write).toHaveBeenCalledWith("/api/notes/one/steps/s0", {
      expected_version: 4,
      add_to_wishlist: true,
    }),
  );
});

test("rows show compact XP, skill actions, full requirements and grouped completion", async () => {
  const reasons = ["Needs 75 Mining (have 50)", "Needs 75 Agility", "Needs Making History"];
  await detail([
    {
      kind: "skill",
      label: "Agility",
      status: "in_progress",
      current_level: 33,
      target_level: 75,
      percent: 10,
      remaining_xp: 1190000.4,
    },
    { kind: "skill", label: "Mining", status: "completed", current_level: 83, target_level: 75 },
    { kind: "quest", label: "Plague's End", status: "locked", reasons },
    {
      kind: "quest",
      label: "Within the Light",
      status: "in_progress",
      guide_done: 3,
      guide_total: 8,
    },
    { kind: "item", label: "Milk", status: "manual" },
    { kind: "item", label: "Pot", status: "in_progress", wishlist_item_id: "linked" },
    { kind: "text", label: "Bank gear", status: "completed" },
  ]);
  expect(screen.getByText("1.19M XP left").title).toBe("1,190,000 XP left");
  expect(screen.getByText("Lvl 33 / 75")).toBeTruthy();
  expect(screen.getByAltText("Agility")).toBeTruthy();
  expect(screen.getByText("In progress · 3/8 guide steps")).toBeTruthy();
  expect(button("+ Wishlist").closest(".note-step")?.textContent).toContain("Milk");
  const toggle = button(/Locked.*\+1 more/);
  expect(toggle.title).toBe(reasons.join("\n"));
  expect(screen.queryByText(reasons[2]!)).toBeNull();
  fireEvent.click(toggle);
  expect(screen.getByText(reasons[2]!)).toBeTruthy();
  fireEvent.click(toggle);
  expect(screen.queryByText("Mining")).toBeNull();
  fireEvent.click(button("Completed (2)"));
  expect(screen.getByText("Level 83 · Complete")).toBeTruthy();
  expect(button("Set goal").closest(".note-step")?.textContent).toContain("Agility");
  expect(button("Delete Bank gear")).toBeTruthy();
  fireEvent.click(screen.getByLabelText("Bank gear"));
  await waitFor(() =>
    expect(server.write).toHaveBeenCalledWith(
      "/api/notes/one/steps/s6",
      expect.objectContaining({ checked: false }),
    ),
  );
});

test.each([
  ["Move down A", ["s2", "s1", "s0", "s3"]],
  ["Move up D", ["s0", "s3", "s2", "s1"]],
] as const)("reordering %s preserves the other group's positions", async (action, step_ids) => {
  await detail([
    { kind: "text", label: "A" },
    { kind: "text", label: "B", status: "completed" },
    { kind: "text", label: "C" },
    { kind: "text", label: "D", status: "completed" },
  ]);
  fireEvent.click(button("Completed (2)"));
  expect((button("Move down C") as HTMLButtonElement).disabled).toBe(true);
  expect((button("Move up B") as HTMLButtonElement).disabled).toBe(true);
  fireEvent.click(button(action));
  await waitFor(() =>
    expect(server.write).toHaveBeenCalledWith("/api/notes/one/steps/reorder", {
      step_ids,
      expected_version: 4,
    }),
  );
});

const stale = () =>
  Response.json({ error: { message: "Plan changed", code: "stale_version" } }, { status: 409 });

test.each([
  ["tick", "/steps/s0", { checked: true }],
  ["add", "/steps", { label: "New task" }],
  ["Move down A", "/steps/reorder", { step_ids: ["s1", "s0"] }],
  ["Delete A", "/steps/s0", {}],
  ["+ Wishlist", "/steps/s1", { add_to_wishlist: true }],
  ["Pin", "", { pinned: true }],
  ["Archive", "", { archived: true }],
] as const)(
  "%s retries once while a committed text save is awaiting its reply",
  async (action, path, payload) => {
    await detail([
      { kind: "text", label: "A" },
      { kind: "item", label: "B", status: "manual" },
    ]);
    const saved = { ...server.view.detail!, version: 5, body_md: "Draft" };
    let release!: () => void;
    server.write
      .mockImplementationOnce(() => {
        server.view.detail = saved;
        return new Promise<Response>((resolve) => {
          release = () => resolve(Response.json(saved));
        });
      })
      .mockImplementationOnce(stale)
      .mockImplementationOnce(() => {
        server.view.detail = {
          ...saved,
          version: 6,
          pinned: action === "Pin",
          archived: action === "Archive",
        };
        return Response.json(server.view.detail);
      });
    fireEvent.click(button("Edit"));
    fireEvent.change(screen.getByLabelText("Note body"), { target: { value: "Draft" } });
    await waitFor(() => expect(server.write).toHaveBeenCalledTimes(1));
    if (action === "tick") fireEvent.click(screen.getByLabelText("A"));
    else if (action === "add") {
      fireEvent.change(screen.getByLabelText("Step name"), { target: { value: "New task" } });
      fireEvent.click(button("+ Add step"));
    } else {
      if (action === "Archive") fireEvent.click(button("Note options"));
      fireEvent.click(button(action));
    }
    await waitFor(() => expect(server.write).toHaveBeenCalledTimes(3));
    expect(server.write.mock.calls.slice(1)).toEqual(
      [4, 5].map((expected_version) => [
        "/api/notes/one" + path,
        expect.objectContaining({ ...payload, expected_version }),
      ]),
    );
    release();
    await screen.findByText("Saved");
    expect(screen.getByDisplayValue("Draft")).toBeTruthy();
    expect(screen.queryByText("Plan changed")).toBeNull();
    if (action === "Pin") expect(button("Pin").getAttribute("aria-pressed")).toBe("true");
  },
);

test.each(["order", "label", "checked", "wishlist_item_id", "second conflict"])(
  "step writes stop on a real conflict (%s)",
  async (change) => {
    await detail([
      { kind: "text", label: "A" },
      { kind: "item", label: "B", status: "manual" },
    ]);
    const current = server.view.detail!;
    const steps = current.steps.map((s) => ({ ...s }));
    if (change === "order") steps.reverse();
    if (change === "label") steps[1]!.label = "Other";
    if (change === "checked") steps[1]!.checked = true;
    if (change === "wishlist_item_id") steps[1]!.wishlist_item_id = "linked";
    server.view.detail = { ...current, version: 5, steps };
    server.write.mockImplementation(stale);
    fireEvent.click(button("Move down A"));
    await screen.findByText("Plan changed");
    expect(server.write).toHaveBeenCalledTimes(change === "second conflict" ? 2 : 1);
  },
);
