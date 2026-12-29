import type { RouteTravel } from "../../api/client";
import { useWorkspace } from "../../state/workspace";
import { formatNumber } from "../../ui/format";
import { Icon } from "../../ui/icons";

const HAVE: Record<RouteTravel["status"], string> = {
  met: "You have this",
  unknown: "Unconfirmed",
  unmet: "Locked",
};

/** The teleport that ends nearest to a source. Leads to the source on the map, and all ways there. */
export function NearestTravel({ travel, place }: { travel: RouteTravel; place?: string }) {
  const { inspect } = useWorkspace();
  const { name, status, distance_tiles, direction, requirements } = travel;
  const target = travel.place ?? place;
  const distance =
    distance_tiles != null &&
    [`${formatNumber(distance_tiles)} tiles`, distance_tiles > 0 && direction]
      .filter(Boolean)
      .join(" ");
  // That one has it goes without saying where there is something better to say.
  const details = [distance, (!distance || status !== "met") && HAVE[status]].filter(Boolean);
  const missing = status !== "met" ? requirements ?? [] : [];
  const needs = missing.length
    ? `Needs ${missing.map((need) => need.replace(/^Completed: /, "")).join(" · ")}`
    : "";
  const title = [needs, target && `See ${target} on the map`].filter(Boolean).join(". ");
  return (
    <p className="nearest">
      <span className="nearest-label">Nearest teleport</span>
      <button
        type="button"
        className={`filter nearest-travel nearest-${status}`}
        title={title || undefined}
        disabled={!target}
        onClick={() => target && inspect({ kind: "place", name: target })}
      >
        <Icon name="map-pin" />
        <span>{[name, ...details].join(" · ")}</span>
      </button>
      {needs && <small className="muted">{needs}</small>}
    </p>
  );
}
