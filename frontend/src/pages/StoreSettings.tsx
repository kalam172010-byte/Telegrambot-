import { useEffect, useState } from "react";
import { post, put } from "../api";
import {
  BRAND, Ctx, asArray, paiseToRupeeInput, rupeesToPaise, useAction, useLoad,
} from "../lib";
import { Card, ErrorBox, Field, Loading, PageHead, Toggle } from "../ui";
import BotConnection from "./BotConnection";

interface CustomButton {
  label: string;
  url: string;
  emoji: string;
  order: number;
  enabled: boolean;
}

const TEXT_FIELDS: { key: string; label: string; hint?: string; placeholder?: string }[] = [
  { key: "shop_name", label: "Shop name", placeholder: BRAND },
  { key: "tagline", label: "Tagline", placeholder: "Instant keys, best prices ⚡" },
  { key: "support_username", label: "Support username", hint: "(Telegram @username)", placeholder: "@support" },
  { key: "update_channel_link", label: "Update channel link", placeholder: "https://t.me/…" },
  { key: "how_to_use_link", label: "How-to-use link", placeholder: "https://…" },
  { key: "dashboard_url", label: "Dashboard URL", placeholder: "https://your-app.onrender.com" },
  { key: "private_admin_channel_id", label: "Private admin channel ID", hint: "(order alerts go here)" },
  { key: "public_feedback_channel_id", label: "Public feedback channel ID" },
  { key: "public_feedback_link", label: "Public feedback link", placeholder: "https://t.me/…" },
];

const MONEY_FIELDS: { key: string; label: string }[] = [
  { key: "min_deposit_paise", label: "Minimum deposit ₹" },
  { key: "max_deposit_paise", label: "Maximum deposit ₹" },
  { key: "referral_bonus_paise", label: "Referral bonus ₹" },
  { key: "daily_gift_min_paise", label: "Daily gift minimum ₹" },
  { key: "daily_gift_max_paise", label: "Daily gift maximum ₹" },
];

const NUMBER_FIELDS: { key: string; label: string; hint?: string }[] = [
  { key: "deposit_qr_expiry_minutes", label: "Deposit QR expiry (minutes)" },
  { key: "spin_cooldown_hours", label: "Spin cooldown (hours)" },
];

export default function StoreSettings({ ctx }: { ctx: Ctx }) {
  const settings = useLoad<any>("/api/store-settings");
  const { busy, run } = useAction(ctx);
  const [form, setForm] = useState<Record<string, string>>({});
  const [buttons, setButtons] = useState<CustomButton[]>([]);
  const [dirty, setDirty] = useState(false);
  const [testResult, setTestResult] = useState<any | null>(null);
  const [testing, setTesting] = useState(false);

  useEffect(() => {
    const d = settings.data;
    if (!d || dirty) return;
    const next: Record<string, string> = {};
    for (const f of TEXT_FIELDS) next[f.key] = d[f.key] ?? "";
    next.how_to_use_text = d.how_to_use_text ?? "";
    for (const f of MONEY_FIELDS) next[f.key] = paiseToRupeeInput(d[f.key]);
    for (const f of NUMBER_FIELDS) next[f.key] = d[f.key] != null ? String(d[f.key]) : "";
    setForm(next);
    setButtons(
      asArray(d.custom_buttons).map((b: any, i: number) => ({
        label: b.label || "",
        url: b.url || "",
        emoji: b.emoji || "",
        order: b.order ?? i,
        enabled: b.enabled !== false,
      })),
    );
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [settings.data]);

  const set = (key: string, value: string) => {
    setDirty(true);
    setForm((f) => ({ ...f, [key]: value }));
  };

  const setButton = (i: number, patch: Partial<CustomButton>) => {
    setDirty(true);
    setButtons((bs) => bs.map((b, j) => (j === i ? { ...b, ...patch } : b)));
  };

  const moveButton = (i: number, dir: -1 | 1) => {
    const j = i + dir;
    if (j < 0 || j >= buttons.length) return;
    setDirty(true);
    setButtons((bs) => {
      const next = [...bs];
      [next[i], next[j]] = [next[j], next[i]];
      return next.map((b, k) => ({ ...b, order: k }));
    });
  };

  const save = () =>
    run(
      async () => {
        const body: Record<string, any> = { ...(settings.data || {}) };
        for (const f of TEXT_FIELDS) body[f.key] = (form[f.key] || "").trim();
        body.how_to_use_text = form.how_to_use_text || "";
        for (const f of MONEY_FIELDS) body[f.key] = rupeesToPaise(form[f.key] ?? "") ?? 0;
        for (const f of NUMBER_FIELDS) {
          body[f.key] = form[f.key] ? Number(form[f.key]) : 0;
        }
        body.custom_buttons = buttons
          .filter((b) => b.label.trim() || b.url.trim())
          .map((b, i) => ({
            label: b.label.trim(),
            url: b.url.trim(),
            emoji: b.emoji.trim(),
            order: i,
            enabled: b.enabled,
          }));
        await put("/api/store-settings", body);
        setDirty(false);
        return "Store settings saved. The bot menu will use them right away.";
      },
      settings.reload,
    );

  const testAlert = async () => {
    setTesting(true);
    setTestResult(null);
    try {
      const r = await post("/api/store-settings/test-alert", {});
      setTestResult(r);
      if (r?.ok) ctx.flash(r.message || "Test alert sent to your admin channel.");
      else ctx.fail(new Error(r?.message || "Test alert failed. Check the channel ID and that the bot is admin there."));
    } catch (e) {
      ctx.fail(e);
    } finally {
      setTesting(false);
    }
  };

  return (
    <div className="space-y-4">
      <PageHead
        icon="⚙️"
        title="Store Settings"
        sub="Shop profile, channels, wallet rules, custom bot buttons & bot connection"
        action={
          <button className="btn btn-primary btn-sm" disabled={busy || !settings.data} onClick={save}>
            {busy ? <span className="spinner" /> : "💾"} Save settings
          </button>
        }
      />

      <ErrorBox error={settings.error} onRetry={settings.reload} />
      {settings.loading && !settings.data ? (
        <Loading label="Loading store settings…" />
      ) : (
        <>
          <Card title="🏪 Shop Profile & Channels">
            <div className="grid gap-3 sm:grid-cols-2">
              {TEXT_FIELDS.map((f) => (
                <Field key={f.key} label={f.label} hint={f.hint}>
                  <input
                    value={form[f.key] || ""}
                    placeholder={f.placeholder}
                    onChange={(e) => set(f.key, e.target.value)}
                  />
                </Field>
              ))}
              <Field label="How-to-use text" hint="(shown inside the bot)" className="sm:col-span-2">
                <textarea
                  rows={4}
                  value={form.how_to_use_text || ""}
                  placeholder={"1. Choose a product\n2. Pay & get your key instantly\n3. Paste the key in the panel"}
                  onChange={(e) => set("how_to_use_text", e.target.value)}
                />
              </Field>
            </div>
            <div className="mt-4 flex flex-wrap items-center gap-2">
              <button className="btn btn-ghost" disabled={testing} onClick={testAlert}>
                {testing ? <span className="spinner" /> : "🔔"} Send test alert
              </button>
              <span className="text-sm muted">
                Sends a test message to your private admin channel (save first if you just changed it).
              </span>
            </div>
            {testResult && (
              <div className={`notice mt-3 ${testResult.ok ? "notice-ok" : "notice-err"}`}>
                {testResult.message || (testResult.ok ? "Test alert sent." : "Test alert failed.")}
                {testResult.results && (
                  <pre className="mt-2 overflow-x-auto whitespace-pre-wrap text-xs">
                    {typeof testResult.results === "string"
                      ? testResult.results
                      : JSON.stringify(testResult.results, null, 2)}
                  </pre>
                )}
              </div>
            )}
          </Card>

          <Card title="👛 Wallet, Deposit & Rewards">
            <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
              {MONEY_FIELDS.map((f) => (
                <Field key={f.key} label={f.label}>
                  <input
                    type="number" min="0" step="any"
                    value={form[f.key] || ""}
                    onChange={(e) => set(f.key, e.target.value)}
                  />
                </Field>
              ))}
              {NUMBER_FIELDS.map((f) => (
                <Field key={f.key} label={f.label} hint={f.hint}>
                  <input
                    type="number" min="0" step="any"
                    value={form[f.key] || ""}
                    onChange={(e) => set(f.key, e.target.value)}
                  />
                </Field>
              ))}
            </div>
            <p className="mt-3 text-sm muted">
              Money values are entered in ₹ and saved in paise. Set a value to 0 to disable
              that reward/limit where applicable.
            </p>
          </Card>

          <Card
            title="🔘 Custom Bot Buttons"
            action={
              <button
                className="btn btn-ghost btn-sm"
                onClick={() => {
                  setDirty(true);
                  setButtons((bs) => [...bs, { label: "", url: "", emoji: "", order: bs.length, enabled: true }]);
                }}
              >
                ➕ Add button
              </button>
            }
          >
            {buttons.length === 0 ? (
              <p className="text-sm muted">
                No custom buttons yet. Add links like “📢 Updates Channel” or “🎥 How to Use”
                to show in the bot main menu.
              </p>
            ) : (
              <div className="space-y-2">
                {buttons.map((b, i) => (
                  <div key={i} className="rowcard">
                    <div className="grid gap-2 sm:grid-cols-[5rem_1fr_1fr]">
                      <Field label="Emoji">
                        <input value={b.emoji} placeholder="📢"
                          onChange={(e) => setButton(i, { emoji: e.target.value })} />
                      </Field>
                      <Field label="Button label">
                        <input value={b.label} placeholder="Updates Channel"
                          onChange={(e) => setButton(i, { label: e.target.value })} />
                      </Field>
                      <Field label="URL">
                        <input value={b.url} placeholder="https://t.me/…"
                          onChange={(e) => setButton(i, { url: e.target.value })} />
                      </Field>
                    </div>
                    <div className="mt-2 flex flex-wrap items-center gap-2">
                      <Toggle checked={b.enabled} onChange={(v) => setButton(i, { enabled: v })} label="Enabled" />
                      <span className="text-xs muted">Order {i + 1}</span>
                      <span className="ml-auto flex gap-1.5">
                        <button className="btn btn-ghost btn-sm" disabled={i === 0}
                          onClick={() => moveButton(i, -1)} aria-label="Move up">⬆️</button>
                        <button className="btn btn-ghost btn-sm" disabled={i === buttons.length - 1}
                          onClick={() => moveButton(i, 1)} aria-label="Move down">⬇️</button>
                        <button
                          className="btn btn-danger btn-sm"
                          onClick={() => {
                            setDirty(true);
                            setButtons((bs) => bs.filter((_, j) => j !== i));
                          }}
                        >
                          Remove
                        </button>
                      </span>
                    </div>
                  </div>
                ))}
              </div>
            )}
          </Card>

          <div className="flex flex-wrap gap-2">
            <button className="btn btn-primary flex-1 sm:flex-none" disabled={busy} onClick={save}>
              {busy ? <span className="spinner" /> : "💾"} Save store settings
            </button>
            {dirty && <span className="self-center text-sm text-amber-300">● Unsaved changes</span>}
          </div>
        </>
      )}

      <BotConnection ctx={ctx} />
    </div>
  );
}
