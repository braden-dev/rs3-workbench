// @vitest-environment jsdom
import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, expect, test, vi } from "vitest";
import { IdentityProvider } from "../../state/identity";
import type { Note } from "./hooks";
import Notes from "./Notes";
import { SaveToNote } from "./SaveToNote";
import { Body } from "./Steps";

const server = vi.hoisted(() => {
  const write = vi.fn();
  const openQuest = vi.fn();
  globalThis.Request = class extends Request {
    constructor(input: string | URL | Request, init?: RequestInit) {
      super(typeof input === "string" ? new URL(input, "http://localhost") : input, init);
    }
  };
  globalThis.fetch = async (input) => {
    const req = input as Request;
    const note = { id: "one", title: "Plan", version: 1 };
    if (req.method === "POST") {
      write(new URL(req.url).pathname);
      return Response.json(note);
    }
    return Response.json([note]);
  };
  return { write, openQuest };
});
vi.mock("../../state/account", () => ({ useAccount: () => ({ id: "a" }) }));
vi.mock("../../state/workspace", () => ({
  useWorkspace: () => ({ openQuest: server.openQuest, openNote: vi.fn() }),
}));
vi.mock("../wiki/WikiReader", () => ({ useWiki: () => ({}) }));
afterEach(() => {
  cleanup();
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
        reasons: [],
        status: "ready",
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
