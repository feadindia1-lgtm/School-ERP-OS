import { useCallback, useEffect, useState } from "react";
import { api, formatApiError } from "@/lib/api";
import { toast } from "sonner";
import { Input } from "@/components/ui/input";
import { Button } from "@/components/ui/button";
import { Label } from "@/components/ui/label";
import { Dialog, DialogContent, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { useYearPicker } from "../timetable/_shared";

export const F = "/school/fees";

export function todayLocal() {
  const d = new Date();
  return new Date(d.getTime() - d.getTimezoneOffset() * 60000).toISOString().slice(0, 10);
}

export function useFeeContext() {
  const { years, yearId, setYearId } = useYearPicker();
  const [settings, setSettings] = useState(null);
  const [denied, setDenied] = useState(false);
  const reload = useCallback(async () => {
    try { const { data } = await api.get(`${F}/settings`); setSettings(data); }
    catch (e) { if (e?.response?.status === 403) setDenied(true); else toast.error(formatApiError(e)); }
  }, []);
  useEffect(() => { reload(); }, [reload]);
  const cur = settings?.currency;
  const dp = settings?.currencies?.[cur] ?? 2;
  const fmt = (v) => (v == null ? "-" : `${cur || ""} ${(v / 10 ** dp).toLocaleString(undefined, { minimumFractionDigits: dp, maximumFractionDigits: dp })}`.trim());
  const toMinor = (s) => Math.round(parseFloat(String(s || "0").replace(/,/g, "")) * 10 ** dp) || 0;
  const fromMinor = (v) => (v == null ? "" : String(v / 10 ** dp));
  return { years, yearId, setYearId, settings, reload, fmt, toMinor, fromMinor, cur, denied };
}

export function NoAccess() {
  return <div className="border-l-4 border-[var(--accent-red)] bg-red-50 p-4 text-sm" data-testid="fees-no-access">You don't have access to fees. Ask the school owner for a role with fee permissions.</div>;
}

/** fields: [{key, label, type: text|date|select, options: [[value,label]], required}] */
export function ActionDialog({ action, onClose }) {
  const [vals, setVals] = useState({});
  const [busy, setBusy] = useState(false);
  useEffect(() => { setVals(Object.fromEntries((action?.fields || []).map((f) => [f.key, f.initial ?? ""]))); }, [action]);
  if (!action) return null;
  const missing = action.fields.some((f) => (f.required && !String(vals[f.key] ?? "").trim()) || (f.min && String(vals[f.key] ?? "").trim().length < f.min));
  const submit = async () => {
    setBusy(true);
    try { await action.onSubmit(vals); onClose(); } catch (e) { toast.error(formatApiError(e)); } finally { setBusy(false); }
  };
  return (
    <Dialog open onOpenChange={(o) => { if (!o) onClose(); }}>
      <DialogContent data-testid="fee-action-dialog">
        <DialogHeader><DialogTitle>{action.title}</DialogTitle></DialogHeader>
        {action.note && <p className="text-xs text-[var(--tinted-grey-500)]">{action.note}</p>}
        <div className="space-y-3">
          {action.fields.map((f) => (
            <div key={f.key} className="space-y-1">
              <Label className="overline text-[9px]">{f.label}{f.required ? " *" : ""}{f.min ? ` (at least ${f.min} characters)` : ""}</Label>
              {f.type === "select" ? (
                <Select value={vals[f.key] || ""} onValueChange={(v) => setVals({ ...vals, [f.key]: v })}>
                  <SelectTrigger data-testid={`dialog-${f.key}`}><SelectValue placeholder="Choose" /></SelectTrigger>
                  <SelectContent>{f.options.map(([v, l]) => <SelectItem key={v} value={v}>{l}</SelectItem>)}</SelectContent>
                </Select>
              ) : (
                <Input type={f.type === "date" ? "date" : "text"} value={vals[f.key] ?? ""} onChange={(e) => setVals({ ...vals, [f.key]: e.target.value })} data-testid={`dialog-${f.key}`} />
              )}
            </div>
          ))}
        </div>
        <DialogFooter>
          <Button variant="ghost" onClick={onClose} data-testid="dialog-cancel">Cancel</Button>
          <Button onClick={submit} disabled={busy || missing} data-testid="dialog-submit">{action.submitLabel || "Save"}</Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

export function newKey() {
  return (window.crypto?.randomUUID?.() || `${Date.now()}-${Math.random()}`).replace(/[^a-zA-Z0-9-]/g, "");
}

export function PageHead({ title, sub, ctx, children }) {
  return (
    <div className="flex flex-wrap items-end justify-between gap-4">
      {ctx?.denied && <div className="w-full"><NoAccess /></div>}
      <div>
        <div className="overline text-[10px]">Fees & billing</div>
        <h1 className="font-heading text-3xl font-black">{title}</h1>
        {sub && <p className="text-xs text-[var(--tinted-grey-500)] max-w-2xl">{sub}</p>}
      </div>
      <div className="flex flex-wrap gap-2 items-center">
        {children}
        {ctx && (
          <Select value={ctx.yearId} onValueChange={ctx.setYearId}>
            <SelectTrigger className="w-36" data-testid="fees-year-select"><SelectValue placeholder="Year" /></SelectTrigger>
            <SelectContent>{ctx.years.map((y) => <SelectItem key={y.id} value={y.id}>{y.name}</SelectItem>)}</SelectContent>
          </Select>
        )}
      </div>
    </div>
  );
}

export function Panel({ title, children, testid, right }) {
  return (
    <section className="border border-[var(--tinted-grey-200)] bg-white p-5 space-y-3" data-testid={testid}>
      {(title || right) && <div className="flex flex-wrap items-center justify-between gap-2"><h2 className="font-heading text-lg font-black">{title}</h2>{right}</div>}
      {children}
    </section>
  );
}

export function StudentPicker({ onPick, testid = "fees-student-search" }) {
  const [q, setQ] = useState("");
  const [rows, setRows] = useState([]);
  useEffect(() => {
    const t = setTimeout(async () => {
      try { const { data } = await api.get(`${F}/students/search`, { params: { q } }); setRows(data); } catch { setRows([]); }
    }, 250);
    return () => clearTimeout(t);
  }, [q]);
  return (
    <div className="space-y-1">
      <Input placeholder="Search student by name or admission no." value={q} onChange={(e) => setQ(e.target.value)} data-testid={testid} />
      <div className="max-h-56 overflow-auto border border-[var(--tinted-grey-200)]">
        {rows.map((s) => (
          <button key={s.id} type="button" onClick={() => onPick(s)} className="w-full text-left px-3 py-2 text-sm hover:bg-[var(--tinted-grey-100)] border-b border-[var(--tinted-grey-100)]"
            data-testid={`fees-student-option-${s.id}`}>
            <span className="font-semibold">{s.first_name} {s.last_name}</span>
            <span className="text-xs font-mono text-[var(--tinted-grey-500)] ml-2">{s.admission_number} · {s.class_name || "-"} {s.section || ""}</span>
          </button>
        ))}
        {rows.length === 0 && <div className="text-xs p-3 text-[var(--tinted-grey-500)]">No students found.</div>}
      </div>
    </div>
  );
}

export const STATUS_CLS = {
  due: "bg-amber-100 text-amber-900", partially_paid: "bg-sky-100 text-sky-900", paid: "bg-emerald-100 text-emerald-900",
  waived: "bg-[var(--tinted-grey-100)] text-[var(--tinted-grey-700)]", pending: "bg-amber-100 text-amber-900", requested: "bg-amber-100 text-amber-900",
  approved: "bg-emerald-100 text-emerald-900", applied: "bg-emerald-100 text-emerald-900", rejected: "bg-red-100 text-red-900",
  recorded: "bg-emerald-100 text-emerald-900", reversed: "bg-red-100 text-red-900", revoked: "bg-red-100 text-red-900", failed: "bg-red-100 text-red-900",
  created: "bg-sky-100 text-sky-900", succeeded: "bg-emerald-100 text-emerald-900", cancelled: "bg-[var(--tinted-grey-100)] text-[var(--tinted-grey-700)]",
  expired: "bg-[var(--tinted-grey-100)] text-[var(--tinted-grey-700)]", refunded: "bg-violet-100 text-violet-900", partially_refunded: "bg-violet-100 text-violet-900",
  gateway_pending: "bg-amber-100 text-amber-900", gateway_failed: "bg-red-100 text-red-900", processing: "bg-amber-100 text-amber-900",
  active: "bg-emerald-100 text-emerald-900", retired: "bg-[var(--tinted-grey-100)] text-[var(--tinted-grey-700)]",
};

export function Pill({ status, testid }) {
  return <span className={`text-[10px] uppercase tracking-widest font-semibold px-2 py-0.5 ${STATUS_CLS[status] || "bg-[var(--tinted-grey-100)]"}`} data-testid={testid}>{String(status).replace(/_/g, " ")}</span>;
}

export async function downloadFile(path, params, fallback) {
  try {
    const res = await api.get(path, { params, responseType: "blob" });
    const cd = res.headers["content-disposition"] || "";
    const fname = (cd.match(/filename="([^"]+)"/) || [])[1] || fallback;
    const url = URL.createObjectURL(res.data);
    const a = document.createElement("a"); a.href = url; a.download = fname; a.click();
    URL.revokeObjectURL(url);
  } catch (e) { toast.error(formatApiError(e)); }
}
