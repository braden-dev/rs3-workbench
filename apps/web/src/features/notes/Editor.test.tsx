// @vitest-environment jsdom
import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, expect, test, vi } from "vitest";
import { IdentityProvider } from "../../state/identity";
import { ToastProvider } from "../../state/toasts";
import { Editor } from "./Editor";
import type { Note } from "./hooks";

const server = vi.hoisted(() => {
  const patch = vi.fn<(body: { expected_version: number; body_md: string }) => Promise<Response>>();
  const reads: string[] = [];
  const latest = vi.fn<() => Response>();
  globalThis.Request = class extends Request {
    constructor(input: string | URL | Request, init?: RequestInit) {
      super(typeof input === "string" ? new URL(input, "http://localhost") : input, init);
    }
  };
  globalThis.fetch = async (input) => {
    const req = input as Request;
    if (req.method === "PATCH") return patch(await req.json());
    reads.push(new URL(req.url).pathname);
    if (req.url.includes("/api/notes/demo")) return latest();
    return Response.json([
      { kind: "quest", target_key: "Chef's Assistant", label: "Chef's Assistant" },
    ]);
  };
  return { patch, reads, latest };
});
vi.mock("../../state/account", () => ({ useAccount: () => ({ id: "a" }) }));
afterEach(() => {
  cleanup();
  server.patch.mockReset();
  server.latest.mockReset();
  server.reads.length = 0;
});
const note = { id: "demo", account_id: "a", version: 1, title: "Kitchen", body_md: "" } as Note;
function show() {
  render(
    <IdentityProvider>
      <Editor note={note} close={() => {}} />
    </IdentityProvider>,
  );
  return screen.getByLabelText("Note body") as HTMLTextAreaElement;
}

test("typing during a save queues only the latest text against the returned version", async () => {
  let release!: (value: Response) => void;
  server.patch
    .mockImplementationOnce(
      () =>
        new Promise((resolve) => {
          release = resolve;
        }),
    )
    .mockResolvedValueOnce(Response.json({ ...note, version: 3 }));
  const field = show();
  fireEvent.change(field, { target: { value: "First" } });
  await waitFor(() => expect(server.patch).toHaveBeenCalledTimes(1));
  fireEvent.change(field, { target: { value: "Second" } });
  fireEvent.change(field, { target: { value: "Final" } });
  await act(async () => {
    await new Promise((resolve) => setTimeout(resolve, 500));
  });
  expect(server.patch).toHaveBeenCalledTimes(1);
  release(Response.json({ ...note, version: 2 }));
  await screen.findByText("Saved");
  expect(server.patch.mock.calls.map(([b]) => [b.expected_version, b.body_md])).toEqual([
    [1, "First"],
    [2, "Final"],
  ]);
  expect(server.reads).toEqual([]);
});

test("the keyboard picker uses local results and conflicts preserve unsaved text", async () => {
  server.latest.mockReturnValue(Response.json({ ...note, body_md: "Other text", version: 2 }));
  server.patch.mockResolvedValue(
    Response.json({ error: { code: "stale_version", message: "Changed" } }, { status: 409 }),
  );
  const field = show();
  fireEvent.change(field, { target: { value: "Try [[Chef" } });
  await screen.findByText("Chef's Assistant");
  fireEvent.keyDown(field, { key: "Enter" });
  expect(field.value).toBe("Try [[quest:Chef's Assistant]]");
  await screen.findByText(/Conflict/);
  expect(field.value).toBe("Try [[quest:Chef's Assistant]]");
  expect(server.reads).toEqual(["/api/notes/link-targets", "/api/notes/demo"]);
  expect(server.patch).toHaveBeenCalledTimes(1);
});

const stale = () =>
  Response.json({ error: { message: "Changed", code: "stale_version" } }, { status: 409 });

test("an idle editor follows Ask AI edits without overwriting a dirty draft", async () => {
  const editor = (value: Note) => (
    <IdentityProvider>
      <Editor note={value} close={() => {}} />
    </IdentityProvider>
  );
  const view = render(editor(note));
  const ai = { ...note, version: 2, title: "From AI", body_md: "New instructions" };
  view.rerender(editor(ai));
  const field = screen.getByLabelText("Note body") as HTMLTextAreaElement;
  expect(field.value).toBe(ai.body_md);
  expect(screen.getByDisplayValue(ai.title)).toBeTruthy();
  server.patch.mockResolvedValueOnce(Response.json({ ...ai, body_md: "Edited", version: 4 }));
  fireEvent.change(field, { target: { value: "Edited" } });
  view.rerender(editor({ ...ai, version: 3, pinned: true }));
  expect(field.value).toBe("Edited");
  await screen.findByText("Saved");
  expect(server.patch).toHaveBeenCalledWith({
    expected_version: 2,
    title: ai.title,
    body_md: "Edited",
  });
});

test("a step tick between opening and saving rebases once without losing the draft", async () => {
  server.latest.mockReturnValue(Response.json({ ...note, version: 2, done_count: 1 }));
  server.patch
    .mockResolvedValueOnce(stale())
    .mockResolvedValueOnce(Response.json({ ...note, version: 3, body_md: "Draft" }));
  const field = show();
  fireEvent.change(field, { target: { value: "Draft" } });
  await screen.findByText("Saved");
  expect(field.value).toBe("Draft");
  expect(server.reads).toEqual(["/api/notes/demo"]);
  expect(server.patch.mock.calls.map(([b]) => [b.expected_version, b.body_md])).toEqual([
    [1, "Draft"],
    [2, "Draft"],
  ]);
});

test("consecutive metadata races stop after one retry and allow a manual retry", async () => {
  server.latest
    .mockReturnValueOnce(Response.json({ ...note, version: 2 }))
    .mockReturnValueOnce(Response.json({ ...note, version: 3 }));
  server.patch
    .mockResolvedValueOnce(stale())
    .mockResolvedValueOnce(stale())
    .mockResolvedValueOnce(Response.json({ ...note, version: 4, body_md: "Draft" }));
  const field = show();
  fireEvent.change(field, { target: { value: "Draft" } });
  const retry = await screen.findByText("Retry");
  expect(server.patch).toHaveBeenCalledTimes(2);
  fireEvent.click(retry);
  await screen.findByText("Saved");
  expect(server.patch.mock.calls[2]![0].expected_version).toBe(3);
});

test("a blank title warns when leaving and the unsaved draft survives reopening", async () => {
  const editor = (open: boolean) => (
    <IdentityProvider>
      <ToastProvider>{open && <Editor note={note} close={() => {}} />}</ToastProvider>
    </IdentityProvider>
  );
  const view = render(editor(true));
  fireEvent.change(screen.getByLabelText("Note title"), { target: { value: " " } });
  fireEvent.change(screen.getByLabelText("Note body"), { target: { value: "Keep me" } });
  expect(screen.getByText("Title is required to save")).toBeTruthy();
  view.rerender(editor(false));
  expect(screen.getByText(/Reopen Edit/)).toBeTruthy();
  view.rerender(editor(true));
  expect(screen.getByDisplayValue("Keep me")).toBeTruthy();
  expect(server.patch).not.toHaveBeenCalled();
  server.patch.mockResolvedValueOnce(Response.json({ ...note, version: 2, body_md: "Keep me" }));
  fireEvent.change(screen.getByLabelText("Note title"), { target: { value: note.title } });
  await screen.findByText("Saved");
});

test("a lost save reply followed by matching server text is already saved", async () => {
  server.patch.mockRejectedValueOnce(new Error("Lost reply")).mockResolvedValueOnce(stale());
  server.latest.mockReturnValueOnce(
    Response.json({ ...note, title: "New", body_md: "Draft", version: 2 }),
  );
  const field = show();
  fireEvent.change(screen.getByLabelText("Note title"), { target: { value: "New" } });
  fireEvent.change(field, { target: { value: "Draft" } });
  fireEvent.click(await screen.findByText("Retry"));
  await screen.findByText("Saved");
  expect(server.patch).toHaveBeenCalledTimes(2);
  expect(server.reads).toEqual(["/api/notes/demo"]);
  expect(field.value).toBe("Draft");
});

test("typing after a lost save reply rebases the newer draft onto our earlier save", async () => {
  const committed = { ...note, version: 2, body_md: "Draft" };
  server.patch
    .mockRejectedValueOnce(new Error("Lost reply"))
    .mockResolvedValueOnce(stale())
    .mockResolvedValueOnce(Response.json({ ...committed, version: 3, body_md: "Draft and more" }));
  server.latest.mockReturnValueOnce(Response.json(committed));
  const field = show();
  fireEvent.change(field, { target: { value: "Draft" } });
  await screen.findByText("Retry");
  fireEvent.change(field, { target: { value: "Draft and more" } });
  await screen.findByText("Saved");
  expect(field.value).toBe("Draft and more");
  expect(server.patch.mock.calls.map(([b]) => [b.expected_version, b.body_md])).toEqual([
    [1, "Draft"],
    [1, "Draft and more"],
    [2, "Draft and more"],
  ]);
  expect(server.reads).toEqual(["/api/notes/demo"]);
});

test("a late network failure still flushes newer typing after its debounce has fired", async () => {
  let drop!: (reason: Error) => void;
  server.patch
    .mockImplementationOnce(
      () =>
        new Promise((_, reject) => {
          drop = reject;
        }),
    )
    .mockResolvedValueOnce(stale())
    .mockResolvedValueOnce(Response.json({ ...note, version: 3, body_md: "New draft" }));
  server.latest.mockReturnValueOnce(Response.json({ ...note, version: 2, body_md: "Draft" }));
  const field = show();
  fireEvent.change(field, { target: { value: "Draft" } });
  await waitFor(() => expect(server.patch).toHaveBeenCalledTimes(1));
  fireEvent.change(field, { target: { value: "New draft" } });
  await act(async () => {
    await new Promise((resolve) => setTimeout(resolve, 500));
  });
  drop(new Error("Lost reply"));
  await screen.findByText("Saved");
  expect(server.patch.mock.calls[2]![0]).toMatchObject({
    expected_version: 2,
    body_md: "New draft",
  });
});
