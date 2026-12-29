import { useQuery } from "@tanstack/react-query";
import { accountKey, useAccountParam } from "../../api/hooks";
import { api, data, type ItemNeed } from "../../api/client";
import { useWorkspace } from "../../state/workspace";
import { Pending, RequirementItem, StatusChip } from "../../ui/bits";
import { Icon } from "../../ui/icons";
import { wikiPlace } from "../wiki/links";
import { WikiLink } from "../wiki/WikiLink";
import type { GuideView } from "./displayedRun";

/** What a quest run needs, checked against the current character. */
function usePrep(run: GuideView) {
  const query = useAccountParam();
  return useQuery({
    queryKey: accountKey(query.account_id, "prep", run.id, run.title),
    queryFn: () => !run.id
      ? data(api.GET("/api/quests/prep", { params: { query: { ...query, quest: run.title } } }))
      : data(
        api.GET("/api/quests/runs/{run_id}/prep", {
          params: { query, path: { run_id: run.id } },
        }),
      ),
  });
}

export function Prep({ run }: { run: GuideView }) {
  const { inspect, openQuest } = useWorkspace();
  const { data: prep, error, refetch } = usePrep(run);
  if (!prep) return error ? <Pending error={error} onRetry={() => void refetch()} /> : null;
  const met = prep.requirements.filter((check) => check.status === "met").length;
  const summary = [
    prep.requirements.length > 0 && `${met} of ${prep.requirements.length} requirements met`,
    prep.items.length > 0 && count(prep.items.length, "item"),
    prep.kills.length > 0 && count(prep.kills.length, "fight"),
  ].filter(Boolean);
  return (
    <details className="panel prep" open={run.steps_checked === 0}>
      <summary>
        <h2>Before you go</h2>
        <StatusChip status={prep.status} />
        <small>{summary.join(" · ")}</small>
      </summary>
      <p className="muted">
        {[prep.start, prep.difficulty, prep.length].filter(Boolean).join(" · ")}{" "}
        <WikiLink url={prep.url} />
      </p>
      {prep.start && (
        <button
          type="button"
          className="filter locate"
          onClick={() => inspect({ kind: "place", name: wikiPlace(prep.url)?.page ?? run.title })}
        >
          <Icon name="map-pin" />
          Locate start
        </button>
      )}
      {prep.warn_combat && (
        <p className="risk risk-warn">
          Hardcore: this quest has fights. Check each one below before you start it.
        </p>
      )}
      <ul className="requirements">
        {prep.requirements.map((check, index) => {
          const page = check.quest;
          const label = page && check.status !== "met" ? (
            <button
              type="button"
              className="link entity"
              aria-label={`Open ${check.label}`}
              onClick={() => openQuest(page, run.target_entity ?? run.title)}
            >
              {check.label} <Icon name="arrow-right" />
            </button>
          ) : check.label;
          return <RequirementItem key={index} check={check} label={label} />;
        })}
      </ul>
      {prep.items.length > 0 && (
        <>
          <h3>Items</h3>
          <ul className="needs">
            {prep.items.map((item) => (
              <NeededItem key={item.text} item={item} />
            ))}
          </ul>
        </>
      )}
      {prep.kills.length > 0 && (
        <>
          <h3>Fights</h3>
          <ul>
            {prep.kills.map((kill) => (
              <li key={kill}>{kill}</li>
            ))}
          </ul>
        </>
      )}
      {prep.recommended.length > 0 && (
        <details>
          <summary>Recommended ({prep.recommended.length})</summary>
          <ul>
            {prep.recommended.map((line) => (
              <li key={line}>{line}</li>
            ))}
          </ul>
        </details>
      )}
    </details>
  );
}

const count = (number: number, what: string) => `${number} ${what}${number === 1 ? "" : "s"}`;

/** What the next unfinished part of the guide needs, so it can be fetched on the way. */
export function BringNext({ run, section }: { run: GuideView; section: string }) {
  const sections = usePrep(run).data?.sections ?? [];
  const here = sections.findIndex((part) => part.title === section);
  if (here < 0) return null;
  const next = sections.slice(here + 1).find((part) => part.items.length > 0 && !part.is_done);
  if (!next) return null;
  return (
    <div className="bring-next">
      <h2>Bring next</h2>
      <p>For {next.title}:</p>
      <ul className="needs">
        {next.items.map((item) => (
          <NeededItem key={item.text} item={item} />
        ))}
      </ul>
    </div>
  );
}

function NeededItem({ item }: { item: ItemNeed }) {
  const { inspect } = useWorkspace();
  if (!item.is_entity) return <li>{item.text}</li>;
  return (
    <li>
      <button
        type="button"
        className="link entity"
        onClick={() => inspect({ kind: "item", name: item.name, quantity: item.quantity })}
      >
        {item.text}
      </button>
    </li>
  );
}
