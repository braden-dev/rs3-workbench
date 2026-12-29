import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { api, data, type RunSummary } from "../../api/client";
import { accountKey, useAccountParam, useAction } from "../../api/hooks";
import { useWorkspace } from "../../state/workspace";
import { Field, Pending, Progress } from "../../ui/bits";
import { Icon } from "../../ui/icons";
import { trackedQuest } from "./displayedRun";

/** Keep individually addressable copies, including duplicates from older versions. */
export function useOpenChecklist(runs: RunSummary[]) {
  const { openQuest, openRun } = useWorkspace();
  return (run: RunSummary) => {
    const page = run.target_entity;
    if (run.module_id !== "quests" || !page) return openRun(run.id);
    const copy = trackedQuest(runs, page)?.id === run.id ? undefined : run.id;
    openQuest(page, undefined, copy);
  };
}

export function RunList({ runs }: { runs: RunSummary[] }) {
  const [making, setMaking] = useState(false);
  const [history, setHistory] = useState(false);
  const open = useOpenChecklist(runs);
  const unstarted = runs.filter((run) => run.legacy_unstarted);
  const cards = (list: RunSummary[]) => (
    <ul className="my-quests">
      {list.map((run) => (
        <li key={run.id}>
          <button type="button" onClick={() => open(run)}>
            <span className="card-line">
              <strong>{run.title}</strong>
              <span>{run.steps_checked} / {run.steps_total}</span>
            </span>
            {run.steps_total > 0 && (
              <Progress value={run.steps_checked} max={run.steps_total} label={run.title} />
            )}
            {run.current_step_title && (
              <small className="step-snippet">{run.current_step_title}</small>
            )}
            <span className="card-line">
              {run.parent_title && <span className="tag">Needed for {run.parent_title}</span>}
              {run.unresolved_pins_count > 0 && <small><Icon name="pin" /> {run.unresolved_pins_count}</small>}
              <span className="continue">Continue <Icon name="arrow-right" /></span>
            </span>
          </button>
        </li>
      ))}
    </ul>
  );
  return (
    <section className="tracking">
      <header className="actions">
        {runs.length > 0 && <h2>My quests</h2>}
        <button type="button" onClick={() => setMaking(!making)} aria-expanded={making}>
          + Custom checklist
        </button>
        <button type="button" className="quiet" onClick={() => setHistory(!history)} aria-expanded={history}>
          Archived
        </button>
      </header>
      {making && <CustomChecklist close={() => setMaking(false)} />}
      {history && <Archived />}
      {cards(runs.filter((run) => !run.legacy_unstarted))}
      {unstarted.length > 0 && (
        <details className="panel">
          <summary>Not started ({unstarted.length})</summary>
          {cards(unstarted)}
        </details>
      )}
    </section>
  );
}

function CustomChecklist({ close }: { close: () => void }) {
  const query = useAccountParam();
  const { openRun, questView } = useWorkspace();
  const [title, setTitle] = useState(questView.text.trim());
  const [steps, setSteps] = useState("");
  const save = useAction(() => data(api.POST("/api/runs", {
    params: { query }, body: { title: title.trim(), steps: steps.split("\n").filter((s) => s.trim()) },
  })), { onSuccess: (run) => openRun(run.id) });
  return (
    <form className="panel inline-form" onSubmit={(event) => {
      event.preventDefault();
      if (title.trim() && !save.isPending) save.mutate(undefined);
    }}>
      <Field label="Checklist name">
        <input autoFocus required maxLength={200} value={title} onChange={(event) => setTitle(event.target.value)} />
      </Field>
      <Field label="Steps, one per line (optional)">
        <textarea rows={4} value={steps} onChange={(event) => setSteps(event.target.value)} />
      </Field>
      <div className="actions">
        <button className="primary-action" disabled={!title.trim() || save.isPending}>Create checklist</button>
        <button type="button" className="quiet" onClick={close}>Cancel</button>
      </div>
    </form>
  );
}

function Archived() {
  const query = useAccountParam();
  const history = useQuery({
    queryKey: accountKey(query.account_id, "runs", "history"),
    queryFn: () => data(api.GET("/api/runs", { params: { query: { ...query, include_closed: true } } })),
  });
  const restore = useAction((run: RunSummary) => data(api.POST("/api/runs/{run_id}/restore", {
    params: { query, path: { run_id: run.id } }, body: { expected_version: run.version },
  })));
  if (!history.data) return <Pending error={history.error} onRetry={() => void history.refetch()} />;
  const archived = history.data.filter((r) => r.status === "archived");
  return (
    <section className="panel">
      <h3>Archived checklists</h3>
      {!archived.length && <p className="muted">No archived checklists.</p>}
      <ul className="run-list">
        {archived.map((run) => (
          <li key={run.id}>
            {run.title} · {run.steps_checked}/{run.steps_total}
            <button type="button" disabled={restore.isPending} onClick={() => restore.mutate(run)}>Restore</button>
          </li>
        ))}
      </ul>
    </section>
  );
}
