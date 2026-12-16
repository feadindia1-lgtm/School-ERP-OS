import { useCallback, useEffect, useState } from "react";
import { api, formatApiError } from "@/lib/api";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Dialog, DialogContent, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Panel, Pill, newKey } from "./feeShared";

const PAY = "/school/payments";
const payLink = (o) => `${window.location.origin}/pay/${o.pay_token}`;

function NewOrderDialog({ ctx, sid, open, status, outstanding, onClose, onCreated }) {
  const [amount, setAmount] = useState("");
  const [busy, setBusy] = useState(false);
  const [key, setKey] = useState(newKey());
  useEffect(() => { if (open) { setAmount(""); setKey(newKey()); } }, [open]);
  const submit = async () => {
    setBusy(true);
    try {
      const body = { student_id: sid, academic_year_id: ctx.yearId, idempotency_key: key };
      if (amount.trim()) body.amount = ctx.toMinor(amount);
      const { data } = await api.post(`${PAY}/orders`, body);
      toast.success("Payment link created"); onCreated(data); onClose();
    } catch (e) { toast.error(formatApiError(e)); } finally { setBusy(false); }
  };
  return (
    <Dialog open={open} onOpenChange={(o) => { if (!o) onClose(); }}>
      <DialogContent data-testid="online-order-dialog">
        <DialogHeader><DialogTitle>Create online payment link</DialogTitle></DialogHeader>
        <p className="text-xs text-[var(--tinted-grey-500)]">The amount comes from this student's open demands ({ctx.fmt(outstanding)} outstanding). The family pays on the school's own {status.provider} account ({status.mode}). Dues are marked paid only after the gateway confirms the payment.</p>
        {status.allow_partial && (
          <div className="space-y-1">
            <Label className="overline text-[9px]">Amount (leave empty for the full outstanding)</Label>
            <Input value={amount} onChange={(e) => setAmount(e.target.value)} placeholder={ctx.fmt(outstanding)} data-testid="online-order-amount" />
          </div>
        )}
        <DialogFooter><Button onClick={submit} disabled={busy} data-testid="online-order-submit">{busy ? "Creating…" : "Create link"}</Button></DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

function OrderRow({ o, ctx, onChange }) {
  const act = async (fn, ok) => { try { await fn(); toast.success(ok); onChange(); } catch (e) { toast.error(formatApiError(e)); } };
  const live = ["created", "pending", "failed"].includes(o.status);
  const copy = () => navigator.clipboard?.writeText(payLink(o)).then(() => toast.success("Link copied"), () => toast.error("Copy failed"));
  return (
    <div className="flex flex-wrap items-center justify-between gap-2 border-t py-2 text-xs" data-testid={`online-order-${o.id}`}>
      <span className="min-w-0">
        <b className="font-mono">{ctx.fmt(o.amount)}</b> · {o.plan.map((a) => a.period_label).join(", ")} · <Pill status={o.status} testid={`online-order-status-${o.id}`} />
        {o.receipt_no && <> · receipt <b className="font-mono">{o.receipt_no}</b></>}
        {o.late_capture && <span className="text-amber-700"> · paid after the link closed</span>}
        {o.mismatches?.length > 0 && <span className="text-red-700" data-testid={`online-order-mismatch-${o.id}`}> · gateway mismatch — not posted</span>}
        {o.status === "failed" && o.last_error && <span className="text-red-700"> · {o.last_error}</span>}
        <div className="text-[10px] text-[var(--tinted-grey-500)]">{o.mode} · expires {new Date(o.expires_at).toLocaleString()} · by {o.created_by_name}</div>
      </span>
      <span className="flex flex-wrap gap-1">
        {live && <Button size="sm" variant="ghost" onClick={copy} data-testid={`btn-copy-link-${o.id}`}>Copy link</Button>}
        {live && <Button size="sm" variant="ghost" onClick={() => window.open(payLink(o), "_blank", "noopener")} data-testid={`btn-open-link-${o.id}`}>Open</Button>}
        <Button size="sm" variant="ghost" onClick={() => act(() => api.post(`${PAY}/orders/${o.id}/check`), "Status checked with the gateway")} data-testid={`btn-check-order-${o.id}`}>Check status</Button>
        {live && <Button size="sm" variant="ghost" onClick={() => act(() => api.post(`${PAY}/orders/${o.id}/cancel`, { reason: "Cancelled by staff" }), "Link cancelled")} data-testid={`btn-cancel-order-${o.id}`}>Cancel</Button>}
      </span>
    </div>
  );
}

export function OnlinePaymentsPanel({ ctx, sid, outstanding, onDone }) {
  const [status, setStatus] = useState(null);
  const [orders, setOrders] = useState([]);
  const [open, setOpen] = useState(false);
  const load = useCallback(async () => {
    try {
      const [s, o] = await Promise.all([api.get(`${PAY}/status`), api.get(`${PAY}/orders`, { params: { student_id: sid, academic_year_id: ctx.yearId } })]);
      setStatus(s.data); setOrders(o.data);
    } catch (e) { toast.error(formatApiError(e)); }
  }, [sid, ctx.yearId]);
  useEffect(() => { load(); }, [load]);
  if (!status) return null;
  const changed = () => { load(); onDone(); };
  return (
    <Panel title="Online payment links" testid="online-payments-panel"
      right={status.ready ? <Button size="sm" onClick={() => setOpen(true)} disabled={outstanding <= 0} data-testid="btn-new-online-order">New payment link</Button> : null}>
      {!status.ready && <div className="text-xs text-[var(--tinted-grey-500)]" data-testid="online-payments-off">Online payments are not switched on for this school. The school owner can set them up in Settings → Payments.</div>}
      <NewOrderDialog ctx={ctx} sid={sid} open={open} status={status} outstanding={outstanding} onClose={() => setOpen(false)} onCreated={load} />
      {orders.map((o) => <OrderRow key={o.id} o={o} ctx={ctx} onChange={changed} />)}
      {status.ready && orders.length === 0 && <div className="text-xs text-[var(--tinted-grey-500)]">No payment links yet.</div>}
    </Panel>
  );
}
