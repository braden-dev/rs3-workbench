import { useQuery, useQueryClient, type QueryClient } from "@tanstack/react-query";
import type { components } from "../../api/schema";
import { api, ApiError, data } from "../../api/client";
import { accountKey, useAccountParam } from "../../api/hooks";
import { useIsCurrent } from "../../state/identity";

type Schema = components["schemas"];
export type Note = Schema["Note"];
export type Summary = Schema["Summary"];
export type Step = Schema["LiveStep"];
export type Link = Schema["InlineLink"] | Step;
export type Target = Schema["Target"];
export type Draft = Schema["StepDraft-Input"];
export type Plan = Schema["Generate-Input"];
export const noteKey = (aid: string, id: string | null) => accountKey(aid, "note", id);

// A delayed autosave reply must not replace a newer step or header change.
export function cacheNote(client: QueryClient, saved: Note) {
  const key = noteKey(saved.account_id, saved.id);
  const cached = client.getQueryData<Note>(key);
  if (cached && cached.version > saved.version) return;
  void client.cancelQueries({ queryKey: key });
  client.setQueryData(key, saved);
}

function sameSteps(before: Step[], after: Step[]) {
  return (
    before.length === after.length &&
    before.every((step, i) => {
      const next = after[i]!;
      return (
        step.id === next.id &&
        step.kind === next.kind &&
        step.label === next.label &&
        step.checked === next.checked &&
        step.wishlist_item_id === next.wishlist_item_id &&
        step.target_key === next.target_key &&
        step.target_level === next.target_level &&
        step.target_xp === next.target_xp
      );
    })
  );
}

// Appends and header toggles don't depend on the order or contents of existing steps.
export function useOnLatest() {
  const current = useIsCurrent();
  const client = useQueryClient();
  return async function onLatest(
    note: Note,
    send: (version: number) => Promise<Note>,
    anyOrder = false,
  ) {
    let saved: Note;
    try {
      saved = await send(note.version);
    } catch (error) {
      if (!(error instanceof ApiError && error.isConflict) || !current()) throw error;
      const params = { query: { account_id: note.account_id }, path: { note_id: note.id } };
      const latest = await data(api.GET("/api/notes/{note_id}", { params }));
      if (!current() || (!anyOrder && !sameSteps(note.steps, latest.steps))) throw error;
      saved = await send(latest.version);
    }
    if (current()) cacheNote(client, saved);
    return saved;
  };
}

export function useNote(id: string | null) {
  const query = useAccountParam();
  return useQuery({
    queryKey: noteKey(query.account_id, id),
    enabled: !!id,
    staleTime: 0,
    refetchInterval: 60_000,
    queryFn: ({ signal }) =>
      data(api.GET("/api/notes/{note_id}", { params: { query, path: { note_id: id! } }, signal })),
  });
}
export function useLibrary(q = "", enabled = true) {
  const query = { ...useAccountParam(), q, include_archived: true };
  return useQuery({
    queryKey: accountKey(query.account_id, "notes", q),
    enabled,
    staleTime: 0,
    refetchInterval: 60_000,
    queryFn: ({ signal }) => data(api.GET("/api/notes", { params: { query }, signal })),
  });
}
export function useTargets(q: string, enabled: boolean) {
  const query = { ...useAccountParam(), q };
  return useQuery({
    queryKey: accountKey(query.account_id, "note-targets", q),
    enabled,
    queryFn: ({ signal }) =>
      data(api.GET("/api/notes/link-targets", { params: { query }, signal })),
  });
}
