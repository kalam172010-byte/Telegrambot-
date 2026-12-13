import { useState } from "react";
import { post } from "../api";
import {
  BRAND, BRAND_BOT, Ctx, asArray, fmtDate, str, useAction, useLoad,
} from "../lib";
import { Badge, Card, Empty, ErrorBox, Field, Loading, PageHead, useConfirm } from "../ui";
import BotConnection from "./BotConnection";

export default function Profile({ ctx }: { ctx: Ctx }) {
  const profile = useLoad<any>("/api/admin/profile");
  const activity = useLoad<any>("/api/activity");
  const { busy, run } = useAction(ctx);
  const [confirm, confirmEl] = useConfirm();
  const [pw, setPw] = useState({ current: "", next: "", confirm: "" });

  const p = profile.data || {};
  const adminName = str(p.name, p.username, p.admin_name, "Admin");
  const rows = asArray(activity.data, "activity");

  const changePassword = () => {
    if (!pw.current) { ctx.fail(new Error("Enter your current password.")); return; }
    if (pw.next.length < 8) { ctx.fail(new Error("New password must be at least 8 characters.")); return; }
    if (pw.next !== pw.confirm) { ctx.fail(new Error("New passwords do not match.")); return; }
    run(async () => {
      await post("/api/admin/change-password", {
        current_password: pw.current,
        new_password: pw.next,
      });
      setPw({ current: "", next: "", confirm: "" });
      return "Admin password changed. Use the new password next time you sign in.";
    });
  };

  const signOut = async () => {
    if (!(await confirm({
      title: "Sign out?",
      body: "You will need your admin password to sign back in. The bot keeps running 24/7.",
      confirmLabel: "Sign out",
    }))) return;
    ctx.signOut();
  };

  return (
    <div className="space-y-4">
      {confirmEl}
      <PageHead icon="profile" title="My Profile" sub="Admin account, bot status, password & activity" />

      <Card>
        <div className="flex flex-wrap items-center gap-4">
          <span className="flex h-16 w-16 flex-none items-center justify-center rounded-full border border-amber-300/50 bg-gradient-to-br from-amber-400/30 to-amber-700/30 text-3xl shadow-[0_0_24px_rgba(251,191,36,0.25)]">
            K
          </span>
          <div className="min-w-0 flex-1">
            <h3 className="brand-grad text-xl font-black">{BRAND}</h3>
            <p className="text-sm muted">{BRAND_BOT}</p>
            <p className="mt-1 text-sm">
              Signed in as <b>{adminName}</b>
              {p.role ? <> • <Badge status={p.role} tone="gold" /></> : null}
              {p.created_at ? <span className="muted"> • Since {fmtDate(p.created_at)}</span> : null}
            </p>
            {profile.error && (
              <p className="mt-1 text-sm text-amber-300">
                Profile details unavailable ({profile.error}) — everything else still works.
              </p>
            )}
          </div>
          <button className="btn btn-danger" onClick={signOut}>🚪 Sign Out</button>
        </div>
        <div className="mt-4 grid grid-cols-2 gap-2 sm:grid-cols-4">
          <button className="btn btn-ghost" onClick={() => ctx.go("dashboard")}>📊 Dashboard</button>
          <button className="btn btn-ghost" onClick={() => ctx.go("products")}>🎮 Products &amp; Keys</button>
          <button className="btn btn-ghost" onClick={() => ctx.go("key-history")}>🧾 Key History</button>
          <button className="btn btn-ghost" onClick={() => ctx.go("store")}>⚙️ Store Settings</button>
        </div>
      </Card>

      <BotConnection ctx={ctx} />

      <Card title="🔐 Change Admin Password">
        <div className="grid gap-3 sm:grid-cols-3">
          <Field label="Current password">
            <input type="password" autoComplete="current-password" value={pw.current}
              onChange={(e) => setPw({ ...pw, current: e.target.value })} />
          </Field>
          <Field label="New password" hint="(min 8 characters)">
            <input type="password" autoComplete="new-password" value={pw.next}
              onChange={(e) => setPw({ ...pw, next: e.target.value })} />
          </Field>
          <Field label="Confirm new password">
            <input type="password" autoComplete="new-password" value={pw.confirm}
              onChange={(e) => setPw({ ...pw, confirm: e.target.value })} />
          </Field>
        </div>
        <button className="btn btn-primary mt-4" disabled={busy} onClick={changePassword}>
          {busy ? <span className="spinner" /> : "🔐"} Change password
        </button>
      </Card>

      <Card
        title="📜 Activity Log"
        action={
          <button className="btn btn-ghost btn-sm" onClick={() => activity.reload()} disabled={activity.loading}>
            {activity.loading ? <span className="spinner" /> : "↻"} Refresh
          </button>
        }
      >
        <ErrorBox error={activity.error} onRetry={activity.reload} />
        {activity.loading && !activity.data ? <Loading label="Loading activity…" /> : (
          <div className="space-y-2">
            {rows.slice(0, 50).map((a: any, i: number) => (
              <div key={a.id ?? i} className="rowcard text-sm">
                <b>{a.event || "Event"}</b>
                {a.detail ? <span className="muted"> — {a.detail}</span> : null}
                {a.created_at && <div className="mt-0.5 text-xs muted">{fmtDate(a.created_at)}</div>}
              </div>
            ))}
            {!rows.length && !activity.error && <Empty>No activity yet.</Empty>}
          </div>
        )}
      </Card>
    </div>
  );
}
