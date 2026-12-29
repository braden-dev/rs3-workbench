import type { Quest, RunSummary } from "../../api/client";
import { Icon } from "../../ui/icons";
import { isBlocked, questState, type QuestState } from "./quests";

/** Nothing for "unknown": saying so on each of hundreds of rows would tell nobody anything. */
export const STATE_LABELS: Record<QuestState, string | null> = {
  started: "In progress in-game",
  ready: "Ready",
  unknown: null,
  locked: "Locked",
  done: "Completed",
};

interface Props {
  quest: Quest;
  tracked?: RunSummary;
  onOpen: () => void;
}

export function TrackingBadge({ run }: { run?: RunSummary }) {
  return run ? <span className="state state-tracked">Tracked · {run.steps_checked}/{run.steps_total}</span> : null;
}

export function QuestRow({ quest, tracked, onOpen }: Props) {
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
        title={quest.has_guide ? undefined : "Open a guide from the wiki"}
        onClick={onOpen}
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
          <TrackingBadge run={tracked} />
          {quest.difficulty && (
            <span className={`difficulty difficulty-${quest.difficulty.toLowerCase()}`}>
              {quest.difficulty}
            </span>
          )}
        </span>
      </button>
    </li>
  );
}
