import {
  createContext,
  useCallback,
  useContext,
  useMemo,
  useState,
  useSyncExternalStore,
  type ReactNode,
} from "react";
import { INITIAL_VIEW, type QuestView } from "../features/run/quests";

export type Tab = "run" | "items" | "routines" | "settings";
export type AsidePanel = "go" | "ask";

/** What the Get & Go inspector is showing. */
export type Subject =
  | { kind: "item"; name: string; quantity?: number; ancestors?: string[] }
  | { kind: "travel"; place: string }
  /** A wiki link: an item or a place, to be found out. */
  | { kind: "link"; name: string };

interface WorkspaceState {
  tab: Tab;
  setTab: (tab: Tab) => void;
  /** The run on screen, or null for the character's active one. */
  runId: string | null;
  openRun: (runId: string | null) => void;
  /** Looking for a quest while there is a run to go back to. */
  isBrowsing: boolean;
  setBrowsing: (isBrowsing: boolean) => void;
  /** How the quest list is sorted and filtered, which outlasts a look at another tab. */
  questView: QuestView;
  changeQuestView: (changes: Partial<QuestView>) => void;
  subject: Subject | null;
  canGoBack: boolean;
  inspect: (subject: Subject) => void;
  goBack: () => void;
  closeInspector: () => void;
  /** On narrow screens the side panel is a drawer. */
  isAsideOpen: boolean;
  setAsideOpen: (isOpen: boolean) => void;
  /** Which half of that drawer is showing. Beside the work, on wide screens, both are. */
  asidePanel: AsidePanel;
  setAsidePanel: (panel: AsidePanel) => void;
}

const WorkspaceContext = createContext<WorkspaceState | null>(null);

/** View state for one character. Remounted on a switch, so nothing carries over. */
export function WorkspaceProvider({ children }: { children: ReactNode }) {
  const [tab, showTab] = useState<Tab>("run");
  const [runId, setRunId] = useState<string | null>(null);
  const [trail, setTrail] = useState<Subject[]>([]);
  const [isAsideOpen, setAsideOpen] = useState(false);
  const [asidePanel, setAsidePanel] = useState<AsidePanel>("go");
  const [isBrowsing, setBrowsing] = useState(false);
  const [questView, setQuestView] = useState(INITIAL_VIEW);

  const setTab = useCallback((next: Tab) => {
    showTab(next);
    // Its top is what was asked for, also when it's the tab already on screen.
    document.documentElement.scrollTop = 0;
  }, []);
  const openRun = useCallback((id: string | null) => {
    setRunId(id);
    setBrowsing(false);
    setTab("run");
  }, [setTab]);
  const inspect = useCallback((subject: Subject) => {
    setTrail((all) => [...all.slice(-19), subject]);
    setAsidePanel("go");
    setAsideOpen(true);
  }, []);
  const changeQuestView = useCallback(
    (changes: Partial<QuestView>) => setQuestView((view) => ({ ...view, ...changes })),
    [],
  );
  const goBack = useCallback(() => setTrail((all) => all.slice(0, -1)), []);
  const closeInspector = useCallback(() => setTrail([]), []);

  const value = useMemo(
    () => ({
      tab,
      setTab,
      runId,
      openRun,
      isBrowsing,
      setBrowsing,
      questView,
      changeQuestView,
      subject: trail.at(-1) ?? null,
      canGoBack: trail.length > 1,
      inspect,
      goBack,
      closeInspector,
      isAsideOpen,
      setAsideOpen,
      asidePanel,
      setAsidePanel,
    }),
    [
      tab,
      setTab,
      runId,
      openRun,
      isBrowsing,
      questView,
      changeQuestView,
      trail,
      inspect,
      goBack,
      closeInspector,
      isAsideOpen,
      asidePanel,
    ],
  );
  return <WorkspaceContext value={value}>{children}</WorkspaceContext>;
}

export function useWorkspace(): WorkspaceState {
  const state = useContext(WorkspaceContext);
  if (!state) throw new Error("useWorkspace needs a WorkspaceProvider");
  return state;
}

/** Where the side panel no longer fits beside the work. `styles.css` has the same width. */
const NARROW = "(max-width: 63.99rem)";
const isNarrow = () => window.matchMedia?.(NARROW).matches ?? false;
const watchWidth = (listener: () => void) => {
  const query = window.matchMedia?.(NARROW);
  query?.addEventListener("change", listener);
  return () => query?.removeEventListener("change", listener);
};

/** Whether the side panel is open on top of everything else, which then can't be used. */
export function useIsDrawerOpen(): boolean {
  const { isAsideOpen } = useWorkspace();
  return useSyncExternalStore(watchWidth, isNarrow) && isAsideOpen;
}
