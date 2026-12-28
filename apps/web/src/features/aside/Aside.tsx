import { useEffect, useRef } from "react";
import { useIsDrawerOpen, useWorkspace } from "../../state/workspace";
import { Segmented } from "../../ui/bits";
import { Icon } from "../../ui/icons";
import { AskBar } from "./AskBar";
import { Inspector } from "./Inspector";

/** Get & Go plus the Ask bar: beside the work on wide screens, a drawer on narrow ones. */
export function Aside() {
  const { isAsideOpen, setAsideOpen, asidePanel, setAsidePanel } = useWorkspace();
  const isDrawer = useIsDrawerOpen();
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
    panel.current?.focus();
    return () => {
      // Not every browser focuses the button that was clicked, and it can be gone by now.
      const isUsable = opener instanceof HTMLElement && opener.isConnected && opener !== document.body;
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
        <Inspector />
        <AskBar />
      </aside>
    </>
  );
}
