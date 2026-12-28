import { useEffect, useState } from "react";
import type { AccountMode } from "../api/client";

const numbers = new Intl.NumberFormat("en-GB");

export const formatNumber = (value: number) => numbers.format(value);
export const formatGp = (value: number) => `${numbers.format(value)} gp`;

export const MODE_LABELS: Record<AccountMode, string> = {
  main: "Main",
  ironman: "Ironman",
  hardcore_ironman: "Hardcore",
  group_ironman: "Group Ironman",
  competitive_gim: "Competitive GIM",
};

/** For where there's no room for more, as players write them. */
export const MODE_ABBREVIATIONS: Record<AccountMode, string> = {
  main: "Main",
  ironman: "IM",
  hardcore_ironman: "HCIM",
  group_ironman: "GIM",
  competitive_gim: "CGIM",
};

export function capitalise(text: string): string {
  return text.charAt(0).toUpperCase() + text.slice(1);
}

export function formatAgo(iso: string, now: number): string {
  const minutes = Math.floor((now - Date.parse(iso)) / 60_000);
  if (minutes < 1) return "just now";
  if (minutes < 60) return `${minutes} min ago`;
  if (minutes < 48 * 60) return `${Math.floor(minutes / 60)} h ago`;
  return `${Math.floor(minutes / (24 * 60))} days ago`;
}

export const formatPercent = (part: number, whole: number) =>
  `${whole > 0 ? Math.floor((part / whole) * 100) : 0}%`;

const moments = new Intl.DateTimeFormat("en-GB", {
  weekday: "short",
  day: "numeric",
  month: "short",
  hour: "2-digit",
  minute: "2-digit",
});

/** A date and time of day, where the player is. */
export const formatMoment = (iso: string) => moments.format(new Date(iso));

export function formatCountdown(iso: string, now: number): string {
  const seconds = Math.max(0, Math.ceil((Date.parse(iso) - now) / 1000));
  const days = Math.floor(seconds / 86_400);
  const hours = Math.floor((seconds % 86_400) / 3600);
  const minutes = Math.floor((seconds % 3600) / 60);
  const two = (value: number) => String(value).padStart(2, "0");
  if (days > 0) return `${days}d ${hours}h`;
  if (hours > 0) return `${hours}h ${two(minutes)}m`;
  return `${minutes}m ${two(seconds % 60)}s`;
}

/** The current time, re-rendering every `intervalMs`. */
export function useNow(intervalMs: number): number {
  const [now, setNow] = useState(Date.now);
  useEffect(() => {
    const timer = setInterval(() => setNow(Date.now()), intervalMs);
    return () => clearInterval(timer);
  }, [intervalMs]);
  return now;
}

/** `value` once it has stopped changing for `delayMs`. */
export function useSettled<T>(value: T, delayMs = 200): T {
  const [settled, setSettled] = useState(value);
  useEffect(() => {
    const timer = setTimeout(() => setSettled(value), delayMs);
    return () => clearTimeout(timer);
  }, [value, delayMs]);
  return settled;
}
