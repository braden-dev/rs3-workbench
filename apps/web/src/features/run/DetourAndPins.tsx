import type { GuideView } from "./displayedRun";
import { useEffect, useRef, useState } from "react";
import { useAccountParam, type useRunChanges } from "../../api/hooks";
import { api, data, type Run } from "../../api/client";
import { useWorkspace } from "../../state/workspace";
import { Field } from "../../ui/bits";
import { Icon } from "../../ui/icons";

type Change = ReturnType<typeof useRunChanges>["change"];

interface FormProps {
  run: Run;
  change: Change;
  busy: boolean;
  onClose: () => void;
}

export function DetourForm({ run, change, busy, onClose }: FormProps) {
  const query = useAccountParam();
  const { openRun } = useWorkspace();
  const [title, setTitle] = useState("");
  const [steps, setSteps] = useState("");
  const submitting = useRef(false);
  useEffect(() => {
    if (!busy) submitting.current = false;
  }, [busy]);
  return (
    <form
      className="panel inline-form"
      onSubmit={(event) => {
        event.preventDefault();
        if (busy || submitting.current || !title.trim()) return;
        submitting.current = true;
        change({
          send: (expected_version) =>
            data(
              api.POST("/api/runs/{run_id}/detours", {
                params: { query, path: { run_id: run.id } },
                body: { title, steps: steps.split("\n"), expected_version },
              }),
            ),
          onDone: (detour) => {
            submitting.current = false;
            onClose();
            openRun(detour.id);
          },
        });
      }}
    >
      <Field label="Side task" hint={`Linked to ${run.title}. Both checklists stay editable.`}>
        <input required autoFocus maxLength={200} value={title} onChange={(e) => setTitle(e.target.value)} />
      </Field>
      <Field label="Steps, one per line (optional)">
        <textarea rows={3} value={steps} onChange={(e) => setSteps(e.target.value)} />
      </Field>
      <div className="actions">
        <button type="submit" className="primary-action" disabled={busy || !title.trim()}>
          Add side task
        </button>
        <button type="button" className="quiet" onClick={onClose}>
          Cancel
        </button>
      </div>
    </form>
  );
}

export function PinForm({ run, save, busy, onClose }: {
  run: GuideView;
  save: (text: string, stepId: string | null) => void;
  busy: boolean;
  onClose: () => void;
}) {
  const [text, setText] = useState("");
  const [stepId, setStepId] = useState("");
  const submitting = useRef(false);
  useEffect(() => {
    if (!busy) submitting.current = false;
  }, [busy]);
  return (
    <form
      className="panel inline-form"
      onSubmit={(event) => {
        event.preventDefault();
        if (busy || submitting.current || !text.trim()) return;
        submitting.current = true;
        save(text, stepId || null);
      }}
    >
      <Field label="Reminder">
        <input required autoFocus maxLength={500} value={text} onChange={(e) => setText(e.target.value)} />
      </Field>
      {run.steps.length > 0 && (
        <Field label="Show it">
          <select value={stepId} onChange={(e) => setStepId(e.target.value)}>
            <option value="">All the time</option>
            {run.steps
              .filter((step) => !step.checked)
              .map((step) => (
                <option key={step.id} value={step.id}>
                  At: {step.title.slice(0, 80)}
                </option>
              ))}
          </select>
        </Field>
      )}
      <div className="actions">
        <button type="submit" className="primary-action" disabled={busy || !text.trim()}>
          Pin it
        </button>
        <button type="button" className="quiet" onClick={onClose}>
          Cancel
        </button>
      </div>
    </form>
  );
}

export function Pins({ run, change }: { run: Run; change: Change }) {
  const query = useAccountParam();
  const open = run.pins.filter((pin) => !pin.resolved);
  const shown = open.filter((pin) => pin.due || pin.trigger_step_id === null);
  const waiting = open.length - shown.length;
  if (open.length === 0) return null;
  return (
    <ul className="pins" aria-label="Reminders">
      {shown.map((pin) => (
        <li key={pin.id} className={pin.due ? "pin pin-due" : "pin"}>
          <Icon name="pin" />
          <span>{pin.text}</span>
          <button
            type="button"
            className="quiet"
            onClick={() =>
              change({
                preview: (shownRun) => ({
                  ...shownRun,
                  pins: shownRun.pins.map((p) => (p.id === pin.id ? { ...p, resolved: true } : p)),
                }),
                send: (expected_version) =>
                  data(
                    api.PUT("/api/runs/{run_id}/pins/{pin_id}", {
                      params: { query, path: { run_id: run.id, pin_id: pin.id } },
                      body: { resolved: true, expected_version },
                    }),
                  ),
              })
            }
          >
            Got it
          </button>
        </li>
      ))}
      {waiting > 0 && (
        <li className="muted">
          {waiting} {waiting === 1 ? "reminder is" : "reminders are"} waiting for a later step.
        </li>
      )}
    </ul>
  );
}
