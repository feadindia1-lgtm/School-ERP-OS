import { useCallback, useEffect, useState } from "react";
import { api } from "@/lib/api";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Switch } from "@/components/ui/switch";
import { Panel } from "../fees/feeShared";
import { PRL, run } from "./PayrollRun";

const Reviewed = ({ at, name }) => <span className={`text-[10px] ${at ? "text-emerald-700" : "text-amber-700"}`}>{at ? `reviewed by ${name || "staff"}` : "needs review before finalizing"}</span>;

function Settings({ can }) {
  const [s, setS] = useState(null);
  const load = useCallback(async () => setS(await run(() => api.get(`${PRL}/settings`))), []);
  useEffect(() => { load(); }, [load]);
  if (!s) return null;
  const save = async () => { const { reviewed_at, reviewed_by_name, ...body } = s; if (await run(() => api.put(`${PRL}/settings`, body), "Saved — review again before finalizing")) load(); };
  const num = (k) => <Input type="number" className="w-20 h-8" value={s[k]} onChange={(e) => setS({ ...s, [k]: Number(e.target.value) })} data-testid={`prl-set-${k}`} />;
  const lr = s.late_rule;
  return (
    <Panel title="Periods, cutoffs and rules" testid="payroll-settings" right={<Reviewed at={s.reviewed_at} name={s.reviewed_by_name} />}>
      <fieldset disabled={!can("payroll.configure")} className="grid md:grid-cols-2 gap-3 text-xs [&_label]:flex-wrap">
        <label className="flex items-center gap-2">Period starts on day {num("period_start_day")} of the month</label>
        <label className="flex items-center gap-2">Pay on day {num("pay_day")} <Switch checked={s.pay_in_next_month} onCheckedChange={(v) => setS({ ...s, pay_in_next_month: v })} data-testid="prl-set-next-month" /> of the following month</label>
        <label className="flex items-center gap-2">Attendance final {num("attendance_cutoff_days")} day(s) after period end</label>
        <label className="flex items-center gap-2"><Switch checked={s.auto_lwp_unexplained} onCheckedChange={(v) => setS({ ...s, auto_lwp_unexplained: v })} data-testid="prl-set-auto-lwp" /> Absence without approved leave becomes LWP automatically (off = flag for review)</label>
        <label className="flex items-center gap-2 md:col-span-2"><Switch checked={lr.enabled} onCheckedChange={(v) => setS({ ...s, late_rule: { ...lr, enabled: v } })} data-testid="prl-set-late-enabled" /> Late rule: after
          <Input type="number" className="w-16 h-8" value={lr.grace} onChange={(e) => setS({ ...s, late_rule: { ...lr, grace: Number(e.target.value) } })} data-testid="prl-set-late-grace" /> free lates, every
          <Input type="number" className="w-16 h-8" value={lr.per} onChange={(e) => setS({ ...s, late_rule: { ...lr, per: Number(e.target.value) } })} data-testid="prl-set-late-per" /> lates deduct
          <Input type="number" step="0.5" className="w-16 h-8" value={lr.deduct_days} onChange={(e) => setS({ ...s, late_rule: { ...lr, deduct_days: Number(e.target.value) } })} data-testid="prl-set-late-days" /> day(s)</label>
      </fieldset>
      {can("payroll.configure") && <div className="flex gap-2"><Button size="sm" onClick={save} data-testid="btn-prl-settings-save">Save</Button>
        <Button size="sm" variant="outline" onClick={async () => { if (await run(() => api.post(`${PRL}/settings/review`), "Marked reviewed")) load(); }} data-testid="btn-prl-settings-review">Mark reviewed</Button></div>}
    </Panel>
  );
}

function Groups({ can }) {
  const [gs, setGs] = useState([]);
  const [f, setF] = useState({ name: "", lwp_basis: "calendar", fixed_days: "" });
  const load = useCallback(async () => { const d = await run(() => api.get(`${PRL}/pay-groups`)); if (d) setGs(d); }, []);
  useEffect(() => { load(); }, [load]);
  const add = async () => { if (await run(() => api.post(`${PRL}/pay-groups`, { name: f.name, lwp_basis: f.lwp_basis, fixed_days: f.fixed_days ? Number(f.fixed_days) : null }), "Pay group added")) load(); };
  return (
    <Panel title="Pay groups (how a day's pay is counted)" testid="payroll-groups">
      {gs.map((g) => <div key={g.id} className="flex flex-wrap justify-between gap-2 border-t py-1 text-xs" data-testid={`group-${g.id}`}><span><b>{g.name}</b> · {g.lwp_basis === "fixed" ? `fixed ${g.fixed_days} days` : `${g.lwp_basis} days`} · works {g.working_days.join(", ")}{g.exclude_holidays ? " · holidays off" : ""}</span>
        <span className="flex gap-2 items-center"><Reviewed at={g.reviewed_at} name={g.reviewed_by_name} />{can("payroll.configure") && !g.reviewed_at && <Button size="sm" variant="ghost" onClick={async () => { if (await run(() => api.post(`${PRL}/pay-groups/${g.id}/review`), "Reviewed")) load(); }} data-testid={`btn-group-review-${g.id}`}>Mark reviewed</Button>}</span></div>)}
      {can("payroll.configure") && <div className="flex flex-wrap gap-2 text-xs"><Input className="w-48" placeholder="Group name" value={f.name} onChange={(e) => setF({ ...f, name: e.target.value })} data-testid="group-name" />
        <select className="border h-9 px-2" value={f.lwp_basis} onChange={(e) => setF({ ...f, lwp_basis: e.target.value })} data-testid="group-basis"><option value="calendar">Calendar days</option><option value="working">Working days (school calendar)</option><option value="fixed">Fixed days</option></select>
        {f.lwp_basis === "fixed" && <Input className="w-24" placeholder="Days" value={f.fixed_days} onChange={(e) => setF({ ...f, fixed_days: e.target.value })} data-testid="group-fixed-days" />}
        <Button size="sm" onClick={add} data-testid="btn-group-add">Add pay group</Button></div>}
    </Panel>
  );
}

function Components({ can }) {
  const [cs, setCs] = useState([]);
  const [edit, setEdit] = useState(null);
  const load = useCallback(async () => { const d = await run(() => api.get(`${PRL}/components`)); if (d) setCs(d); }, []);
  useEffect(() => { load(); }, [load]);
  const save = async () => {
    let rules;
    try { rules = JSON.parse(edit.rules_text || "[]"); } catch { return run(() => Promise.reject(new Error("Rules must be valid JSON"))); }
    const body = { code: edit.code, name: edit.name, kind: edit.kind, calc_type: edit.calc_type, prorate_lwp: edit.prorate_lwp, is_statutory: edit.is_statutory, active: edit.active ?? true, rules };
    if (await run(() => (edit.id ? api.put(`${PRL}/components/${edit.id}`, body) : api.post(`${PRL}/components`, body)), "Component saved")) { setEdit(null); load(); }
  };
  const blank = { code: "", name: "", kind: "earning", calc_type: "fixed", prorate_lwp: true, is_statutory: false, rules_text: "[]" };
  return (
    <Panel title="Earnings & deductions" testid="payroll-components" right={can("payroll.configure") && <Button size="sm" onClick={() => setEdit(blank)} data-testid="btn-component-new">New component</Button>}>
      <p className="text-xs text-[var(--tinted-grey-500)]">Statutory templates start without rates. Add effective-dated rules: percentages (employee/employer) of gross or listed components with an optional wage cap, eligibility by gross (min/max), or fixed slabs.</p>
      {cs.map((c) => <div key={c.id} className="flex flex-wrap justify-between gap-2 border-t py-1 text-xs" data-testid={`component-${c.code}`}>
        <span><b className="font-mono">{c.code}</b> {c.name} · {c.kind} · {c.calc_type}{c.prorate_lwp && c.kind === "earning" ? " · reduced by LWP" : ""}{!c.active ? " · inactive" : ""}{c.calc_type === "statutory" ? ` · ${c.rules.length} rule(s)` : ""}</span>
        <span className="flex gap-1 items-center"><Reviewed at={c.reviewed_at} name={c.reviewed_by_name} />
          {can("payroll.configure") && <><Button size="sm" variant="ghost" onClick={() => setEdit({ ...c, rules_text: JSON.stringify(c.rules, null, 1) })} data-testid={`btn-component-edit-${c.code}`}>Edit</Button>
            {!c.reviewed_at && <Button size="sm" variant="ghost" onClick={async () => { if (await run(() => api.post(`${PRL}/components/${c.id}/review`), "Reviewed")) load(); }} data-testid={`btn-component-review-${c.code}`}>Mark reviewed</Button>}
            <Button size="sm" variant="ghost" onClick={async () => { const d = await run(() => api.delete(`${PRL}/components/${c.id}`), "Removed"); if (d) load(); }} data-testid={`btn-component-delete-${c.code}`}>Delete</Button></>}</span></div>)}
      {edit && <div className="grid md:grid-cols-3 gap-2 text-xs border-t pt-2" data-testid="component-editor">
        <Input placeholder="CODE" value={edit.code} disabled={!!edit.id} onChange={(e) => setEdit({ ...edit, code: e.target.value.toUpperCase() })} data-testid="component-code" />
        <Input placeholder="Name" value={edit.name} onChange={(e) => setEdit({ ...edit, name: e.target.value })} data-testid="component-name" />
        <select className="border h-9 px-2" value={edit.kind} onChange={(e) => setEdit({ ...edit, kind: e.target.value })} data-testid="component-kind"><option value="earning">Earning</option><option value="deduction">Deduction</option></select>
        <select className="border h-9 px-2" value={edit.calc_type} onChange={(e) => setEdit({ ...edit, calc_type: e.target.value })} data-testid="component-calc"><option value="fixed">Amount per employee</option><option value="statutory">Rule-based (statutory)</option></select>
        <label className="flex items-center gap-2"><Switch checked={edit.prorate_lwp} onCheckedChange={(v) => setEdit({ ...edit, prorate_lwp: v })} data-testid="component-prorate" /> Reduce by LWP</label>
        <textarea className="border p-2 font-mono md:col-span-3 h-28" value={edit.rules_text} onChange={(e) => setEdit({ ...edit, rules_text: e.target.value })} data-testid="component-rules"
          placeholder='[{"effective_from":"2026-04-01","base":"components","base_components":["BASIC"],"base_cap":1500000,"employee_pct":12,"employer_pct":12}]' />
        <div className="flex gap-2"><Button size="sm" onClick={save} data-testid="btn-component-save">Save</Button><Button size="sm" variant="ghost" onClick={() => setEdit(null)} data-testid="btn-component-close">Close</Button></div>
      </div>}
    </Panel>
  );
}

export function PayrollSetup({ can }) {
  return <div className="space-y-4"><Settings can={can} /><Groups can={can} /><Components can={can} /></div>;
}
