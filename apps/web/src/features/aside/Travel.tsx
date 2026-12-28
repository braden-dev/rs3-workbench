import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { accountKey, useAccountParam, useRecordUnlocks } from "../../api/hooks";
import { api, data, type Requirement, type TravelOption } from "../../api/client";
import { useWorkspace } from "../../state/workspace";
import { Empty, Pending, RequirementItem, StatusChip } from "../../ui/bits";
import { useSettled } from "../../ui/format";
import { Icon } from "../../ui/icons";
import { WikiLink } from "../wiki/WikiLink";

export const AVAILABILITY = {
  available: { status: "met", label: "You have this" },
  unknown: { status: "unknown", label: "Unconfirmed" },
  locked: { status: "unmet", label: "Locked" },
} as const;

export function TravelPanel({ initialPlace }: { initialPlace: string }) {
  const { inspect } = useWorkspace();
  const [place, setPlace] = useState(initialPlace);
  const q = useSettled(place.trim());
  const { account_id } = useAccountParam();
  const travel = useQuery({
    queryKey: accountKey(account_id, "travel", q),
    queryFn: () => data(api.GET("/api/travel", { params: { query: { account_id, q } } })),
    enabled: q !== "",
  });
  return (
    <div>
      <label className="field">
        <span>Go to</span>
        <input type="search" value={place} onChange={(event) => setPlace(event.target.value)} />
      </label>
      {/* Not for the first one: this is what is left when there is no map of it. */}
      {q !== "" && q !== initialPlace.trim() && (
        <button
          type="button"
          className="link"
          onClick={() => inspect({ kind: "place", name: q })}
        >
          See &ldquo;{q}&rdquo; on the map
        </button>
      )}
      {q !== "" && !travel.data && (
        <Pending error={travel.error} onRetry={() => void travel.refetch()} />
      )}
      {travel.data?.length === 0 && (
        <Empty>No teleport on record goes near &ldquo;{q}&rdquo;. Try the town or area it is in.</Empty>
      )}
      <TravelList options={travel.data ?? []} />
    </div>
  );
}

export function TravelList({ options }: { options: TravelOption[] }) {
  return (
    <ul className="travel">
      {options.map((option) => (
        <li key={option.id} className={`route route-${AVAILABILITY[option.availability].status}`}>
          <div className="route-head">
            <strong>{option.name}</strong>
            <StatusChip {...AVAILABILITY[option.availability]} />
          </div>
          <TravelDetails option={option} />
        </li>
      ))}
    </ul>
  );
}

/** Where it leads exactly, and what it takes. */
export function TravelDetails({ option }: { option: TravelOption }) {
  return (
    <>
      <p className="destination">
        <Icon name="map-pin" /> {option.destination}{" "}
        <WikiLink url={option.url} about={option.name} />
      </p>
      {option.notes && <p className="muted">{option.notes}</p>}
      {option.requirements.length > 0 && (
        <ul className="requirements">
          {option.requirements.map((check) => (
            <RequirementItem key={check.label} check={check}>
              {check.unlock_key && <UnlockAnswer unlockKey={check.unlock_key} check={check} />}
            </RequirementItem>
          ))}
        </ul>
      )}
    </>
  );
}

/** The same answers without a look at the details, if there is but one thing to say. */
export function QuickAnswer({ option }: { option: TravelOption }) {
  const [check, ...others] = option.requirements.filter(
    ({ unlock_key, status }) => unlock_key && status === "unknown",
  );
  if (option.availability !== "unknown" || !check?.unlock_key || others.length > 0) return null;
  return <UnlockAnswer unlockKey={check.unlock_key} check={check} />;
}

/** Jagex doesn't publish these, so the player says. */
function UnlockAnswer({ unlockKey, check }: { unlockKey: string; check: Requirement }) {
  const { record, isPending } = useRecordUnlocks();
  const option = (label: string, answer: boolean | null) => (
    <button
      type="button"
      className="link"
      title={check.label}
      disabled={isPending}
      onClick={(event) => {
        // This very button is about to go.
        event.currentTarget.closest(".route")?.querySelector<HTMLElement>(".way")?.focus();
        record({ [unlockKey]: answer });
      }}
    >
      {label}
    </button>
  );
  return (
    <span className="unlock-answer">
      {check.status !== "met" && option("I have this", true)}
      {check.status !== "unmet" && option("Don’t have", false)}
      {check.status !== "unknown" && option("Not sure", null)}
    </span>
  );
}
