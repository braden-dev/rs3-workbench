import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { api, data } from "../../api/client";
import { accountKey, useAccountParam } from "../../api/hooks";
import { useWorkspace } from "../../state/workspace";
import { Empty, Pending } from "../../ui/bits";
import { formatNumber } from "../../ui/format";
import { SkillDetail } from "./SkillDetail";
import { filters, shownSkills, sorts, type Filter, type Sort } from "./skillingHelpers";
import "./training.css";

export function SkillingTab() {
  const query = useAccountParam();
  const { selectedSkill, selectSkill } = useWorkspace();
  const [sort, setSort] = useState<Sort>("RS3 order");
  const [filter, setFilter] = useState<Filter>("All");
  const [text, setText] = useState("");
  const overview = useQuery({
    queryKey: accountKey(query.account_id, "skilling", "overview"),
    queryFn: () => data(api.GET("/api/skilling/overview", { params: { query } })),
  });
  if (!overview.data) return <Pending error={overview.error} onRetry={() => void overview.refetch()} />;
  const { skills, is_synced, lowest_skills, total_level } = overview.data;
  const name = selectedSkill ?? lowest_skills[0] ?? skills[0]?.skill;
  const shown = shownSkills(skills, sort, filter, text);

  return (
    <div className="skilling">
      <section className="panel skills-panel" aria-label="Skills overview">
        <header className="panel-head">
          <h1>Skilling</h1>
          <small>{is_synced ? `Total level ${formatNumber(total_level)}` : "Stats not synced"}</small>
        </header>
        {!is_synced && <p className="muted">Sync stats to match quests and unlocks to your levels.</p>}
        <div className="skill-tools">
          <input
            type="search"
            aria-label="Find a skill"
            placeholder="Find a skill"
            value={text}
            onChange={(event) => setText(event.target.value)}
          />
          <select
            aria-label="Sort skills"
            value={sort}
            onChange={(event) => setSort(event.target.value as Sort)}
          >
            {sorts.map((label) => (
              <option key={label}>{label}</option>
            ))}
          </select>
        </div>
        <div className="skill-pills" role="group" aria-label="Filter skills">
          {filters.map((label) => (
            <button
              type="button"
              key={label}
              className="filter"
              aria-pressed={filter === label}
              onClick={() => setFilter(label)}
            >
              {label}
            </button>
          ))}
        </div>
        <div className="skill-grid">
          {shown.map((s) => (
            <button
              type="button"
              key={s.skill}
              aria-pressed={name === s.skill}
              onClick={() => selectSkill(s.skill)}
            >
              <span className="skill-name">
                {s.skill} <strong>{s.level ?? "—"}</strong>
              </span>
              <small>
                {s.is_members_skill ? "Members" : "F2P"}
                {s.is_elite && " · Elite"}
                {s.is_lowest && <span className="skill-low"> · Lowest</span>}
              </small>
              {s.ready_quest_xp_count > 0 && (
                <span className="skill-xp">{formatNumber(s.ready_quest_xp_total)} quest XP</span>
              )}
            </button>
          ))}
        </div>
        {!shown.length && <Empty>No matching skills.</Empty>}
      </section>
      {name && <SkillDetail key={name} skill={name} overview={overview.data} />}
    </div>
  );
}
