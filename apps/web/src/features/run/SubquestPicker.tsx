import { useEffect, useRef, useState } from "react";
import type { Quest, QuestHub } from "../../api/client";
import { Icon } from "../../ui/icons";
import { WikiLink } from "../wiki/WikiLink";
import { ReplayOptions, STATE_LABELS } from "./QuestRow";
import { questState } from "./quests";

interface Props {
  hub: QuestHub;
  /** The catalogue, which knows how far along this character is with each. */
  quests: Quest[];
  isDisabled: boolean;
  onStart: (page: string) => void;
  onClose: () => void;
}

/** For a quest such as Recipe for Disaster, whose guide only leads to those of its subquests. */
export function SubquestPicker({ hub, quests, isDisabled, onStart, onClose }: Props) {
  const [replay, setReplay] = useState<string | null>(null);
  const section = useRef<HTMLElement>(null);
  // It can open below what is on screen, at the end of a long list.
  useEffect(() => {
    section.current?.scrollIntoView?.({ block: "nearest" });
  }, []);
  return (
    <section ref={section} className="subquests" aria-label={`Subquests of ${hub.quest_page}`}>
      <header>
        <p>
          <strong>{hub.quest_page}</strong> is done in {hub.subquests.length} parts. Each has a guide
          of its own.
        </p>
        <WikiLink url={hub.url}>Wiki overview</WikiLink>
        <button type="button" className="icon-button quiet" aria-label="Close subquests" onClick={onClose}>
          <Icon name="x" />
        </button>
      </header>
      <ol>
        {hub.subquests.map(({ page, title }) => {
          const quest = quests.find((known) => known.page === page);
          const state = quest ? questState(quest) : "unknown";
          return (
            <li key={page}>
              <span className="subquest-name">{title}</span>
              {STATE_LABELS[state] && (
                <span
                  className={`state state-${state}`}
                  title={state === "locked" ? quest?.locked_reasons?.join(", ") : undefined}
                >
                  {STATE_LABELS[state]}
                </span>
              )}
              <button
                type="button"
                disabled={isDisabled}
                aria-label={`Start run: ${title}`}
                aria-expanded={state === "done" ? replay === page : undefined}
                onClick={() => {
                  if (state === "done") setReplay(replay === page ? null : page);
                  else onStart(page);
                }}
              >
                Start run
              </button>
              {state === "done" && replay === page && (
                <ReplayOptions
                  page={page}
                  isDisabled={isDisabled}
                  onStart={() => onStart(page)}
                  onClose={() => setReplay(null)}
                />
              )}
            </li>
          );
        })}
      </ol>
    </section>
  );
}
