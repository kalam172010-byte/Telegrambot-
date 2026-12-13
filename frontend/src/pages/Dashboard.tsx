import { useMemo, useState } from "react";
import {
  BRAND, BRAND_BOT, Ctx, asArray, fmtDate, inrFromPaise, moneyOf, num, str,
  todayISO, useLoad,
} from "../lib";
import { Badge, Card, Chips, Empty, ErrorBox, Loading, SearchBar, StatCard } from "../ui";
import { post } from "../api";

export default function Dashboard({ ctx }: { ctx: Ctx }) {
  const [dateInput, setDateInput] = useState(todayISO());
  const [date, setDate] = useState(todayISO());
  const [invSearch, setInvSearch] = useState("");
  const [invFilter, setInvFilter] = useState("all");
  const [fbBusy, setFbBusy] = useState("");
  const [fbMessage, setFbMessage] = useState("");

  const dash = useLoad<any>(`/api/dashboard?date=${encodeURIComponent(date)}`, "/api/dashboard");
  const health = useLoad<any>("/api/admin/health-diagnostics");
  // Fallback inventory source if the dashboard payload has none yet.
  const products = useLoad<any[]>("/api/products");
  const d = dash.data || {};
  const bot = d.bot || {};
  const preservation = d.connection_preservation || {};

  const inventory = useMemo(() => {
    let rows = asArray(d.inventory);
    if (!rows.length) {
      rows = asArray(products.data).flatMap((p: any) => {
        const plans = asArray(p.plans);
        if (!plans.length) {
          return [{
            product_id: p.id, product_name: p.name, plan_id: null, plan_label: "",
            source: p.fulfilment_source || "local",
            stock: p.available ?? 0,
            price_paise: p.price != null ? Math.round(Number(p.price) * 100) : null,
            reseller_price_paise: null,
          }];
        }
        return plans.map((pl: any) => ({
          product_id: p.id, product_name: p.name, plan_id: pl.id,
          plan_label: pl.duration_label || "",
          source: p.fulfilment_source || "local",
          stock: pl.stock ?? p.available ?? 0,
          price_paise: pl.user_price_paise ?? null,
          reseller_price_paise: pl.reseller_price_paise ?? null,
        }));
      });
    }
    const q = invSearch.trim().toLowerCase();
    return rows.filter((r: any) => {
      const source = String(r.source || "local").toLowerCase();
      const isApi = source === "api" || source === "supplier";
      if (invFilter === "api" && !isApi) return false;
      if (invFilter === "local" && isApi) return false;
      if (!q) return true;
      return `${r.product_name || ""} ${r.plan_label || ""}`.toLowerCase().includes(q);
    });
  }, [d.inventory, products.data, invSearch, invFilter]);

  const recentOrders = asArray(d.recent_orders);
  const payments = asArray(d.payments ?? d.recent_payments).filter((p: any) => {
    const provider = String(p.provider || p.method || "").toLowerCase();
    return provider.includes("famgateway") || provider.includes("fampay")
      || provider.includes("kalam pay");
  });
  const activity = asArray(d.activity ?? d.recent_activity);
  const botUsername = str(bot.bot_username, bot.username);

  const stats: { icon: string; label: string; value: string; accent?: boolean }[] = [
    { icon: "crown", label: "Resellers", value: String(num(d.resellers, d.total_resellers)), accent: true },
    { icon: "👥", label: "Users", value: String(num(d.users, d.total_users)) },
    { icon: "🛒", label: "Today Sold", value: String(num(d.today_sold, d.sold_today)) },
    {
      icon: "💰", label: "Today Revenue",
      value: d.today_revenue_paise != null
        ? inrFromPaise(d.today_revenue_paise)
        : moneyOf(d, "today_revenue_paise", "today_revenue"),
    },
    { icon: "bank", label: "Deposits", value: String(num(d.deposits_count, d.deposits, d.today_deposits)) },
    { icon: "api", label: "API Instant Key Delivery", value: String(num(d.api_instant_deliveries, d.api_deliveries)) },
    { icon: "👛", label: "Total Wallet Balance", value: inrFromPaise(num(d.total_wallet_balance_paise)) },
    { icon: "🌅", label: "Opening Balance", value: inrFromPaise(num(d.opening_balance_paise)) },
  ];

  const quickActions: { icon: string; label: string; view: Parameters<Ctx["go"]>[0] }[] = [
    { icon: "🎮", label: "Add Product", view: "products" },
    { icon: "🔑", label: "Key History", view: "key-history" },
    { icon: "bank", label: "Top-ups", view: "topups" },
    { icon: "👥", label: "Members & Wallets", view: "members" },
    { icon: "📣", label: "Broadcast", view: "broadcast" },
    { icon: "⚙️", label: "Store Settings", view: "store" },
  ];

  return (
    <div className="space-y-4">
      <div className="fade-up flex flex-wrap items-center gap-3 px-0.5">
        <div className="min-w-0 flex-1">
          <h2 className="flex items-center gap-2 text-xl font-black tracking-tight text-white sm:text-2xl">
            <span className="online-dot inline-block h-2.5 w-2.5 flex-none rounded-full bg-emerald-400" />
            LIVE DASHBOARD FEED
          </h2>
          <p className="mt-0.5 text-sm muted">
            {BRAND} • {botUsername ? `@${botUsername.replace(/^@/, "")}` : BRAND_BOT}
            {d.date ? ` • Showing ${d.date}` : ""}
          </p>
        </div>
        <button className="btn btn-ghost btn-sm" onClick={() => dash.reload()} disabled={dash.loading}>
          {dash.loading ? <span className="spinner" /> : "↻"} Refresh
        </button>
      </div>


      <Card>
        <form
          className="flex flex-wrap items-end gap-2"
          onSubmit={(e) => { e.preventDefault(); setDate(dateInput || todayISO()); }}
        >
          <div className="min-w-[10rem] flex-1">
            <label className="lbl">📅 Date</label>
            <input type="date" value={dateInput} onChange={(e) => setDateInput(e.target.value)} />
          </div>
          <button type="submit" className="btn btn-primary">Filter</button>
          <button
            type="button"
            className="btn btn-ghost"
            onClick={() => { setDateInput(todayISO()); setDate(todayISO()); }}
          >
            Today
          </button>
        </form>
      </Card>

      <ErrorBox error={dash.error} onRetry={dash.reload} />
      {dash.loading && !dash.data ? (
        <Loading label="Loading dashboard…" />
      ) : (
        <>
          <div className="grid grid-cols-2 gap-3 md:grid-cols-4">
            {stats.map((s) => (
              <StatCard key={s.label} icon={s.icon} label={s.label} value={s.value} accent={s.accent} />
            ))}
          </div>

          <div className="grid grid-cols-2 gap-3 md:grid-cols-4">
            <StatCard icon="🧾" label="Total Orders" value={num(d.total_orders)} />
            <StatCard icon="💸" label="Total Revenue" value={moneyOf(d, "total_revenue_paise", "total_revenue")} />
            <StatCard icon="🔑" label="Available Keys" value={num(d.available_keys)} />
            <StatCard icon="⚠️" label="Supplier Review" value={num(d.supplier_review_orders)} />
          </div>

          {preservation.sqlite_production_warning && (
            <Card title="⚠️ Connection preservation warning">
              <p className="text-sm text-rose-200">
                This deployment is using temporary SQLite on Render. Data stays
                permanent only after Firebase backup is configured below
                (service-account JSON + permanent SECRET_KEY in Render
                Environment) and the first Backup to Firebase succeeds.
                Do not disconnect the bot or gateways.
              </p>
            </Card>
          )}

          <Card title="🛡️ Connection Preservation">
            <div className="flex flex-wrap gap-2 text-sm">
              <Badge status={preservation.bot_connected ? "online" : "disconnected"} />
              <span>Telegram bot {preservation.bot_connected ? "connected" : "not connected"}</span>
              <Badge status={preservation.famgateway_configured ? "active" : "disabled"} />
              <span>FamGateway {preservation.famgateway_configured ? "connected" : "not configured"}</span>
              <Badge status={preservation.kalam_pay_configured ? "active" : "disabled"} />
              <span>Kalam Pay {preservation.kalam_pay_configured ? "connected" : "not configured"}</span>
              <span>Built-in FamPay {preservation.builtin_fampay_configured ? "connected" : "not configured"}</span>
              <span className="muted">Primary: {preservation.primary_gateway === "builtin_fampay" ? "Built-in FamPay" : preservation.primary_gateway === "kalam_pay" ? "Kalam Pay" : "FamGateway"}</span>
              <span className="muted">
                Database: {preservation.database_type || "unknown"}
                {preservation.database_persistent ? " (persistent)" : ""}
              </span>
            </div>
            <p className="mt-2 text-sm muted">
              Website updates preserve bot, FamGateway, Kalam Pay and built-in FamPay connections. Only explicit
              Disconnect/Delete in the dashboard removes them.
            </p>
          </Card>

          <Card
            title="System Health / Diagnostics"
            action={
              <button className="btn btn-ghost btn-sm" onClick={() => health.reload()} disabled={health.loading}>
                {health.loading ? <span className="spinner" /> : "↻"} Check
              </button>
            }
          >
            {health.error ? (
              <p className="text-sm text-rose-300">Diagnostics unavailable: {String(health.error)}</p>
            ) : !health.data ? (
              <p className="text-sm muted">Checking system health…</p>
            ) : (
              <div className="space-y-2 text-sm">
                <div className="flex flex-wrap gap-2">
                  <Badge status={health.data.ok ? "online" : "error"} />
                  <span>{health.data.ok ? "All checks healthy" : "Action needed — see warnings below"}</span>
                  <span className="muted">Version: {health.data.app?.commit ? String(health.data.app.commit).slice(0, 12) : "not exposed by deployment"}</span>
                  <span className="muted">Database: {health.data.database?.type}{health.data.database?.persistent ? " (persistent)" : ""}</span>
                </div>
                <div className="flex flex-wrap gap-x-4 gap-y-1 muted">
                  <span>Bot: {health.data.bot?.online ? "online" : health.data.bot?.connected ? "connected, heartbeat stale" : "disconnected"} ({health.data.bot?.runner || "none"})</span>
                  <span>Heartbeat: {health.data.bot?.heartbeat_age_seconds != null ? `${health.data.bot.heartbeat_age_seconds}s ago` : "never"}</span>
                  <span>Primary gateway: {health.data.payments?.primary_gateway}</span>
                  <span>Pending: {health.data.payments?.pending?.orders ?? 0} orders, {health.data.payments?.pending?.deposits ?? 0} deposits, {health.data.payments?.pending?.payment_links ?? 0} links</span>
                  <span>IMAP: {health.data.imap?.status || "not configured"}</span>
                  <span>Firebase: {health.data.firebase?.enabled ? "enabled" : "not enabled"}</span>
                  <span className="break-all">Public URL: {health.data.app?.public_base_url || "not detected"}</span>
                </div>
                <div className="space-y-2 rounded-xl border border-white/10 p-3">
                  <div className="flex flex-wrap items-center gap-2">
                    <span className="font-semibold">🔥 Firebase permanent database</span>
                    <Badge status={health.data.firebase_backup?.generation_id ? "online" : health.data.firebase_backup?.configured ? "pending" : "disabled"} />
                    <span className="muted">
                      {health.data.firebase_backup?.generation_id
                        ? `Backup saved • ${health.data.firebase_backup?.total_rows ?? 0} rows • ${health.data.firebase_backup?.last_backup_at ? fmtDate(health.data.firebase_backup.last_backup_at) : ""}`
                        : health.data.firebase_backup?.configured
                          ? "Configured — no backup yet"
                          : "Not configured yet"}
                    </span>
                  </div>
                  {health.data.firebase_backup?.setup_needed && (
                    <p className="muted">{health.data.firebase_backup.setup_needed}</p>
                  )}
                  {health.data.firebase_backup?.last_restore_at && (
                    <p className="muted">Last restore: {fmtDate(health.data.firebase_backup.last_restore_at)}</p>
                  )}
                  {fbMessage && <p>{fbMessage}</p>}
                  <div className="flex flex-wrap gap-2">
                    <button
                      className="btn btn-primary btn-sm"
                      disabled={!!fbBusy}
                      onClick={async () => {
                        setFbBusy("backup"); setFbMessage("");
                        try {
                          const r: any = await post("/api/admin/firebase-backup", {});
                          setFbMessage(`✅ Backup to Firebase complete (${r.total_rows ?? 0} rows). Data is permanent now.`);
                          health.reload();
                        } catch (e: any) {
                          setFbMessage(`⚠️ ${e?.message || "Firebase backup failed"}`);
                        } finally { setFbBusy(""); }
                      }}
                    >
                      {fbBusy === "backup" ? <span className="spinner" /> : "🔥"} Backup to Firebase now
                    </button>
                    <button
                      className="btn btn-ghost btn-sm"
                      disabled={!!fbBusy}
                      onClick={async () => {
                        if (!window.confirm("Restore data from Firebase? Current local data is first snapshotted to Firebase, then replaced by the latest Firebase backup.")) return;
                        setFbBusy("restore"); setFbMessage("");
                        try {
                          const r: any = await post("/api/admin/firebase-restore", { confirm: true });
                          setFbMessage(`✅ Restored from Firebase (${r.total_rows ?? 0} rows). Refreshing…`);
                          health.reload(); dash.reload();
                        } catch (e: any) {
                          setFbMessage(`⚠️ ${e?.message || "Firebase restore failed; local data untouched"}`);
                        } finally { setFbBusy(""); }
                      }}
                    >
                      {fbBusy === "restore" ? <span className="spinner" /> : "↩️"} Restore from Firebase
                    </button>
                  </div>
                </div>
                {asArray(health.data.warnings).map((w: any, i: number) => (
                  <p key={i} className="text-rose-200">⚠️ {String(w)}</p>
                ))}
                {health.data.bot?.last_error && (
                  <p className="text-rose-300">Bot error: {health.data.bot.last_error}</p>
                )}
              </div>
            )}
          </Card>

          <Card
            title="🤖 Bot Status"
            action={
              <button className="btn btn-ghost btn-sm" onClick={() => ctx.go("store")}>
                Bot connection
              </button>
            }
          >
            <div className="flex flex-wrap items-center gap-3">
              <span className={`h-3 w-3 flex-none rounded-full ${bot.status === "online" ? "online-dot bg-emerald-400" : "bg-zinc-500"}`} />
              <Badge status={bot.status || "disconnected"} />
              <span className="font-semibold">
                {botUsername ? `@${botUsername.replace(/^@/, "")}` : `Not connected yet — connect ${BRAND_BOT} in Store Settings`}
              </span>
            </div>
            {bot.last_error && <p className="mt-2 text-sm text-rose-300">{bot.last_error}</p>}
          </Card>

          <Card title="🚀 Quick Actions">
            <div className="grid grid-cols-2 gap-2 sm:grid-cols-3">
              {quickActions.map((a) => (
                <button key={a.label} className="btn btn-ghost !justify-start" onClick={() => ctx.go(a.view)}>
                  <span>{a.icon}</span> {a.label}
                </button>
              ))}
            </div>
          </Card>

          <Card title="📦 Inventory">
            <div className="space-y-3">
              <SearchBar value={invSearch} onChange={setInvSearch} placeholder="Search product or plan…" />
              <Chips
                value={invFilter}
                onChange={setInvFilter}
                options={[
                  { value: "all", label: "All" },
                  { value: "api", label: "API" },
                  { value: "local", label: "🗄️ Local stock" },
                ]}
              />
              {inventory.length === 0 ? (
                <Empty>No inventory matches. Add products in Manage Product.</Empty>
              ) : (
                <div className="grid gap-2 md:grid-cols-2">
                  {inventory.map((r: any, i: number) => {
                    const source = String(r.source || "local").toLowerCase();
                    const isApi = source === "api" || source === "supplier";
                    const stock = r.stock ?? r.available;
                    return (
                      <div key={`${r.product_id}-${r.plan_id ?? i}`} className="rowcard">
                        <div className="flex flex-wrap items-center gap-2">
                          <b className="min-w-0 flex-1">{r.product_name || "Product"}</b>
                          <Badge status={isApi ? "api" : "local"} />
                        </div>
                        <div className="mt-1 text-sm muted">
                          {r.plan_label ? `${r.plan_label} • ` : ""}
                          {isApi ? "Instant API delivery" : `Stock: ${stock ?? 0}`}
                          {r.price_paise != null ? ` • User ${inrFromPaise(r.price_paise)}` : ""}
                          {r.reseller_price_paise != null ? ` • Reseller ${inrFromPaise(r.reseller_price_paise)}` : ""}
                        </div>
                      </div>
                    );
                  })}
                </div>
              )}
            </div>
          </Card>

          <div className="grid gap-4 lg:grid-cols-2">
            <Card
              title="🧾 Recent Orders"
              action={<button className="btn btn-ghost btn-sm" onClick={() => ctx.go("key-history")}>Key History</button>}
            >
              {recentOrders.length === 0 ? <Empty>No orders yet.</Empty> : (
                <div className="space-y-2">
                  {recentOrders.slice(0, 8).map((o: any) => (
                    <div key={o.id} className="rowcard flex flex-wrap items-center gap-2 text-sm">
                      <b>#{o.id}</b>
                      <span className="min-w-0 flex-1">
                        {o.product_name || "Order"}
                        {o.plan_label ? ` • ${o.plan_label}` : ""}
                      </span>
                      <span>{moneyOf(o, "amount_paise", "amount")}</span>
                      <Badge status={o.status} />
                    </div>
                  ))}
                </div>
              )}
            </Card>
            <Card
              title="Recent Payments"
              action={<button className="btn btn-ghost btn-sm" onClick={() => ctx.go("payments")}>Payments</button>}
            >
              {payments.length === 0 ? <Empty>No gateway payments yet.</Empty> : (
                <div className="space-y-2">
                  {payments.slice(0, 8).map((p: any, i: number) => (
                    <div key={p.id ?? i} className="rowcard flex flex-wrap items-center gap-2 text-sm">
                      <span className="min-w-0 flex-1 break-all">
                        {String(p.provider || "").toLowerCase().includes("built-in") ? "Own FamPay QR" : String(p.provider || "").toLowerCase().includes("kalam") ? "Kalam Pay QR" : "FamPay QR"}
                        {p.utr ? ` • UTR ${p.utr}` : ""}
                      </span>
                      <span>{moneyOf(p, "amount_paise", "amount")}</span>
                      <Badge status={p.status} />
                    </div>
                  ))}
                </div>
              )}
            </Card>
          </div>

          <Card
            title="📜 Recent Activity"
            action={<button className="btn btn-ghost btn-sm" onClick={() => ctx.go("profile")}>Full log</button>}
          >
            {activity.length === 0 ? <Empty>No activity yet.</Empty> : (
              <div className="space-y-2">
                {activity.slice(0, 8).map((a: any, i: number) => (
                  <div key={a.id ?? i} className="rowcard text-sm">
                    <b>{a.event || "Event"}</b>
                    {a.detail ? <span className="muted"> — {a.detail}</span> : null}
                    {a.created_at && <div className="mt-0.5 text-xs muted">{fmtDate(a.created_at)}</div>}
                  </div>
                ))}
              </div>
            )}
          </Card>
        </>
      )}
    </div>
  );
}
