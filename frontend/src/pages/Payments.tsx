import { useEffect, useState } from "react";
import { del, post, put } from "../api";
import {
  Ctx, asArray, fmtDate, moneyOf, useAction, useLoad,
} from "../lib";
import {
  Badge, Card, Empty, ErrorBox, Field, Loading, PageHead, Toggle, useConfirm,
} from "../ui";

const GATEWAYS = [
  { value: "famgateway", label: "⚡ FamGateway (automatic verification)" },
  { value: "manual_upi", label: "🏦 Manual UPI (you verify & approve)" },
  { value: "paytm_manual", label: "📱 Paytm UPI manual (you verify & approve)" },
];

export default function Payments({ ctx }: { ctx: Ctx }) {
  const store = useLoad<any>("/api/store-settings");
  const methods = useLoad<any[]>("/api/payment-methods");
  const payments = useLoad<any[]>("/api/payments");
  const { busy, run } = useAction(ctx);
  const [confirm, confirmEl] = useConfirm();

  const [gateway, setGateway] = useState({
    primary_gateway: "manual_upi",
    binance_enabled: false,
    binance_pay_id: "",
    binance_usdt_rate: "",
    binance_support: "",
    paytm_upi_id: "",
    paytm_instructions: "",
  });
  const [gatewayDirty, setGatewayDirty] = useState(false);

  useEffect(() => {
    const d = store.data;
    if (!d || gatewayDirty) return;
    setGateway({
      primary_gateway: d.primary_gateway || "manual_upi",
      binance_enabled: !!d.binance_enabled,
      binance_pay_id: d.binance_pay_id || "",
      binance_usdt_rate: d.binance_usdt_rate != null ? String(d.binance_usdt_rate) : "",
      binance_support: d.binance_support || "",
      paytm_upi_id: d.paytm_upi_id || "",
      paytm_instructions: d.paytm_instructions || "",
    });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [store.data]);

  const setG = (patch: Partial<typeof gateway>) => {
    setGatewayDirty(true);
    setGateway((g) => ({ ...g, ...patch }));
  };

  const saveGateway = () =>
    run(
      async () => {
        await put("/api/store-settings", {
          ...(store.data || {}),
          primary_gateway: gateway.primary_gateway,
          binance_enabled: gateway.binance_enabled,
          binance_pay_id: gateway.binance_pay_id.trim(),
          binance_usdt_rate: gateway.binance_usdt_rate ? Number(gateway.binance_usdt_rate) : 0,
          binance_support: gateway.binance_support.trim(),
          paytm_upi_id: gateway.paytm_upi_id.trim(),
          paytm_instructions: gateway.paytm_instructions,
        });
        setGatewayDirty(false);
        return "Payment gateway settings saved.";
      },
      store.reload,
    );

  /* ---- payment methods (existing CRUD) ---- */
  const blankMethod = {
    name: "", method_type: "upi", upi_id: "", gateway_name: "",
    api_key: "", webhook_secret: "", instructions: "", public_base_url: "", active: true,
  };
  const [form, setForm] = useState(blankMethod);
  const [editing, setEditing] = useState<number | null>(null);
  const [qrAmount, setQrAmount] = useState("");

  const saveMethod = () => {
    if (!form.name.trim()) { ctx.fail(new Error("Give the payment method a name.")); return; }
    run(
      async () => {
        if (editing) await put(`/api/payment-methods/${editing}`, form);
        else await post("/api/payment-methods", form);
        setEditing(null);
        setForm(blankMethod);
        return "Payment method saved. Secrets are stored encrypted and never shown.";
      },
      methods.reload,
    );
  };

  const removeMethod = async (m: any) => {
    if (!(await confirm({
      title: `Delete payment method “${m.name}”?`,
      body: "Customers will no longer see this option at checkout. Past payments stay in history.",
      confirmLabel: "Delete method",
      danger: true,
    }))) return;
    run(async () => {
      await del(`/api/payment-methods/${m.id}`);
      return "Payment method deleted.";
    }, methods.reload);
  };

  const methodLabel = (t: string) =>
    t === "famgateway"
      ? "⚡ FamGateway — automatic"
      : t === "upi"
        ? "🏦 UPI — manual verification"
        : t === "gateway"
          ? "🌐 Gateway webhook"
          : "✋ Manual verification";

  return (
    <div className="space-y-4">
      {confirmEl}
      <PageHead
        icon="💳"
        title="UPI & Binance Payment"
        sub="Primary gateway, manual UPI/Paytm/Binance options & payment history"
      />

      <Card title="🎛️ Primary Gateway">
        <ErrorBox error={store.error} onRetry={store.reload} />
        {store.loading && !store.data ? (
          <Loading label="Loading payment settings…" />
        ) : (
          <>
            <div className="grid gap-2">
              {GATEWAYS.map((g) => (
                <button
                  key={g.value}
                  type="button"
                  className={`check-pill !justify-start ${gateway.primary_gateway === g.value ? "on" : ""}`}
                  onClick={() => setG({ primary_gateway: g.value })}
                >
                  {gateway.primary_gateway === g.value ? "✅" : "⬜"} {g.label}
                </button>
              ))}
              {!GATEWAYS.some((g) => g.value === gateway.primary_gateway) && (
                <p className="text-sm muted">
                  Current saved value: <code>{gateway.primary_gateway}</code> — pick one above to change it.
                </p>
              )}
            </div>
            <p className="mt-3 text-sm muted">
              FamGateway verifies payments automatically. Manual UPI / Paytm / Binance are
              <b> manual verification</b>: the customer pays, taps “I have paid”, and you
              approve in Key History / Top-ups after checking the money arrived.
            </p>

            <div className="mt-5 grid gap-3 sm:grid-cols-2">
              <Field label="Paytm UPI ID" hint="(manual verification)">
                <input value={gateway.paytm_upi_id} placeholder="yournumber@paytm"
                  onChange={(e) => setG({ paytm_upi_id: e.target.value })} />
              </Field>
              <Field label="Paytm instructions" hint="(shown to customers)">
                <input value={gateway.paytm_instructions} placeholder="Pay & send screenshot with UTR"
                  onChange={(e) => setG({ paytm_instructions: e.target.value })} />
              </Field>
            </div>

            <div className="mt-5 rounded-xl border border-amber-400/30 bg-amber-500/5 p-3.5">
              <div className="flex flex-wrap items-center gap-3">
                <b className="text-amber-200">🟡 Binance Pay (USDT) — manual verification</b>
                <span className="ml-auto">
                  <Toggle checked={gateway.binance_enabled}
                    onChange={(v) => setG({ binance_enabled: v })} label="Enabled" />
                </span>
              </div>
              <div className="mt-3 grid gap-3 sm:grid-cols-3">
                <Field label="Binance Pay ID">
                  <input value={gateway.binance_pay_id} placeholder="Your Binance Pay ID"
                    onChange={(e) => setG({ binance_pay_id: e.target.value })} />
                </Field>
                <Field label="USDT rate ₹" hint="(₹ per 1 USDT)">
                  <input type="number" min="0" step="any" value={gateway.binance_usdt_rate}
                    placeholder="e.g. 92"
                    onChange={(e) => setG({ binance_usdt_rate: e.target.value })} />
                </Field>
                <Field label="Binance support" hint="(Telegram @username)">
                  <input value={gateway.binance_support} placeholder="@support"
                    onChange={(e) => setG({ binance_support: e.target.value })} />
                </Field>
              </div>
              <p className="mt-2 text-sm muted">
                Binance payments are verified by you manually — always confirm the USDT
                arrived in your Binance account before approving a top-up or order.
              </p>
            </div>

            <div className="mt-4 flex flex-wrap items-center gap-2">
              <button className="btn btn-primary" disabled={busy || !store.data} onClick={saveGateway}>
                {busy ? <span className="spinner" /> : "💾"} Save gateway settings
              </button>
              {gatewayDirty && <span className="text-sm text-amber-300">● Unsaved changes</span>}
            </div>
          </>
        )}
      </Card>

      <Card title={editing ? "✏️ Edit Payment Method" : "➕ Add Payment Method"}>
        <div className="grid gap-3 sm:grid-cols-2">
          <Field label="Name">
            <input placeholder="e.g. UPI, FamGateway" value={form.name}
              onChange={(e) => setForm({ ...form, name: e.target.value })} />
          </Field>
          <Field label="Type">
            <select value={form.method_type}
              onChange={(e) => setForm({ ...form, method_type: e.target.value })}>
              <option value="upi">UPI (manual verification)</option>
              <option value="famgateway">FamGateway (automatic payment)</option>
              <option value="gateway">Other payment gateway (webhook)</option>
              <option value="manual">Manual / other (manual verification)</option>
            </select>
          </Field>
          <Field label="UPI ID">
            <input placeholder="yourname@okhdfcbank" value={form.upi_id}
              onChange={(e) => setForm({ ...form, upi_id: e.target.value })} />
          </Field>
          <Field label="Gateway name">
            <input placeholder={form.method_type === "famgateway" ? "FamGateway" : "Gateway name"}
              value={form.gateway_name}
              onChange={(e) => setForm({ ...form, gateway_name: e.target.value })} />
          </Field>
          <Field label={form.method_type === "famgateway" ? "FamGateway API key" : "Gateway API key"}
            hint="(only enter it here, stored encrypted)">
            <input type="password" autoComplete="new-password" value={form.api_key}
              placeholder={editing ? "Blank keeps saved key" : ""}
              onChange={(e) => setForm({ ...form, api_key: e.target.value })} />
          </Field>
          <Field label="Webhook secret" hint="(for signature check)">
            <input type="password" autoComplete="new-password" value={form.webhook_secret}
              placeholder={editing ? "Blank keeps saved secret" : ""}
              onChange={(e) => setForm({ ...form, webhook_secret: e.target.value })} />
          </Field>
          {form.method_type === "famgateway" && (
            <Field label="Public HTTPS base URL">
              <input placeholder="https://your-app.onrender.com" value={form.public_base_url}
                onChange={(e) => setForm({ ...form, public_base_url: e.target.value })} />
            </Field>
          )}
          <Field label="Instructions" hint="(shown to customers)">
            <input placeholder="Pay, then tap I have paid" value={form.instructions}
              onChange={(e) => setForm({ ...form, instructions: e.target.value })} />
          </Field>
          <div className="flex items-end pb-1">
            <Toggle checked={form.active} onChange={(v) => setForm({ ...form, active: v })} label="Active" />
          </div>
        </div>
        <div className="mt-4 flex flex-wrap gap-2">
          <button className="btn btn-primary" disabled={busy} onClick={saveMethod}>
            {editing ? "Save changes" : "Add payment method"}
          </button>
          {editing && (
            <button className="btn btn-ghost" onClick={() => { setEditing(null); setForm(blankMethod); }}>
              Cancel
            </button>
          )}
        </div>
        {form.method_type === "famgateway" ? (
          <div className="mt-3 space-y-2 text-sm muted">
            <p>
              FamGateway webhook URL:{" "}
              <code>{(form.public_base_url || "https://your-public-app-url").replace(/\/$/, "")}/api/webhooks/famgateway</code>.
              This app sends that URL when it creates each checkout.
            </p>
            <p>
              Enter the FamGateway API key only in this deployed dashboard. Never send it in
              chat, put it in frontend code, or add it to a URL. Your Google App Password
              belongs only inside FamGateway — never enter it in this app or send it in chat.
            </p>
            <p>
              FamGateway&apos;s published terms require parent/legal-guardian guidance,
              supervision, and affirmative consent for users aged 11–17. Manual UPI stays
              available as a fallback.
            </p>
          </div>
        ) : (
          <p className="mt-3 text-sm muted">
            Gateway webhook URL: <code>/api/webhooks/payment/&lt;method_id&gt;</code> with header
            <code> X-Signature</code> = HMAC-SHA256 of the JSON body using your webhook secret.
            Duplicate transaction IDs are ignored, so keys are never delivered twice.
          </p>
        )}
      </Card>

      <div className="grid gap-4 lg:grid-cols-2">
        <Card title="🧾 Payment Methods">
          <ErrorBox error={methods.error} onRetry={methods.reload} />
          {methods.loading && !methods.data ? <Loading /> : (
            <div className="space-y-2">
              {asArray(methods.data).map((m: any) => (
                <div key={m.id} className="rowcard text-sm">
                  <div className="flex flex-wrap items-center gap-2">
                    <b>#{m.id} {m.name}</b>
                    <Badge status={m.active === false ? "disabled" : "active"} />
                  </div>
                  <div className="mt-1 muted">
                    {methodLabel(m.method_type)}
                    {m.upi_id ? ` • ${m.upi_id}` : ""}
                    {m.api_key_masked ? ` • API key ${m.api_key_masked}` : ""}
                  </div>
                  {m.famgateway_webhook_url && (
                    <div className="mt-1 break-all muted">
                      Webhook: <code>{m.famgateway_webhook_url}</code>
                    </div>
                  )}
                  <div className="mt-2 flex flex-wrap gap-2">
                    <button className="btn btn-ghost btn-sm" onClick={() => {
                      setEditing(m.id);
                      setForm({
                        name: m.name || "", method_type: m.method_type || "upi",
                        upi_id: m.upi_id || "", gateway_name: m.gateway_name || "",
                        api_key: "", webhook_secret: "",
                        instructions: m.instructions || "",
                        public_base_url: m.public_base_url || "",
                        active: m.active !== false,
                      });
                      window.scrollTo({ top: 0, behavior: "smooth" });
                    }}>
                      ✏️ Edit
                    </button>
                    <button className="btn btn-danger btn-sm" disabled={busy} onClick={() => removeMethod(m)}>
                      🗑️ Delete
                    </button>
                  </div>
                </div>
              ))}
              {!asArray(methods.data).length && !methods.error && (
                <Empty>No payment methods yet. Add your UPI ID above.</Empty>
              )}
            </div>
          )}
        </Card>

        <Card title="📱 UPI QR Code">
          <Field label="Amount ₹" hint="(optional)">
            <input type="number" min="0" step="any" placeholder="Any amount"
              value={qrAmount} onChange={(e) => setQrAmount(e.target.value)} />
          </Field>
          <img
            key={qrAmount}
            src={`/api/payments/qr${qrAmount ? `?amount=${encodeURIComponent(qrAmount)}` : ""}`}
            alt="UPI QR code"
            className="mt-4 h-52 w-52 max-w-full rounded-xl bg-white p-2"
            onError={(e) => { (e.target as HTMLImageElement).style.display = "none"; }}
            onLoad={(e) => { (e.target as HTMLImageElement).style.display = ""; }}
          />
          <p className="mt-2 text-sm muted">
            Generated from your active UPI ID. Customers scan and pay, then tap
            “I have paid” in the bot (manual verification).
          </p>
        </Card>
      </div>

      <Card
        title="💸 Payment History"
        action={
          <button className="btn btn-ghost btn-sm" onClick={() => payments.reload()} disabled={payments.loading}>
            ↻ Refresh
          </button>
        }
      >
        <ErrorBox error={payments.error} onRetry={payments.reload} />
        {payments.loading && !payments.data ? <Loading /> : (
          <div className="space-y-2">
            {asArray(payments.data).map((p: any, i: number) => (
              <div key={p.id ?? i} className="rowcard flex flex-wrap items-center gap-2 text-sm">
                <span className="min-w-0 flex-1 break-all">
                  <b>{p.provider || p.method || "Payment"}</b>
                  <span className="muted">
                    {p.order_id ? ` • Order #${p.order_id}` : ""}
                    {p.utr ? ` • UTR ${p.utr}` : ""}
                    {p.provider_order_id || p.transaction_id
                      ? ` • ${p.provider_order_id || p.transaction_id}` : ""}
                    {p.created_at ? ` • ${fmtDate(p.created_at)}` : ""}
                  </span>
                </span>
                <b>{moneyOf(p, "amount_paise", "amount")}</b>
                <Badge status={p.status} />
              </div>
            ))}
            {!asArray(payments.data).length && !payments.error && <Empty>No transactions yet.</Empty>}
          </div>
        )}
      </Card>
    </div>
  );
}
