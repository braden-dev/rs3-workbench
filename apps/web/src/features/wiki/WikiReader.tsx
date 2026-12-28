import {
  memo,
  useCallback,
  useEffect,
  useLayoutEffect,
  useRef,
  useState,
  type MouseEvent,
  type ReactNode,
} from "react";
import type { WikiArticle } from "../../api/client";
import { useWikiArticle } from "../../api/hooks";
import { desktop, isDesktop } from "../../desktop/bridge";
import { useNotify } from "../../state/toasts";
import { useWorkspace } from "../../state/workspace";
import { Pending } from "../../ui/bits";
import { formatAgo, useNow } from "../../ui/format";
import { Icon } from "../../ui/icons";
import { isOnWiki, isPlainClick, wikiUrl, type Place } from "./links";
import { ID_PREFIX, sanitise } from "./sanitise";
import { WikiReaderContext } from "./WikiLink";
import "./wiki.css";

const MAX_TRAIL = 50;

/** Where the reader has been, and which of those is on screen. */
interface Trail {
  places: Place[];
  index: number;
}

/**
 * Lets every `WikiLink` below open its article in the app. The reader covers the side panel, so
 * the run stays in reach next to it. On narrow screens it covers everything.
 */
export function WikiReaderProvider({ children }: { children: ReactNode }) {
  const { isNarrow } = useWorkspace();
  const [trail, setTrail] = useState<Trail | null>(null);
  const read = useCallback(
    (place: Place) =>
      setTrail((trail) => {
        const places = trail ? trail.places.slice(0, trail.index + 1) : [];
        const next = [...places, place].slice(-MAX_TRAIL);
        return { places: next, index: next.length - 1 };
      }),
    [],
  );
  const move = useCallback(
    (by: number) => setTrail((trail) => trail && { ...trail, index: trail.index + by }),
    [],
  );
  const close = useCallback(() => setTrail(null), []);
  return (
    <WikiReaderContext value={read}>
      <div className="wiki-behind" inert={isNarrow && trail !== null}>
        {children}
      </div>
      {trail && (
        <Reader trail={trail} isModal={isNarrow} onRead={read} onMove={move} onClose={close} />
      )}
    </WikiReaderContext>
  );
}

interface ReaderProps {
  trail: Trail;
  isModal: boolean;
  onRead: (place: Place) => void;
  onMove: (by: number) => void;
  onClose: () => void;
}

function Reader({ trail, isModal, onRead, onMove, onClose }: ReaderProps) {
  const place = trail.places[trail.index]!;
  const { data: article, error, refetch } = useWikiArticle(place.page);
  const panel = useRef<HTMLElement>(null);
  const scroller = useRef<HTMLDivElement>(null);
  const scrolledTo = useRef(new WeakMap<Place, number>());
  const [isListOpen, setListOpen] = useState(false);
  const title = article?.title ?? place.page;

  // Given back when it closes, unless it is being used elsewhere by then.
  const [opener] = useState(() => document.activeElement);
  useEffect(() => {
    panel.current?.focus();
    return () => {
      const isLost = !document.activeElement || document.activeElement === document.body;
      if (isLost && opener instanceof HTMLElement && opener.isConnected) opener.focus();
    };
  }, [opener]);

  useEffect(() => {
    // Before the side panel hears of it, which would close as well.
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key !== "Escape") return;
      event.stopPropagation();
      if (isListOpen) setListOpen(false);
      else onClose();
    };
    window.addEventListener("keydown", onKeyDown, true);
    return () => window.removeEventListener("keydown", onKeyDown, true);
  }, [isListOpen, onClose]);

  const jumpTo = useCallback((anchor: string, behavior: ScrollBehavior) => {
    const heading = document.getElementById(ID_PREFIX + anchor);
    if (heading && scroller.current?.contains(heading)) {
      heading.scrollIntoView?.({ behavior, block: "start" });
    }
  }, []);

  // Back where it was left, or else at the heading that was asked for.
  const html = article?.html;
  useLayoutEffect(() => {
    if (!html || !scroller.current) return;
    const before = scrolledTo.current.get(place);
    scroller.current.scrollTop = before ?? 0;
    if (before === undefined && place.anchor) jumpTo(place.anchor, "auto");
  }, [place, html, jumpTo]);

  const move = (by: number) => {
    setListOpen(false);
    onMove(by);
  };
  return (
    <section
      ref={panel}
      tabIndex={-1}
      role="dialog"
      aria-modal={isModal || undefined}
      aria-label={`${title}, on the RuneScape Wiki`}
      className="wiki-reader"
    >
      <header className="wiki-bar">
        <button
          type="button"
          className="icon-button quiet"
          aria-label="Back"
          title="Back"
          disabled={trail.index === 0}
          onClick={() => move(-1)}
        >
          <Icon name="arrow-left" />
        </button>
        <button
          type="button"
          className="icon-button quiet"
          aria-label="Forward"
          title="Forward"
          disabled={trail.index === trail.places.length - 1}
          onClick={() => move(1)}
        >
          <Icon name="arrow-right" />
        </button>
        <h2 title={title}>{title}</h2>
        {article && article.sections.length > 0 && (
          <button
            type="button"
            aria-expanded={isListOpen}
            onClick={() => setListOpen((isOpen) => !isOpen)}
          >
            <Icon name="list" />
            <span className="wiki-bar-label">Contents</span>
          </button>
        )}
        <LiveLink url={wikiUrl(article?.page ?? place.page, place.anchor)} />
        <button
          type="button"
          className="icon-button quiet"
          aria-label="Close the wiki"
          title="Close (Esc)"
          onClick={onClose}
        >
          <Icon name="x" />
        </button>
        {article && isListOpen && (
          <Contents
            sections={article.sections}
            onChoose={(anchor) => {
              setListOpen(false);
              const isCalm = window.matchMedia?.("(prefers-reduced-motion: reduce)").matches;
              jumpTo(anchor, isCalm ? "auto" : "smooth");
            }}
          />
        )}
      </header>
      <div
        ref={scroller}
        className="wiki-scroller"
        onScroll={(event) => {
          if (html) scrolledTo.current.set(place, event.currentTarget.scrollTop);
        }}
      >
        {article ? (
          <>
            <Article html={article.html} onRead={onRead} />
            <Source article={article} />
          </>
        ) : (
          <Pending error={error} onRetry={() => void refetch()} />
        )}
      </div>
    </section>
  );
}

function Contents({ sections, onChoose }: {
  sections: WikiArticle["sections"];
  onChoose: (anchor: string) => void;
}) {
  return (
    <nav className="wiki-contents" aria-label="Contents">
      <ol>
        {sections.map((section) => (
          <li key={section.anchor} data-level={Math.min(section.level, 4)}>
            <button type="button" className="quiet" onClick={() => onChoose(section.anchor)}>
              {section.line}
            </button>
          </li>
        ))}
      </ol>
    </nav>
  );
}

/** The page itself. In the desktop app too that's a window of its own and not the browser. */
function LiveLink({ url }: { url: string }) {
  const notify = useNotify();
  return (
    <a
      className="wiki-live"
      href={url}
      target="_blank"
      rel="noreferrer"
      title="Open this page on runescape.wiki"
      onClick={(event) => {
        if (!isDesktop || !isPlainClick(event)) return;
        event.preventDefault();
        desktop.openWikiWindow(url).catch(notify);
      }}
    >
      <Icon name="external-link" />
      <span className="wiki-bar-label">Live wiki</span>
    </a>
  );
}

/** Only what `sanitise` made is ever put in here, node by node and never as HTML. Links to other
 * articles say so in `data-wiki-page`, and open here. */
const Article = memo(function Article({ html, onRead }: {
  html: string;
  onRead: (place: Place) => void;
}) {
  const notify = useNotify();
  const content = useRef<HTMLElement>(null);
  // Before the reader looks for the heading to scroll to, which a parent's effect does later.
  useLayoutEffect(() => content.current?.replaceChildren(sanitise(html)), [html]);
  const followLink = (event: MouseEvent) => {
    const link = event.target instanceof Element && event.target.closest("a");
    if (!link || !isPlainClick(event)) return;
    const { wikiPage, wikiAnchor } = link.dataset;
    if (wikiPage) {
      event.preventDefault();
      onRead({ page: wikiPage, ...(wikiAnchor && { anchor: wikiAnchor }) });
    } else if (isDesktop && isOnWiki(link.href)) {
      event.preventDefault(); // a page's history, say
      desktop.openWikiWindow(link.href).catch(notify);
    }
  };
  return <article ref={content} className="wiki-article" onClick={followLink} />;
});

function Source({ article }: { article: WikiArticle }) {
  const now = useNow(60_000);
  return (
    <footer className="wiki-source muted">
      From the RuneScape Wiki, CC BY-NC-SA 3.0. Fetched {formatAgo(article.fetched_at, now)}.
    </footer>
  );
}
