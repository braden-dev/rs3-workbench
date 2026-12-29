import { useDeferredValue, useMemo, useState } from "react";
import { useAccountParam, useAction, useQuests, useSyncStats } from "../../api/hooks";
import { api, data, type Quest, type QuestHub, type Run } from "../../api/client";
import { useAccount } from "../../state/account";
import { useWorkspace } from "../../state/workspace";
import { Empty, Pending } from "../../ui/bits";
import { Icon } from "../../ui/icons";
import { QuestRow, ReplayOptions } from "./QuestRow";
import { QuestStats } from "./QuestStats";
import { SubquestPicker } from "./SubquestPicker";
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

interface Props {
  /** The active run, which a new one can either pause or hang off as a detour. */
  parent: Run | null;
  onDone: (run: Run) => void;
}

/** Nothing until it has loaded, always the same one so that it doesn't count as a change. */
const NO_QUESTS: Quest[] = [];

/** Every quest there is, to find the next one in and start it. */
export function Launcher({ parent, onDone }: Props) {
  const query = useAccountParam();
  const [replay, setReplay] = useState<string | null>(null);
  const { questView: view, changeQuestView: change } = useWorkspace();
  const [asDetour, setAsDetour] = useState(false);
  // The last one asked for that turned out to have only subquests, by the name it was asked by.
  const [opened, setOpened] = useState<{ quest: string; hub: QuestHub } | null>(null);
  const catalogue = useQuests();
  const quests = catalogue.data ?? NO_QUESTS;
  // Known only after a sync that found any, which a private profile prevents.
  const isSynced = quests.some((quest) => quest.progress != null);
  const detourOf = asDetour ? parent : null;

  const shownView = useDeferredValue(view);
  const { found, shown, groups } = useMemo(() => {
    const found = searchQuests(quests, shownView.text);
    const shown = sortQuests(filterQuests(found, shownView, isSynced), shownView.sort);
    return { found, shown, groups: groupQuests(shown, shownView.sort) };
  }, [quests, shownView, isSynced]);

  const launch = useAction(
    (quest: string) =>
      data(
        api.POST("/api/quests/launch", {
          params: { query },
          body: {
            quest,
            parent_run_id: detourOf?.id ?? null,
            expected_version: detourOf?.version ?? null,
          },
        }),
      ),
    {
      onSuccess: (result, quest) => {
        if ("subquests" in result) setOpened({ quest, hub: result });
        else onDone(result);
      },
    },
  );
  const startPlain = useAction(
    (title: string) =>
      data(api.POST("/api/runs", { params: { query }, body: { title, steps: [] } })),
    { onSuccess: onDone },
  );
  const isBusy = launch.isPending || startPlain.isPending;
  const title = view.text.trim();
  const start = (quest: string) => {
    setReplay(null);
    setOpened(null);
    // Opening what is open already is how it is closed.
    if (quest !== opened?.quest) launch.mutate(quest);
  };
  const picker = opened && (
    <SubquestPicker
      hub={opened.hub}
      quests={quests}
      isDisabled={isBusy}
      onStart={(page) => launch.mutate(page)}
      onClose={() => setOpened(null)}
    />
  );
  // Below its own row, unless it was looked up by name or has been filtered out since.
  const isInList = shown.some((quest) => quest.page === opened?.quest);
  const showAll = () => change({ ...INITIAL_VIEW, text: view.text, sort: view.sort });

  return (
    <section className="quests" aria-label="Quests">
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
        {parent && (
          <label className="check">
            <input type="checkbox" checked={asDetour} onChange={(e) => setAsDetour(e.target.checked)} />
            <span>
              As detour from {parent.title}
              <small>
                {asDetour ? "It waits where it is until you're back" : "Otherwise a new run pauses it"}
              </small>
            </span>
          </label>
        )}
      </div>

      {launch.isPending && (
        <p className="notice" role="status">
          Opening {launch.variables}…
        </p>
      )}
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

      {picker && !isInList && <div className="panel">{picker}</div>}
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
                isDisabled={isBusy}
                onStart={() => {
                  if (quest.progress !== "COMPLETED" || opened?.quest === quest.page) {
                    start(quest.page);
                  } else {
                    setOpened(null);
                    setReplay(replay === quest.page ? null : quest.page);
                  }
                }}
              >
                {quest.page === opened?.quest ? picker : quest.page === replay && quest.progress === "COMPLETED" && (
                  <ReplayOptions
                    page={quest.page}
                    isDisabled={isBusy}
                    onStart={() => start(quest.page)}
                    onClose={() => setReplay(null)}
                  />
                )}
              </QuestRow>
            ))}
          </ul>
        </section>
      ))}

      {title !== "" && (
        <div className="actions">
          {found.length === 0 && !catalogue.isPending && (
            <button type="button" disabled={isBusy} onClick={() => start(title)}>
              <Icon name="search" />
              Look for a &ldquo;{title}&rdquo; guide on the wiki
            </button>
          )}
          <button
            type="button"
            disabled={isBusy || asDetour}
            title="No checklist, but pins and detours work"
            onClick={() => startPlain.mutate(title)}
          >
            Start &ldquo;{title}&rdquo; as a plain run
          </button>
        </div>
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
        maxLength={200}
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
