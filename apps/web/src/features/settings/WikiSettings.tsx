import { useQueryClient } from "@tanstack/react-query";
import { api, data } from "../../api/client";
import { useSyncStatus } from "../../api/hooks";
import { useWorkbenchMutation } from "../../state/identity";
import { useSession } from "../../state/session";
import { useNotify } from "../../state/toasts";
import { Pending, StatusChip } from "../../ui/bits";
import { formatAgo, formatMoment, formatNumber, useNow } from "../../ui/format";
import { WikiLink } from "../wiki/WikiLink";

const BUCKET_LABELS: Record<string, string> = {
  infobox_item: "Items",
  recipe: "Recipes",
  storeline: "Shop stock",
  disassembly: "Disassembly",
  dropsline: "Drops",
  infobox_monster: "Monsters",
  infobox_quest: "Quests",
  infobox_artefact: "Artefacts",
  item_spawns: "Item spawns",
  farming_crops: "Farming crops",
  shops: "Shop locations",
  locations: "Places",
  resource_nodes: "Mining, fishing & hotspots",
  quest_rewards: "Quest rewards",
};
const COVERAGE = {
  full: { status: "met", label: "Complete" },
  partial: { status: "unknown", label: "Partial" },
  missing: { status: "unmet", label: "None" },
} as const;

export function WikiSettings() {
  const client = useQueryClient();
  const notify = useNotify();
  const { is_admin } = useSession();
  const now = useNow(60_000);
  const status = useSyncStatus();
  // Nearly everything on screen comes from this data, so all of it is refetched.
  const options = {
    onError: (error: Error) => notify(error),
    onSettled: () => client.invalidateQueries(),
  };
  const seed = useWorkbenchMutation({
    mutationFn: () => data(api.POST("/api/sync/seed-fixtures")),
    onSuccess: () => notify("Sample data loaded"),
    ...options,
  });
  const refresh = useWorkbenchMutation({
    mutationFn: () => data(api.POST("/api/sync/incremental")),
    onSuccess: (report) =>
      notify(
        report.status === "failed"
          ? new Error(`${report.error}. Your saved data is unchanged.`)
          : `Checked ${formatNumber(report.changes_seen)} wiki changes; ` +
              `${report.guides_refreshed.length + report.pages_refreshed.length} saved pages updated`,
      ),
    ...options,
  });
  const download = useWorkbenchMutation({
    // None by name means all of them.
    mutationFn: (names: string[]) =>
      data(api.POST("/api/sync/buckets", { body: { buckets: names } })),
    onSuccess: () => notify("Downloading in the background. You can keep using the workbench."),
    ...options,
  });

  if (!status.data) return <Pending error={status.error} onRetry={() => void status.refetch()} />;
  const { buckets, last_sync, running, guides, teleports } = status.data;
  const { auto_sync_hours, next_auto_sync_at } = status.data;
  const lacking = Object.entries(buckets).filter(
    ([, bucket]) => bucket.is_stale || bucket.coverage !== "full",
  );
  const isBusy = running || seed.isPending || refresh.isPending || download.isPending;
  return (
    <section className="panel">
      <header className="panel-head">
        <h2>Wiki data</h2>
        <small>
          {running
            ? "Syncing…"
            : last_sync
              ? `Last sync ${formatAgo(last_sync.finished_at, now)}`
              : "Never synced"}
        </small>
      </header>
      {last_sync?.status === "failed" && (
        <p className="notice notice-error">The last sync failed: {last_sync.error}</p>
      )}
      {last_sync && last_sync.warnings.length > 0 && (
        <details>
          <summary>The last sync left some things as they were ({last_sync.warnings.length})</summary>
          <ul className="muted">
            {last_sync.warnings.map((warning) => (
              <li key={warning}>{warning}</li>
            ))}
          </ul>
        </details>
      )}
      {lacking.length > 0 && !running && (
        <p className="notice">
          {lacking.length === 1
            ? "1 catalogue is missing or out of date."
            : `${lacking.length} catalogues are missing or out of date.`}{" "}
          {is_admin
            ? "Sync Wiki Data downloads what is needed."
            : "Whoever runs this workbench can download them."}
        </p>
      )}
      <ul className="buckets">
        {Object.entries(buckets).map(([name, bucket]) => (
          <li key={name}>
            <span>{BUCKET_LABELS[name] ?? name}</span>
            <small>{formatNumber(bucket.rows)}</small>
            <StatusChip
              {...(bucket.is_stale
                ? { status: "unknown", label: "Out of date" }
                : COVERAGE[bucket.coverage])}
            />
          </li>
        ))}
      </ul>
      <p className="muted">
        {formatNumber(guides)} quest guides and {formatNumber(teleports)} teleports saved.
      </p>
      {auto_sync_hours > 0 && (
        <p className="muted">
          Auto-checks for wiki changes every {formatNumber(auto_sync_hours)} h
          {next_auto_sync_at === null
            ? ", once there has been a first sync."
            : running
              ? "."
              : Date.parse(next_auto_sync_at) <= now
                ? ". The next one is about to start."
                : `. Next: ${formatMoment(next_auto_sync_at)}.`}
        </p>
      )}
      {is_admin && (
        <div className="actions">
          <button type="button" disabled={isBusy} onClick={() => refresh.mutate()}>
            {refresh.isPending ? "Checking…" : "Check for changes"}
          </button>
          <button
            type="button"
            disabled={isBusy}
            title="Thousands of records, fetched slowly so as not to burden the wiki"
            className={lacking.length > 0 ? "primary-action" : undefined}
            onClick={() => download.mutate(lacking.map(([name]) => name))}
          >
            Sync Wiki Data
          </button>
          <button type="button" className="quiet" disabled={isBusy} onClick={() => seed.mutate()}>
            Load sample data
          </button>
        </div>
      )}
      <p className="muted">
        Game data from the{" "}
        <WikiLink url="https://runescape.wiki/">RuneScape Wiki</WikiLink>
        , CC BY-NC-SA 3.0. Not affiliated with Jagex.
      </p>
    </section>
  );
}
