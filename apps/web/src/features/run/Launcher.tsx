import { useDeferredValue, useMemo } from "react";
import { useQuests, useSyncStats } from "../../api/hooks";
import { type Quest, type RunSummary } from "../../api/client";
import { useAccount } from "../../state/account";
import { useWorkspace } from "../../state/workspace";
import { Empty, Pending } from "../../ui/bits";
import { Icon } from "../../ui/icons";
import { QuestRow } from "./QuestRow";
import { QuestStats } from "./QuestStats";
import { trackedQuest } from "./displayedRun";
import {
  filterQuests,
  groupQuests,
  INITIAL_VIEW,
  needsProgress,
  searchQuests,
  SORT_LABELS,
  sortQuests,
  type QuestSort,
  type QuestView,
} from "./quests";

/** Nothing until it has loaded, always the same one so that it doesn't count as a change. */
const NO_QUESTS: Quest[] = [];

/** Every quest there is, to find the next one in and start it. */
export function Launcher({ runs }: { runs: RunSummary[] }) {
  const { openQuest, questView: view, changeQuestView: change } = useWorkspace();
  const catalogue = useQuests();
  const quests = catalogue.data ?? NO_QUESTS;
  // Known only after a sync that found any, which a private profile prevents.
  const isSynced = quests.some((quest) => quest.progress != null);
  const shownView = useDeferredValue(view);
  const { found, shown, groups } = useMemo(() => {
    const found = searchQuests(quests, shownView.text);
    const shown = sortQuests(filterQuests(found, shownView, isSynced), shownView.sort);
    return { found, shown, groups: groupQuests(shown, shownView.sort) };
  }, [quests, shownView, isSynced]);

  const title = view.text.trim();
  const showAll = () => change({ ...INITIAL_VIEW, text: view.text, sort: view.sort });

  return (
    <section className="quests" aria-label="All quests">
      <h2>All quests</h2>
      <QuestStats quests={quests} isSynced={isSynced} />
      <div className="panel quest-controls">
        <div className="quest-search">
          <SearchBox text={view.text} onChange={(text) => change({ text })} />
          <select
            aria-label="Sort by"
            value={view.sort}
            onChange={(event) => change({ sort: event.target.value as QuestSort })}
          >
            {Object.entries(SORT_LABELS).map(([value, label]) => (
              <option key={value} value={value}>
                {label}
              </option>
            ))}
          </select>
        </div>
        <Filters view={view} onChange={change} />
        {!isSynced && quests.length > 0 && needsProgress(view) && <SyncHint />}
        {view.sort === "optimal" && <OrderNote />}
      </div>
      {!catalogue.data && (
        <Pending error={catalogue.error} onRetry={() => void catalogue.refetch()} />
      )}
      {catalogue.data?.length === 0 && (
        <Empty>
          No quests are saved yet. Load the sample data in Settings, sync this character, or type a
          quest&rsquo;s exact name.
        </Empty>
      )}
      {quests.length > 0 && (
        <p className="quest-count muted" role="status">
          {shown.length} of {quests.length} quests
          {shown.length < found.length && (
            <>
              {` · ${found.length - shown.length} hidden by filters `}
              <button type="button" className="link" onClick={showAll}>
                Show all
              </button>
            </>
          )}
        </p>
      )}

      {groups.map((group) => (
        <section key={group.title} className="quest-group">
          {group.title && (
            <h3>
              {group.title} <small>{group.quests.length}</small>
            </h3>
          )}
          <ul className="quest-list">
            {group.quests.map((quest) => (
              <QuestRow
                key={quest.page}
                quest={quest}
                tracked={trackedQuest(runs, quest.page)}
                onOpen={() => openQuest(quest.page)}
              />
            ))}
          </ul>
        </section>
      ))}

      {title && found.length === 0 && !catalogue.isPending && (
        <button type="button" onClick={() => openQuest(title)}>
          <Icon name="search" />
          Look for a &ldquo;{title}&rdquo; guide on the wiki
        </button>
      )}
    </section>
  );
}

function SearchBox({ text, onChange }: { text: string; onChange: (text: string) => void }) {
  return (
    <div className="search-box">
      <Icon name="search" />
      <input
        type="search"
        aria-label="Search quests by name, series or start area"
        value={text}
        maxLength={150}
        placeholder="Search quests"
        autoComplete="off"
        onChange={(event) => onChange(event.target.value)}
      />
      {text !== "" && (
        <button type="button" className="icon-button quiet" aria-label="Clear search" onClick={() => onChange("")}>
          <Icon name="x" />
        </button>
      )}
    </div>
  );
}

function Filters({ view, onChange }: {
  view: QuestView;
  onChange: (changes: Partial<QuestView>) => void;
}) {
  const pill = (label: string, isOn: boolean, changes: Partial<QuestView>, title?: string) => (
    <button
      type="button"
      className="filter"
      aria-pressed={isOn}
      title={title}
      onClick={() => onChange(changes)}
    >
      {label}
    </button>
  );
  const membersPill = (label: string, members: "f2p" | "members") =>
    pill(label, view.members === members, { members: view.members === members ? "all" : members });
  return (
    <div className="filters" role="group" aria-label="Filters">
      {pill("Ready to start", view.ready, { ready: !view.ready })}
      {pill("In progress", view.inProgress, { inProgress: !view.inProgress })}
      {pill("Hide completed", view.hideCompleted, { hideCompleted: !view.hideCompleted })}
      {pill("Playable", view.playable, { playable: !view.playable }, "Hide what is known to be locked")}
      {membersPill("F2P", "f2p")}
      {membersPill("Members", "members")}
      {pill("Miniquests", view.miniquests, { miniquests: !view.miniquests }, "Include miniquests")}
    </div>
  );
}

function SyncHint() {
  const sync = useSyncStats();
  return (
    <p className="notice notice-hint">
      Sync stats to filter by progress &amp; eligibility.{" "}
      <button type="button" className="link" disabled={sync.isPending} onClick={() => sync.mutate(undefined)}>
        {sync.isPending ? "Syncing…" : "Sync now"}
      </button>
    </p>
  );
}

/** The guide is written with a main account in mind, and doesn't say so. */
function OrderNote() {
  const { account_mode, rsn } = useAccount();
  if (account_mode === "main") return null;
  return (
    <p className="muted">
      The wiki&rsquo;s order doesn&rsquo;t allow for ironman limits, such as having no Grand Exchange.
      What is ready or locked is worked out for {rsn}.
    </p>
  );
}
