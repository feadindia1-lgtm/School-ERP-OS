import { useCallback, useEffect, useState } from "react";
import { api } from "@/lib/api";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { useAuth } from "@/context/AuthContext";
import { Panel, Pill, newKey } from "../fees/feeShared";
import { PRL, RunDetail, fmt, run, toMinor } from "./PayrollRun";
import { PayrollSetup } from "./PayrollSetup";

function Runs({ can, me }) {
  const [runs, setRuns] = useState([]);
  const [sel, setSel] = useState(null);
  const [period, setPeriod] = useState(new Date().toISOString().slice(0, 7));
  const [sup, setSup] = useState({ employee_id: "", component_code: "BASIC", amount: "", reason: "" });
  const [emps, setEmps] = useState([]);
  const [key, setKey] = useState(newKey());
  const load = useCallback(async () => { const d = await run(() => api.get(`${PRL}/runs`)); if (d) setRuns(d); }, []);
  useEffect(() => { load(); run(() => api.get(`${PRL}/employees`)).then((d) => d && setEmps(d)); }, [load]);
  const create = async (kind) => {
    const body = { period_key: period, kind, idempotency_key: key };
    if (kind === "supplemental") Object.assign(body, { reason: sup.reason, lines: [{ employee_id: sup.employee_id, component_code: sup.component_code, amount: toMinor(sup.amount || 0) }] });
    const d = await run(() => api.post(`${PRL}/runs`, body), "Run ready");
    if (d) { setKey(newKey()); setSel(d.id); load(); }
  };
  return (
    <div className="space-y-4">
      {can("payroll.prepare") && (
        <Panel title="Start a payroll run" testid="payroll-new-run">
          <div className="flex flex-wrap items-end gap-2">
            <Input type="month" className="w-44" value={period} onChange={(e) => setPeriod(e.target.value)} data-testid="payroll-period-input" />
            <Button onClick={() => create("regular")} data-testid="btn-new-regular-run">Open period payroll</Button>
          </div>
          <details className="text-xs"><summary className="cursor-pointer" data-testid="payroll-supplemental-toggle">Correction after finalization (supplemental run)</summary>
            <div className="flex flex-wrap gap-2 mt-2">
              <select className="border h-9 px-2" value={sup.employee_id} onChange={(e) => setSup({ ...sup, employee_id: e.target.value })} data-testid="sup-employee"><option value="">Employee…</option>{emps.map((e) => <option key={e.id} value={e.id}>{e.first_name} {e.last_name} ({e.employee_code})</option>)}</select>
              <Input className="w-28" placeholder="Component code" value={sup.component_code} onChange={(e) => setSup({ ...sup, component_code: e.target.value.toUpperCase() })} data-testid="sup-component" />
              <Input className="w-28" placeholder="Amount" value={sup.amount} onChange={(e) => setSup({ ...sup, amount: e.target.value })} data-testid="sup-amount" />
              <Input className="w-64" placeholder="Reason" value={sup.reason} onChange={(e) => setSup({ ...sup, reason: e.target.value })} data-testid="sup-reason" />
              <Button size="sm" variant="outline" onClick={() => create("supplemental")} data-testid="btn-new-supplemental-run">Create supplemental run</Button>
            </div></details>
        </Panel>
      )}
      <Panel title="Runs" testid="payroll-runs-list">
        {runs.map((r) => (
          <button key={r.id} className={`w-full text-left flex flex-wrap justify-between gap-2 border-t py-2 text-sm ${sel === r.id ? "font-bold" : ""}`} onClick={() => setSel(r.id)} data-testid={`payroll-run-${r.id}`}>
            <span>{r.period_key} {r.kind === "supplemental" ? `· supplemental #${r.seq}` : ""} · {r.items_count} staff</span><Pill status={r.status} />
          </button>
        ))}
        {runs.length === 0 && <div className="text-xs text-[var(--tinted-grey-500)]">No payroll runs yet.</div>}
      </Panel>
      {sel && <RunDetail key={sel} id={sel} can={can} me={me} onChanged={load} />}
    </div>
  );
}

function Structures({ can }) {
  const [emps, setEmps] = useState([]);
  const [eid, setEid] = useState("");
  const [list, setList] = useState([]);
  const [groups, setGroups] = useState([]);
  const blankF = { effective_from: "", pay_group_id: "", basic: "", hra_pct: "", tds: "", statutory: "PF,PT", account_no: "", ifsc: "", reason: "" };
  const [f, setF] = useState(blankF);
  useEffect(() => { run(() => api.get(`${PRL}/employees`)).then((d) => d && setEmps(d)); run(() => api.get(`${PRL}/pay-groups`)).then((d) => d && setGroups(d)); }, []);
  const load = useCallback(async () => { setList([]); if (eid) { const d = await run(() => api.get(`${PRL}/structures`, { params: { employee_id: eid } })); if (d) setList(d); } }, [eid]);
  // eslint-disable-next-line react-hooks/exhaustive-deps
  useEffect(() => { setF(blankF); load(); }, [load]);
  const save = async () => {
    const lines = [{ code: "BASIC", amount: toMinor(f.basic) }];
    if (f.hra_pct) lines.push({ code: "HRA", pct: Number(f.hra_pct), of: "BASIC" });
    if (f.tds) lines.push({ code: "TDS", amount: toMinor(f.tds) });
    const body = { employee_id: eid, effective_from: f.effective_from, pay_group_id: f.pay_group_id, lines, statutory: f.statutory.split(",").map((s) => s.trim()).filter(Boolean),
      payment: { method: "bank", account_no: f.account_no || null, ifsc: f.ifsc || null }, reason: f.reason };
    if (await run(() => api.post(`${PRL}/structures`, body), "Salary structure saved")) { setF(blankF); load(); }
  };
  return (
    <Panel title="Salary structures (effective-dated)" testid="payroll-structures">
      <select className="border h-9 px-2" value={eid} onChange={(e) => setEid(e.target.value)} data-testid="structure-employee"><option value="">Choose employee…</option>{emps.map((e) => <option key={e.id} value={e.id}>{e.first_name} {e.last_name} ({e.employee_code})</option>)}</select>
      {list.map((s) => <div key={s.id} className="text-xs border-t py-1 font-mono" data-testid={`structure-${s.id}`}>{s.effective_from} → {s.effective_to || "open"} · {s.lines.map((l) => `${l.code} ${l.amount != null ? fmt(l.amount) : `${l.pct}% of ${l.of}`}`).join(", ")} · statutory {s.statutory.join(", ") || "none"} · bank {s.payment?.account_no || "—"} · {s.reason}</div>)}
      {eid && can("payroll.prepare") && (
        <div className="grid gap-2 md:grid-cols-4 text-xs">
          <Input type="date" value={f.effective_from} onChange={(e) => setF({ ...f, effective_from: e.target.value })} data-testid="structure-from" />
          <select className="border h-9 px-2" value={f.pay_group_id} onChange={(e) => setF({ ...f, pay_group_id: e.target.value })} data-testid="structure-group"><option value="">Pay group…</option>{groups.map((g) => <option key={g.id} value={g.id}>{g.name}</option>)}</select>
          {[["basic", "Basic (monthly)"], ["hra_pct", "HRA % of basic"], ["tds", "TDS (monthly)"], ["statutory", "Statutory codes e.g. PF,ESI,PT"], ["account_no", "Bank account no."], ["ifsc", "IFSC"], ["reason", "Reason for change"]].map(([k, p]) =>
            <Input key={k} placeholder={p} value={f[k]} onChange={(e) => setF({ ...f, [k]: e.target.value })} data-testid={`structure-${k}`} />)}
          <Button onClick={save} data-testid="btn-save-structure">Save structure</Button>
        </div>
      )}
    </Panel>
  );
}

function Reports() {
  const [period, setPeriod] = useState(new Date().toISOString().slice(0, 7));
  const [d, setD] = useState(null);
  const go = async () => setD(await run(() => api.get(`${PRL}/reports/summary`, { params: { period_key: period } })));
  return (
    <Panel title="Payroll summary" testid="payroll-reports" right={<span className="flex gap-2"><Input type="month" className="w-40" value={period} onChange={(e) => setPeriod(e.target.value)} data-testid="report-period" /><Button size="sm" onClick={go} data-testid="btn-report">Show</Button></span>}>
      {d && <div className="text-xs space-y-1" data-testid="report-result">
        <div>{d.totals.employees} staff · gross {fmt(d.totals.gross)} · deductions {fmt(d.totals.deductions)} · net {fmt(d.totals.net)} · employer contributions {fmt(d.totals.employer)} · paid {d.paid} · failed {d.failed}</div>
        {d.components.map((c) => <div key={`${c.kind}${c.code}`} className="font-mono">{c.kind} · {c.name}: {fmt(c.amount)}</div>)}
      </div>}
    </Panel>
  );
}

export default function PayrollPage() {
  const { user } = useAuth();
  const can = (p) => !!user?.permissions?.includes(p);
  if (!can("payroll.view")) return <div className="p-8 text-sm" data-testid="payroll-denied">You don't have access to payroll.</div>;
  return (
    <div className="p-6 md:p-10 space-y-6 max-w-6xl" data-testid="payroll-page">
      <div><div className="overline text-[10px]">Staff</div><h1 className="font-heading text-3xl font-black">Payroll</h1>
        <p className="text-xs text-[var(--tinted-grey-500)] max-w-2xl">Salaries are calculated from approved leave and recorded attendance. Exceptions are flagged for review and only deduct pay through your school's LWP and late rules or a reviewer's adjustment.</p></div>
      <Tabs defaultValue="runs">
        <TabsList><TabsTrigger value="runs" data-testid="tab-payroll-runs">Runs</TabsTrigger><TabsTrigger value="structures" data-testid="tab-payroll-structures">Salary</TabsTrigger>
          <TabsTrigger value="setup" data-testid="tab-payroll-setup">Setup</TabsTrigger><TabsTrigger value="reports" data-testid="tab-payroll-reports">Reports</TabsTrigger></TabsList>
        <TabsContent value="runs"><Runs can={can} me={user?.id} /></TabsContent>
        <TabsContent value="structures"><Structures can={can} /></TabsContent>
        <TabsContent value="setup"><PayrollSetup can={can} /></TabsContent>
        <TabsContent value="reports"><Reports /></TabsContent>
      </Tabs>
    </div>
  );
}
