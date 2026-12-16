import { useCallback, useEffect, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { api, formatApiError } from "@/lib/api";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Switch } from "@/components/ui/switch";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { useAuth } from "@/context/AuthContext";
import { Panel, Pill } from "./fees/feeShared";

const PAY = "/school/payments";

function Field({ label, children }) {
  return <div className="space-y-1 min-w-0"><Label className="overline text-[9px]">{label}</Label>{children}</div>;
}

function AccountForm({ cfg, onSaved }) {
  const a = cfg.active_account;
  const [f, setF] = useState({ provider: a?.provider || cfg.providers[0]?.code || "", mode: a?.mode || "sandbox", key_id: a?.key_id || "", key_secret: "", webhook_secret: "", live_confirmed: cfg.settings.live_confirmed });
  const [busy, setBusy] = useState(false);
  const set = (k) => (v) => setF((x) => ({ ...x, [k]: v?.target ? v.target.value : v }));
  const save = async () => {
    setBusy(true);
    try {
      await api.put(`${PAY}/config/account`, { ...f, key_secret: f.key_secret || null, webhook_secret: f.webhook_secret || null });
      const { data } = await api.post(`${PAY}/config/test`);
      data.verified_at ? toast.success("Saved and connected") : toast.error(`Saved, but the connection test failed: ${data.verification_error}`);
      setF((x) => ({ ...x, key_secret: "", webhook_secret: "" })); onSaved();
    } catch (e) { toast.error(formatApiError(e)); } finally { setBusy(false); }
  };
  if (!cfg.providers.length) return <div className="text-xs" data-testid="no-providers">No payment provider is currently available on the platform.</div>;
  return (
    <div className="grid gap-3 md:grid-cols-2">
      <Field label="Provider">
        <Select value={f.provider} onValueChange={set("provider")}><SelectTrigger data-testid="pay-provider-select"><SelectValue /></SelectTrigger>
          <SelectContent>{cfg.providers.map((p) => <SelectItem key={p.code} value={p.code}>{p.label}</SelectItem>)}</SelectContent></Select>
      </Field>
      <Field label="Mode">
        <Select value={f.mode} onValueChange={set("mode")}><SelectTrigger data-testid="pay-mode-select"><SelectValue /></SelectTrigger>
          <SelectContent><SelectItem value="sandbox">Sandbox (test mode, no real money)</SelectItem>{cfg.live_available && <SelectItem value="live">Live</SelectItem>}</SelectContent></Select>
      </Field>
      <Field label={`Key id (${f.mode === "live" ? "rzp_live_…" : "rzp_test_…"})`}><Input value={f.key_id} onChange={set("key_id")} data-testid="pay-key-id" autoComplete="off" /></Field>
      <Field label={a ? `Key secret (saved ${a.key_secret_hint}; leave empty to keep)` : "Key secret"}><Input type="password" value={f.key_secret} onChange={set("key_secret")} data-testid="pay-key-secret" autoComplete="new-password" /></Field>
      <Field label={a ? `Webhook secret (saved ${a.webhook_secret_hint}; leave empty to keep)` : "Webhook secret (at least 16 characters)"}><Input type="password" value={f.webhook_secret} onChange={set("webhook_secret")} data-testid="pay-webhook-secret" autoComplete="new-password" /></Field>
      {f.mode === "live" && (
        <label className="flex items-start gap-2 text-xs md:col-span-2"><input type="checkbox" checked={f.live_confirmed} onChange={(e) => set("live_confirmed")(e.target.checked)} data-testid="pay-live-confirm" />
          Razorpay has activated this school's own merchant account for live payments, and fees settle to the school's bank account.</label>
      )}
      <div className="md:col-span-2 flex flex-wrap gap-2">
        <Button onClick={save} disabled={busy} data-testid="pay-save-account">{busy ? "Saving…" : a ? "Save / rotate & test" : "Save & test connection"}</Button>
        {a && <Button variant="outline" onClick={async () => { try { const { data } = await api.post(`${PAY}/config/test`); data.verified_at ? toast.success("Connection works") : toast.error(data.verification_error); onSaved(); } catch (e) { toast.error(formatApiError(e)); } }} data-testid="pay-test-connection">Test connection</Button>}
      </div>
    </div>
  );
}

function SettingsForm({ cfg, onSaved }) {
  const [s, setS] = useState(cfg.settings);
  const save = async (patch) => {
    const next = { ...s, ...patch };
    try { await api.put(`${PAY}/config/settings`, { enabled: next.enabled, allow_partial: next.allow_partial, link_validity_hours: Number(next.link_validity_hours) }); setS(next); toast.success("Saved"); onSaved(); }
    catch (e) { toast.error(formatApiError(e)); }
  };
  return (
    <div className="grid gap-4 md:grid-cols-3 text-sm">
      <label className="flex items-center gap-2"><Switch checked={s.enabled} onCheckedChange={(v) => save({ enabled: v })} data-testid="pay-enabled-switch" /> Accept online payments</label>
      <label className="flex items-center gap-2"><Switch checked={s.allow_partial} onCheckedChange={(v) => save({ allow_partial: v })} data-testid="pay-partial-switch" /> Allow part payments</label>
      <div className="flex items-center gap-2"><span className="text-xs">Links valid for</span>
        <Input className="w-20 h-8" type="number" min={1} max={168} value={s.link_validity_hours} onChange={(e) => setS({ ...s, link_validity_hours: e.target.value })} onBlur={() => save({})} data-testid="pay-link-hours" /><span className="text-xs">hours</span></div>
    </div>
  );
}

function Reconcile() {
  const [run, setRun] = useState(null);
  const [events, setEvents] = useState([]);
  const loadEvents = useCallback(async () => { try { setEvents((await api.get(`${PAY}/webhook-events`)).data.slice(0, 15)); } catch { setEvents([]); } }, []);
  useEffect(() => { loadEvents(); }, [loadEvents]);
  const go = async (dry) => {
    try { setRun((await api.post(`${PAY}/reconcile`, { dry_run: dry })).data); toast.success(dry ? "Check finished — nothing changed" : "Reconciliation finished"); loadEvents(); }
    catch (e) { toast.error(formatApiError(e)); }
  };
  return (
    <Panel title="Reconciliation" testid="pay-reconcile-panel" right={<span className="flex gap-2">
      <Button size="sm" variant="outline" onClick={() => go(true)} data-testid="pay-reconcile-dry">Check only</Button>
      <Button size="sm" onClick={() => go(false)} data-testid="pay-reconcile-run">Reconcile & repair</Button></span>}>
      <p className="text-xs text-[var(--tinted-grey-500)]">Compares recent payment links and gateway refunds with Razorpay. Repairs missed or interrupted postings and expires stale links without duplicating payments, receipts or ledger entries. Mismatches are only reported.</p>
      {run && (
        <div className="text-xs space-y-1" data-testid="pay-reconcile-result">
          <div>{run.dry_run ? "Check only" : "Applied"} · {run.orders_checked} orders checked{run.orders_remaining ? ` (${run.orders_remaining} more next run)` : ""} · {run.actions.length} actions · {run.mismatches.length} mismatches</div>
          {run.actions.map((a, i) => <div key={i} className="font-mono">{a.student_name || a.refund_id}: {a.action}{a.receipt_no ? ` → ${a.receipt_no}` : ""}</div>)}
          {run.mismatches.map((m, i) => <div key={i} className="text-red-700" data-testid={`pay-mismatch-${i}`}>{m.type}: {m.message}</div>)}
        </div>
      )}
      <div className="overflow-x-auto"><table className="w-full text-xs">
        <thead><tr className="text-left overline text-[9px]"><th className="p-1">Webhook event</th><th>Type</th><th>Result</th><th>Tries</th><th>Received</th></tr></thead>
        <tbody>{events.map((e) => <tr key={e.id} className="border-t"><td className="p-1 font-mono">{e.event_id}</td><td>{e.type}</td><td><Pill status={e.status} /> {e.result}</td><td>{e.deliveries}</td><td>{new Date(e.received_at).toLocaleString()}</td></tr>)}</tbody>
      </table></div>
      {events.length === 0 && <div className="text-xs text-[var(--tinted-grey-500)]">No webhook events received yet.</div>}
    </Panel>
  );
}

export default function PaymentSettingsPage() {
  const { user } = useAuth();
  const can = (p) => !!user?.permissions?.includes(p);
  const [cfg, setCfg] = useState(null);
  const [params] = useSearchParams();
  const load = useCallback(async () => {
    try { setCfg((await api.get(`${PAY}/config`)).data); }
    catch (e) { if (e?.response?.status === 403) setCfg({ denied: true }); else toast.error(formatApiError(e)); }
  }, []);
  useEffect(() => { load(); }, [load]);
  if (!cfg) return <div className="p-8 text-sm" data-testid="pay-settings-loading">Loading…</div>;
  if (cfg.denied) return <div className="p-8 text-sm" data-testid="pay-settings-denied">Only the school owner or a school admin can manage payment settings.</div>;
  const a = cfg.active_account;
  const hook = `${process.env.REACT_APP_BACKEND_URL}${cfg.webhook_path}`;
  return (
    <div className="p-6 md:p-10 space-y-6 max-w-5xl" data-testid="payment-settings-page">
      {params.get("welcome") && (
        <div className="border-l-4 border-[var(--klein)] bg-white p-4 text-sm flex flex-wrap items-center justify-between gap-3" data-testid="pay-onboarding-banner">
          <span>Welcome! Optionally connect your school's own Razorpay account now so families can pay fees online. You can do this later from Settings → Payments.</span>
          <Link to="/school" className="font-semibold underline" data-testid="pay-onboarding-skip">Skip for now</Link>
        </div>
      )}
      <div>
        <div className="overline text-[10px]">Settings</div>
        <h1 className="font-heading text-3xl font-black">Payments</h1>
        <p className="text-xs text-[var(--tinted-grey-500)] max-w-2xl">Connect the school's own merchant account. Families pay straight to the school; School OS never receives or holds fee money. Secrets are encrypted and never shown again after saving.</p>
      </div>
      <Panel title="Gateway account" testid="pay-account-panel" right={a && <span className="text-xs" data-testid="pay-account-status">{a.provider} · {a.mode} · {a.key_id} · {a.verified_at ? <Pill status="approved" /> : <Pill status="failed" />}</span>}>
        {a?.verification_error && <div className="text-xs text-red-700" data-testid="pay-verification-error">{a.verification_error}</div>}
        <AccountForm key={a?.id || "new"} cfg={cfg} onSaved={load} />
      </Panel>
      <Panel title="Webhook" testid="pay-webhook-panel">
        <p className="text-xs">In your Razorpay Dashboard → Account & Settings → Webhooks, add this URL with the same webhook secret, for each mode you use, and tick these events:</p>
        <div className="font-mono text-xs break-all bg-[var(--tinted-grey-100)] p-2" data-testid="pay-webhook-url">{hook}</div>
        <div className="text-xs font-mono">{cfg.webhook_events.join(", ")}</div>
      </Panel>
      <Panel title="Online payment settings" testid="pay-settings-panel"><SettingsForm key={JSON.stringify(cfg.settings)} cfg={cfg} onSaved={load} /></Panel>
      {can("fees.setup") && <Reconcile />}
      <Panel title="Account history" testid="pay-history-panel">
        <p className="text-xs text-[var(--tinted-grey-500)]">A change or rotation applies to new payment links only. Earlier payments stay linked to the account that processed them for refunds and reconciliation.</p>
        {cfg.history.map((h) => <div key={h.id} className="text-xs border-t py-1 font-mono" data-testid={`pay-history-${h.version}`}>v{h.version} · {h.provider} · {h.mode} · {h.key_id} · <Pill status={h.status} /> · {h.verified_at ? "connection ok" : "not verified"} · {h.created_by_name} · {new Date(h.created_at).toLocaleString()}</div>)}
        {cfg.history.length === 0 && <div className="text-xs text-[var(--tinted-grey-500)]">No gateway account saved yet.</div>}
      </Panel>
    </div>
  );
}
