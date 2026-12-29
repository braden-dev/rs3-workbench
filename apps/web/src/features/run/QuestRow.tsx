import { useEffect, useRef, type ReactNode } from "react";
import type { Quest } from "../../api/client";
import { useAccount } from "../../state/account";
import { wikiUrl } from "../wiki/links";
import { WikiLink } from "../wiki/WikiLink";
import { Icon } from "../../ui/icons";
import { isBlocked, questState, type QuestState } from "./quests";

/** Nothing for "unknown": saying so on each of hundreds of rows would tell nobody anything. */
export const STATE_LABELS: Record<QuestState, string | null> = {
  started: "In progress",
  ready: "Ready",
  unknown: null,
  locked: "Locked",
  done: "Done",
};

interface Props {
  quest: Quest;
  isDisabled: boolean;
  onStart: () => void;
  /** What it unfolded into, if anything: the subquests to start instead. */
  children?: ReactNode;
}

export function QuestRow({ quest, isDisabled, onStart, children }: Props) {
  const state = questState(quest);
  const reasons = quest.locked_reasons ?? [];
  const facts = [
    quest.series,
    quest.start_area,
    quest.length,
    quest.qp ? `+${quest.qp} QP` : null,
  ].filter(Boolean);
  return (
    <li>
      <button
        type="button"
        className={`quest quest-${state}`}
        disabled={isDisabled}
        aria-expanded={children ? true : undefined}
        title={quest.has_guide ? undefined : "Its guide is fetched from the wiki when you start"}
        onClick={onStart}
      >
        <span className="quest-rank">
          {state === "done" ? (
            <Icon name="check" />
          ) : (
            quest.optimal_rank != null && `#${quest.optimal_rank}`
          )}
        </span>
        <span className="quest-main">
          <span className="quest-name">
            <strong>{quest.name}</strong>
            {quest.is_members === false && <span className="tag tag-f2p">F2P</span>}
            {quest.quest_type === "miniquest" && <span className="tag">Miniquest</span>}
            {quest.quest_type === "subquest" && <span className="tag">Subquest</span>}
          </span>
          {facts.length > 0 && <small className="quest-facts">{facts.join(" · ")}</small>}
          {quest.optimal_note && state !== "done" && (
            <small className="quest-note">{quest.optimal_note}</small>
          )}
          {isBlocked(quest) && reasons.length > 0 && (
            <small className="quest-reason">
              <Icon name="lock" />
              {reasons.join(", ")}
            </small>
          )}
        </span>
        <span className="quest-side">
          {STATE_LABELS[state] && (
            <span className={`state state-${state}`}>{STATE_LABELS[state]}</span>
          )}
          {quest.difficulty && (
            <span className={`difficulty difficulty-${quest.difficulty.toLowerCase()}`}>
              {quest.difficulty}
            </span>
          )}
        </span>
      </button>
      {children}
    </li>
  );
}

export function ReplayOptions({ page, isDisabled, onStart, onClose }: {
  page: string;
  isDisabled: boolean;
  onStart: () => void;
  onClose: () => void;
}) {
  const { rsn } = useAccount();
  const bar = useRef<HTMLDivElement>(null);
  useEffect(() => {
    bar.current?.scrollIntoView?.({ block: "nearest" });
  }, []);
  return (
    <div ref={bar} className="replay actions">
      <span>Already completed on {rsn}</span>
      <WikiLink url={wikiUrl(page)}>Read on Wiki</WikiLink>
      <button type="button" disabled={isDisabled} onClick={onStart}>
        Start guide run anyway
      </button>
      <button type="button" className="icon-button quiet" aria-label="Close replay options" onClick={onClose}>
        <Icon name="x" />
      </button>
    </div>
  );
}
