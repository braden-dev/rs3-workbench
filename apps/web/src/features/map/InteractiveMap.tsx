import {
  useContext,
  useEffect,
  useLayoutEffect,
  useRef,
  useState,
  type KeyboardEvent,
  type PointerEvent,
  type ReactNode,
} from "react";
import { flushSync } from "react-dom";
import type { MapSpot, TravelOption } from "../../api/client";
import { Modal } from "../../ui/Modal";
import { Icon } from "../../ui/icons";
import type { Opening, Place } from "../wiki/links";
import { WikiReaderContext } from "../wiki/WikiLink";
import {
  BUILDING_ZOOM,
  describeWalk,
  FLOORS,
  framing,
  isInTown,
  isMap,
  isPlace,
  isSquare,
  landingOn,
  MAX_ZOOM,
  middleOf,
  MIN_ZOOM,
  originOf,
  panned,
  REGION_ZOOM,
  tilesIn,
  tileUrl,
  toScreen,
  zoomed,
  type Point,
  type Size,
  type View,
} from "./coords";
import "./map.css";

interface Props {
  spot: MapSpot;
  /** Of the map tiles. */
  version: string;
  /** Use the wiki frame’s zoom until the reader chooses a view. */
  initialZoom?: number;
  /** The teleport to show the way from. */
  option?: TravelOption;
  /** Whether somebody chose it, who will want to see it however far it is. */
  isPicked?: boolean;
  /** Whether to show that way at all, or only the place. */
  hasDirections?: boolean;
  /** Asks for it to be shown or not. `isRoute` is for the whole way, however far. */
  onDirections?: (isOn: boolean, isRoute?: boolean) => void;
  /** Other ways to choose from, next to the map once that has the room for it. */
  children?: ReactNode;
}

/** A map of the game to drag around, with a place on it and the way there from a teleport. */
export function InteractiveMap({ children, ...props }: Props) {
  const [isExpanded, setExpanded] = useState(false);
  const { spot, version } = props;
  const read = useContext(WikiReaderContext);
  if (!isMap(version, spot.map_id) || !isPlace(spot)) return null;
  // The reader takes the place of the panel that this is in, and can't be used behind a dialog. So
  // that is gone first, which also puts the focus where the reader will give it back to.
  const readInstead = (place: Place, opening: Opening) => {
    flushSync(() => setExpanded(false));
    read?.(place, opening);
  };
  return (
    <>
      <GameMap {...props} onExpand={() => setExpanded(true)} />
      {isExpanded && (
        <Modal title={spot.label} className="map-modal" onClose={() => setExpanded(false)}>
          <GameMap {...props} />
          <WikiReaderContext value={read && readInstead}>
            {children && <div className="map-side">{children}</div>}
          </WikiReaderContext>
        </Modal>
      )}
    </>
  );
}

/** Which way the map is framed by itself, until somebody moves it. */
type Framing = "building" | "route" | "region";

interface Shown {
  /** The place, and the way there, that all of this is for. */
  subject: string;
  framing: Framing;
  moved: View | null;
  floor: number;
}

const PAN_PX = 60;
/** One notch of a wheel, or a swipe over a touchpad, can send many events. */
const WHEEL_PAUSE_MS = 120;
/** Few hands hold still while they click. */
const DRAG_PX = 4;

/** `Meta` too, since `Ctrl` with a click asks for the menu on a Mac. */
const isZoomKeyHeld = (event: { ctrlKey: boolean; metaKey: boolean }) =>
  event.ctrlKey || event.metaKey;

function GameMap({
  spot,
  version,
  initialZoom,
  option,
  isPicked = false,
  hasDirections = true,
  onDirections,
  onExpand,
}: Props & {
  /** Offered by the small one, which leaves the wheel by itself to the panel it scrolls with. */
  onExpand?: () => void;
}) {
  const isLarge = !onExpand;
  const surface = useRef<HTMLDivElement>(null);
  const size = useSize(surface);
  const target = middleOf(spot);
  const known = landingOn(spot, option);
  const landing = hasDirections ? known : null;

  const start = {
    subject: JSON.stringify([
      ...[spot.map_id, spot.x, spot.y, spot.plane],
      // Without directions it makes no difference which way there would be.
      ...(hasDirections ? [option?.id, isPicked] : []),
    ]),
    framing: landing && option && (isPicked || isInTown(option)) ? "route" : "building",
    moved: initialZoom != null && Number.isInteger(initialZoom)
      && initialZoom >= MIN_ZOOM && initialZoom <= MAX_ZOOM
      ? { ...target, zoom: initialZoom } : null,
    floor: spot.plane,
  } satisfies Shown;
  const [state, setState] = useState<Shown>(start);
  // Another place, or another way there: framed anew.
  if (state.subject !== start.subject) setState(start);
  const { framing: framed, moved, floor } = state;
  const view = moved ?? viewOf(framed, target, landing, size);
  const move = (next: View) => setState((now) => ({ ...now, moved: next }));

  // Where it was taken hold of, and how it was then.
  const drag = useRef<{ x: number; y: number; view: View } | null>(null);
  const [isDragging, setDragging] = useState(false);
  /** Since the button last went down. Letting go of it is a click all the same. */
  const wasDragged = useRef(false);
  const letGo = () => {
    drag.current = null;
    setDragging(false);
  };
  const placeOf = (event: { clientX: number; clientY: number }): Point => {
    const box = surface.current!.getBoundingClientRect();
    return { x: event.clientX - box.left, y: event.clientY - box.top };
  };

  // Not with `onWheel`: React listens in a way that can't keep the page from scrolling.
  const onWheel = useRef<(event: WheelEvent) => void>(undefined);
  useLayoutEffect(() => {
    onWheel.current = (event) => {
      move(zoomed(view, event.deltaY < 0 ? 1 : -1, size, placeOf(event)));
    };
  });
  useEffect(() => {
    const element = surface.current;
    if (!element) return;
    let last = -Infinity;
    const listener = (event: WheelEvent) => {
      if (!isLarge && !isZoomKeyHeld(event)) return;
      event.preventDefault(); // with `Ctrl`, the browser would make the whole page larger
      if (event.deltaY === 0 || event.timeStamp - last < WHEEL_PAUSE_MS) return;
      last = event.timeStamp;
      onWheel.current?.(event);
    };
    element.addEventListener("wheel", listener, { passive: false });
    return () => element.removeEventListener("wheel", listener);
  }, [isLarge]);

  const onKeyDown = (event: KeyboardEvent) => {
    if (event.ctrlKey || event.metaKey || event.altKey) return;
    const next = {
      ArrowLeft: () => panned(view, PAN_PX, 0),
      ArrowRight: () => panned(view, -PAN_PX, 0),
      ArrowUp: () => panned(view, 0, PAN_PX),
      ArrowDown: () => panned(view, 0, -PAN_PX),
      "+": () => zoomed(view, 1, size),
      "=": () => zoomed(view, 1, size),
      "-": () => zoomed(view, -1, size),
    }[event.key];
    if (!next) return;
    event.preventDefault();
    move(next());
  };

  const origin = originOf(view, size);
  const pill = (kind: Framing, label: string) => (
    <button
      type="button"
      className="filter"
      aria-pressed={!moved && framed === kind}
      onClick={() => {
        if (kind === "route" && !hasDirections) onDirections?.(true, true);
        else setState((now) => ({ ...now, framing: kind, moved: null }));
      }}
    >
      {label}
    </button>
  );
  const hasFloors = isLarge || spot.plane > 0 || (landing && option?.coords?.plane);
  const walk = landing && option ? describeWalk(option) : null;
  return (
    <div className={isLarge ? "map map-large" : "map"}>
      <div
        ref={surface}
        className={isDragging ? "map-surface map-dragged" : "map-surface"}
        role="group"
        aria-label={`Map of ${spot.label}`}
        tabIndex={0}
        onKeyDown={onKeyDown}
        onPointerDown={(event: PointerEvent<HTMLDivElement>) => {
          if (event.button !== 0 || !event.isPrimary) return;
          event.currentTarget.setPointerCapture(event.pointerId);
          drag.current = { x: event.clientX, y: event.clientY, view };
          wasDragged.current = false;
          setDragging(true);
        }}
        onPointerMove={(event) => {
          if (!drag.current || !event.isPrimary) return;
          const { x, y, view: before } = drag.current;
          const [dx, dy] = [event.clientX - x, event.clientY - y];
          if (Math.hypot(dx, dy) > DRAG_PX) wasDragged.current = true;
          move(panned(before, dx, dy));
        }}
        onPointerUp={letGo}
        onPointerCancel={letGo}
        onClick={(event) => {
          if (wasDragged.current) return;
          if (isZoomKeyHeld(event)) move(zoomed(view, 1, size, placeOf(event)));
          else if (event.shiftKey) move(zoomed(view, -1, size, placeOf(event)));
        }}
        onDoubleClick={(event) => {
          // With a key held, each of the two clicks has been a step already.
          if (isZoomKeyHeld(event) || event.shiftKey) return;
          move(zoomed(view, 1, size, placeOf(event)));
        }}
      >
        <div
          className={view.zoom <= REGION_ZOOM ? "map-tiles map-tiles-far" : "map-tiles"}
          style={{ transform: `translate3d(${origin.x}px, ${origin.y}px, 0)` }}
        >
          {tilesIn(view, size).map((tile) => {
            const url = tileUrl(version, spot.map_id, floor, tile);
            return (
              url && (
                <img
                  key={url}
                  src={url}
                  alt=""
                  referrerPolicy="no-referrer"
                  decoding="async"
                  draggable={false}
                  style={{ left: tile.left, top: tile.top }}
                  // There are none for the sea, nor for the rock around a cave.
                  onError={(event) => (event.currentTarget.hidden = true)}
                />
              )
            );
          })}
        </div>
        <Overlay
          {...{ spot, view, size, landing }}
          option={option}
          isOnFloor={floor === spot.plane}
        />
      </div>
      <div className="map-views" role="group" aria-label="View">
        {pill("building", "Building")}
        {known ? pill("route", "Route") : pill("region", "Region")}
        {/* The small one has it right above. */}
        {isLarge && option && onDirections && (
          <button
            type="button"
            className="filter"
            aria-pressed={hasDirections}
            onClick={() => onDirections(!hasDirections)}
          >
            Directions
          </button>
        )}
      </div>
      <div className="map-zoom">
        {onExpand && (
          <button
            type="button"
            className="icon-button"
            aria-label="Expand the map"
            title="Expand"
            onClick={(event) => {
              event.currentTarget.focus(); // to come back to, which not every browser does
              onExpand();
            }}
          >
            <Icon name="expand" />
          </button>
        )}
        <button
          type="button"
          className="icon-button"
          aria-label="Zoom in"
          title="Zoom in (Ctrl+Click or Ctrl+Scroll)"
          disabled={view.zoom >= MAX_ZOOM}
          onClick={() => move(zoomed(view, 1, size))}
        >
          <Icon name="plus" />
        </button>
        <button
          type="button"
          className="icon-button"
          aria-label="Zoom out"
          title="Zoom out (Shift+Click or Ctrl+Scroll)"
          disabled={view.zoom <= MIN_ZOOM}
          onClick={() => move(zoomed(view, -1, size))}
        >
          <Icon name="minus" />
        </button>
      </div>
      {hasFloors && (
        <div className="map-floors" role="group" aria-label="Floor">
          {FLOORS.map((each) => (
            <button
              key={each}
              type="button"
              className="filter"
              aria-label={`Floor ${each}`}
              aria-pressed={each === floor}
              onClick={() => setState((now) => ({ ...now, floor: each }))}
            >
              F{each}
            </button>
          ))}
        </div>
      )}
      {walk && <p className="map-walk">{walk}</p>}
    </div>
  );
}

function viewOf(framed: Framing, target: Point, landing: Point | null, size: Size): View {
  if (framed === "route" && landing) return framing(landing, target, size);
  return { ...target, zoom: framed === "building" ? BUILDING_ZOOM : REGION_ZOOM };
}

const isMark = (point: [number, number]) =>
  Array.isArray(point) && isSquare({ x: point[0], y: point[1] });

/** What the wiki marks there, the way to it, and the names of both ends. */
function Overlay({ spot, view, size, landing, option, isOnFloor }: {
  spot: MapSpot;
  view: View;
  size: Size;
  landing: Point | null;
  option?: TravelOption;
  /** Or it is above or below the one on view. */
  isOnFloor: boolean;
}) {
  const place = (at: Point) => toScreen(at, view, size);
  const to = place(middleOf(spot));
  const from = landing && place(landing);
  const way = from && Math.hypot(to.x - from.x, to.y - from.y);
  return (
    <svg className="map-overlay" width={size.width} height={size.height} aria-hidden="true">
      <g className={isOnFloor ? undefined : "map-elsewhere"}>
        {spot.polygons.filter((ring) => ring.every(isMark)).map((ring, index) => (
          <polygon
            key={index}
            className="map-area"
            points={ring.map(([x, y]) => Object.values(place({ x, y })).join()).join(" ")}
          />
        ))}
        {spot.points.filter(isMark).map(([x, y], index) => {
          const at = place(middleOf({ x, y }));
          return <circle key={index} className="map-point" cx={at.x} cy={at.y} r="4" />;
        })}
      </g>
      {from && way! > 24 && (
        <>
          <line className="map-route-ground" x1={from.x} y1={from.y} x2={to.x} y2={to.y} />
          <line className="map-route" x1={from.x} y1={from.y} x2={to.x} y2={to.y} />
          <path
            className="map-arrow"
            d="M-5-6 6 0-5 6Z"
            transform={`translate(${(from.x + to.x) / 2} ${(from.y + to.y) / 2}) rotate(${
              (Math.atan2(to.y - from.y, to.x - from.x) * 180) / Math.PI
            })`}
          />
        </>
      )}
      {from && option && (
        <Pin at={from} kind="teleport" label={option.name} size={size} isAbove={from.y < to.y} />
      )}
      <Pin
        at={to}
        kind="target"
        label={spot.label}
        size={size}
        isAbove={!from || from.y >= to.y}
      />
    </svg>
  );
}

/** Its name is on the side where the way to the other one isn't. */
function Pin({ at, kind, label, size, isAbove }: {
  at: Point;
  kind: "teleport" | "target";
  label: string;
  size: Size;
  isAbove: boolean;
}) {
  // Near an edge the name goes the other way, so that it can still be read.
  const side = at.x < size.width * 0.3 ? "start" : at.x > size.width * 0.7 ? "end" : "middle";
  return (
    <g className={`map-pin map-pin-${kind}`} transform={`translate(${at.x} ${at.y})`}>
      <path d="M0 0c-5-6-8-9.500-8-14a8 8 0 1 1 16 0c0 4.500-3 8-8 14Z" />
      <circle cy="-14" r="3" />
      <text
        x={side === "start" ? -8 : side === "end" ? 8 : 0}
        y={isAbove ? -28 : 16}
        textAnchor={side}
      >
        {label}
      </text>
    </g>
  );
}

/** Until it has been laid out, about as large as it is in the side panel. */
const USUAL_SIZE: Size = { width: 320, height: 215 };

function useSize(ref: { current: HTMLElement | null }): Size {
  const [size, setSize] = useState(USUAL_SIZE);
  useLayoutEffect(() => {
    const element = ref.current;
    if (!element) return;
    const measure = () => {
      const { clientWidth: width, clientHeight: height } = element;
      if (width === 0 || height === 0) return; // it is out of sight
      setSize((now) => (now.width === width && now.height === height ? now : { width, height }));
    };
    measure();
    const observer = new ResizeObserver(measure);
    observer.observe(element);
    return () => observer.disconnect();
  }, [ref]);
  return size;
}
