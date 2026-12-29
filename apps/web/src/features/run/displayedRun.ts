import { useQuery } from "@tanstack/react-query";
import { api, data, type QuickGuide, type Run, type RunSummary } from "../../api/client";
import { accountKey, useAccountParam, useRun, useRuns } from "../../api/hooks";
import { useWorkspace } from "../../state/workspace";

/** The part of a guide a preview and a saved checklist have in common. */
export type GuideView = Pick<Run, "module_id" | "title" | "steps" | "steps_total" |
  "steps_checked" | "active_step_id" | "target_entity"> & { id: string | null };

function preview(guide: QuickGuide): GuideView {
  const steps = guide.steps.map((step, index) => ({
    ...step, id: String(index), detail: step.detail ?? {}, step_fingerprint: "",
    checked: false, checked_at: null,
  }));
  return {
    id: null, module_id: "quests", title: guide.quest_page, target_entity: guide.quest_page,
    steps, steps_total: steps.length, steps_checked: 0, active_step_id: steps[0]?.id ?? null,
  };
}

export function trackedQuest(runs: RunSummary[], page: string) {
  const title = page.replaceAll("_", " ").trim().toLowerCase();
  return runs.find((r) => r.module_id === "quests" && r.target_entity?.toLowerCase() === title);
}

/** No implicit selection. Chat, Lookup, side tasks and the page all use this same destination. */
export function useDisplayedRun() {
  const { runId, questPage, tab } = useWorkspace();
  const { account_id } = useAccountParam();
  const runs = useRuns();
  const page = tab === "run" ? questPage : null;
  const chosen = tab === "run" ? runId : null;
  const saved = page && runs.data ? trackedQuest(runs.data, page) : null;
  const guide = useQuery({
    queryKey: accountKey(account_id, "guide", page),
    enabled: !!page && !!runs.data && !chosen && !saved,
    queryFn: () => data(api.GET("/api/quests/guide", { params: { query: { quest: page! } } })),
  });
  // A free-text lookup or wiki redirect can resolve to a different canonical title.
  const canonical = guide.data?.quest_page ?? page;
  const match = saved ?? (canonical && runs.data ? trackedQuest(runs.data, canonical) : null);
  const id = chosen ?? match?.id ?? null;
  const detail = useRun(id);
  const run = id ? detail.data ?? null : null;
  const previewPage = id ? null : canonical;
  return {
    id, run, runs, guide, previewPage,
    view: run ?? (previewPage && guide.data ? preview(guide.data) : null),
    error: id ? detail.error : guide.error,
    retry: id ? detail.refetch : guide.refetch,
    isKnown: !page || !!runs.data,
  };
}
