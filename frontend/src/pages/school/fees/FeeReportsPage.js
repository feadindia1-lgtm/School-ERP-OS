import { useCallback, useEffect, useState } from "react";
import { api, formatApiError } from "@/lib/api";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { F, NoAccess, PageHead, Panel, Pill, downloadFile, useFeeContext } from "./feeShared";

const ALL = "__all";

function Pick({ value, onChange, items, placeholder, testid }) {
  return (
    <Select value={value || ALL} onValueChange={(v) => onChange(v === ALL ? "" : v)}>
      <SelectTrigger className="w-44" data-testid={testid}><SelectValue placeholder={placeholder} /></SelectTrigger>
      <SelectContent><SelectItem value={ALL}>{placeholder}</SelectItem>{items.map(([v, l]) => <SelectItem key={v} value={v}>{l}</SelectItem>)}</SelectContent>
    </Select>
  );
}

function useLookups(yearId) {
  const [lk, setLk] = useState({ classes: [], sections: [], heads: [], families: [] });
  useEffect(() => {
    if (!yearId) return;
    Promise.all([api.get("/school/academic/classes", { params: { academic_year_id: yearId } }), api.get("/school/academic/sections", { params: { academic_year_id: yearId } }),
      api.get(`${F}/heads`), api.get("/school/families").catch(() => ({ data: [] }))])
      .then(([c, s, h, f]) => setLk({ classes: c.data, sections: s.data, heads: h.data, families: f.data })).catch((e) => toast.error(formatApiError(e)));
  }, [yearId]);
  return lk;
}

function Filters({ f, setF, lk, extra }) {
  const set = (k) => (v) => setF({ ...f, [k]: v });
  return (
    <div className="flex flex-wrap gap-2">
      <Pick value={f.class_id} onChange={set("class_id")} placeholder="All classes" testid="rep-class" items={lk.classes.map((c) => [c.id, c.name])} />
      <Pick value={f.section_id} onChange={set("section_id")} placeholder="All sections" testid="rep-section" items={lk.sections.filter((s) => !f.class_id || s.class_id === f.class_id).map((s) => [s.id, s.name])} />
      <Pick value={f.fee_head_id} onChange={set("fee_head_id")} placeholder="All fee heads" testid="rep-head" items={lk.heads.map((h) => [h.id, h.name])} />
      <Pick value={f.family_id} onChange={set("family_id")} placeholder="All families" testid="rep-family" items={lk.families.map((x) => [x.id, x.family_name])} />
      {extra}
    </div>
  );
}

const clean = (o) => Object.fromEntries(Object.entries(o).filter(([, v]) => v));

function Dues({ ctx, lk }) {
  const [f, setF] = useState({ status: "open" });
  const [data, setData] = useState(null);
  const load = useCallback(async () => {
    try { setData((await api.get(`${F}/reports/dues`, { params: clean({ academic_year_id: ctx.yearId, ...f }) })).data); } catch (e) { toast.error(formatApiError(e)); }
  }, [ctx.yearId, f]);
  useEffect(() => { if (ctx.yearId) load(); }, [load, ctx.yearId]);
  return (
    <Panel title="Dues" testid="report-dues" right={<Button size="sm" variant="outline" onClick={() => downloadFile(`${F}/reports/dues`, clean({ academic_year_id: ctx.yearId, ...f, format: "csv" }), "dues.csv")} data-testid="btn-dues-csv">CSV</Button>}>
      <Filters f={f} setF={setF} lk={lk} extra={<Pick value={f.status} onChange={(v) => setF({ ...f, status: v })} placeholder="Any status" testid="rep-status"
        items={[["open", "Unpaid (open)"], ["overdue", "Overdue"], ["due", "Due"], ["partially_paid", "Partly paid"], ["paid", "Paid"], ["waived", "Waived"]]} />} />
      {data && (
        <>
          <div className="text-sm" data-testid="dues-totals">Outstanding <b>{ctx.fmt(data.totals.outstanding)}</b> from {data.students_with_dues} student(s) · net billed {ctx.fmt(data.totals.net)} · paid {ctx.fmt(data.totals.paid)}</div>
          <div className="overflow-x-auto max-h-[60vh]"><table className="w-full text-xs"><thead><tr className="text-left overline text-[9px]"><th className="p-1">Student</th><th>Class</th><th>Fee</th><th>Period</th><th>Due</th><th className="text-right">Net</th><th className="text-right">Paid</th><th className="text-right">Outstanding</th><th>Status</th></tr></thead>
            <tbody>{data.rows.map((r) => <tr key={r.id} className="border-t" data-testid={`dues-row-${r.id}`}><td className="p-1">{r.student_name}</td><td>{r.class_name} {r.section_name}</td><td>{r.fee_head_name}</td><td>{r.period_label}</td>
              <td className={`font-mono ${r.overdue ? "text-red-700" : ""}`}>{r.due_date}</td><td className="text-right font-mono">{ctx.fmt(r.net)}</td><td className="text-right font-mono">{ctx.fmt(r.paid)}</td><td className="text-right font-mono font-semibold">{ctx.fmt(r.outstanding)}</td><td><Pill status={r.status} /></td></tr>)}</tbody></table></div>
        </>
      )}
    </Panel>
  );
}

function Collections({ ctx, lk }) {
  const [f, setF] = useState({});
  const [data, setData] = useState(null);
  const load = useCallback(async () => {
    try { setData((await api.get(`${F}/reports/collections`, { params: clean({ academic_year_id: ctx.yearId, ...f }) })).data); } catch (e) { toast.error(formatApiError(e)); }
  }, [ctx.yearId, f]);
  useEffect(() => { if (ctx.yearId) load(); }, [load, ctx.yearId]);
  return (
    <Panel title="Collections" testid="report-collections" right={<Button size="sm" variant="outline" onClick={() => downloadFile(`${F}/reports/collections`, clean({ academic_year_id: ctx.yearId, ...f, format: "csv" }), "collections.csv")} data-testid="btn-collections-csv">CSV</Button>}>
      <Filters f={f} setF={setF} lk={lk} extra={<>
        <Input type="date" className="w-40" value={f.from_date || ""} onChange={(e) => setF({ ...f, from_date: e.target.value })} data-testid="rep-from" />
        <Input type="date" className="w-40" value={f.to_date || ""} onChange={(e) => setF({ ...f, to_date: e.target.value })} data-testid="rep-to" />
        <Pick value={f.method} onChange={(v) => setF({ ...f, method: v })} placeholder="All methods" testid="rep-method" items={(ctx.settings?.methods || []).map((m) => [m, m.replace("_", " ")])} />
        <Pick value={f.status} onChange={(v) => setF({ ...f, status: v })} placeholder="Recorded + reversed" testid="rep-pay-status" items={[["recorded", "Recorded"], ["reversed", "Reversed"]]} />
      </>} />
      {data && (
        <>
          <div className="text-sm" data-testid="collections-totals">Received <b>{ctx.fmt(data.totals.received)}</b> · advance held {ctx.fmt(data.totals.advance)} · refunded {ctx.fmt(data.totals.refunded)} · reversed {ctx.fmt(data.totals.reversed)}</div>
          <div className="text-xs">{Object.entries(data.by_method).map(([m, v]) => `${m.replace("_", " ")}: ${ctx.fmt(v)}`).join(" · ")}</div>
          <div className="overflow-x-auto max-h-[60vh]"><table className="w-full text-xs"><thead><tr className="text-left overline text-[9px]"><th className="p-1">Receipt</th><th>Date</th><th>Student</th><th>Method</th><th className="text-right">Amount</th><th>Collector</th><th>Status</th></tr></thead>
            <tbody>{data.rows.map((r) => <tr key={r.id} className="border-t" data-testid={`collection-row-${r.receipt_no}`}><td className="p-1 font-mono">{r.receipt_no}</td><td className="font-mono">{r.payment_date}</td><td>{r.student_name}</td><td>{r.method}{r.reference_no ? ` (${r.reference_no})` : ""}</td>
              <td className="text-right font-mono">{ctx.fmt(r.amount)}</td><td>{r.collected_by_name}</td><td><Pill status={r.status} /></td></tr>)}</tbody></table></div>
        </>
      )}
    </Panel>
  );
}

export default function FeeReportsPage() {
  const ctx = useFeeContext();
  const lk = useLookups(ctx.yearId);
  if (ctx.denied) return <NoAccess />;
  return (
    <div className="space-y-6" data-testid="fee-reports-page">
      <PageHead title="Fee reports" sub="Dues and collections by year, class, section, fee head, family and status." ctx={ctx} />
      <Tabs defaultValue="dues">
        <TabsList><TabsTrigger value="dues" data-testid="tab-report-dues">Dues</TabsTrigger><TabsTrigger value="collections" data-testid="tab-report-collections">Collections</TabsTrigger></TabsList>
        <TabsContent value="dues"><Dues ctx={ctx} lk={lk} /></TabsContent>
        <TabsContent value="collections"><Collections ctx={ctx} lk={lk} /></TabsContent>
      </Tabs>
    </div>
  );
}
