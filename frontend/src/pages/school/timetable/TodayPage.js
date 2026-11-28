import { useEffect, useState } from "react";
import { api, formatApiError } from "@/lib/api";
import { toast } from "sonner";
import { Input } from "@/components/ui/input";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { UserSwitch } from "@phosphor-icons/react";
import { useAuth } from "@/context/AuthContext";
import { useYearPicker } from "./_shared";
import { useLookups, StatusPill, todayIso } from "./genShared";

const DECISION_LABEL = { free_period: "Supervised free period", merge: "Merged class", cancel: "Period cancelled" };

function DayRow({ r, mine }) {
  const covered = !!r.substitute_name;
  return (
    <tr className={`border-t border-[var(--tinted-grey-200)] ${r.kind === "proxy_duty" || covered ? "bg-[var(--klein)]/5" : ""}`} data-testid={`daily-row-${r.section_id}-${r.period_no}-${r.kind}`}>
      <td className="p-2 font-mono whitespace-nowrap">{r.period_label || `P${r.period_no}`}<div className="text-[10px] text-[var(--tinted-grey-500)]">{r.start_time}–{r.end_time}</div></td>
      <td className="p-2">{r.section_name}</td>
      <td className="p-2">{r.subject_name || "—"}</td>
      <td className="p-2">
        {covered ? <><span className="line-through text-[var(--tinted-grey-500)]">{r.teacher_name}</span>
          <div className="flex items-center gap-1 font-semibold text-[var(--klein)]" data-testid={`daily-sub-${r.section_id}-${r.period_no}`}><UserSwitch size={12} />{r.substitute_name}</div></> : r.teacher_name}
        {r.kind === "proxy_duty" && <div className="text-[10px] font-mono uppercase text-[var(--klein)]">{mine ? "your proxy duty" : "proxy duty"}</div>}
        {r.period_decision && <div className="text-[10px] text-amber-700">{DECISION_LABEL[r.period_decision]}</div>}
      </td>
      <td className="p-2 font-mono text-[10px]">{r.room || ""}</td>
    </tr>
  );
}

export default function TodayPage() {
  const { user } = useAuth();
  const { years, yearId, setYearId } = useYearPicker();
  const lk = useLookups(yearId);
  const isTeacher = ["teacher", "class_teacher"].includes(user?.role);
  const [date, setDate] = useState(todayIso());
  const [scope, setScope] = useState(isTeacher ? "mine" : "all");
  const [day, setDay] = useState(null);
  useEffect(() => {
    if (!yearId) return;
    const params = { date, academic_year_id: yearId };
    if (scope === "mine") params.mine = true;
    else if (scope.startsWith("sec:")) params.section_id = scope.slice(4);
    else if (scope.startsWith("t:")) params.teacher_user_id = scope.slice(2);
    api.get("/school/timetable/daily", { params }).then(({ data }) => setDay(data)).catch((e) => toast.error(formatApiError(e)));
  }, [yearId, date, scope]);
  return (
    <div className="space-y-6" data-testid="today-page">
      <div className="flex flex-wrap items-end justify-between gap-4">
        <div>
          <div className="overline text-[10px]">Timetable</div>
          <h1 className="font-heading text-3xl font-black">Daily schedule</h1>
          <p className="text-xs text-[var(--tinted-grey-500)]">The published timetable with approved proxies applied.</p>
        </div>
        <div className="flex flex-wrap gap-2">
          <Select value={yearId} onValueChange={setYearId}><SelectTrigger className="w-32" data-testid="today-year"><SelectValue placeholder="Year" /></SelectTrigger>
            <SelectContent>{years.map((y) => <SelectItem key={y.id} value={y.id}>{y.name}</SelectItem>)}</SelectContent></Select>
          <Input type="date" className="w-40" value={date} onChange={(e) => setDate(e.target.value)} data-testid="today-date" />
          <Select value={scope} onValueChange={setScope}><SelectTrigger className="w-52" data-testid="today-scope"><SelectValue /></SelectTrigger>
            <SelectContent>
              <SelectItem value="mine">My day</SelectItem>
              {!isTeacher && <SelectItem value="all">Whole school</SelectItem>}
              {lk.sections.map((s) => <SelectItem key={s.id} value={`sec:${s.id}`}>{lk.sectionName(s.id)}</SelectItem>)}
              {!isTeacher && lk.teachers.map((t) => <SelectItem key={t.id} value={`t:${t.id}`}>{t.full_name}</SelectItem>)}
            </SelectContent></Select>
        </div>
      </div>
      {day && (
        <section className="border border-[var(--tinted-grey-200)] bg-white p-5 space-y-3" data-testid="today-panel">
          <div className="flex flex-wrap items-center gap-3 text-xs font-mono text-[var(--tinted-grey-500)]">
            <span data-testid="today-version">{day.version_no ? `Published v${day.version_no}` : "No school-wide version yet — showing live timetable"}</span>
            {day.run && <span className="flex items-center gap-1">Proxy run <StatusPill status={day.run.status} testid="today-run-status" /></span>}
          </div>
          {day.non_working_reason && <div className="text-sm" data-testid="today-non-working">{day.non_working_reason} — no classes scheduled.</div>}
          {!day.non_working_reason && day.half_day_last_period && <div className="text-xs font-semibold text-amber-700" data-testid="today-half-day">Half day — lessons end after {day.half_day_last_label || `period ${day.half_day_last_period}`}.</div>}
          {!day.non_working_reason && day.half_day_not_configured && <div className="text-xs font-semibold text-[var(--accent-red)]" data-testid="today-half-day-unset">Half day with no last period set — no lessons are scheduled until it is configured in School calendar.</div>}
          {!day.non_working_reason && (day.rows.length ? (
            <div className="overflow-x-auto"><table className="w-full text-xs">
              <thead><tr className="text-left overline text-[9px]"><th className="p-2">Period</th><th className="p-2">Class</th><th className="p-2">Subject</th><th className="p-2">Teacher</th><th className="p-2">Room</th></tr></thead>
              <tbody>{day.rows.map((r) => <DayRow key={`${r.section_id}-${r.period_no}-${r.kind}`} r={r} mine={scope === "mine"} />)}</tbody>
            </table></div>
          ) : <div className="text-xs text-[var(--tinted-grey-500)]" data-testid="today-empty">Nothing scheduled.</div>)}
        </section>
      )}
    </div>
  );
}
