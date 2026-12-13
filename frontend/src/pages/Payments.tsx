import { useState } from "react";
import { del, post, put } from "../api";
import {
  Ctx, asArray, fmtDate, moneyOf, useAction, useLoad,
} from "../lib";
import {
  Badge, Card, Empty, ErrorBox, Field, Loading, PageHead, Toggle, useConfirm,
} from "../ui";

export default function Payments({ ctx }: { ctx: Ctx }) {
  const methods = useLoad<any[]>("/api/payment-methods");
  const payments = useLoad<any[]>("/api/payments");
  const { busy, run } = useAction(ctx);
  const [confirm, confirmEl] = useConfirm();

  const blankMethod = {
    name: "FamGateway",
    method_type: "famgateway",
    upi_id: "",
    gateway_name: "FamGateway",
    api_key: "",
    webhook_secret: "",
    instructions: "",
    public_base_url: window.location.protocol === "https:" ? window.location.origin : "",
    active: true,
  };
  const [form, setForm] = useState(blankMethod);
  const [editing, setEditing] = useState<number | null>(null);

  const famGatewayMethods = asArray(methods.data).filter(
    (m: any) => String(m.method_type || "").toLowerCase() === "famgateway",
  );
  const famGatewayPayments = asArray(payments.data).filter((p: any) => {
    const provider = String(p.provider || p.method || "").toLowerCase();
    return provider.includes("famgateway") || provider.includes("fampay");
  });

  const saveMethod = () => {
    if (!form.name.trim()) {
      ctx.fail(new Error("Give the FamPay QR payment form a name."));
      return;
    }
    if (!editing && !form.api_key.trim()) {
      ctx.fail(new Error("Enter the FamGateway API key."));
      return;
    }
    if (!form.public_base_url.trim()) {
      ctx.fail(new Error("Enter the public HTTPS website URL."));
      return;
    }
    run(
      async () => {
        const payload = {
          ...form,
          name: form.name.trim(),
          method_type: "famgateway",
          upi_id: "",
          gateway_name: "FamGateway",
          webhook_secret: "",
          instructions: "",
          public_base_url: form.public_base_url.trim(),
        };
        if (editing) await put(`/api/payment-methods/${editing}`, payload);
        else await post("/api/payment-methods", payload);
        setEditing(null);
        setForm(blankMethod);
        return "FamPay QR payment form saved. Payments verify automatically.";
      },
      methods.reload,
    );
  };

  const removeMethod = async (m: any) => {
    if (!(await confirm({
      title: `Delete FamPay QR payment form “${m.name}”?`,
      body: "Customers will no longer be able to start a new FamPay QR payment. Past payments stay in history.",
      confirmLabel: "Delete form",
      danger: true,
    }))) return;
    run(async () => {
      await del(`/api/payment-methods/${m.id}`);
      if (editing === m.id) {
        setEditing(null);
        setForm(blankMethod);
      }
      return "FamPay QR payment form deleted.";
    }, methods.reload);
  };

  return (
    <div className="space-y-4">
      {confirmEl}
      <PageHead
        icon="💳"
        title="FamPay QR Payment"
        sub="Form-only FamGateway QR payment with automatic verification and SUCCESS status"
      />

      <Card title={editing ? "✏️ Edit FamPay QR Payment Form" : "➕ FamPay QR Payment Form"}>
        <p className="mb-4 text-sm muted">
          Customers scan the FamPay QR code shown in the payment form. After
          successful payment, FamGateway verifies it automatically and the
          payment status updates to <b>SUCCESS</b>.
        </p>
        <div className="grid gap-3 sm:grid-cols-2">
          <Field label="Name">
            <input placeholder="FamGateway" value={form.name}
              onChange={(e) => setForm({ ...form, name: e.target.value })} />
          </Field>
          <Field label="FamGateway API key" hint="(only enter it here, stored encrypted)">
            <input type="password" autoComplete="new-password" value={form.api_key}
              placeholder={editing ? "Blank keeps saved key" : ""}
              onChange={(e) => setForm({ ...form, api_key: e.target.value })} />
          </Field>
          <Field label="Public HTTPS base URL">
            <input placeholder="https://your-app.onrender.com" value={form.public_base_url}
              onChange={(e) => setForm({ ...form, public_base_url: e.target.value })} />
          </Field>
          <div className="flex items-end pb-1">
            <Toggle checked={form.active} onChange={(v) => setForm({ ...form, active: v })} label="Active" />
          </div>
        </div>
        <div className="mt-4 flex flex-wrap gap-2">
          <button className="btn btn-primary" disabled={busy} onClick={saveMethod}>
            {editing ? "Save changes" : "Save FamPay QR form"}
          </button>
          {editing && (
            <button className="btn btn-ghost" onClick={() => { setEditing(null); setForm(blankMethod); }}>
              Cancel
            </button>
          )}
        </div>
        <div className="mt-3 space-y-2 text-sm muted">
          <p>
            FamGateway webhook URL:{" "}
            <code>{(form.public_base_url || "https://your-public-app-url").replace(/\/$/, "")}/api/webhooks/famgateway</code>.
            This app sends that URL when it creates each QR payment form.
          </p>
          <p>
            Enter the FamGateway API key only in this deployed dashboard. Never send it in
            chat, put it in frontend code, or add it to a URL. Your Google App Password
            belongs only inside FamGateway — never enter it in this app or send it in chat.
          </p>
          <p>
            FamGateway&apos;s published terms require parent/legal-guardian guidance,
            supervision, and affirmative consent for users aged 11–17.
          </p>
        </div>
      </Card>

      <Card title="🧾 FamPay QR Payment Forms">
        <ErrorBox error={methods.error} onRetry={methods.reload} />
        {methods.loading && !methods.data ? <Loading /> : (
          <div className="space-y-2">
            {famGatewayMethods.map((m: any) => (
              <div key={m.id} className="rowcard text-sm">
                <div className="flex flex-wrap items-center gap-2">
                  <b>#{m.id} {m.name}</b>
                  <Badge status={m.active === false ? "disabled" : "active"} />
                </div>
                <div className="mt-1 muted">
                  ⚡ FamGateway / FamPay QR — automatic verification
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
                      name: m.name || "FamGateway",
                      method_type: "famgateway",
                      upi_id: "",
                      gateway_name: "FamGateway",
                      api_key: "",
                      webhook_secret: "",
                      instructions: "",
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
            {!famGatewayMethods.length && !methods.error && (
              <Empty>No FamPay QR payment form yet. Save the form above.</Empty>
            )}
          </div>
        )}
      </Card>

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
            {famGatewayPayments.map((p: any, i: number) => (
              <div key={p.id ?? i} className="rowcard flex flex-wrap items-center gap-2 text-sm">
                <span className="min-w-0 flex-1 break-all">
                  <b>FamPay QR Payment</b>
                  <span className="muted">
                    {p.order_id ? ` • Order #${p.order_id}` : ""}
                    {p.deposit_id ? ` • Top-up #${p.deposit_id}` : ""}
                    {p.utr ? ` • UTR ${p.utr}` : ""}
                    {p.provider_order_id || p.transaction_id
                      ? ` • ${p.provider_order_id || p.transaction_id}` : ""}
                    {p.created_at ? ` • ${fmtDate(p.created_at)}` : ""}
                  </span>
                </span>
                <b>{moneyOf(p, "amount_paise", "amount")}</b>
                <Badge status={String(p.status || "").toLowerCase() === "successful" ? "successful" : p.status} />
              </div>
            ))}
            {!famGatewayPayments.length && !payments.error && <Empty>No FamPay QR transactions yet.</Empty>}
          </div>
        )}
      </Card>
    </div>
  );
}
