import { useState, type ReactNode } from "react";
import { useAcquisition, useAccountParam, useAction } from "../../api/hooks";
import { api, data, type AcquisitionResult, type ItemNode, type Route } from "../../api/client";
import { useAccount } from "../../state/account";
import { useNotify } from "../../state/toasts";
import { useWorkspace } from "../../state/workspace";
import { useDisplayedRun } from "../run/displayedRun";
import { Empty, Pending, RequirementItem, StatusChip } from "../../ui/bits";
import { formatGp, formatNumber } from "../../ui/format";
import { Icon } from "../../ui/icons";
import { WikiLink } from "../wiki/WikiLink";

const METHOD_LABELS: Record<Route["method"], string> = {
  ge: "Exchange",
  shop: "Shop",
  craft: "Make",
  gather: "Gather",
  disassembly: "Disassemble",
  drop: "Drop",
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

/** Every way the current character could get an item, best first. */
export function Acquisition({ item, initialQuantity = 1, ancestors = [] }: Props) {
  const [quantity, setQuantity] = useState(initialQuantity);
  const query = useAcquisition(item, quantity, ancestors);
  if (!query.data) return <Pending error={query.error} onRetry={() => void query.refetch()} />;

  const { root } = query.data;
  const path = [...ancestors, root.item];
  return (
    <section className="acquisition" aria-label={`How to get ${root.item}`}>
      <header className="acquisition-head">
        <h3>{root.item}</h3>
        <label className="quantity">
          <span>Quantity</span>
          <input
            type="number"
            min={1}
            max={1_000_000}
            value={quantity}
            onChange={(e) => setQuantity(Math.max(1, Math.min(1_000_000, Number(e.target.value) || 1)))}
          />
        </label>
      </header>
      <ItemActions item={root.item} quantity={quantity} />
      {query.data.teammate_can_craft && (
        <p className="notice notice-team">A teammate could make this.</p>
      )}
      <CraftVersusBuy result={query.data} />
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
      {root.blocked_routes.length > 0 && (
        <details className="blocked">
          <summary>Not possible for this account ({root.blocked_routes.length})</summary>
          <ol className="routes">
            {root.blocked_routes.map((route, index) => (
              <RouteCard key={index} route={route} path={path} />
            ))}
          </ol>
        </details>
      )}
      {query.data.suppressed.map((reason) => (
        <p key={reason} className="muted">
          {reason}
        </p>
      ))}
      <CoverageNote result={query.data} item={item} />
    </section>
  );
}

function ItemActions({ item, quantity }: { item: string; quantity: number }) {
  const query = useAccountParam();
  const account = useAccount();
  const notify = useNotify();
  const { openRun } = useWorkspace();
  const { run } = useDisplayedRun();
  const active = run?.status === "active" ? run : null;

  const wish = useAction(
    // The group is named, so that it can't land in another one joined in the meantime.
    (group_id: string | null) =>
      data(
        api.POST("/api/wishlist", {
          params: { query },
          body: {
            item_name: item,
            quantity,
            note: "",
            owner_type: group_id ? "group" : "account",
            group_id,
          },
        }),
      ),
    { onSuccess: (added) => notify(`Added ${added.item_name} to the wishlist`) },
  );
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
          title={`Pauses ${active.title} until this is done`}
          onClick={() => detour.mutate({ runId: active.id, version: active.version })}
        >
          Get it as a detour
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
  const able = route.teammates.filter((mate) => mate.status === "met");
  const isRecommended = isBest && route.status === "met";
  return (
    <li className={`route route-${route.status}${isRecommended ? " route-best" : ""}`}>
      <div className="route-head">
        <span className="method">{METHOD_LABELS[route.method]}</span>
        <strong>{route.title}</strong>
        {isRecommended ? (
          <StatusChip status="met" label="Best for you" />
        ) : (
          route.status !== "met" && <StatusChip status={route.status} />
        )}
        <WikiLink url={route.evidence.url} about={route.title} />
      </div>
      <Metrics route={route} />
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

/** The figures that decide between one route and another, each in its own pill. */
function Metrics({ route }: { route: Route }) {
  const pills: ReactNode[] = [];
  const add = (kind: string, content: ReactNode) =>
    pills.push(
      <li key={pills.length} className={`metric metric-${kind}`}>
        {content}
      </li>,
    );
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

/** Says when an answer may be incomplete, and offers to fill the gap from the wiki. */
function CoverageNote({ result, item }: { result: AcquisitionResult; item: string }) {
  const gaps = [...result.coverage.partial, ...result.coverage.missing];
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
      <button type="button" disabled={fetchItem.isPending} onClick={() => fetchItem.mutate()}>
        {fetchItem.isPending ? "Asking the wiki…" : "Look it up on the wiki"}
      </button>
    </div>
  );
}
