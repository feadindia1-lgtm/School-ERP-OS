import { useCallback, useEffect, useState } from "react";
import { api } from "@/lib/api";
import { Bell } from "@phosphor-icons/react";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";

export function AlertsBell() {
  const [data, setData] = useState({ unread: 0, items: [] });
  const load = useCallback(() => { api.get("/school/my-alerts").then(({ data }) => setData(data)).catch(() => {}); }, []);
  useEffect(() => { load(); const t = setInterval(load, 60000); return () => clearInterval(t); }, [load]);
  const ack = async (id) => { await api.post(`/school/my-alerts/${id}/ack`).catch(() => {}); load(); };
  return (
    <Popover onOpenChange={(o) => { if (o) load(); }}>
      <PopoverTrigger asChild>
        <button className="relative p-1.5 hover:bg-[var(--tinted-grey-100)] transition-colors" data-testid="alerts-bell">
          <Bell size={18} />
          {data.unread > 0 && <span className="absolute -top-0.5 -right-0.5 bg-[var(--accent-red)] text-white text-[9px] font-mono px-1 rounded-full" data-testid="alerts-unread-count">{data.unread}</span>}
        </button>
      </PopoverTrigger>
      <PopoverContent align="end" className="w-80 p-0" data-testid="alerts-popover">
        <div className="px-3 py-2 overline text-[10px] border-b border-[var(--tinted-grey-200)]">Your alerts</div>
        <div className="max-h-80 overflow-y-auto">
          {data.items.length === 0 && <div className="p-3 text-xs text-[var(--tinted-grey-500)]">Nothing new.</div>}
          {data.items.map((a) => (
            <div key={a.id} className={`px-3 py-2 border-b border-[var(--tinted-grey-200)] text-xs ${a.acknowledged ? "opacity-60" : ""}`} data-testid={`alert-item-${a.id}`}>
              <div className="font-semibold">{a.title}</div>
              <div className="text-[var(--tinted-grey-500)]">{a.message}</div>
              {!a.acknowledged && <button className="text-[10px] underline mt-1" onClick={() => ack(a.id)} data-testid={`alert-ack-${a.id}`}>Mark read</button>}
            </div>
          ))}
        </div>
      </PopoverContent>
    </Popover>
  );
}
