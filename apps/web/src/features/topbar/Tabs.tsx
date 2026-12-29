import { useLayoutEffect, useRef } from "react";
import { useWorkspace, type Tab } from "../../state/workspace";
import { Icon, type IconName } from "../../ui/icons";
import { useAssistant } from "../chat/enabled";

const TABS: { id: Tab; label: string; icon: IconName }[] = [
  { id: "run", label: "Quests", icon: "scroll" },
  { id: "skilling", label: "Skilling", icon: "skills" },
  { id: "items", label: "Items", icon: "pouch" },
  { id: "routines", label: "Routines", icon: "calendar" },
  { id: "notes", label: "Notes", icon: "book" },
  { id: "settings", label: "Settings", icon: "gear" },
];

/** Part of the top bar on wide screens, a row of its own that stays in view on narrow ones. */
export function Tabs() {
  const { tab, setTab, tabFocus, isAsideOpen, setAsideOpen } = useWorkspace();
  const [isAssistantOn] = useAssistant();
  const nav = useRef<HTMLElement>(null);
  // Moving from one place to the other makes new buttons. Whoever was on one of the old ones
  // goes on from the same one. The old ones' cleanup runs first, while they still have the focus.
  useLayoutEffect(() => {
    const tabs = nav.current!;
    const find = (selector: string) => tabs.querySelector<HTMLElement>(selector);
    if (tabFocus.current) {
      find(`[data-tab="${tabFocus.current}"]`)?.focus({ preventScroll: true });
      // The button for the drawer is hidden where there is none.
      if (!tabs.contains(document.activeElement)) find("[aria-current]")?.focus({ preventScroll: true });
      tabFocus.current = null;
    }
    return () => {
      tabFocus.current = find(":focus")?.dataset.tab ?? null;
    };
  }, [tabFocus]);
  return (
    <nav ref={nav} className="tabs" aria-label="Workspace">
      {TABS.map(({ id, label, icon }) => (
        <button
          key={id}
          type="button"
          data-tab={id}
          aria-label={label}
          aria-current={tab === id ? "page" : undefined}
          onClick={() => setTab(id)}
        >
          <Icon name={icon} size={18} />
          <span>{label}</span>
        </button>
      ))}
      <button
        type="button"
        className="aside-toggle"
        data-tab="aside"
        aria-expanded={isAsideOpen}
        onClick={() => setAsideOpen(!isAsideOpen)}
      >
        <Icon name="search" size={18} />
        {isAssistantOn ? "Lookup & AI" : "Lookup"}
      </button>
    </nav>
  );
}
