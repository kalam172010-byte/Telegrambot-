import { useMemo, useState } from "react";
import { post } from "../api";
import { BRAND, BRAND_BOT, Ctx, asArray, fmtDate, uid, useAction, useLoad } from "../lib";
import {
  Badge, Card, Empty, ErrorBox, Field, Loading, Modal, PageHead,
} from "../ui";

const TARGETS = [
  { value: "all", label: "👥 All members" },
  { value: "non_resellers", label: "🙋 Users only" },
  { value: "resellers", label: "👑 Resellers only" },
];

export default function Broadcast({ ctx }: { ctx: Ctx }) {
  const broadcasts = useLoad<any>("/api/broadcasts");
  const members = useLoad<any>("/api/members");
  const { busy, run } = useAction(ctx);

  const [form, setForm] = useState({
    message: "", button_label: "", button_url: "", target: "all",
  });
  // One id per compose: retries of the same send are duplicate-safe.
  const [clientRequestId, setClientRequestId] = useState(() => uid());
  const [confirming, setConfirming] = useState(false);

  const history = asArray(broadcasts.data, "broadcasts");
  const memberRows = asArray(members.data, "members");

  const recipientCount = useMemo(() => {
    const active = memberRows.filter((m: any) => !m.banned);
    if (form.target === "resellers") return active.filter((m: any) => m.is_reseller).length;
    if (form.target === "non_resellers") return active.filter((m: any) => !m.is_reseller).length;
    return active.length;
  }, [memberRows, form.target]);

  const targetLabel = TARGETS.find((t) => t.value === form.target)?.label || form.target;

  const validate = (): boolean => {
    if (!form.message.trim()) { ctx.fail(new Error("Write a broadcast message first.")); return false; }
    if ((form.button_label.trim() && !form.button_url.trim()) ||
        (!form.button_label.trim() && form.button_url.trim())) {
      ctx.fail(new Error("Button needs both a label and a URL (or leave both empty)."));
      return false;
    }
    if (form.button_url.trim() && !/^https?:\/\//i.test(form.button_url.trim())) {
      ctx.fail(new Error("Button URL must start with https://"));
      return false;
    }
    return true;
  };

  const send = () => {
    setConfirming(false);
    run(
      async () => {
        const r: any = await post("/api/broadcasts", {
          message: form.message.trim(),
          button_label: form.button_label.trim(),
          button_url: form.button_url.trim(),
          target: form.target,
          client_request_id: clientRequestId,
        });
        // Next compose gets a fresh id.
        setClientRequestId(uid());
        setForm({ message: "", button_label: "", button_url: "", target: form.target });
        const total = r?.total_count ?? r?.broadcast?.total_count;
        return total != null
          ? `Broadcast queued for ${total} recipients. Watch sent/failed counts below.`
          : "Broadcast queued. Watch sent/failed counts below.";
      },
      broadcasts.reload,
    );
  };

  return (
    <div className="space-y-4">
      <PageHead
        icon="📣"
        title="Broadcast"
        sub={`Send a message to your ${BRAND} bot members`}
      />

      <div className="grid gap-4 lg:grid-cols-2">
        <Card title="✍️ Compose">
          <div className="grid gap-3">
            <Field label="Message *">
              <textarea
                rows={6}
                value={form.message}
                placeholder={"🔥 New stock added!\n⚡ Instant delivery — order now 👇"}
                onChange={(e) => setForm({ ...form, message: e.target.value })}
              />
            </Field>
            <Field label="Send to">
              <div className="flex flex-wrap gap-2">
                {TARGETS.map((t) => (
                  <button
                    key={t.value}
                    type="button"
                    className={`check-pill ${form.target === t.value ? "on" : ""}`}
                    onClick={() => setForm({ ...form, target: t.value })}
                  >
                    {t.label}
                  </button>
                ))}
              </div>
            </Field>
            <div className="grid gap-3 sm:grid-cols-2">
              <Field label="Button label" hint="(optional)">
                <input value={form.button_label} placeholder="🛒 Buy Now"
                  onChange={(e) => setForm({ ...form, button_label: e.target.value })} />
              </Field>
              <Field label="Button URL" hint="(optional)">
                <input value={form.button_url} placeholder="https://t.me/…"
                  onChange={(e) => setForm({ ...form, button_url: e.target.value })} />
              </Field>
            </div>
            <div className="notice notice-info">
              {members.loading && !members.data
                ? "Counting recipients…"
                : members.error
                  ? "Recipient count unavailable right now — the server will still target the selected group."
                  : <>📬 This will go to about <b>{recipientCount}</b> {targetLabel.replace(/^\S+\s/, "").toLowerCase()} (banned members excluded).</>}
            </div>
            <button
              className="btn btn-primary w-full"
              disabled={busy}
              onClick={() => { if (validate()) setConfirming(true); }}
            >
              {busy ? <span className="spinner" /> : "📣"} Review &amp; Send Broadcast
            </button>
          </div>
        </Card>

        <Card title="👀 Preview">
          <div className="mx-auto max-w-sm rounded-2xl border border-cyan-400/25 bg-[#0b1a2e] p-3.5 shadow-[0_0_28px_rgba(34,211,238,0.12)]">
            <div className="mb-2 flex items-center gap-2.5">
              <span className="flex h-9 w-9 items-center justify-center rounded-full bg-gradient-to-br from-cyan-500 to-teal-600 text-base">
                ⚡
              </span>
              <div className="min-w-0">
                <b className="block truncate text-sm">{BRAND}</b>
                <span className="text-xs muted">{BRAND_BOT}</span>
              </div>
            </div>
            <div className="whitespace-pre-wrap break-words rounded-xl bg-black/30 px-3 py-2.5 text-sm leading-relaxed">
              {form.message.trim() || <span className="muted">Your message preview appears here…</span>}
            </div>
            {form.button_label.trim() && (
              <div className="mt-2 rounded-xl bg-gradient-to-r from-cyan-600/70 to-teal-600/70 px-3 py-2.5 text-center text-sm font-bold">
                {form.button_label.trim()}
              </div>
            )}
          </div>
          <p className="mt-3 text-center text-sm muted">
            Target: {targetLabel}
            {!members.error && members.data ? ` • ~${recipientCount} recipients` : ""}
          </p>
        </Card>
      </div>

      <Card
        title="🗂️ Broadcast History"
        action={
          <button className="btn btn-ghost btn-sm" onClick={() => broadcasts.reload()} disabled={broadcasts.loading}>
            {broadcasts.loading ? <span className="spinner" /> : "↻"} Refresh
          </button>
        }
      >
        <ErrorBox error={broadcasts.error} onRetry={broadcasts.reload} />
        {broadcasts.loading && !broadcasts.data ? <Loading label="Loading broadcasts…" /> : (
          <div className="space-y-2">
            {history.map((b: any) => (
              <div key={b.id} className="rowcard">
                <div className="whitespace-pre-wrap break-words text-sm">
                  {String(b.message || "").slice(0, 280)}
                  {String(b.message || "").length > 280 ? "…" : ""}
                </div>
                <div className="mt-2 flex flex-wrap items-center gap-2 text-sm muted">
                  <Badge status={b.status || "queued"} />
                  <span>Target: {b.target || "all"}</span>
                  <span>📬 Total {b.total_count ?? 0}</span>
                  <span className="text-emerald-300">✅ Sent {b.sent_count ?? 0}</span>
                  <span className="text-rose-300">❌ Failed {b.failed_count ?? 0}</span>
                  {b.created_at && <span>{fmtDate(b.created_at)}</span>}
                </div>
              </div>
            ))}
            {!history.length && !broadcasts.error && <Empty>No broadcasts sent yet.</Empty>}
          </div>
        )}
      </Card>

      {confirming && (
        <Modal title="📣 Send this broadcast?" onClose={() => setConfirming(false)}>
          <div className="space-y-3 text-sm">
            <div className="whitespace-pre-wrap break-words rounded-xl bg-black/30 px-3 py-2.5 leading-relaxed">
              {form.message.trim()}
            </div>
            {form.button_label.trim() && (
              <p className="muted break-all">
                Button: <b className="text-cyan-200">{form.button_label.trim()}</b> → {form.button_url.trim()}
              </p>
            )}
            <p>
              Send to <b>{targetLabel}</b>
              {!members.error && members.data ? <> — about <b>{recipientCount}</b> people</> : null}.
              This cannot be unsent.
            </p>
          </div>
          <div className="mt-5 flex flex-wrap gap-2">
            <button className="btn btn-primary flex-1" disabled={busy} onClick={send}>
              📣 Yes, send now
            </button>
            <button className="btn btn-ghost flex-1" onClick={() => setConfirming(false)}>
              Keep editing
            </button>
          </div>
        </Modal>
      )}
    </div>
  );
}
