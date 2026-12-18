import { useEffect, useState } from "react";
import { api } from "@/lib/api";
import { Button } from "@/components/ui/button";
import { Panel, downloadFile } from "../fees/feeShared";
import { PRL, fmt, run } from "./PayrollRun";

export default function MyPayslipsPage() {
  const [list, setList] = useState(null);
  useEffect(() => { run(() => api.get(`${PRL}/my/payslips`)).then((d) => setList(d || [])); }, []);
  return (
    <div className="p-6 md:p-10 space-y-6 max-w-3xl" data-testid="my-payslips-page">
      <h1 className="font-heading text-3xl font-black">My payslips</h1>
      <Panel title="Payslips" testid="my-payslips-list">
        {list?.map((p) => (
          <div key={p.id} className="flex flex-wrap justify-between items-center gap-2 border-t py-2 text-sm" data-testid={`my-payslip-${p.id}`}>
            <span><b className="font-mono">{p.payslip_no}</b> · {p.period_start} → {p.period_end}{p.kind === "supplemental" ? " · supplementary" : ""} · net <b>{fmt(p.item.net, p.currency)}</b></span>
            <Button size="sm" variant="outline" onClick={() => downloadFile(`${PRL}/my/payslips/${p.id}/pdf`, {}, `${p.payslip_no}.pdf`)} data-testid={`btn-my-payslip-pdf-${p.id}`}>Download PDF</Button>
          </div>
        ))}
        {list?.length === 0 && <div className="text-xs text-[var(--tinted-grey-500)]" data-testid="my-payslips-empty">No payslips yet.</div>}
      </Panel>
    </div>
  );
}
