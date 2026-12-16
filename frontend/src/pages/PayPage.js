import { useCallback, useEffect, useState } from "react";
import { useParams } from "react-router-dom";
import { api, formatApiError } from "@/lib/api";
import { Button } from "@/components/ui/button";

const DP = { INR: 2 };
const money = (v, cur) => `${cur} ${(v / 10 ** (DP[cur] ?? 2)).toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;

function loadCheckout() {
  return new Promise((resolve, reject) => {
    if (window.Razorpay) return resolve();
    const s = document.createElement("script");
    s.src = "https://checkout.razorpay.com/v1/checkout.js";
    s.onload = () => resolve();
    s.onerror = () => reject(new Error("The payment window could not be loaded. Check your connection and try again."));
    document.body.appendChild(s);
  });
}

const MESSAGES = {
  succeeded: "Payment received. Thank you! The school has recorded it against your fees.",
  partially_refunded: "This payment was received; part of it has since been refunded.",
  refunded: "This payment was received and has since been refunded.",
  expired: "This payment link has expired. Please ask the school for a new link.",
  cancelled: "This payment link was cancelled by the school.",
  failed: "The last payment attempt did not go through. No money was taken for it; you can try again.",
};

export default function PayPage() {
  const { token } = useParams();
  const [o, setO] = useState(null);
  const [err, setErr] = useState(null);
  const [busy, setBusy] = useState(false);
  const [note, setNote] = useState(null);
  const load = useCallback(async () => {
    try { setO((await api.get(`/public/pay/${token}`)).data); } catch (e) { setErr(formatApiError(e)); }
  }, [token]);
  useEffect(() => { load(); }, [load]);

  const pay = async () => {
    setBusy(true); setNote(null);
    try {
      const { data } = await api.post(`/public/pay/${token}/attempt`);
      await loadCheckout();
      const c = data.checkout;
      const rzp = new window.Razorpay({
        key: c.key_id, order_id: c.order_id, amount: c.amount, currency: c.currency, name: c.name, description: c.description,
        handler: async (r) => {
          setNote("Confirming your payment with the gateway…");
          try {
            const res = await api.post(`/public/pay/${token}/return`, { provider_order_id: r.razorpay_order_id, provider_payment_id: r.razorpay_payment_id, signature: r.razorpay_signature });
            setO(res.data); setNote(res.data.message || null);
          } catch (e) { setNote(formatApiError(e)); }
          setBusy(false);
        },
        modal: { ondismiss: () => { setBusy(false); load(); } },
      });
      rzp.on("payment.failed", () => { setNote("The payment did not go through. You can try again."); });
      rzp.open();
    } catch (e) { setNote(e.message && !e.response ? e.message : formatApiError(e)); setBusy(false); load(); }
  };

  if (err) return <Shell><p className="text-sm" data-testid="pay-error">{err}</p></Shell>;
  if (!o) return <Shell><p className="text-sm" data-testid="pay-loading">Loading…</p></Shell>;
  return (
    <Shell>
      <div className="overline text-[10px]">{o.school_name}</div>
      <h1 className="font-heading text-3xl font-black" data-testid="pay-title">School fee payment</h1>
      <div className="text-sm" data-testid="pay-student">{o.student_name} {o.admission_number ? `(${o.admission_number})` : ""} · {o.class_name} {o.section_name}</div>
      {o.mode === "sandbox" && <div className="text-xs border-l-4 border-amber-500 bg-amber-50 p-2" data-testid="pay-sandbox-note">Test mode — no real money moves.</div>}
      <table className="w-full text-sm" data-testid="pay-items"><tbody>
        {o.items.map((i, k) => <tr key={k} className="border-t"><td className="py-1">{i.fee_head_name} — {i.period_label}</td><td className="text-right font-mono">{money(i.amount, o.currency)}</td></tr>)}
        <tr className="border-t font-bold"><td className="py-2">Total</td><td className="text-right font-mono" data-testid="pay-amount">{money(o.amount, o.currency)}</td></tr>
      </tbody></table>
      {MESSAGES[o.status] && <div className="text-sm border-l-4 border-[var(--klein)] bg-white p-3" data-testid="pay-status-message">{MESSAGES[o.status]}{o.receipt_no ? ` Receipt ${o.receipt_no}.` : ""}</div>}
      {note && <div className="text-xs" data-testid="pay-note">{note}</div>}
      {o.checkout && <Button className="w-full" onClick={pay} disabled={busy} data-testid="pay-now-btn">{busy ? "Opening secure payment…" : `Pay ${money(o.amount, o.currency)}`}</Button>}
      {o.checkout && <p className="text-[10px] text-[var(--tinted-grey-500)]">Link valid until {new Date(o.expires_at).toLocaleString()}. Card and UPI details are entered only in Razorpay's secure window; the school never sees them.</p>}
    </Shell>
  );
}

function Shell({ children }) {
  return <div className="min-h-screen bg-[var(--paper)] flex items-start justify-center p-4 sm:p-10" data-testid="pay-page"><div className="w-full max-w-md bg-white border border-[var(--tinted-grey-200)] p-6 space-y-4">{children}</div></div>;
}
