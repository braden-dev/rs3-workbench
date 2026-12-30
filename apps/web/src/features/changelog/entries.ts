export const APP_VERSION = import.meta.env.VITE_APP_VERSION;
const LAST_SEEN = "rs3wb:lastSeenChangelogVersion";

interface Release {
  version: string;
  Added?: string;
  Improved?: string;
  Fixed?: string;
}

export const releases: [Release, ...Release[]] = [
  {
    version: "0.11.4",
    Added: "Minimize the Wiki to give your workspace more room. The book button shows how many tabs are open and takes you back to where you left off.",
    Fixed: "Ironman characters now see the standard training guide first for Hunter, Agility, Constitution and Dungeoneering.",
  },
  {
    version: "0.11.3",
    Improved: "Ask AI can link quests and items in your notes and give individual items Lookup and Wishlist buttons. Quest plans now show your current levels for prerequisite skills.",
    Fixed: "Ask AI keeps chat citations out of notes and leaves current levels to the live progress display.",
  },
  {
    version: "0.11.2",
    Improved: "Plan from quest and Ask AI show the remaining quests in order, with skill targets from saved guides.",
    Fixed: "Ask AI can still suggest note edits after a long lookup, skips duplicate steps and no longer mistakes your note for an item.",
  },
  {
    version: "0.11.1",
    Improved: "Read and edit notes beside your plan, or switch between Notes and Steps on smaller screens. Completed steps fold away, and you can expand locked quests to see what’s missing.",
    Fixed: "Notes recognize saves that succeeded even if the reply was lost. Ask AI understands more ways to describe plan progress.",
  },
  {
    version: "0.11.0",
    Added: "Keep personal notes for each character. Turn a quest or milestone into a plan, link other notes with [[, and see what to do next as your stats change.",
    Improved: "Save quests, skills, items and Wiki pages to notes. Ask AI can read your plans and suggest edits for you to review, apply or undo.",
  },
  {
    version: "0.10.0",
    Added: "Open any quest without starting a checklist. Tick a step, pin a reminder or choose Track quest to save it in My quests. Keep custom checklists there too.",
    Improved: "Switch freely between quests and their prerequisites. Choose I’m here to jump ahead and mark earlier steps done. Stop tracking keeps your notes and progress available under Archived.",
    Fixed: "Ask AI and Lookup follow the quest you’re viewing. Opening a guide on two devices reuses the same checklist.",
  },
  {
    version: "0.9.0",
    Added: "See which quests you still need in Before you go, Quest Browser, Skilling and Ask AI. Open a prerequisite in Quest Browser to plan a detour.",
    Improved: "Sync Wiki Data now refreshes quest prerequisites. Chat history opens as a searchable, date-grouped drawer (or sidebar when expanded) with pagination. Routine names are directly clickable to open their Wiki guide.",
    Fixed: "Ask AI recognizes XP lamps, shared reward amounts and training level ranges, and retries once if too much is withheld. Soul obelisks now opens Soul obelisk (Menaphos) instead of a disambiguation page.",
  },
  {
    version: "0.8.2",
    Added: "Set level or XP goals, see your recent pace and chart gains for any skill. Home servers check stats hourly by default.",
    Improved: "Go back and forward between skills, quests, items and runs. Open places and items straight from Ask AI answers. Desktop update checks now run every 30 minutes (10 minutes for connected servers) and on focus once stale.",
    Fixed: "Wiki infoboxes now show interactive maps. Ask AI drops dangling advice when its supporting sentence is withheld.",
  },
  {
    version: "0.7.0",
    Added: "Plan all 29 skills in the new Skilling tab. Find quests you can do now, unlocks worth getting first and Wiki guides for your account. Check upcoming crops and training spots, then open the map for directions.",
  },
  {
    version: "0.6.2",
    Added: "Search the Wiki from the top bar. Send feedback with an optional screenshot and track reports in Settings.",
    Improved: "See quest pictures, go back without losing ticks and choose whether to replay completed quests. Open routine guides and add notes, Wiki pages or targets to your own routines.",
    Fixed: "Safe routes come before Wilderness trips. Teammates are suggested only for missing unlocks. Ask AI handles more answers about travel and quest XP. Fixed Chromium tab-switch unmount and Windows desktop packaging.",
  },
  {
    version: "0.5.0",
    Added: "Find free spawns, crops, mining spots, fishing spots and quest XP rewards.",
    Improved: "Item sources show nearby teleports and the requirements for reaching shops and resources.",
  },
  {
    version: "0.4.2",
    Added: "Ask AI can search the wiki, read specific sections and check your character profile.",
    Improved: "More accurate checks on quoted figures and better quest information without a saved guide.",
  },
  {
    version: "0.4.1",
    Improved: "Switch between Lookup and Ask AI in the sidebar. Follow desktop update progress and get faster checks when the server is ahead.",
  },
  {
    version: "0.4.0",
    Added: "Optional streaming AI chat with saved conversations and interactive item, wiki and place cards.",
  },
  {
    version: "0.3.2",
    Added: "Desktop checks GitHub Releases for updates in the background.",
    Improved: "Zoom small maps with Ctrl or Shift and a click.",
  },
  {
    version: "0.3.1",
    Added: "Manage lodestone unlocks together, toggle directions and resize the sidebar.",
    Fixed: "Nearby teleports are ranked more accurately.",
  },
  {
    version: "0.3.0",
    Added: "Explore an interactive world map and preview places with wiki pictures.",
    Improved: "Directions use map coordinates to find nearby travel options.",
  },
  {
    version: "0.2.0",
    Added: "Choose subquests and keep several wiki pages open alongside your run.",
    Improved: "Item selections stay put between tabs and scrolling is smoother on Linux.",
  },
];

export function markSeen() {
  localStorage.setItem(LAST_SEEN, APP_VERSION);
}

/** Run before sign-in or character selection can create the first bit of local state. */
export function prepareChangelog() {
  const seen = localStorage.getItem(LAST_SEEN);
  if (seen !== null) return seen !== APP_VERSION;
  for (let i = 0; i < localStorage.length; i++) {
    if (/^rs3wb[.:]/.test(localStorage.key(i) ?? "")) return true;
  }
  markSeen();
  return false;
}
