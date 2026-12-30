import { SaveToNote } from "../notes/SaveToNote";
import {
  createContext,
  memo,
  useCallback,
  useContext,
  useEffect,
  useId,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
  type MouseEvent,
  type ReactNode,
  type RefObject,
} from "react";
import { createPortal } from "react-dom";
import { InteractiveMap } from "../map/InteractiveMap";
import type { WikiArticle } from "../../api/client";
import { useWikiArticle } from "../../api/hooks";
import { desktop, isDesktop } from "../../desktop/bridge";
import { useNotify } from "../../state/toasts";
import { useWorkspace } from "../../state/workspace";
import { Pending } from "../../ui/bits";
import { formatAgo, useNow } from "../../ui/format";
import { Icon } from "../../ui/icons";
import { useAssistant } from "../chat/enabled";
import {
  isOnWiki,
  isPlainClick,
  keepFromScrolling,
  openingOf,
  wikiUrl,
  type Opening,
  type Place,
} from "./links";
import { ID_PREFIX, sanitise } from "./sanitise";
import {
  activeTab,
  MAX_TABS,
  placeOf,
  type TabAction,
  type WikiTab,
  type WikiTabs,
} from "./tabs";
import { watchTables } from "./tables";
import { WikiSearch } from "./WikiSearch";
import { WikiReaderContext } from "./WikiLink";
import { tabId, WikiTabStrip } from "./WikiTabStrip";
import "./wiki.css";

interface WikiState extends WikiTabs {
  /** Undefined when nothing is open. */
  active: WikiTab | undefined;
  change: (action: TabAction) => void;
  read: (place: Place, opening: Opening) => void;
  /** Beside the work, in the place of the side panel. Otherwise, if on screen, it covers all. */
  isDocked: boolean;
  /** Brings back what is open. */
  show: () => void;
  /** Puts it out of sight. The tabs stay as they are. */
  hide: () => void;
  /** Return the full width to the workspace without closing tabs. */
  minimize: () => void;
  /** Switch to Lookup or Ask AI, keeping the tabs. */
  showAside: () => void;
  /** What the reader is in, wherever that is by now. */
  panel: RefObject<HTMLElement | null>;
  /** Whether the focus was in a reader as it went, for the one that takes its place. */
  hadFocus: RefObject<boolean>;
  /** How far down each place was left. */
  scrolledTo: WeakMap<Place, number>;
}

const WikiStateContext = createContext<WikiState | null>(null);

export function useWiki(): WikiState {
  const state = useContext(WikiStateContext);
  if (!state) throw new Error("useWiki needs a WikiReaderProvider");
  return state;
}

/**
 * Keeps the articles that are open, and lets every `WikiLink` below open more. On wide screens
 * `WikiSplit` shows them beside the work. On narrow ones they cover everything, from here.
 */
export function WikiReaderProvider({ children }: { children: ReactNode }) {
  const { isNarrow, isWikiShown, setWikiShown, setAsideOpen } = useWorkspace();
  const notify = useNotify();
  const { wikiTabs: state, changeWikiTabs: change } = useWorkspace();
  const [scrolledTo] = useState(() => new WeakMap<Place, number>());
  const panel = useRef<HTMLElement>(null);
  const hadFocus = useRef(false);
  const opener = useRef<Element | null>(null);
  const active = activeTab(state);
  const isOpen = isWikiShown;
  const isModal = isOpen && isNarrow;
  const isFull = state.tabs.length >= MAX_TABS;

  const show = useCallback(() => {
    opener.current = document.activeElement;
    setWikiShown(true);
  }, [setWikiShown]);
  const hide = useCallback(() => setWikiShown(false), [setWikiShown]);
  const minimize = useCallback(() => {
    // A scroll event may still be waiting for the next frame when the reader unmounts.
    const scroller = panel.current?.querySelector(".wiki-scroller");
    if (active && scroller?.querySelector(".wiki-article")) {
      scrolledTo.set(placeOf(active), scroller.scrollTop);
    }
    // If a drawer is underneath the modal, its own Wiki button gets focus instead.
    opener.current = document.querySelector(".topbar:not([inert]) .wiki-toggle");
    hide();
    if (!isNarrow) setAsideOpen(false);
  }, [active, scrolledTo, hide, isNarrow, setAsideOpen]);
  const showAside = useCallback(() => {
    opener.current = null; // going on from there, not from the link that was followed
    setWikiShown(false);
    setAsideOpen(true);
  }, [setWikiShown, setAsideOpen]);
  const read = useCallback(
    (place: Place, opening: Opening) => {
      if (opening === "here") change({ type: "read", place });
      else if (isFull) notify(`${MAX_TABS} wiki tabs are open already. Close one to open another.`);
      else change({ type: "open", place, isActive: !isOpen });
      if (!isOpen) show();
    },
    [isFull, isOpen, notify, show],
  );

  // Given back when it goes, unless it is being used elsewhere by then.
  useEffect(() => {
    if (!isOpen) return;
    const search = panel.current?.querySelector<HTMLElement>(".wiki-search input");
    (panel.current?.querySelector(".wiki-home") ? search : panel.current)?.focus({ preventScroll: true });
    return () => {
      const names = [".wiki-reopen", ".aside-toggle", ".aside-restore"];
      const others = names.map((name) => document.querySelector(name));
      const targets = [opener.current, ...others];
      for (const target of targets) {
        if (document.activeElement && document.activeElement !== document.body) return;
        if (target instanceof HTMLElement) target.focus({ preventScroll: true });
      }
    };
  }, [isOpen]);

  const value = useMemo(
    () => ({
      ...state,
      active,
      change,
      read,
      isDocked: isOpen && !isNarrow,
      show,
      hide,
      minimize,
      showAside,
      panel,
      hadFocus,
      scrolledTo,
    }),
    [state, active, read, isOpen, isNarrow, show, hide, minimize, showAside, scrolledTo],
  );
  return (
    <WikiReaderContext value={read}>
      <WikiStateContext value={value}>
        <div className="wiki-behind" inert={isModal}>
          {children}
        </div>
        {isModal && <WikiReader isModal />}
      </WikiStateContext>
    </WikiReaderContext>
  );
}

/** The open articles, of which one is on screen. */
export function WikiReader({ isModal = false }: { isModal?: boolean }) {
  const { active } = useWiki();
  return <Reader tab={active} isModal={isModal} />;
}

const HOME: Place = { page: "" };

function Reader({ tab, isModal }: { tab: WikiTab | undefined; isModal: boolean }) {
  const { tabs, activeId, change, read, hide, minimize, showAside, panel, hadFocus, scrolledTo } = useWiki();
  const [isAssistantOn] = useAssistant();
  const place = tab ? placeOf(tab) : HOME;
  const { data: article, error, refetch } = useWikiArticle(place.page);
  const panelId = useId();
  const scroller = useRef<HTMLDivElement>(null);
  const title = tab ? article?.title ?? place.page : "RuneScape Wiki";
  const hasStrip = tabs.length > 1;
  // By place, so that it is closed again wherever one goes from here.
  const [listedPlace, setListedPlace] = useState<Place | null>(null);
  const isListOpen = listedPlace === place;
  const listToggle = useRef<HTMLButtonElement>(null);

  const holdFocus = useCallback(() => panel.current?.focus({ preventScroll: true }), [panel]);

  // A window that is resized puts it somewhere else, which makes a new one.
  useLayoutEffect(() => {
    const element = panel.current;
    if (hadFocus.current || isModal) holdFocus();
    return () => {
      hadFocus.current = element?.contains(document.activeElement) ?? false;
    };
  }, [isModal, panel, hadFocus, holdFocus]);

  // Whoever closes a tab goes on from the one that is left on screen.
  const wasInStrip = useRef(false);
  useLayoutEffect(() => {
    if (wasInStrip.current && !panel.current?.contains(document.activeElement)) {
      const next = document.getElementById(tabId(panelId, activeId ?? 0));
      (next ?? panel.current)?.focus({ preventScroll: true });
    }
    wasInStrip.current = false;
  }, [tabs, activeId, panel, panelId]);
  const close = (id: number) => {
    wasInStrip.current = document.activeElement?.closest(".wiki-tabs") != null;
    change({ type: "close", id });
  };

  useEffect(() => {
    // Before the side panel hears of it, which would close as well.
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key !== "Escape" || document.activeElement?.closest("dialog")) return;
      // Beside the work, it is only meant for this when it comes from here.
      if (!isModal && !panel.current?.contains(document.activeElement)) return;
      if (document.activeElement?.closest(".wiki-search")?.querySelector(".wiki-results")) return;
      event.stopPropagation();
      if (!isListOpen) return hide();
      // Before the entry that has it is gone, or the next Escape wouldn't come from here.
      if (document.activeElement?.closest(".wiki-contents")) listToggle.current?.focus();
      setListedPlace(null);
    };
    window.addEventListener("keydown", onKeyDown, true);
    return () => window.removeEventListener("keydown", onKeyDown, true);
  }, [isListOpen, isModal, hide, panel]);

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
    const before = scrolledTo.get(place);
    scroller.current.scrollTop = before ?? 0;
    if (before === undefined && place.anchor) jumpTo(place.anchor, "auto");
  }, [place, html, jumpTo, scrolledTo]);

  // At most once a frame, and never in the way of the scrolling itself.
  useEffect(() => {
    const element = scroller.current;
    if (!html || !element) return;
    let frame = 0;
    const onScroll = () => {
      frame ||= requestAnimationFrame(() => {
        frame = 0;
        scrolledTo.set(place, element.scrollTop);
      });
    };
    element.addEventListener("scroll", onScroll, { passive: true });
    return () => {
      element.removeEventListener("scroll", onScroll);
      cancelAnimationFrame(frame); // by now it would be about another article
    };
  }, [place, html, scrolledTo]);

  const follow = useCallback(
    (next: Place, opening: Opening) => {
      if (opening === "here") holdFocus(); // the link that has it goes away with its article
      read(next, opening);
    },
    [read, holdFocus],
  );
  const move = (by: number) => {
    if (!tab) return;
    if (!tab.places[tab.index + 2 * by]) holdFocus(); // nor can a button that is off keep it
    change({ type: "move", by });
  };
  return (
    <section
      ref={panel}
      tabIndex={-1}
      role={isModal ? "dialog" : "region"}
      aria-modal={isModal || undefined}
      aria-label={tab ? `${title}, on the RuneScape Wiki` : title}
      className={isModal ? "wiki-reader wiki-reader-modal" : "wiki-reader"}
    >
      {hasStrip && (
        <WikiTabStrip
          tabs={tabs}
          activeId={activeId}
          panelId={panelId}
          onActivate={(id) => change({ type: "activate", id })}
          onClose={close}
        />
      )}
      <header className="wiki-bar">
        <button
          type="button"
          className="icon-button quiet"
          aria-label="Back"
          title="Back"
          disabled={!tab || tab.index === 0}
          onClick={() => move(-1)}
        >
          <Icon name="arrow-left" />
        </button>
        <button
          type="button"
          className="icon-button quiet"
          aria-label="Forward"
          title="Forward"
          disabled={!tab || tab.index === tab.places.length - 1}
          onClick={() => move(1)}
        >
          <Icon name="arrow-right" />
        </button>
        <h2 title={title}>{title}</h2>
        {article && article.sections.length > 0 && (
          <button
            ref={listToggle}
            type="button"
            title="Contents"
            aria-expanded={isListOpen}
            onClick={() => setListedPlace(isListOpen ? null : place)}
          >
            <Icon name="list" />
            <span className="wiki-bar-label">Contents</span>
          </button>
        )}
        {tab && <LiveLink url={wikiUrl(article?.page ?? place.page, place.anchor)} />}
        <button
          type="button"
          className="wiki-to-aside"
          title="Put the wiki aside for now"
          onClick={showAside}
        >
          <Icon name="search" />
          <span className="wiki-bar-label">{isAssistantOn ? "Lookup & AI" : "Lookup"}</span>
        </button>
        <button
          type="button"
          className="icon-button quiet"
          aria-label="Minimize wiki"
          title="Minimize wiki (keep tabs open)"
          onClick={minimize}
        >
          <Icon name="panel-right" />
        </button>
        <button
          type="button"
          className="icon-button quiet"
          aria-label="Close the wiki"
          title={tab ? "Close all tabs" : "Close the wiki"}
          onClick={() => { change({ type: "close-all" }); hide(); }}
        >
          <Icon name="x" />
        </button>
        {article && isListOpen && (
          <Contents
            sections={article.sections}
            onChoose={(anchor) => {
              holdFocus();
              setListedPlace(null);
              const isCalm = window.matchMedia?.("(prefers-reduced-motion: reduce)").matches;
              jumpTo(anchor, isCalm ? "auto" : "smooth");
            }}
          />
        )}
      </header>
      <WikiSearch key={`${tab?.id}:${place.page}`} onRead={follow} />
      <div
        ref={scroller}
        id={panelId}
        role={hasStrip ? "tabpanel" : undefined}
        aria-labelledby={hasStrip && tab ? tabId(panelId, tab.id) : undefined}
        className="wiki-scroller"
      >
        {!tab ? (
          <p className="wiki-home muted">Search for an item, quest or activity, or press Enter to open a page by title.</p>
        ) : article ? (
          <>
            <SaveToNote kind="wiki" name={article.page} />
            <Article article={article} onRead={follow} />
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
const Article = memo(function Article({ article, onRead }: {
  article: WikiArticle;
  onRead: (place: Place, opening: Opening) => void;
}) {
  const notify = useNotify();
  const content = useRef<HTMLElement>(null);
  const { inspect } = useWorkspace();
  const { html, maps, page, map_version } = article;
  const { nodes, slots } = useMemo(() => {
    const fragment = sanitise(html);
    const slots = new Map<number, HTMLElement>();
    for (const slot of fragment.querySelectorAll<HTMLElement>(".wiki-map-slot")) {
      const index = Number(slot.dataset.wikiMap);
      if (!slots.has(index) && !slot.closest("a")) slots.set(index, slot);
    }
    return { nodes: [...fragment.childNodes], slots };
  }, [html]);
  // Before the reader looks for the heading to scroll to, which a parent's effect does later.
  useLayoutEffect(() => {
    // A long page can have more siblings than a single call can take as arguments.
    const fragment = document.createDocumentFragment();
    for (const node of nodes) fragment.append(node);
    content.current?.replaceChildren(fragment);
  }, [nodes]);
  // Also before that, as it can change how far down the heading is.
  useLayoutEffect(() => (content.current ? watchTables(content.current) : undefined), [html]);
  const linkOf = (event: MouseEvent) =>
    event.target instanceof Element ? event.target.closest("a") : null;
  const followLink = (event: MouseEvent) => {
    const link = linkOf(event);
    if (!link) return;
    const { wikiPage, wikiAnchor } = link.dataset;
    const opening = openingOf(event);
    if (wikiPage && opening) {
      event.preventDefault();
      onRead({ page: wikiPage, ...(wikiAnchor && { anchor: wikiAnchor }) }, opening);
    } else if (isDesktop && isOnWiki(link.href) && isPlainClick(event)) {
      event.preventDefault(); // a page's history, say
      desktop.openWikiWindow(link.href).catch(notify);
    }
  };
  return (
    <article
      ref={content}
      className="wiki-article"
      onClick={followLink}
      onAuxClick={followLink}
      onMouseDown={(event) => {
        if (linkOf(event)?.dataset.wikiPage) keepFromScrolling(event);
      }}
    >
      {[...slots].map(([index, slot]) => {
        const spot = maps?.[index];
        if (!spot || typeof spot.label !== "string" || !Array.isArray(spot.points)
          || !Array.isArray(spot.polygons) || !spot.polygons.every(Array.isArray)) return null;
        return createPortal(
          <>
            <InteractiveMap spot={{ ...spot, map_name: spot.label }} version={map_version}
              initialZoom={spot.zoom} />
            <button type="button" onClick={() => inspect({ kind: "place", name: page })}>
              <Icon name="map-pin" /> Directions / Lookup
            </button>
          </>,
          slot,
          page + index,
        );
      })}
    </article>
  );
});

function Source({ article }: { article: WikiArticle }) {
  const now = useNow(60_000);
  return (
    <footer className="wiki-source muted">
      From the RuneScape Wiki, CC BY-NC-SA 3.0. Fetched {formatAgo(article.fetched_at, now)}.
    </footer>
  );
}
