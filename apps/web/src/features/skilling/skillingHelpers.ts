import type { components } from "../../api/schema";

export type Skill = components["schemas"]["SkillSummary"];
export type Overview = components["schemas"]["SkillingOverview"];
export type Detail = components["schemas"]["SkillDetail"];

export const sorts = ["RS3 order", "Lowest first", "Highest first", "A–Z"] as const;
export const filters = ["All", "F2P", "Ready quest XP"] as const;
export type Sort = (typeof sorts)[number];
export type Filter = (typeof filters)[number];

export function shownSkills(skills: Skill[], sort: Sort, filter: Filter, text: string) {
  const query = text.trim().toLowerCase();
  const shown = skills.filter(
    (s) =>
      s.skill.toLowerCase().includes(query) &&
      (filter !== "F2P" || !s.is_members_skill) &&
      (filter !== "Ready quest XP" || s.ready_quest_xp_count > 0),
  );
  if (sort === "RS3 order") return shown;
  if (sort === "A–Z") return shown.sort((a, b) => a.skill.localeCompare(b.skill));
  return shown.sort((a, b) => {
    if (a.level === null || b.level === null) return Number(a.level === null) - Number(b.level === null);
    return sort === "Lowest first" ? a.level - b.level : b.level - a.level;
  });
}
