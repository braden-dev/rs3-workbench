import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { accountKey, useAccountParam, useRunChanges } from "../../api/hooks";
import { api, data, type Run, type RunStep } from "../../api/client";
import { useWorkspace } from "../../state/workspace";
import { TravelList } from "../aside/Travel";
import { Checklist } from "./Checklist";
import { DetourForm, PinForm, Pins } from "./DetourAndPins";
import { GuideRefresh } from "./GuideRefresh";
import { BringNext, Prep } from "./Prep";
import { StepText } from "./StepText";
import { previewCheck } from "./preview";

const STEPS_AHEAD = 3;

export function RunView({ run }: { run: Run }) {
  const query = useAccountParam();
  const { openRun } = useWorkspace();
  const { change, isBusy } = useRunChanges(run.id);
  const [form, setForm] = useState<"detour" | "pin" | null>(null);

  const path = { run_id: run.id };
  const isDetour = run.parent_run_id !== null;
  const isOpen = run.status === "active" || run.status === "paused";
  const canEdit = isOpen && !run.open_detour_id;
  const position = run.steps.findIndex((step) => step.id === run.active_step_id);
  const current = run.steps[position];
  const isFinished = run.steps_total > 0 && run.steps_checked === run.steps_total;

  const check = (step: RunStep, checked: boolean) =>
    change({
      preview: previewCheck(step.id, checked),
      send: (expected_version) =>
        data(
          api.PUT("/api/runs/{run_id}/steps/{step_id}", {
            params: { query, path: { ...path, step_id: step.id } },
            body: { checked, expected_version },
          }),
        ),
    });
  const activate = (step: RunStep) =>
    change({
      preview: (shown) => ({ ...shown, active_step_id: step.id }),
      send: (expected_version) =>
        data(
          api.PUT("/api/runs/{run_id}/active-step", {
            params: { query, path },
            body: { step_id: step.id, expected_version },
          }),
        ),
    });
  const finish = (outcome: "completed" | "archived") =>
    change({
      send: (expected_version) =>
        data(
          api.POST("/api/runs/{run_id}/finish", {
            params: { query, path },
            body: { outcome, expected_version },
          }),
        ),
      // Closing a detour answers with the parent; closing a top-level run answers with itself.
      onDone: (result) => openRun(result.id === run.id ? null : result.id),
    });
  const setPaused = (isPaused: boolean) =>
    change({
      send: (expected_version) =>
        data(
          api.POST(isPaused ? "/api/runs/{run_id}/pause" : "/api/runs/{run_id}/resume", {
            params: { query, path },
            body: { expected_version },
          }),
        ),
    });

  return (
    <article className="run">
      <Breadcrumbs run={run} />
      <header className="run-head">
        <h1>{run.title}</h1>
        {!isOpen && <span className="badge">{run.status === "completed" ? "Completed" : "Abandoned"}</span>}
        {run.steps_total > 0 && (
          <div className="progress">
            <progress value={run.steps_checked} max={run.steps_total} aria-label="Steps done" />
            <span>
              {run.steps_checked} / {run.steps_total}
            </span>
          </div>
        )}
      </header>

      {run.open_detour_id && (
        <p className="notice">
          Paused while you&rsquo;re on a detour.{" "}
          <button type="button" className="link" onClick={() => openRun(run.open_detour_id)}>
            Go to the detour
          </button>
        </p>
      )}
      {run.status === "paused" && !run.open_detour_id && (
        <p className="notice">
          Paused.{" "}
          <button type="button" className="link" disabled={isBusy} onClick={() => setPaused(false)}>
            Resume
          </button>
        </p>
      )}

      <Pins run={run} change={change} />

      {isFinished ? (
        <p className="notice notice-done">Every step is done.</p>
      ) : (
        current && (
          <CurrentStep
            run={run}
            step={current}
            upcoming={run.steps.slice(position + 1).filter((s) => !s.checked).slice(0, STEPS_AHEAD)}
            canEdit={canEdit}
            onDone={() => check(current, true)}
          />
        )
      )}

      {isOpen && (
        <div className="actions">
          {run.status === "active" && (
            <button type="button" aria-pressed={form === "detour"} onClick={() => setForm(form === "detour" ? null : "detour")}>
              Push detour
            </button>
          )}
          {canEdit && (
            <button type="button" aria-pressed={form === "pin"} onClick={() => setForm(form === "pin" ? null : "pin")}>
              Pin a reminder
            </button>
          )}
          {canEdit && (
            <button
              type="button"
              className={isFinished || (isDetour && run.steps_total === 0) ? "primary-action" : undefined}
              disabled={isBusy}
              onClick={() => finish("completed")}
            >
              {isDetour ? `Done, back to ${run.breadcrumbs.at(-1)?.title}` : "Complete run"}
            </button>
          )}
          {run.status === "active" && !isDetour && (
            <button type="button" className="quiet" disabled={isBusy} onClick={() => setPaused(true)}>
              Pause
            </button>
          )}
          {canEdit && (
            <button type="button" className="quiet" disabled={isBusy} onClick={() => finish("archived")}>
              Abandon
            </button>
          )}
        </div>
      )}
      {form === "detour" && <DetourForm run={run} change={change} onClose={() => setForm(null)} />}
      {form === "pin" && <PinForm run={run} change={change} onClose={() => setForm(null)} />}

      {run.module_id === "quests" && <Prep run={run} />}
      <Checklist run={run} canEdit={canEdit} onCheck={check} onActivate={activate} />
      {run.module_id === "quests" && canEdit && <GuideRefresh run={run} />}
    </article>
  );
}

function Breadcrumbs({ run }: { run: Run }) {
  const { openRun } = useWorkspace();
  if (run.breadcrumbs.length === 0) return null;
  return (
    <nav className="breadcrumbs" aria-label="Detour stack">
      <ol>
        {run.breadcrumbs.map((crumb) => (
          <li key={crumb.id}>
            <button
              type="button"
              className="link"
              title={crumb.active_step_title ? `Paused at: ${crumb.active_step_title}` : undefined}
              onClick={() => openRun(crumb.id)}
            >
              {crumb.title}
            </button>
          </li>
        ))}
        <li aria-current="page">{run.title}</li>
      </ol>
    </nav>
  );
}

function CurrentStep({ run, step, upcoming, canEdit, onDone }: {
  run: Run;
  step: RunStep;
  upcoming: RunStep[];
  canEdit: boolean;
  onDone: () => void;
}) {
  const { account_id } = useAccountParam();
  const travel = useQuery({
    queryKey: accountKey(account_id, "travel-text", step.title),
    queryFn: () =>
      data(api.GET("/api/travel/for-text", { params: { query: { account_id, text: step.title } } })),
  });
  return (
    <section className="current-step" aria-label="Current step">
      <small>{step.section}</small>
      <StepText step={step} isProminent />
      <button type="button" className="primary-action" disabled={!canEdit} onClick={onDone}>
        Done, next step
      </button>
      {travel.data && travel.data.length > 0 && (
        <details className="step-travel">
          <summary>
            Get there: {travel.data[0]?.name}
            {travel.data.length > 1 && ` and ${travel.data.length - 1} more`}
          </summary>
          <TravelList options={travel.data} />
        </details>
      )}
      {upcoming.length > 0 && (
        <div className="coming-up">
          <h2>Coming up</h2>
          <ol>
            {upcoming.map((ahead) => (
              <li key={ahead.id}>{ahead.title}</li>
            ))}
          </ol>
          {run.module_id === "quests" && <BringNext run={run} section={step.section} />}
        </div>
      )}
    </section>
  );
}
