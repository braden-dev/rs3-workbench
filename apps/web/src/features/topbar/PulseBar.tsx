import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect } from "react";
import { accountKey, useAccountParam } from "../../api/hooks";
import { api, data, type PulseCard } from "../../api/client";
import { formatCountdown, useNow } from "../../ui/format";

export function PulseBar() {
  const query = useAccountParam();
  const client = useQueryClient();
  const now = useNow(1000);
  const { data: cards = [] } = useQuery({
    queryKey: accountKey(query.account_id, "pulse"),
    queryFn: () => data(api.GET("/api/pulse", { params: { query } })),
    refetchInterval: 60_000,
  });

  // Fetch as soon as something on show runs out, instead of sitting at zero.
  const next = Math.min(...cards.flatMap((c) => (c.changes_at ? [Date.parse(c.changes_at)] : [])));
  const hasExpired = now >= next;
  useEffect(() => {
    if (!hasExpired) return;
    void client.invalidateQueries({ queryKey: accountKey(query.account_id, "pulse") });
    void client.invalidateQueries({ queryKey: accountKey(query.account_id, "routines") });
  }, [hasExpired, client, query.account_id]);

  return (
    <ul className="pulse" aria-label="World Pulse">
      {cards.map((card) => (
        <li key={card.id} className={`pill pill-${card.state}`} title={card.detail || undefined}>
          <span className="dot" />
          {card.url ? (
            <a href={card.url} target="_blank" rel="noreferrer">
              {card.title}
            </a>
          ) : (
            <span>{card.title}</span>
          )}
          <strong>{pulseValue(card, now)}</strong>
        </li>
      ))}
    </ul>
  );
}

function pulseValue(card: PulseCard, now: number): string {
  if (card.state === "countdown" && card.changes_at) return formatCountdown(card.changes_at, now);
  return card.value;
}
