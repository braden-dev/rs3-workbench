import { api, data } from "../../api/client";
import { useAccountParam, useAction } from "../../api/hooks";
import { useNotify } from "../../state/toasts";

/** Puts an item on the player's own wishlist, or on that of the group with this id. */
export function useWish(item: string, quantity: number) {
  const query = useAccountParam();
  const notify = useNotify();
  return useAction(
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
}
