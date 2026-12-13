import { useEffect, useState } from "react";
import { post } from "../api";
import { BRAND_BOT, Ctx, fmtDate, str, useAction, useLoad } from "../lib";
import { Badge, Card, ErrorBox, Field, Loading, useConfirm } from "../ui";

/** Telegram bot connection — shown in Store Settings and My Profile. */
export default function BotConnection({ ctx }: { ctx: Ctx }) {
  const conn = useLoad<any>("/api/bot/connection");
  const { busy, run } = useAction(ctx);
  const [confirm, confirmEl] = useConfirm();
  const [form, setForm] = useState({ bot_token: "", api_key: "", admin_chat_ids: "" });
  const d = conn.data || {};
  const username = str(d.bot_username, d.username);

  useEffect(() => {
    if (conn.data) {
      setForm((f) => ({ ...f, admin_chat_ids: conn.data.admin_chat_ids || "" }));
    }
    const t = setInterval(() => conn.reload(), 20000);
    return () => clearInterval(t);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [conn.data?.bot_username, conn.data?.status]);

  const connect = () => {
    if (!form.bot_token.trim() && !username) {
      ctx.fail(new Error("Paste your bot token from @BotFather first."));
      return;
    }
    run(
      async () => {
        await post("/api/bot/connect", form);
        setForm((f) => ({ ...f, bot_token: "", api_key: "" }));
        return "Bot connected. The 24/7 worker will come online within a few seconds.";
      },
      conn.reload,
    );
  };

  const disconnect = async () => {
    if (!(await confirm({
      title: "Disconnect the bot?",
      body: "Customers will not be able to buy until you reconnect. Your products, keys and orders stay saved.",
      confirmLabel: "Disconnect bot",
      danger: true,
    }))) return;
    run(async () => {
      await post("/api/bot/disconnect", {});
      return "Bot disconnected.";
    }, conn.reload);
  };

  return (
    <Card title="🤖 Bot Connection">
      {confirmEl}
      <ErrorBox error={conn.error} onRetry={conn.reload} />
      {conn.loading && !conn.data ? (
        <Loading label="Checking bot status…" />
      ) : (
        <>
          <div className="mb-4 flex flex-wrap items-center gap-3">
            <span className={`h-3 w-3 flex-none rounded-full ${d.status === "online" ? "online-dot bg-emerald-400" : "bg-zinc-500"}`} />
            <Badge status={d.status || "disconnected"} />
            <span className="font-semibold">
              {username ? `@${username.replace(/^@/, "")}` : `Not connected — connect ${BRAND_BOT} below`}
            </span>
            {d.bot_token_masked && <span className="text-sm muted">Token: {d.bot_token_masked}</span>}
            {d.last_heartbeat && (
              <span className="text-sm muted">Worker heartbeat: {fmtDate(d.last_heartbeat)}</span>
            )}
            {d.last_error && <p className="w-full text-sm text-rose-300">{d.last_error}</p>}
          </div>
          <div className="grid gap-3">
            <Field label="Telegram Bot Token" hint="(from @BotFather, stored encrypted, never shown again)">
              <input
                type="password"
                autoComplete="new-password"
                placeholder={username ? "Saved — paste a new token to replace" : "123456:ABC-DEF…"}
                value={form.bot_token}
                onChange={(e) => setForm({ ...form, bot_token: e.target.value })}
              />
            </Field>
            <Field label="API Key" hint="(optional)">
              <input
                type="password"
                autoComplete="new-password"
                value={form.api_key}
                onChange={(e) => setForm({ ...form, api_key: e.target.value })}
              />
            </Field>
            <Field label="Admin Chat IDs" hint="(comma separated; message your bot /myid to get yours)">
              <input
                placeholder="123456789,987654321"
                value={form.admin_chat_ids}
                onChange={(e) => setForm({ ...form, admin_chat_ids: e.target.value })}
              />
            </Field>
          </div>
          <div className="mt-4 flex flex-wrap gap-2">
            <button className="btn btn-primary" disabled={busy} onClick={connect}>
              {busy ? <span className="spinner" /> : "🔌"} Connect Bot
            </button>
            <button
              className="btn btn-ghost"
              disabled={busy}
              onClick={() => run(async () => {
                await post("/api/bot/reconnect", {});
                return "Reconnect requested.";
              }, conn.reload)}
            >
              ↻ Reconnect
            </button>
            <button className="btn btn-danger" disabled={busy} onClick={disconnect}>
              Disconnect
            </button>
          </div>
          <p className="mt-3 text-sm muted">
            The bot runs in a separate 24/7 worker process, so it keeps selling even when
            this dashboard is closed. Status turns “online” when the worker heartbeat is fresh.
          </p>
        </>
      )}
    </Card>
  );
}
