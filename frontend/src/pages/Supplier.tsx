import { useEffect, useState } from "react";
import { post, put } from "../api";
import { Ctx, str, useAction, useLoad } from "../lib";
import { Badge, Card, ErrorBox, Field, Loading, PageHead, Toggle } from "../ui";

const ENDPOINTS = [
  { value: "https://adminpanels.to/api/reseller_v1.php", label: "adminpanels.to — reseller_v1.php" },
  { value: "https://bantibhaiya.to/api/reseller_v1.php", label: "bantibhaiya.to — reseller_v1.php" },
];

function matchEndpoint(saved: string): string {
  const s = saved.toLowerCase();
  if (s.includes("adminpanels.to")) return ENDPOINTS[0].value;
  if (s.includes("bantibhaiya.to")) return ENDPOINTS[1].value;
  return ENDPOINTS[0].value;
}

export default function Supplier({ ctx }: { ctx: Ctx }) {
  const settings = useLoad<any>("/api/supplier-settings");
  const { busy, run } = useAction(ctx);
  const [form, setForm] = useState({
    enabled: false,
    endpoint: ENDPOINTS[0].value,
    api_key: "",
    master_key: "",
  });
  const [testResult, setTestResult] = useState<any | null>(null);
  const [testing, setTesting] = useState(false);

  const d = settings.data || {};

  useEffect(() => {
    if (settings.data) {
      setForm((f) => ({
        ...f,
        enabled: !!settings.data.enabled,
        endpoint: matchEndpoint(str(settings.data.endpoint)),
      }));
    }
  }, [settings.data]);

  const save = () =>
    run(
      async () => {
        await put("/api/supplier-settings", {
          enabled: form.enabled,
          endpoint: form.endpoint,
          api_key: form.api_key,
          master_key: form.master_key,
        });
        setForm((f) => ({ ...f, api_key: "", master_key: "" }));
        setTestResult(null);
        return "Key Delivery API settings saved. Secrets are encrypted and never shown again.";
      },
      settings.reload,
    );

  const test = async () => {
    setTesting(true);
    setTestResult(null);
    try {
      const r = await post("/api/supplier-settings/test", {});
      setTestResult(r);
      if (r?.ok) ctx.flash(r.message || "Endpoint reachable.");
      else ctx.fail(new Error(r?.message || "Test failed. Check the endpoint and try again."));
    } catch (e) {
      ctx.fail(e);
    } finally {
      setTesting(false);
    }
  };

  const apiKeyState = str(d.api_key_masked, d.api_key_set ? "Saved" : "", d.api_key_configured ? "Saved" : "");
  const masterKeyState = str(d.master_key_masked, d.master_key_set ? "Saved" : "", d.master_key_configured ? "Saved" : "");
  const configured = !!(d.configured || (d.enabled && (d.api_key_masked || d.api_key_set)));

  return (
    <div className="space-y-4">
      <PageHead
        icon="api"
        title="Key Delivery API Setup"
        sub="Instant key delivery — the bot auto-buys 1 key from your supplier after payment"
      />

      <div className="notice notice-warn fade-up">
        <b>🔐 Rotate any exposed keys first.</b> If your supplier API key or master key was
        ever pasted in chat, code, Git or a screenshot, generate new ones in the supplier
        panel and enter only the new keys here, in this deployed dashboard. Never share
        them anywhere else. Blank fields below keep the already-saved keys.
      </div>

      <Card title="🏭 Supplier Connection">
        <ErrorBox error={settings.error} onRetry={settings.reload} />
        {settings.loading && !settings.data ? (
          <Loading label="Loading API settings…" />
        ) : (
          <>
            <div className="mb-4 flex flex-wrap items-center gap-2 text-sm">
              <Badge status={configured ? "enabled" : d.enabled ? "pending" : "disabled"} />
              <span className="muted">
                {configured
                  ? "Enabled and configured"
                  : d.enabled
                    ? "Enabled but incomplete — save an API key"
                    : "Disabled"}
                {apiKeyState ? ` • API key ${apiKeyState}` : " • API key not saved"}
                {masterKeyState ? ` • Master key ${masterKeyState}` : " • Master key not saved (optional)"}
              </span>
              {d.endpoint && (
                <span className="w-full break-all muted">
                  Saved endpoint: <code>{d.endpoint}</code>
                </span>
              )}
            </div>

            <div className="grid gap-3 md:grid-cols-2">
              <Field label="Supplier endpoint">
                <select
                  value={form.endpoint}
                  onChange={(e) => setForm({ ...form, endpoint: e.target.value })}
                >
                  {ENDPOINTS.map((e) => (
                    <option key={e.value} value={e.value}>{e.label}</option>
                  ))}
                </select>
              </Field>
              <div className="flex items-end pb-1">
                <Toggle
                  checked={form.enabled}
                  onChange={(v) => setForm({ ...form, enabled: v })}
                  label="Enable API instant key delivery"
                />
              </div>
              <Field label="API key" hint="(blank keeps saved key)">
                <input
                  type="password"
                  autoComplete="new-password"
                  placeholder={apiKeyState ? `Saved (${apiKeyState}) — type to replace` : "Paste new API key"}
                  value={form.api_key}
                  onChange={(e) => setForm({ ...form, api_key: e.target.value })}
                />
              </Field>
              <Field label="Master key" hint="(optional, blank keeps saved key)">
                <input
                  type="password"
                  autoComplete="new-password"
                  placeholder={masterKeyState ? `Saved (${masterKeyState}) — type to replace` : "Optional — only if your supplier gave one"}
                  value={form.master_key}
                  onChange={(e) => setForm({ ...form, master_key: e.target.value })}
                />
              </Field>
            </div>

            <div className="mt-5 flex flex-wrap gap-2">
              <button className="btn btn-primary" disabled={busy} onClick={save}>
                {busy ? <span className="spinner" /> : "💾"} Save API settings
              </button>
              <button className="btn btn-ghost" disabled={testing || busy} onClick={test}>
                {testing ? <span className="spinner" /> : "🧪"} Test connection
              </button>
            </div>

            {testResult && (
              <div className={`notice mt-4 ${testResult.ok ? "notice-ok" : "notice-err"}`}>
                {testResult.message || (testResult.ok ? "Endpoint reachable." : "Test failed.")}
                {testResult.auth_verified === false && (
                  <span className="mt-1 block">
                    Note: this test only checks the endpoint is reachable and responds in the
                    expected format. Your API key authentication is verified on the first real
                    order — test with your cheapest product first.
                  </span>
                )}
              </div>
            )}

            <div className="mt-4 space-y-2 text-sm muted">
              <p>
                1️⃣ Map each API product in <b>Manage Product</b> with its exact supplier PID
                and plan remote durations. 2️⃣ Keep supplier balance funded. 3️⃣ Place one
                cheapest test order yourself before selling.
              </p>
              <p>
                If a purchase outcome is ever unknown, the bot will <b>not</b> retry
                automatically (that could spend balance twice) — check the supplier panel,
                then use Retry or manual delivery in Key History.
              </p>
            </div>
          </>
        )}
      </Card>
    </div>
  );
}
