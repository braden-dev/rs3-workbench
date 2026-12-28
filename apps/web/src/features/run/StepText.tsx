import type { ReactNode } from "react";
import type { RunStep } from "../../api/client";
import { useWorkspace } from "../../state/workspace";

interface DialogueChoice {
  option?: number;
  text: string;
}
interface Link {
  page: string;
  label: string;
}
/** What the guide parser puts in a step; plain runs have none of it. */
interface StepDetail {
  dialogue?: DialogueChoice[];
  links?: Link[];
  indent?: number;
  note?: boolean;
}

export const stepDetail = (step: RunStep) => step.detail as StepDetail;

/** A step with its wiki links clickable and its chat options as number keys. */
export function StepText({ step, isProminent }: { step: RunStep; isProminent?: boolean }) {
  const { dialogue = [], links = [] } = stepDetail(step);
  return (
    <>
      <p className={isProminent ? "step-title step-title-prominent" : "step-title"}>
        <Linked text={step.title} links={links} />
      </p>
      {dialogue.length > 0 && (
        <ol className="dialogue" aria-label="Chat options">
          {dialogue.map((choice, index) => (
            <li key={index}>
              {choice.option !== undefined && <kbd>{choice.option}</kbd>}
              <span>{choice.text}</span>
            </li>
          ))}
        </ol>
      )}
    </>
  );
}

/** Turns each link's label, where it first appears in the text, into a button. */
function Linked({ text, links }: { text: string; links: Link[] }) {
  const { inspect } = useWorkspace();
  const parts: ReactNode[] = [];
  let rest = text;
  for (const { page, label } of links) {
    const at = rest.indexOf(label);
    if (at < 0) continue;
    parts.push(
      rest.slice(0, at),
      <button
        key={parts.length}
        type="button"
        className="link entity"
        onClick={() => inspect({ kind: "link", name: page })}
      >
        {label}
      </button>,
    );
    rest = rest.slice(at + label.length);
  }
  return (
    <>
      {parts}
      {rest}
    </>
  );
}
