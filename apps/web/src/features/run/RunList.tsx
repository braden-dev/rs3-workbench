import type { components } from "../../api/schema";
import { useWorkspace } from "../../state/workspace";
import { Progress } from "../../ui/bits";

type RunSummary = components["schemas"]["RunSummary"];

export function RunList({ title, runs }: { title: string; runs: RunSummary[] }) {
  const { openRun } = useWorkspace();
  return (
    <section className="panel">
      <h2>{title}</h2>
      <ul className="run-list">
        {runs.map((run) => (
          <li key={run.id}>
            <button type="button" className="link" onClick={() => openRun(run.id)}>
              {run.title}
            </button>
            <small>
              {run.open_detour_id ? "Waiting on a detour" : run.status === "active" ? "Active" : "Paused"}
              {run.steps_total > 0 && ` · ${run.steps_checked} of ${run.steps_total}`}
            </small>
            {run.steps_total > 0 && (
              <Progress value={run.steps_checked} max={run.steps_total} label={`${run.title}: steps done`} />
            )}
          </li>
        ))}
      </ul>
    </section>
  );
}
