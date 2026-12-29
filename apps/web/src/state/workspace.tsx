import {
  createContext,
  useCallback,
  useContext,
  useMemo,
  useRef,
  useState,
  useSyncExternalStore,
  type ReactNode,
  type RefObject,
} from "react";
import { useNavigation, type Navigation } from "./navigation";
import { changeTabs, NO_TABS, restoreVisit, type TabAction, type WikiTabs } from "../features/wiki/tabs";
import { INITIAL_VIEW, type QuestView } from "../features/run/quests";

export type Tab = "run" | "skilling" | "items" | "routines" | "notes" | "settings";
export type AsidePanel = "lookup" | "ask";

const MAX_RECENT_ITEMS = 8;

/** What Lookup is showing. */
export type Subject =
  | { kind: "item"; name: string; quantity?: number; ancestors?: string[] }
  /** Teleports that have to do with some words. */
  | { kind: "travel"; place: string }
  /** What a wiki page is about, on the map. */
  | { kind: "place"; name: string }
  /** A wiki link: an item or a place, to be found out. */
  | { kind: "link"; name: string };

interface WorkspaceState extends Navigation {
  tab: Tab;
  noteId: string | null;
  openNote: (id: string | null) => void;
  setTab: (tab: Tab) => void;
  /** Custom checklists and explicit copies use an id. Ordinary quest pages keep their identity when tracked. */
  runId: string | null;
  openRun: (runId: string | null) => void;
  questPage: string | null;
  neededFor: string | null;
  openQuest: (page: string, neededFor?: string, copyId?: string) => void;
  /** How the quest list is sorted and filtered, which outlasts a look at another tab. */
  questView: QuestView;
  changeQuestView: (changes: Partial<QuestView>) => void;
  selectedSkill: string | null;
  selectSkill: (skill: string | null) => void;
  /** Consumed by the lazy chat composer when it is ready, never automatically sent. */
  pendingQuestion: string | null;
  setPendingQuestion: (question: string | null) => void;
  /** What the Items tab shows and has in its search box, which outlasts a look at another tab. */
  selectedItem: string | null;
  itemSearchText: string;
  setItemSearchText: (text: string) => void;
  /** The last few that were opened there, each once, the latest first. */
  recentItems: string[];
  openItem: (name: string) => void;
  subject: Subject | null;
  canGoBack: boolean;
  inspect: (subject: Subject) => void;
  goBack: () => void;
  closeInspector: () => void;
  /** Asked once for everyone, so that whatever moves does so in the same commit. */
  isNarrow: boolean;
  /** Which of the tabs had the focus as they went, for the ones that take their place. */
  tabFocus: RefObject<string | null>;
  /** On narrow screens the side panel is a drawer. */
  isAsideOpen: boolean;
  /** On wide ones it is beside the work, unless that was given all of the width. */
  isAsideCollapsed: boolean;
  /** Whichever of the two it is here. */
  setAsideOpen: (isOpen: boolean) => void;
  /** Which of its two tabs the side panel shows. The other one stays as it was left. */
  asidePanel: AsidePanel;
  setAsidePanel: (panel: AsidePanel) => void;
  /** Whether the side panel is as wide as it gets, for the chat. */
  isChatExpanded: boolean;
  setChatExpanded: (isExpanded: boolean) => void;
  /** Whether the wiki is to be seen, if any of it is open. Beside the work it takes the place of
   * the side panel, so what is meant for that one puts it away. */
  wikiTabs: WikiTabs;
  changeWikiTabs: (action: TabAction) => void;
  isWikiShown: boolean;
  setWikiShown: (isShown: boolean) => void;
}

/** Kept in this browser, since it is about the screen and not about the character. */
const COLLAPSED = { key: "rs3wb.aside", value: "collapsed" };

const WorkspaceContext = createContext<WorkspaceState | null>(null);

/** Only the selected skill for each character outlasts a switch. Changing identity clears all. */
export function WorkspaceProvider({ children, accountId = "" }: {
  children: ReactNode;
  accountId?: string;
}) {
  const [skills, setSkills] = useState<Record<string, string | null>>({});
  const selectSkill = useCallback((skill: string | null) => {
    setSkills((previous) => ({ ...previous, [accountId]: skill }));
  }, [accountId]);
  return (
    <CharacterWorkspace key={accountId} selectedSkill={skills[accountId] ?? null} selectSkill={selectSkill}>
      {children}
    </CharacterWorkspace>
  );
}

function CharacterWorkspace({ children, selectedSkill, selectSkill }: {
  children: ReactNode;
} & Pick<WorkspaceState, "selectedSkill" | "selectSkill">) {
  const [pendingQuestion, setPendingQuestion] = useState<string | null>(null);
  const [tab, showTab] = useState<Tab>("run");
  const [noteId, setNoteId] = useState<string | null>(null);
  const [runId, setRunId] = useState<string | null>(null);
  const [trail, setTrail] = useState<Subject[]>([]);
  const [isAsideOpen, setDrawerOpen] = useState(false);
  const [isCollapsed, setCollapsed] = useState(
    () => localStorage.getItem(COLLAPSED.key) === COLLAPSED.value,
  );
  const [asidePanel, showAsidePanel] = useState<AsidePanel>("lookup");
  const [isChatExpanded, setChatExpanded] = useState(false);
  const [questPage, setQuestPage] = useState<string | null>(null);
  const [neededFor, setNeededFor] = useState<string | null>(null);
  const [questView, setQuestView] = useState(INITIAL_VIEW);
  const [selectedItem, setSelectedItem] = useState<string | null>(null);
  const [itemSearchText, setItemSearchText] = useState("");
  const [recentItems, setRecentItems] = useState<string[]>([]);
  const [wikiTabs, setWikiTabs] = useState(NO_TABS);
  const changeWikiTabs = useCallback((action: TabAction) => {
    setWikiTabs(state => changeTabs(state, action));
  }, []);
  const [isWikiShown, setWikiShown] = useState(false);
  const isNarrow = useSyncExternalStore(watchWidth, readIsNarrow);
  const tabFocus = useRef<string | null>(null);

  const setTab = useCallback((next: Tab) => {
    showTab(next);
    // Its top is what was asked for, also when it's the tab already on screen.
    document.documentElement.scrollTop = 0;
  }, []);
  const openNote = useCallback((id: string | null) => {
    setNoteId(id);
    setTab("notes");
    setWikiShown(false);
    setDrawerOpen(false);
  }, [setTab]);
  const openRun = useCallback((id: string | null) => {
    setRunId(id);
    setQuestPage(null);
    setNeededFor(null);
    setTab("run");
  }, [setTab]);
  const openQuest = useCallback((page: string, parent?: string, copyId?: string) => {
    setRunId(copyId ?? null);
    setQuestPage(page);
    setNeededFor(parent ?? null);
    setTab("run");
  }, [setTab]);
  const openItem = useCallback((name: string) => {
    setSelectedItem(name);
    setItemSearchText("");
    const isOther = (item: string) => item.toLowerCase() !== name.toLowerCase();
    setRecentItems((all) => [name, ...all.filter(isOther)].slice(0, MAX_RECENT_ITEMS));
  }, []);
  const collapse = useCallback((isNow: boolean) => {
    setCollapsed(isNow);
    if (isNow) localStorage.setItem(COLLAPSED.key, COLLAPSED.value);
    else localStorage.removeItem(COLLAPSED.key);
  }, []);
  const setAsideOpen = useCallback((isOpen: boolean) => {
    if (isNarrow) return setDrawerOpen(isOpen);
    collapse(!isOpen);
    if (isOpen) return;
    setDrawerOpen(false); // or a smaller window would bring it back
    setChatExpanded(false);
  }, [isNarrow, collapse]);
  const setAsidePanel = useCallback((panel: AsidePanel) => {
    showAsidePanel(panel);
    if (panel !== "ask") setChatExpanded(false);
  }, []);
  const inspect = useCallback((subject: Subject) => {
    setTrail((all) => [...all.slice(-19), subject]);
    setAsidePanel("lookup");
    setDrawerOpen(true);
    if (!isNarrow) collapse(false);
    setWikiShown(false);
  }, [isNarrow, collapse, setAsidePanel]);
  const changeQuestView = useCallback(
    (changes: Partial<QuestView>) => setQuestView((view) => ({ ...view, ...changes })),
    [],
  );
  const goBack = useCallback(() => setTrail((all) => all.slice(0, -1)), []);
  const closeInspector = useCallback(() => setTrail([]), []);

  const { hasBack, hasForward, rememberSkill } = useNavigation(
    {
      tab, noteId, wiki: isWikiShown ? wikiTabs : null,
      runId, questPage, neededFor, questView, selectedSkill, selectedItem, itemSearchText,
    },
    useCallback((view) => {
      setTab(view.tab);
      setNoteId(view.noteId);
      setRunId(view.runId);
      setQuestPage(view.questPage);
      setNeededFor(view.neededFor);
      setQuestView(view.questView);
      selectSkill(view.selectedSkill);
      setSelectedItem(view.selectedItem);
      setItemSearchText(view.itemSearchText);
      setDrawerOpen(false);
      const visit = view.wiki;
      if (visit) setWikiTabs(current => restoreVisit(current, visit));
      setWikiShown(!!view.wiki);
    }, [setTab, selectSkill]),
  );

  const value = useMemo(
    () => ({
      hasBack,
      hasForward,
      rememberSkill,
      tab,
      noteId,
      openNote,
      setTab,
      runId,
      openRun,
      questPage,
      neededFor,
      openQuest,
      questView,
      changeQuestView,
      selectedSkill,
      selectSkill,
      pendingQuestion,
      setPendingQuestion,
      selectedItem,
      itemSearchText,
      setItemSearchText,
      recentItems,
      openItem,
      subject: trail.at(-1) ?? null,
      canGoBack: trail.length > 1,
      inspect,
      goBack,
      closeInspector,
      isNarrow,
      tabFocus,
      isAsideOpen,
      isAsideCollapsed: isCollapsed && !isNarrow,
      setAsideOpen,
      asidePanel,
      setAsidePanel,
      isChatExpanded,
      setChatExpanded,
      wikiTabs,
      changeWikiTabs,
      isWikiShown,
      setWikiShown,
    }),
    [
      hasBack,
      hasForward,
      rememberSkill,
      tab,
      noteId,
      openNote,
      setTab,
      runId,
      openRun,
      questPage,
      neededFor,
      openQuest,
      questView,
      changeQuestView,
      selectedSkill,
      selectSkill,
      pendingQuestion,
      selectedItem,
      itemSearchText,
      recentItems,
      openItem,
      trail,
      inspect,
      goBack,
      closeInspector,
      isNarrow,
      isAsideOpen,
      isCollapsed,
      setAsideOpen,
      asidePanel,
      setAsidePanel,
      isChatExpanded,
      wikiTabs,
      changeWikiTabs,
      isWikiShown,
    ],
  );
  return <WorkspaceContext value={value}>{children}</WorkspaceContext>;
}

export function useWorkspace(): WorkspaceState {
  const state = useContext(WorkspaceContext);
  if (!state) throw new Error("useWorkspace needs a WorkspaceProvider");
  return state;
}

/**
 * Where the side panel no longer fits beside the work, nor the tabs in the top bar. `styles.css`
 * has this very condition and its opposite, so there is no width that is both or neither.
 */
const NARROW = "(width < 54rem)";
const readIsNarrow = () => window.matchMedia?.(NARROW).matches ?? false;
const watchWidth = (listener: () => void) => {
  const query = window.matchMedia?.(NARROW);
  query?.addEventListener("change", listener);
  return () => query?.removeEventListener("change", listener);
};

/** Whether the side panel is open on top of everything else, which then can't be used. */
export function useIsDrawerOpen(): boolean {
  const { isNarrow, isAsideOpen } = useWorkspace();
  return isNarrow && isAsideOpen;
}
