import {
 BRAND, Ctx, asArray, fmtDate, str, useLoad,
} from "../lib";
import { Badge, Card, Empty, ErrorBox, Loading, PageHead, useConfirm } from "../ui";
import BotConnection from "./BotConnection";

export default function Profile({ ctx }: { ctx: Ctx }) {
 const profile = useLoad<any>("/api/admin/profile");
 const activity = useLoad<any>("/api/activity");
 const [confirm, confirmEl] = useConfirm();

 const p = profile.data || {};
 const adminName = str(p.name, p.username, p.admin_name, "Admin");
 const rows = asArray(activity.data, "activity");

 const signOut = async () => {
 if (!(await confirm({
 title: "Sign out?",
 body: "You will sign back in with your Firebase email/password or Google. The bot keeps running 24/7.",
 confirmLabel: "Sign out",
 }))) return;
 ctx.signOut();
 };

 return (
 <div className="space-y-4">
 {confirmEl}
 <PageHead icon="profile" title="My Profile" sub="Admin account, bot status and activity" />

 <Card>
 <div className="flex flex-wrap items-center gap-4">
 <span className="profile-avatar">
 K
 </span>
 <div className="min-w-0 flex-1">
 <h3 className="text-[#202124] text-xl font-medium">{BRAND}</h3>
 {p.firebase_email ? <p className="text-sm muted">{p.firebase_email}</p> : null}
 <p className="mt-1 text-sm">
 Signed in as <b>{adminName}</b>
 {p.role ? <> • <Badge status={p.role} tone="gold" /></> : null}
 {p.created_at ? <span className="muted"> • Since {fmtDate(p.created_at)}</span> : null}
 </p>
 {profile.error && (
 <p className="mt-1 text-sm text-[#b06000]">
 Profile details unavailable ({profile.error}) — everything else still works.
 </p>
 )}
 </div>
 <button className="btn btn-danger" onClick={signOut}> Sign Out</button>
 </div>
 <div className="mt-4 grid grid-cols-2 gap-2 sm:grid-cols-4">
 <button className="btn btn-ghost" onClick={() => ctx.go("dashboard")}> Dashboard</button>
 <button className="btn btn-ghost" onClick={() => ctx.go("products")}> Products &amp; Keys</button>
 <button className="btn btn-ghost" onClick={() => ctx.go("key-history")}> Key History</button>
 <button className="btn btn-ghost" onClick={() => ctx.go("store")}> Store Settings</button>
 </div>
 </Card>

 <BotConnection ctx={ctx} />

<Card
 title="Activity Log"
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
