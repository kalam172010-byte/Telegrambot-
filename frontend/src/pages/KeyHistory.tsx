import { useState } from "react";
import { post } from "../api";
import {
  Ctx, asArray, fmtDate, moneyOf, str, useAction, useLoad,
} from "../lib";
import {
  Badge, Card, Chips, Empty, ErrorBox, Field, Loading, Modal, PageHead,
  SearchBar, useConfirm,
} from "../ui";

export default function KeyHistory({ ctx }: { ctx: Ctx }) {
  const [searchInput, setSearchInput] = useState("");
  const [search, setSearch] = useState("");
  const [status, setStatus] = useState("");
  const [source, setSource] = useState("");
  const { busy, run } = useAction(ctx);
  const [confirm, confirmEl] = useConfirm();
  const [manualFor, setManualFor] = useState<any | null>(null);
  const [manualKey, setManualKey] = useState("");

  const qs = new URLSearchParams();
  if (search) qs.set("search", search);
  if (status) qs.set("status", status);
  if (source) qs.set("source", source);
  const query = qs.toString();
  // Fall back to the legacy orders list while /api/key-history rolls out.
  const history = useLoad<any>(
    `/api/key-history${query ? `?${query}` : ""}`,
    `/api/orders${status ? `?status=${encodeURIComponent(status)}` : ""}`,
  );
  const rows = asArray(history.data, "orders", "history");

  const reload = () => history.reload();

  const approve = async (o: any) => {
    if (!(await confirm({
      title: `Approve payment for order #${o.id}?`,
      body: o.fulfilment_source === "supplier"
        ? "Only approve after you have verified the money arrived. The bot will then auto-buy 1 key from the supplier and send it to the customer."
        : "Only approve after you have verified the money arrived. A key will be sent to the customer immediately.",
      confirmLabel: "Approve & deliver",
    }))) return;
    run(async () => {
      await post(`/api/orders/${o.id}/approve`);
      return `Order #${o.id} approved. Check its fulfilment status below.`;
    }, reload);
  };

  const reject = async (o: any) => {
    if (!(await confirm({
      title: `Reject order #${o.id}?`,
      body: "Use this only when payment was not received. The customer will not get a key.",
      confirmLabel: "Reject order",
      danger: true,
    }))) return;
    run(async () => {
      await post(`/api/orders/${o.id}/reject`);
      return `Order #${o.id} rejected.`;
    }, reload);
  };

  const checkFamGateway = (o: any) =>
    run(async () => {
      const r: any = await post(`/api/orders/${o.id}/check-famgateway-payment`);
      return r.delivered
        ? `Order #${o.id} payment verified and key sent.`
        : `Order #${o.id} FamGateway status: ${r.provider_status || r.reason || "pending"}.`;
    }, reload);

  const retrySupplier = async (o: any) => {
    if (!(await confirm({
      title: `Retry supplier buy for order #${o.id}?`,
      body: "First check the supplier panel and confirm no key was already bought for this order. Retrying can spend supplier balance again.",
      confirmLabel: "I checked — retry buy",
      danger: true,
    }))) return;
    run(async () => {
      const r: any = await post(`/api/orders/${o.id}/retry-supplier`, {
        confirmed_checked_supplier_panel: true,
      });
      return r.delivered
        ? `Order #${o.id} supplier key bought and sent.`
        : `Order #${o.id} still needs review: ${r.order?.supplier_error || r.reason || "check supplier panel"}`;
    }, reload);
  };

  const deliverManual = () => {
    if (!manualFor || !manualKey.trim()) return;
    const id = manualFor.id;
    run(async () => {
      const r: any = await post(`/api/orders/${id}/manual-key`, { key_value: manualKey.trim() });
      setManualFor(null);
      setManualKey("");
      return r.delivered ? `Order #${id} key sent manually.` : `Order #${id} was already handled.`;
    }, reload);
  };

  return (
    <div className="space-y-4">
      {confirmEl}
      <PageHead
        icon="🧾"
        title="Key History"
        sub="Every order & key delivery — approve payments, retry API buys, deliver manually"
        action={
          <button className="btn btn-ghost btn-sm" onClick={reload} disabled={history.loading}>
            {history.loading ? <span className="spinner" /> : "↻"} Refresh
          </button>
        }
      />

      <Card>
        <div className="space-y-3">
          <SearchBar
            value={searchInput}
            onChange={setSearchInput}
            placeholder="Search order, user, product, key…"
            onSubmit={() => setSearch(searchInput.trim())}
          />
          <Chips
            value={status}
            onChange={setStatus}
            options={[
              { value: "", label: "All statuses" },
              { value: "pending", label: "Pending" },
              { value: "paid_claimed", label: "Paid claimed" },
              { value: "delivered", label: "Delivered" },
              { value: "rejected", label: "Rejected" },
            ]}
          />
          <Chips
            value={source}
            onChange={setSource}
            options={[
              { value: "", label: "All sources" },
              { value: "local", label: "🗄️ Local stock" },
              { value: "supplier", label: "⚡ API / Supplier" },
              { value: "wallet", label: "👛 Wallet" },
            ]}
          />
        </div>
      </Card>

      <ErrorBox error={history.error} onRetry={reload} />
      {history.loading && !history.data ? (
        <Loading label="Loading key history…" />
      ) : (
        <div className="space-y-2">
          {rows.map((o: any) => {
            const src = str(o.fulfilment_source, o.source, "local").toLowerCase();
            const isApi = src === "supplier" || src === "api";
            const masked = str(o.masked_key_preview, o.masked_key, o.key_preview);
            const needsReview = ["failed", "unknown", "needs_review"].includes(
              String(o.fulfilment_status || ""),
            );
            const open = ["pending", "paid_claimed"].includes(String(o.status || ""));
            return (
              <div key={o.id} className="rowcard fade-up">
                <div className="flex flex-wrap items-center gap-2">
                  <b>#{o.id}</b>
                  <span className="min-w-0 flex-1 font-semibold">
                    {o.product_name || "Product"}
                    {o.plan_label ? <span className="muted"> • {o.plan_label}</span> : null}
                  </span>
                  <span className="font-bold text-cyan-200">{moneyOf(o, "amount_paise", "amount")}</span>
                </div>
                <div className="mt-1 text-sm muted">
                  {o.username ? `@${String(o.username).replace(/^@/, "")}` : "Customer"}
                  {o.telegram_user_id ? ` • ID ${o.telegram_user_id}` : ""}
                  {o.created_at ? ` • ${fmtDate(o.created_at)}` : ""}
                </div>
                {masked && (
                  <div className="mt-1 text-sm">
                    🔑 <code className="text-teal-200">{masked}</code>
                  </div>
                )}
                {(o.payment_provider || o.provider_order_id || o.provider_status) && (
                  <div className="mt-1 break-all text-sm muted">
                    {o.payment_provider || "Payment"}
                    {o.provider_order_id ? ` • ${o.provider_order_id}` : ""}
                    {o.provider_status ? ` • ${o.provider_status}` : ""}
                  </div>
                )}
                {isApi && (
                  <div className="mt-1 text-sm muted">
                    ⚡ API: PID {o.supplier_product_id || "—"}
                    {o.supplier_duration ? ` • ${o.supplier_duration}` : ""}
                    {o.supplier_attempt_count != null ? ` • Attempts ${o.supplier_attempt_count}` : ""}
                    {o.supplier_reference ? ` • Ref ${o.supplier_reference}` : ""}
                    {o.supplier_error && (
                      <span className="block text-rose-300">{o.supplier_error}</span>
                    )}
                  </div>
                )}
                <div className="mt-2.5 flex flex-wrap items-center gap-2">
                  <Badge status={o.status} />
                  {o.fulfilment_status && <Badge status={o.fulfilment_status} />}
                  <Badge status={isApi ? "api" : src} />
                  <span className="ml-auto flex flex-wrap gap-2">
                    {open && o.payment_provider === "FamGateway" && o.provider_order_id && (
                      <button className="btn btn-ghost btn-sm" disabled={busy} onClick={() => checkFamGateway(o)}>
                        Check FamGateway payment
                      </button>
                    )}
                    {needsReview && (
                      <>
                        <button className="btn btn-primary btn-sm" disabled={busy} onClick={() => retrySupplier(o)}>
                          ↻ Retry supplier buy
                        </button>
                        <button className="btn btn-ghost btn-sm" disabled={busy}
                          onClick={() => { setManualFor(o); setManualKey(""); }}>
                          Deliver key manually
                        </button>
                      </>
                    )}
                    {open && !needsReview && (
                      <>
                        <button className="btn btn-primary btn-sm" disabled={busy} onClick={() => approve(o)}>
                          {isApi ? "Approve payment & auto-buy" : "Approve & send key"}
                        </button>
                        <button className="btn btn-danger btn-sm" disabled={busy} onClick={() => reject(o)}>
                          Reject
                        </button>
                      </>
                    )}
                    {!open && !needsReview && o.status !== "delivered" && o.status !== "rejected" && (
                      <button className="btn btn-ghost btn-sm" disabled={busy}
                        onClick={() => { setManualFor(o); setManualKey(""); }}>
                        Deliver key manually
                      </button>
                    )}
                  </span>
                </div>
              </div>
            );
          })}
          {!rows.length && !history.error && (
            <Card><Empty>No orders match these filters yet.</Empty></Card>
          )}
        </div>
      )}

      {manualFor && (
        <Modal title={`🔑 Manual delivery — order #${manualFor.id}`} onClose={() => setManualFor(null)}>
          <p className="mb-3 text-sm muted">
            Paste the key for {manualFor.product_name || "this order"}
            {manualFor.plan_label ? ` (${manualFor.plan_label})` : ""}. It will be sent to
            the customer in Telegram right away. Only do this for a paid order.
          </p>
          <Field label="Key value">
            <input value={manualKey} onChange={(e) => setManualKey(e.target.value)}
              placeholder="Paste key here" autoFocus />
          </Field>
          <div className="mt-5 flex flex-wrap gap-2">
            <button className="btn btn-primary flex-1" disabled={busy || !manualKey.trim()} onClick={deliverManual}>
              Send key to customer
            </button>
            <button className="btn btn-ghost flex-1" onClick={() => setManualFor(null)}>Cancel</button>
          </div>
        </Modal>
      )}
    </div>
  );
}
