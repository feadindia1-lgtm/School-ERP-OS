import { useCallback, useEffect, useState } from "react";
import { api, formatApiError } from "@/lib/api";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Play, ArrowClockwise, CheckCircle, XCircle, Info, UserPlus } from "@phosphor-icons/react";
import { useAuth } from "@/context/AuthContext";
import { useYearPicker } from "./_shared";
import { useLookups, StatusPill, todayIso } from "./genShared";
import { AbsenceList, ConfirmDialog, CoverTable, UncoveredList, RunHistory } from "./DailyRunParts";

function RunActions({ run, canApprove, act }) {
  const reject = () => { const r = window.prompt("Reason for rejecting this proxy schedule?"); if (r && r.trim().length >= 3) act("reject", { reason: r }); };
  return (
    <div className="flex flex-wrap gap-2">
      <Button variant="outline" onClick={() => act("retry")} data-testid="btn-run-retry"><ArrowClockwise size={14} className="mr-1" />Retry / refresh</Button>
      {canApprove && run.status === "awaiting_approval" && <Button onClick={() => act("approve", {})} data-testid="btn-run-approve"><CheckCircle size={14} className="mr-1" />Approve & apply</Button>}
      {canApprove && ["awaiting_approval", "needs_review"].includes(run.status) && <Button variant="outline" onClick={reject} data-testid="btn-run-reject"><XCircle size={14} className="mr-1" />Reject</Button>}
    </div>
  );
}

function AddAbsence({ teachers, onAdd }) {
  const [tu, setTu] = useState("");
  const [reason, setReason] = useState("");
  return (
    <div className="flex flex-wrap gap-2 items-center" data-testid="add-absence">
      <Select value={tu} onValueChange={setTu}><SelectTrigger className="w-48 h-8" data-testid="add-absence-teacher"><SelectValue placeholder="Teacher" /></SelectTrigger>
        <SelectContent>{teachers.map((t) => <SelectItem key={t.id} value={t.id}>{t.full_name}</SelectItem>)}</SelectContent></Select>
      <Input className="w-56 h-8" placeholder="Reason" value={reason} onChange={(e) => setReason(e.target.value)} data-testid="add-absence-reason" />
      <Button size="sm" disabled={!tu || reason.trim().length < 3} onClick={() => { onAdd(tu, reason); setReason(""); }} data-testid="btn-add-absence"><UserPlus size={12} className="mr-1" />Record absence</Button>
    </div>
  );
}

export default function DailyRunsPage() {
  const { user } = useAuth();
  const { years, yearId, setYearId } = useYearPicker();
  const lk = useLookups(yearId);
  const [date, setDate] = useState(todayIso());
  const [run, setRun] = useState(null);
  const [confirm, setConfirm] = useState(null);
  const [busy, setBusy] = useState(false);
  const canManage = !!user?.permissions?.includes("proxy.manage");
  const canApprove = !!user?.permissions?.includes("proxy.approve");
  const editable = canManage && run && ["needs_review", "awaiting_approval", "applied", "no_action"].includes(run.status);
  const unavailableIds = new Set((run?.absences || []).filter((a) => a.state !== "dismissed").map((a) => a.teacher_user_id));
  const freeTeachers = lk.teachers.filter((t) => t.status === "active" && !unavailableIds.has(t.id));
  const load = useCallback(async () => {
    try { const { data } = await api.get("/school/proxy/runs/by-date", { params: { date } }); setRun(data); } catch (e) { toast.error(formatApiError(e)); }
  }, [date]);
  useEffect(() => { load(); }, [load]);
  const call = async (fn) => { try { setBusy(true); const { data } = await fn(); setRun(data); } catch (e) { toast.error(formatApiError(e)); load(); } finally { setBusy(false); } };
  const runNow = () => call(() => api.post("/school/proxy/runs", { date, academic_year_id: yearId || null }));
  const act = (a, body) => call(() => api.post(`/school/proxy/runs/${run.id}/${a}`, body));
  const sub = (path, body) => call(() => api.post(`/school/proxy/runs/${run.id}/${path}`, body));
  return (
    <div className="space-y-6" data-testid="daily-runs-page">
      <div className="flex flex-wrap items-end justify-between gap-4">
        <div>
          <div className="overline text-[10px]">Timetable</div>
          <h1 className="font-heading text-3xl font-black">Daily proxy run</h1>
          <p className="text-xs text-[var(--tinted-grey-500)] max-w-xl">Runs automatically after your attendance cutoff on working days. Missing attendance is flagged — never treated as an absence. The published timetable stays active until the plan is approved.</p>
        </div>
        <div className="flex flex-wrap gap-2 items-center">
          <Select value={yearId} onValueChange={setYearId}><SelectTrigger className="w-36" data-testid="daily-run-year"><SelectValue placeholder="Year" /></SelectTrigger>
            <SelectContent>{years.map((y) => <SelectItem key={y.id} value={y.id}>{y.name}</SelectItem>)}</SelectContent></Select>
          <Input type="date" className="w-40" value={date} onChange={(e) => setDate(e.target.value)} data-testid="daily-run-date" />
          {canManage && <Button onClick={runNow} disabled={busy} data-testid="btn-run-now"><Play size={14} className="mr-1" />Run now</Button>}
        </div>
      </div>
      {!run && <div className="border border-dashed border-[var(--tinted-grey-300)] p-8 text-sm text-[var(--tinted-grey-500)]" data-testid="daily-run-empty">No proxy run for {date} yet.</div>}
      {run && (
        <section className="border border-[var(--tinted-grey-200)] bg-white p-5 space-y-5" data-testid="daily-run-panel">
          <div className="flex flex-wrap items-center justify-between gap-3">
            <div className="flex items-center gap-3">
              <StatusPill status={run.status} testid="daily-run-status" />
              <span className="text-xs font-mono text-[var(--tinted-grey-500)]" data-testid="daily-run-meta">{run.trigger} · rev {run.revision} · attendance {run.attendance_state} · {run.timezone}{run.apply_mode ? ` · applied ${run.apply_mode}` : ""}</span>
            </div>
            {canManage && <RunActions run={run} canApprove={canApprove} act={act} />}
          </div>
          {run.status === "rejected" && <div className="text-xs text-[var(--accent-red)]" data-testid="daily-run-rejected-note">This plan was rejected — the published timetable stays as is. Use Retry to build a fresh plan.</div>}
          {run.skip_reason && <div className="text-sm" data-testid="daily-run-skip-reason">Skipped: {run.skip_reason}</div>}
          {run.issues?.map((i, k) => <div key={k} className="text-xs flex gap-1 text-amber-800" data-testid={`daily-run-issue-${i.code}`}><Info size={12} className="mt-0.5 shrink-0" />{i.message}</div>)}
          {run.status !== "skipped" && <>
            <div className="space-y-2"><h2 className="font-heading text-lg font-black">Absences</h2>
              <AbsenceList absences={run.absences} canManage={editable} onConfirm={(a, decision) => setConfirm({ ...a, decision })} />
              {editable && <AddAbsence teachers={lk.teachers} onAdd={(tu, reason) => sub("absences", { teacher_user_id: tu, reason })} />}
            </div>
            <div className="space-y-2"><h2 className="font-heading text-lg font-black">Cover plan</h2>
              <CoverTable rows={run.assignments} teachers={freeTeachers} canManage={editable} onOverride={(key, tu) => sub(`assignments/${encodeURIComponent(key)}/override`, { substitute_teacher_user_id: tu })} />
              <UncoveredList rows={run.uncovered} teachers={freeTeachers} canManage={editable}
                onDecide={(key, decision) => sub(`uncovered/${encodeURIComponent(key)}/decide`, { decision })}
                onOverride={(key, tu) => sub(`assignments/${encodeURIComponent(key)}/override`, { substitute_teacher_user_id: tu })} />
              {!run.assignments.length && !run.uncovered.length && <div className="text-xs text-[var(--tinted-grey-500)]">No periods need cover.</div>}
            </div>
          </>}
          <div><div className="overline text-[10px] mb-1">History</div><RunHistory history={run.history || []} /></div>
        </section>
      )}
      <ConfirmDialog key={confirm ? `${confirm.teacher_user_id}-${confirm.decision}` : "none"} target={confirm} onClose={() => setConfirm(null)}
        onSubmit={(reason) => { const c = confirm; setConfirm(null); sub(`absences/${c.teacher_user_id}/confirm`, { decision: c.decision, reason }); }} />
    </div>
  );
}
