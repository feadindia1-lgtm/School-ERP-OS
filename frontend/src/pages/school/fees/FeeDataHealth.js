import { useCallback, useEffect, useState } from "react";
import { api, formatApiError } from "@/lib/api";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { F, Panel } from "./feeShared";

const LABELS = {
  interrupted_payments: "Payments interrupted while saving", interrupted_payment_changes: "Allocations, reversals or refunds interrupted",
  interrupted_refunds: "Refund approvals interrupted", unapplied_adjustments: "Approved adjustments not yet applied",
  interrupted_family_collections: "Family collections interrupted", family_collections_needing_retry: "Family collections partly recorded (retry from Collect \u2192 Family)",
  unposted_ledger_records: "Records with ledger entries still to write", demand_status_mismatch: "Demands showing the wrong status",
};

function Recovery() {
  const [rep, setRep] = useState(null);
  const [busy, setBusy] = useState(false);
  const load = useCallback(async () => {
    try { setRep((await api.get(`${F}/recovery/status`)).data); } catch (e) { toast.error(formatApiError(e)); }
  }, []);
  useEffect(() => { load(); }, [load]);
  const run = async () => {
    setBusy(true);
    try {
      const { data } = await api.post(`${F}/recovery/run`, { older_than_seconds: 120 });
      const n = Object.values(data.fixed).reduce((a, b) => a + b, 0);
      toast.success(n ? `Recovery finished: ${n} item(s) completed or safely rolled back` : "Nothing needed recovery");
      load();
    } catch (e) { toast.error(formatApiError(e)); } finally { setBusy(false); }
  };
  if (!rep) return null;
  const rows = Object.entries(rep.found).filter(([, v]) => v > 0);
  return (
    <Panel title="Posting recovery" testid="recovery-panel" right={<Button size="sm" onClick={run} disabled={busy} data-testid="btn-run-recovery">{busy ? "Running\u2026" : "Run recovery"}</Button>}>
      {rows.length === 0 ? <div className="text-sm text-emerald-700" data-testid="recovery-healthy">All fee postings are complete.</div>
        : rows.map(([k, v]) => <div key={k} className="text-sm border-t py-1 flex justify-between" data-testid={`recovery-found-${k}`}><span>{LABELS[k] || k}</span><b className="font-mono">{v}</b></div>)}
      <p className="text-xs text-[var(--tinted-grey-500)]">Only items untouched for 2+ minutes are processed, so saves in progress are never disturbed. Each step can run once only: repeating recovery never duplicates a payment, receipt or ledger entry.</p>
    </Panel>
  );
}

function MapRow({ r, classes, yearId, onDone }) {
  const [cid, setCid] = useState("");
  const [sec, setSec] = useState("");
  const [busy, setBusy] = useState(false);
  const cls = classes.find((c) => c.id === cid);
  const dupName = (c) => classes.filter((x) => x.name.trim().toLowerCase() === c.name.trim().toLowerCase()).length > 1;
  const save = async () => {
    setBusy(true);
    try {
      const { data } = await api.post(`${F}/enrollment-mapping/${r.enrollment_id}`, { academic_year_id: yearId, class_id: cid, section_id: sec || null });
      toast.success(data.structures_assigned.length ? `${r.student_name} mapped and added to ${data.structures_assigned.join(", ")}. Generate demands to bill them.`
        : `${r.student_name} mapped. No fee structure is assigned to that class yet — assign one in Structures, then generate demands.`); onDone();
    } catch (e) { toast.error(formatApiError(e)); } finally { setBusy(false); }
  };
  return (
    <div className="border-t py-2 text-xs space-y-1" data-testid={`mapping-row-${r.enrollment_id}`}>
      <div><b>{r.student_name}</b> <span className="font-mono">{r.admission_number}</span> · recorded as "{r.class_name || "-"}" / "{r.section || "-"}"</div>
      <div className="text-red-700">{r.messages.join("; ")}</div>
      {r.mappable ? (
        <div className="flex flex-wrap gap-2 items-center">
          <Select value={cid} onValueChange={(v) => { setCid(v); setSec(""); }}><SelectTrigger className="w-44 h-8" data-testid={`mapping-class-${r.enrollment_id}`}><SelectValue placeholder="Class" /></SelectTrigger>
            <SelectContent>{classes.map((c) => <SelectItem key={c.id} value={c.id}>{c.name}{dupName(c) ? ` (code ${c.code || "-"})` : ""}</SelectItem>)}</SelectContent></Select>
          {cls?.sections.length > 0 && <Select value={sec} onValueChange={setSec}><SelectTrigger className="w-32 h-8" data-testid={`mapping-section-${r.enrollment_id}`}><SelectValue placeholder="Section" /></SelectTrigger>
            <SelectContent>{cls.sections.map((s) => <SelectItem key={s.id} value={s.id}>{s.name}</SelectItem>)}</SelectContent></Select>}
          <Button size="sm" disabled={busy || !cid || (cls?.sections.length > 0 && !sec)} onClick={save} data-testid={`btn-map-${r.enrollment_id}`}>{busy ? "Saving…" : "Save mapping"}</Button>
        </div>
      ) : <div>Fix this in the student's record: end the wrong enrollment first.</div>}
    </div>
  );
}

function Mapping({ ctx }) {
  const [m, setM] = useState(null);
  const load = useCallback(async () => {
    if (!ctx.yearId) return;
    try { setM((await api.get(`${F}/enrollment-mapping`, { params: { academic_year_id: ctx.yearId } })).data); } catch (e) { toast.error(formatApiError(e)); }
  }, [ctx.yearId]);
  useEffect(() => { load(); }, [load]);
  if (!m) return null;
  return (
    <Panel title={`Enrollments needing a class mapping (${m.rows.length})`} testid="mapping-panel">
      {m.rows.length === 0 && <div className="text-sm text-emerald-700" data-testid="mapping-empty">Every active enrollment matches exactly one class and section.</div>}
      {m.rows.map((r) => <MapRow key={r.enrollment_id} r={r} classes={m.classes} yearId={ctx.yearId} onDone={load} />)}
      <p className="text-xs text-[var(--tinted-grey-500)]">{m.note}</p>
    </Panel>
  );
}

export function DataHealthTab({ ctx }) {
  return <div className="space-y-6" data-testid="fee-data-health"><Recovery /><Mapping ctx={ctx} /></div>;
}
