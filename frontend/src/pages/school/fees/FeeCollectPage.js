import { useCallback, useEffect, useState } from "react";
import { api, formatApiError } from "@/lib/api";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { ActionDialog, F, NoAccess, PageHead, Panel, Pill, StudentPicker, downloadFile, newKey, todayLocal, useFeeContext } from "./feeShared";
import { OnlinePaymentsPanel } from "./OnlinePayments";

const KIND_OPTS = [["increase", "Increase (add charge)"], ["decrease", "Decrease"], ["waiver", "Waiver"]];

function Totals({ t, fmt, testid }) {
  const cells = [["Billed", t.gross], ["Discounts", t.discount], ["Late fees", t.late_fee], ["Adjustments", t.adjustment_total], ["Paid", t.paid], ["Outstanding", t.outstanding], ["Advance", t.advance]];
  return (
    <div className="grid grid-cols-2 sm:grid-cols-4 lg:grid-cols-7 gap-2" data-testid={testid}>
      {cells.map(([l, v]) => <div key={l} className="border border-[var(--tinted-grey-200)] p-2 min-w-0"><div className="overline text-[9px] truncate">{l}</div><div className="font-mono text-sm font-semibold" data-testid={`${testid}-${l.toLowerCase().replace(" ", "-")}`}>{fmt(v)}</div></div>)}
    </div>
  );
}

function PaymentForm({ ctx, acct, alloc, onDone }) {
  const today = todayLocal();
  const [f, setF] = useState({ amount: "", method: "cash", payment_date: today, reference_no: "", payer_name: "", auto: true });
  const [key, setKey] = useState(newKey);
  const [busy, setBusy] = useState(false);
  const manual = Object.entries(alloc).filter(([, v]) => ctx.toMinor(v) > 0);
  const save = async () => {
    if (busy) return;
    setBusy(true);
    try {
      const { data } = await api.post(`${F}/payments`, {
        student_id: acct.student.id, academic_year_id: ctx.yearId, amount: ctx.toMinor(f.amount), method: f.method, payment_date: f.payment_date,
        reference_no: f.reference_no || null, payer_name: f.payer_name || null, idempotency_key: key,
        allocations: f.auto ? [] : manual.map(([demand_id, v]) => ({ demand_id, amount: ctx.toMinor(v) })), auto_allocate: f.auto,
      });
      toast.success(`Receipt ${data.receipt_no} recorded${data.duplicate ? " (already saved)" : ""}`);
      setKey(newKey()); setF({ ...f, amount: "", reference_no: "" }); onDone();
    } catch (e) { toast.error(formatApiError(e)); } finally { setBusy(false); }
  };
  return (
    <Panel title="Record offline payment" testid="payment-form">
      <div className="grid sm:grid-cols-3 gap-2">
        <Input placeholder="Amount received" value={f.amount} onChange={(e) => setF({ ...f, amount: e.target.value })} data-testid="pay-amount" />
        <Select value={f.method} onValueChange={(v) => setF({ ...f, method: v })}><SelectTrigger data-testid="pay-method"><SelectValue /></SelectTrigger>
          <SelectContent>{(ctx.settings?.methods || []).map((m) => <SelectItem key={m} value={m}>{m.replace("_", " ")}</SelectItem>)}</SelectContent></Select>
        <Input type="date" max={today} value={f.payment_date} onChange={(e) => setF({ ...f, payment_date: e.target.value })} data-testid="pay-date" />
        <Input placeholder="Reference no. (cheque/UPI/bank)" value={f.reference_no} onChange={(e) => setF({ ...f, reference_no: e.target.value })} data-testid="pay-reference" />
        <Input placeholder="Paid by (name)" value={f.payer_name} onChange={(e) => setF({ ...f, payer_name: e.target.value })} data-testid="pay-payer" />
        <label className="flex items-center gap-2 text-xs"><input type="checkbox" checked={f.auto} onChange={(e) => setF({ ...f, auto: e.target.checked })} data-testid="pay-auto" />Settle oldest dues first</label>
      </div>
      {!f.auto && <div className="text-xs text-[var(--tinted-grey-500)]">Allocating {manual.length} demand(s) from the table above; anything left stays as advance.</div>}
      <Button onClick={save} disabled={!f.amount || busy} data-testid="btn-record-payment">{busy ? "Saving…" : "Record payment & issue receipt"}</Button>
    </Panel>
  );
}

function StudentAccount({ ctx, sid }) {
  const [acct, setAcct] = useState(null);
  const [alloc, setAlloc] = useState({});
  const [action, setAction] = useState(null);
  const load = useCallback(async () => {
    try { setAcct((await api.get(`${F}/students/${sid}/account`, { params: { academic_year_id: ctx.yearId } })).data); setAlloc({}); }
    catch (e) { toast.error(formatApiError(e)); }
  }, [sid, ctx.yearId]);
  useEffect(() => { load(); }, [load]);
  if (!acct) return null;
  const run = async (fn, ok) => { await fn(); toast.success(ok); load(); };
  const adjust = (d, key = newKey()) => setAction(({
    title: `Adjust ${d.fee_head_name} — ${d.period_label}`, note: `Outstanding ${ctx.fmt(d.outstanding)}. Decreases and waivers above the school limit wait for approval.`,
    fields: [{ key: "kind", label: "Type", type: "select", options: KIND_OPTS, required: true }, { key: "amount", label: "Amount", required: true }, { key: "reason", label: "Reason", required: true }],
    onSubmit: (v) => run(() => api.post(`${F}/adjustments`, { demand_id: d.id, kind: v.kind, amount: ctx.toMinor(v.amount), reason: v.reason, idempotency_key: key }), v.kind === "increase" ? "Charge added" : "Saved — applied now, or waiting for approval if above the school limit"),
  }));
  const refund = (p, key = newKey()) => setAction(({
    title: `Refund from ${p.receipt_no}`, note: p.channel === "online" ? "Online payments are refunded back through the gateway. A different person must approve; the ledger changes only after the gateway confirms the refund." : "A different person must approve the refund before it is recorded.",
    fields: [{ key: "amount", label: "Amount", required: true }, { key: "method", label: "Refund method", type: "select", required: true, initial: p.channel === "online" ? "gateway" : "", options: p.channel === "online" ? [["gateway", "Back to the original online payment"]] : (ctx.settings?.refund_methods || []).map((m) => [m, m.replace("_", " ")]) },
      { key: "refund_date", label: "Refund date", type: "date", initial: todayLocal(), required: true }, { key: "reference_no", label: "Reference no." }, { key: "reason", label: "Reason", required: true }],
    onSubmit: (v) => run(() => api.post(`${F}/refunds`, { payment_id: p.id, amount: ctx.toMinor(v.amount), method: v.method, reason: v.reason, refund_date: v.refund_date, reference_no: v.reference_no || null, idempotency_key: key }), "Refund requested"),
  }));
  const reverse = (p) => setAction({
    title: `Reverse ${p.receipt_no}?`, note: "Use for bounced cheques or wrong entries. The receipt stays on record, marked reversed, and its dues reopen.", submitLabel: "Reverse payment",
    fields: [{ key: "reason", label: "Reason", required: true }],
    onSubmit: (v) => run(() => api.post(`${F}/payments/${p.id}/reverse`, { reason: v.reason }), "Payment reversed"),
  });
  const concession = () => setAction({
    title: "Add concession / scholarship", note: "Above the school limit it waits for approval. Leave dates empty for the whole year.",
    fields: [{ key: "kind", label: "Kind", type: "select", required: true, options: [["scholarship", "Scholarship"], ["concession", "Concession"], ["staff_ward", "Staff ward"], ["other", "Other"]] },
      { key: "name", label: "Name", required: true }, { key: "type", label: "Type", type: "select", required: true, options: [["percent", "Percent"], ["flat", "Flat amount per bill"]] },
      { key: "value", label: "Percent or amount", required: true }, { key: "effective_from", label: "From", type: "date" }, { key: "effective_to", label: "To", type: "date" }, { key: "reason", label: "Reason", required: true }],
    onSubmit: (v) => run(() => api.post(`${F}/concessions`, { student_id: sid, academic_year_id: ctx.yearId, kind: v.kind, name: v.name, type: v.type,
      value: v.type === "flat" ? ctx.toMinor(v.value) : Number(v.value), effective_from: v.effective_from || null, effective_to: v.effective_to || null, reason: v.reason }), "Concession saved"),
  });
  const requests = [...acct.concessions.map((c) => ({ id: c.id, what: `${c.name} (${c.type === "percent" ? `${c.value}%` : ctx.fmt(c.value)})`, status: c.status, by: c.requested_by_name })),
    ...acct.adjustments.map((a) => ({ id: a.id, what: `${a.kind} ${ctx.fmt(a.amount)} on ${a.fee_head_name} ${a.period_label}`, status: a.status, by: a.requested_by_name, fail: a.failure })),
    ...acct.refunds.map((r) => ({ id: r.id, what: `refund ${ctx.fmt(r.amount)} from ${r.receipt_no}${r.gateway ? " via gateway" : ""}`, status: r.status, by: r.requested_by_name }))];
  return (
    <div className="space-y-6" data-testid="student-account">
      <ActionDialog action={action} onClose={() => setAction(null)} />
      <div className="flex flex-wrap items-center gap-3">
        <h2 className="font-heading text-2xl font-black" data-testid="account-student-name">{acct.student.name}</h2>
        <span className="font-mono text-xs" data-testid="account-student-class">{acct.student.admission_number} · {acct.enrollment?.class_label || `${acct.enrollment?.class_name || "not enrolled"} ${acct.enrollment?.section || ""}`}</span>
        <Button size="sm" variant="outline" onClick={concession} data-testid="btn-request-concession">Add concession</Button>
        <Button size="sm" variant="outline" onClick={() => downloadFile(`${F}/students/${sid}/bill.pdf`, { academic_year_id: ctx.yearId }, "fee-bill.pdf")} data-testid="btn-fee-bill">Fee bill (PDF)</Button>
        <Button size="sm" variant="ghost" onClick={() => downloadFile(`${F}/students/${sid}/bill.pdf`, { academic_year_id: ctx.yearId, open_only: true, up_to_date: todayLocal() }, "fee-bill-dues.pdf")} data-testid="btn-fee-bill-dues">Bill: unpaid due today</Button>
      </div>
      {acct.admission_fee_note && <div className="text-xs border-l-4 border-sky-500 bg-sky-50 p-2" data-testid="admission-fee-note">Admission fee on application: <b>{acct.admission_fee_note.fee_status || "not set"}</b>{acct.admission_fee_note.reference ? ` (ref ${acct.admission_fee_note.reference})` : ""}. {acct.admission_fee_note.note}.</div>}
      <Totals t={acct.totals} fmt={ctx.fmt} testid="account-totals" />
      <Panel title="Demands" testid="account-demands">
        <div className="overflow-x-auto"><table className="w-full text-xs">
          <thead><tr className="text-left overline text-[9px]"><th className="p-1">Fee</th><th>Period</th><th>Due</th><th className="text-right">Net</th><th className="text-right">Paid</th><th className="text-right">Outstanding</th><th>Status</th><th>Allocate</th><th /></tr></thead>
          <tbody>{acct.demands.map((d) => (
            <tr key={d.id} className="border-t" data-testid={`demand-row-${d.id}`}>
              <td className="p-1">{d.fee_head_name}{d.discount ? <div className="text-emerald-700">−{ctx.fmt(d.discount)} {d.discount_lines.map((l) => l.name).join(", ")}</div> : null}{d.late_fee ? <div className="text-red-700">+{ctx.fmt(d.late_fee)} late fee</div> : null}</td>
              <td>{d.period_label}</td><td className="font-mono">{d.due_date}</td>
              <td className="text-right font-mono">{ctx.fmt(d.net)}</td><td className="text-right font-mono">{ctx.fmt(d.paid)}</td><td className="text-right font-mono font-semibold">{ctx.fmt(d.outstanding)}</td>
              <td><Pill status={d.status} testid={`demand-status-${d.id}`} /></td>
              <td>{d.outstanding > 0 && <Input className="h-7 w-24" value={alloc[d.id] || ""} onChange={(e) => setAlloc({ ...alloc, [d.id]: e.target.value })} data-testid={`alloc-${d.id}`} />}</td>
              <td><Button size="sm" variant="ghost" onClick={() => adjust(d)} data-testid={`btn-adjust-${d.id}`}>Adjust</Button></td>
            </tr>))}</tbody>
        </table></div>
        {acct.demands.length === 0 && <div className="text-xs text-[var(--tinted-grey-500)]">No demands issued for this year.</div>}
      </Panel>
      <PaymentForm ctx={ctx} acct={acct} alloc={alloc} onDone={load} />
      <OnlinePaymentsPanel ctx={ctx} sid={sid} outstanding={acct.totals?.outstanding || 0} onDone={load} />
      <Panel title="Payments & receipts" testid="account-payments">
        {acct.payments.map((p) => (
          <div key={p.id} className="flex flex-wrap items-center justify-between gap-2 border-t py-2 text-xs" data-testid={`payment-row-${p.receipt_no}`}>
            <span><b className="font-mono">{p.receipt_no}</b> · {p.payment_date} · {p.method.replace("_", " ")}{p.reference_no ? ` (${p.reference_no})` : ""} · {ctx.fmt(p.amount)}
              {p.unallocated > 0 && p.status === "recorded" && <> · advance {ctx.fmt(p.unallocated)}</>}{p.refunded_total > 0 && <> · refunded {ctx.fmt(p.refunded_total)}</>}{p.kept_as_advance > 0 && <span className="text-amber-700" data-testid={`payment-recovered-${p.receipt_no}`}> · recovered: {ctx.fmt(p.kept_as_advance)} kept as advance</span>} · by {p.collected_by_name} <Pill status={p.status} /></span>
            <span className="flex gap-1">
              <Button size="sm" variant="ghost" onClick={() => downloadFile(`${F}/payments/${p.id}/receipt.pdf`, {}, `${p.receipt_no}.pdf`)} data-testid={`btn-receipt-${p.receipt_no}`}>Receipt</Button>
              {p.status === "recorded" && p.unallocated > 0 && <Button size="sm" variant="ghost" onClick={() => run(() => api.post(`${F}/payments/${p.id}/allocate`, { auto_allocate: true }), "Advance applied to dues").catch((e) => toast.error(formatApiError(e)))} data-testid={`btn-allocate-${p.receipt_no}`}>Use advance</Button>}
              {p.status === "recorded" && <Button size="sm" variant="ghost" onClick={() => refund(p)} data-testid={`btn-refund-${p.receipt_no}`}>Refund</Button>}
              {p.status === "recorded" && !p.refunded_total && p.channel !== "online" && <Button size="sm" variant="ghost" onClick={() => reverse(p)} data-testid={`btn-reverse-${p.receipt_no}`}>Reverse</Button>}
            </span>
          </div>
        ))}
      </Panel>
      <Panel title="Requests & approvals" testid="account-requests">
        {requests.map((r) => <div key={r.id} className="text-xs border-t py-1" data-testid={`request-row-${r.id}`}>{r.what} · by {r.by} <Pill status={r.status} />{r.fail ? <span className="text-red-700"> — could not be applied: the outstanding amount had already dropped below it</span> : null}</div>)}
        {requests.length === 0 && <div className="text-xs text-[var(--tinted-grey-500)]">No concessions, adjustments or refunds yet.</div>}
      </Panel>
      <Panel title="Ledger" testid="account-ledger">
        <div className="overflow-x-auto"><table className="w-full text-xs"><thead><tr className="text-left overline text-[9px]"><th className="p-1">Date</th><th>Entry</th><th>Details</th><th className="text-right">Debit</th><th className="text-right">Credit</th><th className="text-right">Balance</th></tr></thead>
          <tbody>{acct.ledger.map((e) => <tr key={e.id} className="border-t"><td className="p-1 font-mono">{e.entry_date}</td><td>{e.entry_type.replace("_", " ")}</td><td>{e.description}</td>
            <td className="text-right font-mono">{e.debit ? ctx.fmt(e.debit) : ""}</td><td className="text-right font-mono">{e.credit ? ctx.fmt(e.credit) : ""}</td><td className="text-right font-mono">{ctx.fmt(e.balance)}</td></tr>)}</tbody></table></div>
        <div className="text-xs text-[var(--tinted-grey-500)]">Negative balance = money held as advance. Pending concessions, waivers and refunds appear here only after approval.</div>
      </Panel>
    </div>
  );
}

function BatchStatus({ ctx, batches, onRetry }) {
  if (!batches.length) return null;
  return (
    <Panel title="Family collections needing attention" testid="family-batches">
      {batches.map((b) => (
        <div key={b.id} className="border-t py-2 text-xs space-y-1" data-testid={`batch-row-${b.id}`}>
          <div className="flex flex-wrap items-center gap-2"><b>{b.payment_date}</b> · {b.method} · <Pill status={b.status} testid={`batch-status-${b.id}`} />
            <Button size="sm" variant="outline" onClick={() => onRetry(b.id, false)} data-testid={`btn-batch-retry-${b.id}`}>Retry</Button>
            <Button size="sm" variant="ghost" onClick={() => onRetry(b.id, true)} data-testid={`btn-batch-retry-advance-${b.id}`}>Retry, keep as advance</Button></div>
          {b.shares.map((s) => <div key={s.student_id} data-testid={`batch-share-${b.id}-${s.student_id}`}>{s.student_name}: {ctx.fmt(s.amount)} — <b>{s.status}</b>{s.receipt_no ? ` (${s.receipt_no})` : ""}{s.error ? <span className="text-red-700"> — {s.error}</span> : null}</div>)}
        </div>
      ))}
      <p className="text-xs text-[var(--tinted-grey-500)]">Completed children keep their receipts. Retrying only records the children still pending or failed, never twice.</p>
    </Panel>
  );
}

function FamilyAccount({ ctx }) {
  const [families, setFamilies] = useState([]);
  const [fid, setFid] = useState("");
  const [acct, setAcct] = useState(null);
  const [shares, setShares] = useState({});
  const [pay, setPay] = useState({ method: "cash", reference_no: "", payer_name: "" });
  const [key, setKey] = useState(newKey);
  const [batches, setBatches] = useState([]);
  const [busy, setBusy] = useState(false);
  useEffect(() => { api.get("/school/families").then(({ data }) => setFamilies(data)).catch(() => setFamilies([])); }, []);
  const load = useCallback(async () => {
    if (!fid || !ctx.yearId) return;
    try {
      setAcct((await api.get(`${F}/families/${fid}/account`, { params: { academic_year_id: ctx.yearId } })).data); setShares({});
      setBatches((await api.get(`${F}/payment-batches`, { params: { academic_year_id: ctx.yearId, family_id: fid, status: "incomplete" } })).data);
    } catch (e) { toast.error(formatApiError(e)); }
  }, [fid, ctx.yearId]);
  useEffect(() => { load(); }, [load]);
  const report = (data) => {
    const ok = `${data.payments.length} receipt(s): ${data.payments.map((p) => p.receipt_no).join(", ")}`;
    if (data.status === "completed") toast.success(ok);
    else toast.warning(`Collection ${data.status}. ${ok}. Not recorded: ${data.failed.map((f) => `${f.student_name} (${f.error})`).join("; ")}`);
  };
  const retry = async (bid, asAdvance) => {
    try { report((await api.post(`${F}/payment-batches/${bid}/retry`, { as_advance: asAdvance })).data); load(); } catch (e) { toast.error(formatApiError(e)); }
  };
  const collect = async () => {
    if (busy) return;
    setBusy(true);
    try {
      const list = Object.entries(shares).filter(([, v]) => ctx.toMinor(v) > 0).map(([student_id, v]) => ({ student_id, amount: ctx.toMinor(v) }));
      const { data } = await api.post(`${F}/families/${fid}/payments`, { academic_year_id: ctx.yearId, payment_date: todayLocal(), idempotency_key: key, ...pay, reference_no: pay.reference_no || null, shares: list });
      report(data); setKey(newKey()); load();
    } catch (e) { toast.error(formatApiError(e)); } finally { setBusy(false); }
  };
  return (
    <div className="space-y-4" data-testid="family-account">
      <Select value={fid} onValueChange={setFid}><SelectTrigger className="w-72" data-testid="family-select"><SelectValue placeholder="Choose family" /></SelectTrigger>
        <SelectContent>{families.map((f) => <SelectItem key={f.id} value={f.id}>{f.family_name}</SelectItem>)}</SelectContent></Select>
      <BatchStatus ctx={ctx} batches={batches} onRetry={retry} />
      {acct && (
        <Panel title={`${acct.family.family_name}: ${ctx.fmt(acct.totals.outstanding)} outstanding`} testid="family-summary">
          {acct.students.map((s) => (
            <div key={s.student_id} className="flex flex-wrap items-center justify-between gap-2 border-t py-2 text-sm" data-testid={`family-student-${s.student_id}`}>
              <span><b>{s.name}</b> <span className="text-xs font-mono">{s.admission_number} · {s.class_name || "-"}</span> · outstanding <b>{ctx.fmt(s.totals.outstanding)}</b> · advance {ctx.fmt(s.totals.advance)} · {s.open_demands.length} open bill(s)</span>
              <Input className="w-32 h-8" placeholder="Pay now" value={shares[s.student_id] || ""} onChange={(e) => setShares({ ...shares, [s.student_id]: e.target.value })} data-testid={`family-share-${s.student_id}`} />
            </div>
          ))}
          <div className="grid sm:grid-cols-3 gap-2">
            <Select value={pay.method} onValueChange={(v) => setPay({ ...pay, method: v })}><SelectTrigger data-testid="family-pay-method"><SelectValue /></SelectTrigger>
              <SelectContent>{(ctx.settings?.methods || []).map((m) => <SelectItem key={m} value={m}>{m.replace("_", " ")}</SelectItem>)}</SelectContent></Select>
            <Input placeholder="Reference no." value={pay.reference_no} onChange={(e) => setPay({ ...pay, reference_no: e.target.value })} data-testid="family-pay-reference" />
            <Input placeholder="Paid by" value={pay.payer_name} onChange={(e) => setPay({ ...pay, payer_name: e.target.value })} data-testid="family-pay-payer" />
          </div>
          <Button onClick={collect} disabled={busy || !Object.values(shares).some((v) => ctx.toMinor(v) > 0)} data-testid="btn-family-collect">{busy ? "Saving…" : "Collect (one receipt per child)"}</Button>
          <p className="text-xs text-[var(--tinted-grey-500)]">{acct.note}</p>
        </Panel>
      )}
    </div>
  );
}

export default function FeeCollectPage() {
  const ctx = useFeeContext();
  const [student, setStudent] = useState(null);
  if (ctx.denied) return <NoAccess />;
  return (
    <div className="space-y-6" data-testid="fee-collect-page">
      <PageHead title="Collect & accounts" sub="Offline payments, receipts, student ledgers and the family view. Corrections use adjustments, reversals or refunds — nothing is deleted." ctx={ctx} />
      <Tabs defaultValue="student">
        <TabsList><TabsTrigger value="student" data-testid="tab-student-account">Student</TabsTrigger><TabsTrigger value="family" data-testid="tab-family-account">Family</TabsTrigger></TabsList>
        <TabsContent value="student" className="space-y-4">
          <div className="max-w-md"><StudentPicker onPick={setStudent} /></div>
          {student && ctx.yearId && <StudentAccount key={student.id} ctx={ctx} sid={student.id} />}
        </TabsContent>
        <TabsContent value="family"><FamilyAccount ctx={ctx} /></TabsContent>
      </Tabs>
    </div>
  );
}
