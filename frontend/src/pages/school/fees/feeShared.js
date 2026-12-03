import { useCallback, useEffect, useState } from "react";
import { api, formatApiError } from "@/lib/api";
import { toast } from "sonner";
import { Input } from "@/components/ui/input";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { useYearPicker } from "../timetable/_shared";

export const F = "/school/fees";

export function useFeeContext() {
  const { years, yearId, setYearId } = useYearPicker();
  const [settings, setSettings] = useState(null);
  const reload = useCallback(async () => {
    try { const { data } = await api.get(`${F}/settings`); setSettings(data); } catch (e) { toast.error(formatApiError(e)); }
  }, []);
  useEffect(() => { reload(); }, [reload]);
  const cur = settings?.currency;
  const dp = settings?.currencies?.[cur] ?? 2;
  const fmt = (v) => (v == null ? "-" : `${cur || ""} ${(v / 10 ** dp).toLocaleString(undefined, { minimumFractionDigits: dp, maximumFractionDigits: dp })}`.trim());
  const toMinor = (s) => Math.round(parseFloat(String(s || "0").replace(/,/g, "")) * 10 ** dp) || 0;
  const fromMinor = (v) => (v == null ? "" : String(v / 10 ** dp));
  return { years, yearId, setYearId, settings, reload, fmt, toMinor, fromMinor, cur };
}

export function newKey() {
  return (window.crypto?.randomUUID?.() || `${Date.now()}-${Math.random()}`).replace(/[^a-zA-Z0-9-]/g, "");
}

export function PageHead({ title, sub, ctx, children }) {
  return (
    <div className="flex flex-wrap items-end justify-between gap-4">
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
  recorded: "bg-emerald-100 text-emerald-900", reversed: "bg-red-100 text-red-900", revoked: "bg-red-100 text-red-900",
};

export function Pill({ status, testid }) {
  return <span className={`text-[10px] uppercase tracking-widest font-semibold px-2 py-0.5 ${STATUS_CLS[status] || "bg-[var(--tinted-grey-100)]"}`} data-testid={testid}>{String(status).replace("_", " ")}</span>;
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
