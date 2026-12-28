import { useEffect, useRef } from "react";
import { useIsDrawerOpen, useWorkspace } from "../../state/workspace";
import { Segmented } from "../../ui/bits";
import { Icon } from "../../ui/icons";
import { useWiki } from "../wiki/WikiReader";
import { AskBar } from "./AskBar";
import { Inspector } from "./Inspector";

/**
 * Get & Go plus the Ask bar: beside the work on wide screens, a drawer on narrow ones. While the
 * wiki has its place it is only hidden, so that a question or a search is still there after it.
 */
export function Aside() {
  const { isAsideOpen, setAsideOpen, asidePanel, setAsidePanel } = useWorkspace();
  const isDrawer = useIsDrawerOpen();
  const { tabs, isDocked, show } = useWiki();
  const panel = useRef<HTMLElement>(null);
  useEffect(() => {
    if (!isAsideOpen) return;
    const closeOnEscape = (event: KeyboardEvent) => {
      if (event.key === "Escape") setAsideOpen(false);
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
        data-panel={asidePanel}
        aria-label="Get & Go and Ask"
      >
        <div className="aside-bar">
          <Segmented
            label="Side panel"
            value={asidePanel}
            onChange={setAsidePanel}
            options={[
              { id: "go", label: "Get & Go", icon: "map-pin" },
              { id: "ask", label: "Ask", icon: "sparkles" },
            ]}
          />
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
        <AskBar />
      </aside>
    </>
  );
}
