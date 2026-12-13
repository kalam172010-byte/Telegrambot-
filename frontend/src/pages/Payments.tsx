import { useEffect, useState } from "react";
import { del, post, put } from "../api";
import { Ctx, asArray, fmtDate, moneyOf, useAction, useLoad } from "../lib";
import { Badge, Card, Empty, ErrorBox, Field, Loading, PageHead, Toggle, useConfirm } from "../ui";

type GatewayType = "famgateway" | "kalam_pay" | "builtin_fampay";
const GATEWAYS: Record<GatewayType, any> = {
  famgateway: { icon: "💳", title: "FamGateway", label: "FamPay QR", name: "FamGateway", apiLabel: "FamGateway API key",
    sub: "Existing automatic FamPay QR payment. This connection stays untouched unless you edit it here." },
  kalam_pay: { icon: "👑", title: "Kalam Pay Gateway", label: "Kalam Pay QR", name: "Kalam Pay Gateway", apiLabel: "Kalam Pay API key",
    sub: "Your own payment gateway website. Money goes to your UPI; QR payment verifies automatically." },
  builtin_fampay: { icon: "🏦", title: "Built-in FamPay Gateway", label: "Own FamPay QR", name: "Built-in FamPay Gateway", apiLabel: "Gmail App Password",
    sub: "Full own gateway inside this website: FamPay UPI + Gmail IMAP automatic verification." },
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


function BuiltinCard({ method, primary, busy, run, reload, ctx }: any) {
  const [confirm, confirmEl] = useConfirm();
  const [qr, setQr] = useState<any>(null);
  const blank = { name: "Built-in FamPay Gateway", method_type: "builtin_fampay",
    upi_id: "", payee_name: "", gmail_address: "", gmail_app_password: "",
    imap_host: "imap.gmail.com", imap_port: 993, imap_folder: "INBOX",
    sender_filter: "fampay", subject_filter: "", payment_expiry_minutes: 15,
    min_amount_paise: 1000, max_amount_paise: 10000000,
    unique_paise_enabled: true, auto_check_interval_seconds: 15,
    api_key: "", webhook_secret: "", gateway_name: "Built-in FamPay Gateway",
    gateway_base_url: "", public_base_url: "", active: true };
  const [form, setForm] = useState<any>(blank);
  useEffect(() => {
    setForm(method ? { ...blank, name: method.name || blank.name,
      upi_id: method.upi_id || "", payee_name: method.payee_name || "",
      gmail_address: method.gmail_address || "",
      imap_host: method.imap_host || "imap.gmail.com",
      imap_port: method.imap_port || 993, imap_folder: method.imap_folder || "INBOX",
      sender_filter: method.sender_filter ?? "fampay",
      subject_filter: method.subject_filter || "",
      payment_expiry_minutes: method.payment_expiry_minutes || 15,
      min_amount_paise: method.min_amount_paise || 1000,
      max_amount_paise: method.max_amount_paise || 10000000,
      unique_paise_enabled: method.unique_paise_enabled !== false,
      auto_check_interval_seconds: method.auto_check_interval_seconds || 15,
      active: method.active !== false } : blank);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [method?.id, method?.active, method?.upi_id, method?.gmail_address,
      method?.imap_status, method?.imap_last_checked_at]);
  const num = (field: string) => (e: any) =>
    setForm({ ...form, [field]: Number(e.target.value) });
  const save = () => {
    if (!form.upi_id.trim()) { ctx.fail(new Error("Enter your FamPay UPI ID.")); return; }
    if (!form.gmail_address.trim()) { ctx.fail(new Error("Enter the Gmail address linked to FamPay.")); return; }
    if (!method?.gmail_app_password_set && !form.gmail_app_password.trim()) {
      ctx.fail(new Error("Enter the 16-character Gmail App Password.")); return;
    }
    run(async () => {
      if (method) await put(`/api/payment-methods/${method.id}`, form);
      else await post("/api/payment-methods", form);
      return "Built-in FamPay Gateway saved. Blank App Password keeps the saved one.";
    }, reload);
  };
  const testImap = () => {
    if (!method) { ctx.fail(new Error("Save the built-in gateway first.")); return; }
    run(async () => {
      const r: any = await post(`/api/payment-methods/${method.id}/test-connection`, {});
      if (!r.ok) throw new Error(r.message || "IMAP test failed");
      return r.message || "IMAP connected.";
    }, reload);
  };
  const testQr = () => {
    if (!method) { ctx.fail(new Error("Save the built-in gateway first.")); return; }
    run(async () => {
      const r: any = await post(`/api/payment-methods/${method.id}/test-qr-preview`,
        { amount_paise: 1000 });
      setQr(r);
      return "QR preview ready — this is only a preview, no payment was created.";
    });
  };
  const disconnect = async () => {
    if (!method) return;
    if (!(await confirm({ title: "Disconnect IMAP?",
      body: "The saved Gmail App Password will be cleared and automatic verification will stop. FamGateway, Kalam Pay and the Telegram bot stay connected.",
      confirmLabel: "Disconnect IMAP", danger: true }))) return;
    run(async () => {
      await post(`/api/payment-methods/${method.id}/disconnect-imap`, {});
      return "Built-in IMAP disconnected.";
    }, reload);
  };
  const remove = async () => {
    if (!method) return;
    if (!(await confirm({ title: "Delete Built-in FamPay Gateway?",
      body: "Customers will no longer start new Own FamPay QR payments. Past payments stay in history. Other gateways and the bot stay connected.",
      confirmLabel: "Delete gateway", danger: true }))) return;
    run(async () => { await del(`/api/payment-methods/${method.id}`); return "Built-in gateway deleted."; }, reload);
  };
  const stats = method?.builtin_stats || {};
  return (
    <Card className={`gateway-card xl:col-span-2 ${primary ? "gateway-primary" : ""} ${method?.configured ? "gateway-live" : ""}`}>
      {confirmEl}
      <div className="mb-3 flex flex-wrap items-center gap-2">
        <span className="gateway-icon">🏦</span>
        <div className="min-w-0 flex-1">
          <h3 className="text-lg font-black text-white">Built-in FamPay Gateway</h3>
          <p className="text-sm muted">
            Your own full payment gateway inside this website — no separate gateway
            website needed. FamPay UPI QR + Gmail IMAP automatic verification.
          </p>
        </div>
        {primary && <span className="badge bg-amber-400/20 text-amber-200 border-amber-300/50">★ PRIMARY</span>}
        <Badge status={method?.configured ? "active" : method ? "pending" : "disabled"} />
      </div>
      <div className="mb-3 flex flex-wrap gap-2 text-xs">
        <span className="badge">IMAP: {method?.imap_connected ? "✅ Connected" : method?.imap_status || "not tested"}</span>
        <span className="badge">Pending: {stats.pending ?? 0}</span>
        <span className="badge">SUCCESS: {stats.success ?? 0}</span>
        <span className="badge">Expired: {stats.expired ?? 0}</span>
        {method?.imap_last_checked_at && <span className="badge">Last check: {fmtDate(method.imap_last_checked_at)}</span>}
      </div>
      {method?.imap_last_error && <p className="mb-3 text-sm text-rose-200">⚠️ {method.imap_last_error}</p>}
      <div className="grid gap-3 sm:grid-cols-2">
        <Field label="FamPay UPI ID" hint="(money goes here)">
          <input placeholder="yourname@fam" value={form.upi_id}
            onChange={(e) => setForm({ ...form, upi_id: e.target.value })} />
        </Field>
        <Field label="Payee / display name">
          <input placeholder="KALAM FF PANEL" value={form.payee_name}
            onChange={(e) => setForm({ ...form, payee_name: e.target.value })} />
        </Field>
        <Field label="Gmail linked to FamPay">
          <input type="email" placeholder="you@gmail.com" value={form.gmail_address}
            onChange={(e) => setForm({ ...form, gmail_address: e.target.value })} />
        </Field>
        <Field label="Gmail App Password" hint="(16 characters, encrypted)">
          <input type="password" autoComplete="new-password" value={form.gmail_app_password}
            placeholder={method?.gmail_app_password_set
              ? `Blank keeps saved password ${method.gmail_app_password_masked || ""}`
              : "xxxx xxxx xxxx xxxx"}
            onChange={(e) => setForm({ ...form, gmail_app_password: e.target.value })} />
        </Field>
      </div>
      <details className="gateway-more mt-3">
        <summary>⚙️ More options — IMAP, expiry, amount limits, auto-check</summary>
        <div className="mt-3 grid gap-3 sm:grid-cols-2">
          <Field label="IMAP host"><input value={form.imap_host}
            onChange={(e) => setForm({ ...form, imap_host: e.target.value })} /></Field>
          <Field label="IMAP port"><input type="number" value={form.imap_port} onChange={num("imap_port")} /></Field>
          <Field label="Mailbox / folder"><input value={form.imap_folder}
            onChange={(e) => setForm({ ...form, imap_folder: e.target.value })} /></Field>
          <Field label="Sender filter" hint="(email From must contain)">
            <input value={form.sender_filter}
              onChange={(e) => setForm({ ...form, sender_filter: e.target.value })} /></Field>
          <Field label="Subject / keyword filter" hint="(optional)">
            <input value={form.subject_filter}
              onChange={(e) => setForm({ ...form, subject_filter: e.target.value })} /></Field>
          <Field label="Payment expiry (minutes)">
            <input type="number" min={1} value={form.payment_expiry_minutes} onChange={num("payment_expiry_minutes")} /></Field>
          <Field label="Minimum amount (paise)" hint="(1000 = ₹10)">
            <input type="number" min={1} value={form.min_amount_paise} onChange={num("min_amount_paise")} /></Field>
          <Field label="Maximum amount (paise)">
            <input type="number" min={1} value={form.max_amount_paise} onChange={num("max_amount_paise")} /></Field>
          <Field label="Auto-check interval (seconds)">
            <input type="number" min={5} value={form.auto_check_interval_seconds} onChange={num("auto_check_interval_seconds")} /></Field>
          <div className="flex items-end gap-4 pb-1">
            <Toggle checked={form.unique_paise_enabled}
              onChange={(v) => setForm({ ...form, unique_paise_enabled: v })}
              label="Unique paise amount" />
            <Toggle checked={form.active}
              onChange={(v) => setForm({ ...form, active: v })} label="Active" />
          </div>
        </div>
      </details>
      <div className="mt-4 flex flex-wrap gap-2">
        <button className="btn btn-primary" disabled={busy} onClick={save}>
          {method ? "Save built-in gateway" : "Connect built-in gateway"}
        </button>
        {method && <button className="btn btn-ghost" disabled={busy} onClick={testImap}>📧 Test IMAP connection</button>}
        {method && <button className="btn btn-ghost" disabled={busy} onClick={testQr}>🔳 Test QR preview</button>}
        {method && <button className="btn btn-ghost" disabled={busy} onClick={disconnect}>Disconnect IMAP</button>}
        {method && <button className="btn btn-danger" disabled={busy} onClick={remove}>🗑️ Delete</button>}
      </div>
      {qr?.qr_png_base64 && (
        <div className="mt-4 flex flex-wrap items-center gap-4">
          <img alt="Built-in FamPay QR preview" width={160} height={160}
            className="rounded-2xl bg-white p-2"
            src={`data:image/png;base64,${qr.qr_png_base64}`} />
          <div className="min-w-0 text-sm muted">
            <p><b className="text-white">QR preview ₹{(qr.amount_paise / 100).toFixed(2)}</b></p>
            <p className="break-all">{qr.upi_intent}</p>
            <p>Preview only — customers get a unique exact amount in Telegram.</p>
          </div>
        </div>
      )}
      <div className="mt-3 text-sm muted">
        <ol className="list-decimal space-y-1 pl-5">
          <li>Use the Gmail account linked to your FamPay. Turn ON Gmail IMAP in Gmail Settings → See all settings → Forwarding and POP/IMAP.</li>
          <li>Turn ON Google 2-Step Verification, then create a 16-character <b>App Password</b> for Mail.</li>
          <li>Enter FamPay UPI ID + Gmail + App Password only here. <b>Never enter your main Gmail password.</b></li>
          <li>Save → Test IMAP connection → Test QR preview → select <b>Built-in FamPay</b> as Primary.</li>
          <li>Test the smallest Add Balance amount and pay the exact unique amount shown.</li>
        </ol>
        <p className="mt-2">Under-18 users should set this up with parent/guardian guidance and consent.</p>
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
  const builtin = rows.find((m: any) => m.method_type === "builtin_fampay" && m.active !== false)
    || rows.find((m: any) => m.method_type === "builtin_fampay");
  const primary: GatewayType = ["kalam_pay", "builtin_fampay"].includes(settings.data?.primary_gateway)
    ? settings.data.primary_gateway : "famgateway";
  const history = asArray(payments.data).filter((p: any) => {
    const provider = String(p.provider || "").toLowerCase();
    return provider.includes("famgateway") || provider.includes("kalam pay") || provider.includes("built-in");
  });
  const reload = async () => { await Promise.all([methods.reload(), settings.reload()]); };
  const setPrimary = (value: GatewayType) => run(async () => {
    await put("/api/store-settings", { primary_gateway: value });
    return `${GATEWAYS[value].title} is now the primary gateway. Existing connections stay connected.`;
  }, reload);
  return (
    <div className="space-y-4">
      <PageHead icon="💎" title="Payment Gateways"
        sub="Premium QR payment centre — FamGateway + Kalam Pay + built-in FamPay IMAP gateway, automatic SUCCESS, no manual approval" />
      <section className="premium-hero fade-up">
        <div className="min-w-0 flex-1">
          <p className="premium-kicker">✦ AUTOMATIC QR PAYMENTS</p>
          <h2 className="premium-title">Choose your primary gateway</h2>
          <p className="text-sm text-cyan-50/85">
            Add Balance and direct product payment open the selected QR form.
            Your current primary stays until you explicitly switch gateway.
          </p>
        </div>
        <div className="grid w-full gap-2 sm:w-auto lg:grid-cols-3">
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
          <BuiltinCard method={builtin} primary={primary === "builtin_fampay"} busy={busy} run={run} reload={reload} ctx={ctx} />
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
                  <b>{String(p.provider || "").toLowerCase().includes("built-in") ? "🏦 Own FamPay QR"
                    : String(p.provider || "").toLowerCase().includes("kalam") ? "👑 Kalam Pay QR" : "💳 FamPay QR"}</b>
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
