import { post } from "../api";
import { Ctx, asArray, fmtDay, inrFromPaise, useAction, useLoad } from "../lib";
import { Badge, Card, Empty, ErrorBox, Loading, PageHead, useConfirm } from "../ui";

function memberName(m: any): string {
  return m.username
    ? `@${String(m.username).replace(/^@/, "")}`
    : m.first_name || `ID ${m.telegram_id ?? m.id}`;
}

export default function Resellers({ ctx }: { ctx: Ctx }) {
  const data = useLoad<any>("/api/resellers");
  const { busy, run } = useAction(ctx);
  const [confirm, confirmEl] = useConfirm();

  const payload = data.data || {};
  const requests = asArray(payload.requests ?? payload.pending_requests ?? payload.applications);
  let members = asArray(payload.members ?? payload.resellers ?? payload.approved);
  if (!requests.length && !members.length && Array.isArray(payload)) {
    members = payload.filter((m: any) => m.is_reseller || m.reseller_status === "approved" || m.reseller_status === "active");
    requests.push(
      ...payload.filter((m: any) => ["pending", "requested"].includes(String(m.reseller_status || ""))),
    );
  }

  const act = async (
    m: any,
    action: "approve" | "reject" | "enable" | "disable",
    title: string,
    body: string,
    danger = false,
  ) => {
    if (!(await confirm({ title, body, confirmLabel: title.split(" ")[0], danger }))) return;
    const memberId = m.telegram_id ?? m.member_id ?? m.id;
    run(
      async () => {
        await post(`/api/resellers/${memberId}/${action}`, {});
        const done = { approve: "approved", reject: "rejected", enable: "enabled", disable: "disabled" }[action];
        return `${memberName(m)} — reseller ${done}.`;
      },
      data.reload,
    );
  };

  const row = (m: any, buttons: React.ReactNode) => (
    <div key={m.member_id ?? m.id} className="rowcard fade-up">
      <div className="flex flex-wrap items-center gap-2">
        <span className="flex h-10 w-10 flex-none items-center justify-center rounded-full bg-amber-400/15 text-lg">
          👑
        </span>
        <div className="min-w-0 flex-1">
          <b className="block truncate">
            {m.first_name || memberName(m)}
            {m.username && m.first_name ? (
              <span className="muted"> @{String(m.username).replace(/^@/, "")}</span>
            ) : null}
          </b>
          <span className="text-xs muted">
            ID {m.telegram_id ?? m.member_id ?? m.id}
            {m.created_at ? ` • Joined ${fmtDay(m.created_at)}` : ""}
          </span>
        </div>
        {m.reseller_status && <Badge status={m.reseller_status} />}
        {m.banned && <Badge status="banned" />}
      </div>
      <div className="mt-2 flex flex-wrap gap-x-4 gap-y-1 text-sm muted">
        <span>👛 Wallet <b className="text-teal-300">{inrFromPaise(m.wallet_balance_paise)}</b></span>
        <span>🏦 Deposited {inrFromPaise(m.total_deposited_paise)}</span>
        <span>🛒 Spent {inrFromPaise(m.total_spent_paise)}</span>
      </div>
      <div className="mt-2.5 flex flex-wrap gap-2">{buttons}</div>
    </div>
  );

  return (
    <div className="space-y-4">
      {confirmEl}
      <PageHead
        icon="👑"
        title="Resellers"
        sub="Approve reseller requests — resellers buy at reseller plan prices"
        action={
          <button className="btn btn-ghost btn-sm" onClick={() => data.reload()} disabled={data.loading}>
            {data.loading ? <span className="spinner" /> : "↻"} Refresh
          </button>
        }
      />
      <ErrorBox error={data.error} onRetry={data.reload} />
      {data.loading && !data.data ? (
        <Loading label="Loading resellers…" />
      ) : (
        <>
          <Card title={`📥 Reseller Requests (${requests.length})`}>
            {requests.length === 0 ? (
              <Empty>No pending reseller requests.</Empty>
            ) : (
              <div className="grid gap-2 lg:grid-cols-2">
                {requests.map((m: any) =>
                  row(m, (
                    <>
                      <button
                        className="btn btn-primary btn-sm"
                        disabled={busy}
                        onClick={() => act(m, "approve",
                          `Approve ${memberName(m)} as reseller?`,
                          "They will immediately get reseller prices on all plans.")}
                      >
                        ✅ Approve
                      </button>
                      <button
                        className="btn btn-danger btn-sm"
                        disabled={busy}
                        onClick={() => act(m, "reject",
                          `Reject ${memberName(m)}'s request?`,
                          "They stay a normal member at user prices.",
                          true)}
                      >
                        Reject
                      </button>
                    </>
                  )),
                )}
              </div>
            )}
          </Card>

          <Card title={`👑 Active Resellers (${members.length})`}>
            {members.length === 0 ? (
              <Empty>No resellers yet. Approved requests will appear here.</Empty>
            ) : (
              <div className="grid gap-2 lg:grid-cols-2">
                {members.map((m: any) => {
                  const disabled =
                    m.reseller_status === "disabled" || m.is_reseller === false;
                  return row(m, (
                    <>
                      {disabled ? (
                        <button
                          className="btn btn-primary btn-sm"
                          disabled={busy}
                          onClick={() => act(m, "enable",
                            `Enable reseller ${memberName(m)}?`,
                            "Reseller prices will apply to their purchases again.")}
                        >
                          ✅ Enable reseller
                        </button>
                      ) : (
                        <button
                          className="btn btn-danger btn-sm"
                          disabled={busy}
                          onClick={() => act(m, "disable",
                            `Disable reseller ${memberName(m)}?`,
                            "They keep their account and wallet, but pay normal user prices until re-enabled.",
                            true)}
                        >
                          ⏸️ Disable reseller
                        </button>
                      )}
                      <button className="btn btn-ghost btn-sm" onClick={() => ctx.go("members")}>
                        👛 Wallet
                      </button>
                    </>
                  ));
                })}
              </div>
            )}
          </Card>
        </>
      )}
    </div>
  );
}
