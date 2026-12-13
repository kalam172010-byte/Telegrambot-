import { useMemo, useState } from "react";
import { Ctx, asArray, copyText, useLoad } from "../lib";
import { Card, Empty, ErrorBox, Loading, PageHead, SearchBar } from "../ui";

export default function ProductLinks({ ctx }: { ctx: Ctx }) {
  const links = useLoad<any>("/api/product-links");
  const [search, setSearch] = useState("");
  const [copied, setCopied] = useState("");

  const rows = asArray(links.data, "links");
  const filtered = useMemo(() => {
    const q = search.trim().toLowerCase();
    if (!q) return rows;
    return rows.filter((r: any) =>
      `${r.product_name || ""} ${r.plan_label || ""}`.toLowerCase().includes(q));
  }, [rows, search]);

  const copy = async (link: string, key: string) => {
    if (await copyText(link)) {
      setCopied(key);
      ctx.flash("Product link copied. Share it anywhere — it opens the bot on this product.");
      setTimeout(() => setCopied(""), 2000);
    } else {
      ctx.fail(new Error("Copy failed on this device. Long-press the link to copy it manually."));
    }
  };

  const copyAll = async () => {
    const text = filtered
      .map((r: any) => `${r.product_name || "Product"}${r.plan_label ? ` — ${r.plan_label}` : ""}\n${r.link || r.url || ""}`)
      .join("\n\n");
    if (await copyText(text)) ctx.flash(`${filtered.length} product links copied.`);
    else ctx.fail(new Error("Copy failed on this device."));
  };

  return (
    <div className="space-y-4">
      <PageHead
        icon="link"
        title="Product Links"
        sub="Direct buy links for every product & plan — share on WhatsApp, Telegram, anywhere"
        action={
          filtered.length > 0 ? (
            <button className="btn btn-ghost btn-sm" onClick={copyAll}>📋 Copy all</button>
          ) : undefined
        }
      />
      <Card>
        <SearchBar value={search} onChange={setSearch} placeholder="Search product or plan…" />
      </Card>
      <ErrorBox error={links.error} onRetry={links.reload} />
      {links.loading && !links.data ? (
        <Loading label="Loading product links…" />
      ) : (
        <div className="space-y-2">
          {filtered.map((r: any, i: number) => {
            const link = String(r.link || r.url || "");
            const key = `${r.product_id}-${r.plan_id ?? i}`;
            return (
              <div key={key} className="rowcard fade-up">
                <div className="flex flex-wrap items-center gap-2">
                  <b className="min-w-0 flex-1">
                    {r.product_name || `Product #${r.product_id ?? ""}`}
                    {r.plan_label ? <span className="muted"> • {r.plan_label}</span> : null}
                  </b>
                </div>
                <div className="mt-1.5 break-all rounded-lg bg-black/30 px-2.5 py-2 text-sm text-cyan-200">
                  {link || "No link generated yet"}
                </div>
                <div className="mt-2.5 flex flex-wrap gap-2">
                  <button
                    className="btn btn-primary btn-sm"
                    disabled={!link}
                    onClick={() => copy(link, key)}
                  >
                    {copied === key ? "✅ Copied" : "📋 Copy link"}
                  </button>
                  {link.startsWith("http") && (
                    <a className="btn btn-ghost btn-sm" href={link} target="_blank" rel="noreferrer">
                      ↗ Open
                    </a>
                  )}
                </div>
              </div>
            );
          })}
          {!filtered.length && !links.error && (
            <Card>
              <Empty>
                {rows.length
                  ? "No links match your search."
                  : "No product links yet. Add a product with plans in Manage Product first."}
              </Empty>
            </Card>
          )}
        </div>
      )}
    </div>
  );
}
