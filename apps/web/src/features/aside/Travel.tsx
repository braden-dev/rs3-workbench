import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { accountKey, useAccountParam, useAction } from "../../api/hooks";
import { api, data, type Requirement, type TravelOption } from "../../api/client";
import { useAccount } from "../../state/account";
import { Empty, Pending, RequirementItem, StatusChip } from "../../ui/bits";
import { useSettled } from "../../ui/format";
import { Icon } from "../../ui/icons";
import { WikiLink } from "../wiki/WikiLink";

const AVAILABILITY = {
  available: { status: "met", label: "You have this" },
  unknown: { status: "unknown", label: "Unconfirmed" },
  locked: { status: "unmet", label: "Locked" },
} as const;

export function TravelPanel({ initialPlace }: { initialPlace: string }) {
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
            <WikiLink url={option.url} about={option.name} />
          </div>
          <p className="destination">
            <Icon name="map-pin" /> {option.destination}
          </p>
          {option.notes && <p className="muted">{option.notes}</p>}
          <ul className="requirements">
            {option.requirements.map((check) => (
              <RequirementItem key={check.label} check={check}>
                {check.unlock_key && <UnlockAnswer unlockKey={check.unlock_key} check={check} />}
              </RequirementItem>
            ))}
          </ul>
        </li>
      ))}
    </ul>
  );
}

/** Jagex doesn't publish these, so the player says. */
function UnlockAnswer({ unlockKey, check }: { unlockKey: string; check: Requirement }) {
  const account = useAccount();
  const client = useQueryClient();
  const record = useAction(
    (answer: boolean | null) =>
      data(
        api.PUT("/api/accounts/{account_id}/unlocks", {
          params: { path: { account_id: account.id } },
          body: { [unlockKey]: answer },
        }),
      ),
    { onSuccess: () => void client.invalidateQueries({ queryKey: ["accounts"] }) },
  );
  const option = (label: string, answer: boolean | null) => (
    <button
      type="button"
      className="link"
      disabled={record.isPending}
      onClick={() => record.mutate(answer)}
    >
      {label}
    </button>
  );
  return (
    <span className="unlock-answer">
      {check.status !== "met" && option("I have this", true)}
      {check.status !== "unmet" && option("I don't", false)}
      {check.status !== "unknown" && option("Not sure", null)}
    </span>
  );
}
