import {
  useRef,
  useState,
  type CSSProperties,
  type KeyboardEvent,
  type PointerEvent,
  type ReactNode,
} from "react";
import { useWiki, WikiReader } from "./WikiReader";

const KEY = "rs3wb.wikiShare";
/** How much of the width the wiki has, in percent. Beyond these, one of the two is of no use. */
const MIN_SHARE = 30;
const MAX_SHARE = 62;
const DEFAULT_SHARE = 46;
const STEP = 2;

const clamp = (share: number) => Math.max(MIN_SHARE, Math.min(MAX_SHARE, Math.round(share)));

function savedShare(): number {
  const saved = Number(localStorage.getItem(KEY) ?? DEFAULT_SHARE);
  return Number.isFinite(saved) ? clamp(saved) : DEFAULT_SHARE;
}

/**
 * The work, with next to it either its side panel or the wiki. How wide that is stays in here, so
 * that dragging renders neither of the others again.
 */
export function WikiSplit({ children }: { children: ReactNode }) {
  const { isDocked } = useWiki();
  const [share, setShare] = useState(savedShare);
  const workspace = useRef<HTMLDivElement>(null);
  const resize = (next: number) => {
    setShare(clamp(next));
    localStorage.setItem(KEY, String(clamp(next)));
  };
  const resizeTo = (x: number) => {
    const { right, width } = workspace.current!.getBoundingClientRect();
    if (width > 0) resize(((right - x) / width) * 100);
  };
  return (
    <div
      ref={workspace}
      className={isDocked ? "workspace workspace-wiki" : "workspace"}
      style={isDocked ? ({ "--wiki-share": `${share}%` } as CSSProperties) : undefined}
    >
      {children}
      {isDocked && (
        <>
          <Handle share={share} onResize={resize} onDrag={resizeTo} />
          <WikiReader />
        </>
      )}
    </div>
  );
}

function Handle({ share, onResize, onDrag }: {
  share: number;
  onResize: (share: number) => void;
  onDrag: (x: number) => void;
}) {
  const isDragged = useRef(false);
  const letGo = () => {
    isDragged.current = false;
  };
  const onKeyDown = (event: KeyboardEvent) => {
    // The arrows move the line, and with it the edge of the wiki.
    const next: Record<string, number> = {
      ArrowLeft: share + STEP,
      ArrowRight: share - STEP,
      Home: MIN_SHARE,
      End: MAX_SHARE,
    };
    if (next[event.key] === undefined) return;
    event.preventDefault();
    onResize(next[event.key]!);
  };
  return (
    <div
      className="wiki-handle"
      role="separator"
      tabIndex={0}
      aria-orientation="vertical"
      aria-label="Width of the wiki"
      aria-valuenow={share}
      aria-valuemin={MIN_SHARE}
      aria-valuemax={MAX_SHARE}
      title="Drag to resize. Double-click to reset"
      onKeyDown={onKeyDown}
      onDoubleClick={() => onResize(DEFAULT_SHARE)}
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
