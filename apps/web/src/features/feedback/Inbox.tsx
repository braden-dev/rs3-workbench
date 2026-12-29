import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { api, data } from "../../api/client";
import type { components } from "../../api/schema";
import { useWorkbenchMutation } from "../../state/identity";
import { useSession } from "../../state/session";
import { useNotify } from "../../state/toasts";
import { Field, Pending } from "../../ui/bits";
import { needsFeedbackUpdate, summary, UPDATE_MESSAGE } from "./Feedback";
import { isScreenshot } from "./screenshot";

type Report = components["schemas"]["FeedbackReport"];
type Status = Report["status"];
const labels = { open: "Open", resolved: "Resolved", dismissed: "Dismissed" };

export function FeedbackInbox() {
  const { is_admin } = useSession();
  const [filter, setFilter] = useState<Status | "all">(is_admin ? "open" : "all");
  const inbox = useQuery({
    queryKey: ["feedback", filter],
    queryFn: () => data(api.GET("/api/feedback", {
      params: { query: filter === "all" ? {} : { status: filter } },
    })),
    staleTime: 0,
  });
  return (
    <section className="panel feedback-inbox" data-private>
      <header className="panel-head">
        <h2>{is_admin ? "Feedback & Bug Reports" : "My feedback & bug reports"}</h2>
        {is_admin && inbox.data && <span className="badge">{inbox.data.open_count} open</span>}
      </header>
      {is_admin && (
        <div className="actions">
          <select aria-label="Filter reports" value={filter}
            onChange={(event) => setFilter(event.target.value as typeof filter)}>
            <option value="open">Open</option>
            <option value="all">All</option>
            <option value="resolved">Resolved</option>
            <option value="dismissed">Dismissed</option>
          </select>
          <button type="button" className="quiet" disabled={inbox.isFetching}
            onClick={() => void inbox.refetch()}>Refresh</button>
        </div>
      )}
      {needsFeedbackUpdate(inbox.error) ? <p className="muted">{UPDATE_MESSAGE}</p>
        : !inbox.data ? <Pending error={inbox.error} onRetry={() => void inbox.refetch()} />
        : inbox.data.reports.length === 0 ? (
          <p className="muted">{filter === "all" ? "No reports yet." : `No ${filter} reports.`}</p>
        ) : (
          <div className="report-list">
            {inbox.data.reports.map((report) => (
              <article className="report" key={report.id}>
                <header className="panel-head">
                  <strong>{report.kind === "bug" ? "Bug report" : "Feedback"}</strong>
                  <span className="badge">{labels[report.status]}</span>
                </header>
                <small>{[is_admin && report.principal_id, report.rsn,
                  new Date(report.created_at).toLocaleString()].filter(Boolean).join(" · ")}</small>
                <p>{report.message}</p>
                {is_admin && (
                  <>
                    <small>{summary(report.context)}</small>
                    {report.has_screenshot && <Screenshot id={report.id} />}
                    <Manage key={report.updated_at + report.status} report={report} />
                  </>
                )}
              </article>
            ))}
          </div>
        )}
    </section>
  );
}

function Screenshot({ id }: { id: string }) {
  const [show, setShow] = useState(false);
  const { data: image, error } = useQuery({
    queryKey: ["feedback-image", id],
    queryFn: () => data(api.GET("/api/feedback/{report_id}/screenshot", {
      params: { path: { report_id: id }, query: { format: "data_url" } },
    })),
    enabled: show,
    gcTime: 0,
  });
  return (
    <div>
      <button type="button" className="link" aria-expanded={show} onClick={() => setShow(!show)}>
        {show ? "Hide screenshot" : "View screenshot"}
      </button>
      {show && (image && isScreenshot(image.data_url, image.mime_type)
        ? <img src={image.data_url} alt="Attached screenshot" />
        : <p className="muted">{error || image ? "Unable to show screenshot." : "Loading…"}</p>)}
    </div>
  );
}

function Manage({ report }: { report: Report }) {
  const [status, setStatus] = useState(report.status);
  const [note, setNote] = useState(report.admin_note ?? "");
  const client = useQueryClient();
  const notify = useNotify();
  const save = useWorkbenchMutation({
    mutationFn: () => data(api.PATCH("/api/feedback/{report_id}", {
      params: { path: { report_id: report.id } },
      body: { status, admin_note: note },
    })),
    onSuccess: () => {
      notify("Report updated.");
      void client.invalidateQueries({ queryKey: ["feedback"] });
    },
    onError: notify,
  });
  return (
    <div className="report-edit">
      <Field label="Admin note">
        <textarea maxLength={4000} rows={2} value={note} disabled={save.isPending}
          onChange={(event) => setNote(event.target.value)} />
      </Field>
      <div className="actions">
        <select aria-label="Report status" value={status} disabled={save.isPending}
          onChange={(event) => setStatus(event.target.value as Status)}>
          {Object.entries(labels).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
        </select>
        <button type="button" onClick={() => save.mutate(undefined)}
          disabled={save.isPending || (status === report.status && note === report.admin_note)}>
          Save changes
        </button>
      </div>
    </div>
  );
}
