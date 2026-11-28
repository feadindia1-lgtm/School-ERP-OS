import { useState } from "react";
import { api, formatApiError } from "@/lib/api";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Dialog, DialogContent, DialogHeader, DialogTitle, DialogFooter } from "@/components/ui/dialog";
import { CheckCircle, Warning, Info } from "@phosphor-icons/react";
import { StatusPill } from "./genShared";
import { WEEKDAY_LABELS } from "./_shared";

function PreviewGrid({ run, lk, sectionId }) {
  const pl = run.placements.filter((p) => p.section_id === sectionId);
  const days = [...new Set(run.placements.map((p) => p.weekday))].sort((a, b) => Object.keys(WEEKDAY_LABELS).indexOf(a) - Object.keys(WEEKDAY_LABELS).indexOf(b));
  const periods = [...new Set(run.placements.map((p) => p.period_no))].sort((a, b) => a - b);
  const at = (d, p) => pl.find((x) => x.weekday === d && x.period_no === p);
  const cut = run.stats?.half_day_cutoffs || {};
  return (
    <div className="overflow-x-auto" data-testid="generator-preview-grid">
      <table className="w-full text-xs border-collapse">
        <thead><tr><th className="p-2 text-left overline text-[9px]">Period</th>{days.map((d) => <th key={d} className="p-2 text-left overline text-[9px]">{WEEKDAY_LABELS[d]}</th>)}</tr></thead>
        <tbody>{periods.map((p) => (
          <tr key={p} className="border-t border-[var(--tinted-grey-200)]">
            <td className="p-2 font-mono">P{p}</td>
            {days.map((d) => { const c = at(d, p); return (
              <td key={d} className="p-2 align-top" data-testid={`preview-cell-${d}-${p}`}>
                {c ? <><div className="font-semibold">{lk.subjectName(c.subject_id)}</div><div className="text-[var(--tinted-grey-500)]">{lk.teacherName(c.teacher_user_id)}</div>
                  {c.room_id && <div className="font-mono text-[10px]">{lk.roomName(c.room_id)}</div>}</> : cut[d] && p > cut[d]
                  ? <span className="text-[10px] uppercase tracking-widest text-[var(--tinted-grey-500)]" data-testid={`preview-closed-${d}-${p}`}>Closed · half day</span>
                  : <span className="text-[var(--tinted-grey-300)]">—</span>}
              </td>); })}
          </tr>))}</tbody>
      </table>
    </div>
  );
}

function Deficiencies({ items }) {
  if (!items.length) return null;
  return (
    <div className="border border-amber-300 bg-amber-50 p-4 space-y-2" data-testid="generator-deficiencies">
      <div className="flex items-center gap-2 font-semibold text-amber-900"><Warning size={16} />{items.length} lesson group(s) could not be fully placed</div>
      {items.map((d) => (
        <div key={d.demand_key} className="text-xs border-t border-amber-200 pt-2" data-testid={`deficiency-${d.demand_key}`}>
          <div className="font-semibold">{d.section_name} · {d.subject_name} · {d.teacher_name} — placed {d.placed}/{d.required} (missing {d.missing})</div>
          <ul className="list-disc ml-4 text-amber-900">{d.reasons.map((r, i) => <li key={i}>{r}</li>)}</ul>
        </div>
      ))}
    </div>
  );
}

export function GeneratorResult({ run, lk, onApplied }) {
  const [sectionId, setSectionId] = useState(run.section_ids[0] || "");
  const [confirm, setConfirm] = useState(false);
  const [consent, setConsent] = useState(false);
  const apply = async (accept_partial) => {
    try {
      await api.post(`/school/timetable/generator/runs/${run.id}/apply`, { accept_partial });
      toast.success(accept_partial ? "Saved as a PARTIAL draft — fix the gaps before publishing" : "Saved as draft — review and publish");
      setConfirm(false); onApplied();
    } catch (e) { toast.error(formatApiError(e)); }
  };
  const s = run.stats || {};
  return (
    <section className="border border-[var(--tinted-grey-200)] bg-white p-5 space-y-4" data-testid="generator-result">
      <div className="flex flex-wrap items-center gap-3 justify-between">
        <div className="flex items-center gap-3">
          <StatusPill status={run.status} testid="generator-run-status" />
          <span className="text-xs font-mono" data-testid="generator-run-stats">{s.placed_periods}/{s.required_periods} periods · {s.sections} sections · {s.seconds}s</span>
        </div>
        {run.applied_at ? <span className="text-xs text-emerald-700 flex items-center gap-1" data-testid="generator-run-applied"><CheckCircle size={14} />Applied{run.applied_as_partial ? " as partial draft" : ""}</span>
          : run.status !== "no_demands" && <Button onClick={() => (run.status === "partial" ? setConfirm(true) : apply(false))} data-testid="btn-apply-generation">Save as draft</Button>}
      </div>
      <div className="text-[10px] font-mono text-[var(--tinted-grey-500)]" data-testid="generator-run-hash">Reproducible input fingerprint {run.input_hash.slice(0, 12)} · seed {run.seed}</div>
      <Deficiencies items={run.deficiencies} />
      {run.diagnostics.length > 0 && (
        <div className="text-xs space-y-1" data-testid="generator-diagnostics">
          {run.diagnostics.map((d, i) => <div key={i} className="flex gap-1 text-[var(--tinted-grey-500)]"><Info size={12} className="mt-0.5 shrink-0" />{d.message}</div>)}
        </div>
      )}
      {run.placements.length > 0 && (
        <div className="space-y-2">
          <Select value={sectionId} onValueChange={setSectionId}>
            <SelectTrigger className="w-64" data-testid="generator-preview-section"><SelectValue placeholder="Section" /></SelectTrigger>
            <SelectContent>{run.section_ids.map((id) => <SelectItem key={id} value={id}>{lk.sectionName(id)}</SelectItem>)}</SelectContent>
          </Select>
          <PreviewGrid run={run} lk={lk} sectionId={sectionId} />
        </div>
      )}
      <Dialog open={confirm} onOpenChange={setConfirm}>
        <DialogContent data-testid="partial-confirm-dialog">
          <DialogHeader><DialogTitle>Save an incomplete timetable?</DialogTitle></DialogHeader>
          <p className="text-sm">{run.deficiencies.reduce((a, d) => a + d.missing, 0)} required period(s) are missing. It will be saved as a clearly labelled <b>partial draft</b> and cannot be published until the gaps are fixed.</p>
          <label className="flex items-center gap-2 text-sm"><Checkbox checked={consent} onCheckedChange={(v) => setConsent(!!v)} data-testid="partial-consent-checkbox" />I understand this draft is incomplete</label>
          <DialogFooter><Button disabled={!consent} onClick={() => apply(true)} data-testid="btn-confirm-partial-apply">Save partial draft</Button></DialogFooter>
        </DialogContent>
      </Dialog>
    </section>
  );
}
