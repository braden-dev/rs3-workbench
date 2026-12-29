import { useQuery } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";
import { accountKey, useAccountParam, useRunChanges, useRuns } from "../../api/hooks";
import { api, data, type Run, type RunStep, type RunSummary } from "../../api/client";
import { Progress } from "../../ui/bits";
import { Icon } from "../../ui/icons";
import { Modal } from "../../ui/Modal";
import { TravelList } from "../aside/Travel";
import { wikiUrl } from "../wiki/links";
import { WikiLink } from "../wiki/WikiLink";
import { Checklist } from "./Checklist";
import { DetourForm, PinForm, Pins } from "./DetourAndPins";
import { GuideRefresh } from "./GuideRefresh";
import { BringNext, Prep } from "./Prep";
import { StepText } from "./StepText";
import type { GuideView } from "./displayedRun";
import { previewCheck } from "./preview";
import { useTrackQuest, useTrackingNotice } from "./Tracking";

const STEPS_AHEAD = 3;

export function RunView({ view: run, saved, parent, completed, onClose }: {
  view: GuideView;
  saved: Run | null;
  parent?: RunSummary;
  completed: boolean;
  onClose: () => void;
}) {
  const query = useAccountParam();
  const runs = useRuns();
  const notify = useTrackingNotice();
  const track = useTrackQuest(run.title, parent);
  const { change, isBusy } = useRunChanges(saved?.id ?? "");
  const [form, setForm] = useState<"detour" | "pin" | "finish" | null>(null);
  const [options, setOptions] = useState(false);
  const optionsButton = useRef<HTMLButtonElement>(null);
  // A late Finish response must not pull the player away from another guide.
  const mounted = useRef(false);
  useEffect(() => {
    mounted.current = true;
    return () => { mounted.current = false; };
  }, []);
  useEffect(() => {
    if (!options) return;
    const onKey = (event: KeyboardEvent) => {
      if (event.key !== "Escape") return;
      event.stopPropagation();
      setOptions(false);
      optionsButton.current?.focus({ preventScroll: true });
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [options]);
  const isQuest = run.module_id === "quests";
  const isClosed = saved?.status === "archived" || saved?.status === "completed";
  const canEdit = !isClosed && !track.isPending;
  const position = run.steps.findIndex((step) => step.id === run.active_step_id);
  const current = run.steps[position];
  const isFinished = run.steps_checked === run.steps_total;
  const previewStep = (step: RunStep) => ({
    index: run.steps.indexOf(step), section: step.section, title: step.title,
  });

  const check = (step: RunStep, checked: boolean) => {
    if (!saved) return track.mutate({ kind: "check", step: previewStep(step) });
    change({
      preview: previewCheck(step.id, checked),
      send: (expected_version) => data(api.PUT("/api/runs/{run_id}/steps/{step_id}", {
        params: { query, path: { run_id: saved.id, step_id: step.id } },
        body: { checked, expected_version },
      })),
    });
  };
  const activate = (step: RunStep) => {
    if (!saved) return track.mutate({ kind: "activate", step: previewStep(step) });
    change({
      preview: (shown) => ({ ...shown, active_step_id: step.id }),
      send: (expected_version) => data(api.PUT("/api/runs/{run_id}/active-step", {
        params: { query, path: { run_id: saved.id } },
        body: { step_id: step.id, expected_version },
      })),
    });
  };
  const pin = (text: string, trigger_step_id: string | null) => {
    if (!saved) {
      const step = run.steps.find((candidate) => candidate.id === trigger_step_id);
      return track.mutate({ kind: "pin", text, step: step && previewStep(step) });
    }
    change({
      send: (expected_version) => data(api.POST("/api/runs/{run_id}/pins", {
        params: { query, path: { run_id: saved.id } },
        body: { text, trigger_step_id, expected_version },
      })),
      onDone: () => setForm(null),
    });
  };
  const finish = (outcome: "completed" | "archived") => {
    if (!saved) return;
    setOptions(false);
    setForm(null);
    change({
      send: (expected_version) => data(api.POST("/api/runs/{run_id}/finish", {
        params: { query, path: { run_id: saved.id } },
        body: { outcome, expected_version, return_closed: true },
      })),
      onDone: (result) => {
        const hasDuplicate = (runs.data ?? []).some(
          (other) =>
            other.id !== saved.id &&
            other.module_id === "quests" &&
            !!saved.target_entity &&
            other.target_entity === saved.target_entity,
        );
        if (outcome === "archived" && !hasDuplicate) notify({ kind: "stopped", run: result });
        if (mounted.current) onClose();
      },
    });
  };
  const finishButton = (
    <button type="button" className={isFinished ? "primary-action" : undefined} disabled={isBusy}
      onClick={() => isFinished ? finish("completed") : setForm("finish")}>
      Finish guide
    </button>
  );
  return (
    <article className="run">
      <header className="run-head">
        <h1>{run.title}</h1>
        {isQuest && completed && <span className="badge completed-in-game">Completed in-game</span>}
        <div className="progress">
          {run.steps_total > 0 && <Progress value={run.steps_checked} max={run.steps_total} label="Steps done" />}
          <span>{run.steps_checked} / {run.steps_total}</span>
        </div>
        {!saved ? (
          <button type="button" className="primary-action" disabled={!canEdit || !run.steps_total}
            onClick={() => track.mutate(undefined)}>
            {completed ? "Track again" : "Track quest"}
          </button>
        ) : isClosed ? (
          <span className="badge">{saved.status === "completed" ? "Guide finished" : "Archived"}</span>
        ) : (
          <button ref={optionsButton} type="button" aria-label="Guide options" aria-expanded={options}
            onClick={() => setOptions(!options)}>•••</button>
        )}
      </header>
      {!saved && (
        <p className="muted">
          {run.steps_total ? `Tick a step or click ${completed ? "Track again" : "Track quest"} to save this to My quests.`
            : "This guide has no checklist."}{" "}
          <WikiLink url={wikiUrl(run.title)}>Read on Wiki</WikiLink>
        </p>
      )}
      {saved && options && !isClosed && (
        <div className="panel actions" role="group" aria-label="Guide actions">
          {finishButton}
          <button type="button" disabled={isBusy} onClick={() => finish("archived")}>Stop tracking</button>
          {isQuest && <GuideRefresh run={saved} />}
          {isQuest && <WikiLink url={wikiUrl(run.title)}>Read on Wiki</WikiLink>}
        </div>
      )}
      {form === "finish" && (
        <Modal title="Finish guide?" onClose={() => setForm(null)}>
          <p>{run.steps_total - run.steps_checked} steps left in {run.title}. Finish and remove it from My quests?</p>
          <div className="actions">
            <button type="button" onClick={() => setForm(null)}>Keep tracking</button>
            <button type="button" className="primary-action" disabled={isBusy}
              onClick={() => finish("completed")}>Finish guide</button>
          </div>
        </Modal>
      )}
      {saved && !isClosed && <Pins run={saved} change={change} />}
      {saved && isFinished && !isClosed && !options && (
        <div className="notice notice-done actions">
          {run.steps_total > 0 && <span><Icon name="check" /> Every step is done.</span>}
          {finishButton}
        </div>
      )}
      {saved && current && !isClosed && run.steps.slice(0, position).some((step) => !step.checked) && (
        <div className="notice actions">
          <span>Started partway through?</span>
          <button type="button" disabled={isBusy} onClick={() => change({
            send: (expected_version) => data(api.POST("/api/runs/{run_id}/check-earlier", {
              params: { query, path: { run_id: saved.id } },
              body: { expected_version, step_id: current.id },
            })),
          })}>Mark earlier steps done</button>
        </div>
      )}
      {current && !isFinished && (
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
      {!isClosed && (
        <div className="actions">
          <button type="button" disabled={!canEdit} aria-pressed={form === "pin"}
            onClick={() => setForm(form === "pin" ? null : "pin")}>Pin a reminder</button>
          {saved && (
            <button type="button" aria-pressed={form === "detour"}
              onClick={() => setForm(form === "detour" ? null : "detour")}>Add side task</button>
          )}
        </div>
      )}
      {form === "detour" && saved && (
        <DetourForm run={saved} change={change} busy={isBusy} onClose={() => setForm(null)} />
      )}
      {form === "pin" && <PinForm run={run} save={pin} busy={isBusy || !canEdit} onClose={() => setForm(null)} />}
      {isQuest && <Prep run={run} />}
      <Checklist run={run} canEdit={canEdit} onCheck={check} onActivate={(step) => {
        activate(step);
        // A jump from a long checklist should reveal both the new step and the catch-up action.
        document.documentElement.scrollTop = 0;
      }} />
    </article>
  );
}

function CurrentStep({ run, step, number, upcoming, canEdit, onCheck, onActivate }: {
  run: GuideView;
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
