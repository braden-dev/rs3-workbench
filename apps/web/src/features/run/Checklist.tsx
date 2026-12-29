import type { CSSProperties } from "react";
import type { GuideView } from "./displayedRun";
import type { RunStep } from "../../api/client";
import { Icon } from "../../ui/icons";
import { stepDetail, stepImages, StepText } from "./StepText";

interface Props {
  run: GuideView;
  canEdit: boolean;
  onCheck: (step: RunStep, checked: boolean) => void;
  onActivate: (step: RunStep) => void;
}

export function Checklist({ run, canEdit, onCheck, onActivate }: Props) {
  if (run.steps.length === 0) return null;
  return (
    <section className="panel checklist">
      <h2>Checklist</h2>
      {groupBySection(run.steps).map(({ title, steps }) => {
        const done = steps.filter((step) => step.checked).length;
        const isCurrent = steps.some((step) => step.id === run.active_step_id);
        return (
          // Keyed by "is current" too, so moving on opens the next section and folds this one.
          <details key={`${steps[0]?.id}:${isCurrent}`} open={isCurrent}>
            <summary>
              <span>{title || "Steps"}</span>
              <small>
                {done === steps.length && <Icon name="check" />} {done} / {steps.length}
              </small>
            </summary>
            <ol>
              {steps.map((step) => (
                <li
                  key={step.id}
                  className={step.checked ? "step step-done" : "step"}
                  style={{ "--indent": stepDetail(step).indent ?? 0 } as CSSProperties}
                  aria-current={step.id === run.active_step_id ? "step" : undefined}
                >
                  <input
                    type="checkbox"
                    aria-label={step.title}
                    checked={step.checked}
                    disabled={!canEdit}
                    onChange={(event) => onCheck(step, event.target.checked)}
                  />
                  <div>
                    {stepImages(step).length > 0 && (
                      <span className="step-image-mark" role="img" aria-label="Reference image" title="Reference image">
                        <Icon name="image" />
                      </span>
                    )}
                    <StepText step={step} />
                  </div>
                  {canEdit && step.id !== run.active_step_id && (
                    <button type="button" className="quiet" onClick={() => onActivate(step)}>
                      I&rsquo;m here
                    </button>
                  )}
                </li>
              ))}
            </ol>
          </details>
        );
      })}
    </section>
  );
}

function groupBySection(steps: RunStep[]): { title: string; steps: RunStep[] }[] {
  const groups: { title: string; steps: RunStep[] }[] = [];
  for (const step of steps) {
    const last = groups.at(-1);
    if (last?.title === step.section) last.steps.push(step);
    else groups.push({ title: step.section, steps: [step] });
  }
  return groups;
}
