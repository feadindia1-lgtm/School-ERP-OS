import { useCallback, useEffect, useState } from "react";
import { api, formatApiError } from "@/lib/api";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Switch } from "@/components/ui/switch";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { ActionDialog, F, NoAccess, PageHead, Panel, Pill, StudentPicker, todayLocal, useFeeContext } from "./feeShared";
import { DataHealthTab } from "./FeeDataHealth";
import { MidSessionSettingsPanel, MidSessionTab, PolicyPick, POLICY_LABEL } from "./FeeMidSession";

const ROLES = ["school_owner", "principal", "school_admin"];

function Field({ label, children }) {
  return <div className="space-y-1"><Label className="overline text-[9px]">{label}</Label>{children}</div>;
}

function Pick({ value, onChange, items, testid, placeholder }) {
  return (
    <Select value={value || ""} onValueChange={onChange}>
      <SelectTrigger data-testid={testid}><SelectValue placeholder={placeholder} /></SelectTrigger>
      <SelectContent>{items.map(([v, l]) => <SelectItem key={v} value={v}>{l}</SelectItem>)}</SelectContent>
    </Select>
  );
}

function SettingsTab({ ctx, heads }) {
  const s = ctx.settings;
  const [f, setF] = useState(null);
  useEffect(() => {
    if (!s) return;
    setF({ currency: s.currency || "", threshold: ctx.fromMinor(s.approval_threshold), approver_roles: s.approver_roles, receipt_prefix: s.receipt_prefix, mid: { ...s.mid_session }, sibling: { ...s.sibling, flat: s.sibling.type === "flat" ? ctx.fromMinor(s.sibling.value) : "" } });
  }, [s]); // eslint-disable-line react-hooks/exhaustive-deps
  if (!f) return null;
  const sib = f.sibling; const setSib = (k, v) => setF({ ...f, sibling: { ...sib, [k]: v } });
  const save = async () => {
    try {
      await api.put(`${F}/settings`, {
        currency: f.currency || null, approval_threshold: f.threshold === "" ? null : ctx.toMinor(f.threshold), approver_roles: f.approver_roles,
        receipt_prefix: f.receipt_prefix, default_late_fee: s.default_late_fee,
        sibling: { ...sib, value: sib.type === "flat" ? ctx.toMinor(sib.flat) : Number(sib.value || 0), flat: undefined },
        mid_session: f.mid,
      });
      toast.success("Fee settings saved"); ctx.reload();
    } catch (e) { toast.error(formatApiError(e)); }
  };
  return (
    <div className="grid lg:grid-cols-2 gap-6">
      <Panel title="School settings" testid="fee-settings-panel">
        <Field label="Currency">
          <Select value={f.currency} onValueChange={(v) => setF({ ...f, currency: v })} disabled={s.currency_locked}>
            <SelectTrigger data-testid="fee-currency"><SelectValue placeholder="Choose currency" /></SelectTrigger>
            <SelectContent>{Object.keys(s.currencies).map((c) => <SelectItem key={c} value={c}>{c}</SelectItem>)}</SelectContent>
          </Select>
          {s.currency_locked && <div className="text-xs text-amber-800" data-testid="fee-currency-locked">Locked: demands have been issued in {s.currency}.</div>}
        </Field>
        <Field label="Approval needed above (leave empty = always)">
          <Input value={f.threshold} onChange={(e) => setF({ ...f, threshold: e.target.value })} placeholder="e.g. 500" data-testid="fee-threshold" />
        </Field>
        <Field label="Who can approve discounts and waivers">
          <div className="flex flex-wrap gap-2">
            {ROLES.map((r) => {
              const on = f.approver_roles.includes(r);
              return <button key={r} type="button" onClick={() => setF({ ...f, approver_roles: on ? f.approver_roles.filter((x) => x !== r) : [...f.approver_roles, r] })}
                className={`px-3 py-1 text-xs uppercase tracking-widest ${on ? "bg-[var(--klein)] text-white" : "bg-[var(--tinted-grey-100)]"}`} data-testid={`fee-approver-${r}`}>{r.replace("_", " ")}</button>;
            })}
          </div>
        </Field>
        <Field label="Receipt prefix"><Input value={f.receipt_prefix} onChange={(e) => setF({ ...f, receipt_prefix: e.target.value.toUpperCase() })} data-testid="fee-receipt-prefix" /></Field>
        <p className="text-xs text-[var(--tinted-grey-500)]">Refunds always need a second person: the requester can never approve their own refund.</p>
      </Panel>
      <MidSessionSettingsPanel value={f.mid} onChange={(mid) => setF({ ...f, mid })} heads={heads} onSave={save} />
      <Panel title="Sibling discount" testid="fee-sibling-panel" right={<Switch checked={sib.enabled} onCheckedChange={(v) => setSib("enabled", v)} data-testid="fee-sibling-enabled" />}>
        {!sib.enabled && <p className="text-xs text-[var(--tinted-grey-500)]">Off. No sibling discount is applied to any family.</p>}
        {sib.enabled && (
          <div className="grid sm:grid-cols-2 gap-3">
            <Field label="Family is identified by"><Pick value={sib.family_basis} onChange={(v) => setSib("family_basis", v)} testid="fee-sibling-basis" items={[["family_id", "Family record"], ["fee_guardian", "Same fee-paying guardian"]]} /></Field>
            <Field label="Order children"><Pick value={sib.order} onChange={(v) => setSib("order", v)} testid="fee-sibling-order" items={[["eldest_first", "Eldest first"], ["youngest_first", "Youngest first"]]} /></Field>
            <Field label="Discount from child no."><Input type="number" min={2} value={sib.eligible_from_rank} onChange={(e) => setSib("eligible_from_rank", Number(e.target.value))} data-testid="fee-sibling-rank" /></Field>
            <Field label="Type"><Pick value={sib.type} onChange={(v) => setSib("type", v)} testid="fee-sibling-type" items={[["percent", "Percent"], ["flat", "Flat amount per bill"]]} /></Field>
            <Field label={sib.type === "percent" ? "Percent" : "Amount"}>
              <Input value={sib.type === "percent" ? sib.value : sib.flat} onChange={(e) => setSib(sib.type === "percent" ? "value" : "flat", e.target.value)} data-testid="fee-sibling-value" />
            </Field>
            <label className="flex items-center gap-2 text-xs"><Switch checked={sib.require_active} onCheckedChange={(v) => setSib("require_active", v)} data-testid="fee-sibling-active" />Siblings must be active</label>
            <label className="flex items-center gap-2 text-xs"><Switch checked={sib.same_academic_year} onCheckedChange={(v) => setSib("same_academic_year", v)} data-testid="fee-sibling-same-year" />Enrolled in the same year</label>
            <label className="flex items-center gap-2 text-xs"><Switch checked={sib.stackable} onCheckedChange={(v) => setSib("stackable", v)} data-testid="fee-sibling-stackable" />Combine with other concessions</label>
            <div className="sm:col-span-2 space-y-1">
              <Label className="overline text-[9px]">Only these fee heads (none = all)</Label>
              <div className="flex flex-wrap gap-2">{heads.map((h) => {
                const on = sib.fee_head_ids.includes(h.id);
                return <button key={h.id} type="button" onClick={() => setSib("fee_head_ids", on ? sib.fee_head_ids.filter((x) => x !== h.id) : [...sib.fee_head_ids, h.id])}
                  className={`px-2 py-1 text-xs ${on ? "bg-[var(--klein)] text-white" : "bg-[var(--tinted-grey-100)]"}`} data-testid={`fee-sibling-head-${h.code}`}>{h.code}</button>;
              })}</div>
            </div>
          </div>
        )}
      </Panel>
      <div className="lg:col-span-2"><Button onClick={save} data-testid="btn-save-fee-settings">Save settings</Button></div>
    </div>
  );
}

const BLANK_HEAD = { name: "", code: "", category: "", description: "", frequency: "monthly", due_day: 10, service_type: "", late_on: false, late_type: "flat", late_value: "", grace: 0, cap: "", custom: "", mid_session_policy: "" };

function HeadsTab({ ctx, heads, reload }) {
  const [f, setF] = useState(BLANK_HEAD);
  const [editId, setEditId] = useState(null);
  const set = (k, v) => setF({ ...f, [k]: v });
  const save = async () => {
    const custom = f.frequency === "custom" ? f.custom.split("\n").filter(Boolean).map((l) => { const [key, due_date, amount] = l.split(",").map((x) => x.trim()); return { key, due_date, ...(amount ? { amount: ctx.toMinor(amount) } : {}) }; }) : [];
    const body = { name: f.name, code: f.code, category: f.category, description: f.description || null, frequency: f.frequency, due_day: Number(f.due_day), custom_schedule: custom, mid_session_policy: f.mid_session_policy || null,
      service_type: f.service_type || null,
      late_fee: f.late_on ? { enabled: true, type: f.late_type, value: f.late_type === "percent" ? Number(f.late_value) : ctx.toMinor(f.late_value), grace_days: Number(f.grace), cap: f.cap === "" ? null : ctx.toMinor(f.cap) } : null };
    try {
      if (editId) await api.put(`${F}/heads/${editId}`, body); else await api.post(`${F}/heads`, body);
      toast.success("Fee head saved"); setF(BLANK_HEAD); setEditId(null); reload();
    } catch (e) { toast.error(formatApiError(e)); }
  };
  const edit = (h) => {
    setEditId(h.id);
    setF({ ...BLANK_HEAD, ...h, service_type: h.service_type || "", description: h.description || "", late_on: !!h.late_fee?.enabled, late_type: h.late_fee?.type || "flat",
      late_value: h.late_fee ? (h.late_fee.type === "percent" ? h.late_fee.value : ctx.fromMinor(h.late_fee.value)) : "", grace: h.late_fee?.grace_days || 0,
      cap: h.late_fee?.cap != null ? ctx.fromMinor(h.late_fee.cap) : "", custom: (h.custom_schedule || []).map((c) => [c.key, c.due_date, c.amount != null ? ctx.fromMinor(c.amount) : ""].join(", ")).join("\n") });
  };
  const act = async (h, a) => {
    try { if (a === "delete") await api.delete(`${F}/heads/${h.id}`); else await api.post(`${F}/heads/${h.id}/${a}`); toast.success(`Fee head ${a}d`); reload(); }
    catch (e) { toast.error(formatApiError(e)); }
  };
  return (
    <div className="grid lg:grid-cols-3 gap-6">
      <Panel title={editId ? "Edit fee head" : "New fee head"} testid="fee-head-form">
        <div className="grid grid-cols-2 gap-2">
          <Field label="Name"><Input value={f.name} onChange={(e) => set("name", e.target.value)} data-testid="head-name" /></Field>
          <Field label="Code"><Input value={f.code} onChange={(e) => set("code", e.target.value.toUpperCase())} data-testid="head-code" /></Field>
          <Field label="Category"><Input value={f.category} placeholder="e.g. tuition, transport, exam" onChange={(e) => set("category", e.target.value)} data-testid="head-category" /></Field>
          <Field label="Billing"><Pick value={f.frequency} onChange={(v) => set("frequency", v)} testid="head-frequency" items={(ctx.settings?.frequencies || []).map((x) => [x, x.replace("_", " ")])} /></Field>
          <Field label="Due day of month"><Input type="number" min={1} max={28} value={f.due_day} onChange={(e) => set("due_day", e.target.value)} data-testid="head-due-day" /></Field>
          <Field label="Service"><Pick value={f.service_type || "none"} onChange={(v) => set("service_type", v === "none" ? "" : v)} testid="head-service" items={[["none", "None"], ["transport", "Transport"], ["hostel", "Hostel"], ["meals", "Meals"], ["other", "Other"]]} /></Field>
        </div>
        {f.frequency === "custom" && <Field label="Installments: key, due date, amount (one per line)"><textarea className="w-full border p-2 text-xs font-mono h-20" value={f.custom} onChange={(e) => set("custom", e.target.value)} placeholder={"T1, 2026-06-20, 300\nT2, 2026-12-20, 300"} data-testid="head-custom" /></Field>}
        {f.frequency !== "one_time" && <Field label="Mid-session joiners (overrides school default)"><PolicyPick value={f.mid_session_policy || ""} onChange={(v) => set("mid_session_policy", v)} testid="head-mid-session" /></Field>}
        <label className="flex items-center gap-2 text-xs"><Switch checked={f.late_on} onCheckedChange={(v) => set("late_on", v)} data-testid="head-late-enabled" />Late fee</label>
        {f.late_on && (
          <div className="grid grid-cols-2 gap-2">
            <Field label="Type"><Pick value={f.late_type} onChange={(v) => set("late_type", v)} testid="head-late-type" items={[["flat", "Flat"], ["percent", "Percent of due"], ["per_day", "Per day"]]} /></Field>
            <Field label={f.late_type === "percent" ? "Percent" : "Amount"}><Input value={f.late_value} onChange={(e) => set("late_value", e.target.value)} data-testid="head-late-value" /></Field>
            <Field label="Grace days"><Input type="number" value={f.grace} onChange={(e) => set("grace", e.target.value)} data-testid="head-late-grace" /></Field>
            <Field label="Cap (optional)"><Input value={f.cap} onChange={(e) => set("cap", e.target.value)} data-testid="head-late-cap" /></Field>
          </div>
        )}
        <div className="flex gap-2"><Button onClick={save} disabled={!f.name || !f.code || !f.category} data-testid="btn-save-head">Save</Button>{editId && <Button variant="ghost" onClick={() => { setEditId(null); setF(BLANK_HEAD); }}>Cancel</Button>}</div>
      </Panel>
      <Panel title="Fee heads" testid="fee-heads-list">
        <div className="lg:col-span-2 space-y-1">
          {heads.map((h) => (
            <div key={h.id} className="flex flex-wrap items-center justify-between gap-2 border-t border-[var(--tinted-grey-200)] py-2 text-sm" data-testid={`head-row-${h.code}`}>
              <div><span className="font-mono text-xs mr-2">{h.code}</span><b>{h.name}</b> <span className="text-xs text-[var(--tinted-grey-500)]">{h.category} · {h.frequency}{h.service_type ? ` · ${h.service_type}` : ""}{h.mid_session_policy ? ` · mid-session: ${POLICY_LABEL[h.mid_session_policy]}` : ""}</span>
                {!h.is_active && <span className="ml-2"><Pill status="inactive" /></span>}</div>
              <div className="flex gap-1">
                <Button size="sm" variant="ghost" onClick={() => edit(h)} data-testid={`btn-edit-head-${h.code}`}>Edit</Button>
                <Button size="sm" variant="ghost" onClick={() => act(h, h.is_active ? "deactivate" : "activate")} data-testid={`btn-toggle-head-${h.code}`}>{h.is_active ? "Deactivate" : "Activate"}</Button>
                <Button size="sm" variant="ghost" onClick={() => act(h, "delete")} data-testid={`btn-delete-head-${h.code}`}>Delete</Button>
              </div>
            </div>
          ))}
          {heads.length === 0 && <div className="text-xs text-[var(--tinted-grey-500)]">No fee heads yet.</div>}
        </div>
      </Panel>
    </div>
  );
}

function StructuresTab({ ctx, heads }) {
  const [rows, setRows] = useState([]);
  const [classes, setClasses] = useState([]);
  const [f, setF] = useState({ name: "", class_ids: [], items: [] });
  const [preview, setPreview] = useState(null);
  const load = useCallback(async () => {
    if (!ctx.yearId) return;
    try {
      const [s, c] = await Promise.all([api.get(`${F}/structures`, { params: { academic_year_id: ctx.yearId } }), api.get("/school/academic/classes", { params: { academic_year_id: ctx.yearId } })]);
      setRows(s.data); setClasses(c.data);
    } catch (e) { toast.error(formatApiError(e)); }
  }, [ctx.yearId]);
  useEffect(() => { load(); }, [load]);
  const toggle = (arr, v) => (arr.includes(v) ? arr.filter((x) => x !== v) : [...arr, v]);
  const save = async () => {
    try {
      await api.post(`${F}/structures`, { academic_year_id: ctx.yearId, name: f.name, class_ids: f.class_ids, items: f.items.map((i) => ({ fee_head_id: i.fee_head_id, amount: ctx.toMinor(i.amount), mid_session_policy: i.mid_session_policy || null })) });
      toast.success("Structure created"); setF({ name: "", class_ids: [], items: [] }); load();
    } catch (e) { toast.error(formatApiError(e)); }
  };
  const assign = async (s) => {
    try { const { data } = await api.post(`${F}/structures/${s.id}/assign`, { class_ids: s.class_ids.length ? s.class_ids : classes.map((c) => c.id) }); toast.success(`${data.created} assigned, ${data.already_assigned} already assigned, ${data.skipped.length} skipped`); load(); }
    catch (e) { toast.error(formatApiError(e)); }
  };
  const showPreview = async (s) => { try { setPreview((await api.get(`${F}/structures/${s.id}/preview`)).data); } catch (e) { toast.error(formatApiError(e)); } };
  return (
    <div className="grid lg:grid-cols-2 gap-6">
      <Panel title="New fee structure" testid="structure-form">
        <Field label="Name"><Input value={f.name} onChange={(e) => setF({ ...f, name: e.target.value })} data-testid="structure-name" /></Field>
        <Field label="Classes">
          <div className="flex flex-wrap gap-2">{classes.map((c) => <button key={c.id} type="button" onClick={() => setF({ ...f, class_ids: toggle(f.class_ids, c.id) })}
            className={`px-2 py-1 text-xs ${f.class_ids.includes(c.id) ? "bg-[var(--klein)] text-white" : "bg-[var(--tinted-grey-100)]"}`} data-testid={`structure-class-${c.id}`}>{c.name}</button>)}</div>
        </Field>
        <Field label="Fee heads and amount per bill">
          {heads.filter((h) => h.is_active && h.service_type !== "transport").map((h) => {
            const it = f.items.find((i) => i.fee_head_id === h.id);
            return (
              <div key={h.id} className="flex items-center gap-2 text-sm">
                <input type="checkbox" checked={!!it} onChange={() => setF({ ...f, items: it ? f.items.filter((i) => i !== it) : [...f.items, { fee_head_id: h.id, amount: "" }] })} data-testid={`structure-head-${h.code}`} />
                <span className="w-40">{h.name} <span className="text-xs text-[var(--tinted-grey-500)]">({h.frequency})</span></span>
                {it && <Input className="w-32 h-8" value={it.amount} onChange={(e) => setF({ ...f, items: f.items.map((i) => (i === it ? { ...i, amount: e.target.value } : i)) })} data-testid={`structure-amount-${h.code}`} />}
                {it && h.frequency !== "one_time" && <PolicyPick small value={it.mid_session_policy || ""} onChange={(v) => setF({ ...f, items: f.items.map((i) => (i === it ? { ...i, mid_session_policy: v } : i)) })} testid={`structure-mid-${h.code}`} />}
              </div>
            );
          })}
        </Field>
        <Button onClick={save} disabled={!f.name || !f.items.length} data-testid="btn-save-structure">Create structure</Button>
      </Panel>
      <Panel title="Structures" testid="structures-list">
        {rows.map((s) => (
          <div key={s.id} className="border-t border-[var(--tinted-grey-200)] py-2 text-sm flex flex-wrap items-center justify-between gap-2" data-testid={`structure-row-${s.id}`}>
            <div><b>{s.name}</b> <span className="text-xs text-[var(--tinted-grey-500)]">{s.items.length} heads · {s.assigned_students} students</span> <Pill status={s.status} /></div>
            <div className="flex gap-1">
              <Button size="sm" variant="ghost" onClick={() => showPreview(s)} data-testid={`btn-preview-structure-${s.id}`}>Schedule</Button>
              <Button size="sm" variant="outline" onClick={() => assign(s)} data-testid={`btn-assign-structure-${s.id}`}>Assign to its classes</Button>
            </div>
          </div>
        ))}
        {preview && (
          <div className="text-xs border border-[var(--tinted-grey-200)] p-3 space-y-1" data-testid="structure-preview">
            <div className="font-semibold">{preview.structure.name}: {ctx.fmt(preview.annual_total)} per student per year</div>
            {preview.items.map((i) => <div key={i.fee_head_id}>{i.fee_head}: {i.periods.length} bill(s), {ctx.fmt(i.annual_total)} — first due {i.periods[0]?.due_date}</div>)}
          </div>
        )}
      </Panel>
    </div>
  );
}

function TransportTab({ ctx, heads }) {
  const [routes, setRoutes] = useState([]);
  const [subs, setSubs] = useState([]);
  const [r, setR] = useState({ name: "", code: "", fee_head_id: "", stops: "" });
  const [sub, setSub] = useState({ student: null, route_id: "", stop_name: "", start_date: "" });
  const load = useCallback(async () => {
    if (!ctx.yearId) return;
    try {
      const [a, b] = await Promise.all([api.get(`${F}/transport/routes`), api.get(`${F}/transport/subscriptions`, { params: { academic_year_id: ctx.yearId } })]);
      setRoutes(a.data); setSubs(b.data);
    } catch (e) { toast.error(formatApiError(e)); }
  }, [ctx.yearId]);
  useEffect(() => { load(); }, [load]);
  const saveRoute = async () => {
    try {
      await api.post(`${F}/transport/routes`, { name: r.name, code: r.code, fee_head_id: r.fee_head_id,
        stops: r.stops.split("\n").filter(Boolean).map((l) => { const [name, amt] = l.split(",").map((x) => x.trim()); return { name, amount: ctx.toMinor(amt) }; }) });
      toast.success("Route saved"); setR({ name: "", code: "", fee_head_id: "", stops: "" }); load();
    } catch (e) { toast.error(formatApiError(e)); }
  };
  const saveSub = async () => {
    try {
      await api.post(`${F}/transport/subscriptions`, { student_id: sub.student.id, academic_year_id: ctx.yearId, route_id: sub.route_id, stop_name: sub.stop_name, start_date: sub.start_date });
      toast.success("Transport assigned"); setSub({ student: null, route_id: "", stop_name: "", start_date: "" }); load();
    } catch (e) { toast.error(formatApiError(e)); }
  };
  const [endAction, setEndAction] = useState(null);
  const end = (s) => setEndAction({
    title: `End transport for ${s.student_name || "student"}`, fields: [{ key: "end_date", label: "Last date of transport", type: "date", initial: todayLocal(), required: true }],
    onSubmit: async (v) => { await api.post(`${F}/transport/subscriptions/${s.id}/end`, { end_date: v.end_date }); toast.success("Transport ended"); load(); },
  });
  const route = routes.find((x) => x.id === sub.route_id);
  return (
    <div className="grid lg:grid-cols-2 gap-6">
      <Panel title="Routes and stop fares" testid="transport-routes">
        <div className="grid grid-cols-2 gap-2">
          <Field label="Route name"><Input value={r.name} onChange={(e) => setR({ ...r, name: e.target.value })} data-testid="route-name" /></Field>
          <Field label="Code"><Input value={r.code} onChange={(e) => setR({ ...r, code: e.target.value.toUpperCase() })} data-testid="route-code" /></Field>
        </div>
        <Field label="Transport fee head"><Pick value={r.fee_head_id} onChange={(v) => setR({ ...r, fee_head_id: v })} testid="route-head" placeholder="Fee head with Transport service"
          items={heads.filter((h) => h.service_type === "transport").map((h) => [h.id, h.name])} /></Field>
        <Field label="Stops: name, fare per bill (one per line)"><textarea className="w-full border p-2 text-xs font-mono h-20" value={r.stops} onChange={(e) => setR({ ...r, stops: e.target.value })} data-testid="route-stops" /></Field>
        <Button onClick={saveRoute} data-testid="btn-save-route">Save route</Button>
        {routes.map((x) => <div key={x.id} className="text-xs border-t pt-2" data-testid={`route-row-${x.code}`}><b>{x.name}</b> ({x.code}) — {x.stops.map((s) => `${s.name} ${ctx.fmt(s.amount)}`).join(" · ")}</div>)}
      </Panel>
      <Panel title="Students on transport" testid="transport-subs">
        <ActionDialog action={endAction} onClose={() => setEndAction(null)} />
        {!sub.student ? <StudentPicker onPick={(s) => setSub({ ...sub, student: s })} testid="transport-student-search" /> : (
          <div className="space-y-2">
            <div className="text-sm">Student: <b>{sub.student.first_name} {sub.student.last_name}</b> <Button size="sm" variant="ghost" onClick={() => setSub({ ...sub, student: null })}>Change</Button></div>
            <Pick value={sub.route_id} onChange={(v) => setSub({ ...sub, route_id: v, stop_name: "" })} testid="sub-route" placeholder="Route" items={routes.filter((x) => x.is_active).map((x) => [x.id, x.name])} />
            {route && <Pick value={sub.stop_name} onChange={(v) => setSub({ ...sub, stop_name: v })} testid="sub-stop" placeholder="Stop" items={route.stops.map((s) => [s.name, `${s.name} — ${ctx.fmt(s.amount)}`])} />}
            <Input type="date" value={sub.start_date} onChange={(e) => setSub({ ...sub, start_date: e.target.value })} data-testid="sub-start" />
            <Button onClick={saveSub} disabled={!sub.stop_name || !sub.start_date} data-testid="btn-save-sub">Assign transport</Button>
          </div>
        )}
        {subs.map((s) => (
          <div key={s.id} className="flex items-center justify-between text-xs border-t pt-2" data-testid={`sub-row-${s.id}`}>
            <span><b>{s.student_name || "Student"}</b> · {s.route_name} · {s.stop_name} · {ctx.fmt(s.amount)} · from {s.start_date}{s.end_date ? ` to ${s.end_date}` : ""} <Pill status={s.status} /></span>
            {s.status === "active" && <Button size="sm" variant="ghost" onClick={() => end(s)} data-testid={`btn-end-sub-${s.id}`}>End</Button>}
          </div>
        ))}
      </Panel>
    </div>
  );
}

export default function FeeSetupPage() {
  const ctx = useFeeContext();
  const [heads, setHeads] = useState([]);
  const loadHeads = useCallback(async () => { try { setHeads((await api.get(`${F}/heads`)).data); } catch (e) { toast.error(formatApiError(e)); } }, []);
  useEffect(() => { loadHeads(); }, [loadHeads]);
  if (ctx.denied) return <NoAccess />;
  return (
    <div className="space-y-6" data-testid="fee-setup-page">
      <PageHead title="Fee setup" sub="Fee heads, structures, transport and school rules. Issued demands are never edited by changes here." ctx={ctx} />
      {ctx.settings && !ctx.settings.currency && <div className="border-l-4 border-amber-500 bg-amber-50 p-3 text-sm" data-testid="fee-currency-missing">Choose your school's currency in Settings before issuing demands.</div>}
      <Tabs defaultValue="heads">
        <TabsList className="flex-wrap h-auto justify-start">
          <TabsTrigger value="settings" data-testid="tab-fee-settings">Settings</TabsTrigger>
          <TabsTrigger value="heads" data-testid="tab-fee-heads">Fee heads</TabsTrigger>
          <TabsTrigger value="structures" data-testid="tab-fee-structures">Structures</TabsTrigger>
          <TabsTrigger value="transport" data-testid="tab-fee-transport">Transport</TabsTrigger>
          <TabsTrigger value="health" data-testid="tab-fee-health">Data health</TabsTrigger>
          <TabsTrigger value="midsession" data-testid="tab-fee-midsession">Mid-session</TabsTrigger>
        </TabsList>
        <TabsContent value="settings"><SettingsTab ctx={ctx} heads={heads} /></TabsContent>
        <TabsContent value="heads"><HeadsTab ctx={ctx} heads={heads} reload={loadHeads} /></TabsContent>
        <TabsContent value="structures"><StructuresTab ctx={ctx} heads={heads} /></TabsContent>
        <TabsContent value="transport"><TransportTab ctx={ctx} heads={heads} /></TabsContent>
        <TabsContent value="health"><DataHealthTab ctx={ctx} /></TabsContent>
        <TabsContent value="midsession"><MidSessionTab ctx={ctx} heads={heads} /></TabsContent>
      </Tabs>
    </div>
  );
}
