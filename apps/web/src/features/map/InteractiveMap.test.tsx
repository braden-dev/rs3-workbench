// @vitest-environment jsdom
import { act, cleanup, createEvent, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, expect, test, vi } from "vitest";
import type { MapSpot, TravelOption } from "../../api/client";
import {
  describeWalk,
  framing,
  isMap,
  isPlace,
  landingOn,
  panned,
  pictureUrl,
  tilesIn,
  tileUrl,
  toScreen,
  zoomed,
  type View,
} from "./coords";
import { InteractiveMap } from "./InteractiveMap";

const VERSION = "2026-12-14";
const SIZE = { width: 320, height: 215 }; // as it is when nothing is laid out

const RELDO: MapSpot = {
  label: "Reldo",
  x: 3209,
  y: 3495,
  plane: 0,
  map_id: 28,
  map_name: "RuneScape Surface",
  zoom: 2,
  points: [[3210, 3494]],
  polygons: [
    [
      [3205, 3490],
      [3205, 3500],
      [3215, 3500],
    ],
  ],
};

function teleport(id: string, x: number, y: number, more: Partial<TravelOption> = {}) {
  return {
    id,
    name: id,
    kind: "lodestone",
    destination: "Somewhere",
    areas: [],
    tags: [],
    notes: "",
    url: "https://runescape.wiki/w/X",
    availability: "available",
    requirements: [],
    matched_on: "",
    coords: { x, y, plane: 0, map_id: 28 },
    distance_tiles: Math.round(Math.hypot(x - RELDO.x, y - RELDO.y)),
    direction: "N",
    walk_seconds: 36,
    ...more,
  } as TravelOption;
}
const VARROCK = teleport("Varrock lodestone", 3213, 3376);

const surface = (within_: ParentNode = document) =>
  within_.querySelector<HTMLElement>(".map-surface")!;
const tiles = (root: ParentNode = document) =>
  [...root.querySelectorAll<HTMLImageElement>(".map-tiles img")].map((image) => image.src);
const zoomOf = (root?: ParentNode) => Number(/\/28\/(-?\d)\//.exec(tiles(root)[0]!)![1]);
const pinAt = () => document.querySelector(".map-pin-target")!.getAttribute("transform");
const press = (name: string) => fireEvent.click(screen.getByRole("button", { name }));
const isOn = (name: string) =>
  screen.getByRole("button", { name }).getAttribute("aria-pressed") === "true";

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

// ------------------------------------------------------------------------- where things are

test.each([
  // The tile at the library: 256 squares to a tile at zoom 0, and half as many for each step.
  [-2, 3, 3],
  [-1, 6, 6],
  [0, 12, 13],
  [1, 25, 27],
  [2, 50, 54],
  [3, 100, 109],
])("at zoom %i the library is on tile %i, %i", (zoom, tx, ty) => {
  const view = { x: RELDO.x, y: RELDO.y, zoom };
  const [only, ...others] = tilesIn(view, { width: 1, height: 1 });
  expect(others).toEqual([]);
  expect([only!.tx, only!.ty]).toEqual([tx, ty]);
  expect(tileUrl(VERSION, 28, 0, only!)).toBe(
    `https://maps.runescape.wiki/rs/versions/2026-12-14/map_icon_squares/28/${zoom}/0_${tx}_${ty}.png`,
  );
});

test.each([-2, -1, 0, 1, 2, 3])("tiles at zoom %i cover the view and nothing else", (zoom) => {
  const view = { x: 3209.3, y: 3495.7, zoom };
  const origin = toScreen({ x: 0, y: 0 }, view, SIZE);
  const all = tilesIn(view, SIZE).map((tile) => {
    const [left, top] = [origin.x + tile.left, origin.y + tile.top];
    // Its north-western corner is where the game has it.
    const span = 256 / 2 ** zoom;
    const corner = { x: tile.tx * span, y: (tile.ty + 1) * span };
    expect(toScreen(corner, view, SIZE)).toEqual({ x: left, y: top });
    return { left, top, right: left + 256, bottom: top + 256 };
  });
  expect(Math.min(...all.map((tile) => tile.left))).toBeLessThanOrEqual(0);
  expect(Math.min(...all.map((tile) => tile.top))).toBeLessThanOrEqual(0);
  expect(Math.max(...all.map((tile) => tile.right))).toBeGreaterThanOrEqual(SIZE.width);
  expect(Math.max(...all.map((tile) => tile.bottom))).toBeGreaterThanOrEqual(SIZE.height);
  for (const { left, top, right, bottom } of all) {
    expect(left < SIZE.width && right > 0 && top < SIZE.height && bottom > 0).toBe(true);
  }
});

test("north is up, and there is nothing south or west of the world", () => {
  const view = { x: 10, y: 10, zoom: 2 };
  expect(toScreen({ x: 11, y: 10 }, view, SIZE).x).toBeGreaterThan(SIZE.width / 2);
  expect(toScreen({ x: 10, y: 11 }, view, SIZE).y).toBeLessThan(SIZE.height / 2);
  expect(tilesIn(view, SIZE).every(({ tx, ty }) => tx >= 0 && ty >= 0)).toBe(true);
});

test("zooming keeps what is under the pointer there, and has an end", () => {
  const view: View = { x: 3200, y: 3400, zoom: 0 };
  const at = { x: 40, y: 200 };
  const near = zoomed(view, 1, SIZE, at);
  const place = { x: 3200 + (40 - 160), y: 3400 - (200 - 107.5) };
  const shown = toScreen(place, near, SIZE);
  expect(Math.abs(shown.x - at.x)).toBeLessThanOrEqual(1);
  expect(Math.abs(shown.y - at.y)).toBeLessThanOrEqual(1);
  expect(zoomed(view, 99, SIZE).zoom).toBe(3);
  expect(zoomed(view, -99, SIZE).zoom).toBe(-2);
  expect(zoomed({ ...view, zoom: 3 }, 1, SIZE, at)).toEqual({ ...view, zoom: 3 });
  expect(panned(view, 10, 20)).toEqual({ x: 3190, y: 3420, zoom: 0 });
});

test("a route is shown from as close as it fits", () => {
  const to = { x: 3000, y: 3000 };
  const shown = (from: { x: number; y: number }) => framing(from, to, SIZE);
  expect(shown({ x: 3020, y: 3010 })).toEqual({ x: 3010, y: 3005, zoom: 2 });
  expect(shown({ x: 3000, y: 3119 })).toEqual({ x: 3000, y: 3059.5, zoom: 0 });
  // Too far for any: then the end of it is what counts.
  expect(shown({ x: 3000, y: 5000 })).toEqual({ ...to, zoom: -2 });
});

test.each([
  ["latest", 28, 0],
  ["2026-12-14/../..", 28, 0],
  ["2026-12-14", 1.5, 0],
  ["2026-12-14", -2, 0],
  ["2026-12-14", NaN, 0],
  ["2026-12-14", 28, 4],
  ["2026-12-14", 28, -1],
])("no address is made of version %s, map %s and floor %s", (version, mapId, plane) => {
  expect(tileUrl(version, mapId, plane, { zoom: 2, tx: 1, ty: 1 })).toBeNull();
});

test("nor of a zoom or a square that can't be", () => {
  expect(tileUrl(VERSION, 28, 0, { zoom: 4, tx: 1, ty: 1 })).toBeNull();
  expect(tileUrl(VERSION, 28, 0, { zoom: 2, tx: -1, ty: 1 })).toBeNull();
  expect(tileUrl(VERSION, 28, 0, { zoom: 2, tx: 1, ty: Infinity })).toBeNull();
  expect(isMap(VERSION, -1)).toBe(true);
});

test.each([
  "http://runescape.wiki/images/a.png",
  "https://runescape.wiki.evil.example/a.png",
  "https://evilrunescape.wiki/a.png",
  "https://user:pass@runescape.wiki/a.png",
  "https://runescape.wiki:8443/a.png",
  "https://runescape.wiki/a.png\n",
  "https:\\\\runescape.wiki\\a.png",
  "//runescape.wiki/a.png",
  "https://runescape.wiki/images/",
  "https://runescape.wiki/w/Special:Random",
  "https://maps.runescape.wiki/images/a.png", // where only the tiles are from
  "https://runescape.wiki/images/../w/a.png",
  "https://runescape.wiki/images/a/%2e%2E/%2e%2e/w/a.png",
  "https://runescape.wiki/images/..%2fw/a.png",
  "https://runescape.wiki/images//a.png",
  "https://runescape.wiki/images/%zz.png",
  "javascript:alert(1)",
  "data:image/png;base64,AAAA",
  "",
  null,
])("%j is not a picture to show", (url) => expect(pictureUrl(url)).toBeNull());

test("the wiki's own pictures are", () => {
  for (const name of ["a.png?1", "thumb/Bob%27s_(shop).png/200px-Bob%27s_(shop).png?a1"]) {
    const url = `https://runescape.wiki/images/${name}`;
    expect(pictureUrl(url)).toBe(url);
  }
});

const NOWHERE = [1e20, NaN, Infinity, -Infinity, -1, 20_001, Number.MAX_SAFE_INTEGER];

test("squares that can't be are told from those that can", () => {
  for (const n of [...NOWHERE, null, undefined, "3"] as number[]) {
    expect(isPlace({ x: n, y: 3495, plane: 0 })).toBe(false);
    expect(isPlace({ x: 3209, y: n, plane: 0 })).toBe(false);
  }
  for (const plane of [-1, 4, 0.5, NaN, 1e20]) {
    expect(isPlace({ x: 3209, y: 3495, plane })).toBe(false);
  }
  for (const n of [0, 20_000]) expect(isPlace({ x: n, y: n, plane: 3 })).toBe(true);
});

test("however far out a view is, looking for its tiles comes to an end", () => {
  for (const n of NOWHERE) {
    for (const zoom of [-2, 2, 3]) {
      for (const view of [{ x: n, y: 3495, zoom }, { x: 3209, y: n, zoom }]) {
        expect(tilesIn(view, SIZE).length).toBeLessThan(10);
      }
    }
  }
  expect(tilesIn({ x: 1e20, y: 3495, zoom: 2 }, SIZE)).toEqual([]);
  const huge = { width: 1e9, height: 1e9 };
  expect(tilesIn({ x: 3209, y: 3495, zoom: 2 }, huge).length).toBeLessThanOrEqual(32 * 32);
});

test("no way is drawn from a landing that can't be", () => {
  const at = { x: 3213, y: 3376, plane: 0, map_id: 28 };
  expect(landingOn(RELDO, { ...VARROCK, coords: at })).not.toBeNull();
  for (const bad of [...NOWHERE.flatMap((n) => [{ x: n }, { y: n }]), { plane: 4 }, { plane: 0.5 }]) {
    expect(landingOn(RELDO, { ...VARROCK, coords: { ...at, ...bad } })).toBeNull();
  }
});

test("how far it is", () => {
  expect(describeWalk(VARROCK)).toBe("119 tiles N (~36s)");
  expect(describeWalk({ ...VARROCK, walk_seconds: 240 })).toBe("119 tiles N (~4 min)");
  expect(describeWalk({ ...VARROCK, direction: "here" })).toBe("right there");
  expect(describeWalk({ ...VARROCK, distance_tiles: null })).toBeNull();
  const older = { ...VARROCK, coords: undefined, distance_tiles: undefined };
  expect(describeWalk(older)).toBeNull();
  expect(landingOn(RELDO, older)).toBeNull();
});

// ------------------------------------------------------------------------------- the map

test("a close teleport is shown with the way from it", () => {
  render(<InteractiveMap spot={RELDO} version={VERSION} option={VARROCK} />);
  expect([isOn("Building"), isOn("Route")]).toEqual([false, true]);
  const line = document.querySelector(".map-route")!;
  const [x1, y1, x2, y2] = ["x1", "y1", "x2", "y2"].map((name) => Number(line.getAttribute(name)));
  // At zoom 0, a square is a pixel, and the library is north of the lodestone.
  expect([x2! - x1!, y2! - y1!]).toEqual([-4, -119]);
  expect(document.querySelector(".map-walk")?.textContent).toBe("119 tiles N (~36s)");
  const names = [...document.querySelectorAll(".map-pin text")].map((text) => text.textContent);
  expect(names).toEqual(["Varrock lodestone", "Reldo"]);
  expect(document.querySelectorAll(".map-area, .map-point")).toHaveLength(2);
  for (const image of document.querySelectorAll<HTMLImageElement>(".map-tiles img")) {
    expect(image.getAttribute("referrerpolicy")).toBe("no-referrer");
    expect(image.getAttribute("draggable")).toBe("false");
  }
});

test("from the building to the route and back", () => {
  render(<InteractiveMap spot={RELDO} version={VERSION} option={VARROCK} />);
  expect(zoomOf()).toBe(0);
  press("Building");
  expect(zoomOf()).toBe(2);
  expect([isOn("Building"), isOn("Route")]).toEqual([true, false]);
  press("Route");
  expect(zoomOf()).toBe(0);
});

test("a far one is shown once it is picked", () => {
  const far = teleport("Ardougne", 2634, 3348);
  const map = (isPicked: boolean) => (
    <InteractiveMap spot={RELDO} version={VERSION} option={far} isPicked={isPicked} />
  );
  const { rerender } = render(map(false));
  expect(isOn("Building")).toBe(true);
  rerender(map(true));
  expect(isOn("Route")).toBe(true);
});

test("without a teleport on the same map there is the region instead", () => {
  const elsewhere = { ...VARROCK, coords: { x: 1, y: 1, plane: 0, map_id: 12 } };
  render(<InteractiveMap spot={RELDO} version={VERSION} option={elsewhere} />);
  expect(document.querySelector(".map-route, .map-walk, .map-pin-teleport")).toBeNull();
  expect(screen.queryByRole("button", { name: "Route" })).toBeNull();
  expect(isOn("Building")).toBe(true);
  press("Region");
  expect(zoomOf()).toBe(0);
});

test("zooming with the buttons, by double-click and with the keyboard", () => {
  render(<InteractiveMap spot={RELDO} version={VERSION} />);
  press("Zoom in");
  expect(zoomOf()).toBe(3);
  expect(screen.getByRole<HTMLButtonElement>("button", { name: "Zoom in" }).disabled).toBe(true);
  for (let n = 0; n < 5; n++) fireEvent.click(screen.getByRole("button", { name: "Zoom out" }));
  expect(zoomOf()).toBe(-2);
  fireEvent.doubleClick(surface(), { clientX: 10, clientY: 10 });
  expect(zoomOf()).toBe(-1);
  fireEvent.keyDown(surface(), { key: "+" });
  expect(zoomOf()).toBe(0);
  expect(isOn("Building")).toBe(false); // it is neither any more
});

const shift = () => document.querySelector<HTMLElement>(".map-tiles")!.style.transform;
const offset = () => /translate3d\((-?\d+)px, (-?\d+)px, 0(px)?\)/.exec(shift())!.slice(1, 3).map(Number);

test("made larger, it is filled with more of the map, about the same middle", () => {
  let grow = () => {};
  vi.stubGlobal(
    "ResizeObserver",
    class {
      constructor(listener: () => void) {
        grow = listener;
      }
      observe() {}
      disconnect() {}
    },
  );
  render(<InteractiveMap spot={RELDO} version={VERSION} option={VARROCK} />);
  const [before, pin] = [tiles(), pinAt()];
  const size = { clientWidth: 900, clientHeight: 405 };
  for (const [side, value] of Object.entries(size)) {
    Object.defineProperty(surface(), side, { configurable: true, value });
  }
  act(() => grow());
  expect(tiles().length).toBeGreaterThan(before.length);
  expect(pinAt()).not.toBe(pin);
  expect(document.querySelector(".map-overlay")!.getAttribute("width")).toBe("900");
  vi.unstubAllGlobals();
});

test("dragging moves the map with the pointer, and only while it is held", () => {
  // So that it goes on beyond the map's edge. There is no real pointer here to be held on to.
  const hold = vi.spyOn(Element.prototype, "setPointerCapture").mockReturnValue();
  render(<InteractiveMap spot={RELDO} version={VERSION} option={VARROCK} />);
  const [left, top] = offset() as [number, number];
  const at = (x: number, y: number) => ({ clientX: x, clientY: y, isPrimary: true, button: 0 });
  fireEvent.pointerMove(surface(), at(5, 5));
  expect(offset()).toEqual([left, top]);
  fireEvent.pointerDown(surface(), at(100, 100));
  expect(hold).toHaveBeenCalledOnce();
  fireEvent.pointerMove(surface(), at(120, 90));
  fireEvent.pointerMove(surface(), at(130, 70));
  expect(offset()).toEqual([left + 30, top - 30]);
  fireEvent.pointerUp(surface(), at(130, 70));
  fireEvent.pointerMove(surface(), at(300, 300));
  expect(offset()).toEqual([left + 30, top - 30]);
  press("Route");
  expect(offset()).toEqual([left, top]);
});

test("another place starts anew", () => {
  const { rerender } = render(<InteractiveMap spot={RELDO} version={VERSION} />);
  press("Zoom out");
  rerender(<InteractiveMap spot={{ ...RELDO, x: 2000, plane: 1 }} version={VERSION} />);
  expect(isOn("Building")).toBe(true);
  expect(isOn("Floor 1")).toBe(true);
  expect(tiles().every((url) => /\/2\/1_3[01]_/.test(url))).toBe(true);
});

test("floors are offered where there are others to see", () => {
  const { rerender } = render(<InteractiveMap spot={RELDO} version={VERSION} />);
  expect(screen.queryByRole("group", { name: "Floor" })).toBeNull();
  rerender(<InteractiveMap spot={{ ...RELDO, plane: 2 }} version={VERSION} />);
  expect(document.querySelector(".map-elsewhere")).toBeNull();
  press("Floor 0");
  expect(tiles().every((url) => url.includes("/2/0_"))).toBe(true);
  expect(document.querySelector(".map-elsewhere")).not.toBeNull();
});

test("a tile that isn't there leaves no broken picture", () => {
  render(<InteractiveMap spot={RELDO} version={VERSION} />);
  const image = document.querySelector<HTMLImageElement>(".map-tiles img")!;
  fireEvent.error(image);
  expect(image.hidden).toBe(true);
});

test("nothing is asked of a version that isn't one", () => {
  const { container } = render(<InteractiveMap spot={RELDO} version={'x");evil('} />);
  expect(container.innerHTML).toBe("");
});

test("nor of a place that can't be, and marks that can't be are left out", () => {
  for (const bad of [...NOWHERE.flatMap((n) => [{ x: n }, { y: n }]), { plane: 4 }, { plane: -1 }]) {
    const { container, unmount } = render(
      <InteractiveMap spot={{ ...RELDO, ...bad }} version={VERSION} option={VARROCK} />,
    );
    expect(container.innerHTML).toBe("");
    unmount();
  }
  const polygons: MapSpot["polygons"] = [[[1e20, 1], [2, 2], [3, 3]], ...RELDO.polygons];
  const marked = { ...RELDO, points: [[NaN, 1], [3210, 3494]] as MapSpot["points"], polygons };
  render(<InteractiveMap spot={marked} version={VERSION} />);
  expect(document.querySelectorAll(".map-area, .map-point")).toHaveLength(2);
});

function wheel(target: Element, deltaY: number, more: WheelEventInit = {}) {
  const event = createEvent.wheel(target, { deltaY, ...more });
  fireEvent(target, event);
  return event.defaultPrevented;
}

test("the wheel scrolls the panel over the small map, and zooms the large one", () => {
  render(<InteractiveMap spot={RELDO} version={VERSION} />);
  expect(wheel(surface(), -100)).toBe(false);
  expect(zoomOf()).toBe(2);
  press("Expand the map");
  const dialog = screen.getByRole("dialog");
  expect(wheel(surface(dialog), 100)).toBe(true);
  expect(zoomOf(dialog)).toBe(1);
  // What comes with the same notch is not another step.
  expect(wheel(surface(dialog), 100)).toBe(true);
  expect(zoomOf(dialog)).toBe(1);
  expect(zoomOf()).toBe(2);
});

/** Longer than one notch of the wheel goes on for. */
const pause = () => new Promise((resolve) => setTimeout(resolve, 130));

test.each(["ctrlKey", "metaKey"])("with %s, the wheel zooms the small map too", async (key) => {
  render(<InteractiveMap spot={RELDO} version={VERSION} />);
  const held = { [key]: true };
  // Under the pointer, not in the middle.
  expect(wheel(surface(), -100, { ...held, clientX: 160, clientY: 0 })).toBe(true);
  expect(zoomOf()).toBe(3);
  expect(pinAt()).toBe("translate(160 215)");
  await pause();
  expect(wheel(surface(), 100, held)).toBe(true);
  expect(zoomOf()).toBe(2);
  await pause();
  expect(wheel(surface(), 100)).toBe(false); // and without, it is the panel's again
  expect(wheel(surface(), 100, { shiftKey: true })).toBe(false);
  expect(zoomOf()).toBe(2);
  expect(screen.queryByRole("dialog")).toBeNull();
});

/** All that a click consists of, from one place to another. */
function clickAt(from: [number, number], to = from, more: MouseEventInit = {}) {
  const at = ([clientX, clientY]: [number, number]) => ({
    ...{ clientX, clientY, isPrimary: true, button: 0, ...more },
  });
  fireEvent.pointerDown(surface(), at(from));
  if (to !== from) fireEvent.pointerMove(surface(), at(to));
  fireEvent.pointerUp(surface(), at(to));
  fireEvent.click(surface(), at(to));
}

test("a click with Ctrl zooms in there and one with Shift zooms out, unless it was a drag", () => {
  vi.spyOn(Element.prototype, "setPointerCapture").mockReturnValue();
  render(<InteractiveMap spot={RELDO} version={VERSION} />);
  const pin = pinAt();
  clickAt([40, 30]);
  expect(zoomOf()).toBe(2);
  clickAt([40, 30], undefined, { shiftKey: true });
  expect(zoomOf()).toBe(1);
  clickAt([40, 30], undefined, { ctrlKey: true });
  expect(zoomOf()).toBe(2);
  expect(pinAt()).toBe(pin); // the same place stayed under the pointer both times
  clickAt([160, 0], undefined, { ctrlKey: true });
  expect(pinAt()).toBe("translate(160 215)");
  clickAt([160, 0], undefined, { shiftKey: true });

  for (const key of ["ctrlKey", "shiftKey"]) {
    clickAt([100, 100], [140, 100], { [key]: true });
    expect(zoomOf()).toBe(2);
  }
  // A hand that trembles isn't dragging, and what was dragged before doesn't matter.
  clickAt([100, 100], [102, 101], { shiftKey: true });
  expect(zoomOf()).toBe(1);
});

test("a drag that comes back to where it began is no click either", () => {
  vi.spyOn(Element.prototype, "setPointerCapture").mockReturnValue();
  render(<InteractiveMap spot={RELDO} version={VERSION} />);
  const at = (x: number) => ({ clientX: x, clientY: 9, isPrimary: true, button: 0, ctrlKey: true });
  fireEvent.pointerDown(surface(), at(10));
  for (const x of [90, 10]) fireEvent.pointerMove(surface(), at(x));
  fireEvent.pointerUp(surface(), at(10));
  fireEvent.click(surface(), at(10));
  expect(zoomOf()).toBe(2);
});

test("a double-click with a key held is the two clicks it consists of", () => {
  render(<InteractiveMap spot={RELDO} version={VERSION} />);
  for (const n of [1, 2]) fireEvent.click(surface(), { shiftKey: true, detail: n });
  fireEvent.doubleClick(surface(), { shiftKey: true });
  expect(zoomOf()).toBe(0);
});

test("the buttons say how else to zoom", () => {
  render(<InteractiveMap spot={RELDO} version={VERSION} />);
  const title = (name: string) => screen.getByRole("button", { name }).title;
  expect(title("Zoom in")).toBe("Zoom in (Ctrl+Click or Ctrl+Scroll)");
  expect(title("Zoom out")).toBe("Zoom out (Shift+Click or Ctrl+Scroll)");
});

test("the large map closes with Escape, to where one was", () => {
  const escaped = vi.fn();
  document.addEventListener("keydown", escaped);
  render(
    <InteractiveMap spot={RELDO} version={VERSION} option={VARROCK}>
      <p>Other ways</p>
    </InteractiveMap>,
  );
  expect(screen.queryByText("Other ways")).toBeNull();
  press("Expand the map");
  const dialog = screen.getByRole("dialog", { name: "Reldo" });
  expect(within(dialog).getByText("Other ways")).toBeTruthy();
  expect(within(dialog).getByRole("group", { name: "Floor" })).toBeTruthy();
  expect(within(dialog).queryByRole("button", { name: "Expand the map" })).toBeNull();
  expect(dialog.contains(document.activeElement)).toBe(true);
  fireEvent.keyDown(document.activeElement!, { key: "Escape" });
  expect(screen.queryByRole("dialog")).toBeNull();
  expect(document.activeElement).toBe(screen.getByRole("button", { name: "Expand the map" }));
  expect(escaped).not.toHaveBeenCalled(); // or the side panel would close with it
  document.removeEventListener("keydown", escaped);
});
