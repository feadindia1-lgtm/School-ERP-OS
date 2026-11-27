import { useCallback, useEffect, useState } from "react";
import { api, formatApiError } from "@/lib/api";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { CheckCircle, Warning, DownloadSimple, ArrowCounterClockwise, RocketLaunch, ShieldCheck } from "@phosphor-icons/react";
import { useYearPicker } from "./_shared";
import { StatusPill, downloadExport } from "./genShared";

function Validation({ v }) {
  if (!v) return null;
  return (
    <div className="space-y-2" data-testid="school-validation">
      <div className={`flex items-center gap-2 text-sm font-semibold ${v.ok ? "text-emerald-700" : "text-[var(--accent-red)]"}`} data-testid="school-validation-summary">
        {v.ok ? <CheckCircle size={16} /> : <Warning size={16} />}
        {v.ok ? "Ready to publish" : `${v.error_count} blocking error(s)`} · {v.warning_count} warning(s)
      </div>
      {v.sections.map((s) => (
        <div key={s.section_id} className="text-xs border-t border-[var(--tinted-grey-200)] pt-2" data-testid={`school-validation-${s.section_id}`}>
          <span className="font-semibold">{s.section_name}</span> <span className="font-mono text-[var(--tinted-grey-500)]">{s.slot_count} slots</span>
          {s.errors.map((e, i) => <div key={i} className="text-[var(--accent-red)]">• {e.message}</div>)}
          {s.warnings.slice(0, 4).map((w, i) => <div key={i} className="text-amber-700">• {w.message}</div>)}
        </div>
      ))}
      {v.empty_sections.length > 0 && <div className="text-xs text-[var(--tinted-grey-500)]">No timetable yet (not included): {v.empty_sections.map((s) => s.section_name).join(", ")}</div>}
    </div>
  );
}

function ExportPanel({ yearId, versions }) {
  const [format, setFormat] = useState("pdf");
  const [view, setView] = useState("section");
  const [source, setSource] = useState("current");
  return (
    <section className="border border-[var(--tinted-grey-200)] bg-white p-5 space-y-3" data-testid="export-panel">
      <h2 className="font-heading text-lg font-black">Download</h2>
      <p className="text-xs text-[var(--tinted-grey-500)]">Every file shows the school, academic year, version and draft/published status.</p>
      <div className="grid gap-2">
        <Select value={format} onValueChange={setFormat}><SelectTrigger data-testid="export-format"><SelectValue /></SelectTrigger>
          <SelectContent><SelectItem value="pdf">PDF (print)</SelectItem><SelectItem value="xlsx">Excel (review)</SelectItem><SelectItem value="csv">CSV (data)</SelectItem></SelectContent></Select>
        <Select value={view} onValueChange={setView}><SelectTrigger data-testid="export-view"><SelectValue /></SelectTrigger>
          <SelectContent><SelectItem value="section">By class / section</SelectItem><SelectItem value="teacher">By teacher</SelectItem><SelectItem value="day">Day-wise matrix (all classes)</SelectItem></SelectContent></Select>
        <Select value={source} onValueChange={setSource}><SelectTrigger data-testid="export-source"><SelectValue /></SelectTrigger>
          <SelectContent>
            <SelectItem value="current">Current published</SelectItem>
            <SelectItem value="draft">Working draft</SelectItem>
            {versions.map((v) => <SelectItem key={v.id} value={v.id}>Version {v.version_no}</SelectItem>)}
          </SelectContent></Select>
      </div>
      <Button onClick={() => (view === "day"
        ? (format === "csv" ? toast.error("Day-wise matrix is available as PDF or Excel") : downloadExport({ academic_year_id: yearId, source }, format === "pdf" ? "/school/timetable/day-pdf" : "/school/timetable/review-workbook"))
        : downloadExport({ academic_year_id: yearId, format, view, source }))} disabled={!yearId} data-testid="btn-export-download">
        <DownloadSimple size={14} className="mr-1" />Download
      </Button>
    </section>
  );
}

export default function VersionsPage() {
  const { years, yearId, setYearId } = useYearPicker();
  const [versions, setVersions] = useState([]);
  const [validation, setValidation] = useState(null);
  const [notes, setNotes] = useState("");
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState(null);
  const load = useCallback(async () => {
    if (!yearId) return;
    try { const { data } = await api.get("/school/timetable/versions", { params: { academic_year_id: yearId } }); setVersions(data); }
    catch (e) { toast.error(formatApiError(e)); }
  }, [yearId]);
  useEffect(() => { load(); setValidation(null); }, [load]);
  const validate = async () => {
    try { const { data } = await api.post("/school/timetable/school/validate", { academic_year_id: yearId }); setValidation(data); }
    catch (e) { toast.error(formatApiError(e)); }
  };
  const publish = async () => {
    try {
      setBusy(true);
      const { data } = await api.post("/school/timetable/school/publish", { academic_year_id: yearId, notes: notes || null });
      const n = data.notifications || {};
      toast.success(`Version ${data.version.version_no} published — ${n.in_app_alerts ?? 0} in-app alert(s) sent`);
      setNotice(n); setNotes(""); setValidation(data.validation); load();
    } catch (e) { toast.error(formatApiError(e)); validate(); } finally { setBusy(false); }
  };
  const restore = async (v) => {
    if (!window.confirm(`Copy version ${v.version_no} back into the working draft? Published timetable stays active until you publish again.`)) return;
    try { await api.post(`/school/timetable/versions/${v.id}/restore`); toast.success(`Version ${v.version_no} restored to draft`); validate(); }
    catch (e) { toast.error(formatApiError(e)); }
  };
  return (
    <div className="space-y-6" data-testid="versions-page">
      <div className="flex flex-wrap items-end justify-between gap-4">
        <div>
          <div className="overline text-[10px]">Timetable</div>
          <h1 className="font-heading text-3xl font-black">Publish & versions</h1>
          <p className="text-xs text-[var(--tinted-grey-500)]">Publishing snapshots the whole school. Daily schedules and proxies always run off the current published version.</p>
        </div>
        <Select value={yearId} onValueChange={setYearId}>
          <SelectTrigger className="w-40" data-testid="versions-year-select"><SelectValue placeholder="Year" /></SelectTrigger>
          <SelectContent>{years.map((y) => <SelectItem key={y.id} value={y.id}>{y.name}</SelectItem>)}</SelectContent>
        </Select>
      </div>
      <div className="grid lg:grid-cols-3 gap-6">
        <section className="lg:col-span-2 border border-[var(--tinted-grey-200)] bg-white p-5 space-y-4" data-testid="publish-panel">
          <div className="flex flex-wrap gap-2 items-center">
            <Button variant="outline" onClick={validate} disabled={!yearId} data-testid="btn-validate-school"><ShieldCheck size={14} className="mr-1" />Validate whole school</Button>
            <Input className="w-64" placeholder="Version note (optional)" value={notes} onChange={(e) => setNotes(e.target.value)} data-testid="input-publish-notes" />
            <Button onClick={publish} disabled={!yearId || busy} data-testid="btn-publish-school"><RocketLaunch size={14} className="mr-1" />Publish whole school</Button>
          </div>
          <Validation v={validation} />
          {notice && (
            <div className="border border-[var(--tinted-grey-200)] p-3 text-xs space-y-1" data-testid="publish-notice-summary">
              <div><b>{notice.in_app_alerts}</b> in-app alert(s) to {notice.recipients} teacher(s)/class teacher(s) whose periods changed ({notice.changed_cells} changed cells).</div>
              <div className="text-amber-800" data-testid="publish-external-note">{notice.note}</div>
            </div>
          )}
        </section>
        <ExportPanel yearId={yearId} versions={versions} />
      </div>
      <section className="border border-[var(--tinted-grey-200)] bg-white p-5" data-testid="versions-list">
        <h2 className="font-heading text-lg font-black mb-2">Version history</h2>
        {versions.length === 0 && <div className="text-xs text-[var(--tinted-grey-500)]">Nothing published school-wide yet.</div>}
        {versions.map((v) => (
          <div key={v.id} className="flex flex-wrap items-center justify-between gap-2 py-2 border-t border-[var(--tinted-grey-200)] text-sm" data-testid={`version-row-${v.version_no}`}>
            <div className="flex items-center gap-3">
              <span className="font-heading font-black">v{v.version_no}</span>
              <StatusPill status={v.is_current ? "published" : "superseded"} testid={`version-status-${v.version_no}`} />
              <span className="text-xs font-mono text-[var(--tinted-grey-500)]">{new Date(v.published_at).toLocaleString()} · {v.section_ids.length} sections</span>
              {v.notes && <span className="text-xs italic">{v.notes}</span>}
            </div>
            <div className="flex gap-2">
              <Button size="sm" variant="ghost" onClick={() => downloadExport({ academic_year_id: yearId, format: "pdf", source: v.id })} data-testid={`btn-version-pdf-${v.version_no}`}><DownloadSimple size={14} /></Button>
              <Button size="sm" variant="outline" onClick={() => restore(v)} data-testid={`btn-version-restore-${v.version_no}`}><ArrowCounterClockwise size={14} className="mr-1" />Restore to draft</Button>
            </div>
          </div>
        ))}
      </section>
    </div>
  );
}
