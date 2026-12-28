import { useQuery } from "@tanstack/react-query";
import { accountKey, useAccountParam, useAction } from "../../api/hooks";
import { api, data, type WishlistItem } from "../../api/client";
import { useAccount } from "../../state/account";
import { Empty, Pending } from "../../ui/bits";
import { formatNumber } from "../../ui/format";
import { Icon } from "../../ui/icons";

type OnOpen = (item: string) => void;

export function Wishlist({ onOpen }: { onOpen: OnOpen }) {
  const query = useAccountParam();
  const { group_id } = useAccount();
  const list = useQuery({
    queryKey: accountKey(query.account_id, "wishlist"),
    queryFn: () => data(api.GET("/api/wishlist", { params: { query } })),
    // Teammates change this list too.
    refetchInterval: 30_000,
  });
  if (!list.data) return <Pending error={list.error} onRetry={() => void list.refetch()} />;
  const personal = list.data.filter((item) => item.owner_type === "account");
  const shared = list.data.filter((item) => item.owner_type === "group");
  return (
    <>
      {group_id && (
        <WishlistSection
          title="Group wishlist"
          items={shared}
          empty="Nothing here yet. Add an item so a teammate can claim it."
          onOpen={onOpen}
        />
      )}
      <WishlistSection
        title="My wishlist"
        items={personal}
        empty="Nothing here yet. Open an item and add it."
        onOpen={onOpen}
      />
    </>
  );
}

function WishlistSection({ title, items, empty, onOpen }: {
  title: string;
  items: WishlistItem[];
  empty: string;
  onOpen: OnOpen;
}) {
  return (
    <section className="panel">
      <header className="panel-head">
        <h2>{title}</h2>
        {items.length > 0 && (
          <small>
            {items.filter((item) => item.completed).length} of {items.length} obtained
          </small>
        )}
      </header>
      {items.length === 0 && <Empty>{empty}</Empty>}
      <ul className="wishlist">
        {items.map((item) => (
          <WishlistRow key={item.id} item={item} onOpen={onOpen} />
        ))}
      </ul>
    </section>
  );
}

function WishlistRow({ item, onOpen }: { item: WishlistItem; onOpen: OnOpen }) {
  const query = useAccountParam();
  const account = useAccount();
  const path = { item_id: item.id };
  const versioned = { ...query, expected_version: item.version };

  const claim = useAction(() => data(api.POST("/api/wishlist/{item_id}/claim", { params: { query, path } })));
  const release = useAction(() => data(api.POST("/api/wishlist/{item_id}/release", { params: { query, path } })));
  const complete = useAction((completed: boolean) =>
    data(api.PATCH("/api/wishlist/{item_id}", { params: { query: versioned, path }, body: { completed } })),
  );
  const remove = useAction(() =>
    data(api.DELETE("/api/wishlist/{item_id}", { params: { query: versioned, path } })),
  );
  const isMine = item.claimed_by_account_id === account.id;

  return (
    <li className={item.completed ? "wish wish-done" : "wish"}>
      <input
        type="checkbox"
        aria-label={`${item.item_name} obtained`}
        checked={item.completed}
        disabled={complete.isPending}
        onChange={(event) => complete.mutate(event.target.checked)}
      />
      <div className="wish-body">
        <button type="button" className="link" onClick={() => onOpen(item.item_name)}>
          {formatNumber(item.quantity)} × {item.item_name}
        </button>
        {item.note && <small>{item.note}</small>}
        {item.claimed_by_rsn && (
          <small>{isMine ? "Claimed by you" : `Claimed by ${item.claimed_by_rsn}`}</small>
        )}
      </div>
      {item.owner_type === "group" && !item.completed && (
        <>
          {!item.claimed_by_account_id && (
            <button type="button" disabled={claim.isPending} onClick={() => claim.mutate()}>
              Claim
            </button>
          )}
          {isMine && (
            <button type="button" disabled={release.isPending} onClick={() => release.mutate()}>
              Release
            </button>
          )}
        </>
      )}
      <button
        type="button"
        className="icon-button quiet"
        aria-label={`Remove ${item.item_name}`}
        title="Remove"
        disabled={remove.isPending}
        onClick={() => remove.mutate()}
      >
        <Icon name="x" />
      </button>
    </li>
  );
}
