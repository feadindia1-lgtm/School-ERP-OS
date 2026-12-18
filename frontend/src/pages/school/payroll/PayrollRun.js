import { useCallback, useEffect, useState } from "react";
import { api, formatApiError } from "@/lib/api";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Panel, Pill, downloadFile, newKey } from "../fees/feeShared";

export const PRL = "/school/payroll";
export const fmt = (v, cur = "INR") => `${cur} ${((v || 0) / 100).toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;
export const toMinor = (s) => Math.round(parseFloat(String(s).replace(/,/g, "")) * 100);
export const run = async (fn, ok) => { try { const r = await fn(); if (ok) toast.success(ok); return r?.data ?? true; } catch (e) { toast.error(formatApiError(e)); return null; } };

function ItemRow({ it, r, can, onChange }) {
  const [open, setOpen] = useState(false);
  const [adj, setAdj] = useState({ lwp_days: "", excused_days: "", late_waived: "", reason: "" });
  const reviewed = r.reviews?.[it.employee_id]?.input_hash === it.input_hash;
  const draft = r.status === "draft";
  const addAdj = async () => {
    const body = { employee_id: it.employee_id, period_key: r.period_key, lwp_days: Number(adj.lwp_days || 0), excused_days: Number(adj.excused_days || 0), late_waived: Number(adj.late_waived || 0), reason: adj.reason };
    if (await run(() => api.post(`${PRL}/attendance-adjustments`, body), "Adjustment saved — recalculate to apply")) setAdj({ lwp_days: "", excused_days: "", late_waived: "", reason: "" });
  };
  const n = it.inputs || {};
  return (
    <>
      <tr className="border-t cursor-pointer hover:bg-[var(--tinted-grey-100)]" onClick={() => setOpen(!open)} data-testid={`payroll-row-${it.employee_id}`}>
        <td className="p-2">{it.employee_name} <span className="text-[10px] font-mono">{it.employee_code}</span></td>
        <td className="font-mono">{n.unpaid_days ?? "—"}</td><td className="font-mono">{fmt(it.gross, r.currency)}</td>
        <td className="font-mono">{fmt(it.total_deductions, r.currency)}</td><td className="font-mono font-bold" data-testid={`payroll-net-${it.employee_id}`}>{fmt(it.net, r.currency)}</td>
        <td>{it.flags.length ? <span className={reviewed ? "text-emerald-700" : "text-amber-700"}>{it.flags.length} flag(s){reviewed ? " · reviewed" : ""}</span> : "—"}</td>
      </tr>
      {open && (
        <tr><td colSpan={6} className="p-3 bg-[var(--tinted-grey-100)] text-xs space-y-2" data-testid={`payroll-detail-${it.employee_id}`}>
          {n.basis && <div>Attendance: {n.working_days} working days in employment · present {n.present} · paid leave {n.paid_leave} · unpaid leave {n.unpaid_leave} · pending leave {n.pending_leave} · absences without leave {n.unexplained} · missing records {n.missing} · lates {n.lates} · not employed {n.not_employed_days}</div>}
          {it.flags.map((f, k) => <div key={k} className="text-amber-800">⚑ {f}</div>)}
          <div className="grid md:grid-cols-3 gap-2">
            <div><b>Earnings</b>{it.earnings.map((e) => <div key={e.code} className="font-mono">{e.name}: {fmt(e.amount, r.currency)}</div>)}</div>
            <div><b>Deductions</b>{it.deductions.map((x) => <div key={x.code} className="font-mono">{x.name}: {fmt(x.amount, r.currency)}{x.unconfigured ? " (no rule)" : ""}</div>)}</div>
            <div><b>Employer</b>{it.employer_contributions.map((x) => <div key={x.code} className="font-mono">{x.name}: {fmt(x.amount, r.currency)}</div>)}</div>
          </div>
          <div className="space-y-0.5">{it.formulas.map((f, k) => <div key={k} className="font-mono text-[11px]">{f}</div>)}</div>
          {draft && can("payroll.prepare") && r.kind === "regular" && (
            <div className="flex flex-wrap gap-2 items-end border-t pt-2">
              {[["lwp_days", "LWP days"], ["excused_days", "Excused days"], ["late_waived", "Lates waived"]].map(([k, p]) => <Input key={k} className="w-28 h-8" placeholder={p} value={adj[k]} onChange={(e) => setAdj({ ...adj, [k]: e.target.value })} data-testid={`adj-${k}-${it.employee_id}`} />)}
              <Input className="w-56 h-8" placeholder="Reason" value={adj.reason} onChange={(e) => setAdj({ ...adj, reason: e.target.value })} data-testid={`adj-reason-${it.employee_id}`} />
              <Button size="sm" variant="outline" onClick={addAdj} data-testid={`btn-adj-${it.employee_id}`}>Add attendance adjustment</Button>
              {it.flags.length > 0 && !reviewed && <Button size="sm" onClick={async () => { if (await run(() => api.post(`${PRL}/runs/${r.id}/review`, { employee_id: it.employee_id, note: "Reviewed in payroll preview" }), "Marked reviewed")) onChange(); }} data-testid={`btn-review-${it.employee_id}`}>Mark reviewed</Button>}
            </div>
          )}
        </td></tr>
      )}
    </>
  );
}

function Payments({ r }) {
  const [pays, setPays] = useState({});
  const [refs, setRefs] = useState({});
  const [keys] = useState({});
  const load = useCallback(async () => { const d = await run(() => api.get(`${PRL}/runs/${r.id}/payments`)); if (d) setPays(Object.fromEntries(d.map((p) => [p.employee_id, p]))); }, [r.id]);
  useEffect(() => { load(); }, [load]);
  const rec = async (eid, status) => {
    const k = `${eid}:${status}:${refs[eid] || ""}`;
    keys[k] = keys[k] || newKey();
    if (await run(() => api.post(`${PRL}/runs/${r.id}/payments`, { employee_id: eid, status, reference: refs[eid] || null, paid_on: new Date().toISOString().slice(0, 10), note: status === "failed" ? "Transfer failed" : null, idempotency_key: keys[k] }), status === "paid" ? "Payment recorded" : "Failure recorded")) load();
  };
  return (
    <Panel title="Salary payments" testid="payroll-payments" right={<Button size="sm" variant="outline" onClick={() => downloadFile(`${PRL}/runs/${r.id}/bank-sheet.csv`, {}, "bank-sheet.csv")} data-testid="btn-bank-sheet">Bank transfer sheet</Button>}>
      <p className="text-xs text-[var(--tinted-grey-500)]">Pay through your bank, then record each confirmed transfer reference. A failed transfer can be retried; a paid salary can't be paid twice.</p>
      {r.items.map((it) => { const p = pays[it.employee_id]; return (
        <div key={it.employee_id} className="flex flex-wrap items-center gap-2 border-t py-1 text-xs" data-testid={`pay-row-${it.employee_id}`}>
          <span className="w-48">{it.employee_name}</span><span className="font-mono w-32">{fmt(it.net, r.currency)}</span><Pill status={p?.status || "pending"} testid={`pay-status-${it.employee_id}`} />
          {p?.reference && <span className="font-mono">{p.reference}</span>}
          {p?.status !== "paid" && <><Input className="w-40 h-8" placeholder="UTR / reference" value={refs[it.employee_id] || ""} onChange={(e) => setRefs({ ...refs, [it.employee_id]: e.target.value })} data-testid={`pay-ref-${it.employee_id}`} />
            <Button size="sm" onClick={() => rec(it.employee_id, "paid")} data-testid={`btn-paid-${it.employee_id}`}>Mark paid</Button>
            <Button size="sm" variant="ghost" onClick={() => rec(it.employee_id, "failed")} data-testid={`btn-failed-${it.employee_id}`}>Transfer failed</Button></>}
        </div>); })}
    </Panel>
  );
}

function Payslips({ id }) {
  const [list, setList] = useState([]);
  useEffect(() => { run(() => api.get(`${PRL}/payslips`, { params: { run_id: id } })).then((d) => d && setList(d)); }, [id]);
  return (
    <Panel title="Payslips" testid="payroll-run-payslips">
      {list.map((p) => <div key={p.id} className="flex flex-wrap justify-between items-center gap-2 border-t py-1 text-xs" data-testid={`run-payslip-${p.id}`}>
        <span className="font-mono">{p.payslip_no} · {p.item.employee_name} · {fmt(p.item.net, p.currency)}</span>
        <Button size="sm" variant="ghost" onClick={() => downloadFile(`${PRL}/payslips/${p.id}/pdf`, {}, `${p.payslip_no}.pdf`)} data-testid={`btn-run-payslip-pdf-${p.id}`}>PDF</Button></div>)}
    </Panel>
  );
}

export function RunDetail({ id, can, me, onChanged }) {
  const [r, setR] = useState(null);
  const load = useCallback(async () => { const d = await run(() => api.get(`${PRL}/runs/${id}`)); if (d) setR(d); }, [id]);
  useEffect(() => { load(); }, [load]);
  if (!r) return null;
  const act = async (path, body, ok) => { const d = await run(() => api.post(`${PRL}/runs/${id}/${path}`, body), ok); if (d) { setR(d.items ? d : r); load(); onChanged(); } };
  const s = r.status;
  return (
    <div className="space-y-4" data-testid="payroll-run-detail">
      <Panel title={`${r.kind === "regular" ? "Payroll" : `Supplemental #${r.seq}`} ${r.period_key}`} testid="payroll-run-head" right={<Pill status={s} testid="payroll-run-status" />}>
        <div className="text-xs">Period {r.period_start} → {r.period_end} · attendance final after {r.cutoff_date} · pay date {r.pay_date} · prepared by {r.computed_by_name || "—"} · approved by {r.approved_by_name || "—"}</div>
        {r.reason && <div className="text-xs">Reason: {r.reason}</div>}
        <div className="flex flex-wrap gap-2">
          {s === "draft" && can("payroll.prepare") && <Button size="sm" variant="outline" onClick={() => act("compute", {}, "Calculated")} data-testid="btn-run-compute">{r.computed_at ? "Recalculate" : "Calculate preview"}</Button>}
          {s === "draft" && r.computed_at && can("payroll.prepare") && <Button size="sm" onClick={() => act("submit", { preview_hash: r.preview_hash }, "Submitted for approval")} data-testid="btn-run-submit">Submit for approval</Button>}
          {s === "submitted" && can("payroll.approve") && ([r.computed_by, r.submitted_by].includes(me)
            ? <span className="text-xs text-amber-700" data-testid="payroll-approve-hint">You prepared this run — a different person must approve it.</span>
            : <><Button size="sm" onClick={() => act("approve", {}, "Approved")} data-testid="btn-run-approve">Approve</Button>
            <Button size="sm" variant="outline" onClick={() => act("reject", { note: "Sent back for changes" }, "Sent back")} data-testid="btn-run-reject">Send back</Button></>)}
          {["approved", "finalizing"].includes(s) && can("payroll.approve") && <Button size="sm" onClick={() => act("finalize", undefined, "Finalized — payslips issued")} data-testid="btn-run-finalize">Finalize & issue payslips</Button>}
          {s === "draft" && can("payroll.prepare") && <Button size="sm" variant="ghost" onClick={() => act("cancel", undefined, "Cancelled")} data-testid="btn-run-cancel">Cancel run</Button>}
        </div>
        <div className="overflow-x-auto"><table className="w-full text-xs" data-testid="payroll-preview-table">
          <thead><tr className="text-left overline text-[9px]"><th className="p-2">Employee</th><th>Unpaid days</th><th>Gross</th><th>Deductions</th><th>Net</th><th>Review</th></tr></thead>
          <tbody>{r.items.map((it) => <ItemRow key={it.employee_id} it={it} r={r} can={can} onChange={load} />)}</tbody>
          {r.items.length > 0 && <tfoot><tr className="border-t font-bold"><td className="p-2">Total</td><td /><td className="font-mono">{fmt(r.items.reduce((a, i) => a + i.gross, 0), r.currency)}</td><td className="font-mono">{fmt(r.items.reduce((a, i) => a + i.total_deductions, 0), r.currency)}</td><td className="font-mono" data-testid="payroll-net-total">{fmt(r.items.reduce((a, i) => a + i.net, 0), r.currency)}</td><td /></tr></tfoot>}
        </table></div>
        {r.computed_at && r.items.length === 0 && <div className="text-xs">No employees have a salary structure covering this period.</div>}
      </Panel>
      {s === "finalized" && <Payslips id={id} />}
      {s === "finalized" && can("payroll.pay") && <Payments r={r} />}
    </div>
  );
}
