import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { useAccountParam, useAction } from "../../api/hooks";
import { api, data, type ActionProposal, type AskResult, type EvidenceCard } from "../../api/client";
import { useWorkbenchMutation } from "../../state/identity";
import { useNotify } from "../../state/toasts";
import { useWorkspace } from "../../state/workspace";
import { useDisplayedRun } from "../run/displayedRun";

export function AskBar() {
  const query = useAccountParam();
  const notify = useNotify();
  const { id: runId, run, isKnown } = useDisplayedRun();
  const [question, setQuestion] = useState("");
  const status = useQuery({
    queryKey: ["llm-status"],
    queryFn: () => data(api.GET("/api/llm/status")),
    refetchInterval: 120_000,
  });
  const ask = useWorkbenchMutation({
    mutationFn: (text: string) =>
      data(
        api.POST("/api/ask", {
          params: { query },
          body: { question: text, run_id: runId },
        }),
      ),
    onError: (error) => notify(error),
  });

  return (
    <section className="panel ask">
      <h2>Ask</h2>
      {status.data?.is_offline && (
        <p className="notice notice-offline" title={status.data.health.detail}>
          <strong>AI Offline — Deterministic Mode</strong>
          <span>Questions are answered with facts from your saved data.</span>
        </p>
      )}
      <div className="answer" aria-live="polite">
        {ask.isPending && <p className="empty">Looking it up…</p>}
        {ask.data && !ask.isPending && <Answer result={ask.data} />}
      </div>
      <form
        className="ask-form"
        onSubmit={(event) => {
          event.preventDefault();
          if (question.trim() && isKnown) ask.mutate(question.trim());
        }}
      >
        <input
          aria-label="Question"
          value={question}
          maxLength={2000}
          placeholder={run ? `Ask about ${run.title}…` : "How do I get a rune bar?"}
          onChange={(event) => setQuestion(event.target.value)}
        />
        <button type="submit" disabled={ask.isPending || !isKnown || !question.trim()}>
          Ask
        </button>
      </form>
    </section>
  );
}

function Answer({ result }: { result: AskResult }) {
  const cited = new Set(result.cited);
  // Lead with what the answer rests on; with no answer, everything found is the answer.
  const leading = result.evidence.filter((card) => cited.size === 0 || cited.has(card.id));
  const others = result.evidence.filter((card) => !leading.includes(card));
  return (
    <>
      {result.error && <p className="notice notice-error">{result.error}. Here is what I found:</p>}
      {result.text && <p className="answer-text">{withCitations(result.text)}</p>}
      {result.proposals.map((proposal) => (
        <ProposalCard key={proposal.id} proposal={proposal} />
      ))}
      {leading.map((card) => (
        <Evidence key={card.id} card={card} />
      ))}
      {others.length > 0 && (
        <details>
          <summary>Also looked at ({others.length})</summary>
          {others.map((card) => (
            <Evidence key={card.id} card={card} />
          ))}
        </details>
      )}
      {result.evidence.length === 0 && !result.text && (
        <p className="empty">Nothing saved matches that. Try naming an item, quest or place.</p>
      )}
    </>
  );
}

function withCitations(text: string) {
  return text.split(/(\[E\d+(?:, E\d+)*\])/).map((part, index) =>
    index % 2 === 0 ? (
      part
    ) : (
      <sup key={index} className="citation">
        {part.slice(1, -1)}
      </sup>
    ),
  );
}

function Evidence({ card }: { card: EvidenceCard }) {
  const { inspect } = useWorkspace();
  const subject = card.subject;
  return (
    <article className="evidence">
      <header>
        <span className="citation">{card.id}</span>
        <strong>{card.title}</strong>
      </header>
      <ul>
        {card.facts.map((fact, index) => (
          // Step ids are there for the AI, not the player.
          <li key={index}>{fact.replace(/ \[step_id [^\]]+\]$/, "")}</li>
        ))}
      </ul>
      <footer>
        {subject && card.kind === "item" && (
          <button type="button" className="link" onClick={() => inspect({ kind: "item", name: subject })}>
            Open {subject}
          </button>
        )}
        {subject && card.kind === "travel" && (
          <button type="button" className="link" onClick={() => inspect({ kind: "travel", place: subject })}>
            Travel to {subject}
          </button>
        )}
        {card.url && (
          <a href={card.url} target="_blank" rel="noreferrer" className="wiki-link">
            Wiki
          </a>
        )}
      </footer>
    </article>
  );
}

function ProposalCard({ proposal }: { proposal: ActionProposal }) {
  const query = useAccountParam();
  const notify = useNotify();
  const { openRun } = useWorkspace();

  const apply = useAction(
    () => data(api.POST("/api/proposals/apply", { params: { query }, body: proposal })),
    {
      onSuccess: (result) => {
        notify(result.message);
        if (result.run_id) openRun(result.run_id);
      },
    },
  );
  const applied = apply.data;
  const undo = useAction(
    (post_apply_version: number) =>
      data(
        api.POST("/api/proposals/undo", {
          params: { query },
          // The version it was left at when applied, never the latest one: if anything has
          // changed since, the server must be able to tell, and refuse.
          body: { proposal_id: proposal.id, post_apply_version },
        }),
      ),
    {
      onSuccess: (result) => {
        notify(result.message);
        if (result.run_id) openRun(result.run_id);
      },
    },
  );
  const undoVersion = applied?.post_apply_version;

  return (
    <div className="proposal">
      <span>{proposal.summary}</span>
      {undo.data ? (
        <small>Undone</small>
      ) : applied ? (
        undoVersion == null ? (
          <small>Applied</small>
        ) : (
          <button type="button" disabled={undo.isPending} onClick={() => undo.mutate(undoVersion)}>
            Undo
          </button>
        )
      ) : (
        <button type="button" className="primary-action" disabled={apply.isPending} onClick={() => apply.mutate()}>
          Apply
        </button>
      )}
    </div>
  );
}
