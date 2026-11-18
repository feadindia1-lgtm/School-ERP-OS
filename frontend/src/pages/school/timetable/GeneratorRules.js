import { useEffect, useState } from "react";
import { api, formatApiError } from "@/lib/api";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { FloppyDisk, Plus, Trash } from "@phosphor-icons/react";

const NONE = "__none";

function SubjectRuleRow({ rule, lk, roomTypes, onChange, onRemove, idx }) {
  return (
    <div className="grid grid-cols-12 gap-2 items-end" data-testid={`subject-rule-${idx}`}>
      <div className="col-span-4">
        <Select value={rule.subject_id || ""} onValueChange={(v) => onChange({ subject_id: v })}>
          <SelectTrigger data-testid={`subject-rule-subject-${idx}`}><SelectValue placeholder="Subject" /></SelectTrigger>
          <SelectContent>{lk.subjects.map((s) => <SelectItem key={s.id} value={s.id}>{s.name}</SelectItem>)}</SelectContent>
        </Select>
      </div>
      <Input className="col-span-3" type="number" min={1} placeholder="Max/day" value={rule.max_per_day || ""}
             onChange={(e) => onChange({ max_per_day: e.target.value ? Number(e.target.value) : null })} data-testid={`subject-rule-max-${idx}`} />
      <div className="col-span-4">
        <Select value={rule.room_type || NONE} onValueChange={(v) => onChange({ room_type: v === NONE ? null : v })}>
          <SelectTrigger data-testid={`subject-rule-room-${idx}`}><SelectValue placeholder="Room type" /></SelectTrigger>
          <SelectContent>
            <SelectItem value={NONE}>Homeroom</SelectItem>
            {roomTypes.map((t) => <SelectItem key={t} value={t}>{t}</SelectItem>)}
          </SelectContent>
        </Select>
      </div>
      <button className="col-span-1 text-[var(--accent-red)] pb-2" onClick={onRemove} data-testid={`subject-rule-remove-${idx}`}><Trash size={16} /></button>
    </div>
  );
}

function TeacherRuleRow({ rule, lk, onChange, onRemove, idx }) {
  return (
    <div className="grid grid-cols-12 gap-2 items-end" data-testid={`teacher-rule-${idx}`}>
      <div className="col-span-4">
        <Select value={rule.teacher_user_id || ""} onValueChange={(v) => onChange({ teacher_user_id: v })}>
          <SelectTrigger data-testid={`teacher-rule-teacher-${idx}`}><SelectValue placeholder="Teacher" /></SelectTrigger>
          <SelectContent>{lk.teachers.map((t) => <SelectItem key={t.id} value={t.id}>{t.full_name}</SelectItem>)}</SelectContent>
        </Select>
      </div>
      <Input className="col-span-2" type="number" min={1} placeholder="Max/day" value={rule.max_per_day || ""}
             onChange={(e) => onChange({ max_per_day: e.target.value ? Number(e.target.value) : null })} data-testid={`teacher-rule-max-${idx}`} />
      <Input className="col-span-5" placeholder="Unavailable e.g. mon-1, fri-5" value={rule._text ?? (rule.unavailable || []).join(", ")}
             onChange={(e) => onChange({ _text: e.target.value })} data-testid={`teacher-rule-unavailable-${idx}`} />
      <button className="col-span-1 text-[var(--accent-red)] pb-2" onClick={onRemove} data-testid={`teacher-rule-remove-${idx}`}><Trash size={16} /></button>
    </div>
  );
}

export function GeneratorRules({ yearId, lk }) {
  const [st, setSt] = useState(null);
  useEffect(() => {
    if (!yearId) return;
    api.get("/school/timetable/generator/settings", { params: { academic_year_id: yearId } })
      .then(({ data }) => setSt(data)).catch((e) => toast.error(formatApiError(e)));
  }, [yearId]);
  if (!st) return null;
  const roomTypes = [...new Set(lk.rooms.map((r) => r.room_type || "classroom"))];
  const setList = (key, i, patch) => setSt((s) => ({ ...s, [key]: s[key].map((r, j) => (j === i ? { ...r, ...patch } : r)) }));
  const save = async () => {
    try {
      const payload = {
        academic_year_id: yearId,
        default_subject_max_per_day: Number(st.default_subject_max_per_day), default_teacher_max_per_day: Number(st.default_teacher_max_per_day),
        subject_rules: st.subject_rules.filter((r) => r.subject_id).map(({ subject_id, max_per_day, room_type }) => ({ subject_id, max_per_day, room_type })),
        teacher_rules: st.teacher_rules.filter((r) => r.teacher_user_id).map((r) => ({
          teacher_user_id: r.teacher_user_id, max_per_day: r.max_per_day,
          unavailable: (r._text ?? (r.unavailable || []).join(",")).split(",").map((x) => x.trim().toLowerCase()).filter(Boolean) })),
      };
      const { data } = await api.put("/school/timetable/generator/settings", payload);
      setSt(data); toast.success("Rules saved");
    } catch (e) { toast.error(formatApiError(e)); }
  };
  return (
    <section className="border border-[var(--tinted-grey-200)] bg-white p-5 space-y-5" data-testid="generator-rules">
      <div>
        <h2 className="font-heading text-lg font-black">Scheduling rules</h2>
        <p className="text-xs text-[var(--tinted-grey-500)]">Lessons per week come from Teacher Assignments (weekly periods). These rules limit where they can go.</p>
      </div>
      <div className="grid sm:grid-cols-2 gap-3 max-w-md">
        <div><Label>Same subject max / day</Label>
          <Input type="number" min={1} value={st.default_subject_max_per_day} onChange={(e) => setSt({ ...st, default_subject_max_per_day: e.target.value })} data-testid="input-default-subject-max" /></div>
        <div><Label>Teacher max periods / day</Label>
          <Input type="number" min={1} value={st.default_teacher_max_per_day} onChange={(e) => setSt({ ...st, default_teacher_max_per_day: e.target.value })} data-testid="input-default-teacher-max" /></div>
      </div>
      <div className="space-y-2">
        <div className="overline text-[10px]">Subject rules</div>
        {st.subject_rules.map((r, i) => <SubjectRuleRow key={i} idx={i} rule={r} lk={lk} roomTypes={roomTypes}
          onChange={(p) => setList("subject_rules", i, p)} onRemove={() => setSt({ ...st, subject_rules: st.subject_rules.filter((_, j) => j !== i) })} />)}
        <Button variant="outline" size="sm" onClick={() => setSt({ ...st, subject_rules: [...st.subject_rules, {}] })} data-testid="btn-add-subject-rule"><Plus size={12} className="mr-1" />Subject rule</Button>
      </div>
      <div className="space-y-2">
        <div className="overline text-[10px]">Teacher rules</div>
        {st.teacher_rules.map((r, i) => <TeacherRuleRow key={i} idx={i} rule={r} lk={lk}
          onChange={(p) => setList("teacher_rules", i, p)} onRemove={() => setSt({ ...st, teacher_rules: st.teacher_rules.filter((_, j) => j !== i) })} />)}
        <Button variant="outline" size="sm" onClick={() => setSt({ ...st, teacher_rules: [...st.teacher_rules, {}] })} data-testid="btn-add-teacher-rule"><Plus size={12} className="mr-1" />Teacher rule</Button>
      </div>
      <div className="flex justify-end"><Button onClick={save} data-testid="btn-save-generator-rules"><FloppyDisk size={14} className="mr-1" />Save rules</Button></div>
    </section>
  );
}
