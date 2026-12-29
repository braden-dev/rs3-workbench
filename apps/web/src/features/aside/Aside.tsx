import { useEffect, useLayoutEffect, useRef } from "react";
import { useIsDrawerOpen, useWorkspace } from "../../state/workspace";
import { Segmented } from "../../ui/bits";
import { Icon } from "../../ui/icons";
import { ChatPanel } from "../chat/ChatPanel";
import { useAssistant } from "../chat/enabled";
import { useWiki } from "../wiki/WikiReader";
import { Inspector } from "./Inspector";

/**
 * Lookup and Ask AI, of which one at a time has all of it: beside the work on wide screens, where
 * it can be put away, and a drawer on narrow ones. Nothing of it is ever taken down, also not while
 * the wiki has its place, so that a question or a search is still there after something else.
 * Without the AI assistant there is only Lookup.
 */
export function Aside() {
  const {
    isNarrow,
    isAsideOpen,
    isAsideCollapsed,
    setAsideOpen,
    asidePanel,
    setAsidePanel,
    isChatExpanded,
  } = useWorkspace();
  const [isAssistantOn] = useAssistant();
  const isDrawer = useIsDrawerOpen();
  const { tabs, isDocked, show } = useWiki();
  const panel = useRef<HTMLElement>(null);
  useEffect(() => {
    if (!isDrawer) return;
    const closeOnEscape = (event: KeyboardEvent) => {
      // Not when it was for something in here, such as stopping an answer.
      if (event.key === "Escape" && !event.defaultPrevented) setAsideOpen(false);
    };
    document.addEventListener("keydown", closeOnEscape);
    return () => document.removeEventListener("keydown", closeOnEscape);
  }, [isDrawer, setAsideOpen]);
  useEffect(() => {
    if (!isDrawer) return;
    const opener = document.activeElement;
    const isInside = panel.current?.contains(opener);
    panel.current?.focus();
    return () => {
      // Not every browser focuses the button that was clicked, and it can be gone by now.
      const isUsable =
        opener instanceof HTMLElement && opener.isConnected && opener !== document.body && !isInside;
      const target = isUsable ? opener : document.querySelector<HTMLElement>(".aside-toggle");
      target?.focus();
    };
  }, [isDrawer]);
  // The button that puts it away goes with it, and so does the one that brings it back. Whoever
  // used either goes on from what took its place. Someone who is elsewhere is left alone.
  const wasCollapsed = useRef(isAsideCollapsed);
  useLayoutEffect(() => {
    if (wasCollapsed.current === isAsideCollapsed) return;
    wasCollapsed.current = isAsideCollapsed;
    const focused = document.activeElement;
    if (isAsideCollapsed && panel.current?.contains(focused)) {
      document.querySelector<HTMLElement>(".aside-restore")?.focus();
    } else if (!isAsideCollapsed && !isNarrow && (!focused || focused === document.body)) {
      panel.current?.focus({ preventScroll: true });
    }
  }, [isAsideCollapsed, isNarrow]);
  const wiki = tabs.length > 0 && !isDocked && (
    <button type="button" className="wiki-reopen" title="Back to the wiki" onClick={show}>
      <Icon name="book" />
      Wiki ({tabs.length})
    </button>
  );
  const closing = isNarrow ? "Close" : "Hide the side panel";
  return (
    <>
      {isAsideOpen && <div className="scrim" onClick={() => setAsideOpen(false)} />}
      <aside
        ref={panel}
        tabIndex={-1}
        hidden={isDocked || isAsideCollapsed}
        role={isDrawer ? "dialog" : undefined}
        aria-modal={isDrawer || undefined}
        className={isAsideOpen ? "aside aside-open" : "aside"}
        data-panel={isAssistantOn ? asidePanel : "lookup"}
        data-expanded={isChatExpanded || undefined}
        aria-label={isAssistantOn ? "Lookup and Ask AI" : "Lookup"}
      >
        <div className="aside-bar">
          {isAssistantOn ? (
            <Segmented
              label="Side panel"
              value={asidePanel}
              onChange={setAsidePanel}
              options={[
                { id: "lookup", label: "Lookup", icon: "search" },
                { id: "ask", label: "Ask AI", icon: "sparkles" },
              ]}
            />
          ) : (
            wiki
          )}
          <button
            type="button"
            className="icon-button"
            aria-label={closing}
            title={closing}
            onClick={() => setAsideOpen(false)}
          >
            <Icon name={isNarrow ? "x" : "panel-right"} />
          </button>
        </div>
        {isAssistantOn && wiki}
        <Inspector />
        {isAssistantOn && <ChatPanel />}
      </aside>
    </>
  );
}
