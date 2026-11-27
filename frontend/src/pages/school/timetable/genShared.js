import { useEffect, useState } from "react";
import { api, formatApiError } from "@/lib/api";
import { toast } from "sonner";

export const RUN_TONE = {
  complete: "bg-emerald-100 text-emerald-800",
  partial: "bg-amber-100 text-amber-800",
  no_demands: "bg-[var(--tinted-grey-100)] text-[var(--tinted-grey-500)]",
  needs_review: "bg-amber-100 text-amber-800",
  awaiting_approval: "bg-[var(--klein)] text-white",
  applied: "bg-emerald-100 text-emerald-800",
  skipped: "bg-[var(--tinted-grey-100)] text-[var(--tinted-grey-500)]",
  no_action: "bg-[var(--tinted-grey-100)] text-[var(--tinted-grey-500)]",
  rejected: "bg-[var(--accent-red)]/10 text-[var(--accent-red)]",
  failed: "bg-[var(--accent-red)]/10 text-[var(--accent-red)]",
  published: "bg-emerald-100 text-emerald-800",
  superseded: "bg-[var(--tinted-grey-100)] text-[var(--tinted-grey-500)]",
};

export const RUN_LABEL = {
  complete: "Complete", partial: "Partial — gaps", no_demands: "Nothing to schedule",
  needs_review: "Needs review", awaiting_approval: "Awaiting approval", applied: "Applied",
  skipped: "Skipped", no_action: "Nothing to cover", rejected: "Rejected", failed: "Failed — retry",
  published: "Published", superseded: "Superseded",
};

export function StatusPill({ status, testid }) {
  return (
    <span data-testid={testid} className={`inline-block px-2 py-0.5 text-[10px] font-mono uppercase tracking-wide ${RUN_TONE[status] || ""}`}>
      {RUN_LABEL[status] || status}
    </span>
  );
}

export function useLookups(yearId) {
  const [lk, setLk] = useState({ subjects: [], teachers: [], rooms: [], sections: [], classes: [] });
  useEffect(() => {
    if (!yearId) return;
    Promise.all([
      api.get("/school/academic/subjects"), api.get("/school/timetable/teachers"), api.get("/school/academic/rooms"),
      api.get("/school/academic/sections", { params: { academic_year_id: yearId } }),
      api.get("/school/academic/classes", { params: { academic_year_id: yearId } }),
    ]).then(([s, t, r, sec, c]) => setLk({ subjects: s.data, teachers: t.data, rooms: r.data, sections: sec.data, classes: c.data }))
      .catch((e) => toast.error(formatApiError(e)));
  }, [yearId]);
  const cls = Object.fromEntries(lk.classes.map((c) => [c.id, c.name]));
  const sectionName = (id) => { const s = lk.sections.find((x) => x.id === id); return s ? `${cls[s.class_id] || ""} - ${s.name}` : id; };
  const name = (list, id, key = "name") => (lk[list].find((x) => x.id === id) || {})[key] || "";
  return { ...lk, sectionName, subjectName: (id) => name("subjects", id), teacherName: (id) => name("teachers", id, "full_name"),
           roomName: (id) => name("rooms", id, "code") };
}

export async function downloadExport(params, path = "/school/timetable/export") {
  try {
    const res = await api.get(path, { params, responseType: "blob" });
    const cd = res.headers["content-disposition"] || "";
    const fname = (cd.match(/filename="([^"]+)"/) || [])[1] || `timetable.${params.format}`;
    const url = URL.createObjectURL(res.data);
    const a = document.createElement("a"); a.href = url; a.download = fname; a.click();
    URL.revokeObjectURL(url);
  } catch (e) {
    const text = e?.response?.data instanceof Blob ? await e.response.data.text() : null;
    toast.error(text ? (JSON.parse(text)?.error?.message || JSON.parse(text)?.detail || "Export failed") : formatApiError(e));
  }
}

export const todayIso = () => new Date().toISOString().slice(0, 10);
