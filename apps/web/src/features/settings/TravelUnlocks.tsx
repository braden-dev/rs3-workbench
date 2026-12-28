import { ApiError, type TravelUnlock } from "../../api/client";
import { useRecordUnlocks, useTravelUnlocks } from "../../api/hooks";
import { Pending } from "../../ui/bits";
import { Icon } from "../../ui/icons";

/** Jagex publishes none of this, and every route depends on it. So it is quick to say. */
export function TravelUnlocks() {
  const unlocks = useTravelUnlocks();
  const isTooOld = unlocks.error instanceof ApiError && unlocks.error.status === 404;
  return (
    <section className="panel" aria-label="Lodestones & Travel Unlocks">
      <header className="panel-head">
        <h2>Lodestones &amp; Travel Unlocks</h2>
        {unlocks.data && <Count unlocks={unlocks.data} />}
      </header>
      {unlocks.data ? (
        <Answers unlocks={unlocks.data} />
      ) : isTooOld ? (
        <p className="muted">
          This server is from before 0.3.1, and can&rsquo;t list them. You can still answer for each
          teleport where it is suggested.
        </p>
      ) : (
        <Pending error={unlocks.error} onRetry={() => void unlocks.refetch()} />
      )}
    </section>
  );
}

const isLodestone = ({ group }: TravelUnlock) => group === "lodestone";

function Count({ unlocks }: { unlocks: TravelUnlock[] }) {
  const lodestones = unlocks.filter(isLodestone);
  const active = lodestones.filter(({ answer }) => answer);
  return (
    <small>
      {active.length} of {lodestones.length} lodestones
    </small>
  );
}

function Answers({ unlocks }: { unlocks: TravelUnlock[] }) {
  const { record, recordAll, undo, canUndo, isPending, isPendingForAll } = useRecordUnlocks();
  const lodestones = unlocks.filter(isLodestone);
  const items = unlocks.filter((unlock) => !isLodestone(unlock));
  const toMark = lodestones.filter(({ reachable, answer }) => reachable === "met" && !answer);
  const answered = unlocks.filter(({ answer }) => answer !== null);
  const isUnsure = lodestones.some(({ reachable }) => reachable === "unknown");

  const answerAll = (all: TravelUnlock[], answer: boolean | null) =>
    recordAll(Object.fromEntries(all.map(({ key }) => [key, answer])));
  const switches = {
    isDisabled: isPendingForAll,
    onToggle: ({ key, answer }: TravelUnlock) => record({ [key]: !answer }),
  };
  return (
    <>
      <p className="muted">
        The game doesn&rsquo;t say which lodestones you have activated or what you own. Routes go by
        what you mark here. Lumbridge&rsquo;s lodestone always works.
      </p>
      <div className="actions">
        <button
          type="button"
          className="primary-action"
          disabled={isPending || toMark.length === 0}
          onClick={() => answerAll(toMark, true)}
        >
          Mark reachable lodestones unlocked
        </button>
        <button
          type="button"
          className="quiet"
          disabled={isPending || answered.length === 0}
          onClick={() => answerAll(answered, null)}
        >
          Reset all
        </button>
        {canUndo && (
          <button type="button" className="quiet" disabled={isPending} onClick={undo}>
            Undo
          </button>
        )}
      </div>
      {isUnsure && (
        <p className="muted">
          Some lodestones need a quest. Sync your stats, and they are marked too if it is done.
        </p>
      )}
      <Group title="Lodestones" unlocks={lodestones} {...switches} />
      <Group title="Items & Networks" unlocks={items} {...switches} />
    </>
  );
}

const MEANING = {
  true: { status: "met", mark: "✓", title: "You have this" },
  false: { status: "unmet", mark: "✕", title: "You don’t have this" },
  null: { status: "unknown", mark: "?", title: "Unconfirmed" },
} as const;

function Group({ title, unlocks, isDisabled, onToggle }: {
  title: string;
  unlocks: TravelUnlock[];
  isDisabled: boolean;
  onToggle: (unlock: TravelUnlock) => void;
}) {
  return (
    <div className="unlocks">
      <h3>{title}</h3>
      <ul className="filters" aria-label={title}>
        {unlocks.map((unlock) => {
          const { status, mark, title: meaning } = MEANING[`${unlock.answer}`];
          const isOutOfReach = unlock.reachable === "unmet";
          const needs = unlock.requirements.map(({ label }) => label).join(", ");
          return (
            <li key={unlock.key}>
              <button
                type="button"
                className={`filter unlock unlock-${status}`}
                aria-pressed={unlock.answer === true}
                disabled={isDisabled}
                title={isOutOfReach ? `${meaning}. ${needs}` : meaning}
                onClick={() => onToggle(unlock)}
              >
                <span className={`mark mark-${status}`} aria-hidden="true">
                  {mark}
                </span>
                {unlock.label.replace(/ lodestone$/, "")}{" "}
                {isOutOfReach && (
                  <small>
                    <Icon name="lock" /> {needs.replace(/(Completed|Started): /g, "")}
                  </small>
                )}
              </button>
            </li>
          );
        })}
      </ul>
    </div>
  );
}
