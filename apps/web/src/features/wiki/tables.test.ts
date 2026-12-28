// @vitest-environment jsdom
import { readFileSync } from "node:fs";
import { afterEach, expect, test, vi } from "vitest";
import { watchTables } from "./tables";

/** How wide each of these has to be at least. jsdom lays nothing out, so this stands in for it. */
const NEEDS: Record<string, number> = { narrow: 200, wide: 900, plain: 700, infobox: 5000 };
let room = 600;

const needs = (element: Element) => NEEDS[element.id] ?? 0;
const scrolls = (element: Element) => element.classList.contains("is-wide-table");
vi.spyOn(Element.prototype, "clientWidth", "get").mockImplementation(function (this: Element) {
  return needs(this) ? Math.min(needs(this), room) : room;
});
vi.spyOn(Element.prototype, "scrollWidth", "get").mockImplementation(function (this: Element) {
  return needs(this);
});
vi.spyOn(Element.prototype, "getBoundingClientRect").mockImplementation(function (this: Element) {
  return new DOMRect(0, 0, scrolls(this) ? Math.min(needs(this), room) : needs(this), 10);
});

let resized = () => {};
const disconnect = vi.fn();
vi.stubGlobal(
  "ResizeObserver",
  class {
    constructor(callback: () => void) {
      resized = callback;
    }
    observe() {}
    disconnect = disconnect;
  },
);

function show() {
  document.body.innerHTML = `<article>
    <table id="narrow" class="wikitable"></table>
    <div><table id="wide" class="wikitable"></table></div>
    <span><table id="plain"></table></span>
    <table id="infobox" class="rsw-infobox"></table>
  </article>`;
  return watchTables(document.querySelector("article")!);
}
const scrolling = () => [...document.querySelectorAll(".is-wide-table")].map((table) => table.id);

afterEach(() => {
  room = 600;
});

test("only the tables without enough room scroll by themselves, whatever they are for", () => {
  show();
  expect(scrolling()).toEqual(["wide", "plain"]);
});

test("that changes with the size of the reader, both ways", () => {
  const stop = show();
  const resizeTo = (width: number) => {
    room = width;
    resized();
    return scrolling();
  };
  expect(resizeTo(800)).toEqual(["wide"]);
  expect(resizeTo(800)).toEqual(["wide"]); // and stays so
  expect(resizeTo(1000)).toEqual([]);
  expect(resizeTo(150)).toEqual(["narrow", "wide", "plain"]);
  expect(disconnect).not.toHaveBeenCalled();
  stop();
  expect(disconnect).toHaveBeenCalledOnce();
});

test("the styles make no other part of an article scroll", () => {
  const css = readFileSync("src/features/wiki/wiki.css", "utf8").replaceAll(/\/\*[^]*?\*\//g, "");
  const scrollers = [...css.matchAll(/([^{}]+)\{([^{}]*)\}/g)]
    .filter(([, , rules]) => /overflow(-[xy])?:[^;]*(auto|scroll)/.test(rules!))
    .map(([, selector]) => selector!.trim());
  expect(scrollers.filter((selector) => selector.startsWith(".wiki-article"))).toEqual([
    ".wiki-article .is-wide-table",
  ]);
});

test("nothing beside an article is blurred, which would hold up its scrolling", () => {
  const css = readFileSync("src/styles.css", "utf8");
  // The third length is the blur.
  expect(css.match(/--shadow: (.*);/)?.[1]).toMatch(/^0 1px 0 rgb\([^)]*\)$/);
  for (const part of [".panel", ".current-step"]) {
    const rules = css.split(`\n${part} {`)[1]!.split("}")[0]!;
    expect(rules.match(/(box-shadow|filter):.*/g)).toEqual(["box-shadow: var(--shadow);"]);
  }
});
