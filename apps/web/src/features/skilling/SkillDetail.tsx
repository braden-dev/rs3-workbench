import { SaveToNote } from "../notes/SaveToNote";
import { useQuery } from "@tanstack/react-query";
import { useState, type ReactNode } from "react";
import { api, data } from "../../api/client";
import { accountKey, useAccountParam, useRecordUnlocks } from "../../api/hooks";
import { useAccount } from "../../state/account";
import { useWorkspace } from "../../state/workspace";
import { Empty, Pending } from "../../ui/bits";
import { formatNumber } from "../../ui/format";
import { Icon } from "../../ui/icons";
import { useAssistant } from "../chat/enabled";
import { NearestTravel } from "../items/NearestTravel";
import { WikiLink } from "../wiki/WikiLink";
import { SkillIcon } from "./Goals";
import type { Detail, Overview } from "./skillingHelpers";

const groups = [
  ["close", "Close — worth unlocking first"],
  ["unlocked", "Unlocked"],
  ["later", "Later milestones"],
] as const;

export function SkillDetail({ skill, overview, onGoal }: { skill: string; overview: Overview; onGoal: () => void }) {
  const query = useAccountParam();
  const account = useAccount();
  const [assistant] = useAssistant();
  const { record, isPending } = useRecordUnlocks();
  const { setPendingQuestion, setAsideOpen, setAsidePanel, setWikiShown } = useWorkspace();
  const detail = useQuery({
    queryKey: accountKey(query.account_id, "skilling", skill),
    refetchInterval: 5 * 60_000,
    queryFn: () => data(api.GET("/api/skilling/{skill}", { params: { query, path: { skill } } })),
  });
  if (!detail.data) return <Pending error={detail.error} onRetry={() => void detail.refetch()} />;
  const { level, key_unlocks, quest_xp, methods } = detail.data;
  // Older servers sent the general Ironman hub as a training guide.
  const guides = detail.data.guides.filter((guide) => guide.page !== "Ironman Mode/Guide");
  function ask() {
    const from = level === null ? "" : ` from level ${level}`;
    setPendingQuestion(
      `What is the best way to train ${skill}${from} for my account, including unlocks worth getting first?`,
    );
    setWikiShown(false);
    setAsidePanel("ask");
    setAsideOpen(true);
  }
  return (
    <section className="skill-detail" aria-label={`${skill} training`}>
      <div className="panel">
        <header className="panel-head">
          <div>
            <h2>
              <SkillIcon skill={skill} /> {skill} · {level === null ? "Level unknown" : `Level ${level}`}
            </h2>
            {overview.is_synced && <small>Total level {formatNumber(overview.total_level)}</small>}
          </div>
          <SaveToNote kind="skill" name={skill} />
          <button className="filter" type="button" onClick={onGoal}>
            {overview.goals?.some((goal) => goal.skill === skill) ? "Edit goal" : "Set goal"}
          </button>
          {assistant && (
            <button type="button" onClick={ask}>
              <Icon name="sparkles" />
              Ask AI: optimal path
            </button>
          )}
        </header>
        <h3>Wiki training guides</h3>
        <div className="skill-pills">
          {guides.map((guide) => (
            <WikiLink key={guide.page} url={guide.url}>
              {guide.label}
            </WikiLink>
          ))}
        </div>
        {account.account_mode !== "main" && !guides.some((guide) => guide.label === "Ironman") && (
          <small className="muted">
            No separate Ironman guide on the wiki for {skill} — the standard training guide applies.{" "}
            <WikiLink url="https://runescape.wiki/w/Ironman_Mode/Guide">All Ironman guides</WikiLink>
          </small>
        )}
      </div>
      {key_unlocks.length > 0 && (
        <section className="panel">
          <h2>Worth unlocking &amp; boosts</h2>
          {groups.map(([status, title]) => {
            const rows = key_unlocks.filter((entry) => entry.status === status);
            return (
              rows.length > 0 && (
                <section key={status} className={`milestones-${status}`}>
                  <h3>{title}</h3>
                  <ul>
                    {rows.map(({ unlock_key, unlock_state, ...entry }) => (
                      <li key={entry.title}>
                        <WikiLink url={entry.url}>{entry.title}</WikiLink>
                        <SaveToNote kind="wiki" name={entry.wiki_page} label={entry.title} />
                        <p>{entry.why}</p>
                        <Missing needs={entry.missing} />
                        {unlock_key && (
                          <div role="group" className="skill-pills" aria-label={entry.title}>
                            {(["yes", "no"] as const).map((answer) => (
                              <button
                                type="button"
                                key={answer}
                                className="filter"
                                aria-pressed={unlock_state === answer}
                                disabled={isPending}
                                onClick={() => record({ [unlock_key]: answer === "yes" })}
                              >
                                {answer === "yes" ? "I have this" : "Don't have"}
                              </button>
                            ))}
                          </div>
                        )}
                      </li>
                    ))}
                  </ul>
                </section>
              )
            );
          })}
        </section>
      )}
      <QuestXP xp={quest_xp} />
      {Object.values(methods).some((rows) => rows.length > 0) && (
        <section className="panel">
          <h2>Training spots &amp; crops</h2>
          <MethodList title="Available now" methods={methods.available_now} />
          <MethodList title="Coming up next" methods={methods.upcoming_soon} />
          <MethodList title="Needs unlocks" methods={methods.worth_unlocking} />
        </section>
      )}
    </section>
  );
}

function Missing({ needs }: { needs: string[] }) {
  if (!needs.length) return null;
  const missing = needs.map((need) => need.replace(/^Completed: /, "Complete ").replace(/^Needs /, ""));
  return (
    <p className="skill-needs">
      <Icon name="lock" /> {missing.join(" · ")}
    </p>
  );
}

/** Keep long lists of places and distant quests from pushing the next section off screen. */
function ShortList<T>({ rows, render }: { rows: T[]; render: (row: T, index: number) => ReactNode }) {
  const limit = 12;
  const [expanded, setExpanded] = useState(false);
  return (
    <>
      <ul>{rows.slice(0, limit).map(render)}</ul>
      {rows.length > limit && (
        <details onToggle={(event) => setExpanded(event.currentTarget.open)}>
          <summary>Show {rows.length - limit} more</summary>
          {expanded && <ul>{rows.slice(limit).map(render)}</ul>}
        </details>
      )}
    </>
  );
}

function QuestXP({ xp }: { xp: Detail["quest_xp"] }) {
  const { openQuest } = useWorkspace();
  const { ready_now, close_to_unlock, more_locked, choice_lamps } = xp;
  const [showLamps, setShowLamps] = useState(false);
  const reward = (row: (typeof ready_now)[number], index: number) => (
    <li key={`${row.page}-${index}`}>
      <div className="skill-row">
        <button type="button" className="link" onClick={() => openQuest(row.page)}>{row.quest}</button>
        <strong className="skill-xp">
          {formatNumber(row.xp)} XP{row.is_lamp && " lamp"}
        </strong>
        {row.status === "started" && <small>In progress</small>}
        <button
          type="button"
          className="filter"
          aria-label={`Open ${row.quest}`}
          onClick={() => openQuest(row.page)}
        >
          Open guide <Icon name="arrow-right" />
        </button>
      </div>
      <Missing needs={row.missing_requirements} />
      {row.note && <small>{row.note}</small>}
    </li>
  );
  return (
    <section className="panel">
      <h2>Quest XP</h2>
      <h3>Do now</h3>
      {ready_now.length > 0 ? (
        <ShortList rows={ready_now} render={reward} />
      ) : (
        <Empty>
          {xp.is_missing
            ? "Sync Wiki data in Settings to see quest rewards."
            : "No direct XP confirmed ready."}
        </Empty>
      )}
      {close_to_unlock.length > 0 && (
        <section>
          <h3>Close to unlocking</h3>
          <ShortList rows={close_to_unlock} render={reward} />
        </section>
      )}
      {more_locked.length > 0 && (
        <section>
          <h3>More locked quests by XP</h3>
          <ShortList rows={more_locked} render={reward} />
        </section>
      )}
      {choice_lamps.length > 0 && (
        <details onToggle={(event) => setShowLamps(event.currentTarget.open)}>
          <summary>Choice XP lamps ({choice_lamps.length})</summary>
          {showLamps && <ShortList rows={choice_lamps} render={reward} />}
        </details>
      )}
    </section>
  );
}

function MethodList({ title, methods }: { title: string; methods: Detail["methods"]["available_now"] }) {
  const { inspect } = useWorkspace();
  if (!methods.length) return null;
  const placeChip = (name: string, location: string) => (
    <button
      type="button"
      key={location}
      className="filter"
      onClick={() => inspect({ kind: "place", name })}
    >
      <Icon name="map-pin" />
      {location || name}
    </button>
  );
  return (
    <section>
      <h3>{title}</h3>
      <ShortList
        rows={methods}
        render={(method, index) => {
          const { place_name, risk, levels_away, nearest_travel } = method;
          return (
            <li key={index}>
              <div className="skill-row">
                <strong>Level {method.level}</strong>
                <WikiLink url={method.wiki_url}>{method.name}</WikiLink>
                {!!levels_away && (
                  <small>
                    {levels_away} {levels_away === 1 ? "level" : "levels"} away
                  </small>
                )}
                {place_name ? placeChip(place_name, method.location) : method.location}
                {method.other_places.map((place) => placeChip(place.place_name, place.location))}
              </div>
              {method.detail && <small>{method.detail}</small>}
              {risk.level === "dangerous" && (
                <p className="skill-danger">
                  {risk.warn && "Hardcore Ironman warning · "}
                  {risk.reasons.join(" · ")}
                </p>
              )}
              <Missing needs={method.missing_requirements} />
              {nearest_travel && <NearestTravel travel={nearest_travel} place={place_name ?? undefined} />}
            </li>
          );
        }}
      />
    </section>
  );
}
