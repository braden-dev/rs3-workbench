import { useIsMutating, useQueryClient } from "@tanstack/react-query";
import { createContext, useContext, useEffect, useState, type ReactNode } from "react";
import { api, data, type FirstAction, type Run, type RunSummary } from "../../api/client";
import { accountKey, useAccountParam, useAction, useRuns } from "../../api/hooks";

type Undo = { kind: "added" | "stopped"; run: Run };
const UndoContext = createContext<(action: Undo) => void>(() => undefined);
export const useTrackingNotice = () => useContext(UndoContext);

/** Scoped to the character, surviving navigation away from the page that created it. */
export function TrackingProvider({ children }: { children: ReactNode }) {
  const query = useAccountParam();
  const client = useQueryClient();
  const [notice, setNotice] = useState<Undo | null>(null);
  const runs = useRuns();
  const changing = useIsMutating({ mutationKey: ["run-change", notice?.run.id] });
  const version = runs.data?.find((run) => run.id === notice?.run.id)?.version;
  useEffect(() => {
    // An Undo belongs to the exact saved version, never to later progress.
    if (!notice) return;
    const edited = notice.kind === "added" && (changing || version !== notice.run.version);
    const restored = notice.kind === "stopped" && version !== undefined && version > notice.run.version;
    if (edited || restored) setNotice(null);
  }, [notice, changing, version]);
  useEffect(() => {
    if (!notice) return;
    const timer = setTimeout(() => setNotice(null), 8000);
    return () => clearTimeout(timer);
  }, [notice]);
  const undo = useAction(({ kind, run }: Undo) => {
    const params = { query, path: { run_id: run.id } };
    const body = { expected_version: run.version };
    return kind === "stopped"
      ? data(api.POST("/api/runs/{run_id}/restore", { params, body }))
      : data(api.POST("/api/runs/{run_id}/finish", {
          params, body: { ...body, outcome: "archived", return_closed: true },
        }));
  }, {
    onSuccess: (run) => {
      client.setQueryData(accountKey(query.account_id, "run", run.id), run);
    },
  });
  return (
    <UndoContext value={setNotice}>
      {children}
      {notice && (
        <div className="tracking-toast" role="status">
          {notice.kind === "added" ? "Added to My quests" : `Stopped tracking ${notice.run.title}`}
          {" · "}
          <button type="button" className="link" onClick={() => {
            setNotice(null);
            undo.mutate(notice);
          }}>Undo</button>
        </div>
      )}
    </UndoContext>
  );
}

export function useTrackQuest(page: string, parent?: RunSummary) {
  const query = useAccountParam();
  const client = useQueryClient();
  const notify = useTrackingNotice();
  return useAction(async (initial_action?: FirstAction) => {
    const { data: run, response } = await api.POST("/api/quests/launch", {
      params: { query },
      body: { quest: page, allow_duplicate: false, initial_action, parent_run_id: parent?.id, expected_version: parent?.version },
    });
    if (!run || "subquests" in run) throw new Error("This guide changed. Choose a subquest to track.");
    return { run, created: response.status === 201 };
  }, {
    onSuccess: ({ run, created }) => {
      client.setQueryData(accountKey(query.account_id, "run", run.id), run);
      client.setQueryData<RunSummary[]>(accountKey(query.account_id, "runs"), (shown) =>
        [run, ...(shown ?? []).filter((r) => r.id !== run.id)]);
      // A concurrent save can return an existing guide. Undo must never archive that guide.
      if (created) notify({ kind: "added", run });
    },
  });
}
