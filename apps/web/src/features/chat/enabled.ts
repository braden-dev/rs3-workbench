import { useSyncExternalStore } from "react";

const KEY = "rs3wb.ai";
const listeners = new Set<() => void>();

const read = () => localStorage.getItem(KEY) !== "off";

function subscribe(listener: () => void): () => void {
  listeners.add(listener);
  window.addEventListener("storage", listener); // from another tab
  return () => {
    listeners.delete(listener);
    window.removeEventListener("storage", listener);
  };
}

function change(isOn: boolean): void {
  localStorage.setItem(KEY, isOn ? "on" : "off");
  for (const listener of listeners) listener();
}

/**
 * Whether this browser shows the AI assistant. Without it nothing is asked of the AI, nor even
 * whether there is one, and none of the chat's own code is loaded. The rest never needs it.
 */
export function useAssistant(): [boolean, (isOn: boolean) => void] {
  return [useSyncExternalStore(subscribe, read), change];
}
