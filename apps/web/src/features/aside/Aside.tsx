import { useEffect, useRef } from "react";
import { useIsDrawerOpen, useWorkspace } from "../../state/workspace";
import { Segmented } from "../../ui/bits";
import { Icon } from "../../ui/icons";
import { ChatPanel } from "../chat/ChatPanel";
import { useAssistant } from "../chat/enabled";
import { useWiki } from "../wiki/WikiReader";
import { Inspector } from "./Inspector";

/**
 * Lookup and Ask AI: beside the work on wide screens, a drawer on narrow ones. While the
 * wiki has its place it is only hidden, so that a question or a search is still there after it.
 * Without the AI assistant Lookup has all of it.
 */
export function Aside() {
  const { isAsideOpen, setAsideOpen, asidePanel, setAsidePanel, isChatExpanded } = useWorkspace();
  const [isAssistantOn] = useAssistant();
  const isDrawer = useIsDrawerOpen();
  const { tabs, isDocked, show } = useWiki();
  const panel = useRef<HTMLElement>(null);
  useEffect(() => {
    if (!isAsideOpen) return;
    const closeOnEscape = (event: KeyboardEvent) => {
      // Not when it was for something in here, such as stopping an answer.
      if (event.key === "Escape" && !event.defaultPrevented) setAsideOpen(false);
    };
    document.addEventListener("keydown", closeOnEscape);
    return () => document.removeEventListener("keydown", closeOnEscape);
  }, [isAsideOpen, setAsideOpen]);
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
  return (
    <>
      {isAsideOpen && <div className="scrim" onClick={() => setAsideOpen(false)} />}
      <aside
        ref={panel}
        tabIndex={-1}
        hidden={isDocked}
        role={isDrawer ? "dialog" : undefined}
        aria-modal={isDrawer || undefined}
        className={isAsideOpen ? "aside aside-open" : "aside"}
        data-panel={isAssistantOn ? asidePanel : "lookup"}
        data-expanded={isChatExpanded || undefined}
        aria-label={isAssistantOn ? "Lookup and Ask AI" : "Lookup"}
      >
        <div className="aside-bar">
          {isAssistantOn && (
            <Segmented
              label="Side panel"
              value={asidePanel}
              onChange={setAsidePanel}
              options={[
                { id: "lookup", label: "Lookup", icon: "search" },
                { id: "ask", label: "Ask AI", icon: "sparkles" },
              ]}
            />
          )}
          <button
            type="button"
            className="icon-button"
            aria-label="Close"
            onClick={() => setAsideOpen(false)}
          >
            <Icon name="x" />
          </button>
        </div>
        {tabs.length > 0 && !isDocked && (
          <button type="button" className="wiki-reopen" title="Back to the wiki" onClick={show}>
            <Icon name="book" />
            Wiki ({tabs.length})
          </button>
        )}
        <Inspector />
        {isAssistantOn && <ChatPanel />}
      </aside>
    </>
  );
}
