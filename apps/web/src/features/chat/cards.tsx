import type { ReactNode } from "react";
import type { EvidenceCard, ItemData, PlaceData, WikiData } from "../../api/client";
import { useAccount } from "../../state/account";
import { useWorkspace } from "../../state/workspace";
import { StatusChip } from "../../ui/bits";
import { formatGp } from "../../ui/format";
import { Icon, type IconName } from "../../ui/icons";
import { methodLabel } from "../items/Acquisition";
import { NearestTravel } from "../items/NearestTravel";
import { useWish } from "../items/wish";
import { pictureUrl } from "../map/coords";
import { useDirections } from "../map/directions";
import { InteractiveMap } from "../map/InteractiveMap";
import { Recommended } from "../map/PlaceCard";
import { wikiUrl } from "../wiki/links";
import { WikiLink } from "../wiki/WikiLink";
import "../map/map.css";

const MAX_LOCATIONS = 4;
const MAX_SECTIONS = 6;

/** Something that was found. As more than its facts, if the server sent what that takes. */
export function Card({ card, isOpen }: { card: EvidenceCard; isOpen?: boolean }) {
  switch (card.ui_data?.kind) {
    case "place":
      return <PlaceFound place={card.ui_data} />;
    case "item":
      return <ItemFound found={card.ui_data} />;
    case "wiki":
      return <WikiFound page={card.ui_data} />;
    default:
      return <Facts card={card} isOpen={isOpen} />;
  }
}

function Frame({ kind, icon, title, children }: {
  kind: string;
  icon: IconName;
  title: string;
  children: ReactNode;
}) {
  return (
    <section className={`found found-${kind}`} aria-label={title}>
      <h4>
        <Icon name={icon} />
        {title}
      </h4>
      {children}
    </section>
  );
}

function PlaceFound({ place }: { place: PlaceData }) {
  const { inspect } = useWorkspace();
  const [hasDirections, setDirections] = useDirections();
  const picture = pictureUrl(place.image_url);
  const way = place.travel ?? undefined;
  const where = [place.location_text, place.spot?.map_name].filter(Boolean).join(" · ");
  return (
    <Frame kind="place" icon="map-pin" title={place.title}>
      <div className="found-head">
        {picture && (
          <img
            src={picture}
            alt={place.image_alt || place.title}
            referrerPolicy="no-referrer"
            decoding="async"
            // Without it, the words have the room.
            onError={(event) => (event.currentTarget.hidden = true)}
          />
        )}
        <div>
          {where && <p className="destination">{where}</p>}
          {place.summary && <p className="found-summary">{place.summary}</p>}
        </div>
      </div>
      {way && <Recommended option={way} isBest />}
      {place.spot && (
        <InteractiveMap
          spot={place.spot}
          version={place.map_version}
          option={way}
          hasDirections={hasDirections}
          onDirections={setDirections}
        />
      )}
      <footer className="actions">
        <button type="button" onClick={() => inspect({ kind: "place", name: place.page })}>
          <Icon name="search" />
          Open in Lookup
        </button>
        <WikiLink url={place.url} />
      </footer>
    </Frame>
  );
}

function ItemFound({ found }: { found: ItemData }) {
  const { inspect } = useWorkspace();
  const { group_id } = useAccount();
  const quantity = found.quantity ?? 1;
  // One each, so that either says for itself whether it has been done.
  const own = useWish(found.item, quantity);
  const group = useWish(found.item, quantity);
  const route = found.best_route;
  const able = found.teammates.filter((mate) => mate.status === "met");
  const price =
    route?.total_cost_gp != null ? `${formatGp(route.total_cost_gp)} in total` : route?.price_text;
  const onLists = [
    found.is_on_wishlist && "On your wishlist",
    found.is_on_group_wishlist && "On the group list",
  ].filter(Boolean);
  return (
    <Frame kind="item" icon="pouch" title={quantity > 1 ? `${quantity} × ${found.item}` : found.item}>
      {route ? (
        <div className="route-head">
          <span className={`method method-${route.method}`}>{methodLabel(route.method)}</span>
          <strong>{route.title}</strong>
          {route.status === "met" ? (
            <StatusChip status="met" label="Best for you" />
          ) : (
            <StatusChip status={route.status} />
          )}
          {price && <small>{price}</small>}
          {route.method === "spawn" && <small>Free pickup</small>}
        </div>
      ) : (
        <p className="muted">No source on record that this character can use.</p>
      )}
      {route && route.locations.length > 0 && (
        <ul className="locations" aria-label="Where">
          {route.locations.slice(0, MAX_LOCATIONS).map((place) => (
            <li key={place}>
              <button
                type="button"
                className="filter"
                title={`${place} on the map`}
                onClick={() => inspect({ kind: "place", name: place })}
              >
                <Icon name="map-pin" />
                {place}
              </button>
            </li>
          ))}
        </ul>
      )}
      {route?.nearest_travel && (
        <NearestTravel travel={route.nearest_travel} place={route.locations[0]} />
      )}
      {able.length > 0 ? (
        <p className="teammates">
          {able.map((mate) => {
            // Older servers did not say which route the teammate can help with.
            const action = mate.action ?? (mate.summary.includes("Farming") ? "grow"
              : route?.method === "gather" ? "gather" : "make");
            return `${mate.rsn} can ${action} it (${mate.summary})`;
          }).join(" · ")}
        </p>
      ) : (
        found.teammate_can_craft && <p className="teammates">A teammate could make this</p>
      )}
      {onLists.length > 0 && <p className="muted">{onLists.join(" · ")}</p>}
      <footer className="actions">
        <button
          type="button"
          onClick={() => inspect({ kind: "item", name: found.item, quantity })}
        >
          <Icon name="search" />
          Open in Lookup
        </button>
        {!found.is_on_wishlist && (
          <button
            type="button"
            disabled={own.isPending || own.isSuccess}
            onClick={() => own.mutate(null)}
          >
            {own.isSuccess ? "On your wishlist" : "Add to wishlist"}
          </button>
        )}
        {group_id && !found.is_on_group_wishlist && (
          <button
            type="button"
            disabled={group.isPending || group.isSuccess}
            onClick={() => group.mutate(group_id)}
          >
            {group.isSuccess ? "On the group list" : "Add to group list"}
          </button>
        )}
      </footer>
    </Frame>
  );
}

function WikiFound({ page }: { page: WikiData }) {
  return (
    <Frame kind="wiki" icon="book" title={page.title}>
      {page.summary && <p className="found-summary">{page.summary}</p>}
      {page.sections.length > 0 && (
        <ul className="found-sections" aria-label="Sections">
          {page.sections.slice(0, MAX_SECTIONS).map((section) => (
            <li key={section}>
              <WikiLink url={wikiUrl(page.page, section)}>{section}</WikiLink>
            </li>
          ))}
        </ul>
      )}
      <footer className="actions found-read">
        <WikiLink url={page.url}>
          <Icon name="book" /> Read in Wiki
        </WikiLink>
      </footer>
    </Frame>
  );
}

function Facts({ card, isOpen }: { card: EvidenceCard; isOpen?: boolean }) {
  const { inspect, openQuest, isNarrow, setAsideOpen } = useWorkspace();
  const subject = card.subject;
  return (
    <details className="evidence" open={isOpen}>
      <summary>
        <span className="citation">[{card.id}]</span>
        <strong>{card.title}</strong>
      </summary>
      <ul>
        {card.facts.map((fact, index) => (
          // Step ids are there for the AI, not the player.
          <li key={index}>{fact.replace(/ \[step_id [^\]]+\]$/, "")}</li>
        ))}
      </ul>
      <footer>
        {subject && card.kind === "quest" && (
          <button type="button" className="link" onClick={() => {
            openQuest(subject);
            if (isNarrow) setAsideOpen(false);
          }}>Open {subject}</button>
        )}
        {subject && card.kind === "item" && (
          <button type="button" className="link" onClick={() => inspect({ kind: "item", name: subject })}>
            Open {subject}
          </button>
        )}
        {subject && card.kind === "travel" && (
          <button type="button" className="link" onClick={() => inspect({ kind: "travel", place: subject })}>
            Travel to {subject}
          </button>
        )}
        {card.url && <WikiLink url={card.url} />}
      </footer>
    </details>
  );
}
