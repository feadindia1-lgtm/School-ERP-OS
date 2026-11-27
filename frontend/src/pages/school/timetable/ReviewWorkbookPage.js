import { useCallback, useEffect, useRef, useState } from "react";
import { api, formatApiError } from "@/lib/api";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { DownloadSimple, UploadSimple, FilePdf, CircleNotch } from "@phosphor-icons/react";
import { useYearPicker } from "./_shared";
import { downloadExport } from "./genShared";
import { ReviewPreview } from "./ReviewPreview";
import { useAuth } from "@/context/AuthContext";

export default function ReviewWorkbookPage() {
  const { user } = useAuth();
  if (!user?.permissions?.includes("timetable.manage")) {
    return <div className="border border-dashed border-[var(--tinted-grey-300)] p-8 text-sm" data-testid="review-no-permission">Excel review is for timetable in-charges. Ask an administrator for timetable management access.</div>;
  }
  return <ReviewWorkbook />;
}

function ReviewWorkbook() {
  const { years, yearId, setYearId } = useYearPicker();
  const [versions, setVersions] = useState([]);
  const [source, setSource] = useState("draft");
  const [imp, setImp] = useState(null);
  const [history, setHistory] = useState([]);
  const [busy, setBusy] = useState(false);
  const fileRef = useRef(null);
  const load = useCallback(async () => {
    if (!yearId) return;
    try {
      const [v, h] = await Promise.all([api.get("/school/timetable/versions", { params: { academic_year_id: yearId } }),
        api.get("/school/timetable/review-workbook/imports", { params: { academic_year_id: yearId } })]);
      setVersions(v.data); setHistory(h.data);
    } catch (e) { toast.error(formatApiError(e)); }
  }, [yearId]);
  useEffect(() => { load(); setImp(null); }, [load]);
  const upload = async (file) => {
    if (!file) return;
    const fd = new FormData(); fd.append("file", file);
    try {
      setBusy(true);
      const { data } = await api.post("/school/timetable/review-workbook/upload", fd, { params: { academic_year_id: yearId }, headers: { "Content-Type": "multipart/form-data" } });
      setImp(data); load();
    } catch (e) { toast.error(formatApiError(e)); setImp(null); load(); } finally { setBusy(false); if (fileRef.current) fileRef.current.value = ""; }
  };
  const open = async (id) => { try { const { data } = await api.get(`/school/timetable/review-workbook/imports/${id}`); setImp(data); } catch (e) { toast.error(formatApiError(e)); } };
  return (
    <div className="space-y-6" data-testid="review-workbook-page">
      <div className="flex flex-wrap items-end justify-between gap-4">
        <div>
          <div className="overline text-[10px]">Timetable</div>
          <h1 className="font-heading text-3xl font-black">Excel review</h1>
          <p className="text-xs text-[var(--tinted-grey-500)] max-w-2xl">Download the whole school as one workbook (a sheet per day, classes across, periods down), edit lessons with each cell's dropdown, then upload it here. You'll see every change and any clashes before anything is saved. Uploading never publishes.</p>
        </div>
        <Select value={yearId} onValueChange={setYearId}><SelectTrigger className="w-36" data-testid="review-year"><SelectValue placeholder="Year" /></SelectTrigger>
          <SelectContent>{years.map((y) => <SelectItem key={y.id} value={y.id}>{y.name}</SelectItem>)}</SelectContent></Select>
      </div>
      <div className="grid md:grid-cols-2 gap-6">
        <section className="border border-[var(--tinted-grey-200)] bg-white p-5 space-y-3" data-testid="review-download-panel">
          <h2 className="font-heading text-lg font-black">1 · Download</h2>
          <Select value={source} onValueChange={setSource}><SelectTrigger data-testid="review-source"><SelectValue /></SelectTrigger>
            <SelectContent>
              <SelectItem value="draft">Working draft</SelectItem>
              {versions.map((v) => <SelectItem key={v.id} value={v.id}>Version {v.version_no}{v.is_current ? " (published)" : ""}</SelectItem>)}
            </SelectContent></Select>
          <div className="flex flex-wrap gap-2">
            <Button onClick={() => downloadExport({ academic_year_id: yearId, source }, "/school/timetable/review-workbook")} disabled={!yearId} data-testid="btn-review-download"><DownloadSimple size={14} className="mr-1" />Review workbook (.xlsx)</Button>
            <Button variant="outline" onClick={() => downloadExport({ academic_year_id: yearId, source }, "/school/timetable/day-pdf")} disabled={!yearId} data-testid="btn-review-day-pdf"><FilePdf size={14} className="mr-1" />Day-wise PDF</Button>
          </div>
          <p className="text-[11px] text-[var(--tinted-grey-500)]">Pick FREE (intended free period) or UNASSIGNED (a gap) to remove a lesson. Blank cells are treated as unchanged. Don't rename sheets or insert rows/columns.</p>
        </section>
        <section className="border border-[var(--tinted-grey-200)] bg-white p-5 space-y-3" data-testid="review-upload-panel">
          <h2 className="font-heading text-lg font-black">2 · Upload reviewed workbook</h2>
          <input ref={fileRef} type="file" accept=".xlsx,application/vnd.openxmlformats-officedocument.spreadsheetml.sheet" className="hidden" onChange={(e) => upload(e.target.files?.[0])} data-testid="review-file-input" />
          <Button onClick={() => fileRef.current?.click()} disabled={!yearId || busy} data-testid="btn-review-upload">
            {busy ? <CircleNotch size={14} className="mr-1 animate-spin" /> : <UploadSimple size={14} className="mr-1" />}Choose .xlsx (max 5 MB)
          </Button>
          <p className="text-[11px] text-[var(--tinted-grey-500)]">The workbook must come from this school and match the current timetable. If the timetable changed after you downloaded it, the upload is rejected so newer edits are never overwritten.</p>
        </section>
      </div>
      {imp && <ReviewPreview key={imp.id + imp.status} imp={imp} onApplied={(d) => { setImp(d); load(); }} />}
      <section className="border border-[var(--tinted-grey-200)] bg-white p-5" data-testid="review-history">
        <h2 className="font-heading text-lg font-black mb-2">Upload history</h2>
        {history.length === 0 && <div className="text-xs text-[var(--tinted-grey-500)]">No uploads yet.</div>}
        {history.map((h) => (
          <button key={h.id} onClick={() => open(h.id)} className="w-full text-left flex flex-wrap justify-between gap-2 py-2 border-t border-[var(--tinted-grey-200)] text-xs hover:bg-[var(--tinted-grey-100)] transition-colors" data-testid={`review-history-${h.id}`}>
            <span className="font-mono">{new Date(h.created_at).toLocaleString()} · {h.filename} · {h.uploaded_by_name}</span>
            <span className="font-mono uppercase">{h.summary?.total ?? 0} changes · {h.validation?.ok ? (h.partial ? "partial" : "valid") : "blocked"} · {h.status}</span>
          </button>
        ))}
      </section>
    </div>
  );
}
