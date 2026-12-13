import { useMemo, useState } from "react";
import { del, post, put } from "../api";
import {
  Ctx, asArray, inrFromPaise, inrFromRupees, paiseToRupeeInput,
  rupeesToPaise, str, useAction, useLoad,
} from "../lib";
import {
  Badge, Card, Empty, ErrorBox, Field, Loading, Modal, PageHead,
  SearchBar, Toggle, useConfirm,
} from "../ui";
import KeysManager from "./Keys";

const DEVICE_OPTIONS = [
  { value: "all", label: "All Devices" },
  { value: "android_non_root", label: "Android Non-Root" },
  { value: "android_root", label: "Android Root" },
  { value: "ios", label: "iOS" },
  { value: "custom", label: "Custom / Other" },
];

interface PlanForm {
  id?: number;
  duration_label: string;
  user_price: string;
  reseller_price: string;
  remote_duration: string;
  active: boolean;
}

interface ProductForm {
  name: string;
  platform: string;
  description: string;
  price: string;
  active: boolean;
  fulfilment_source: string;
  supplier_product_id: string;
  supplier_duration: string;
  device_types: string[];
  custom_device_label: string;
  display_position: string;
  custom_emoji_id: string;
  channel_link: string;
  plans: PlanForm[];
}

const blankPlan = (): PlanForm => ({
  duration_label: "", user_price: "", reseller_price: "", remote_duration: "", active: true,
});

const blankForm = (): ProductForm => ({
  name: "", platform: "", description: "", price: "", active: true,
  fulfilment_source: "local", supplier_product_id: "", supplier_duration: "",
  device_types: [], custom_device_label: "", display_position: "",
  custom_emoji_id: "", channel_link: "", plans: [blankPlan()],
});

function formFromProduct(p: any): ProductForm {
  const plans = asArray(p.plans).map((pl: any) => ({
    id: pl.id,
    duration_label: pl.duration_label || "",
    user_price: paiseToRupeeInput(pl.user_price_paise),
    reseller_price: paiseToRupeeInput(pl.reseller_price_paise),
    remote_duration: pl.remote_duration || "",
    active: pl.active !== false,
  }));
  return {
    name: p.name || "",
    platform: p.platform || "",
    description: p.description || "",
    price: p.price != null ? String(p.price) : "",
    active: p.active !== false,
    fulfilment_source: p.fulfilment_source || "local",
    supplier_product_id: p.supplier_product_id || "",
    supplier_duration: p.supplier_duration || "",
    device_types: asArray<string>(p.device_types),
    custom_device_label: p.custom_device_label || "",
    display_position: p.display_position != null ? String(p.display_position) : "",
    custom_emoji_id: p.custom_emoji_id || "",
    channel_link: p.channel_link || "",
    plans: plans.length ? plans : [blankPlan()],
  };
}

function bodyFromForm(f: ProductForm) {
  const plans = f.plans
    .filter((pl) => pl.duration_label.trim() || pl.user_price || pl.reseller_price || pl.id)
    .map((pl, i) => ({
      ...(pl.id ? { id: pl.id } : {}),
      duration_label: pl.duration_label.trim(),
      user_price_paise: rupeesToPaise(pl.user_price) ?? 0,
      reseller_price_paise: rupeesToPaise(pl.reseller_price) ?? rupeesToPaise(pl.user_price) ?? 0,
      remote_duration: pl.remote_duration.trim(),
      active: pl.active,
      position: i,
    }));
  const firstPlanPrice = plans.length ? plans[0].user_price_paise / 100 : null;
  return {
    name: f.name.trim(),
    platform: f.platform.trim(),
    description: f.description.trim(),
    price: f.price ? Number(f.price) : firstPlanPrice ?? 0,
    active: f.active,
    fulfilment_source: f.fulfilment_source,
    supplier_product_id: f.supplier_product_id.trim(),
    supplier_duration: f.supplier_duration.trim(),
    device_types: f.device_types,
    custom_device_label: f.custom_device_label.trim(),
    display_position: f.display_position ? Number(f.display_position) : 0,
    custom_emoji_id: f.custom_emoji_id.trim(),
    channel_link: f.channel_link.trim(),
    plans,
  };
}

export default function Products({ ctx }: { ctx: Ctx }) {
  const products = useLoad<any[]>("/api/products");
  const { busy, run } = useAction(ctx);
  const [confirm, confirmEl] = useConfirm();
  const [search, setSearch] = useState("");
  const [form, setForm] = useState<ProductForm | null>(null);
  const [editingId, setEditingId] = useState<number | null>(null);

  // Scan / import
  const [importText, setImportText] = useState("");
  const [importFormat, setImportFormat] = useState<"auto" | "csv" | "json">("auto");
  const [updateExisting, setUpdateExisting] = useState(false);
  const [importResult, setImportResult] = useState<any | null>(null);

  const list = asArray(products.data);
  const filtered = useMemo(() => {
    const q = search.trim().toLowerCase();
    if (!q) return list;
    return list.filter((p: any) =>
      `${p.name || ""} ${p.platform || ""} ${p.supplier_product_id || ""}`.toLowerCase().includes(q));
  }, [list, search]);

  const save = () => {
    if (!form) return;
    if (!form.name.trim()) { ctx.fail(new Error("Product name is required.")); return; }
    const body = bodyFromForm(form);
    run(
      async () => {
        if (editingId) await put(`/api/products/${editingId}`, body);
        else await post("/api/products", body);
        setForm(null);
        setEditingId(null);
        return editingId ? "Product updated." : "Product added.";
      },
      products.reload,
    );
  };

  const toggleActive = (p: any) => {
    const body = { ...bodyFromForm(formFromProduct(p)), active: !(p.active !== false) };
    run(
      async () => {
        await put(`/api/products/${p.id}`, body);
        return body.active ? `${p.name} enabled in the bot shop.` : `${p.name} disabled (hidden from the bot shop).`;
      },
      products.reload,
    );
  };

  const remove = async (p: any) => {
    if (!(await confirm({
      title: `Delete ${p.name}?`,
      body: "The product, its plans and its local keys will be removed. This cannot be undone. Use Disable instead if you only want to hide it.",
      confirmLabel: "Delete product",
      danger: true,
    }))) return;
    run(async () => { await del(`/api/products/${p.id}`); return "Product deleted."; }, products.reload);
  };

  const doImport = () => {
    const content = importText.trim();
    if (!content) { ctx.fail(new Error("Paste CSV/JSON content or choose a file first.")); return; }
    const format = importFormat === "auto"
      ? (content.startsWith("[") || content.startsWith("{") ? "json" : "csv")
      : importFormat;
    run(
      async () => {
        const r = await post("/api/products/import", {
          format, content, update_existing: updateExisting,
        });
        setImportResult(r);
        return `Import finished: ${r.created ?? 0} created, ${r.updated ?? 0} updated, ${r.skipped ?? 0} skipped.`;
      },
      products.reload,
    );
  };

  const setPlan = (i: number, patch: Partial<PlanForm>) => {
    if (!form) return;
    setForm({ ...form, plans: form.plans.map((pl, j) => (j === i ? { ...pl, ...patch } : pl)) });
  };

  const deviceOptions = useMemo(() => {
    const known = new Set(DEVICE_OPTIONS.map((d) => d.value));
    const extra = (form?.device_types || [])
      .filter((d) => !known.has(d))
      .map((d) => ({ value: d, label: d }));
    return [...DEVICE_OPTIONS, ...extra];
  }, [form?.device_types]);

  return (
    <div className="space-y-4">
      {confirmEl}
      <PageHead
        icon="🎮"
        title="Manage Product"
        sub={`${list.length} product${list.length === 1 ? "" : "s"} in your shop`}
        action={
          <button
            className="btn btn-primary"
            onClick={() => { setEditingId(null); setForm(blankForm()); }}
          >
            ➕ Add Product
          </button>
        }
      />

      <Card title="🔍 Scan Products — Import">
        <p className="mb-3 text-sm muted">
          Paste or upload a CSV/JSON product list to create many products at once.
          Note: the supplier does not publish a catalog API, so products cannot be
          auto-scanned from the supplier panel — import a list you prepared, or add
          products manually below with their exact supplier PID.
        </p>
        <div className="grid gap-3">
          <Field label="Paste CSV or JSON">
            <textarea
              rows={5}
              placeholder={"name,platform,price,supplier_product_id\nExample Panel,Android,99,1234\n\n— or JSON —\n[{\"name\":\"Example Panel\",\"price\":99}]"}
              value={importText}
              onChange={(e) => setImportText(e.target.value)}
            />
          </Field>
          <div className="flex flex-wrap items-center gap-3">
            <label className="btn btn-ghost cursor-pointer">
              📄 Choose .csv/.json file
              <input
                type="file"
                accept=".csv,.json,.txt"
                className="hidden"
                onChange={async (e) => {
                  const f = e.target.files?.[0];
                  if (f) {
                    setImportText(await f.text());
                    setImportFormat(f.name.toLowerCase().endsWith(".json") ? "json" : "csv");
                  }
                  e.target.value = "";
                }}
              />
            </label>
            <div className="w-36">
              <select value={importFormat} onChange={(e) => setImportFormat(e.target.value as any)}>
                <option value="auto">Format: auto</option>
                <option value="csv">Format: CSV</option>
                <option value="json">Format: JSON</option>
              </select>
            </div>
            <Toggle checked={updateExisting} onChange={setUpdateExisting} label="Update existing products" />
            <button className="btn btn-primary ml-auto" disabled={busy} onClick={doImport}>
              {busy ? <span className="spinner" /> : "🔍"} Scan &amp; Import
            </button>
          </div>
          {importResult && (
            <div className="notice notice-info">
              Created {importResult.created ?? 0} • Updated {importResult.updated ?? 0} •
              Skipped {importResult.skipped ?? 0}
              {asArray(importResult.errors).length > 0 && (
                <ul className="mt-2 list-inside list-disc text-rose-200">
                  {asArray(importResult.errors).slice(0, 10).map((e: any, i: number) => (
                    <li key={i}>{typeof e === "string" ? e : JSON.stringify(e)}</li>
                  ))}
                </ul>
              )}
            </div>
          )}
        </div>
      </Card>

      <Card title={`🛍️ Products (${filtered.length})`}>
        <SearchBar value={search} onChange={setSearch} placeholder="Search by name, platform or PID…" />
        <div className="mt-3">
          <ErrorBox error={products.error} onRetry={products.reload} />
          {products.loading && !products.data ? <Loading label="Loading products…" /> : (
            <div className="space-y-2">
              {filtered.map((p: any) => {
                const isApi = ["supplier", "api"].includes(String(p.fulfilment_source || "").toLowerCase());
                const plans = asArray(p.plans);
                return (
                  <div key={p.id} className="rowcard">
                    <div className="flex flex-wrap items-center gap-2">
                      <div className="min-w-0 flex-1">
                        <b>{p.name}</b>
                        {p.platform && <span className="muted"> ({p.platform})</span>}
                        {p.active === false && <span className="ml-2"><Badge status="disabled" /></span>}
                      </div>
                      <Badge status={isApi ? "api" : "local"} />
                    </div>
                    <div className="mt-1 text-sm muted">
                      {p.price != null ? `${inrFromRupees(p.price)} • ` : ""}
                      {isApi
                        ? `API auto-buy • PID ${p.supplier_product_id || "—"}`
                        : `Local stock • Available ${p.available ?? 0}`}
                      {` • Sold ${p.sold ?? 0}`}
                      {p.display_position != null ? ` • Position ${p.display_position}` : ""}
                      {p.custom_emoji_id ? ` • Emoji ID ${p.custom_emoji_id}` : ""}
                    </div>
                    {asArray(p.device_types).length > 0 && (
                      <div className="mt-1.5 flex flex-wrap gap-1.5">
                        {asArray<string>(p.device_types).map((d) => (
                          <span key={d} className="badge bg-cyan-500/10 text-cyan-200 border-cyan-400/30">
                            {d === "Custom" && p.custom_device_label ? p.custom_device_label : d}
                          </span>
                        ))}
                      </div>
                    )}
                    {plans.length > 0 && (
                      <div className="mt-2 grid gap-1.5 sm:grid-cols-2">
                        {plans.map((pl: any) => (
                          <div key={pl.id} className="rounded-lg bg-black/25 px-2.5 py-1.5 text-sm">
                            <b>{pl.duration_label || "Plan"}</b>
                            <span className="muted">
                              {" "}• User {inrFromPaise(pl.user_price_paise)}
                              {" "}• Reseller {inrFromPaise(pl.reseller_price_paise)}
                              {pl.remote_duration ? ` • Remote: ${pl.remote_duration}` : ""}
                              {pl.active === false ? " • Inactive" : ""}
                            </span>
                          </div>
                        ))}
                      </div>
                    )}
                    {p.channel_link && (
                      <div className="mt-1.5 break-all text-sm">
                        📢 <a href={p.channel_link} target="_blank" rel="noreferrer">{p.channel_link}</a>
                      </div>
                    )}
                    <div className="mt-2.5 flex flex-wrap gap-2">
                      <button
                        className="btn btn-ghost btn-sm"
                        onClick={() => { setEditingId(p.id); setForm(formFromProduct(p)); }}
                      >
                        ✏️ Edit
                      </button>
                      <button className="btn btn-ghost btn-sm" disabled={busy} onClick={() => toggleActive(p)}>
                        {p.active === false ? "✅ Enable" : "⏸️ Disable"}
                      </button>
                      <button className="btn btn-danger btn-sm" disabled={busy} onClick={() => remove(p)}>
                        🗑️ Delete
                      </button>
                    </div>
                  </div>
                );
              })}
              {!filtered.length && !products.error && (
                <Empty>{list.length ? "No products match your search." : "No products yet. Tap Add Product or import a list above."}</Empty>
              )}
            </div>
          )}
        </div>
      </Card>

      <KeysManager ctx={ctx} />

      {form && (
        <Modal
          wide
          title={editingId ? "✏️ Edit Product" : "➕ Add Product"}
          onClose={() => { setForm(null); setEditingId(null); }}
        >
          <div className="grid gap-3 sm:grid-cols-2">
            <Field label="Product name *">
              <input value={form.name} onChange={(e) => setForm({ ...form, name: e.target.value })}
                placeholder="e.g. KALAM FF PANEL" autoFocus />
            </Field>
            <Field label="Platform">
              <input value={form.platform} onChange={(e) => setForm({ ...form, platform: e.target.value })}
                placeholder="Android, iOS, PC…" />
            </Field>
            <Field label="Description" className="sm:col-span-2">
              <textarea rows={2} value={form.description}
                onChange={(e) => setForm({ ...form, description: e.target.value })} />
            </Field>
            <Field label="Base price ₹" hint="(used if no plans)">
              <input type="number" min="0" step="any" value={form.price}
                onChange={(e) => setForm({ ...form, price: e.target.value })} />
            </Field>
            <Field label="Display position" hint="(lower shows first)">
              <input type="number" value={form.display_position}
                onChange={(e) => setForm({ ...form, display_position: e.target.value })} />
            </Field>
            <Field label="Fulfilment">
              <select value={form.fulfilment_source}
                onChange={(e) => setForm({ ...form, fulfilment_source: e.target.value })}>
                <option value="local">🗄️ Local key stock</option>
                <option value="supplier">⚡ Key Delivery API (supplier auto-buy)</option>
              </select>
            </Field>
            <div className="flex items-end pb-1">
              <Toggle checked={form.active} onChange={(v) => setForm({ ...form, active: v })}
                label="Active in bot shop" />
            </div>
            {form.fulfilment_source === "supplier" && (
              <>
                <Field label="Supplier product ID (PID)" hint="(one PID per product)">
                  <input value={form.supplier_product_id}
                    onChange={(e) => setForm({ ...form, supplier_product_id: e.target.value })}
                    placeholder="Exact PID from supplier panel" />
                </Field>
                <Field label="Supplier duration" hint="(fallback if plan has no remote duration)">
                  <input value={form.supplier_duration}
                    onChange={(e) => setForm({ ...form, supplier_duration: e.target.value })}
                    placeholder="e.g. 1 Day" />
                </Field>
                <p className="notice notice-warn sm:col-span-2">
                  No local stock needed. The bot buys exactly 1 key from the supplier only
                  after payment is confirmed. Set plan prices above supplier cost, and set
                  up your API key in Key Delivery API Setup.
                </p>
              </>
            )}
            <Field label="Custom emoji ID" hint="(Telegram premium emoji, optional)">
              <input value={form.custom_emoji_id}
                onChange={(e) => setForm({ ...form, custom_emoji_id: e.target.value })} />
            </Field>
            <Field label="Channel link" hint="(optional)">
              <input value={form.channel_link}
                onChange={(e) => setForm({ ...form, channel_link: e.target.value })}
                placeholder="https://t.me/…" />
            </Field>
          </div>

          <div className="mt-4">
            <span className="lbl">Device types</span>
            <div className="flex flex-wrap gap-2">
              {deviceOptions.map((d) => {
                const on = form.device_types.includes(d.value);
                return (
                  <button
                    key={d.value}
                    type="button"
                    className={`check-pill ${on ? "on" : ""}`}
                    onClick={() => setForm({
                      ...form,
                      device_types: on
                        ? form.device_types.filter((x) => x !== d.value)
                        : [...form.device_types, d.value],
                    })}
                  >
                    {on ? "✅" : "⬜"} {d.label}
                  </button>
                );
              })}
            </div>
            {form.device_types.includes("custom") && (
              <div className="mt-3 max-w-sm">
                <Field label="Custom device label">
                  <input value={form.custom_device_label}
                    onChange={(e) => setForm({ ...form, custom_device_label: e.target.value })}
                    placeholder="e.g. BlueStacks / LDPlayer" />
                </Field>
              </div>
            )}
          </div>

          <div className="mt-5">
            <span className="lbl">📋 Plans</span>
            <div className="space-y-2">
              {form.plans.map((pl, i) => (
                <div key={i} className="rowcard">
                  <div className="grid gap-2 sm:grid-cols-2 lg:grid-cols-4">
                    <Field label="Duration label">
                      <input value={pl.duration_label} placeholder="e.g. 7 Days"
                        onChange={(e) => setPlan(i, { duration_label: e.target.value })} />
                    </Field>
                    <Field label="User price ₹">
                      <input type="number" min="0" step="any" value={pl.user_price}
                        onChange={(e) => setPlan(i, { user_price: e.target.value })} />
                    </Field>
                    <Field label="Reseller price ₹">
                      <input type="number" min="0" step="any" value={pl.reseller_price}
                        onChange={(e) => setPlan(i, { reseller_price: e.target.value })} />
                    </Field>
                    <Field label="Remote duration" hint="(supplier value)">
                      <input value={pl.remote_duration} placeholder="e.g. 7 Day"
                        onChange={(e) => setPlan(i, { remote_duration: e.target.value })} />
                    </Field>
                  </div>
                  <div className="mt-2 flex flex-wrap items-center gap-3">
                    <Toggle checked={pl.active} onChange={(v) => setPlan(i, { active: v })} label="Plan active" />
                    <span className="text-xs muted">Position {i + 1}</span>
                    <button
                      type="button"
                      className="btn btn-danger btn-sm ml-auto"
                      disabled={form.plans.length <= 1}
                      onClick={() => setForm({ ...form, plans: form.plans.filter((_, j) => j !== i) })}
                    >
                      Remove plan
                    </button>
                  </div>
                </div>
              ))}
            </div>
            <button
              type="button"
              className="btn btn-ghost mt-2"
              onClick={() => setForm({ ...form, plans: [...form.plans, blankPlan()] })}
            >
              ➕ Add More Plan
            </button>
          </div>

          <div className="mt-6 flex flex-wrap gap-2">
            <button className="btn btn-primary flex-1" disabled={busy} onClick={save}>
              {busy ? <span className="spinner" /> : "💾"} {editingId ? "Save changes" : "Add product"}
            </button>
            <button className="btn btn-ghost flex-1"
              onClick={() => { setForm(null); setEditingId(null); }}>
              Cancel
            </button>
          </div>
          {str(form.name) && (
            <p className="mt-3 text-center text-xs muted">
              Prices are entered in ₹ and saved to the server in paise.
            </p>
          )}
        </Modal>
      )}
    </div>
  );
}
