import { SaveToNote } from "../notes/SaveToNote";
import { useQuests } from "../../api/hooks";
import { useWorkspace } from "../../state/workspace";
import { Pending } from "../../ui/bits";
import { Icon } from "../../ui/icons";
import { trackedQuest, useDisplayedRun } from "./displayedRun";
import { Launcher } from "./Launcher";
import { RunList, useOpenChecklist } from "./RunList";
import { RunView } from "./RunView";
import { SubquestPicker } from "./SubquestPicker";

export function RunTab() {
  const { id, run, view, guide, runs, error, retry } = useDisplayedRun();
  const { openRun, openQuest, questPage, runId, neededFor } = useWorkspace();
  const quests = useQuests(!!questPage || run?.module_id === "quests");
  const open = useOpenChecklist(runs.data ?? []);
  if (!runs.data) return <Pending error={runs.error} onRetry={() => void runs.refetch()} />;
  if (!questPage && !runId) {
    return (
      <>
        <RunList runs={runs.data} />
        <Launcher runs={runs.data} />
      </>
    );
  }
  const others = runs.data.filter((other) => other.id !== id && !other.legacy_unstarted);
  const parent = neededFor ? trackedQuest(runs.data, neededFor) : undefined;
  const linked = runs.data.find((r) => r.id === run?.parent_run_id);
  const parentTitle = neededFor ?? run?.parent_title;
  const back = () => {
    if (neededFor) openQuest(neededFor);
    else if (linked) open(linked);
    else openRun(run?.parent_run_id ?? null);
  };
  const questTarget = questPage ?? (view?.module_id === "quests" ? view.target_entity : null);
  const completed = quests.data?.some((q) => q.page === view?.target_entity && q.progress === "COMPLETED");
  return (
    <>
      <nav className="quest-switcher" aria-label="My quests">
        <button type="button" className="quiet" onClick={() => openRun(null)}>
          <Icon name="arrow-left" /> All quests
        </button>
        {questTarget && <SaveToNote kind="quest" name={questTarget} />}
        {others.map((other) => (
          <button type="button" className="filter" key={other.id} onClick={() => open(other)}>
            {other.title} {other.steps_checked}/{other.steps_total}
          </button>
        ))}
      </nav>
      {parentTitle && (
        <p className="notice notice-hint">
          Needed for {parentTitle} ·{" "}
          <button type="button" className="link" onClick={back} title={run?.breadcrumbs.at(-1)?.active_step_title ?? undefined}>
            ← Back to {parentTitle}
          </button>
        </p>
      )}
      {!view ? (
        <Pending error={error} onRetry={() => void retry()} />
      ) : !run && guide.data && !view.steps_total && guide.data.subquests?.length ? (
        <SubquestPicker guide={guide.data} quests={quests.data ?? []} runs={runs.data} />
      ) : (
        <RunView key={run?.id ?? view.title} view={view} saved={run} parent={parent}
          completed={!!completed} onClose={() => linked ? open(linked) : openRun(null)} />
      )}
    </>
  );
}
