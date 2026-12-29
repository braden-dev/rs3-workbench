import type { Quest, QuickGuide, RunSummary } from "../../api/client";
import { useWorkspace } from "../../state/workspace";
import { wikiUrl } from "../wiki/links";
import { WikiLink } from "../wiki/WikiLink";
import { STATE_LABELS, TrackingBadge } from "./QuestRow";
import { trackedQuest } from "./displayedRun";
import { questState } from "./quests";

export function SubquestPicker({ guide, quests, runs }: {
  guide: QuickGuide;
  quests: Quest[];
  runs: RunSummary[];
}) {
  const { openQuest } = useWorkspace();
  const completed = quests.some((q) => q.page === guide.quest_page && q.progress === "COMPLETED");
  return (
    <section className="panel subquests" aria-label={`Subquests of ${guide.quest_page}`}>
      <header>
        <h1>{guide.quest_page}</h1>
        {completed && <span className="badge completed-in-game">Completed in-game</span>}
        <WikiLink url={wikiUrl(guide.quest_page)}>Wiki overview</WikiLink>
      </header>
      <p className="muted">Each part has its own guide.</p>
      <ol>
        {guide.subquests?.map(({ page, title }) => {
          const quest = quests.find((q) => q.page === page);
          const state = quest ? questState(quest) : "unknown";
          return (
            <li key={page}>
              <button type="button" className="quiet" onClick={() => openQuest(page)}>
                <span className="subquest-name">
                  {title}
                  {state === "locked" && <small className="quest-reason">{quest?.locked_reasons?.join(", ")}</small>}
                </span>
                <span className={`state state-${state}`}>{STATE_LABELS[state] ?? "Unknown"}</span>
                <TrackingBadge run={trackedQuest(runs, page)} />
              </button>
            </li>
          );
        })}
      </ol>
    </section>
  );
}
