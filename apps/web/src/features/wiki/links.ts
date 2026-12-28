import type { MouseEvent } from "react";

const HOST = "runescape.wiki";

/** An article, or a heading in it. */
export interface Place {
  page: string;
  /** The heading's own id on the wiki. */
  anchor?: string;
}

const encode = (text: string) =>
  encodeURIComponent(text.replaceAll(" ", "_")).replaceAll("%2F", "/").replaceAll("%3A", ":");

export function wikiUrl(page: string, anchor?: string): string {
  return `https://${HOST}/w/${encode(page)}${anchor ? `#${encode(anchor)}` : ""}`;
}

export function isOnWiki(url: string): boolean {
  try {
    return new URL(url).origin === `https://${HOST}`;
  } catch {
    return false;
  }
}

/** The article an address leads to, or null if it's anything else. */
export function wikiPlace(address: string): Place | null {
  if (!isOnWiki(address)) return null;
  const { pathname, search, hash } = new URL(address);
  if (!pathname.startsWith("/w/") || search) return null;
  try {
    const page = decodeURIComponent(pathname.slice(3)).replaceAll("_", " ").trim();
    const anchor = decodeURIComponent(hash.slice(1));
    return page ? { page, ...(anchor && { anchor }) } : null;
  } catch {
    return null; // not percent-encoded as it should be
  }
}

/** Not one that asks the browser for a tab or a window, or to save it. */
export const isPlainClick = (event: MouseEvent) =>
  event.button === 0 && !event.metaKey && !event.ctrlKey && !event.shiftKey && !event.altKey;

/** Where an article goes: into the tab that is being read, or one of its own. */
export type Opening = "here" | "new-tab";

/**
 * How a click asks for an article, going by what browsers do. Null for one that is left to the
 * browser: with Shift or Alt, or with the button for its menu.
 */
export function openingOf(event: MouseEvent): Opening | null {
  if (isPlainClick(event)) return "here";
  if (event.shiftKey || event.altKey) return null;
  const isMiddle = event.button === 1;
  const isModified = event.button === 0 && (event.ctrlKey || event.metaKey);
  return isMiddle || isModified ? "new-tab" : null;
}

/** For pressing the middle button on what it opens or closes, which would start to scroll. */
export function keepFromScrolling(event: MouseEvent): void {
  if (event.button === 1) event.preventDefault();
}
