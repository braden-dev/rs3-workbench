// @vitest-environment jsdom
import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { App } from "../App";
import { AccountProvider } from "../state/account";
import { IdentityProvider } from "../state/identity";
import { SessionProvider } from "../state/session";
import { ToastProvider } from "../state/toasts";
import { desktop, type UpdateInfo, type UpdateProgress } from "./bridge";
import { Updates } from "./Updates";
import { isServerAhead, OWN_BUILD, percentOf, readBuild } from "./updating";

// Everything that decides whether this is the desktop app does so when it is imported.
const app = vi.hoisted(() => {
  const app = {
    mode: "remote" as "remote" | "local",
    health: {} as unknown,
    /** What it has to wait for before it says so. */
    heldHealth: undefined as Promise<void> | undefined,
    update: {} as object | Promise<never>,
    answers: {} as Record<string, unknown>, // by path; anything else is a 404
    calls: [] as [string, object][], // of everything but the API
    /** An update that is under way, played by the test. */
    installing: null as null | {
      tell: (progress: object) => void;
      succeed: () => void;
      fail: (message: string) => void;
    },
  };
  const callbacks: ((message: object) => void)[] = [];
  const startInstalling = (id: number) =>
    new Promise<void>((resolve, reject) => {
      let index = 0;
      app.installing = {
        tell: (message) => callbacks[id]!({ index: index++, message }),
        succeed: resolve,
        fail: (message) => reject({ code: "update_failed", message }),
      };
    });
  const invoke = async (
    command: string,
    args: { pathAndQuery: string; mode: "remote" | "local"; onProgress: { id: number } },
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
      if (isHealth) await app.heldHealth;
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
    if (command === "install_update_and_restart") return startInstalling(args.onProgress.id);
    return null;
  };
  Object.assign(globalThis, {
    isTauri: true,
    __TAURI_INTERNALS__: {
      invoke,
      transformCallback: (callback: (message: object) => void) => callbacks.push(callback) - 1,
      unregisterCallback: () => undefined,
    },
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
const NEWEST: UpdateInfo = { ...READY, available: false, latest_version: null };
const RPM: UpdateInfo = {
  ...READY,
  supported: false,
  reason: "Installed via RPM; update with dnf",
};
/** What Rust says without internet. */
const offline = () => {
  const failure = Promise.reject({ code: "update_failed", message: "Can't check for updates" });
  failure.catch(() => undefined);
  return failure as Promise<never>;
};

beforeEach(() => {
  localStorage.clear();
  sessionStorage.clear();
  app.mode = "remote";
  app.health = { status: "ok", ...OWN_BUILD };
  app.heldHealth = undefined;
  app.update = READY;
  app.calls = [];
  app.installing = null;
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
afterEach(async () => {
  // It outlasts everything on screen, as it does in the app.
  await act(async () => app.installing?.fail("The test is over"));
  cleanup();
  vi.useRealTimers();
  vi.restoreAllMocks();
});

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
const notice = () => screen.queryByRole("button", { name: /^Version v.* is out$/ });
const openSettings = async () => {
  fireEvent.click(screen.getByRole("button", { name: "Settings" }));
  return within(await screen.findByRole("group", { name: "App version" }));
};
/** Long enough for everything that would have followed. */
const settle = () => act(() => new Promise((resolve) => setTimeout(resolve, 60)));

test.each(["local", "remote"] as const)("a new release takes one click (%s)", async (mode) => {
  app.mode = mode;
  await show();
  await waitFor(() => expect(pill()?.textContent).toBe("Update v99.0.0"));
  expect(pill()!.querySelector(".icon-download")).not.toBeNull();
  expect(called("check_for_update")).toHaveLength(1); // though nobody asked for it
  const settings = await openSettings();
  fireEvent.click(pill()!);
  await waitFor(() => expect(app.installing).not.toBeNull());
  fireEvent.click(updating("Checking…"));
  expect(called("install_update_and_restart")).toHaveLength(1);
  // Which version that is to be is not for the page to say.
  expect(Object.keys(called("install_update_and_restart")[0]![1])).toEqual(["onProgress"]);
  // Both buttons show that it's under way, so that neither starts it again.
  const installing = settings.getByRole<HTMLButtonElement>("button", { name: "Updating…" });
  expect(installing.disabled).toBe(true);
  expect(updating("Checking…").disabled).toBe(true);
});

/** What the button in the top bar has become. */
const updating = (name: string) => screen.getByRole<HTMLButtonElement>("button", { name });
const tell = (progress: UpdateProgress) => act(() => app.installing!.tell(progress));
const downloading = (downloaded: number, total: number | null = 116_400_000) =>
  tell({ stage: "downloading", downloaded, total });
async function startUpdating() {
  await show();
  await waitFor(() => expect(pill()).not.toBeNull());
  const settings = await openSettings();
  fireEvent.click(pill()!);
  await waitFor(() => expect(app.installing).not.toBeNull());
  return settings;
}

test("an update shows how far it has got, in the top bar and in the settings alike", async () => {
  const settings = await startUpdating();
  const bar = () => settings.getByRole("progressbar", { name: "Update" });
  const fills = () =>
    [...document.querySelectorAll<HTMLElement>(".fill")].map((element) =>
      element.style.getPropertyValue("--progress"),
    );
  settings.getByText("Checking for the newest version…");
  expect(bar().hasAttribute("aria-valuenow")).toBe(false);
  expect(fills()).toEqual(["", ""]);

  downloading(48_200_000);
  updating("Downloading 41%");
  settings.getByText("Downloading update — 48.2 / 116.4 MB (41%)");
  expect(bar().getAttribute("aria-valuenow")).toBe("41");
  expect([bar().getAttribute("aria-valuemin"), bar().getAttribute("aria-valuemax")]).toEqual(["0", "100"]);
  expect(fills()).toEqual(["0.41", "0.41"]);
  downloading(116_400_000);
  updating("Downloading 100%");
  settings.getByText("Downloading update — 116.4 / 116.4 MB (100%)");

  tell({ stage: "installing" });
  updating("Installing…");
  settings.getByText("Verifying & installing…");
  expect(bar().hasAttribute("aria-valuenow")).toBe(false);
  expect(fills()).toEqual(["", ""]);
  tell({ stage: "restarting" });
  updating("Restarting…");
  settings.getByText("Restarting…");
});

test("a download of unknown size says how much there is of it", async () => {
  const settings = await startUpdating();
  downloading(48_200_000, null);
  updating("Downloading…");
  settings.getByText("Downloading update — 48.2 MB downloaded");
  expect(settings.getByRole("progressbar").hasAttribute("aria-valuenow")).toBe(false);
});

test("an update goes on being shown after a switch to another workbench", async () => {
  await startUpdating();
  downloading(58_200_000);
  await act(() => desktop.connect("local"));
  await waitFor(() => expect(screen.getByRole("button", { name: "Local" })).toBeTruthy());
  expect(updating("Downloading 50%").disabled).toBe(true);
});

test("a failed update says why and can be tried again", async () => {
  app.health = { status: "ok", ...NEWER };
  const settings = await startUpdating();
  downloading(48_200_000);
  const { fail, tell: tellLate } = app.installing!;
  await act(async () => fail("The signature is wrong"));
  await screen.findByText("The signature is wrong");
  expect(pill()!.hasAttribute("disabled")).toBe(false);
  act(() => tellLate({ stage: "installing" })); // which was on its way when it failed
  expect(settings.queryByRole("progressbar")).toBeNull();

  fireEvent.click(settings.getByRole("button", { name: "Install 99.0.0 & restart" }));
  await waitFor(() => expect(called("install_update_and_restart")).toHaveLength(2));
  updating("Checking…"); // from the start, and not from where the other one ended
});

test("why an update failed is said once, to whoever is there after a switch", async () => {
  await startUpdating();
  await act(() => desktop.connect("local"));
  await screen.findByRole("button", { name: "Local" });
  await act(async () => app.installing!.fail("Signature verification failed"));
  const said = () => screen.queryAllByText("Signature verification failed");
  expect(said()).toHaveLength(1);
  expect(pill()!.hasAttribute("disabled")).toBe(false);

  await openSettings(); // which has another button for updates
  expect(said()).toHaveLength(1);
  fireEvent.click(said()[0]!);
  expect(said()).toEqual([]);
  await act(() => desktop.connect("remote"));
  await screen.findByRole("button", { name: /^Server/ });
  await act(() => desktop.connect("local"));
  await screen.findByRole("button", { name: "Local" });
  await settle();
  expect(said()).toEqual([]);
});

test("an update that fails in the middle of a switch says so after it", async () => {
  await startUpdating();
  await act(async () => {
    const isConnected = desktop.connect("local");
    app.installing!.fail("Signature verification failed");
    await isConnected;
  });
  await screen.findByRole("button", { name: "Local" });
  expect(screen.getAllByText("Signature verification failed")).toHaveLength(1);
});

test("an update that fails while nothing is on screen is told by what comes next", async () => {
  await startUpdating();
  cleanup();
  await act(async () => app.installing!.fail("Signature verification failed"));
  await show();
  expect(screen.getAllByText("Signature verification failed")).toHaveLength(1);
});

test("how much of a download there is, in percent", () => {
  const percent = (downloaded: number, total: number | null) =>
    percentOf({ stage: "downloading", downloaded, total });
  expect(percent(0, 200)).toBe(0);
  expect(percent(199, 200)).toBe(99); // it isn't all there until it is
  expect(percent(200, 200)).toBe(100);
  expect(percent(300, 200)).toBe(100);
  expect(percent(300, null)).toBeNull();
  expect(percent(300, 0)).toBeNull();
  expect(percentOf({ stage: "installing" })).toBeNull();
});

test.each<[string, UpdateInfo, string]>([
  ["there is no release yet", NEWEST, "This is the newest version."],
  [
    "the build has no key",
    { ...NEWEST, configured: false, reason: "Not configured" },
    "Not configured.",
  ],
])("when %s, only the settings say that the server moved on", async (_, info, text) => {
  app.health = { status: "ok", ...NEWER };
  app.update = info;
  await show();
  const settings = await openSettings();
  await settings.findByText("Server updated");
  await settings.findByText(text);
  expect(pill() ?? notice()).toBeNull();
  expect(settings.queryByRole("button", { name: /Install/ })).toBeNull();

  fireEvent.click(settings.getByRole("button", { name: "Open web app" }));
  expect(called("open_web_app")).toEqual([["open_web_app", {}]]); // without saying where
  const before = called("check_for_update").length;
  fireEvent.click(settings.getByRole("button", { name: "Check for update" }));
  await waitFor(() => expect(called("check_for_update")).toHaveLength(before + 1));
});

test.each(["local", "remote"] as const)("an RPM is led to the settings (%s)", async (mode) => {
  app.mode = mode;
  app.update = RPM;
  await show();
  await waitFor(() => expect(notice()?.textContent).toBe("v99.0.0"));
  expect(notice()!.querySelector(".icon-download")).not.toBeNull();
  expect(pill()).toBeNull();
  fireEvent.click(notice()!);
  await screen.findByRole("heading", { name: "Desktop & Connection" });
  const settings = within(screen.getByRole("group", { name: "App version" }));
  settings.getByText("Version 99.0.0 is out. Installed via RPM; update with dnf.");
  expect(settings.queryByRole("button", { name: /Install/ })).toBeNull();
  expect(called("install_update_and_restart")).toEqual([]);
});

test.each(["local", "remote"] as const)("without internet nobody is bothered (%s)", async (mode) => {
  app.mode = mode;
  app.update = offline();
  await show();
  await waitFor(() => expect(called("check_for_update")).toHaveLength(1));
  await settle();
  expect(screen.queryByText("Can't check for updates")).toBeNull();
  expect(pill() ?? notice()).toBeNull();
  // Whoever looks there is told, also that it works again.
  const settings = await openSettings();
  await settings.findByText("Can't check for updates");
  app.update = READY;
  fireEvent.click(settings.getByRole("button", { name: "Check for update" }));
  await waitFor(() => expect(pill()).not.toBeNull());
  expect(settings.queryByText("Can't check for updates")).toBeNull();
});

test("where the top bar is too narrow for the version, the button still has it as its name", async () => {
  // `.version` is what the stylesheet hides there. The rest has to do without it.
  const rest = (button: HTMLElement) => {
    const copy = button.cloneNode(true) as HTMLElement;
    copy.querySelector(".version")!.remove();
    return copy;
  };
  await show();
  await waitFor(() => expect(pill()).not.toBeNull());
  expect(rest(pill()!).textContent).toBe("Update");
  cleanup();
  app.update = RPM;
  await show();
  await waitFor(() => expect(notice()).not.toBeNull());
  expect(rest(notice()!).textContent).toBe("");
  expect(rest(notice()!).querySelector(".icon-download")).not.toBeNull();
  cleanup();
  app.update = READY;
  await startUpdating();
  downloading(48_200_000);
  expect(rest(updating("Downloading 41%")).textContent).toBe("41%");
});

/** Only what looks for updates, since hours of everything else take a while. */
async function showUpdates() {
  vi.useFakeTimers({ shouldAdvanceTime: true });
  await desktop.refresh();
  render(
    <IdentityProvider>
      <ToastProvider>
        <Updates />
      </ToastProvider>
    </IdentityProvider>,
  );
  await waitFor(() => expect(called("check_for_update")).toHaveLength(1));
}
const MINUTE = 60_000;
const pass = (ms: number) => act(() => vi.advanceTimersByTimeAsync(ms));

test("it looks again every 30 minutes, keeps what it knows on failure, and re-checks on focus only when stale", async () => {
  app.mode = "local";
  await showUpdates();
  const visibility = vi.spyOn(document, "visibilityState", "get").mockReturnValue("hidden");
  window.dispatchEvent(new Event("visibilitychange"));
  // Focusing within the 15-minute stale window does not spam GitHub.
  await pass(10 * MINUTE);
  visibility.mockReturnValue("visible");
  act(() => void window.dispatchEvent(new Event("visibilitychange")));
  await pass(MINUTE);
  expect(called("check_for_update")).toHaveLength(1);
  // Once stale (>15 min), returning to the window triggers a fresh check.
  visibility.mockReturnValue("hidden");
  window.dispatchEvent(new Event("visibilitychange"));
  await pass(5 * MINUTE);
  visibility.mockReturnValue("visible");
  act(() => void window.dispatchEvent(new Event("visibilitychange")));
  await waitFor(() => expect(called("check_for_update")).toHaveLength(2));
  // Even while hidden behind the game, the 30-minute timer checks and preserves known updates on error.
  visibility.mockReturnValue("hidden");
  window.dispatchEvent(new Event("visibilitychange"));
  await pass(29 * MINUTE);
  expect(called("check_for_update")).toHaveLength(2);
  app.update = offline();
  await pass(2 * MINUTE);
  expect(called("check_for_update")).toHaveLength(3);
  screen.getByRole("button", { name: "Install 99.0.0 & restart" });
});

test.each<[string, () => typeof app.update]>([
  ["an answer", () => NEWEST],
  ["a failure", offline],
])("a server that was newer all along has it look every five minutes after %s", async (_, given) => {
  let answer = () => {};
  app.heldHealth = new Promise((resolve) => (answer = resolve));
  app.health = { status: "ok", ...NEWER };
  app.update = given();
  await showUpdates();
  await screen.findByRole("button", { name: "Check for update" }); // so that one is over
  answer();
  await screen.findByText("Server updated");
  expect(called("check_for_update")).toHaveLength(1); // that alone is no reason to
  await pass(4 * MINUTE);
  expect(called("check_for_update")).toHaveLength(1);
  await pass(MINUTE);
  expect(called("check_for_update")).toHaveLength(2);
  await pass(10 * MINUTE);
  expect(called("check_for_update")).toHaveLength(4);

  // The release is out at last.
  app.update = READY;
  await pass(5 * MINUTE);
  screen.getByRole("button", { name: "Install 99.0.0 & restart" });
  expect(called("check_for_update")).toHaveLength(5);
  await pass(28 * MINUTE);
  expect(called("check_for_update")).toHaveLength(5);
  await pass(3 * MINUTE);
  expect(called("check_for_update")).toHaveLength(6);
});

test("it is in no hurry any more once the server is back at the version of the app", async () => {
  app.health = { status: "ok", ...NEWER };
  app.update = NEWEST;
  await showUpdates();
  await screen.findByText("Server updated");
  await pass(9 * MINUTE);
  const before = called("check_for_update").length;
  expect(before).toBe(2);
  app.health = { status: "ok", ...OWN_BUILD };
  await pass(2 * MINUTE); // in which the server is asked, and perhaps GitHub just before that
  expect(screen.queryByText("Server updated")).toBeNull();
  const after = called("check_for_update").length;
  expect(after).toBeLessThanOrEqual(before + 1);
  await pass(24 * MINUTE);
  expect(called("check_for_update")).toHaveLength(after);
});

test("it looks at once when the server moves on, and once for that", async () => {
  app.update = NEWEST;
  await showUpdates();
  await pass(9 * MINUTE);
  expect(called("check_for_update")).toHaveLength(1);
  app.health = { status: "ok", ...NEWER };
  app.update = READY;
  await pass(2 * MINUTE);
  screen.getByText("Server updated");
  screen.getByRole("button", { name: "Install 99.0.0 & restart" });
  expect(called("check_for_update")).toHaveLength(2);
  await pass(12 * MINUTE); // which asks the server once more
  expect(called("check_for_update")).toHaveLength(2);
});

test.each<[string, () => void]>([
  ["the server has the same build", () => {}],
  ["the server is older", () => (app.health = { status: "ok", version: "0.0.1", web_build: "a" })],
  ["the server doesn't say", () => (app.health = { status: "ok", version: OWN_BUILD.version })],
  ["the workbench runs here", () => {
    app.mode = "local";
    app.health = { status: "ok", ...NEWER };
  }],
])("nobody says that the server moved on when %s", async (_, given) => {
  given();
  app.update = NEWEST;
  await show();
  const settings = await openSettings();
  await settings.findByText("This is the newest version.");
  await settle();
  expect(called("check_for_update")).toHaveLength(1);
  expect(settings.queryByText("Server updated")).toBeNull();
  expect(pill() ?? notice()).toBeNull();
  // And by hand it can be looked for at any time.
  app.update = READY;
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
  app.update = { ...NEWEST, current_version: OWN_BUILD.version };
  await show();
  const settings = await openSettings();
  await settle();
  expect(settings.queryByText("Server updated")).toBeNull();
  expect(called("check_for_update")).toHaveLength(1);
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
  expect(called("open_wiki_window")).toEqual([
    ["open_wiki_window", { url: "https://runescape.wiki/w/Voice_of_Seren?action=history" }],
    ["open_wiki_window", { url: "https://runescape.wiki/w/Voice_of_Seren" }],
  ]);
});

// Last, because nothing undoes it.
test("an update that is done leaves nothing to click until the app is gone", async () => {
  const settings = await startUpdating();
  tell({ stage: "restarting" });
  await act(async () => app.installing!.succeed());
  await settle();
  expect(updating("Restarting…").disabled).toBe(true);
  expect(settings.getByRole<HTMLButtonElement>("button", { name: "Updating…" }).disabled).toBe(true);
});
