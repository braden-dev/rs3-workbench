import { SaveToNote } from "../notes/SaveToNote";
import { useId, useState, type ReactNode } from "react";
import { useAcquisition, useAccountParam, useAction } from "../../api/hooks";
import { api, data, type AcquisitionResult, type ItemNode, type Route } from "../../api/client";
import { useAccount } from "../../state/account";
import { useNotify } from "../../state/toasts";
import { useWorkspace } from "../../state/workspace";
import { useDisplayedRun } from "../run/displayedRun";
import { Empty, Pending, RequirementItem, StatusChip } from "../../ui/bits";
import { formatGp, formatNumber, useSettled } from "../../ui/format";
import { Icon } from "../../ui/icons";
import { wikiPlace } from "../wiki/links";
import { WikiLink } from "../wiki/WikiLink";
import { NearestTravel } from "./NearestTravel";
import { useWish } from "./wish";

export const METHOD_LABELS: Record<Route["method"], string> = {
  ge: "Exchange",
  spawn: "Spawn",
  shop: "Shop",
  craft: "Make",
  gather: "Gather",
  disassembly: "Disassemble",
  drop: "Drop",
};
/** A newer server can have ways that this client has never heard of. */
export const methodLabel = (method: string) =>
  (METHOD_LABELS as Record<string, string>)[method] ?? method;

/** The wiki calls these drops as well, though nobody dies for them. */
const DROP_LABELS: Record<NonNullable<Route["drop_kind"]>, string> = {
  combat: METHOD_LABELS.drop,
  gathering: METHOD_LABELS.gather,
  loot: "Loot",
};

const RISK_LABELS: Record<Route["risk"]["level"], string> = {
  none_known: "No known risk",
  elevated: "Combat risk",
  unknown: "Risk unknown",
  dangerous: "Dangerous",
};

interface Props {
  item: string;
  initialQuantity?: number;
  /** Items this one is being made for, so the cycle guard survives opening it separately. */
  ancestors?: string[];
}

const MAX_QUANTITY = 1_000_000;
const clampQuantity = (quantity: number) => Math.max(1, Math.min(MAX_QUANTITY, quantity));

/** Every way the current character could get an item, best first. */
export function Acquisition({ item, initialQuantity = 1, ancestors = [] }: Props) {
  const [quantity, setQuantity] = useState(initialQuantity);
  // Not every digit on the way to 250, nor every press of a button, is worth asking about.
  const settled = useSettled(quantity, 150);
  const query = useAcquisition(item, settled, ancestors);
  const { data: result, error, isPlaceholderData } = query;
  const name = result?.root.item ?? item;
  const isUpdating = result !== undefined && (isPlaceholderData || settled !== quantity);
  return (
    <section className="acquisition" aria-label={`How to get ${name}`}>
      {/* Whatever becomes of the answer, this stays: someone may be typing in it. */}
      <header className="acquisition-head">
        <h3>{name}</h3>
        <QuantityField value={quantity} isUpdating={isUpdating} onChange={setQuantity} />
      </header>
      <SaveToNote kind="item" name={name} />
      {(error || !result) && <Pending error={error} onRetry={() => void query.refetch()} />}
      {result && (
        <div className="acquisition-result" aria-busy={isUpdating}>
          <Result result={result} item={item} quantity={quantity} ancestors={ancestors} />
        </div>
      )}
    </section>
  );
}

/**
 * A text field with buttons of our own. WebKitGTK's number field crashed the whole page when it
 * went away while one of its arrows was held down.
 */
function QuantityField({ value, isUpdating, onChange }: {
  value: number;
  isUpdating: boolean;
  onChange: (value: number) => void;
}) {
  const id = useId();
  // As it was typed, which can be nothing at all. Null once it says the same as `value`.
  const [draft, setDraft] = useState<string | null>(null);
  const typed = draft ? Number(draft) : value;
  const step = (by: number) => {
    const next = clampQuantity(typed + by);
    if (Math.sign(next - typed) === -by) return; // it was past the end that this leads to
    setDraft(null);
    onChange(next);
  };
  return (
    <div className="quantity">
      <div className="quantity-head">
        <label htmlFor={id}>Quantity</label>
        <span className="updating" role="status">
          {isUpdating && <span>Updating…</span>}
        </span>
      </div>
      <div className="stepper">
        {/* Never really disabled, which would take the focus away from whoever got to the end. */}
        <button
          type="button"
          aria-label="Decrease quantity"
          aria-disabled={typed <= 1}
          onClick={() => step(-1)}
        >
          <Icon name="minus" />
        </button>
        <input
          id={id}
          type="text"
          inputMode="numeric"
          autoComplete="off"
          enterKeyHint="done"
          value={draft ?? value}
          onChange={(event) => {
            const digits = event.target.value.replace(/\D/g, "");
            setDraft(digits);
            if (Number(digits) > 0) onChange(clampQuantity(Number(digits)));
          }}
          onBlur={() => {
            if (draft === null) return;
            setDraft(null);
            onChange(clampQuantity(Number(draft)));
          }}
          onKeyDown={(event) => {
            if (event.key !== "ArrowUp" && event.key !== "ArrowDown") return;
            event.preventDefault(); // or the cursor goes to one end
            step(event.key === "ArrowUp" ? 1 : -1);
          }}
        />
        <button
          type="button"
          aria-label="Increase quantity"
          aria-disabled={typed >= MAX_QUANTITY}
          onClick={() => step(1)}
        >
          <Icon name="plus" />
        </button>
      </div>
    </div>
  );
}

interface ResultProps {
  result: AcquisitionResult;
  item: string;
  quantity: number;
  ancestors: string[];
}

function Result({ result, item, quantity, ancestors }: ResultProps) {
  const { root } = result;
  const path = [...ancestors, root.item];
  return (
    <>
      <ItemActions item={root.item} quantity={quantity} />
      {result.teammate_can_craft && (
        <p className="notice notice-team">A teammate could make this.</p>
      )}
      <CraftVersusBuy result={result} />
      {root.routes.length === 0 && root.blocked_routes.length === 0 && (
        <Empty>No source is on record for this item.</Empty>
      )}
      <ol className="routes">
        {root.routes.map((route, index) => (
          <RouteCard key={index} route={route} path={path} isBest={index === 0} />
        ))}
      </ol>
      {root.hidden_routes > 0 && (
        <p className="muted">
          {root.hidden_routes} more sources not shown; these are the best of them.
        </p>
      )}
      {/* Open to begin with: what to work towards is worth knowing about. */}
      {root.blocked_routes.length > 0 && (
        <details className="blocked" open>
          <summary>Needs unlocks ({root.blocked_routes.length})</summary>
          <ol className="routes">
            {root.blocked_routes.map((route, index) => (
              <RouteCard key={index} route={route} path={path} />
            ))}
          </ol>
        </details>
      )}
      {result.suppressed.map((reason) => (
        <p key={reason} className="muted">
          {reason}
        </p>
      ))}
      <CoverageNote result={result} item={item} />
    </>
  );
}

function ItemActions({ item, quantity }: { item: string; quantity: number }) {
  const query = useAccountParam();
  const account = useAccount();
  const { openRun } = useWorkspace();
  const { run } = useDisplayedRun();
  const active = run?.status === "active" ? run : null;

  const wish = useWish(item, quantity);
  const detour = useAction(
    ({ runId, version }: { runId: string; version: number }) =>
      data(
        api.POST("/api/runs/{run_id}/detours", {
          params: { query, path: { run_id: runId } },
          body: {
            title: `Get ${formatNumber(quantity)} × ${item}`,
            target_entity: item,
            steps: [],
            expected_version: version,
          },
        }),
      ),
    { onSuccess: (run) => openRun(run.id) },
  );
  return (
    <div className="actions">
      <button type="button" disabled={wish.isPending} onClick={() => wish.mutate(null)}>
        Add to wishlist
      </button>
      {account.group_id && (
        <button type="button" disabled={wish.isPending} onClick={() => wish.mutate(account.group_id ?? null)}>
          Add to group list
        </button>
      )}
      {active && (
        <button
          type="button"
          disabled={detour.isPending}
          title={`Link a side task to ${active.title}`}
          onClick={() => detour.mutate({ runId: active.id, version: active.version })}
        >
          Add side task
        </button>
      )}
    </div>
  );
}

function CraftVersusBuy({ result }: { result: AcquisitionResult }) {
  const versus = result.craft_vs_buy;
  if (!versus) return null;
  const { buy_gp, craft_gp, cheaper, missing_prices } = versus;
  if (cheaper === null || buy_gp === null || craft_gp === null) {
    if (missing_prices.length === 0) return null;
    return <p className="muted">No price on record for {missing_prices.join(", ")}.</p>;
  }
  const saving = Math.abs(buy_gp - craft_gp);
  return (
    <p className="notice">
      {cheaper === "equal"
        ? `Making and buying both cost ${formatGp(buy_gp)}.`
        : `${cheaper === "buy" ? "Buying" : "Making"} it saves ${formatGp(saving)}: ` +
          `${formatGp(buy_gp)} to buy, ${formatGp(craft_gp)} to make.`}
    </p>
  );
}

function RouteCard({ route, path, isBest }: { route: Route; path: string[]; isBest?: boolean }) {
  const open = route.requirements.filter((r) => r.status !== "met");
  const able = route.status === "unmet" ? route.teammates.filter((mate) => mate.status === "met") : [];
  const isRecommended = isBest && route.status === "met";
  // A server from before 0.2 doesn't say where, and the desktop app can be connected to one.
  const places = Array.isArray(route.locations) ? route.locations : [];
  const shop = route.method === "shop" ? wikiPlace(route.evidence.url)?.page : undefined;
  const method = route.drop_kind ? DROP_LABELS[route.drop_kind] : methodLabel(route.method);
  return (
    <li className={`route route-${route.status}${isRecommended ? " route-best" : ""}`}>
      <div className="route-head">
        <span className={`method method-${route.method}`}>{method}</span>
        <strong>{route.title}</strong>
        {isRecommended ? (
          <StatusChip status="met" label="Best for you" />
        ) : (
          route.status !== "met" && (
            <StatusChip status={route.status} label={route.status === "unmet" ? "Locked" : undefined} />
          )
        )}
        <WikiLink url={route.evidence.url} about={route.title} />
      </div>
      <Metrics route={route} />
      {places.length > 0 && <Locations places={places} />}
      {shop && <Locations places={[shop]} />}
      {route.nearest_travel && (
        <NearestTravel travel={route.nearest_travel} place={places[0] ?? shop} />
      )}
      {route.status === "unmet" && route.blocked_by.length > 0 && (
        <p className="route-blocked">{route.blocked_by.join(" · ")}</p>
      )}
      {route.status !== "unmet" && open.length > 0 && (
        <ul className="requirements">
          {open.map((check) => (
            <RequirementItem key={check.label} check={check} />
          ))}
        </ul>
      )}
      {route.risk.level !== "none_known" && (
        <p className={route.risk.warn ? "risk risk-warn" : "risk"}>
          {RISK_LABELS[route.risk.level]}: {route.risk.reasons.join("; ")}
        </p>
      )}
      {able.length > 0 && (
        <p className="teammates">
          {able.map((mate) => `${mate.rsn} can (${mate.summary})`).join(" · ")}
        </p>
      )}
      {route.inputs.length > 0 && (
        <ul className="ingredients">
          {route.inputs.map((node) => (
            <Ingredient key={node.item} node={node} path={path} />
          ))}
        </ul>
      )}
      {route.notes.map((note) => (
        <p key={note} className="muted">
          {note}
        </p>
      ))}
    </li>
  );
}

/** Where to gather or buy it. Each leads to its place on the map, and the ways there. */
function Locations({ places }: { places: string[] }) {
  const { inspect } = useWorkspace();
  return (
    <ul className="locations" aria-label="Where">
      {places.map((place) => (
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
  );
}

/** The figures that decide between one route and another, each in its own pill. */
function Metrics({ route }: { route: Route }) {
  const pills: ReactNode[] = [];
  const { spawn_count, coords } = route;
  const add = (kind: string, content: ReactNode) =>
    pills.push(
      <li key={pills.length} className={`metric metric-${kind}`}>
        {content}
      </li>,
    );
  if (route.method === "spawn") {
    add("free", spawn_count && spawn_count > 1 ? `${formatNumber(spawn_count)} free spawns` : "Free pickup");
  }
  if (coords) add("plain", `(${Math.floor(coords.x)}, ${Math.floor(coords.y)})`);
  if (route.price_text) add("gp", route.price_text);
  if (route.total_cost_gp !== null) add("gp", `${formatGp(route.total_cost_gp)} in total`);
  else if (route.method === "ge") add("plain", "Price unknown");
  if (route.price?.instant_sell != null) {
    add("plain", `Sells for ${formatGp(route.price.instant_sell)}`);
  }
  if (route.chance) {
    const { rarity, quantity } = route.chance;
    add("drop", quantity ? `${rarity}, ${quantity}` : rarity);
  }
  if (route.batches !== null && route.batch_yield !== null && route.batch_yield > 1) {
    add("plain", `${formatNumber(route.batches)} batches of ${route.batch_yield}`);
  }
  if (route.facility) {
    add(
      "plain",
      <>
        <Icon name="map-pin" /> {route.facility}
      </>,
    );
  }
  for (const tool of route.tools) add("plain", `Tool: ${tool}`);
  return pills.length > 0 && <ul className="metrics">{pills}</ul>;
}

/** An ingredient that unfolds into its own sources. */
function Ingredient({ node, path }: { node: ItemNode; path: string[] }) {
  const { inspect } = useWorkspace();
  const label = node.quantity === null ? node.item : `${formatNumber(node.quantity)} × ${node.item}`;
  const cost = node.best_cost_gp === null ? "" : formatGp(node.best_cost_gp);
  const open = () =>
    inspect({ kind: "item", name: node.item, quantity: node.quantity ?? 1, ancestors: path });

  if (node.state === "cycle") {
    return <li className="ingredient muted">{label}: this is what you're making</li>;
  }
  const hasDetail = node.routes.length > 0 || node.blocked_routes.length > 0;
  return (
    <li className="ingredient">
      {hasDetail ? (
        <details>
          <summary>
            <span>{label}</span>
            <small>{cost}</small>
            {node.status !== "met" && <StatusChip status={node.status} />}
          </summary>
          <ol className="routes">
            {[...node.routes, ...node.blocked_routes].map((route, index) => (
              <RouteCard key={index} route={route} path={[...path, node.item]} />
            ))}
          </ol>
          <button type="button" className="link" onClick={open}>
            Open {node.item} on its own
          </button>
        </details>
      ) : (
        <button type="button" className="link" onClick={open}>
          {label}
          {node.state === "no_known_source" && <small> (no source on record)</small>}
        </button>
      )}
    </li>
  );
}

const PLACE_CATALOGUES = new Set([
  "item_spawns",
  "farming_crops",
  "shops",
  "locations",
  "resource_nodes",
]);

/** Says when an answer may be incomplete, and offers to fill the gap from the wiki. */
function CoverageNote({ result, item }: { result: AcquisitionResult; item: string }) {
  const gaps = [...result.coverage.partial, ...result.coverage.missing];
  // These only come as a whole, not for one item at a time.
  const lacksPlaces = result.coverage.missing.some((name) => PLACE_CATALOGUES.has(name));
  const notify = useNotify();
  const fetchItem = useAction(
    () => data(api.POST("/api/items/fetch", { params: { query: { item } } })),
    {
      onSuccess: (counts) => {
        const total = Object.values(counts).reduce((sum, count) => sum + count, 0);
        notify(total > 0 ? `Saved ${total} wiki records for ${item}` : `The wiki has nothing on ${item}`);
      },
    },
  );
  if (gaps.length === 0) return null;
  return (
    <div className="coverage">
      <p className="muted">
        Only part of the wiki is saved here, so there may be sources that aren&rsquo;t listed.
      </p>
      {lacksPlaces && (
        <p className="muted">
          Free pickups, crops and what is mined or fished aren&rsquo;t downloaded yet. Sync Wiki Data
          in Settings gets them.
        </p>
      )}
      <button type="button" disabled={fetchItem.isPending} onClick={() => fetchItem.mutate()}>
        {fetchItem.isPending ? "Asking the wiki…" : "Look it up on the wiki"}
      </button>
    </div>
  );
}
