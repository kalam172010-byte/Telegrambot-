import { useMemo, useState } from "react";
import { del, post, put } from "../api";
import { Ctx, asArray, fmtDay, inrFromRupees, useAction, useLoad } from "../lib";
import { Badge, Card, Chips, Empty, ErrorBox, Field, Loading, Modal, Toggle, useConfirm } from "../ui";

/** License-key stock management (add / bulk / generate / edit / delete). */
export default function KeysManager({ ctx }: { ctx: Ctx }) {
  const products = useLoad<any[]>("/api/products");
  const [status, setStatus] = useState("");
  const keys = useLoad<any[]>(`/api/keys${status ? `?status=${encodeURIComponent(status)}` : ""}`);
  const { busy, run } = useAction(ctx);
  const [confirm, confirmEl] = useConfirm();

  const [form, setForm] = useState({
    product_id: "", plan_id: "", key_value: "", price: "",
    is_reseller: false, reseller_name: "", expires_at: "",
  });
  const [bulk, setBulk] = useState("");
  const [gen, setGen] = useState({ count: "10", prefix: "GAME" });
  const [editing, setEditing] = useState<any | null>(null);
  const [editValue, setEditValue] = useState("");

  const productList = asArray(products.data);
  const selectedProduct = useMemo(
    () => productList.find((p: any) => String(p.id) === form.product_id),
    [productList, form.product_id],
  );
  const plans = asArray(selectedProduct?.plans);

  const base = () => ({
    product_id: Number(form.product_id),
    ...(form.plan_id ? { plan_id: Number(form.plan_id) } : {}),
    price: form.price ? Number(form.price) : null,
    is_reseller: form.is_reseller,
    reseller_name: form.reseller_name,
    expires_at: form.expires_at || null,
  });

  const act = (fn: () => Promise<any>, msg: (r: any) => string) => {
    if (!form.product_id) { ctx.fail(new Error("Choose a product first.")); return; }
    run(async () => msg(await fn()), async () => { await keys.reload(); await products.reload(); });
  };

  return (
    <div className="space-y-4">
      {confirmEl}
      <Card title="🔑 License Keys — Add / Bulk / Generate">
        <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
          <Field label="Product">
            <select
              value={form.product_id}
              onChange={(e) => setForm({ ...form, product_id: e.target.value, plan_id: "" })}
            >
              <option value="">Choose product…</option>
              {productList.map((p: any) => (
                <option key={p.id} value={p.id}>
                  {p.name}{p.price != null ? ` — ${inrFromRupees(p.price)}` : ""}
                </option>
              ))}
            </select>
          </Field>
          <Field label="Plan" hint="(optional)">
            <select
              value={form.plan_id}
              onChange={(e) => setForm({ ...form, plan_id: e.target.value })}
              disabled={!plans.length}
            >
              <option value="">{plans.length ? "Any / no plan" : "No plans on this product"}</option>
              {plans.map((pl: any) => (
                <option key={pl.id} value={pl.id}>{pl.duration_label || `Plan #${pl.id}`}</option>
              ))}
            </select>
          </Field>
          <Field label="Price override ₹" hint="(optional)">
            <input type="number" min="0" step="any" value={form.price}
              onChange={(e) => setForm({ ...form, price: e.target.value })} />
          </Field>
          <Field label="Expiry date" hint="(optional)">
            <input type="date" value={form.expires_at}
              onChange={(e) => setForm({ ...form, expires_at: e.target.value })} />
          </Field>
          <Field label="Reseller name" hint="(optional)">
            <input value={form.reseller_name}
              onChange={(e) => setForm({ ...form, reseller_name: e.target.value })} />
          </Field>
          <div className="flex items-end pb-1">
            <Toggle
              checked={form.is_reseller}
              onChange={(v) => setForm({ ...form, is_reseller: v })}
              label="Reseller key"
            />
          </div>
        </div>

        <div className="mt-4 grid gap-4 lg:grid-cols-3">
          <div>
            <Field label="Single key">
              <input placeholder="Key value" value={form.key_value}
                onChange={(e) => setForm({ ...form, key_value: e.target.value })} />
            </Field>
            <button
              className="btn btn-primary mt-2 w-full"
              disabled={busy || !form.key_value.trim()}
              onClick={() => act(
                () => post("/api/keys", { ...base(), key_value: form.key_value.trim() }),
                () => "Key added.",
              )}
            >
              Add key manually
            </button>
          </div>
          <div>
            <Field label="Bulk upload" hint="(one key per line, or CSV first column)">
              <textarea rows={3} placeholder={"KEY-1\nKEY-2\nKEY-3"}
                value={bulk} onChange={(e) => setBulk(e.target.value)} />
            </Field>
            <label className="btn btn-ghost mt-2 flex w-full cursor-pointer">
              📄 Upload .txt/.csv file
              <input type="file" accept=".txt,.csv" className="hidden" onChange={async (e) => {
                const f = e.target.files?.[0];
                if (f) setBulk(await f.text());
                e.target.value = "";
              }} />
            </label>
            <button
              className="btn btn-primary mt-2 w-full"
              disabled={busy || !bulk.trim()}
              onClick={() => act(
                () => post("/api/keys/bulk", { ...base(), keys_text: bulk }),
                (r) => `${r.added ?? 0} keys added, ${r.skipped_duplicates ?? 0} duplicates skipped.`,
              )}
            >
              Upload keys
            </button>
          </div>
          <div>
            <div className="grid grid-cols-2 gap-2">
              <Field label="Count">
                <input type="number" min="1" value={gen.count}
                  onChange={(e) => setGen({ ...gen, count: e.target.value })} />
              </Field>
              <Field label="Prefix">
                <input value={gen.prefix} onChange={(e) => setGen({ ...gen, prefix: e.target.value })} />
              </Field>
            </div>
            <button
              className="btn btn-primary mt-2 w-full"
              disabled={busy}
              onClick={() => act(
                () => post("/api/keys/generate", { ...base(), count: Number(gen.count) || 0, prefix: gen.prefix }),
                (r) => `${r.generated ?? 0} keys generated.`,
              )}
            >
              Generate keys
            </button>
          </div>
        </div>
      </Card>

      <Card title="🗄️ Key Stock">
        <Chips
          value={status}
          onChange={setStatus}
          options={[
            { value: "", label: "All" },
            { value: "available", label: "Available" },
            { value: "reserved", label: "Reserved" },
            { value: "sold", label: "Sold" },
            { value: "disabled", label: "Disabled" },
          ]}
        />
        <div className="mt-3">
          <ErrorBox error={keys.error} onRetry={keys.reload} />
          {keys.loading && !keys.data ? <Loading label="Loading keys…" /> : (
            <div className="space-y-2">
              {asArray(keys.data).map((k: any) => (
                <div key={k.id} className="rowcard flex flex-wrap items-center gap-2 text-sm">
                  <code className="min-w-0 break-all text-cyan-100">{k.key_value}</code>
                  <span className="muted">
                    {k.product_name || ""}
                    {k.plan_label ? ` • ${k.plan_label}` : ""}
                  </span>
                  {k.is_reseller && <span className="text-amber-300">👑 {k.reseller_name || "Reseller"}</span>}
                  {k.expires_at && <span className="muted">Expires {fmtDay(k.expires_at)}</span>}
                  <span className="ml-auto flex flex-wrap items-center gap-2">
                    <Badge status={k.status} />
                    <button
                      className="btn btn-ghost btn-sm"
                      disabled={busy}
                      onClick={() => { setEditing(k); setEditValue(k.key_value || ""); }}
                    >
                      Edit
                    </button>
                    <button
                      className="btn btn-danger btn-sm"
                      disabled={busy}
                      onClick={async () => {
                        if (!(await confirm({
                          title: "Delete this key?",
                          body: "The key will be removed from stock permanently.",
                          confirmLabel: "Delete key",
                          danger: true,
                        }))) return;
                        run(async () => { await del(`/api/keys/${k.id}`); return "Key deleted."; }, keys.reload);
                      }}
                    >
                      Delete
                    </button>
                  </span>
                </div>
              ))}
              {!asArray(keys.data).length && !keys.error && <Empty>No keys in this view.</Empty>}
            </div>
          )}
        </div>
      </Card>

      {editing && (
        <Modal title="✏️ Edit key" onClose={() => setEditing(null)}>
          <Field label="Key value">
            <input value={editValue} onChange={(e) => setEditValue(e.target.value)} autoFocus />
          </Field>
          <div className="mt-5 flex flex-wrap gap-2">
            <button
              className="btn btn-primary flex-1"
              disabled={busy || !editValue.trim()}
              onClick={() => run(
                async () => {
                  await put(`/api/keys/${editing.id}`, { key_value: editValue.trim() });
                  setEditing(null);
                  return "Key updated.";
                },
                keys.reload,
              )}
            >
              Save key
            </button>
            <button className="btn btn-ghost flex-1" onClick={() => setEditing(null)}>Cancel</button>
          </div>
        </Modal>
      )}
    </div>
  );
}
