import { useState } from "react";
import { Button } from "@/components/ui/button";
import { Textarea } from "@/components/ui/textarea";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Dialog, DialogContent, DialogHeader, DialogTitle, DialogFooter } from "@/components/ui/dialog";
import { UserCheck, UserMinus, Warning } from "@phosphor-icons/react";

const ABS_TONE = { confirmed: "text-[var(--accent-red)]", needs_confirmation: "text-amber-700", dismissed: "text-emerald-700" };
const ABS_LABEL = { confirmed: "Absent (confirmed)", needs_confirmation: "Needs confirmation", dismissed: "Present (confirmed)" };

export function ConfirmDialog({ target, onClose, onSubmit }) {
  const [reason, setReason] = useState("");
  if (!target) return null;
  return (
    <Dialog open onOpenChange={onClose}>
      <DialogContent data-testid="confirm-absence-dialog">
        <DialogHeader><DialogTitle>{target.decision === "absent" ? "Confirm absent" : "Mark as present"} — {target.name}</DialogTitle></DialogHeader>
        <Textarea placeholder="Reason (required, saved in the audit log)" value={reason} onChange={(e) => setReason(e.target.value)} data-testid="input-confirm-reason" />
        <DialogFooter><Button disabled={reason.trim().length < 3} onClick={() => onSubmit(reason)} data-testid="btn-submit-confirm-absence">Save</Button></DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

export function AbsenceList({ absences, canManage, onConfirm }) {
  if (!absences.length) return <div className="text-xs text-[var(--tinted-grey-500)]">No absences detected.</div>;
  return (
    <div className="space-y-2" data-testid="run-absences">
      {absences.map((a) => (
        <div key={a.teacher_user_id} className="flex flex-wrap items-start justify-between gap-2 border-t border-[var(--tinted-grey-200)] pt-2" data-testid={`absence-${a.teacher_user_id}`}>
          <div className="text-sm">
            <div className="font-semibold">{a.name} <span className="font-mono text-[10px] text-[var(--tinted-grey-500)]">{a.periods_today ?? 0} period(s) today</span></div>
            <div className={`text-xs ${ABS_TONE[a.state]}`} data-testid={`absence-state-${a.teacher_user_id}`}>{ABS_LABEL[a.state]} · {a.reason}</div>
            {a.confirmed_at && (
              <div className="text-[11px] text-[var(--tinted-grey-500)]" data-testid={`absence-confirmed-by-${a.teacher_user_id}`}>
                Confirmed by {a.confirmed_by_name || "—"} · {String(a.confirmed_at).slice(0, 16).replace("T", " ")}{a.confirm_reason ? ` · “${a.confirm_reason}”` : ""}
              </div>
            )}
          </div>
          {canManage && (
            <div className="flex gap-1">
              {a.state !== "confirmed" && <Button size="sm" variant="outline" onClick={() => onConfirm(a, "absent")} data-testid={`btn-confirm-absent-${a.teacher_user_id}`}><UserMinus size={12} className="mr-1" />Absent</Button>}
              {a.state !== "dismissed" && <Button size="sm" variant="outline" onClick={() => onConfirm(a, "present")} data-testid={`btn-confirm-present-${a.teacher_user_id}`}><UserCheck size={12} className="mr-1" />Present</Button>}
            </div>
          )}
        </div>
      ))}
    </div>
  );
}

const COVER_TONE = { proposed: "text-[var(--klein)]", applied: "text-emerald-700", existing: "text-[var(--tinted-grey-500)]" };

export function CoverTable({ rows, teachers, canManage, onOverride }) {
  if (!rows.length) return null;
  return (
    <div className="overflow-x-auto" data-testid="run-assignments">
      <table className="w-full text-xs">
        <thead><tr className="text-left overline text-[9px]"><th className="p-2">Period</th><th className="p-2">Class</th><th className="p-2">Subject</th><th className="p-2">Absent</th><th className="p-2">Substitute</th><th className="p-2">State</th></tr></thead>
        <tbody>{rows.map((a) => (
          <tr key={a.key} className="border-t border-[var(--tinted-grey-200)]" data-testid={`cover-row-${a.key}`}>
            <td className="p-2 font-mono">P{a.period_no}</td><td className="p-2">{a.section_name}</td><td className="p-2">{a.subject_name || "—"}</td>
            <td className="p-2">{a.original_teacher_name}</td>
            <td className="p-2">
              {canManage && a.state === "proposed" ? (
                <Select value={a.substitute_teacher_user_id} onValueChange={(v) => onOverride(a.key, v)}>
                  <SelectTrigger className="h-8 w-44" data-testid={`cover-override-${a.key}`}><SelectValue /></SelectTrigger>
                  <SelectContent>{[{ id: a.substitute_teacher_user_id, full_name: a.substitute_name }, ...teachers.filter((t) => t.id !== a.original_teacher_user_id && t.id !== a.substitute_teacher_user_id)].map((t) => <SelectItem key={t.id} value={t.id}>{t.full_name}{(a.alternatives || []).some((x) => x.teacher_user_id === t.id) ? " ★" : ""}</SelectItem>)}</SelectContent>
                </Select>
              ) : <span data-testid={`cover-substitute-${a.key}`}>{a.substitute_name}</span>}
              {a.rank_score != null && <div className="text-[10px] font-mono text-[var(--tinted-grey-500)]">score {a.rank_score}</div>}
            </td>
            <td className={`p-2 font-mono uppercase text-[10px] ${COVER_TONE[a.state] || ""}`}>{a.state}{a.overridden ? " · manual" : ""}</td>
          </tr>))}</tbody>
      </table>
    </div>
  );
}

const DECISIONS = [["free_period", "Supervised free period"], ["merge", "Merge with another class"], ["cancel", "Cancel the period"]];

export function UncoveredList({ rows, teachers, canManage, onDecide, onOverride }) {
  if (!rows.length) return null;
  return (
    <div className="border border-amber-300 bg-amber-50 p-3 space-y-2" data-testid="run-uncovered">
      <div className="text-sm font-semibold text-amber-900 flex items-center gap-1"><Warning size={14} />Periods without an eligible substitute</div>
      {rows.map((u) => (
        <div key={u.key} className="flex flex-wrap items-center justify-between gap-2 text-xs border-t border-amber-200 pt-2" data-testid={`uncovered-${u.key}`}>
          <div><b>P{u.period_no} · {u.section_name}</b> · {u.subject_name} · {u.original_teacher_name}
            <div className="text-amber-900">{u.decision ? `Decision: ${DECISIONS.find((d) => d[0] === u.decision)?.[1]} — ${u.decision_by_name || ""}` : u.reason}</div></div>
          {canManage && (
            <div className="flex flex-wrap gap-1">
              {DECISIONS.map(([k, l]) => <Button key={k} size="sm" variant={u.decision === k ? "default" : "outline"} onClick={() => onDecide(u.key, k)} data-testid={`btn-decide-${k}-${u.key}`}>{l}</Button>)}
              <Select onValueChange={(v) => onOverride(u.key, v)}>
                <SelectTrigger className="h-8 w-40" data-testid={`uncovered-assign-${u.key}`}><SelectValue placeholder="Assign teacher…" /></SelectTrigger>
                <SelectContent>{teachers.filter((t) => t.id !== u.original_teacher_user_id).map((t) => <SelectItem key={t.id} value={t.id}>{t.full_name}</SelectItem>)}</SelectContent>
              </Select>
            </div>
          )}
        </div>
      ))}
    </div>
  );
}

export function RunHistory({ history }) {
  return (
    <div className="space-y-1 text-[11px] font-mono text-[var(--tinted-grey-500)]" data-testid="run-history">
      {[...history].reverse().map((h, i) => (
        <div key={i}>{String(h.at).slice(0, 19).replace("T", " ")} · {h.action}{h.trigger ? ` (${h.trigger})` : ""} · {h.by_name || "—"} → {h.status}{h.note ? ` · ${h.note}` : ""}</div>
      ))}
    </div>
  );
}
