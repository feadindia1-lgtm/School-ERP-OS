import { useCallback, useEffect, useState } from "react";
import { api, formatApiError } from "@/lib/api";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { ActionDialog, F, NoAccess, PageHead, Panel, Pill, todayLocal, useFeeContext } from "./feeShared";
import { MidSessionPreview } from "./FeeMidSession";

export function FeeBillingPage() {
  const ctx = useFeeContext();
  const today = todayLocal();
  const [upTo, setUpTo] = useState(today);
  const [asOf, setAsOf] = useState(today);
  const [result, setResult] = useState(null);
  const [runs, setRuns] = useState([]);
  const [busy, setBusy] = useState(false);
  const loadRuns = useCallback(async () => {
    if (!ctx.yearId) return;
    try { setRuns((await api.get(`${F}/generation-runs`, { params: { academic_year_id: ctx.yearId } })).data); } catch (e) { toast.error(formatApiError(e)); }
  }, [ctx.yearId]);
  useEffect(() => { loadRuns(); }, [loadRuns]);
  const generate = async (dry) => {
    try {
      setBusy(true);
      const { data } = await api.post(`${F}/demands/generate`, { academic_year_id: ctx.yearId, up_to_date: upTo || null, dry_run: dry, preview_token: dry ? null : result?.preview_token });
      setResult(data);
      if (!dry) { toast.success(`${data.created} demand(s) issued, ${data.already_issued} already existed`); loadRuns(); ctx.reload(); }
    } catch (e) { toast.error(formatApiError(e)); if (!dry) setResult(null); } finally { setBusy(false); }
  };
  const ready = result?.dry_run && result.preview_token;
  const late = async () => {
    try { const { data } = await api.post(`${F}/late-fees/apply`, { academic_year_id: ctx.yearId, as_of: asOf }); toast.success(`Late fees: ${data.demands_charged} demand(s), ${ctx.fmt(data.total_late_fee)}`); }
    catch (e) { toast.error(formatApiError(e)); }
  };
  if (ctx.denied) return <NoAccess />;
  return (
    <div className="space-y-6" data-testid="fee-billing-page">
      <PageHead title="Billing" sub="Issue demands from assigned structures and transport. Running it again never creates duplicates for the same student, fee head and period." ctx={ctx} />
      <div className="grid grid-cols-1 lg:grid-cols-2 gap-6 [&>*]:min-w-0">
        <Panel title="Issue demands" testid="generate-panel">
          <div className="space-y-1"><Label className="overline text-[9px]">Bill periods due up to</Label><Input type="date" value={upTo} onChange={(e) => { setUpTo(e.target.value); setResult(null); }} data-testid="generate-up-to" /></div>
          <p className="text-xs text-[var(--tinted-grey-500)]">Preview first: issuing uses exactly the previewed calculation. If setup changes in between, you will be asked to preview again.</p>
          <div className="flex gap-2">
            <Button variant="outline" onClick={() => generate(true)} disabled={!ctx.yearId || busy} data-testid="btn-generate-preview">Preview</Button>
            <Button onClick={() => generate(false)} disabled={!ctx.yearId || busy || !ready} data-testid="btn-generate-issue">Issue previewed demands</Button>
          </div>
          {result && (
            <div className="text-xs space-y-1" data-testid="generate-result">
              <div className="text-sm font-semibold">{result.dry_run ? "Preview: " : ""}{result.created} new · {result.already_issued} already issued · {ctx.fmt(result.total_net)} · {result.students} students</div>
              {result.skipped.length > 0 && <div className="text-amber-800" data-testid="generate-skipped">{result.skipped.length} skipped (e.g. {result.skipped[0].reason.replace(/_/g, " ")})</div>}
              {result.skipped.some((s) => s.reason === "enrollment_needs_mapping") && <div className="text-amber-800" data-testid="generate-needs-mapping">{result.skipped.filter((s) => s.reason === "enrollment_needs_mapping").length} student(s) not billed because their enrollment matches no class or more than one class/section. Map them in Fee setup → Data health, then generate again.</div>}
              {result.ledger_repaired > 0 && <div className="text-emerald-700" data-testid="generate-ledger-repaired">{result.ledger_repaired} missing ledger entr(ies) from an earlier interrupted run were written.</div>}
              {result.preview.slice(0, 12).map((p, i) => <div key={i} className="font-mono">{p.student_name} · {p.fee_head_name} · {p.period_label} · {ctx.fmt(p.net)}{p.discount ? ` (−${ctx.fmt(p.discount)})` : ""}</div>)}
            </div>
          )}
        </Panel>
        <Panel title="Late fees" testid="late-fee-panel">
          <p className="text-xs text-[var(--tinted-grey-500)]">Charges each fee head's late-fee rule (or the school default) on unpaid demands past due date + grace days, up to the cap. Safe to run again: only the difference is added.</p>
          <div className="space-y-1"><Label className="overline text-[9px]">As of</Label><Input type="date" value={asOf} max={today} onChange={(e) => setAsOf(e.target.value)} data-testid="late-as-of" /></div>
          <Button onClick={late} disabled={!ctx.yearId} data-testid="btn-apply-late-fees">Apply late fees</Button>
        </Panel>
      </div>
      {result?.dry_run && (result.mid_session?.length > 0 || result.review?.length > 0 || result.issued_differs?.length > 0) && (
        <Panel title="Mid-session calculation" testid="mid-preview-panel"><MidSessionPreview ctx={ctx} result={result} /></Panel>
      )}
      <Panel title="Recent runs" testid="generation-runs">
        {runs.map((r) => <div key={r.id} className="text-xs border-t pt-2 font-mono" data-testid={`run-row-${r.run_id}`}>{new Date(r.created_at).toLocaleString()} · up to {r.up_to_date || "year end"} · {r.created} new · {r.already_issued} existing · {ctx.fmt(r.total_net)}</div>)}
        {runs.length === 0 && <div className="text-xs text-[var(--tinted-grey-500)]">No demands issued yet.</div>}
      </Panel>
    </div>
  );
}

function Row({ children, testid }) {
  return <div className="flex flex-wrap items-center justify-between gap-2 border-t border-[var(--tinted-grey-200)] py-2 text-sm" data-testid={testid}>{children}</div>;
}

export function FeeApprovalsPage() {
  const ctx = useFeeContext();
  const [data, setData] = useState({ concessions: [], adjustments: [], refunds: [] });
  const load = useCallback(async () => {
    if (!ctx.yearId) return;
    const p = { academic_year_id: ctx.yearId };
    try {
      const [c, a, r] = await Promise.all([api.get(`${F}/concessions`, { params: { ...p, status: "pending" } }), api.get(`${F}/adjustments`, { params: { ...p, status: "pending" } }),
        api.get(`${F}/refunds`, { params: { ...p, status: "requested" } })]);
      setData({ concessions: c.data, adjustments: a.data, refunds: r.data });
    } catch (e) { toast.error(formatApiError(e)); }
  }, [ctx.yearId]);
  useEffect(() => { load(); }, [load]);
  const [action, setAction] = useState(null);
  const decide = (kind, id, act) => setAction({
    title: act === "approve" ? "Approve this request?" : "Reject this request?", submitLabel: act === "approve" ? "Approve" : "Reject",
    note: act === "approve" && kind === "refunds" ? "Approving records the refund as paid out by the stated method and reopens any dues it releases." : null,
    fields: [{ key: "note", label: "Note (optional)" }],
    onSubmit: async (v) => { await api.post(`${F}/${kind}/${id}/${act}`, { note: v.note || null }); toast.success(act === "approve" ? "Approved" : "Rejected"); load(); },
  });
  const btns = (kind, id) => (
    <div className="flex gap-1">
      <Button size="sm" onClick={() => decide(kind, id, "approve")} data-testid={`btn-approve-${kind}-${id}`}>Approve</Button>
      <Button size="sm" variant="ghost" onClick={() => decide(kind, id, "reject")} data-testid={`btn-reject-${kind}-${id}`}>Reject</Button>
    </div>
  );
  if (ctx.denied) return <NoAccess />;
  return (
    <div className="space-y-6" data-testid="fee-approvals-page">
      <ActionDialog action={action} onClose={() => setAction(null)} />
      <PageHead title="Approvals" sub="Discounts and waivers above the school's limit, and every refund, wait here. Nobody can approve their own request." ctx={ctx} />
      <Panel title={`Concessions & scholarships (${data.concessions.length})`} testid="approvals-concessions">
        {data.concessions.map((c) => (
          <Row key={c.id} testid={`approval-concession-${c.id}`}>
            <span><b>{c.name}</b> ({c.kind}) · {c.type === "percent" ? `${c.value}%` : ctx.fmt(c.value)} · est. {ctx.fmt(c.estimated_value)} for the year · asked by {c.requested_by_name} — <i>{c.reason}</i></span>{btns("concessions", c.id)}
          </Row>
        ))}
      </Panel>
      <Panel title={`Waivers & decreases (${data.adjustments.length})`} testid="approvals-adjustments">
        {data.adjustments.map((a) => (
          <Row key={a.id} testid={`approval-adjustment-${a.id}`}>
            <span><Pill status={a.kind} /> {ctx.fmt(a.amount)} on {a.fee_head_name} {a.period_label} · asked by {a.requested_by_name} — <i>{a.reason}</i></span>{btns("adjustments", a.id)}
          </Row>
        ))}
      </Panel>
      <Panel title={`Refunds (${data.refunds.length})`} testid="approvals-refunds">
        {data.refunds.map((r) => (
          <Row key={r.id} testid={`approval-refund-${r.id}`}>
            <span>{ctx.fmt(r.amount)} from receipt {r.receipt_no} by {r.method.replace("_", " ")} on {r.refund_date} · asked by {r.requested_by_name} — <i>{r.reason}</i></span>{btns("refunds", r.id)}
          </Row>
        ))}
      </Panel>
    </div>
  );
}
