// @vitest-environment jsdom
import { act, cleanup, createEvent, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { StrictMode, type ReactNode } from "react";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { IdentityProvider } from "../../state/identity";
import { ToastProvider } from "../../state/toasts";
import { WorkspaceProvider } from "../../state/workspace";
import { wikiPlace, wikiUrl } from "./links";
import { activeTab, changeTabs, NO_TABS, placeOf, restoreVisit } from "./tabs";
import { WikiLink } from "./WikiLink";
import { WikiReaderProvider } from "./WikiReader";
import { WikiSplit } from "./WikiSplit";

// The API client takes these from the environment as soon as it is imported.
const server = vi.hoisted(() => {
  const server = {
    articles: {} as Record<string, object>,
    asked: [] as string[],
    /** What an answer has to wait for, by title. */
    held: {} as Record<string, Promise<unknown>>,
  };
  globalThis.Request = class extends Request {
    constructor(input: string | URL | Request, init?: RequestInit) {
      super(typeof input === "string" ? new URL(input, "http://localhost") : input, init);
    }
  };
  globalThis.fetch = async (input) => {
    const url = new URL((input as Request).url);
    expect(url.pathname).toBe("/api/wiki/page");
    const title = url.searchParams.get("title")!;
    server.asked.push(title);
    await server.held[title];
    if (title in server.articles) return Response.json(server.articles[title]);
    const error = { code: "not_found", message: `The wiki has no page called '${title}'` };
    return Response.json({ error }, { status: 404 });
  };
  return server;
});

const link = (page: string, anchor = "") =>
  `<a href="https://runescape.wiki/w/${page}" data-wiki-page="${page}"` +
  `${anchor && ` data-wiki-anchor="${anchor}"`}>to ${page}${anchor}</a>`;

const article = (page: string, html: string, sections: object[] = []) => ({
  title: page,
  page,
  revid: 1,
  url: `https://runescape.wiki/w/${page}`,
  sections,
  html: `<p>All about ${page}</p>${html}`,
  fetched_at: new Date().toISOString(),
  from_cache: false,
});

function show(content: ReactNode = <WikiLink url="https://runescape.wiki/w/Whip" about="Whip" />) {
  render(
    <StrictMode>
      <IdentityProvider>
        <ToastProvider>
          <WorkspaceProvider>
            <WikiReaderProvider>
              <WikiSplit>{content}</WikiSplit>
            </WikiReaderProvider>
          </WorkspaceProvider>
        </ToastProvider>
      </IdentityProvider>
    </StrictMode>,
  );
}

const opener = () => screen.getByRole("link", { name: "Whip on the wiki" });
/** Beside the work or on top of it. */
const reader = () => screen.getByLabelText(/, on the RuneScape Wiki$/);
const isClosed = () => screen.queryByLabelText(/, on the RuneScape Wiki$/) === null;
const button = (name: string) => within(reader()).getByRole<HTMLButtonElement>("button", { name });
const title = () => reader().querySelector("header h2")!.textContent;
const linkInside = (name: string) => within(reader()).getByRole("link", { name });
const follow = (name: string) => fireEvent.click(linkInside(name));
/** As a browser does it. Whether the page took it on itself is the answer. */
const middleClick = (element: Element) => {
  const init = { bubbles: true, cancelable: true, button: 1 };
  const press = new MouseEvent("mousedown", init);
  const click = new MouseEvent("auxclick", init);
  fireEvent(element, press);
  fireEvent(element, click);
  return { isScrollPrevented: press.defaultPrevented, isTaken: click.defaultPrevented };
};
const setNarrow = (isNarrow: boolean) =>
  vi.stubGlobal("matchMedia", () => ({
    matches: isNarrow,
    addEventListener: () => undefined,
    removeEventListener: () => undefined,
  }));
const scroller = () => reader().querySelector(".wiki-scroller")!;
/** Where it is gets noted in the next frame. */
const scrollTo = async (top: number) => {
  scroller().scrollTop = top;
  fireEvent.scroll(scroller());
  await new Promise(requestAnimationFrame);
};
const tabNames = () => screen.queryAllByRole("tab").map((tab) => tab.textContent);
const tab = (name: string) => screen.getByRole("tab", { name });
const currentTab = () => screen.getByRole("tab", { selected: true }).textContent;
const escape = () => fireEvent.keyDown(document.activeElement!, { key: "Escape" });

/** Headings that were scrolled to. The page has no layout here, so nothing really moves. */
let scrolledTo: string[] = [];

beforeEach(() => {
  localStorage.clear();
  scrolledTo = [];
  Element.prototype.scrollIntoView = function () {
    scrolledTo.push(this.id);
  };
  server.asked = [];
  server.held = {};
  server.articles = {
    Whip: article(
      "Whip",
      `${link("Demon")} ${link("Whip", "Drops")}<h2 id="wiki-sec-Drops">Drops</h2>
       <a href="https://example.com/" target="_blank">elsewhere</a>`,
      [{ index: "1", level: 2, line: "Drops", anchor: "Drops" }],
    ),
    Demon: article("Demon", `${link("Whip", "Drops")} ${link("Abyss")}`),
    Abyss: article("Abyss", ""),
  };
});
afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

test("a link to the wiki opens its article here, without leaving the page", async () => {
  show();
  const click = createEvent.click(opener());
  fireEvent(opener(), click);
  expect(click.defaultPrevented).toBe(true);
  await screen.findByText("All about Whip");
  expect(title()).toBe("Whip");
  expect(server.asked).toEqual(["Whip"]);
  expect(screen.getByText(/CC BY-NC-SA/)).toBeTruthy();
});

test.each([
  ["with Shift", "click", { shiftKey: true }],
  ["with Alt", "click", { altKey: true }],
  ["with Ctrl and Shift", "click", { ctrlKey: true, shiftKey: true }],
  ["with the right button", "auxclick", { button: 2 }],
])("a click %s is still the browser's", (_, type, how) => {
  show();
  const click = new MouseEvent(type, { bubbles: true, cancelable: true, ...how });
  fireEvent(opener(), click);
  expect(click.defaultPrevented).toBe(false);
  expect(isClosed()).toBe(true);
});

test("other links, and all of them where there is no reader, are ordinary ones", () => {
  render(<WikiLink url="https://runescape.wiki/w/Whip" about="Whip" />);
  show(<WikiLink url="https://secure.runescape.com/news">News</WikiLink>);
  for (const name of ["Whip on the wiki", "News"]) {
    const element = screen.getByRole<HTMLAnchorElement>("link", { name });
    const click = createEvent.click(element);
    fireEvent(element, click);
    expect(click.defaultPrevented).toBe(false);
    expect(element.target).toBe("_blank");
    expect(middleClick(element)).toEqual({ isScrollPrevented: false, isTaken: false });
  }
  expect(isClosed()).toBe(true);
});

test("Back and Forward follow the links that were taken inside it", async () => {
  show();
  fireEvent.click(opener());
  await screen.findByText("All about Whip");
  expect([button("Back").disabled, button("Forward").disabled]).toEqual([true, true]);

  follow("to Demon");
  await screen.findByText("All about Demon");
  follow("to Abyss");
  await screen.findByText("All about Abyss");
  expect([button("Back").disabled, button("Forward").disabled]).toEqual([false, true]);

  fireEvent.click(button("Back"));
  expect(title()).toBe("Demon");
  fireEvent.click(button("Back"));
  expect(title()).toBe("Whip");
  expect([button("Back").disabled, button("Forward").disabled]).toEqual([true, false]);
  fireEvent.click(button("Forward"));
  expect(title()).toBe("Demon");

  // Another way from here replaces the one that was gone back from.
  follow("to WhipDrops");
  expect(title()).toBe("Whip");
  expect(scrolledTo.at(-1)).toBe("wiki-sec-Drops");
  expect(button("Forward").disabled).toBe(true);
  fireEvent.click(button("Back"));
  expect(title()).toBe("Demon");
  expect(server.asked).toEqual(["Whip", "Demon", "Abyss"]); // each only once
});

test("going back returns to where an article was left", async () => {
  show();
  fireEvent.click(opener());
  await screen.findByText("All about Whip");
  await scrollTo(420);
  follow("to Demon");
  await screen.findByText("All about Demon");
  expect(scroller().scrollTop).toBe(0);
  fireEvent.click(button("Back"));
  expect(scroller().scrollTop).toBe(420);
});

test("scrolling is noted once a frame, by a listener that can't hold it up", async () => {
  const listen = vi.spyOn(HTMLElement.prototype, "addEventListener");
  const request = vi.spyOn(globalThis, "requestAnimationFrame");
  show();
  fireEvent.click(opener());
  await screen.findByText("All about Whip");
  const options = listen.mock.calls
    .filter(([type], index) => type === "scroll" && listen.mock.contexts[index] === scroller())
    .map(([, , given]) => given);
  expect(options.length).toBeGreaterThan(0);
  for (const given of options) expect(given).toEqual({ passive: true });

  request.mockClear();
  for (const top of [10, 20, 30]) fireEvent.scroll(scroller(), { target: { scrollTop: top } });
  expect(request).toHaveBeenCalledOnce();
  await new Promise((resolve) => requestAnimationFrame(resolve));
  middleClick(linkInside("to Demon"));
  fireEvent.click(tab("Demon"));
  await screen.findByText("All about Demon");

  // One that is still waiting when the article goes isn't taken for the next one's.
  fireEvent.scroll(scroller(), { target: { scrollTop: 70 } });
  fireEvent.click(tab("Whip"));
  expect(scroller().scrollTop).toBe(30);
  await new Promise((resolve) => requestAnimationFrame(resolve));
  fireEvent.click(tab("Demon"));
  expect(scroller().scrollTop).toBe(0);
  vi.restoreAllMocks();
});

test("a link within an article goes to the heading, and Back returns from it", async () => {
  show();
  fireEvent.click(opener());
  await screen.findByText("All about Whip");
  expect(scrolledTo).toEqual([]);
  follow("to WhipDrops");
  expect(scrolledTo.at(-1)).toBe("wiki-sec-Drops");
  expect(server.asked).toEqual(["Whip"]);
  fireEvent.click(button("Back"));
  expect(button("Back").disabled).toBe(true);
});

test("links out of the wiki are left alone", async () => {
  show();
  fireEvent.click(opener());
  const outside = await screen.findByRole("link", { name: "elsewhere" });
  const click = createEvent.click(outside);
  fireEvent(outside, click);
  expect(click.defaultPrevented).toBe(false);
  expect(title()).toBe("Whip");
});

test("the contents lead to a heading", async () => {
  show();
  fireEvent.click(opener());
  await screen.findByText("All about Whip");
  fireEvent.click(button("Contents"));
  const contents = screen.getByRole("navigation", { name: "Contents" });
  fireEvent.click(within(contents).getByRole("button", { name: "Drops" }));
  expect(scrolledTo).toEqual(["wiki-sec-Drops"]);
  expect(screen.queryByRole("navigation", { name: "Contents" })).toBeNull();
});

test("Escape closes the contents, then the reader, and gives the focus back", async () => {
  const outer = vi.fn(); // the side panel listens for it too, and mustn't close with this
  document.addEventListener("keydown", outer);
  show();
  fireEvent.click(opener());
  await screen.findByText("All about Whip");
  expect(document.activeElement).toBe(reader());
  fireEvent.click(button("Contents"));
  escape();
  expect(screen.queryByRole("navigation", { name: "Contents" })).toBeNull();
  expect(title()).toBe("Whip");
  escape();
  expect(isClosed()).toBe(true);
  expect(document.activeElement).toBe(opener());
  expect(outer).not.toHaveBeenCalled();
  escape();
  expect(outer).toHaveBeenCalledOnce();
  document.removeEventListener("keydown", outer);
});

test("the Close button closes it, and it starts afresh the next time", async () => {
  show();
  fireEvent.click(opener());
  await screen.findByText("All about Whip");
  follow("to Demon");
  await screen.findByText("All about Demon");
  fireEvent.click(button("Close the wiki"));
  expect(isClosed()).toBe(true);
  fireEvent.click(opener());
  expect(title()).toBe("Whip");
  expect(button("Back").disabled).toBe(true);
});

test.each([true, false])("what is behind it can be used unless it covers that (%s)", (isNarrow) => {
  setNarrow(isNarrow);
  show();
  fireEvent.click(opener());
  expect(opener().closest("[inert]") !== null).toBe(isNarrow);
  expect(reader().closest("[inert]")).toBeNull();
  expect(reader().getAttribute("aria-modal")).toBe(isNarrow ? "true" : null);
  expect(reader().getAttribute("role")).toBe(isNarrow ? "dialog" : "region");
  expect(reader().closest(".workspace") !== null).toBe(!isNarrow);
  escape();
  expect(opener().closest("[inert]")).toBeNull();
  expect(document.activeElement).toBe(opener());
});

test.each([
  ["beside the work", false],
  ["on a narrow screen", true],
])("%s, Escape from an entry of the contents doesn't lose the focus", async (_, isNarrow) => {
  setNarrow(isNarrow);
  show();
  fireEvent.click(opener());
  await screen.findByText("All about Whip");
  fireEvent.click(button("Contents"));
  const contents = screen.getByRole("navigation", { name: "Contents" });
  within(contents).getByRole("button", { name: "Drops" }).focus();
  escape();
  expect(screen.queryByRole("navigation", { name: "Contents" })).toBeNull();
  expect(document.activeElement).toBe(button("Contents"));
  escape();
  expect(isClosed()).toBe(true);
  expect(document.activeElement).toBe(opener());
});

test("beside the work, Escape is only for the wiki when it comes from there", async () => {
  const outer = vi.fn();
  document.addEventListener("keydown", outer);
  show();
  fireEvent.click(opener());
  await screen.findByText("All about Whip");
  opener().focus();
  escape();
  expect(outer).toHaveBeenCalledOnce();
  expect(title()).toBe("Whip");
  document.removeEventListener("keydown", outer);

  // Still there after a link, which goes away with the article it was in.
  linkInside("to Demon").focus();
  follow("to Demon");
  await screen.findByText("All about Demon");
  escape();
  expect(isClosed()).toBe(true);
});

// ---------------------------------------------------------------------------------- tabs

test("a middle click opens the reader if it is closed, and a tab in the background if not", async () => {
  show();
  expect(middleClick(opener())).toEqual({ isScrollPrevented: true, isTaken: true });
  await screen.findByText("All about Whip");
  expect(tabNames()).toEqual([]); // one needs no tabs

  expect(middleClick(linkInside("to Demon"))).toEqual({ isScrollPrevented: true, isTaken: true });
  expect(title()).toBe("Whip");
  expect(tabNames()).toEqual(["Whip", "Demon"]);
  expect(currentTab()).toBe("Whip");
  await waitFor(() => expect(server.asked).toEqual(["Whip", "Demon"])); // ready to be read

  fireEvent.click(tab("Demon"));
  expect(screen.getByText("All about Demon")).toBeTruthy();
  expect(screen.getByRole("tabpanel", { name: "Demon" }).textContent).toContain("All about Demon");
});

test.each([["Ctrl", { ctrlKey: true }], ["Command", { metaKey: true }]])(
  "%s and a click does the same, in an article and out of it",
  async (_, how) => {
    show();
    fireEvent.click(opener(), how);
    await screen.findByText("All about Whip");
    fireEvent.click(opener(), how);
    fireEvent.click(linkInside("to Demon"), how);
    expect(tabNames()).toEqual(["Whip", "Whip", "Demon"]);
    expect(title()).toBe("Whip");
    expect(screen.getAllByRole("tab")[0]!.getAttribute("aria-selected")).toBe("true");
  },
);

test("minimizing keeps both scroll positions, even before the last frame is saved", async () => {
  show();
  fireEvent.click(opener());
  await screen.findByText("All about Whip");
  middleClick(linkInside("to Demon"));
  await scrollTo(300);
  fireEvent.click(tab("Demon"));
  await screen.findByText("All about Demon");
  fireEvent.scroll(scroller(), { target: { scrollTop: 125 } });
  fireEvent.click(button("Minimize wiki"));
  expect(isClosed()).toBe(true);
  history.back();
  await screen.findByText("All about Demon");
  expect(currentTab()).toBe("Demon");
  expect(scroller().scrollTop).toBe(125);
  fireEvent.click(tab("Whip"));
  expect(scroller().scrollTop).toBe(300);
});

test("each tab has a history and a place in its article of its own", async () => {
  show();
  fireEvent.click(opener());
  await screen.findByText("All about Whip");
  middleClick(linkInside("to Demon"));
  await scrollTo(300);

  fireEvent.click(tab("Demon"));
  await screen.findByText("All about Demon");
  expect(scroller().scrollTop).toBe(0);
  expect(button("Back").disabled).toBe(true);
  follow("to Abyss");
  await screen.findByText("All about Abyss");
  expect(tabNames()).toEqual(["Whip", "Abyss"]);
  expect(button("Back").disabled).toBe(false);

  fireEvent.click(tab("Whip"));
  expect(scroller().scrollTop).toBe(300);
  expect([button("Back").disabled, button("Forward").disabled]).toEqual([true, true]);
  // What is clicked beside it goes to the tab that is on.
  fireEvent.click(opener());
  expect(tabNames()).toEqual(["Whip", "Abyss"]);
  expect(button("Back").disabled).toBe(false);

  fireEvent.click(tab("Abyss"));
  fireEvent.click(button("Back"));
  expect(title()).toBe("Demon");
  expect(tabNames()).toEqual(["Whip", "Demon"]);
});

test("every visit is a place of its own, or two would share where they were scrolled to", () => {
  const place = { page: "Whip" };
  let state = NO_TABS;
  for (let count = 0; count < 3; count++) state = changeTabs(state, { type: "read", place });
  state = changeTabs(state, { type: "open", place, isActive: false });
  const places = state.tabs.flatMap((tab) => tab.places);
  expect(places).toEqual([place, place, place, place]);
  expect(new Set(places).size).toBe(4);
});

test("closing a tab goes on with the next one, and with the last the tabs go away", async () => {
  show();
  fireEvent.click(opener());
  await screen.findByText("All about Whip");
  middleClick(linkInside("to Demon"));
  middleClick(opener());
  await waitFor(() => expect(tabNames()).toEqual(["Whip", "Demon", "Whip"]));

  middleClick(tab("Demon")); // one in the background
  expect(tabNames()).toEqual(["Whip", "Whip"]);
  expect(title()).toBe("Whip");
  middleClick(linkInside("to Demon"));
  expect(tabNames()).toEqual(["Whip", "Whip", "Demon"]);
  fireEvent.click(tab("Demon"));
  const close = screen.getByRole("button", { name: "Close Demon" });
  close.focus();
  fireEvent.click(close);
  expect(tabNames()).toEqual(["Whip", "Whip"]);
  expect(document.activeElement).toBe(screen.getByRole("tab", { selected: true }));

  fireEvent.keyDown(document.activeElement!, { key: "Delete" });
  expect(tabNames()).toEqual([]);
  expect(screen.queryByRole("tablist")).toBeNull();
  expect(title()).toBe("Whip");
  expect(document.activeElement).toBe(reader());
});

test("the arrow keys go from tab to tab", async () => {
  show();
  fireEvent.click(opener());
  await screen.findByText("All about Whip");
  middleClick(linkInside("to Demon"));
  await waitFor(() => expect(tabNames()).toEqual(["Whip", "Demon"]));
  tab("Whip").focus();
  const press = (key: string, name: string) => {
    fireEvent.keyDown(document.activeElement!, { key });
    expect(currentTab()).toBe(name);
    expect(document.activeElement).toBe(tab(name));
  };
  press("ArrowRight", "Demon");
  press("ArrowRight", "Whip"); // round the end
  press("ArrowLeft", "Demon");
  press("Home", "Whip");
  press("End", "Demon");
});

test("there are eight tabs at most, and one more says so", async () => {
  show();
  fireEvent.click(opener());
  await screen.findByText("All about Whip");
  for (let count = 0; count < 7; count++) middleClick(opener());
  expect(tabNames()).toHaveLength(8);
  expect(screen.queryByText(/8 wiki tabs are open already/)).toBeNull();
  middleClick(opener());
  expect(tabNames()).toHaveLength(8);
  expect(screen.getByText(/8 wiki tabs are open already/)).toBeTruthy();
});

test("Escape keeps the tabs for the next time, and Close doesn't", async () => {
  show();
  fireEvent.click(opener());
  await screen.findByText("All about Whip");
  middleClick(linkInside("to Demon"));
  escape();
  expect(isClosed()).toBe(true);
  middleClick(opener()); // now it is what was asked to be seen
  expect(tabNames()).toEqual(["Whip", "Demon", "Whip"]);
  expect(screen.getAllByRole("tab")[2]!.getAttribute("aria-selected")).toBe("true");
  fireEvent.click(button("Close the wiki"));
  middleClick(opener());
  expect(tabNames()).toEqual([]);
  expect(title()).toBe("Whip");
});

// --------------------------------------------------------------------------- the divider

const divider = () => screen.getByRole("separator", { name: "Width of the wiki" });
const share = () => Number(divider().getAttribute("aria-valuenow"));

test("the wiki can be made wider and narrower, within limits, and stays so", async () => {
  show();
  expect(screen.queryByRole("separator")).toBeNull();
  fireEvent.click(opener());
  const workspace = document.querySelector<HTMLElement>(".workspace")!;
  workspace.getBoundingClientRect = () => new DOMRect(0, 0, 1000, 800);
  expect(share()).toBe(46);

  fireEvent.pointerMove(divider(), { clientX: 100 }); // only passing by
  expect(share()).toBe(46);
  const capture = vi.fn();
  divider().setPointerCapture = capture; // there is no real pointer here to get hold of
  fireEvent.pointerDown(divider(), { button: 0, pointerId: 7 });
  expect(capture).toHaveBeenCalledWith(7);
  fireEvent.pointerMove(divider(), { clientX: 600 });
  expect(share()).toBe(40);
  expect(workspace.style.getPropertyValue("--wiki-share")).toBe("40%");
  fireEvent.pointerMove(divider(), { clientX: 10 });
  expect(share()).toBe(62);
  fireEvent.pointerMove(divider(), { clientX: 990 });
  expect(share()).toBe(30);
  fireEvent.pointerUp(divider());
  fireEvent.pointerMove(divider(), { clientX: 500 });
  expect(share()).toBe(30);
  fireEvent.keyDown(divider(), { key: "ArrowLeft" });
  expect(share()).toBe(32);

  cleanup();
  show();
  fireEvent.click(opener());
  expect(share()).toBe(32);
  fireEvent.doubleClick(divider());
  expect(share()).toBe(46);
});

test.each([["nonsense", 46], ["900", 62], ["-3", 30]])(
  "a saved width of %s does no harm",
  (saved, expected) => {
    localStorage.setItem("rs3wb.wikiShare", saved);
    show();
    fireEvent.click(opener());
    expect(share()).toBe(expected);
  },
);

test("on a narrow screen there is nothing to resize, and tabs work the same", async () => {
  setNarrow(true);
  show();
  fireEvent.click(opener());
  await screen.findByText("All about Whip");
  expect(screen.queryByRole("separator")).toBeNull();
  middleClick(linkInside("to Demon"));
  expect(tabNames()).toEqual(["Whip", "Demon"]);
});

test("an article that can't be had says why, and the live page is still a click away", async () => {
  show(<WikiLink url="https://runescape.wiki/w/No_such_page">Read</WikiLink>);
  fireEvent.click(screen.getByRole("link", { name: "Read" }));
  await screen.findByText("The wiki has no page called 'No such page'");
  const live = screen.getByRole<HTMLAnchorElement>("link", { name: "Live wiki" });
  expect(live.href).toBe("https://runescape.wiki/w/No_such_page");
  expect(live.target).toBe("_blank");
});

test("an article asked for by another name isn't fetched again under its own", async () => {
  server.articles.Whips = server.articles.Whip!;
  show(<WikiLink url="https://runescape.wiki/w/Whips">Read</WikiLink>);
  fireEvent.click(screen.getByRole("link", { name: "Read" }));
  await screen.findByText("All about Whip");
  follow("to WhipDrops");
  await waitFor(() => expect(scrolledTo.at(-1)).toBe("wiki-sec-Drops"));
  expect(server.asked).toEqual(["Whips"]);
});

/** Something to wait for, until it is let go. */
function held() {
  let resolve = () => {};
  const promise = new Promise<void>((letGo) => (resolve = letGo));
  return { promise, resolve };
}

/** Opens "Whip", which leads to "Whips" and is slow, and then "Whips" itself. */
async function openBoth(alias: object, itself: object, whips?: Promise<unknown>) {
  const { promise, resolve } = held();
  server.articles = { Whip: alias, Whips: itself };
  server.held = { Whip: promise, ...(whips && { Whips: whips }) };
  show(
    <>
      <WikiLink url="https://runescape.wiki/w/Whip">By another name</WikiLink>
      <WikiLink url="https://runescape.wiki/w/Whips">By its own</WikiLink>
    </>,
  );
  fireEvent.click(screen.getByRole("link", { name: "By another name" }));
  await waitFor(() => expect(server.asked).toEqual(["Whip"]));
  fireEvent.click(screen.getByRole("link", { name: "By its own" }));
  await waitFor(() => expect(server.asked).toEqual(["Whip", "Whips"]));
  return resolve;
}

/** Long enough for an answer to have been shown. */
const settle = () => act(() => new Promise((resolve) => setTimeout(resolve, 50)));

const whips = (revid: number, text: string, minute = 0) => ({
  ...article("Whips", `<p>${text}</p>`),
  revid,
  fetched_at: `2026-12-28T12:0${minute}:00Z`,
});

test.each([
  ["an older revision, even if fetched later", whips(1, "outdated", 5), whips(2, "current")],
  ["the same revision, fetched earlier", whips(2, "outdated"), whips(2, "current", 5)],
  ["an unknown revision, fetched earlier", { ...whips(1, "outdated"), revid: null }, whips(2, "current", 5)],
])("a slow answer to another name doesn't replace the article: %s", async (_, old, current) => {
  const answer = await openBoth(old, current);
  await screen.findByText("current");
  answer();
  await settle();
  expect(screen.getByText("current")).toBeTruthy();
  expect(screen.queryByText("outdated")).toBeNull();
  // Nor is it what the other name shows, now that better is known.
  fireEvent.click(button("Back"));
  await screen.findByText("current");
  expect(server.asked).toEqual(["Whip", "Whips"]);
});

test("a newer answer to another name does replace the article", async () => {
  const answer = await openBoth(whips(3, "edited"), whips(2, "current"));
  await screen.findByText("current");
  answer();
  await screen.findByText("edited");
  expect(screen.queryByText("current")).toBeNull();
});

test("an answer to another name doesn't get ahead of the article that is on its way", async () => {
  const { promise, resolve } = held();
  const answer = await openBoth(whips(1, "outdated"), whips(2, "current"), promise);
  answer();
  await settle();
  expect(screen.queryByText("outdated")).toBeNull();
  resolve();
  await screen.findByText("current");
});

test.each([
  ["https://runescape.wiki/w/Plague%27s_End/Quick_guide", { page: "Plague's End/Quick guide" }],
  ["https://runescape.wiki/w/Items#Trade_%26_lend", { page: "Items", anchor: "Trade_&_lend" }],
  ["https://runescape.wiki/w/Bank?action=history", null],
  ["https://runescape.wiki/", null],
  ["https://runescape.wiki/w/", null],
  ["https://runescape.wiki/w/%FF", null],
  ["http://runescape.wiki/w/Bank", null],
  ["https://runescape.wiki.evil.example/w/Bank", null],
  ["https://oldschool.runescape.wiki/w/Bank", null],
  ["Bank", null],
])("%s is read as an article only if it is one", (address, place) => {
  expect(wikiPlace(address)).toEqual(place);
});

test("addresses made from titles lead back to them", () => {
  for (const page of ["What's Mine is Yours?", "A/B & C", "50% off #1", "Update:Café"]) {
    expect(wikiPlace(wikiUrl(page, "A & B"))).toEqual({ page, anchor: "A_&_B" });
  }
});

test("hydrates only indexed map slots in the infobox and opens Lookup", async () => {
  const name = "Rellekka Hunter area";
  server.articles.Whip = {
    ...article(name, `<table class="rsw-infobox"><tr><td>Map
      <div class="wiki-map-slot" data-wiki-map="0" onclick="evil()">untrusted</div>
      <div class="wiki-map-slot" data-wiki-map="0"></div>
      <div class="wiki-map-slot" data-wiki-map="1x"></div></td></tr></table>`),
    map_version: "2026-12-14",
    maps: [{ label: name, x: 2700, y: 3800, map_id: 28, plane: 0, zoom: 2, points: [[2701, 3801]], polygons: [] }],
  };
  show();
  fireEvent.click(opener());
  const map = await screen.findByLabelText("Map of " + name);
  expect(map.closest("td")?.textContent).toContain("Map");
  expect(map.closest(".wiki-map-slot")?.hasAttribute("onclick")).toBe(false);
  expect(screen.queryByText("untrusted")).toBeNull();
  expect(reader().querySelectorAll("[data-wiki-map]")).toHaveLength(2);
  fireEvent.click(button("Zoom in"));
  fireEvent.click(button("Directions / Lookup"));
  expect(isClosed()).toBe(true);
});

test("browser Back and Forward restore one visit without reverting unrelated Wiki tabs", () => {
  const first = changeTabs(NO_TABS, { type: "read", place: { page: "P1" } });
  const second = changeTabs(first, { type: "read", place: { page: "P2" } });
  const current = changeTabs(second, { type: "open", place: { page: "P3" }, isActive: false });
  const back = restoreVisit(current, first);
  expect(back.tabs.map(tab => placeOf(tab).page)).toEqual(["P1", "P3"]);
  expect(placeOf(activeTab(back)!)).toBe(placeOf(activeTab(first)!));
  const forward = restoreVisit(back, second);
  expect(forward.tabs.map(tab => placeOf(tab).page)).toEqual(["P2", "P3"]);
  expect(forward.nextId).toBe(current.nextId);
  const closed = changeTabs(forward, { type: "close", id: current.tabs[1]!.id });
  expect(restoreVisit(closed, back).tabs).toHaveLength(1);
});
