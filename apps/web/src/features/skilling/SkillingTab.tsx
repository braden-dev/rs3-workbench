import { useQuery } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";
import { api, data } from "../../api/client";
import { accountKey, useAccountParam } from "../../api/hooks";
import { useWorkspace } from "../../state/workspace";
import { Empty, Pending } from "../../ui/bits";
import { formatNumber } from "../../ui/format";
import { Goals, GoalEditor, SkillTile, useSaveGoal, type Edit } from "./Goals";
import { XpChart } from "./XpChart";
import { SkillDetail } from "./SkillDetail";
import { filters, shownSkills, sorts, type Filter, type Sort } from "./skillingHelpers";
import "./training.css";

export function SkillingTab() {
  const query = useAccountParam();
  const { selectedSkill, selectSkill, rememberSkill } = useWorkspace();
  const [sort, setSort] = useState<Sort>("RS3 order");
  const [filter, setFilter] = useState<Filter>("All");
  const [text, setText] = useState("");
  const [draft, edit] = useState<Edit | null>(null);
  const [chartSkill, choose] = useState("all");
  const chart = useRef<HTMLDivElement>(null);
  const clear = useSaveGoal();
  const overview = useQuery({
    refetchInterval: 5 * 60_000,
    queryKey: accountKey(query.account_id, "skilling", "overview"),
    queryFn: () => data(api.GET("/api/skilling/overview", { params: { query } })),
  });
  const name = selectedSkill ?? overview.data?.lowest_skills[0] ?? overview.data?.skills[0]?.skill;
  useEffect(() => {
    if (name) rememberSkill(name);
  }, [name, rememberSkill]);
  if (!overview.data) return <Pending error={overview.error} onRetry={() => void overview.refetch()} />;
  const { skills, is_synced, total_level, goals = [] } = overview.data;
  const shown = shownSkills(skills, sort, filter, text);

  return (
    <div className="skilling">
      <section className="panel goal-panel" aria-label="Skilling progress">
        <header className="panel-head">
          <h1>Skilling</h1>
          <small>{is_synced ? `Total level ${formatNumber(total_level)}` : "Stats not synced"}</small>
          {name && <button type="button" className="quiet" onClick={() => edit({ skill: name })}>+ Add goal</button>}
        </header>
        <Goals goals={goals} edit={edit} />
      </section>
      {draft && <GoalEditor draft={draft} overview={overview.data} close={() => edit(null)} />}
      <div ref={chart} className="chart-anchor">
        <XpChart skills={skills} skill={chartSkill} choose={choose} />
      </div>
      <section className="panel skills-panel" aria-label="Skills overview">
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
            <SkillTile key={s.skill} row={s} selected={name === s.skill}
              select={() => selectSkill(s.skill)} goal={goals.find((g) => g.skill === s.skill)}
              edit={edit} clear={() => clear.mutate({ skill: s.skill })}
              chart={() => {
                choose(s.skill);
                chart.current?.scrollIntoView?.({ block: "nearest" });
              }} />
          ))}
        </div>
        {!shown.length && <Empty>No matching skills.</Empty>}
      </section>
      {name && <SkillDetail key={name} skill={name} overview={overview.data} onGoal={() => edit({ skill: name })} />}
    </div>
  );
}
