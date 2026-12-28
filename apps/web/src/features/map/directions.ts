import { useState } from "react";

const KEY = "rs3wb.directions";

/** Whether places come with the way there. Whoever is in town already only wants to see where. */
export function useDirections(): [boolean, (isOn: boolean) => void] {
  const [isOn, setOn] = useState(() => localStorage.getItem(KEY) !== "off");
  const change = (next: boolean) => {
    setOn(next);
    localStorage.setItem(KEY, next ? "on" : "off");
  };
  return [isOn, change];
}
