import type { Run } from "../../api/client";

/** The server's rule for ticking a step, applied on screen while the request is in flight. */
export function previewCheck(stepId: string, checked: boolean) {
  return (run: Run): Run => {
    const index = run.steps.findIndex((step) => step.id === stepId);
    const steps = run.steps.map((step) => (step.id === stepId ? { ...step, checked } : step));
    const ahead = [...steps.slice(index + 1), ...steps.slice(0, index + 1)];
    const next = checked ? (ahead.find((step) => !step.checked)?.id ?? stepId) : stepId;
    return {
      ...run,
      steps,
      steps_checked: steps.filter((step) => step.checked).length,
      active_step_id: next,
    };
  };
}
