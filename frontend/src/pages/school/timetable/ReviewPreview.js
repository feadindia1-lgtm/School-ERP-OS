import { useState } from "react";
import { Link } from "react-router-dom";
import { api, formatApiError } from "@/lib/api";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { CheckCircle, Warning, XCircle } from "@phosphor-icons/react";

const TYPE_TONE = { added: "text-emerald-700", removed: "text-[var(--accent-red)]", edited: "text-[var(--klein)]", marked: "text-amber-700" };

function Issues({ title, items, tone, testid }) {
  if (!items.length) return null;
  return (
    <div className={`border p-3 space-y-1 ${tone}`} data-testid={testid}>
      <div className="text-sm font-semibold">{title} ({items.length})</div>
      <div className="max-h-64 overflow-y-auto space-y-1">
        {items.map((e, i) => (
          <div key={i} className="text-xs" data-testid={`${testid}-${i}`}>
            {e.cell && <span className="font-mono mr-1">{e.cell}</span>}{e.message}
          </div>
        ))}
      </div>
    </div>
  );
}

function Changes({ rows }) {
  const [filter, setFilter] = useState("all");
  if (!rows.length) return <div className="text-xs text-[var(--tinted-grey-500)]" data-testid="review-no-changes">No changes compared with the exported timetable.</div>;
  const shown = rows.filter((r) => filter === "all" || r.type === filter);
  return (
    <div className="space-y-2" data-testid="review-changes">
      <div className="flex gap-1">{["all", "added", "edited", "removed", "marked"].map((f) => (
        <button key={f} onClick={() => setFilter(f)} className={`px-2 py-0.5 text-[10px] font-mono uppercase border ${filter === f ? "bg-[var(--ink)] text-white" : ""}`} data-testid={`review-filter-${f}`}>{f}</button>))}</div>
      <div className="overflow-x-auto max-h-80 overflow-y-auto"><table className="w-full text-xs">
        <thead><tr className="text-left overline text-[9px]"><th className="p-2">Change</th><th className="p-2">Day</th><th className="p-2">Period</th><th className="p-2">Class</th><th className="p-2">Before</th><th className="p-2">After</th><th className="p-2">Cell</th></tr></thead>
        <tbody>{shown.map((c, i) => (
          <tr key={i} className="border-t border-[var(--tinted-grey-200)]" data-testid={`review-change-${i}`}>
            <td className={`p-2 font-mono uppercase text-[10px] ${TYPE_TONE[c.type]}`}>{c.type}</td><td className="p-2">{c.day_name}</td><td className="p-2">P{c.period_no}</td>
            <td className="p-2">{c.section_name}</td><td className="p-2 text-[var(--tinted-grey-500)]">{c.before}</td><td className="p-2 font-semibold">{c.after}</td><td className="p-2 font-mono">{c.cell}</td>
          </tr>))}</tbody>
      </table></div>
    </div>
  );
}

export function ReviewPreview({ imp, onApplied }) {
  const [confirm, setConfirm] = useState(false);
  const [partialOk, setPartialOk] = useState(false);
  const v = imp.validation;
  const s = imp.summary;
  const blocked = !v.ok;
  const apply = async () => {
    try {
      const { data } = await api.post(`/school/timetable/review-workbook/imports/${imp.id}/apply`, { confirm, accept_partial: partialOk });
      toast.success(imp.partial ? "Applied as a PARTIAL draft — not publishable until the gaps are filled" : "Applied to the draft. Publish it from Publish & versions.");
      onApplied(data.import);
    } catch (e) { toast.error(formatApiError(e)); }
  };
  return (
    <section className="border border-[var(--tinted-grey-200)] bg-white p-5 space-y-4" data-testid="review-preview">
      <div className="flex flex-wrap items-center gap-3">
        {blocked ? <span className="flex items-center gap-1 text-[var(--accent-red)] font-semibold text-sm" data-testid="review-status"><XCircle size={16} />Blocked — {v.error_count} error(s)</span>
          : imp.partial ? <span className="flex items-center gap-1 text-amber-700 font-semibold text-sm" data-testid="review-status"><Warning size={16} />PARTIAL timetable</span>
          : <span className="flex items-center gap-1 text-emerald-700 font-semibold text-sm" data-testid="review-status"><CheckCircle size={16} />Valid</span>}
        {blocked && imp.partial && <span className="text-amber-700 font-semibold text-xs" data-testid="review-partial-flag">· also PARTIAL</span>}
        <span className="text-xs font-mono text-[var(--tinted-grey-500)]" data-testid="review-base">
          Based on {imp.base.kind === "version" ? `version ${imp.base.version_no}` : "working draft"} · exported {String(imp.base.exported_at).slice(0, 16).replace("T", " ")} UTC · uploaded by {imp.uploaded_by_name} · {imp.status}
        </span>
      </div>
      <div className="grid grid-cols-2 sm:grid-cols-5 gap-2 text-center" data-testid="review-summary">
        {[["Added", s.added], ["Edited", s.edited], ["Removed", s.removed], ["Free/gap marks", s.marked], ["Classes changed", s.sections_changed]].map(([l, n]) => (
          <div key={l} className="border border-[var(--tinted-grey-200)] p-2"><div className="font-heading text-2xl font-black">{n}</div><div className="overline text-[9px]">{l}</div></div>))}
      </div>
      <Issues title="Blocking errors" items={v.errors} tone="border-[var(--accent-red)]/40 bg-[var(--accent-red)]/5 text-[var(--accent-red)]" testid="review-errors" />
      <Issues title="Warnings" items={v.warnings} tone="border-amber-300 bg-amber-50 text-amber-900" testid="review-warnings" />
      <Changes rows={imp.changes || []} />
      {imp.status === "previewed" && !blocked && s.total > 0 && (
        <div className="space-y-2 border-t border-[var(--tinted-grey-200)] pt-3">
          <label className="flex items-center gap-2 text-sm"><Checkbox checked={confirm} onCheckedChange={(x) => setConfirm(!!x)} data-testid="review-confirm-checkbox" />Apply these {s.total} change(s) to the working DRAFT (the published timetable is not changed)</label>
          {imp.partial && <label className="flex items-center gap-2 text-sm text-amber-800"><Checkbox checked={partialOk} onCheckedChange={(x) => setPartialOk(!!x)} data-testid="review-partial-checkbox" />I understand this is a PARTIAL timetable and cannot be published until the gaps are filled</label>}
          <Button disabled={!confirm || (imp.partial && !partialOk)} onClick={apply} data-testid="btn-review-apply">Apply as draft</Button>
        </div>
      )}
      {imp.status === "applied" && <div className="text-sm text-emerald-700" data-testid="review-applied">Applied to the draft by {imp.applied_by_name}. <Link className="underline" to="/school/timetable/versions" data-testid="link-review-publish">Validate & publish →</Link></div>}
      {imp.status === "superseded" && <div className="text-sm text-[var(--accent-red)]" data-testid="review-superseded">This upload is out of date — download a fresh workbook.</div>}
    </section>
  );
}
