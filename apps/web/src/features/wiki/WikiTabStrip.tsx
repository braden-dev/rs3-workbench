import { useEffect, useRef, type KeyboardEvent } from "react";
import { useWikiArticle } from "../../api/hooks";
import { Icon } from "../../ui/icons";
import { keepFromScrolling } from "./links";
import { placeOf, type WikiTab } from "./tabs";

interface Props {
  tabs: WikiTab[];
  activeId: number | null;
  /** Of the element that shows the article of the tab that is on. */
  panelId: string;
  onActivate: (id: number) => void;
  onClose: (id: number) => void;
}

/** Also what the panel is labelled by. */
export const tabId = (panelId: string, id: number) => `${panelId}-tab-${id}`;

export function WikiTabStrip({ tabs, activeId, panelId, onActivate, onClose }: Props) {
  const strip = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const active = strip.current?.querySelector('[aria-selected="true"]');
    active?.scrollIntoView?.({ block: "nearest", inline: "nearest" });
  }, [activeId, tabs.length]);

  const onKeyDown = (event: KeyboardEvent, index: number) => {
    const steps: Record<string, number> = {
      ArrowLeft: index - 1,
      ArrowRight: index + 1,
      Home: 0,
      End: tabs.length - 1,
    };
    const next = steps[event.key];
    if (next !== undefined) {
      event.preventDefault();
      const { id } = tabs[(next + tabs.length) % tabs.length]!;
      onActivate(id);
      document.getElementById(tabId(panelId, id))?.focus();
    } else if (event.key === "Delete") {
      event.preventDefault();
      onClose(tabs[index]!.id);
    }
  };
  return (
    <div ref={strip} className="wiki-tabs" role="tablist" aria-label="Wiki tabs">
      {tabs.map((tab, index) => (
        <Tab
          key={tab.id}
          tab={tab}
          id={tabId(panelId, tab.id)}
          panelId={panelId}
          isActive={tab.id === activeId}
          onActivate={() => onActivate(tab.id)}
          onClose={() => onClose(tab.id)}
          onKeyDown={(event) => onKeyDown(event, index)}
        />
      ))}
    </div>
  );
}

function Tab({ tab, id, panelId, isActive, onActivate, onClose, onKeyDown }: {
  tab: WikiTab;
  id: string;
  panelId: string;
  isActive: boolean;
  onActivate: () => void;
  onClose: () => void;
  onKeyDown: (event: KeyboardEvent) => void;
}) {
  // Also what fetches the article of one that was opened in the background.
  const { page } = placeOf(tab);
  const title = useWikiArticle(page).data?.title ?? page;
  return (
    <div
      role="presentation"
      className="wiki-tab"
      onMouseDown={keepFromScrolling}
      onAuxClick={(event) => {
        if (event.button === 1) onClose();
      }}
    >
      {/* One stop for the Tab key, from which the arrows lead to the others. */}
      <button
        type="button"
        role="tab"
        id={id}
        aria-selected={isActive}
        aria-controls={isActive ? panelId : undefined}
        tabIndex={isActive ? 0 : -1}
        title={title}
        onClick={onActivate}
        onKeyDown={onKeyDown}
      >
        {title}
      </button>
      <button
        type="button"
        className="quiet"
        aria-label={`Close ${title}`}
        title="Close (Delete, or the middle mouse button)"
        tabIndex={isActive ? 0 : -1}
        onClick={onClose}
      >
        <Icon name="x" />
      </button>
    </div>
  );
}
