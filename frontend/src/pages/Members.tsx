import { useState } from "react";
import { post } from "../api";
import {
  Ctx, asArray, fmtDay, inrFromPaise, rupeesToPaise, uid, useAction, useLoad,
} from "../lib";
import {
  Badge, Card, Empty, ErrorBox, Field, Loading, Modal, PageHead, SearchBar, useConfirm,
} from "../ui";

export default function Members({ ctx }: { ctx: Ctx }) {
  const [searchInput, setSearchInput] = useState("");
  const [search, setSearch] = useState("");
  const members = useLoad<any>(
    `/api/members${search ? `?search=${encodeURIComponent(search)}` : ""}`,
  );
  const { busy, run } = useAction(ctx);
  const [confirm, confirmEl] = useConfirm();

  const [walletFor, setWalletFor] = useState<any | null>(null);
  const [walletForm, setWalletForm] = useState({ type: "credit", amount: "", reason: "" });

  const rows = asArray(members.data, "members");

  const submitWallet = async () => {
    if (!walletFor) return;
    const paise = rupeesToPaise(walletForm.amount);
    if (!paise || paise <= 0) { ctx.fail(new Error("Enter an amount above ₹0.")); return; }
    if (!walletForm.reason.trim()) { ctx.fail(new Error("A reason is required for wallet changes.")); return; }
    const delta = walletForm.type === "credit" ? paise : -paise;
    const name = walletFor.username ? `@${walletFor.username}` : walletFor.first_name || `ID ${walletFor.telegram_id}`;
    if (!(await confirm({
      title: `${walletForm.type === "credit" ? "Credit" : "Debit"} ${inrFromPaise(paise)}?`,
      body: (
        <>
          {walletForm.type === "credit" ? "Add" : "Remove"} <b>{inrFromPaise(paise)}</b>{" "}
          {walletForm.type === "credit" ? "to" : "from"} {name}&apos;s wallet.
          <br />Reason: {walletForm.reason.trim()}
          <br />Current balance: {inrFromPaise(walletFor.wallet_balance_paise)}
        </>
      ),
      confirmLabel: walletForm.type === "credit" ? "Credit wallet" : "Debit wallet",
      danger: walletForm.type === "debit",
    }))) return;
    const id = walletFor.telegram_id ?? walletFor.id;
    const clientRequestId = uid();
    run(
      async () => {
        await post(`/api/members/${id}/wallet-adjust`, {
          amount_paise: delta,
          reason: walletForm.reason.trim(),
          idempotency_key: clientRequestId,
        });
        setWalletFor(null);
        setWalletForm({ type: "credit", amount: "", reason: "" });
        return `Wallet ${walletForm.type === "credit" ? "credited" : "debited"} ${inrFromPaise(paise)} for ${name}.`;
      },
      members.reload,
    );
  };

  const toggleBan = async (m: any) => {
    const name = m.username ? `@${m.username}` : m.first_name || `ID ${m.telegram_id}`;
    if (!(await confirm({
      title: m.banned ? `Unban ${name}?` : `Ban ${name}?`,
      body: m.banned
        ? "They will be able to use the bot and buy again."
        : "They will be blocked from using the bot. Their wallet balance stays saved.",
      confirmLabel: m.banned ? "Unban member" : "Ban member",
      danger: !m.banned,
    }))) return;
    run(
      async () => {
        await post(`/api/members/${m.telegram_id ?? m.id}/${m.banned ? "unban" : "ban"}`, {});
        return m.banned ? `${name} unbanned.` : `${name} banned.`;
      },
      members.reload,
    );
  };

  return (
    <div className="space-y-4">
      {confirmEl}
      <PageHead
        icon="👥"
        title="Members & Wallets"
        sub={`${rows.length} member${rows.length === 1 ? "" : "s"} — balances, credit/debit, ban control`}
        action={
          <button className="btn btn-ghost btn-sm" onClick={() => members.reload()} disabled={members.loading}>
            {members.loading ? <span className="spinner" /> : "↻"} Refresh
          </button>
        }
      />
      <Card>
        <SearchBar
          value={searchInput}
          onChange={setSearchInput}
          placeholder="Search username, name or Telegram ID…"
          onSubmit={() => setSearch(searchInput.trim())}
        />
      </Card>

      <ErrorBox error={members.error} onRetry={members.reload} />
      {members.loading && !members.data ? (
        <Loading label="Loading members…" />
      ) : (
        <div className="grid gap-2 lg:grid-cols-2">
          {rows.map((m: any) => (
            <div key={m.id} className="rowcard fade-up">
              <div className="flex flex-wrap items-center gap-2">
                <span className="flex h-10 w-10 flex-none items-center justify-center rounded-full bg-cyan-500/15 text-lg">
                  {m.is_reseller ? "👑" : "👤"}
                </span>
                <div className="min-w-0 flex-1">
                  <b className="block truncate">
                    {m.first_name || m.username || "Member"}
                    {m.username ? <span className="muted"> @{String(m.username).replace(/^@/, "")}</span> : null}
                  </b>
                  <span className="text-xs muted">
                    ID {m.telegram_id ?? m.id}
                    {m.language ? ` • ${m.language}` : ""}
                    {m.created_at ? ` • Joined ${fmtDay(m.created_at)}` : ""}
                  </span>
                </div>
                {m.banned && <Badge status="banned" />}
                {m.is_reseller && <Badge status="reseller" />}
                {m.reseller_status && !m.is_reseller && <Badge status={m.reseller_status} />}
              </div>
              <div className="mt-2.5 grid grid-cols-3 gap-2 text-center">
                <div className="rounded-lg bg-black/25 px-1 py-2">
                  <div className="break-words text-sm font-extrabold text-teal-300 sm:text-base">{inrFromPaise(m.wallet_balance_paise)}</div>
                  <div className="text-[0.68rem] muted">Wallet</div>
                </div>
                <div className="rounded-lg bg-black/25 px-1 py-2">
                  <div className="break-words text-sm font-extrabold sm:text-base">{inrFromPaise(m.total_deposited_paise)}</div>
                  <div className="text-[0.68rem] muted">Deposited</div>
                </div>
                <div className="rounded-lg bg-black/25 px-1 py-2">
                  <div className="break-words text-sm font-extrabold sm:text-base">{inrFromPaise(m.total_spent_paise)}</div>
                  <div className="text-[0.68rem] muted">Spent</div>
                </div>
              </div>
              <div className="mt-2.5 flex flex-wrap gap-2">
                <button
                  className="btn btn-primary btn-sm"
                  disabled={busy}
                  onClick={() => {
                    setWalletFor(m);
                    setWalletForm({ type: "credit", amount: "", reason: "" });
                  }}
                >
                  👛 Credit / Debit
                </button>
                <button
                  className={`btn btn-sm ${m.banned ? "btn-ghost" : "btn-danger"}`}
                  disabled={busy}
                  onClick={() => toggleBan(m)}
                >
                  {m.banned ? "✅ Unban" : "🚫 Ban"}
                </button>
              </div>
            </div>
          ))}
          {!rows.length && !members.error && (
            <Card className="lg:col-span-2">
              <Empty>
                {search
                  ? "No members match your search."
                  : "No members yet. They appear here after starting your bot."}
              </Empty>
            </Card>
          )}
        </div>
      )}

      {walletFor && (
        <Modal
          title={`👛 Wallet — ${walletFor.username ? `@${walletFor.username}` : walletFor.first_name || `ID ${walletFor.telegram_id}`}`}
          onClose={() => setWalletFor(null)}
        >
          <p className="mb-3 text-sm muted">
            Current balance: <b className="text-teal-300">{inrFromPaise(walletFor.wallet_balance_paise)}</b>
          </p>
          <div className="mb-3 grid grid-cols-2 gap-2">
            <button
              type="button"
              className={`btn ${walletForm.type === "credit" ? "btn-primary" : "btn-ghost"}`}
              onClick={() => setWalletForm({ ...walletForm, type: "credit" })}
            >
              ➕ Credit (add)
            </button>
            <button
              type="button"
              className={`btn ${walletForm.type === "debit" ? "btn-danger" : "btn-ghost"}`}
              onClick={() => setWalletForm({ ...walletForm, type: "debit" })}
            >
              ➖ Debit (remove)
            </button>
          </div>
          <div className="grid gap-3">
            <Field label="Amount ₹">
              <input type="number" min="0" step="any" value={walletForm.amount} autoFocus
                placeholder="e.g. 100"
                onChange={(e) => setWalletForm({ ...walletForm, amount: e.target.value })} />
            </Field>
            <Field label="Reason *" hint="(saved in the wallet history)">
              <input value={walletForm.reason} placeholder="e.g. Bonus, refund, correction…"
                onChange={(e) => setWalletForm({ ...walletForm, reason: e.target.value })} />
            </Field>
          </div>
          <div className="mt-5 flex flex-wrap gap-2">
            <button className="btn btn-primary flex-1" disabled={busy} onClick={submitWallet}>
              Review &amp; {walletForm.type === "credit" ? "credit" : "debit"}
            </button>
            <button className="btn btn-ghost flex-1" onClick={() => setWalletFor(null)}>Cancel</button>
          </div>
        </Modal>
      )}
    </div>
  );
}
