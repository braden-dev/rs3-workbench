import { activeTab, placeOf, type WikiTabs } from "../features/wiki/tabs";
import { useCallback, useLayoutEffect, useRef, useState } from "react";
import type { QuestView } from "../features/run/quests";
import type { Tab } from "./workspace";

interface View {
  tab: Tab;
  noteId: string | null;
  wiki: WikiTabs | null;
  runId: string | null;
  questPage: string | null;
  neededFor: string | null;
  questView: QuestView;
  selectedSkill: string | null;
  selectedItem: string | null;
  itemSearchText: string;
}

function wikiDestination(view: View) {
  if (!view.wiki) return null;
  const tab = activeTab(view.wiki);
  return tab ? placeOf(tab) : "home";
}

export interface Navigation {
  hasBack: boolean;
  hasForward: boolean;
  rememberSkill: (skill: string) => void;
}

// The browser keeps only a cursor. A character or identity switch discards all the actual
// views, including searches and run IDs, even when a user visits an old history entry.
export function useNavigation(view: View, restore: (view: View) => void): Navigation {
  const [session] = useState(() => crypto.getRandomValues(new Uint32Array(4)).join("-"));
  const stack = useRef<{ views: View[]; index: number }>({ views: [], index: 0 });
  const [buttons, setButtons] = useState({ hasBack: false, hasForward: false });
  const defaultSkill = useRef<string | null>(null);
  const rememberSkill = useCallback((skill: string) => { defaultSkill.current = skill; }, []);
  // Pin the actual skill before leaving a view that used an automatic selection.
  const resolved = useCallback((entry: View) => ({
    ...entry,
    selectedSkill: entry.selectedSkill ?? (entry.tab === "skilling" ? defaultSkill.current : null),
  }), []);
  const syncButtons = useCallback(() => {
    const { views, index } = stack.current;
    setButtons({ hasBack: index > 0, hasForward: index + 1 < views.length });
  }, []);

  useLayoutEffect(() => {
    const { views, index } = stack.current;
    const old = views[index];
    if (!old) {
      history.replaceState({ session, index }, "", "#" + view.tab);
      views.push(view);
      return;
    }
    // One React commit represents one destination. Typing and filtering only update the
    // current entry, so Back never has to undo a search character by character.
    const previous = resolved(old);
    const next = resolved(view);
    if (previous.tab === next.tab && previous.noteId === next.noteId
      && wikiDestination(previous) === wikiDestination(next) && previous.runId === next.runId
      && previous.questPage === next.questPage && previous.neededFor === next.neededFor
      && previous.selectedSkill === next.selectedSkill && previous.selectedItem === next.selectedItem) {
      views[index] = view;
      return;
    }
    views[index] = previous;
    history.pushState({ session, index: index + 1 }, "", "#" + view.tab);
    views.splice(index + 1, Infinity, view);
    stack.current.index++;
    syncButtons();
  }, [view, session, syncButtons, resolved]);

  useLayoutEffect(() => {
    const pop = (event: PopStateEvent) => {
      const { views, index } = stack.current;
      const next = event.state?.index;
      if (event.state?.session !== session || !Number.isInteger(next) || !views[next]) {
        // A native swipe can cross an account boundary. Start a fresh trail here.
        const current = views[index]!;
        stack.current = { views: [current], index: 0 };
        history.replaceState({ session, index: 0 }, "", "#" + current.tab);
      } else {
        views[index] = resolved(views[index]!);
        stack.current.index = next;
        restore(views[next]!);
      }
      syncButtons();
    };
    const move = (event: KeyboardEvent | MouseEvent, back: boolean) => {
      const { index, views } = stack.current;
      if (event.defaultPrevented || !views[index + (back ? -1 : 1)]) return;
      if (document.querySelector("dialog[open], [role='dialog']")) return;
      event.preventDefault();
      if (back) history.back();
      else history.forward();
    };
    const isEditable = (target: EventTarget | null) =>
      target instanceof HTMLElement &&
      (target.isContentEditable || /^(INPUT|TEXTAREA|SELECT)$/.test(target.tagName));
    const isMac = (() => {
      try {
        return typeof navigator !== "undefined"
          && /Mac|iPhone|iPad|iPod/i.test((navigator.platform || "") + " " + (navigator.userAgent || ""));
      } catch {
        return false;
      }
    })();
    const key = (event: KeyboardEvent) => {
      if (isMac || isEditable(event.target)) return;
      if (!event.altKey || event.ctrlKey || event.shiftKey || event.metaKey) return;
      if (event.key === "ArrowLeft" || event.key === "ArrowRight") move(event, event.key === "ArrowLeft");
    };
    const mouse = (event: MouseEvent) => {
      if (event.button === 3 || event.button === 4) move(event, event.button === 3);
    };
    window.addEventListener("popstate", pop);
    window.addEventListener("keydown", key);
    window.addEventListener("mouseup", mouse);
    return () => {
      window.removeEventListener("popstate", pop);
      window.removeEventListener("keydown", key);
      window.removeEventListener("mouseup", mouse);
    };
  }, [restore, session, syncButtons, resolved]);
  return { ...buttons, rememberSkill };
}
