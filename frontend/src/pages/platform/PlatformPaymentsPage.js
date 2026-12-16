import { useCallback, useEffect, useState } from "react";
import { api, formatApiError } from "@/lib/api";
import { toast } from "sonner";
import { Switch } from "@/components/ui/switch";

export default function PlatformPaymentsPage() {
  const [d, setD] = useState(null);
  const load = useCallback(async () => { try { setD((await api.get("/platform/payment-providers")).data); } catch (e) { toast.error(formatApiError(e)); } }, []);
  useEffect(() => { load(); }, [load]);
  const toggle = async (code, enabled) => {
    try { await api.put(`/platform/payment-providers/${code}`, { enabled }); toast.success("Saved"); load(); } catch (e) { toast.error(formatApiError(e)); }
  };
  return (
    <div className="p-6 md:p-10 space-y-6 max-w-3xl" data-testid="platform-payments-page">
      <div>
        <div className="overline text-[10px]">Platform</div>
        <h1 className="font-heading text-3xl font-black">Payment providers</h1>
        <p className="text-xs text-[var(--tinted-grey-500)]">Only providers with a tested adapter are listed. Each school connects its own merchant account; disabling a provider blocks new payment links but keeps history, refunds and reconciliation working.</p>
      </div>
      {d && (
        <div className="border border-[var(--tinted-grey-200)] bg-white">
          {d.providers.map((p) => (
            <div key={p.code} className="flex items-center justify-between p-4 border-b text-sm" data-testid={`platform-provider-${p.code}`}>
              <span><b>{p.label}</b> <span className="text-xs text-[var(--tinted-grey-500)]">· {p.currencies.join(", ")}</span></span>
              <Switch checked={p.enabled} onCheckedChange={(v) => toggle(p.code, v)} data-testid={`platform-provider-toggle-${p.code}`} />
            </div>
          ))}
          <div className="p-4 text-xs" data-testid="platform-live-status">Live mode on this deployment: <b>{d.live_available ? "enabled" : "disabled (sandbox only)"}</b></div>
        </div>
      )}
    </div>
  );
}
