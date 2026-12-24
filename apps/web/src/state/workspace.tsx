import { createContext, useCallback, useContext, useMemo, useState, type ReactNode } from "react";

export type Tab = "run" | "items" | "routines";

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
  subject: Subject | null;
  canGoBack: boolean;
  inspect: (subject: Subject) => void;
  goBack: () => void;
  closeInspector: () => void;
  /** On narrow screens the side panel is a drawer. */
  isAsideOpen: boolean;
  setAsideOpen: (isOpen: boolean) => void;
}

const WorkspaceContext = createContext<WorkspaceState | null>(null);

/** View state for one character. Remounted on a switch, so nothing carries over. */
export function WorkspaceProvider({ children }: { children: ReactNode }) {
  const [tab, setTab] = useState<Tab>("run");
  const [runId, setRunId] = useState<string | null>(null);
  const [trail, setTrail] = useState<Subject[]>([]);
  const [isAsideOpen, setAsideOpen] = useState(false);

  const openRun = useCallback((id: string | null) => {
    setRunId(id);
    setTab("run");
  }, []);
  const inspect = useCallback((subject: Subject) => {
    setTrail((all) => [...all.slice(-19), subject]);
    setAsideOpen(true);
  }, []);
  const goBack = useCallback(() => setTrail((all) => all.slice(0, -1)), []);
  const closeInspector = useCallback(() => setTrail([]), []);

  const value = useMemo(
    () => ({
      tab,
      setTab,
      runId,
      openRun,
      subject: trail.at(-1) ?? null,
      canGoBack: trail.length > 1,
      inspect,
      goBack,
      closeInspector,
      isAsideOpen,
      setAsideOpen,
    }),
    [tab, runId, openRun, trail, inspect, goBack, closeInspector, isAsideOpen],
  );
  return <WorkspaceContext value={value}>{children}</WorkspaceContext>;
}

export function useWorkspace(): WorkspaceState {
  const state = useContext(WorkspaceContext);
  if (!state) throw new Error("useWorkspace needs a WorkspaceProvider");
  return state;
}
