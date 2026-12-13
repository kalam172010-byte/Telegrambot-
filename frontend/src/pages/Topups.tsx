import { useState } from "react";
import { Ctx, asArray, fmtDate, inrFromPaise, useLoad } from "../lib";
import {
  Badge, Card, Chips, Empty, ErrorBox, Loading, PageHead,
} from "../ui";

export default function Topups({ ctx: _ctx }: { ctx: Ctx }) {
  const [status, setStatus] = useState("");
  const deposits = useLoad<any>(
    `/api/deposits${status ? `?status=${encodeURIComponent(status)}` : ""}`,
  );
  const rows = asArray(deposits.data, "deposits").filter((d: any) => {
    const method = String(d.method || d.provider || "").toLowerCase();
    return method.includes("famgateway") || method.includes("fampay");
  });

  const displayStatus = (statusValue: unknown) => {
    const value = String(statusValue || "").toLowerCase();
    return value === "approved" ? "successful" : value;
  };

  return (
    <div className="space-y-4">
      <PageHead
        icon="bank"
        title="Top-ups"
        sub="FamPay QR wallet top-ups — automatic verification and SUCCESS status"
        action={
          <button className="btn btn-ghost btn-sm" onClick={() => deposits.reload()} disabled={deposits.loading}>
            {deposits.loading ? <span className="spinner" /> : "↻"} Refresh
          </button>
        }
      />
      <Card>
        <Chips
          value={status}
          onChange={setStatus}
          options={[
            { value: "", label: "All" },
            { value: "pending", label: "⏳ Pending" },
            { value: "approved", label: "✅ Success" },
            { value: "expired", label: "Expired" },
          ]}
        />
      </Card>

      <ErrorBox error={deposits.error} onRetry={deposits.reload} />
      {deposits.loading && !deposits.data ? (
        <Loading label="Loading top-ups…" />
      ) : (
        <div className="space-y-2">
          {rows.map((d: any) => (
            <div key={d.id} className="rowcard fade-up">
              <div className="flex flex-wrap items-center gap-2">
                <b>#{d.id}</b>
                <span className="min-w-0 flex-1 font-semibold">
                  {d.username ? `@${String(d.username).replace(/^@/, "")}` : "Member"}
                  <span className="muted"> • ID {d.telegram_user_id ?? "—"}</span>
                </span>
                <span className="text-lg font-black text-teal-300">{inrFromPaise(d.amount_paise)}</span>
              </div>
              <div className="mt-1 break-all text-sm muted">
                FamPay QR • automatic verification
                {d.utr ? ` • UTR ${d.utr}` : ""}
                {d.provider_order_id ? ` • ${d.provider_order_id}` : ""}
                {d.provider_status ? ` • ${d.provider_status}` : ""}
              </div>
              <div className="mt-0.5 text-sm muted">
                {d.created_at ? fmtDate(d.created_at) : ""}
                {d.expires_at ? ` • Expires ${fmtDate(d.expires_at)}` : ""}
              </div>
              <div className="mt-2.5 flex flex-wrap items-center gap-2">
                <Badge status={displayStatus(d.status)} />
              </div>
            </div>
          ))}
          {!rows.length && !deposits.error && (
            <Card><Empty>No FamPay QR top-ups in this view yet.</Empty></Card>
          )}
        </div>
      )}
    </div>
  );
}
