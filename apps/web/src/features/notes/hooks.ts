import { useQuery } from "@tanstack/react-query";
import type { components } from "../../api/schema";
import { api, data } from "../../api/client";
import { accountKey, useAccountParam } from "../../api/hooks";

type Schema = components["schemas"];
export type Note = Schema["Note"];
export type Summary = Schema["Summary"];
export type Step = Schema["LiveStep"];
export type Link = Schema["InlineLink"] | Step;
export type Target = Schema["Target"];
export type Draft = Schema["StepDraft-Input"];
export type Plan = Schema["Generate-Input"];
export const noteKey = (aid: string, id: string | null) => accountKey(aid, "note", id);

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
