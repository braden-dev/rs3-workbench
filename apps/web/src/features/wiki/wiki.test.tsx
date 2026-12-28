// @vitest-environment jsdom
import { act, cleanup, createEvent, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { StrictMode, type ReactNode } from "react";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { IdentityProvider } from "../../state/identity";
import { WorkspaceProvider } from "../../state/workspace";
import { wikiPlace, wikiUrl } from "./links";
import { WikiLink } from "./WikiLink";
import { WikiReaderProvider } from "./WikiReader";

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
        <WorkspaceProvider>
          <WikiReaderProvider>{content}</WikiReaderProvider>
        </WorkspaceProvider>
      </IdentityProvider>
    </StrictMode>,
  );
}

const opener = () => screen.getByRole("link", { name: "Whip on the wiki" });
const reader = () => screen.getByRole("dialog");
const button = (name: string) => within(reader()).getByRole<HTMLButtonElement>("button", { name });
const title = () => reader().querySelector("header h2")!.textContent;
const follow = (name: string) => fireEvent.click(within(reader()).getByRole("link", { name }));
const escape = () => fireEvent.keyDown(document.activeElement!, { key: "Escape" });

/** Headings that were scrolled to. The page has no layout here, so nothing really moves. */
let scrolledTo: string[] = [];

beforeEach(() => {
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
  ["with Ctrl", { ctrlKey: true }],
  ["with Command", { metaKey: true }],
  ["with Shift", { shiftKey: true }],
  ["with the middle button", { button: 1 }],
])("a click %s still means a new tab", (_, how) => {
  show();
  const click = createEvent.click(opener(), how);
  fireEvent(opener(), click);
  expect(click.defaultPrevented).toBe(false);
  expect(screen.queryByRole("dialog")).toBeNull();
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
  }
  expect(screen.queryByRole("dialog")).toBeNull();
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
  const scroller = () => reader().querySelector(".wiki-scroller")!;
  fireEvent.scroll(scroller(), { target: { scrollTop: 420 } });
  follow("to Demon");
  await screen.findByText("All about Demon");
  expect(scroller().scrollTop).toBe(0);
  fireEvent.click(button("Back"));
  expect(scroller().scrollTop).toBe(420);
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
  expect(screen.queryByRole("dialog")).toBeNull();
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
  expect(screen.queryByRole("dialog")).toBeNull();
  fireEvent.click(opener());
  expect(title()).toBe("Whip");
  expect(button("Back").disabled).toBe(true);
});

test.each([true, false])("what is behind it can be used unless it covers that (%s)", (isNarrow) => {
  vi.stubGlobal("matchMedia", () => ({
    matches: isNarrow,
    addEventListener: () => undefined,
    removeEventListener: () => undefined,
  }));
  show();
  fireEvent.click(opener());
  expect(opener().closest("[inert]") !== null).toBe(isNarrow);
  expect(reader().closest("[inert]")).toBeNull();
  expect(reader().getAttribute("aria-modal")).toBe(isNarrow ? "true" : null);
  escape();
  expect(opener().closest("[inert]")).toBeNull();
  expect(document.activeElement).toBe(opener());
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
