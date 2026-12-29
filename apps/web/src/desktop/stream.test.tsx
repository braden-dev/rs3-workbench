// @vitest-environment jsdom
import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { App } from "../App";
import { readEvents, streamAnswer } from "../features/chat/stream";
import { AccountProvider } from "../state/account";
import { IdentityProvider } from "../state/identity";
import { SessionProvider } from "../state/session";
import { ToastProvider } from "../state/toasts";
import { desktop, desktopFetch } from "./bridge";

interface StreamArgs {
  expectedTarget: string;
  streamId: string;
  method: string;
  pathAndQuery: string;
  headers: Record<string, string>;
  body: string | null;
  onChunk: { id: number };
}

/** One `desktop_api_stream` that is under way, played by the test. */
interface Call {
  args: StreamArgs;
  /** In the order given here, unless told another place in it. */
  send: (chunk: object, index?: number) => void;
  succeed: () => void;
  fail: (code: string) => void;
}

// Everything that decides whether this is the desktop app does so when it is imported.
const app = vi.hoisted(() => {
  const app = {
    target: "local",
    calls: [] as Call[],
    cancelled: [] as string[],
    commands: [] as string[],
    answers: {} as Record<string, unknown>,
  };
  const callbacks = new Map<number, (message: object) => void>();
  const commands: Record<string, (args: never) => unknown> = {
    get_desktop_state: () => ({
      ...{ target: app.target, target_label: app.target, mode: "local", remote_url: null },
      ...{ llm_base_url: "", always_on_top: false, can_stay_on_top: true, data_dir: "/data" },
      ...{ local_status: "running", local_error: null },
    }),
    cancel_desktop_api_stream: ({ streamId }: { streamId: string }) => app.cancelled.push(streamId),
    desktop_api_request: ({ method, pathAndQuery }: StreamArgs) => {
      const answer = app.answers[`${method} ${pathAndQuery.split("?")[0]}`];
      const body = answer ?? { error: { code: "not_found", message: "No such thing" } };
      return {
        status: answer ? 200 : 404,
        content_type: "application/json",
        body: JSON.stringify(body),
      };
    },
    desktop_api_stream: (args: StreamArgs) =>
      new Promise<void>((resolve, reject) => {
        let next = 0;
        app.calls.push({
          args,
          send: (message, index = next) => {
            next = Math.max(next, index + 1);
            callbacks.get(args.onChunk.id)!({ index, message });
          },
          succeed: resolve,
          fail: (code) => reject({ code, message: `It failed: ${code}` }),
        });
      }),
  };
  Object.assign(globalThis, {
    isTauri: true,
    __TAURI_INTERNALS__: {
      invoke: async (command: string, args: never) => {
        app.commands.push(command);
        return commands[command]!(args);
      },
      transformCallback: (callback: (message: object) => void) => {
        callbacks.set(callbacks.size + 1, callback);
        return callbacks.size;
      },
      unregisterCallback: () => undefined,
    },
    fetch: () => Promise.reject(new Error("the page went to the network by itself")),
    Request: class extends Request {
      constructor(input: string | URL | Request, init?: RequestInit) {
        super(typeof input === "string" ? new URL(input, "tauri://localhost") : input, init);
      }
    },
  });
  return app;
});

const HEAD = { kind: "head", status: 200, content_type: "text/event-stream" };
const data = (text: string) => ({ kind: "data", text });
const delta = (text: string) =>
  data(`event: text_delta\ndata: ${JSON.stringify({ type: "text_delta", text })}\n\n`);
const tick = () => new Promise((resolve) => setTimeout(resolve));

async function start(signal?: AbortSignal) {
  const request = new Request("/api/chat/stream?account_id=a", {
    method: "POST",
    headers: { Accept: "text/event-stream", "Content-Type": "application/json" },
    body: '{"message":"Hello"}',
    signal,
  });
  const before = app.calls.length;
  const response = desktopFetch(request);
  response.catch(() => undefined); // looked at later
  await vi.waitFor(() => expect(app.calls.length).toBe(before + 1));
  return { response, call: app.calls.at(-1)! };
}

beforeEach(async () => {
  localStorage.clear();
  Object.assign(app, { target: "local", calls: [], cancelled: [], commands: [], answers: {} });
  await desktop.refresh();
  app.commands = [];
});
afterEach(cleanup);

test("a stream goes where the page is connected to, with the token for that alone", async () => {
  localStorage.setItem("rs3wb.token:https://a.example", "token-a");
  localStorage.setItem("rs3wb.token:https://b.example", "token-b");
  app.target = "https://a.example";
  await desktop.refresh();
  const { call } = await start();
  expect(call.args).toMatchObject({
    expectedTarget: "https://a.example",
    method: "POST",
    pathAndQuery: "/api/chat/stream?account_id=a",
    body: '{"message":"Hello"}',
  });
  expect(call.args.headers).toMatchObject({
    accept: "text/event-stream",
    authorization: "Bearer token-a",
  });
  expect(app.commands).not.toContain("desktop_api_request");
});

test("what comes in can be read before it is over, in the order it was sent", async () => {
  const { response, call } = await start();
  call.send(HEAD);
  const { status, headers, body } = await response;
  expect([status, headers.get("content-type")]).toEqual([200, "text/event-stream"]);
  const events = readEvents(body!);
  call.send(delta("one"));
  expect((await events.next()).value).toMatchObject({ text: "one" });
  call.send(delta("three"), 3); // larger ones take another way, which can be the slower one
  call.succeed(); // nor does the end of the command mean that everything is here
  await tick();
  call.send(delta("two"), 2);
  call.send({ kind: "end" }, 4);
  expect((await events.next()).value).toMatchObject({ text: "two" });
  expect((await events.next()).value).toMatchObject({ text: "three" });
  expect((await events.next()).done).toBe(true);
  expect(app.cancelled).toEqual([]);
});

test("a refusal is an answer like any other", async () => {
  const { response, call } = await start();
  call.send({ kind: "head", status: 404, content_type: "application/json" });
  call.send(data('{"detail":"Not Found"}'));
  call.send({ kind: "end" });
  expect((await response).status).toBe(404);
  expect(await (await response).json()).toEqual({ detail: "Not Found" });
});

test("aborting has the app end that very stream, before or after it has begun", async () => {
  const first = new AbortController();
  const waiting = await start(first.signal);
  first.abort();
  await expect(waiting.response).rejects.toHaveProperty("name", "AbortError");
  expect(app.cancelled).toEqual([waiting.call.args.streamId]);

  const second = new AbortController();
  const { response, call } = await start(second.signal);
  call.send(HEAD);
  const reader = (await response).body!.getReader();
  second.abort();
  await expect(reader.read()).rejects.toHaveProperty("name", "AbortError");
  expect(app.cancelled).toEqual([waiting.call.args.streamId, call.args.streamId]);
  expect(call.args.streamId).not.toBe(waiting.call.args.streamId);
  call.send(delta("too late"));
  call.fail("cancelled");
  await tick();
});

test("whoever stops reading halfway ends the stream too", async () => {
  const { response, call } = await start();
  call.send(HEAD);
  await (await response).body!.cancel();
  expect(app.cancelled).toEqual([call.args.streamId]);
  call.send(delta("too late"));
});

test("an aborted request is never sent", async () => {
  const request = new Request("/api/chat/stream", {
    headers: { Accept: "text/event-stream" },
    signal: AbortSignal.abort(),
  });
  await expect(desktopFetch(request)).rejects.toHaveProperty("name", "AbortError");
  expect(app.calls).toEqual([]);
});

test.each([
  ["offline", false],
  ["redirected", false],
  ["timeout", false],
  ["target_changed", true],
  ["local_failed", true],
])("failing with %s is passed on, and has the page catch up: %s", async (code, isOutdated) => {
  const { response, call } = await start();
  call.fail(code);
  await expect(response).rejects.toMatchObject({ code, message: `It failed: ${code}` });
  expect(app.commands.includes("get_desktop_state")).toBe(isOutdated);
});

test("failing halfway is met with while reading", async () => {
  const answer = streamAnswer("a", { message: "Hello" }, new AbortController().signal);
  const first = answer.next();
  await vi.waitFor(() => expect(app.calls).toHaveLength(1));
  const [call] = app.calls;
  call!.send(HEAD);
  call!.send(delta("one"));
  expect((await first).value).toMatchObject({ text: "one" });
  call!.fail("too_large");
  await expect(answer.next()).rejects.toMatchObject({ code: "cut_off" });
});

test("switching to another server calls off the answer from the last one", async () => {
  app.answers = {
    "GET /api/session": { principal_id: "me", is_admin: true },
    "GET /api/accounts": [{ id: "a", rsn: "Lima", account_mode: "main", is_members: true }],
    ...Object.fromEntries(
      ["groups", "pulse", "runs", "quests", "chat/threads"].map((name) => [`GET /api/${name}`, []]),
    ),
  };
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
  const field = await screen.findByRole<HTMLTextAreaElement>("textbox", { name: "Question" });
  fireEvent.change(field, { target: { value: "Where is Horvik?" } });
  await waitFor(() =>
    expect(screen.getByRole("button", { name: "Ask" })).toHaveProperty("disabled", false),
  );
  fireEvent.keyDown(field, { key: "Enter" });
  await waitFor(() => expect(app.calls).toHaveLength(1));
  const [call] = app.calls;
  await act(async () => {
    call!.send(HEAD);
    call!.send(delta("In Varrock"));
    await tick();
  });
  await screen.findByText("In Varrock");
  app.target = "https://b.example";
  await act(() => desktop.refresh());
  expect(app.cancelled).toEqual([call!.args.streamId]);
  await screen.findByRole("textbox", { name: "Question" });
  expect(document.body.textContent).not.toContain("In Varrock");
  expect(app.calls).toHaveLength(1); // and it isn't asked for again
});
