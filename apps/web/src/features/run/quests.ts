import type { Quest } from "../../api/client";

/**
 * Sorting and filtering of the quest catalogue. `GET /api/quests` can do most of this as well,
 * but the browser has all of it anyway and answers while the player is still typing.
 */

export type QuestState = "started" | "ready" | "unknown" | "locked" | "done";
export type QuestSort = "optimal" | "status" | "name" | "difficulty" | "series" | "timeline" | "qp";

export interface QuestView {
  text: string;
  sort: QuestSort;
  /** Together these mean "either". */
  ready: boolean;
  inProgress: boolean;
  hideCompleted: boolean;
  /** Leaves out what is known to be locked, or begun but out of reach for now. */
  playable: boolean;
  members: "all" | "f2p" | "members";
  miniquests: boolean;
}

export const INITIAL_VIEW: QuestView = {
  text: "",
  sort: "optimal",
  ready: false,
  inProgress: false,
  hideCompleted: false,
  playable: false,
  members: "all",
  miniquests: true,
};

export const SORT_LABELS: Record<QuestSort, string> = {
  optimal: "Optimal order",
  status: "Status",
  name: "A–Z",
  difficulty: "Difficulty",
  series: "Series",
  timeline: "Timeline",
  qp: "Quest points",
};

export function questState(quest: Quest): QuestState {
  if (quest.progress === "COMPLETED") return "done";
  if (quest.progress === "STARTED") return "started";
  if (quest.eligible === true) return "ready";
  return quest.eligible === false ? "locked" : "unknown";
}

/** Known to be out of reach for now, which a quest that was begun can be too: as a free player. */
export const isBlocked = (quest: Quest): boolean =>
  quest.progress !== "COMPLETED" &&
  (questState(quest) === "locked" || (quest.locked_reasons ?? []).length > 0);

// ---------------------------------------------------------------------------- searching

/** As the server compares names: case, accents and punctuation don't count. */
const normalise = (text: string) =>
  text
    .normalize("NFKD")
    .replace(/[\p{M}'’`]/gu, "")
    .toLowerCase()
    .replace(/[^\p{L}\p{N}]+/gu, " ")
    .trim();

/** Quests with the text in their name, series or starting area. */
export function searchQuests(quests: Quest[], text: string): Quest[] {
  const wanted = normalise(text);
  if (!wanted) return quests;
  return quests.filter((quest) =>
    [quest.name, quest.page, quest.series, quest.start_area].some((part) => part && normalise(part).includes(wanted)),
  );
}

// ---------------------------------------------------------------------------- filtering

/** Whether any of these needs to know how far the character is. */
export const needsProgress = (view: QuestView) =>
  view.ready || view.inProgress || view.hideCompleted;

/**
 * What passes the filters, leaving the search text to `searchQuests`. For a character that hasn't
 * been synced nobody knows what is ready or done, so then those filters only take away what is
 * out of the question, instead of everything.
 */
export function filterQuests(quests: Quest[], view: QuestView, isSynced: boolean): Quest[] {
  return quests.filter((quest) => {
    const state = questState(quest);
    if (isSynced) {
      const isAsked = (view.ready && state === "ready") || (view.inProgress && state === "started");
      if ((view.ready || view.inProgress) && !isAsked) return false;
      if (view.hideCompleted && state === "done") return false;
    } else if (view.ready && state === "locked") {
      return false;
    }
    if (view.playable && isBlocked(quest)) return false;
    if (view.members !== "all" && quest.is_members !== (view.members === "members")) return false;
    // Subquests always stay: the optimal order counts them as steps of their own.
    return view.miniquests || quest.quest_type !== "miniquest";
  });
}

// ------------------------------------------------------------------------------ sorting

const STATES: QuestState[] = ["started", "ready", "unknown", "locked", "done"];
const DIFFICULTIES = ["Novice", "Intermediate", "Experienced", "Master", "Grandmaster", "Special"];
const TIMELINE = [
  "Pathfinder",
  "Adventurer",
  "Champion",
  "Heroic",
  "Legendary",
  "World Guardian",
  "Mythic",
  "Age of Chaos",
  "Seasonal",
];

const collator = new Intl.Collator("en", { numeric: true });
/** Not with the collator's `ignorePunctuation`, which ignores spaces too: "A Soul's" after "An". */
const withoutQuotes = (text: string) => text.replace(/['’`]/g, "");
const byName = (a: string, b: string) => collator.compare(withoutQuotes(a), withoutQuotes(b));
const position = (value: string | null | undefined, among: string[]) => {
  const index = value ? among.indexOf(value) : -1;
  return index < 0 ? Infinity : index;
};
/** Subtracting would make NaN of two infinities. */
const ascending = (a: number, b: number) => (a === b ? 0 : a < b ? -1 : 1);

const byOptimal = (a: Quest, b: Quest) =>
  ascending(a.optimal_rank ?? Infinity, b.optimal_rank ?? Infinity) || byName(a.name, b.name);

/** What has nothing to sort by goes last, and ties are in optimal order. */
const COMPARE: Record<QuestSort, (a: Quest, b: Quest) => number> = {
  optimal: byOptimal,
  status: (a, b) => STATES.indexOf(questState(a)) - STATES.indexOf(questState(b)),
  name: (a, b) => byName(a.name, b.name),
  difficulty: (a, b) =>
    ascending(position(a.difficulty, DIFFICULTIES), position(b.difficulty, DIFFICULTIES)),
  series: (a, b) => {
    if (!a.series || !b.series) return Number(!a.series) - Number(!b.series);
    return (
      byName(a.series, b.series) ||
      ascending(Number(a.nth_in_series ?? Infinity), Number(b.nth_in_series ?? Infinity))
    );
  },
  timeline: (a, b) =>
    ascending(position(a.official_timeline, TIMELINE), position(b.official_timeline, TIMELINE)),
  // The most first: nobody goes looking for the quest that gives the fewest.
  qp: (a, b) => ascending(b.qp ?? -1, a.qp ?? -1),
};

export function sortQuests(quests: Quest[], sort: QuestSort): Quest[] {
  return [...quests].sort((a, b) => COMPARE[sort](a, b) || byOptimal(a, b));
}

const STATE_HEADINGS: Record<QuestState, string> = {
  started: "In progress",
  ready: "Ready to start",
  unknown: "Not confirmed",
  locked: "Locked",
  done: "Completed",
};

/** The heading a quest goes under, for those orders that fall into parts. */
function heading(quest: Quest, sort: QuestSort): string {
  switch (sort) {
    case "status":
      return STATE_HEADINGS[questState(quest)];
    case "difficulty":
      return quest.difficulty ?? "No difficulty given";
    case "series":
      return quest.series ?? "Not part of a series";
    case "timeline":
      return quest.official_timeline ?? "No set time";
    default:
      return "";
  }
}

export function groupQuests(sorted: Quest[], sort: QuestSort): { title: string; quests: Quest[] }[] {
  const groups: { title: string; quests: Quest[] }[] = [];
  for (const quest of sorted) {
    const title = heading(quest, sort);
    const last = groups.at(-1);
    if (last?.title === title) last.quests.push(quest);
    else groups.push({ title, quests: [quest] });
  }
  return groups;
}
