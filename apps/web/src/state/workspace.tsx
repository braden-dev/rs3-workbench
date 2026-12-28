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
  /** Asked once for everyone, so that whatever moves does so in the same commit. */
  isNarrow: boolean;
  /** Which of the tabs had the focus as they went, for the ones that take their place. */
  tabFocus: RefObject<string | null>;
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
  const isNarrow = useSyncExternalStore(watchWidth, readIsNarrow);
  const tabFocus = useRef<string | null>(null);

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
      isNarrow,
      tabFocus,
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
      isNarrow,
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
