import type { ReactNode } from "react";

/** Drawn on a 24 × 24 grid with strokes only, so they take the size and colour of the text. */
const SHAPES = {
  image: (
    <>
      <rect x="3" y="4" width="18" height="16" rx="2" />
      <circle cx="9" cy="9" r="1.5" />
      <path d="m4 17 5-4 3 2 4-5 5 6" />
    </>
  ),
  feedback: <path d="M6 4h12a3 3 0 0 1 3 3v8a3 3 0 0 1-3 3H9l-5 4v-5a3 3 0 0 1-1-2V7a3 3 0 0 1 3-3ZM8 9h8M8 13h5" />,
  bug: (
    <>
      <rect x="7" y="6" width="10" height="15" rx="5" />
      <path d="M7 11h10M12 12v9M9 6 7 3M15 6l2-3M7 10 3 8M7 14H2M7 17l-4 3M17 10l4-2M17 14h5M17 17l4 3" />
    </>
  ),
  scroll: (
    <>
      <path d="M8 21h11a2 2 0 0 0 2-2v-2H10v2a2 2 0 1 1-4 0V5a2 2 0 1 0-4 0v3h4" />
      <path d="M19 17V5a2 2 0 0 0-2-2H4M10 8h5M10 12h5" />
    </>
  ),
  skills: <path d="M4 21v-5h3v5H4Zm6 0V10h3v11h-3Zm6 0V4h3v17h-3ZM3 11l7-7M5 4h5v5" />,
  pouch: (
    <>
      <path d="M8 7 6.5 3.5h11L16 7M8 7h8c3 2.5 5 5.7 5 9a5 5 0 0 1-5 5H8a5 5 0 0 1-5-5c0-3.3 2-6.5 5-9Z" />
      <path d="M12 11v6M14.5 12h-3.7a1.3 1.3 0 0 0 0 2h2.4a1.3 1.3 0 0 1 0 2H9.5" />
    </>
  ),
  calendar: (
    <>
      <rect x="3" y="5" width="18" height="16" rx="2" />
      <path d="M8 3v4M16 3v4M3 10h18M9 15.5l2 2 4-4" />
    </>
  ),
  gear: (
    <>
      <circle cx="12" cy="12" r="3" />
      <path d="M12 2.5v3M12 18.5v3M2.5 12h3M18.5 12h3M5.3 5.3l2.1 2.1M16.6 16.6l2.1 2.1M5.3 18.7l2.1-2.1M16.6 7.4l2.1-2.1" />
      <circle cx="12" cy="12" r="6.5" />
    </>
  ),
  search: (
    <>
      <circle cx="11" cy="11" r="7" />
      <path d="m20 20-4-4" />
    </>
  ),
  pin: <path d="M12 16.5V22M8 3h8M9 3v6l-3 4.5V16h12v-2.5L15 9V3" />,
  refresh: <path d="M20 11a8 8 0 0 0-14.3-4L3 9.5M3 4v5.5h5.5M4 13a8 8 0 0 0 14.3 4l2.7-2.5M21 20v-5.5h-5.5" />,
  download: <path d="M12 3.5v12M7 11l5 5 5-5M4 20.5h16" />,
  chevron: <path d="m6 9 6 6 6-6" />,
  minus: <path d="M5 12h14" />,
  plus: <path d="M12 5v14M5 12h14" />,
  check: <path d="m5 12.5 4.5 4.5L19 7.5" />,
  lock: (
    <>
      <rect x="5" y="11" width="14" height="10" rx="2" />
      <path d="M8 11V7.5a4 4 0 0 1 8 0V11" />
    </>
  ),
  sparkles: (
    <path d="M11 4l1.8 5.2L18 11l-5.2 1.8L11 18l-1.8-5.2L4 11l5.2-1.8ZM19 3v4M17 5h4M19 17v4M17 19h4" />
  ),
  "map-pin": (
    <>
      <path d="M12 21.5c4.7-4.6 7-8.3 7-11.5a7 7 0 1 0-14 0c0 3.2 2.3 6.9 7 11.5Z" />
      <circle cx="12" cy="10" r="2.5" />
    </>
  ),
  book: <path d="M12 6.5C10 5 7 4.5 3 4.5v14c4 0 7 .5 9 2 2-1.5 5-2 9-2v-14c-4 0-7 .5-9 2ZM12 6.5v14" />,
  list: <path d="M9 6h11M9 12h11M9 18h11M4 6h.01M4 12h.01M4 18h.01" />,
  "arrow-left": <path d="M20 12H4M10 6l-6 6 6 6" />,
  "arrow-right": <path d="M4 12h16M14 6l6 6-6 6" />,
  "external-link": <path d="M14 4h6v6M20 4l-9 9M18 14v4a2 2 0 0 1-2 2H6a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h4" />,
  "panel-right": (
    <>
      <rect x="3" y="4.5" width="18" height="15" rx="2.5" />
      <path d="M14.5 4.5v15" />
    </>
  ),
  expand: <path d="M14 4h6v6M20 4l-7 7M10 20H4v-6M4 20l7-7" />,
  shrink: <path d="M20 10h-6V4M14 10l6-6M4 14h6v6M10 14l-6 6" />,
  history: <path d="M4 5v5h5M4.5 10A8 8 0 1 1 4 13M12 8v4.5l3 2" />,
  copy: (
    <>
      <rect x="9" y="9" width="12" height="12" rx="2" />
      <path d="M5 15H4a1 1 0 0 1-1-1V4a1 1 0 0 1 1-1h10a1 1 0 0 1 1 1v1" />
    </>
  ),
  send: <path d="M12 20V4M5 11l7-7 7 7" />,
  stop: <rect x="6" y="6" width="12" height="12" rx="1.5" />,
  trash: <path d="M4 7h16M9 7V4h6v3M6 7l1 13h10l1-13M10 11v5M14 11v5" />,
  user: (
    <>
      <circle cx="12" cy="8" r="4" />
      <path d="M4.5 20.5c.8-4 3.8-6 7.5-6s6.7 2 7.5 6" />
    </>
  ),
  x: <path d="M6 6l12 12M18 6 6 18" />,
} satisfies Record<string, ReactNode>;

export type IconName = keyof typeof SHAPES;

/** Decoration only: whatever it stands for has to be said in text or a label as well. */
export function Icon({ name, size = 16 }: { name: IconName; size?: 16 | 18 }) {
  return (
    <svg
      className={`icon icon-${name}`}
      width={size}
      height={size}
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth="2"
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
    >
      {SHAPES[name]}
    </svg>
  );
}
