import { useCallback, useEffect, useState } from "react";
import { api, formatApiError } from "@/lib/api";
import { useAuth } from "@/context/AuthContext";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Switch } from "@/components/ui/switch";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { ActionDialog, F, Panel, Pill, StudentPicker } from "./feeShared";

export const POLICY_LABEL = { full_year: "Full academic-year charge", next_period: "Start from next billing period", prorate: "Prorate from joining date" };
const POLICY_HELP = {
  full_year: "Every scheduled period is billed in full, including periods before the joining date.",
  next_period: "Periods that started before the joining date are skipped; billing starts with the fee head's next scheduled period (its own schedule, not the next calendar month).",
  prorate: "Periods that ended before the joining date are skipped, later periods are billed in full, and the period in progress is reduced by the basis below.",
};

function Pick({ value, onChange, items, testid, small }) {
  return (
    <Select value={value} onValueChange={onChange}>
      <SelectTrigger className={small ? "w-52 h-8 text-xs" : ""} data-testid={testid}><SelectValue /></SelectTrigger>
      <SelectContent>{items.map(([v, l]) => <SelectItem key={v} value={v}>{l}</SelectItem>)}</SelectContent>
    </Select>
  );
}

export function PolicyPick({ value, onChange, testid, small }) {
  return <Pick small={small} value={value || "default"} onChange={(v) => onChange(v === "default" ? "" : v)} testid={testid}
    items={[["default", "Use school default"], ...Object.entries(POLICY_LABEL)]} />;
}

export function MidSessionSettingsPanel({ value, onChange, heads, onSave }) {
  const v = value; const set = (k, x) => onChange({ ...v, [k]: x });
  const overrides = heads.filter((h) => h.mid_session_policy);
  return (
    <Panel title="Mid-session admissions" testid="fee-midsession-panel">
      <div className="space-y-1"><div className="overline text-[9px]">School default</div>
        <Pick value={v.default_policy} onChange={(x) => set("default_policy", x)} testid="mid-default-policy" items={Object.entries(POLICY_LABEL)} /></div>
      <p className="text-xs text-[var(--tinted-grey-500)]" data-testid="mid-policy-help">{POLICY_HELP[v.default_policy]}</p>
      <div className="grid sm:grid-cols-2 gap-3">
        <div className="space-y-1"><div className="overline text-[9px]">Proration basis</div>
          <Pick value={v.proration_basis} onChange={(x) => set("proration_basis", x)} testid="mid-basis" items={[["calendar_months", "Calendar months remaining"], ["installments", "Remaining scheduled installments"]]} /></div>
        <div className="space-y-1"><div className="overline text-[9px]">Joining month</div>
          <Pick value={v.joining_month} onChange={(x) => set("joining_month", x)} testid="mid-joining-month" items={[["full", "Charge the full month"], ["days", "Prorate by days"], ["skip", "Skip the month"]]} /></div>
        <div className="space-y-1"><div className="overline text-[9px]">One-time fees (e.g. admission)</div>
          <Pick value={v.one_time} onChange={(x) => set("one_time", x)} testid="mid-one-time" items={[["charge", "Charge once in full"], ["skip", "Do not bill mid-session joiners"]]} /></div>
        <div className="space-y-1"><div className="overline text-[9px]">Student exceptions</div>
          <div className="flex items-center gap-2 text-xs"><Switch checked={v.exceptions_enabled} onCheckedChange={(x) => set("exceptions_enabled", x)} data-testid="mid-exceptions-enabled" />Allow</div>
          {v.exceptions_enabled && <Pick value={v.exception_approval} onChange={(x) => set("exception_approval", x)} testid="mid-exception-approval" items={[["approver", "Request + different approver"], ["direct", "Fee staff set directly"]]} />}</div>
      </div>
      <div className="text-xs space-y-1 border-t pt-2" data-testid="mid-precedence">
        <div><b>Which rule wins:</b> approved student exception (if allowed) &gt; fee-structure item override &gt; fee-head override &gt; school default.</div>
        <div>Calendar months: amount × (months of the period left from the joining date) ÷ (months in the period); the joining month counts as chosen above. Custom schedules always use remaining installments. Rounded half-up to the smallest currency unit.</div>
        <div>Applies only to enrollments with a staff-entered joining date after the year start. Issued demands never change; correct them with an adjustment or waiver.</div>
        {overrides.length > 0 && <div data-testid="mid-head-overrides">Fee-head overrides: {overrides.map((h) => `${h.code} → ${POLICY_LABEL[h.mid_session_policy]}`).join("; ")}</div>}
      </div>
      <Button onClick={onSave} data-testid="btn-save-mid-session">Save settings</Button>
    </Panel>
  );
}

function JoiningDates({ ctx, data, reload }) {
  const [action, setAction] = useState(null);
  const edit = (r) => setAction({
    title: `Joining date — ${r.student_name}`, note: `Within ${data.year_start} to ${data.year_end}. A date after the year start makes this a mid-session admission for demands issued from now on.`,
    fields: [{ key: "joining_date", label: "Effective joining date", type: "date", initial: r.fee_joining_date || "" }, { key: "reason", label: "Reason", required: true, min: 5 }],
    onSubmit: async (v) => {
      await api.put(`${F}/enrollments/${r.enrollment_id}/joining-date`, { academic_year_id: ctx.yearId, joining_date: v.joining_date || null, reason: v.reason });
      toast.success("Joining date saved"); reload();
    },
  });
  const pick = async (s) => {
    const found = data.rows.find((r) => r.student_id === s.id);
    if (found) return edit(found);
    const { data: acct } = await api.get(`${F}/students/${s.id}/account`, { params: { academic_year_id: ctx.yearId } });
    if (!acct.enrollment) return toast.error("This student has no enrollment in the selected year");
    edit({ student_name: `${s.first_name || ""} ${s.last_name || ""}`.trim(), enrollment_id: acct.enrollment.id, fee_joining_date: acct.enrollment.fee_joining_date });
  };
  return (
    <Panel title="Joining dates" testid="mid-joining-panel">
      <div className="max-w-md"><StudentPicker onPick={pick} testid="mid-student-search" /></div>
      {data.rows.map((r) => (
        <div key={r.enrollment_id} className="flex flex-wrap items-center justify-between gap-2 border-t py-2 text-xs" data-testid={`mid-row-${r.student_id}`}>
          <div><b>{r.student_name}</b> <span className="font-mono">{r.admission_number}</span> · {r.class_name} {r.section} · <Pill status={r.status} testid={`mid-status-${r.student_id}`} />
            <div className="text-[var(--tinted-grey-500)]">Joining date: {r.fee_joining_date || "not set"}{r.recorded_start ? ` · record starts ${r.recorded_start}` : ""}{r.set_by_name ? ` · set by ${r.set_by_name}` : ""}</div></div>
          <Button size="sm" variant="outline" onClick={() => edit(r)} data-testid={`btn-joining-${r.student_id}`}>{r.fee_joining_date ? "Change" : "Set joining date"}</Button>
        </div>
      ))}
      {data.rows.length === 0 && <div className="text-xs text-[var(--tinted-grey-500)]" data-testid="mid-joining-empty">No mid-session admissions or records to review.</div>}
      <ActionDialog action={action} onClose={() => setAction(null)} />
    </Panel>
  );
}

function Exceptions({ ctx, heads, cfg }) {
  const { user: me } = useAuth();
  const [rows, setRows] = useState([]);
  const [action, setAction] = useState(null);
  const load = useCallback(async () => {
    if (!ctx.yearId) return;
    try { setRows((await api.get(`${F}/mid-session/exceptions`, { params: { academic_year_id: ctx.yearId } })).data); } catch (e) { toast.error(formatApiError(e)); }
  }, [ctx.yearId]);
  useEffect(() => { load(); }, [load]);
  const add = (s) => setAction({
    title: `Exception — ${s.first_name || ""} ${s.last_name || ""}`, note: cfg.exception_approval === "direct" ? "Takes effect immediately; recorded with your name and reason." : "Needs approval by a different person with an approver role.",
    fields: [{ key: "policy", label: "Policy for this student", type: "select", required: true, options: Object.entries(POLICY_LABEL) },
      { key: "fee_head_id", label: "Fee head (empty = all heads)", type: "select", options: [["all", "All fee heads"], ...heads.filter((h) => h.frequency !== "one_time").map((h) => [h.id, h.name])] },
      { key: "reason", label: "Reason", required: true, min: 5 }],
    onSubmit: async (v) => {
      const { data } = await api.post(`${F}/mid-session/exceptions`, { student_id: s.id, academic_year_id: ctx.yearId, policy: v.policy, fee_head_id: v.fee_head_id && v.fee_head_id !== "all" ? v.fee_head_id : null, reason: v.reason });
      toast.success(data.status === "approved" ? "Exception set" : "Exception sent for approval"); load();
    },
  });
  const decide = async (x, a) => {
    try { await api.post(`${F}/mid-session/exceptions/${x.id}/${a}`, {}); toast.success(`Exception ${a === "approve" ? "approved" : a === "reject" ? "rejected" : "revoked"}`); load(); } catch (e) { toast.error(formatApiError(e)); }
  };
  if (!cfg.exceptions_enabled) return <Panel title="Student exceptions" testid="mid-exceptions-panel"><p className="text-xs text-[var(--tinted-grey-500)]" data-testid="mid-exceptions-off">Off. Turn on “Student exceptions” in Settings to allow them.</p></Panel>;
  return (
    <Panel title="Student exceptions" testid="mid-exceptions-panel">
      <div className="max-w-md"><StudentPicker onPick={add} testid="mid-exception-search" /></div>
      {rows.map((x) => (
        <div key={x.id} className="flex flex-wrap items-center justify-between gap-2 border-t py-2 text-xs" data-testid={`mid-exc-${x.id}`}>
          <div><b>{x.student_name}</b> · {x.fee_head_name || "All heads"} · {POLICY_LABEL[x.policy]} · <Pill status={x.status} testid={`mid-exc-status-${x.id}`} />
            <div className="text-[var(--tinted-grey-500)]">{x.reason} · requested by {x.requested_by_name}{x.approved_by_name ? ` · approved by ${x.approved_by_name}` : ""}</div></div>
          <div className="flex gap-1">
            {x.status === "pending" && x.requested_by !== me?.id && <><Button size="sm" variant="outline" onClick={() => decide(x, "approve")} data-testid={`btn-exc-approve-${x.id}`}>Approve</Button>
              <Button size="sm" variant="ghost" onClick={() => decide(x, "reject")} data-testid={`btn-exc-reject-${x.id}`}>Reject</Button></>}
            {["pending", "approved"].includes(x.status) && <Button size="sm" variant="ghost" onClick={() => decide(x, "revoke")} data-testid={`btn-exc-revoke-${x.id}`}>Revoke</Button>}
          </div>
        </div>
      ))}
      <ActionDialog action={action} onClose={() => setAction(null)} />
    </Panel>
  );
}

export function MidSessionTab({ ctx, heads }) {
  const [data, setData] = useState(null);
  const load = useCallback(async () => {
    if (!ctx.yearId) return;
    try { setData((await api.get(`${F}/mid-session/students`, { params: { academic_year_id: ctx.yearId } })).data); } catch (e) { toast.error(formatApiError(e)); }
  }, [ctx.yearId]);
  useEffect(() => { load(); }, [load]);
  if (!data) return null;
  return (
    <div className="space-y-6" data-testid="fee-midsession-tab">
      <div className="text-xs" data-testid="mid-current-default">School default: <b>{POLICY_LABEL[data.settings.default_policy]}</b> · basis {data.settings.proration_basis.replace("_", " ")} · joining month {data.settings.joining_month} · one-time fees {data.settings.one_time}</div>
      <JoiningDates ctx={ctx} data={data} reload={load} />
      <Exceptions ctx={ctx} heads={heads} cfg={data.settings} />
    </div>
  );
}

export function MidSessionPreview({ ctx, result }) {
  if (!result?.dry_run) return null;
  const ms = result.mid_session || [];
  return (
    <div className="space-y-2" data-testid="mid-preview">
      {result.review?.length > 0 && <div className="text-amber-800" data-testid="mid-preview-review">{result.review.length} student(s) have an enrollment that starts after the year began but no joining date — billed on the normal schedule: {result.review.map((r) => r.student_name).join(", ")}. Set a joining date in Fee setup → Mid-session if they joined late.</div>}
      {result.issued_differs?.length > 0 && <div className="text-amber-800" data-testid="mid-preview-differs">{result.issued_differs.length} already-issued demand(s) differ from today's calculation and will NOT be changed. Use an adjustment or waiver to correct them.</div>}
      {ms.length > 0 && (
        <div className="overflow-x-auto"><table className="w-full text-[11px]" data-testid="mid-preview-table">
          <thead><tr className="text-left"><th>Student</th><th>Fee head · period</th><th>Joined</th><th>Policy (source)</th><th className="text-right">Original</th><th className="text-right">Change</th><th className="text-right">Final</th><th>Calculation</th></tr></thead>
          <tbody>{ms.slice(0, 200).map((r, i) => (
            <tr key={i} className="border-t align-top" data-testid={`mid-preview-row-${i}`}>
              <td>{r.student_name}<div className="font-mono">{r.admission_number}</div></td>
              <td>{r.fee_head_name} · {r.period_label}<div className="text-[var(--tinted-grey-500)]">{r.period_start} → {r.period_end}, due {r.due_date}</div></td>
              <td>{r.effective_date}</td>
              <td>{r.policy_label}<div className="text-[var(--tinted-grey-500)]">{r.source_label}</div></td>
              <td className="text-right font-mono">{ctx.fmt(r.original)}</td>
              <td className="text-right font-mono">{r.reduction ? `−${ctx.fmt(r.reduction)}` : "—"}</td>
              <td className="text-right font-mono"><b>{r.status === "excluded" ? "excluded" : ctx.fmt(r.amount)}</b>{r.status === "issued" && <div data-testid={`mid-preview-issued-${i}`}>issued as {ctx.fmt(r.issued_amount)}{r.issued_amount !== r.amount ? " (unchanged)" : ""}</div>}</td>
              <td>{r.rule}<div className="font-mono">{r.formula}</div></td>
            </tr>
          ))}</tbody>
        </table></div>
      )}
    </div>
  );
}
