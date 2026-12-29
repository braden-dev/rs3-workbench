import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { accountKey, useAccountParam, useQuests, useRunChanges } from "../../api/hooks";
import { api, data, type Run, type RunStep } from "../../api/client";
import { useAccount } from "../../state/account";
import { useWorkspace } from "../../state/workspace";
import { Progress } from "../../ui/bits";
import { formatPercent } from "../../ui/format";
import { Icon } from "../../ui/icons";
import { TravelList } from "../aside/Travel";
import { wikiUrl } from "../wiki/links";
import { WikiLink } from "../wiki/WikiLink";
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
  const { rsn } = useAccount();
  const quests = useQuests(isOpen && run.module_id === "quests");
  const completed = isOpen && run.module_id === "quests" && quests.data?.find(
    (quest) => quest.page === run.target_entity && quest.progress === "COMPLETED",
  );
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
        {completed && <span className="badge completed-in-game">Completed in-game</span>}
        {!isOpen && <span className="badge">{run.status === "completed" ? "Completed" : "Abandoned"}</span>}
        {run.steps_total > 0 && (
          <div className="progress">
            <Progress value={run.steps_checked} max={run.steps_total} label="Steps done" />
            <span>
              {run.steps_checked} / {run.steps_total} ({formatPercent(run.steps_checked, run.steps_total)})
            </span>
          </div>
        )}
      </header>

      {completed && (
        <p className="notice notice-done">
          <span>{rsn} has already completed this quest in-game.</span>{" "}
          <WikiLink url={wikiUrl(completed.page)}>Read on Wiki</WikiLink>
        </p>
      )}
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

      {isFinished && (
        <p className="notice notice-done">
          <span>
            <Icon name="check" /> Every step is done.
          </span>
        </p>
      )}
      {current && (!isFinished || canEdit) && (
        <CurrentStep
          run={run}
          step={current}
          number={position + 1}
          upcoming={run.steps.slice(position + 1).filter((s) => !s.checked).slice(0, STEPS_AHEAD)}
          canEdit={canEdit}
          onCheck={(checked) => check(current, checked)}
          onActivate={activate}
        />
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

function CurrentStep({ run, step, number, upcoming, canEdit, onCheck, onActivate }: {
  run: Run;
  step: RunStep;
  number: number;
  upcoming: RunStep[];
  canEdit: boolean;
  onCheck: (checked: boolean) => void;
  onActivate: (step: RunStep) => void;
}) {
  const { account_id } = useAccountParam();
  // Which step it was opened for, so that it's closed again at the next one.
  const [travelStepId, setTravelStepId] = useState<string | null>(null);
  const travel = useQuery({
    queryKey: accountKey(account_id, "travel-text", step.title),
    queryFn: () =>
      data(api.GET("/api/travel/for-text", { params: { query: { account_id, text: step.title } } })),
  });
  const previous = run.steps[number - 2];
  const next = run.steps[number];
  const routes = travel.data ?? [];
  const isTravelOpen = travelStepId === step.id && routes.length > 0;
  return (
    <section className="current-step" aria-label="Current step">
      <header className="step-eyebrow">
        <span>{step.section || "Current step"}</span>
        <span>
          Step {number} of {run.steps.length}
        </span>
      </header>
      <StepText key={step.id} step={step} isProminent />
      {step.checked && (
        <div className="step-completed">
          <Icon name="check" /> Completed
          {canEdit && (
            <button type="button" className="link" onClick={() => onCheck(false)}>
              Mark incomplete
            </button>
          )}
        </div>
      )}
      <div className="actions">
        <button
          type="button"
          className="quiet"
          disabled={!canEdit || !previous}
          onClick={() => previous && onActivate(previous)}
        >
          <Icon name="arrow-left" /> Previous
        </button>
        <button
          type="button"
          className="primary-action"
          disabled={!canEdit || (step.checked && !next)}
          onClick={() => step.checked ? next && onActivate(next) : onCheck(true)}
        >
          {step.checked ? "Next step" : "Done, next step"}
          <Icon name="arrow-right" />
        </button>
        {routes.length > 0 && (
          <button
            type="button"
            aria-expanded={isTravelOpen}
            onClick={() => setTravelStepId(isTravelOpen ? null : step.id)}
          >
            <Icon name="map-pin" />
            <span>
              Get there: {routes[0]?.name}
              {routes.length > 1 && ` and ${routes.length - 1} more`}
            </span>
            <Icon name="chevron" />
          </button>
        )}
      </div>
      {isTravelOpen && <TravelList options={routes} />}
      {upcoming.length > 0 && (
        <footer className="coming-up">
          <h2>Coming up</h2>
          <ol>
            {upcoming.map((ahead) => (
              <li key={ahead.id}>{ahead.title}</li>
            ))}
          </ol>
          {run.module_id === "quests" && <BringNext run={run} section={step.section} />}
        </footer>
      )}
    </section>
  );
}
