import type { MapSpot, TravelOption } from "../../api/client";

/** The wiki cuts its maps into squares of this many pixels, at each of these zooms. */
export const TILE_PX = 256;
const TILES = "https://maps.runescape.wiki/rs/versions";
const PICTURES = "https://runescape.wiki/images/";
/** More than fit across any screen. */
const MAX_TILES_ACROSS = 32;
export const MIN_ZOOM = -2;
export const MAX_ZOOM = 3;
/** Close enough to see a building, and far enough to see the ones around it. */
export const BUILDING_ZOOM = 2;
export const REGION_ZOOM = 0;
export const FLOORS = [0, 1, 2, 3] as const;

/** A town and what is around it. From further away, the building itself says more at first. */
const CITY_TILES = 220;
/** What is left free around a route, for its pins and their names. */
const MARGIN = { x: 48, y: 44 };

/** What is in the middle of the map, in squares of the game, of which y goes up to the north. */
export interface View {
  x: number;
  y: number;
  zoom: number;
}

export interface Size {
  width: number;
  height: number;
}

export interface Point {
  x: number;
  y: number;
}

/** Pixels for each square of the game: 1 at zoom 0, and 8 at zoom 3. */
export const scaleAt = (zoom: number) => 2 ** zoom;

/** Nothing in the game is further out than this. */
const MAX_COORD = 20_000;

const isWhole = (value: number, min: number, max: number) =>
  Number.isInteger(value) && value >= min && value <= max;

/** Which neither NaN nor Infinity is. */
const isCoord = (value: unknown) =>
  typeof value === "number" && value >= 0 && value <= MAX_COORD;

/** Whether there can be such a square. The server sees to that too, but it can be another one. */
export const isSquare = ({ x, y }: Point) => isCoord(x) && isCoord(y);

/** The same with a floor: whatever isn't one is never drawn, or measured. */
export const isPlace = (at: Point & { plane: number }) => isSquare(at) && isWhole(at.plane, 0, 3);

/** Whether there can be any tiles of it. All of this comes from pages that anyone can edit. */
export function isMap(version: string, mapId: number): boolean {
  return /^\d{4}-\d{2}-\d{2}$/.test(version) && isWhole(mapId, -1, 99_999);
}

export function tileUrl(
  version: string,
  mapId: number,
  plane: number,
  { zoom, tx, ty }: { zoom: number; tx: number; ty: number },
): string | null {
  const isTile =
    isMap(version, mapId) &&
    isWhole(plane, 0, 3) &&
    isWhole(zoom, MIN_ZOOM, MAX_ZOOM) &&
    isWhole(tx, 0, 9999) &&
    isWhole(ty, 0, 9999);
  return isTile
    ? `${TILES}/${version}/map_icon_squares/${mapId}/${zoom}/${plane}_${tx}_${ty}.png`
    : null;
}

/** Only the wiki's own pictures, and only at the address that they seem to be at. */
export function pictureUrl(url: string | null | undefined): string | null {
  if (!url?.startsWith(PICTURES) || /[\p{Cc}\s\\]/u.test(url)) return null;
  const [path = ""] = url.slice(PICTURES.length).split(/[?#]/);
  try {
    const names = decodeURIComponent(path).split(/[/\\]/);
    return names.some((name) => ["", ".", ".."].includes(name)) ? null : new URL(url).href;
  } catch {
    return null; // not percent-encoded as it should be
  }
}

/** Where the game's own origin is on screen. In whole pixels, or every tile would be a blur. */
export function originOf(view: View, size: Size): Point {
  const scale = scaleAt(view.zoom);
  return {
    x: Math.round(size.width / 2 - view.x * scale),
    y: Math.round(size.height / 2 + view.y * scale),
  };
}

export function toScreen(at: Point, view: View, size: Size): Point {
  const origin = originOf(view, size);
  const scale = scaleAt(view.zoom);
  return { x: origin.x + at.x * scale, y: origin.y - at.y * scale };
}

export interface Tile {
  zoom: number;
  tx: number;
  ty: number;
  /** From the game's origin, in pixels: a tile's top is its northern edge. */
  left: number;
  top: number;
}

/** Those that are in view, at least in part. */
export function tilesIn(view: View, size: Size): Tile[] {
  const { zoom } = view;
  const origin = originOf(view, size);
  const first = {
    x: Math.floor(-origin.x / TILE_PX),
    y: Math.floor((origin.y - size.height) / TILE_PX),
  };
  const last = {
    x: Math.ceil((size.width - origin.x) / TILE_PX) - 1,
    y: Math.ceil(origin.y / TILE_PX) - 1,
  };
  // So far out that adding one makes no difference, counting would never end.
  if (![first.x, first.y, last.x, last.y].every(Number.isSafeInteger)) return [];
  const west = Math.max(first.x, 0);
  const south = Math.max(first.y, 0);
  const east = Math.min(last.x, west + MAX_TILES_ACROSS - 1);
  const north = Math.min(last.y, south + MAX_TILES_ACROSS - 1);
  const tiles: Tile[] = [];
  for (let ty = north; ty >= south; ty--) {
    for (let tx = west; tx <= east; tx++) {
      tiles.push({ zoom, tx, ty, left: tx * TILE_PX, top: -(ty + 1) * TILE_PX });
    }
  }
  return tiles;
}

/** After the map was dragged by so many pixels. */
export function panned(view: View, dx: number, dy: number): View {
  const scale = scaleAt(view.zoom);
  return { ...view, x: view.x - dx / scale, y: view.y + dy / scale };
}

/** Closer or further by so many steps, with what is at this place on screen staying there. */
export function zoomed(view: View, by: number, size: Size, at?: Point): View {
  const zoom = Math.min(MAX_ZOOM, Math.max(MIN_ZOOM, view.zoom + by));
  const dx = (at?.x ?? size.width / 2) - size.width / 2;
  const dy = (at?.y ?? size.height / 2) - size.height / 2;
  const change = 1 / scaleAt(view.zoom) - 1 / scaleAt(zoom);
  return { x: view.x + dx * change, y: view.y - dy * change, zoom };
}

/** The middle of a square, not its south-western corner. */
export const middleOf = ({ x, y }: Point): Point => ({ x: x + 0.5, y: y + 0.5 });

/** As close as shows both. If nothing does, what matters is the place to get to. */
export function framing(from: Point, to: Point, size: Size): View {
  const wide = Math.abs(from.x - to.x);
  const high = Math.abs(from.y - to.y);
  for (let zoom = BUILDING_ZOOM; zoom >= MIN_ZOOM; zoom--) {
    const scale = scaleAt(zoom);
    if (wide * scale <= size.width - 2 * MARGIN.x && high * scale <= size.height - 2 * MARGIN.y) {
      return { x: (from.x + to.x) / 2, y: (from.y + to.y) / 2, zoom };
    }
  }
  return { ...to, zoom: MIN_ZOOM };
}

/** Where a teleport leads on the map of this spot. Null if that isn't on it, or not known. */
export function landingOn(spot: MapSpot, option: TravelOption | undefined): Point | null {
  // A server from before 0.3 says nothing of either.
  if (!option?.coords || option.distance_tiles == null || !isPlace(option.coords)) return null;
  return option.coords.map_id === spot.map_id ? middleOf(option.coords) : null;
}

export const isInTown = (option: TravelOption) => (option.distance_tiles ?? Infinity) <= CITY_TILES;

/** "119 tiles N (~36s)": which way to run from there, how far, and for how long. */
export function describeWalk(option: TravelOption): string | null {
  const { distance_tiles: tiles, direction, walk_seconds: seconds } = option;
  if (tiles == null) return null;
  if (direction === "here") return "right there";
  const walk = `${tiles} tiles ${direction ?? "away"}`;
  if (seconds == null) return walk;
  return `${walk} (~${seconds < 100 ? `${seconds}s` : `${Math.round(seconds / 60)} min`})`;
}
