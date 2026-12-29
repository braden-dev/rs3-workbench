import { ActionBarPrimitive } from "@assistant-ui/react";
import { useDeferredValue, useMemo } from "react";
import type { ExecutionResult } from "../../api/client";
import { Empty } from "../../ui/bits";
import { Icon } from "../../ui/icons";
import { Card } from "./cards";
import { arrange, STILL_WRITING, type Message, type ToolStep } from "./conversation";
import { MarkdownText } from "./MarkdownText";
import { Proposal } from "./Proposal";
import { STOPPED } from "./useChat";

/** What the AI said, what it did to find out, and what that was. */
export function Answer({ message, outcomes, onRetry }: {
  message: Message;
  outcomes: ExecutionResult[];
  /** Only for the last one. */
  onRetry: (() => void) | undefined;
}) {
  const { steps, cards, proposals, error, isStreaming, cited } = message;
  // It can come faster than all of it could be drawn again.
  const text = useDeferredValue(message.text);
  const [leading, others] = useMemo(() => arrange(message), [message]);
  const isEmpty = !message.text && cards.length === 0;
  return (
    <div className="chat-answer" aria-busy={isStreaming}>
      {steps.length > 0 && <Steps steps={steps} isStreaming={isStreaming} />}
      {isStreaming && !message.text && !steps.some(({ state }) => state === "running") && (
        <p className="chat-thinking">
          <span className="dot" /> Thinking…
        </p>
      )}
      {text && <MarkdownText text={text} cards={cards} />}
      {error && (
        <div className={error === STOPPED || error === STILL_WRITING ? "notice" : "notice notice-error"}>
          <p>
            {error}
            {!message.text && cards.length > 0 ? ". Here is what I found:" : ""}
          </p>
          {/* As it came in. The server checks every figure, but only once it has all of them. */}
          {message.text && cited === null && (
            <p className="muted">Nothing above has been checked against your data.</p>
          )}
          {onRetry && error !== STILL_WRITING && (
            <button type="button" onClick={onRetry}>
              Ask again
            </button>
          )}
        </div>
      )}
      {leading.map((card) => (
        <Card key={card.id} card={card} isOpen />
      ))}
      {proposals.map((proposal) => (
        <Proposal
          key={proposal.id}
          proposal={proposal}
          outcome={outcomes.find(({ proposal_id }) => proposal_id === proposal.id)}
        />
      ))}
      {!isStreaming && others.length > 0 && (
        <details className="chat-sources">
          <summary>Facts it was given ({others.length})</summary>
          {others.map((card) => (
            <Card key={card.id} card={card} />
          ))}
        </details>
      )}
      {!isStreaming && isEmpty && !error && (
        <Empty>Nothing saved matches that. Try naming an item, quest or place.</Empty>
      )}
      {!isStreaming && message.text && (
        <ActionBarPrimitive.Copy
          className="icon-button quiet chat-copy"
          aria-label="Copy this answer"
          title="Copy"
        >
          <Icon name="copy" />
          <Icon name="check" />
        </ActionBarPrimitive.Copy>
      )}
    </div>
  );
}

const STEP_ICONS = { running: "refresh", done: "check", failed: "x" } as const;
const STEP_WORDS = { running: "Under way", done: "Done", failed: "Didn’t work" };

/** Open while it goes on, and a single line after. */
function Steps({ steps, isStreaming }: { steps: ToolStep[]; isStreaming: boolean }) {
  const current = steps.filter(({ state }) => state === "running").at(-1);
  const things = steps.length === 1 ? "thing" : "things";
  const summary = current ? `${current.label}…` : `Looked up ${steps.length} ${things}`;
  return (
    <details className="chat-steps" open={isStreaming}>
      <summary>{summary}</summary>
      <ul>
        {steps.map((step) => (
          <li key={step.id} className={`chat-step chat-step-${step.state}`}>
            <span
              className={step.state === "running" ? "is-busy" : undefined}
              role="img"
              aria-label={STEP_WORDS[step.state]}
            >
              <Icon name={STEP_ICONS[step.state]} />
            </span>
            {step.label}
          </li>
        ))}
      </ul>
    </details>
  );
}
