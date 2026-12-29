import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { api, data } from "../../api/client";
import { accountKey, useAccountParam } from "../../api/hooks";
import type { components } from "../../api/schema";
import { Empty, Pending } from "../../ui/bits";
import { formatNumber } from "../../ui/format";
import { SkillIcon } from "./Goals";
import type { Skill } from "./skillingHelpers";

type Point = components["schemas"]["HistoryPoint"];
const units = { "24h": "hour", "3d": "12 hours", "7d": "day", "30d": "day", "90d": "week", "1y": "month", all: "month" };
const levels = (n: number) => formatNumber(n) + (n === 1 ? " level" : " levels");
const ranges = [
  ["24h", "Hourly"], ["3d", "12h"], ["7d", "Daily"], ["30d", "Daily"],
  ["90d", "Weekly"], ["1y", "Monthly"], ["all", "Monthly"],
] as const;

export function XpChart({ skills, skill, choose }: {
  skills: Skill[]; skill: string; choose: (skill: string) => void;
}) {
  const { account_id } = useAccountParam();
  const [range, change] = useState<(typeof ranges)[number][0]>("7d");
  const [line, setLine] = useState(false);
  const history = useQuery({
    queryKey: accountKey(account_id, "skilling", "history", skill, range),
    queryFn: () => data(api.GET("/api/skilling/history", { params: { query: { account_id, skill, range } } })),
    refetchInterval: 5 * 60_000,
  });
  const result = history.data;
  return (
    <section className="panel xp-chart" aria-label="XP over time">
      <header className="panel-head">
        <h2>XP over time</h2>
        <label className="skill-row">
          {skill !== "all" && <SkillIcon skill={skill} />}
          <select aria-label="Chart skill" value={skill} onChange={(e) => choose(e.target.value)}>
            <option value="all">All skills (Total XP)</option>
            {skills.map(({ skill }) => <option key={skill}>{skill}</option>)}
          </select>
        </label>
        <div className="skill-pills" role="group" aria-label="Chart mode">
          <button type="button" className="filter" aria-pressed={!line} onClick={() => setLine(false)}>Gains</button>
          <button type="button" className="filter" aria-pressed={line} onClick={() => setLine(true)}>Cumulative</button>
        </div>
      </header>
      <div className="skill-pills" role="group" aria-label="Time range">
        {ranges.map(([value, interval]) => (
          <button key={value} type="button" className="filter" aria-pressed={range === value}
            onClick={() => change(value)}>
            {value === "all" ? "All" : value}
            {value !== "all" && value !== "30d" && <small> ({interval})</small>}
          </button>
        ))}
      </div>
      {!result ? <Pending error={history.error} onRetry={() => void history.refetch()} />
        : !result.points.length ? <Empty>Sync stats to start tracking XP.</Empty>
        : <div className="xp-body">
          <div>
            <div className="skill-row xp-summary">
              <strong>{formatNumber(result.total_xp_gained)} XP gained</strong>
              <small>{levels(result.levels_gained)}</small>
              <small>{formatNumber(Math.round(result.avg_xp_per_bucket))} XP per {units[range]}</small>
            </div>
            <Plot key={range + skill + line} points={result.points} line={line} />
          </div>
          <section className="xp-top">
            <h3>Top gains</h3>
            {result.by_skill.slice(0, 4).map((row) =>
              <button key={row.skill} type="button" className="quiet" aria-pressed={skill === row.skill}
                onClick={() => choose(row.skill)}>
                <SkillIcon skill={row.skill} />{row.skill}<strong>{formatNumber(row.xp_gained)}</strong>
              </button>)}
            {!result.by_skill.length && <small>No gains recorded in this period.</small>}
          </section>
        </div>}
    </section>
  );
}

function Plot({ points, line }: { points: Point[]; line: boolean }) {
  const [index, highlight] = useState<number | null>(null);
  const values = points.map((p) => line ? p.cumulative_xp : p.xp_gained);
  const min = Math.min(0, ...values);
  const max = Math.max(0, ...values);
  const x = (i: number) => 100 * (i + 0.5) / points.length;
  const y = (value: number) => 94 - 88 * (value - min) / (max - min || 1);
  const active = index == null ? null : points[index];
  const label = (p: Point) => p.bucket_start.slice(0, 16).replace("T", " ") + " UTC";
  return (
    <>
      <div className="xp-plot" onMouseLeave={() => highlight(null)}>
        {line && <svg viewBox="0 0 100 100" preserveAspectRatio="none" aria-hidden="true">
          <polyline points={values.map((value, i) => x(i) + "," + y(value)).join(" ")}
            fill="none" stroke="currentColor" strokeWidth="2" vectorEffect="non-scaling-stroke" />
        </svg>}
        {points.map((point, i) => {
          const top = y(values[i]!);
          return (
            <button type="button" key={point.bucket_start}
              aria-label={`${label(point)}, ${formatNumber(point.xp_gained)} XP gained, ${formatNumber(point.cumulative_xp)} cumulative XP, ${levels(point.levels_gained)} gained`}
              onMouseEnter={() => highlight(i)} onFocus={() => highlight(i)}
              onClick={() => highlight(i)} onBlur={() => highlight(null)}>
              {line ? <span className="xp-dot" style={{ top: top + "%" }} />
                : <span className="xp-bar" style={{
                    top: Math.min(y(0), top) + "%", height: Math.abs(y(0) - top) + "%",
                  }} />}
            </button>
          );
        })}
        {active && <div className="xp-tip" role="tooltip"
          style={{ left: `clamp(0px, ${x(index!)}% - 6rem, 100% - 12rem)` }}>
          <strong>{label(active)}</strong>
          <span>{formatNumber(active.xp_gained)} XP gained</span>
          <span>{formatNumber(active.cumulative_xp)} cumulative XP</span>
          <span>{levels(active.levels_gained)} gained</span>
          <span>{formatNumber(active.total_xp)} total XP</span>
        </div>}
      </div>
      <div className="xp-axis">
        <small>{points[0]?.label}</small>
        {points.length > 2 && <small>{points[Math.floor(points.length / 2)]?.label}</small>}
        {points.length > 1 && <small>{points.at(-1)?.label}</small>}
      </div>
    </>
  );
}
