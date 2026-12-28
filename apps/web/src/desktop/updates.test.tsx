// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { App } from "../App";
import { AccountProvider } from "../state/account";
import { IdentityProvider } from "../state/identity";
import { SessionProvider } from "../state/session";
import { ToastProvider } from "../state/toasts";
import { desktop, type UpdateInfo } from "./bridge";
import { isServerAhead, OWN_BUILD, readBuild } from "./updating";

// Everything that decides whether this is the desktop app does so when it is imported.
const app = vi.hoisted(() => {
  const app = {
    mode: "remote" as "remote" | "local",
    health: {} as unknown,
    update: {} as object,
    answers: {} as Record<string, unknown>, // by path; anything else is a 404
    calls: [] as [string, object][], // of everything but the API
    installing: Promise.resolve() as Promise<unknown>,
  };
  const invoke = async (
    command: string,
    args: { pathAndQuery: string; mode: "remote" | "local" },
  ): Promise<unknown> => {
    if (command === "set_connection_mode") {
      app.calls.push([command, args]);
      app.mode = args.mode;
      return invoke("get_desktop_state", args);
    }
    if (command === "get_desktop_state") {
      const target = app.mode === "remote" ? "http://192.168.1.20:8000" : "local";
      return {
        mode: app.mode,
        target,
        target_label: "192.168.1.20:8000",
        remote_url: "http://192.168.1.20:8000",
        llm_base_url: "",
        always_on_top: false,
        can_stay_on_top: true,
        local_status: app.mode === "local" ? "running" : "stopped",
        local_error: null,
        data_dir: "/data",
      };
    }
    if (command === "desktop_api_request") {
      const { pathname } = new URL(args.pathAndQuery, "http://x");
      const isHealth = pathname === "/api/health";
      const answer = isHealth ? app.health : app.answers[pathname];
      return {
        status: isHealth || answer ? 200 : 404,
        content_type: "application/json",
        body: JSON.stringify(
          isHealth || answer ? answer : { error: { code: "not_found", message: "Nothing" } },
        ),
      };
    }
    app.calls.push([command, args]);
    if (command === "check_for_update") return app.update;
    if (command === "install_update_and_restart") return app.installing;
    return null;
  };
  Object.assign(globalThis, {
    isTauri: true,
    __TAURI_INTERNALS__: { invoke },
    Request: class extends Request {
      constructor(input: string | URL | Request, init?: RequestInit) {
        super(typeof input === "string" ? new URL(input, "tauri://localhost") : input, init);
      }
    },
  });
  return app;
});

const NEWER = { version: "99.0.0", web_build: "ffffffffffff" };
const READY: UpdateInfo = {
  available: true,
  current_version: "0.1.0",
  latest_version: "99.0.0",
  notes: null,
  configured: true,
  supported: true,
  reason: null,
};

beforeEach(() => {
  localStorage.clear();
  sessionStorage.clear();
  app.mode = "remote";
  app.health = { status: "ok", ...OWN_BUILD };
  app.update = READY;
  app.calls = [];
  app.installing = Promise.resolve();
  app.answers = {
    "/api/session": { principal_id: "me", is_admin: false },
    "/api/accounts": [{ id: "a", rsn: "Lima", account_mode: "main", is_members: true }],
    "/api/groups": [],
    "/api/runs": [],
    "/api/quests": [],
    "/api/pulse": [
      {
        id: "voice",
        title: "Voice of Seren",
        state: "live",
        value: "Hefin",
        detail: "",
        changes_at: null,
        url: "https://runescape.wiki/w/Voice_of_Seren",
      },
    ],
  };
});
afterEach(cleanup);

async function show() {
  await desktop.refresh(); // as main.tsx does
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
  await screen.findByText("Voice of Seren");
}

const called = (command: string) => app.calls.filter(([name]) => name === command);
const pill = () => screen.queryByRole("button", { name: /^Update v/ });
const openSettings = async () => {
  fireEvent.click(screen.getByRole("button", { name: "Settings" }));
  return within(await screen.findByRole("group", { name: "App version" }));
};
/** Long enough for everything that would have followed. */
const settle = () => new Promise((resolve) => setTimeout(resolve, 60));

test("an update that is ready when the server is newer takes one click", async () => {
  app.health = { status: "ok", ...NEWER };
  app.installing = new Promise(() => {}); // the app restarts instead of answering
  await show();
  await waitFor(() => expect(pill()?.textContent).toBe("Update v99.0.0"));
  const settings = await openSettings();
  fireEvent.click(pill()!);
  await waitFor(() => expect(called("install_update_and_restart")).toEqual([
    ["install_update_and_restart", {}],
  ]));
  // Both buttons show that it's under way, so that neither starts it again.
  const installing = settings.getByRole<HTMLButtonElement>("button", { name: "Installing…" });
  expect(installing.disabled).toBe(true);
  expect(screen.getByRole<HTMLButtonElement>("button", { name: "Updating…" }).disabled).toBe(true);
});

test("a failed update says why and can be tried again", async () => {
  app.health = { status: "ok", ...NEWER };
  app.installing = Promise.reject({ code: "update_failed", message: "The signature is wrong" });
  app.installing.catch(() => undefined);
  await show();
  await waitFor(() => expect(pill()).not.toBeNull());
  fireEvent.click(pill()!);
  await screen.findByText("The signature is wrong");
  expect(pill()!.hasAttribute("disabled")).toBe(false);
});

test.each<[string, Partial<UpdateInfo>, string]>([
  ["there is no release yet", { available: false, latest_version: null }, "This is the newest version."],
  [
    "the build has no key",
    { available: false, latest_version: null, configured: false, reason: "Not configured" },
    "Not configured.",
  ],
  [
    "it can't replace itself",
    { supported: false, reason: "Installed via RPM" },
    "Version 99.0.0 is out. Installed via RPM.",
  ],
])("when %s, only the settings say that the server moved on", async (_, info, text) => {
  app.health = { status: "ok", ...NEWER };
  app.update = { ...READY, ...info };
  await show();
  const settings = await openSettings();
  await settings.findByText("Server updated");
  await settings.findByText(text);
  expect(pill()).toBeNull();
  expect(settings.queryByRole("button", { name: /Install/ })).toBeNull();

  fireEvent.click(settings.getByRole("button", { name: "Open web app" }));
  expect(called("open_web_app")).toEqual([["open_web_app", {}]]); // without saying where
  fireEvent.click(settings.getByRole("button", { name: "Check for update" }));
  await waitFor(() => expect(called("check_for_update")).toHaveLength(2));
});

test.each<[string, () => void]>([
  ["the server has the same build", () => {}],
  ["the server is older", () => (app.health = { status: "ok", version: "0.0.1", web_build: "a" })],
  ["the server doesn't say", () => (app.health = { status: "ok", version: OWN_BUILD.version })],
  ["the workbench runs here", () => {
    app.mode = "local";
    app.health = { status: "ok", ...NEWER };
  }],
])("nothing is looked for when %s", async (_, given) => {
  given();
  await show();
  const settings = await openSettings();
  await settle();
  expect(called("check_for_update")).toEqual([]);
  expect(settings.queryByText("Server updated")).toBeNull();
  expect(pill()).toBeNull();
  // But it still can be, by hand.
  fireEvent.click(settings.getByRole("button", { name: "Check for update" }));
  await settings.findByRole("button", { name: "Install 99.0.0 & restart" });
});

test.each<[string, unknown]>([
  ["nothing", {}],
  ["null", null],
  ["a list", []],
  ["text", "ok"],
  ["no version", { status: "ok", web_build: "ffffffffffff" }],
  ["null for both", { status: "ok", version: null, web_build: null }],
  ["a number", { status: "ok", version: 99, web_build: 7 }],
  ["an object", { status: "ok", version: { split: "x" }, web_build: [] }],
  ["words", { status: "ok", version: "the newest one", web_build: "ffffffffffff" }],
])("a server whose health says %s can still be left", async (_, health) => {
  app.health = health;
  await show();
  const settings = await openSettings();
  await settle();
  expect(settings.queryByText("Server updated")).toBeNull();
  expect(called("check_for_update")).toEqual([]);
  expect(pill()).toBeNull();
  settings.getByText(`Desktop app ${OWN_BUILD.version}`);

  fireEvent.click(screen.getByRole("radio", { name: "Run locally (standalone)" }));
  fireEvent.click(screen.getByRole("button", { name: "Run locally" }));
  await waitFor(() => expect(called("set_connection_mode")).toHaveLength(1));
  expect(called("set_connection_mode")[0]![1]).toMatchObject({ mode: "local" });
  await screen.findByRole("button", { name: "Local" });
});

test("a build that only half makes sense is used as far as it does", () => {
  expect(readBuild({ version: "0.2.0", web_build: 5 })).toEqual({ version: "0.2.0" });
  expect(readBuild({ version: "1.2.3-rc.1", web_build: "ab" })).toEqual({
    version: "1.2.3-rc.1",
    web_build: "ab",
  });
  for (const version of ["", "1", "1.2", "1.2.3 ", "v1.2.3", `1.2.3-${"x".repeat(99)}`]) {
    expect(readBuild({ version })).toBeNull();
  }
});

test("which builds count as newer", () => {
  const own = { version: "0.9.0", web_build: "aaaaaaaaaaaa" };
  const ahead = (version: string, web_build?: string) => isServerAhead({ version, web_build }, own);
  expect(ahead("0.10.0", "bbbbbbbbbbbb")).toBe(true);
  expect(ahead("0.10.0")).toBe(true);
  expect(ahead("0.8.9", "bbbbbbbbbbbb")).toBe(false);
  expect(ahead("0.9.0", "bbbbbbbbbbbb")).toBe(true);
  expect(ahead("0.9.0", "aaaaaaaaaaaa")).toBe(false);
  expect(ahead("0.9.0", "dev")).toBe(false);
  expect(isServerAhead({ ...own, web_build: "bbbbbbbbbbbb" }, { ...own, web_build: "dev" })).toBe(false);
});

test("the live wiki opens in the app's own window, not in a browser", async () => {
  app.answers["/api/wiki/page"] = {
    title: "Voice of Seren",
    page: "Voice of Seren",
    revid: 1,
    url: "https://runescape.wiki/w/Voice_of_Seren",
    sections: [],
    html: '<a href="https://runescape.wiki/w/Voice_of_Seren?action=history" target="_blank">History</a>',
    fetched_at: new Date().toISOString(),
    from_cache: true,
  };
  await show();
  fireEvent.click(screen.getByRole("link", { name: "Voice of Seren" }));
  fireEvent.click(await screen.findByRole("link", { name: "History" }));
  fireEvent.click(screen.getByRole("link", { name: "Live wiki" }));
  expect(app.calls).toEqual([
    ["open_wiki_window", { url: "https://runescape.wiki/w/Voice_of_Seren?action=history" }],
    ["open_wiki_window", { url: "https://runescape.wiki/w/Voice_of_Seren" }],
  ]);
});
