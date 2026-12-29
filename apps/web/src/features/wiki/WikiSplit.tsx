import {
  useRef,
  useState,
  useSyncExternalStore,
  type CSSProperties,
  type KeyboardEvent,
  type PointerEvent,
  type ReactNode,
} from "react";
import { useWorkspace } from "../../state/workspace";
import { useWiki, WikiReader } from "./WikiReader";

/** How much of the width the wiki has, in percent. Beyond these, one of the two is of no use. */
const WIKI = { key: "rs3wb.wikiShare", min: 30, max: 62, usual: 46, step: 2 };
/** How wide the side panel is, in rem as everything in it. A large screen has room for more. */
const ASIDE = { key: "rs3wb.asideWidth", min: 20, step: 2 };
const ASIDE_MAX_SHARE = 0.52;

const clamp = (value: number, { min, max }: { min: number; max: number }) =>
  Math.max(min, Math.min(max, value));
/** Fine enough for the edge to stay under the pointer. */
const toTenth = (rem: number) => Math.round(rem * 10) / 10;

function saved(key: string): number | null {
  const value = localStorage.getItem(key);
  return value !== null && Number.isFinite(Number(value)) ? Number(value) : null;
}

const watchSize = (listener: () => void) => {
  window.addEventListener("resize", listener);
  return () => window.removeEventListener("resize", listener);
};
const remPx = () => parseFloat(getComputedStyle(document.documentElement).fontSize) || 16;
const readWidth = () => window.innerWidth / remPx();

/**
 * The work, with next to it either its side panel or the wiki, and a line between them to drag.
 * Without either it has all of the width.
 * How wide they are stays in here, so that dragging renders neither of them again.
 */
export function WikiSplit({ children, aside }: { children: ReactNode; aside?: ReactNode }) {
  const { isDocked } = useWiki();
  const { isNarrow, isChatExpanded, isAsideCollapsed } = useWorkspace();
  const [share, setShare] = useState(() => saved(WIKI.key));
  const [asideWidth, setAsideWidth] = useState(() => saved(ASIDE.key));
  const windowWidth = useSyncExternalStore(watchSize, readWidth);
  const workspace = useRef<HTMLDivElement>(null);

  const limits = { ...ASIDE, max: Math.max(ASIDE.min, toTenth(windowWidth * ASIDE_MAX_SHARE)) };
  // What was chosen on a larger screen is kept for when it is back there.
  const usual = toTenth(clamp(asideWidth ?? Math.min(windowWidth * 0.34, 23.5), limits));
  const width = isChatExpanded ? limits.max : usual;
  const wikiShare = Math.round(clamp(share ?? WIKI.usual, WIKI));

  const resizeWiki = (next: number | null) => {
    const value = next === null ? null : Math.round(clamp(next, WIKI));
    setShare(value);
    save(WIKI.key, value);
  };
  const resizeAside = (next: number | null) => {
    const value = next === null ? null : toTenth(clamp(next, limits));
    setAsideWidth(value);
    save(ASIDE.key, value);
  };
  const box = () => workspace.current!.getBoundingClientRect();
  const layout = isDocked ? "workspace-wiki" : isAsideCollapsed ? "workspace-alone" : "";
  const style = isDocked ? { "--wiki-share": `${wikiShare}%` } : { "--aside-width": `${width}rem` };
  return (
    <div
      ref={workspace}
      className={`workspace ${layout}`.trim()}
      style={style as CSSProperties}
    >
      {children}
      {isDocked ? (
        <Handle
          key="wiki"
          label="Width of the wiki"
          limits={WIKI}
          value={wikiShare}
          onResize={resizeWiki}
          onDrag={(x) => {
            const { right, width } = box();
            if (width > 0) resizeWiki(((right - x) / width) * 100);
          }}
        />
      ) : (
        aside &&
        !isNarrow &&
        !isAsideCollapsed &&
        !isChatExpanded && (
          <Handle
            key="aside"
            label="Width of the side panel"
            limits={limits}
            value={width}
            onResize={resizeAside}
            onDrag={(x) => resizeAside((box().right - x) / remPx())}
          />
        )
      )}
      {aside}
      {isDocked && <WikiReader />}
    </div>
  );
}

function save(key: string, value: number | null) {
  if (value === null) localStorage.removeItem(key);
  else localStorage.setItem(key, String(value));
}

/** The line in front of what it resizes. Null is as wide as that usually is. */
function Handle({ label, limits, value, onResize, onDrag }: {
  label: string;
  limits: { min: number; max: number; step: number };
  value: number;
  onResize: (value: number | null) => void;
  onDrag: (x: number) => void;
}) {
  const isDragged = useRef(false);
  const letGo = () => {
    isDragged.current = false;
  };
  const onKeyDown = (event: KeyboardEvent) => {
    // The arrows move the line, and with it the edge of what is behind it.
    const next: Record<string, number> = {
      ArrowLeft: value + limits.step,
      ArrowRight: value - limits.step,
      Home: limits.min,
      End: limits.max,
    };
    if (next[event.key] === undefined) return;
    event.preventDefault();
    onResize(next[event.key]!);
  };
  return (
    <div
      className="split-handle"
      role="separator"
      tabIndex={0}
      aria-orientation="vertical"
      aria-label={label}
      aria-valuenow={value}
      aria-valuemin={limits.min}
      aria-valuemax={limits.max}
      title="Drag to resize. Double-click to reset"
      onKeyDown={onKeyDown}
      onDoubleClick={() => onResize(null)}
      onPointerDown={(event: PointerEvent) => {
        if (event.button !== 0) return;
        isDragged.current = true;
        event.currentTarget.setPointerCapture(event.pointerId);
      }}
      onPointerMove={(event) => {
        if (isDragged.current) onDrag(event.clientX);
      }}
      onPointerUp={letGo}
      onPointerCancel={letGo}
    />
  );
}
