import type { Place } from "./links";

/** More than these no longer fit beside each other. */
export const MAX_TABS = 8;
const MAX_TRAIL = 50;

/** One article, and those that were read before and after it. */
export interface WikiTab {
  id: number;
  places: Place[];
  index: number;
}

export interface WikiTabs {
  tabs: WikiTab[];
  activeId: number | null;
  /** Never used again after a tab is closed. */
  nextId: number;
}

export type TabAction =
  | { type: "read"; place: Place }
  | { type: "open"; place: Place; isActive: boolean }
  | { type: "move"; by: number }
  | { type: "activate"; id: number }
  | { type: "close"; id: number }
  | { type: "close-all" };

export const NO_TABS: WikiTabs = { tabs: [], activeId: null, nextId: 1 };

export const placeOf = (tab: WikiTab) => tab.places[tab.index]!;
export const activeTab = ({ tabs, activeId }: WikiTabs) => tabs.find((tab) => tab.id === activeId);

/** Browser history restores the visited article, leaving other tabs as the reader left them. */
export function restoreVisit(current: WikiTabs, visit: WikiTabs): WikiTabs {
  const target = activeTab(visit);
  const nextId = Math.max(current.nextId, visit.nextId);
  if (!target) return { ...visit, nextId };
  const tabs = current.tabs.slice();
  const index = tabs.findIndex(tab => tab.id === target.id);
  if (index >= 0) tabs[index] = target;
  else if (tabs.length < MAX_TABS) tabs.push(target);
  else tabs[tabs.findIndex(tab => tab.id === current.activeId)] = target;
  return { tabs, activeId: target.id, nextId };
}

export function changeTabs(state: WikiTabs, action: TabAction): WikiTabs {
  const { tabs, activeId, nextId } = state;
  const active = activeTab(state);
  const replaceActive = (change: Partial<WikiTab>) => ({
    ...state,
    tabs: tabs.map((tab) => (tab === active ? { ...tab, ...change } : tab)),
  });
  switch (action.type) {
    case "read": {
      if (!active) return changeTabs(state, { type: "open", place: action.place, isActive: true });
      // Each visit is a place of its own, since where it was scrolled to is kept by it.
      const before = active.places.slice(0, active.index + 1);
      const places = [...before, { ...action.place }].slice(-MAX_TRAIL);
      return replaceActive({ places, index: places.length - 1 });
    }
    case "open": {
      if (tabs.length >= MAX_TABS) return state;
      return {
        tabs: [...tabs, { id: nextId, places: [{ ...action.place }], index: 0 }],
        activeId: action.isActive || !active ? nextId : activeId,
        nextId: nextId + 1,
      };
    }
    case "move": {
      const index = active ? active.index + action.by : -1;
      return active?.places[index] ? replaceActive({ index }) : state;
    }
    case "activate":
      return tabs.some((tab) => tab.id === action.id) ? { ...state, activeId: action.id } : state;
    case "close": {
      const index = tabs.findIndex((tab) => tab.id === action.id);
      if (index < 0) return state;
      const rest = tabs.filter((tab) => tab.id !== action.id);
      // The next one takes its place, as in a browser.
      const neighbour = rest[index] ?? rest.at(-1);
      return { ...state, tabs: rest, activeId: action.id === activeId ? (neighbour?.id ?? null) : activeId };
    }
    case "close-all":
      return { ...state, tabs: [], activeId: null };
  }
}
