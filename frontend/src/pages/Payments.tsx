import { useEffect, useState } from "react";
import { del, post, put } from "../api";
import { Ctx, asArray, fmtDate, moneyOf, useAction, useLoad } from "../lib";
import { Badge, Card, Empty, ErrorBox, Field, Loading, PageHead, Toggle, useConfirm } from "../ui";

type GatewayType = "famgateway" | "kalam_pay";
const GATEWAYS: Record<GatewayType, any> = {
  famgateway: { icon: "💳", title: "FamGateway", label: "FamPay QR", name: "FamGateway", apiLabel: "FamGateway API key",
    sub: "Existing automatic FamPay QR payment. This connection stays untouched unless you edit it here." },
  kalam_pay: { icon: "👑", title: "Kalam Pay Gateway", label: "Kalam Pay QR", name: "Kalam Pay Gateway", apiLabel: "Kalam Pay API key",
    sub: "Your own payment gateway website. Money goes to your UPI; QR payment verifies automatically." },
};

function GatewayCard({ type, method, primary, busy, run, reload, ctx }: any) {
  const meta = GATEWAYS[type as GatewayType];
  const [confirm, confirmEl] = useConfirm();
  const origin = window.location.protocol === "https:" ? window.location.origin : "";
  const blank = { name: meta.name, method_type: type, upi_id: "", gateway_name: meta.title,
    api_key: "", webhook_secret: "", instructions: "", public_base_url: origin,
    gateway_base_url: "", active: true };
  const [form, setForm] = useState<any>(blank);
  useEffect(() => {
    setForm(method ? { ...blank, name: method.name || meta.name,
      public_base_url: method.public_base_url || origin,
      gateway_base_url: method.gateway_base_url || "", active: method.active !== false } : blank);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [method?.id, method?.active, method?.public_base_url, method?.gateway_base_url]);

  const save = () => {
    if (!method && !form.api_key.trim()) { ctx.fail(new Error(`Enter the ${meta.apiLabel}.`)); return; }
    if (type === "kalam_pay" && !form.gateway_base_url.trim()) {
      ctx.fail(new Error("Enter your deployed Kalam Pay Gateway website URL.")); return;
    }
    if (!form.public_base_url.trim()) {
      ctx.fail(new Error("Enter this Bot Control Center public HTTPS URL.")); return;
    }
    run(async () => {
      const payload = { ...form, name: form.name.trim() || meta.name,
        public_base_url: form.public_base_url.trim(),
        gateway_base_url: form.gateway_base_url.trim() };
      if (method) await put(`/api/payment-methods/${method.id}`, payload);
      else await post("/api/payment-methods", payload);
      return `${meta.title} saved. Blank secret fields keep saved secrets.`;
    }, reload);
  };
  const remove = async () => {
    if (!method) return;
    if (!(await confirm({ title: `Delete ${meta.title}?`,
      body: `Customers will no longer start new ${meta.label} payments. Past payments stay in history. This explicit delete is respected by connection preservation.`,
      confirmLabel: "Delete gateway", danger: true }))) return;
    run(async () => { await del(`/api/payment-methods/${method.id}`); return `${meta.title} deleted.`; }, reload);
  };
  const test = () => {
    if (!method) { ctx.fail(new Error(`Save ${meta.title} first.`)); return; }
    run(async () => {
      const r: any = await post(`/api/payment-methods/${method.id}/test-connection`, {});
      return r.message || "Connection test finished.";
    }, reload);
  };
  const webhook = `${(form.public_base_url || "https://your-bot-website").replace(/\/$/, "")}/api/webhooks/${type === "kalam_pay" ? "kalam-pay" : "famgateway"}`;
  return (
    <Card className={`gateway-card ${primary ? "gateway-primary" : ""} ${method?.configured ? "gateway-live" : ""}`}>
      {confirmEl}
      <div className="mb-3 flex flex-wrap items-center gap-2">
        <span className="gateway-icon">{meta.icon}</span>
        <div className="min-w-0 flex-1">
          <h3 className="text-lg font-black text-white">{meta.title}</h3>
          <p className="text-sm muted">{meta.sub}</p>
        </div>
        {primary && <span className="badge bg-amber-400/20 text-amber-200 border-amber-300/50">★ PRIMARY</span>}
        <Badge status={method?.configured ? "active" : method ? "pending" : "disabled"} />
      </div>
      <div className="grid gap-3 sm:grid-cols-2">
        <Field label="Name"><input value={form.name} onChange={(e) => setForm({ ...form, name: e.target.value })} /></Field>
        <Field label={meta.apiLabel} hint="(encrypted, never shown)">
          <input type="password" autoComplete="new-password" value={form.api_key}
            placeholder={method ? `Blank keeps saved key ${method.api_key_masked || ""}` : ""}
            onChange={(e) => setForm({ ...form, api_key: e.target.value })} />
        </Field>
        {type === "kalam_pay" && (<>
          <Field label="Kalam Pay Gateway website URL" hint="(your deployed gateway)">
            <input placeholder="https://kalam-pay.onrender.com" value={form.gateway_base_url}
              onChange={(e) => setForm({ ...form, gateway_base_url: e.target.value })} />
          </Field>
          <Field label="Webhook secret" hint="(from Kalam Pay settings)">
            <input type="password" autoComplete="new-password" value={form.webhook_secret}
              placeholder={method?.webhook_secret_set ? "Blank keeps saved secret" : "Recommended for signed webhook"}
              onChange={(e) => setForm({ ...form, webhook_secret: e.target.value })} />
          </Field>
        </>)}
        <Field label="Bot Control Center public URL">
          <input placeholder="https://your-bot.onrender.com" value={form.public_base_url}
            onChange={(e) => setForm({ ...form, public_base_url: e.target.value })} />
        </Field>
        <div className="flex items-end pb-1">
          <Toggle checked={form.active} onChange={(v) => setForm({ ...form, active: v })} label="Active" />
        </div>
      </div>
      <div className="mt-4 flex flex-wrap gap-2">
        <button className="btn btn-primary" disabled={busy} onClick={save}>
          {method ? "Save changes" : `Connect ${meta.title}`}
        </button>
        {type === "kalam_pay" && method && (
          <button className="btn btn-ghost" disabled={busy} onClick={test}>⚡ Test connection</button>
        )}
        {method && <button className="btn btn-danger" disabled={busy} onClick={remove}>🗑️ Delete</button>}
      </div>
      <div className="mt-3 space-y-2 text-sm muted">
        <p>Webhook URL: <code>{webhook}</code></p>
        {type === "kalam_pay" ? (
          <ol className="list-decimal space-y-1 pl-5">
            <li>Deploy Kalam Pay Gateway separately and create your account there.</li>
            <li>In Kalam Pay, set UPI ID, connect Gmail auto-verification, create an API key.</li>
            <li>Regenerate/copy its webhook secret, then paste gateway URL + API key + secret only here.</li>
            <li>Test connection, select Kalam Pay as Primary, then test the smallest Add Balance amount.</li>
          </ol>
        ) : (
          <p>Enter the FamGateway API key only here. Your Google App Password belongs only inside FamGateway. FamGateway terms require guardian guidance/consent for ages 11–17.</p>
        )}
      </div>
    </Card>
  );
}

export default function Payments({ ctx }: { ctx: Ctx }) {
  const methods = useLoad<any[]>("/api/payment-methods");
  const payments = useLoad<any[]>("/api/payments");
  const settings = useLoad<any>("/api/store-settings");
  const { busy, run } = useAction(ctx);
  const rows = asArray(methods.data);
  const fam = rows.find((m: any) => m.method_type === "famgateway" && m.active !== false)
    || rows.find((m: any) => m.method_type === "famgateway");
  const kalam = rows.find((m: any) => m.method_type === "kalam_pay" && m.active !== false)
    || rows.find((m: any) => m.method_type === "kalam_pay");
  const primary: GatewayType = settings.data?.primary_gateway === "kalam_pay" ? "kalam_pay" : "famgateway";
  const history = asArray(payments.data).filter((p: any) => {
    const provider = String(p.provider || "").toLowerCase();
    return provider.includes("famgateway") || provider.includes("kalam pay");
  });
  const reload = async () => { await Promise.all([methods.reload(), settings.reload()]); };
  const setPrimary = (value: GatewayType) => run(async () => {
    await put("/api/store-settings", { primary_gateway: value });
    return `${GATEWAYS[value].title} is now the primary gateway. Existing connections stay connected.`;
  }, reload);
  return (
    <div className="space-y-4">
      <PageHead icon="💎" title="Payment Gateways"
        sub="Premium QR payment centre — FamGateway + your own Kalam Pay Gateway, automatic SUCCESS, no manual approval" />
      <section className="premium-hero fade-up">
        <div className="min-w-0 flex-1">
          <p className="premium-kicker">✦ AUTOMATIC QR PAYMENTS</p>
          <h2 className="premium-title">Choose your primary gateway</h2>
          <p className="text-sm text-cyan-50/85">
            Add Balance and direct product payment open the selected QR form.
            FamGateway stays primary until you explicitly switch to Kalam Pay.
          </p>
        </div>
        <div className="grid w-full gap-2 sm:w-auto sm:grid-cols-2">
          {(Object.keys(GATEWAYS) as GatewayType[]).map((type) => (
            <button key={type} disabled={busy} onClick={() => setPrimary(type)}
              className={`gateway-choice ${primary === type ? "gateway-choice-on" : ""}`} aria-pressed={primary === type}>
              <span className="text-xl">{GATEWAYS[type].icon}</span>
              <span className="min-w-0 flex-1 text-left">
                <b className="block">{GATEWAYS[type].title}</b>
                <small>{primary === type ? "★ Primary now" : "Tap to make primary"}</small>
              </span>
            </button>
          ))}
        </div>
      </section>
      <ErrorBox error={methods.error || settings.error} onRetry={reload} />
      {methods.loading && !methods.data ? <Loading /> : (
        <div className="grid gap-4 xl:grid-cols-2">
          <GatewayCard type="famgateway" method={fam} primary={primary === "famgateway"} busy={busy} run={run} reload={reload} ctx={ctx} />
          <GatewayCard type="kalam_pay" method={kalam} primary={primary === "kalam_pay"} busy={busy} run={run} reload={reload} ctx={ctx} />
        </div>
      )}
      <Card title="💸 Payment History"
        action={<button className="btn btn-ghost btn-sm" onClick={() => payments.reload()}>↻ Refresh</button>}>
        <ErrorBox error={payments.error} onRetry={payments.reload} />
        {payments.loading && !payments.data ? <Loading /> : (
          <div className="space-y-2">
            {history.map((p: any, i: number) => (
              <div key={p.id ?? i} className="rowcard flex flex-wrap items-center gap-2 text-sm">
                <span className="min-w-0 flex-1 break-all">
                  <b>{String(p.provider || "").toLowerCase().includes("kalam") ? "👑 Kalam Pay QR" : "💳 FamPay QR"}</b>
                  <span className="muted">
                    {p.order_id ? ` • Order #${p.order_id}` : ""}
                    {p.deposit_id ? ` • Top-up #${p.deposit_id}` : ""}
                    {p.utr ? ` • UTR ${p.utr}` : ""}
                    {p.created_at ? ` • ${fmtDate(p.created_at)}` : ""}
                  </span>
                </span>
                <b>{moneyOf(p, "amount_paise", "amount")}</b>
                <Badge status={String(p.status || "").toLowerCase() === "successful" ? "successful" : p.status} />
              </div>
            ))}
            {!history.length && !payments.error && <Empty>No gateway transactions yet.</Empty>}
          </div>
        )}
      </Card>
    </div>
  );
}
