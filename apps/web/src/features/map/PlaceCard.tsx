import { useState } from "react";
import {
  ApiError,
  type MapSpot,
  type PlaceCard as Card,
  type PlaceChoice,
  type TravelOption,
} from "../../api/client";
import { usePlace, useTravelNear } from "../../api/hooks";
import { useWorkspace } from "../../state/workspace";
import { Empty, Pending, StatusChip } from "../../ui/bits";
import { Icon } from "../../ui/icons";
import { Modal } from "../../ui/Modal";
import { AVAILABILITY, TravelDetails, TravelList, TravelPanel } from "../aside/Travel";
import { wikiUrl } from "../wiki/links";
import { WikiLink } from "../wiki/WikiLink";
import { describeWalk, isPlace, pictureUrl } from "./coords";
import { InteractiveMap } from "./InteractiveMap";
import "./map.css";

const MAX_SPOTS = 6;
const MAX_WAYS = 5;

/** Where a person, a building or a rock is, what it looks like, and how to get there. */
export function PlaceCard({ name }: { name: string }) {
  const place = usePlace(name);
  if (place.data) return <Found card={place.data} name={name} />;
  if (!place.error) return <Pending error={null} />;
  // A server from before 0.3 knows of teleports only. So does one that can't reach the wiki.
  const isUnknown = place.error instanceof ApiError && place.error.status === 404;
  return (
    <>
      <p>
        <WikiLink url={wikiUrl(name)}>Read about {name}</WikiLink>
      </p>
      {!isUnknown && <Pending error={place.error} onRetry={() => void place.refetch()} />}
      <TravelPanel initialPlace={name} />
    </>
  );
}

function Found({ card, name }: { card: Card; name: string }) {
  if (card.kind === "disambiguation") {
    return (
      <section className="place">
        <h3>{card.title}</h3>
        <Choices label={`Which “${card.title}”?`} choices={card.choices} />
        {card.choices.length === 0 && <TravelPanel initialPlace={name} />}
      </section>
    );
  }
  if (card.kind === "not_found") {
    return (
      <section className="place">
        <Empty>{card.summary || `The wiki has no page called “${card.title}”.`}</Empty>
        {card.choices.length > 0 && <Choices label="See instead" choices={card.choices} />}
        <TravelPanel initialPlace={name} />
      </section>
    );
  }
  // One that can't be anywhere is as good as none.
  const spots = card.spots.filter((spot) => isPlace(spot));
  return (
    <section className="place" aria-label={card.title}>
      {isNonEmpty(spots) ? (
        <Spots card={card} spots={spots} />
      ) : (
        <>
          <Head card={card} where={card.location_text} />
          {card.choices.length > 0 && <Choices label="On the map" choices={card.choices} />}
          <p className="muted">The wiki has no map of this.</p>
          {card.travel.length > 0 ? (
            <TravelList options={card.travel} />
          ) : (
            <TravelPanel initialPlace={name} />
          )}
        </>
      )}
    </section>
  );
}

const isNonEmpty = <T,>(all: T[]): all is [T, ...T[]] => all.length > 0;

function Choices({ label, choices }: { label: string; choices: PlaceChoice[] }) {
  const { inspect } = useWorkspace();
  if (choices.length === 0) return null;
  return (
    <div className="place-choices">
      <small>{label}</small>
      <ul className="results">
        {choices.map((choice) => (
          <li key={choice.page}>
            <button type="button" onClick={() => inspect({ kind: "place", name: choice.page })}>
              <Icon name="map-pin" />
              <span>
                {choice.page}
                {choice.description && <small> {choice.description}</small>}
              </span>
            </button>
          </li>
        ))}
      </ul>
    </div>
  );
}

function Head({ card, where }: { card: Card; where: string }) {
  const [isOpen, setOpen] = useState(false);
  const picture = pictureUrl(card.image_url);
  const large = pictureUrl(card.image_large_url) ?? picture;
  return (
    <header className="place-head">
      {picture && large && (
        <button
          type="button"
          className="place-picture"
          aria-label={`Enlarge the picture of ${card.title}`}
          onClick={(event) => {
            event.currentTarget.focus(); // to come back to, which not every browser does
            setOpen(true);
          }}
        >
          <img
            src={picture}
            alt=""
            referrerPolicy="no-referrer"
            decoding="async"
            // Without it, the name has the room.
            onError={(event) => (event.currentTarget.parentElement!.hidden = true)}
          />
        </button>
      )}
      <div>
        <h3>
          {card.title} <WikiLink url={card.url} about={card.title} />
        </h3>
        {where && <p className="destination">{where}</p>}
      </div>
      {card.summary && <p className="place-summary">{card.summary}</p>}
      {isOpen && large && (
        <Modal title={card.title} className="picture-modal" onClose={() => setOpen(false)}>
          <img
            src={large}
            alt={card.image_alt || card.title}
            referrerPolicy="no-referrer"
            decoding="async"
          />
        </Modal>
      )}
    </header>
  );
}

/** One of the spots on its map, with the ways to that one. */
function Spots({ card, spots }: { card: Card; spots: [MapSpot, ...MapSpot[]] }) {
  const [index, setIndex] = useState(0);
  const [pickedId, setPickedId] = useState<string | null>(null);
  const spot = spots[index] ?? spots[0]; // there can be fewer once it has been read again
  const isFirst = spot === card.spots[0]; // which is the one that `travel` leads to
  const near = useTravelNear(isFirst ? null : spot, mentionedAt(card, spot));
  const options = isFirst ? card.travel : near.data;
  const option = options?.find((each) => each.id === pickedId) ?? options?.[0];
  const ways = (all: TravelOption[]) => (
    <Ways options={all} selected={option} onSelect={setPickedId} />
  );
  return (
    <>
      <Head card={card} where={[card.location_text, spot.map_name].filter(Boolean).join(" · ")} />
      {spots.length > 1 && (
        <SpotChips
          spots={spots}
          selected={spot}
          onSelect={(next) => {
            setIndex(next);
            setPickedId(null);
          }}
        />
      )}
      {option && <Recommended option={option} isBest={option === options?.[0]} />}
      <InteractiveMap
        spot={spot}
        version={card.map_version}
        option={option}
        isPicked={option !== undefined && option.id === pickedId}
      >
        {options && options.length > 0 && ways(options)}
      </InteractiveMap>
      {!options && <Pending error={near.error} onRetry={() => void near.refetch()} />}
      {options?.length === 0 && <Empty>No teleport on record goes near this.</Empty>}
      {options && ways(shortList(options))}
      {option?.distance_tiles != null && (
        <p className="muted">Distances are as the crow flies, at a run.</p>
      )}
    </>
  );
}

/** For where distances mean nothing, such as underground: the names that teleports go by. */
const mentionedAt = (card: Card, spot: MapSpot) =>
  [spot.label, card.location_text, card.title, spot.map_name].filter(Boolean).join(". ");

function SpotChips({ spots, selected, onSelect }: {
  spots: MapSpot[];
  selected: MapSpot;
  onSelect: (index: number) => void;
}) {
  const [isLong, setLong] = useState(false);
  const shown = isLong ? spots : spots.slice(0, MAX_SPOTS);
  return (
    <div className="filters" role="group" aria-label="Where">
      {shown.map((spot, index) => (
        <button
          key={index}
          type="button"
          className="filter"
          aria-pressed={spot === selected}
          title={spot.map_name}
          onClick={() => onSelect(index)}
        >
          {spot.label}
        </button>
      ))}
      {!isLong && spots.length > shown.length && (
        <button type="button" className="filter" onClick={() => setLong(true)}>
          {spots.length - shown.length} more
        </button>
      )}
    </div>
  );
}

function Recommended({ option, isBest }: { option: TravelOption; isBest: boolean }) {
  return (
    <p className="place-route">
      <span className="method">{isBest ? "Best route" : "Your pick"}</span>
      <span>
        <strong>{option.name}</strong> · {describeWalk(option) ?? option.destination}
      </span>
      <StatusChip {...AVAILABILITY[option.availability]} />
    </p>
  );
}

/** What is at hand, best first, and always the closer ones that aren't: they come last. */
function shortList(options: TravelOption[]): TravelOption[] {
  const isAtHand = (option: TravelOption) => option.availability === "available";
  const others = options.filter((option) => !isAtHand(option));
  const atHand = options.filter(isAtHand).slice(0, MAX_WAYS - Math.min(2, others.length));
  return [...atHand, ...others.slice(0, MAX_WAYS - atHand.length)];
}

/** Each shows its way on the map when it is pressed, and what it takes. */
function Ways({ options, selected, onSelect }: {
  options: TravelOption[];
  selected: TravelOption | undefined;
  onSelect: (id: string) => void;
}) {
  return (
    <ul className="ways" aria-label="Nearby teleports">
      {options.map((option) => (
        <li key={option.id} className={`route route-${AVAILABILITY[option.availability].status}`}>
          <button
            type="button"
            className="way"
            aria-pressed={option === selected}
            onClick={() => onSelect(option.id)}
          >
            <strong>{option.name}</strong>
            <small>{describeWalk(option) ?? option.destination}</small>
            <StatusChip {...AVAILABILITY[option.availability]} />
          </button>
          {option === selected && <TravelDetails option={option} />}
        </li>
      ))}
    </ul>
  );
}
