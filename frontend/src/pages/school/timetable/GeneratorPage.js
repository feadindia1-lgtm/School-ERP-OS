import { useCallback, useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { api, formatApiError } from "@/lib/api";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Lightning, CircleNotch } from "@phosphor-icons/react";
import { useYearPicker } from "./_shared";
import { useLookups, StatusPill } from "./genShared";
import { GeneratorRules } from "./GeneratorRules";
import { GeneratorResult } from "./GeneratorResult";

export default function GeneratorPage() {
  const { years, yearId, setYearId } = useYearPicker();
  const lk = useLookups(yearId);
  const [mode, setMode] = useState("replace");
  const [busy, setBusy] = useState(false);
  const [run, setRun] = useState(null);
  const [runs, setRuns] = useState([]);
  const [halfMissing, setHalfMissing] = useState([]);
  useEffect(() => {
    if (!yearId) return;
    api.get("/school/academic/working-day-policy", { params: { academic_year_id: yearId } })
      .then(({ data }) => setHalfMissing(data.half_day_setup_missing || [])).catch(() => setHalfMissing([]));
  }, [yearId]);
  const loadRuns = useCallback(async () => {
    if (!yearId) return;
    try { const { data } = await api.get("/school/timetable/generator/runs", { params: { academic_year_id: yearId } }); setRuns(data); }
    catch (e) { toast.error(formatApiError(e)); }
  }, [yearId]);
  useEffect(() => { loadRuns(); }, [loadRuns]);
  const generate = async () => {
    try {
      setBusy(true);
      const { data } = await api.post("/school/timetable/generator/runs", { academic_year_id: yearId, mode });
      setRun(data); loadRuns();
    } catch (e) { toast.error(formatApiError(e)); } finally { setBusy(false); }
  };
  const open = async (id) => {
    try { const { data } = await api.get(`/school/timetable/generator/runs/${id}`); setRun(data); } catch (e) { toast.error(formatApiError(e)); }
  };
  return (
    <div className="space-y-6" data-testid="generator-page">
      <div className="flex flex-wrap items-end justify-between gap-4">
        <div>
          <div className="overline text-[10px]">Timetable</div>
          <h1 className="font-heading text-3xl font-black">Whole-school generator</h1>
          <p className="text-xs text-[var(--tinted-grey-500)] max-w-xl">Builds every section's week together so no teacher or room is double-booked. Results are a preview until you save them as a draft.</p>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <Select value={yearId} onValueChange={setYearId}>
            <SelectTrigger className="w-40" data-testid="generator-year-select"><SelectValue placeholder="Year" /></SelectTrigger>
            <SelectContent>{years.map((y) => <SelectItem key={y.id} value={y.id}>{y.name}</SelectItem>)}</SelectContent>
          </Select>
          <Select value={mode} onValueChange={setMode}>
            <SelectTrigger className="w-56" data-testid="generator-mode-select"><SelectValue /></SelectTrigger>
            <SelectContent>
              <SelectItem value="replace">Rebuild all unlocked sections</SelectItem>
              <SelectItem value="fill">Keep existing cells, fill the rest</SelectItem>
            </SelectContent>
          </Select>
          <Button onClick={generate} disabled={!yearId || busy || halfMissing.length > 0} data-testid="btn-generate-timetable">
            {busy ? <CircleNotch size={14} className="mr-1 animate-spin" /> : <Lightning size={14} className="mr-1" />}Generate
          </Button>
        </div>
      </div>
      {halfMissing.length > 0 && (
        <div className="border-l-4 border-[var(--accent-red)] bg-red-50 p-4 text-sm" data-testid="generator-half-day-setup">
          <div className="font-semibold">Half-day setup needed</div>
          <div className="text-xs mt-1">{halfMissing.map((d) => ({ mon: "Monday", tue: "Tuesday", wed: "Wednesday", thu: "Thursday", fri: "Friday", sat: "Saturday", sun: "Sunday" }[d] || d)).join(", ")} {halfMissing.length > 1 ? "are" : "is"} marked as a half-day but has no last teaching period. Generation is blocked until you choose it in{" "}
            <Link to="/school/academic/calendar" className="underline font-semibold" data-testid="generator-half-day-link">School calendar</Link>.</div>
        </div>
      )}
      {run && <GeneratorResult key={run.id + (run.applied_at || "")} run={run} lk={lk} onApplied={() => { open(run.id); loadRuns(); }} />}
      <div className="grid lg:grid-cols-3 gap-6">
        <div className="lg:col-span-2"><GeneratorRules yearId={yearId} lk={lk} /></div>
        <section className="border border-[var(--tinted-grey-200)] bg-white p-5 space-y-2" data-testid="generator-runs-list">
          <h2 className="font-heading text-lg font-black">Recent runs</h2>
          {runs.length === 0 && <div className="text-xs text-[var(--tinted-grey-500)]">No runs yet.</div>}
          {runs.map((r) => (
            <button key={r.id} onClick={() => open(r.id)} className="w-full text-left flex items-center justify-between gap-2 py-2 border-t border-[var(--tinted-grey-200)] text-xs hover:bg-[var(--tinted-grey-100)] transition-colors" data-testid={`generator-run-${r.id}`}>
              <span className="font-mono">{new Date(r.created_at).toLocaleString()}</span>
              <span className="flex items-center gap-2">{r.applied_at && <span className="text-emerald-700">saved</span>}<StatusPill status={r.status} /></span>
            </button>
          ))}
        </section>
      </div>
    </div>
  );
}
