import { useState } from "react";
import { post } from "../api";
import { Ctx, asArray, fmtDate, inrFromPaise, useAction, useLoad } from "../lib";
import {
  Badge, Card, Chips, Empty, ErrorBox, Loading, PageHead, useConfirm,
} from "../ui";

const MANUAL_HINTS = ["manual", "upi", "paytm", "binance", "usdt"];

export default function Topups({ ctx }: { ctx: Ctx }) {
  const [status, setStatus] = useState("");
  const deposits = useLoad<any>(
    `/api/deposits${status ? `?status=${encodeURIComponent(status)}` : ""}`,
  );
  const { busy, run } = useAction(ctx);
  const [confirm, confirmEl] = useConfirm();
  const rows = asArray(deposits.data, "deposits");

  const act = async (d: any, action: "approve" | "reject") => {
    const amount = inrFromPaise(d.amount_paise);
    const who = d.username ? `@${String(d.username).replace(/^@/, "")}` : `ID ${d.telegram_user_id}`;
    if (!(await confirm({
      title: action === "approve" ? `Approve ${amount} top-up?` : `Reject ${amount} top-up?`,
      body: action === "approve"
        ? `Only approve after verifying the money arrived. ${amount} will be credited to ${who}'s wallet immediately.`
        : `${who} will not receive wallet balance for this deposit. Use this only when payment was not received.`,
      confirmLabel: action === "approve" ? "Approve & credit wallet" : "Reject top-up",
      danger: action === "reject",
    }))) return;
    run(
      async () => {
        await post(`/api/deposits/${d.id}/${action}`, {});
        return action === "approve"
          ? `Top-up #${d.id} approved — ${amount} credited to ${who}.`
          : `Top-up #${d.id} rejected.`;
      },
      deposits.reload,
    );
  };

  return (
    <div className="space-y-4">
      {confirmEl}
      <PageHead
        icon="🏦"
        title="Top-ups"
        sub="Wallet deposit requests — verify payment, then approve to credit"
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
            { value: "paid_claimed", label: "Paid claimed" },
            { value: "approved", label: "✅ Approved" },
            { value: "rejected", label: "Rejected" },
            { value: "expired", label: "Expired" },
          ]}
        />
      </Card>

      <ErrorBox error={deposits.error} onRetry={deposits.reload} />
      {deposits.loading && !deposits.data ? (
        <Loading label="Loading top-ups…" />
      ) : (
        <div className="space-y-2">
          {rows.map((d: any) => {
            const method = String(d.method || d.provider || "manual");
            const manual = MANUAL_HINTS.some((h) => method.toLowerCase().includes(h));
            const open = ["pending", "paid_claimed", "awaiting_payment", "processing"].includes(
              String(d.status || "").toLowerCase(),
            );
            return (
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
                  {method}
                  {manual ? " • ✋ manual verification" : " • ⚡ automatic"}
                  {d.utr ? ` • UTR ${d.utr}` : ""}
                  {d.provider_order_id ? ` • ${d.provider_order_id}` : ""}
                </div>
                <div className="mt-0.5 text-sm muted">
                  {d.created_at ? fmtDate(d.created_at) : ""}
                  {d.expires_at ? ` • Expires ${fmtDate(d.expires_at)}` : ""}
                </div>
                <div className="mt-2.5 flex flex-wrap items-center gap-2">
                  <Badge status={d.status} />
                  {open && (
                    <span className="ml-auto flex flex-wrap gap-2">
                      <button className="btn btn-primary btn-sm" disabled={busy} onClick={() => act(d, "approve")}>
                        ✅ Approve &amp; credit
                      </button>
                      <button className="btn btn-danger btn-sm" disabled={busy} onClick={() => act(d, "reject")}>
                        Reject
                      </button>
                    </span>
                  )}
                </div>
              </div>
            );
          })}
          {!rows.length && !deposits.error && (
            <Card><Empty>No top-ups in this view yet.</Empty></Card>
          )}
        </div>
      )}
    </div>
  );
}
