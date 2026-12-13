import { useCallback, useEffect, useRef, useState } from "react";
import { api } from "./api";

export type View =
  | "dashboard"
  | "products"
  | "key-history"
  | "product-links"
  | "supplier"
  | "payments"
  | "store"
  | "members"
  | "resellers"
  | "topups"
  | "broadcast"
  | "profile";

export interface Ctx {
  flash: (msg: string) => void;
  fail: (e: unknown) => void;
  go: (v: View) => void;
  signOut: () => void;
}

export const BRAND = "KALAM FF PANEL";
export const BRAND_BOT = "@KALAMFFPANEL1BOT";

/* ---------------- money ----------------
   New API fields are paise (*_paise). Legacy fields
   (price, amount, total_revenue) are rupees.            */

export function inrFromPaise(paise: unknown): string {
  const p = Number(paise);
  if (!Number.isFinite(p)) return "₹0";
  const rupees = p / 100;
  return "₹" + rupees.toLocaleString("en-IN", {
    minimumFractionDigits: Number.isInteger(rupees) ? 0 : 2,
    maximumFractionDigits: 2,
  });
}

export function inrFromRupees(rupees: unknown): string {
  const r = Number(rupees);
  if (!Number.isFinite(r)) return "₹0";
  return "₹" + r.toLocaleString("en-IN", {
    minimumFractionDigits: Number.isInteger(r) ? 0 : 2,
    maximumFractionDigits: 2,
  });
}

/** Prefer a *_paise field; fall back to a legacy rupee field. */
export function moneyOf(obj: any, paiseKey: string, rupeeKey?: string): string {
  if (obj && obj[paiseKey] != null) return inrFromPaise(obj[paiseKey]);
  if (rupeeKey && obj && obj[rupeeKey] != null) return inrFromRupees(obj[rupeeKey]);
  return "₹0";
}

/** Rupee input string -> integer paise (null when blank/invalid). */
export function rupeesToPaise(value: string | number): number | null {
  if (value === "" || value == null) return null;
  const n = Number(value);
  if (!Number.isFinite(n)) return null;
  return Math.round(n * 100);
}

/** Paise -> rupee input string. */
export function paiseToRupeeInput(paise: unknown): string {
  if (paise == null || paise === "") return "";
  const n = Number(paise);
  if (!Number.isFinite(n)) return "";
  const r = n / 100;
  return Number.isInteger(r) ? String(r) : r.toFixed(2);
}

/* ---------------- misc helpers ---------------- */

export function fmtDate(value: unknown): string {
  if (!value) return "—";
  const d = new Date(value as string);
  if (Number.isNaN(d.getTime())) return String(value);
  return d.toLocaleString("en-IN", {
    day: "2-digit", month: "short", year: "numeric",
    hour: "2-digit", minute: "2-digit",
  });
}

export function fmtDay(value: unknown): string {
  if (!value) return "—";
  const d = new Date(value as string);
  if (Number.isNaN(d.getTime())) return String(value);
  return d.toLocaleDateString("en-IN", { day: "2-digit", month: "short", year: "numeric" });
}

export function todayISO(): string {
  const d = new Date();
  const pad = (n: number) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
}

/** Unwrap list responses: bare array, or {items|results|data|rows: [...]}. */
export function asArray<T = any>(data: any, ...keys: string[]): T[] {
  if (Array.isArray(data)) return data;
  if (data && typeof data === "object") {
    for (const k of [...keys, "items", "results", "data", "rows"]) {
      if (Array.isArray(data[k])) return data[k];
    }
  }
  return [];
}

export function num(...values: unknown[]): number {
  for (const v of values) {
    if (v != null && v !== "" && Number.isFinite(Number(v))) return Number(v);
  }
  return 0;
}

export function str(...values: unknown[]): string {
  for (const v of values) {
    if (v != null && String(v).trim() !== "") return String(v);
  }
  return "";
}

export function uid(): string {
  try {
    if (crypto?.randomUUID) return crypto.randomUUID();
  } catch { /* fall through */ }
  return `req-${Date.now()}-${Math.random().toString(36).slice(2, 12)}`;
}

export async function copyText(text: string): Promise<boolean> {
  try {
    await navigator.clipboard.writeText(text);
    return true;
  } catch {
    try {
      const ta = document.createElement("textarea");
      ta.value = text;
      ta.style.position = "fixed";
      ta.style.opacity = "0";
      document.body.appendChild(ta);
      ta.select();
      const ok = document.execCommand("copy");
      document.body.removeChild(ta);
      return ok;
    } catch {
      return false;
    }
  }
}

export function prettyStatus(status: unknown): string {
  return String(status || "unknown").replace(/_/g, " ");
}

/* ---------------- data loading ---------------- */

export interface LoadState<T> {
  data: T | null;
  loading: boolean;
  error: string;
  reload: () => Promise<void>;
  setData: (d: T | null) => void;
}

/**
 * Load a GET endpoint. Pass null path to skip.
 * `fallbackPath` is tried once if the primary request fails
 * (used while newer backend endpoints roll out).
 */
export function useLoad<T = any>(path: string | null, fallbackPath?: string): LoadState<T> {
  const [data, setData] = useState<T | null>(null);
  const [loading, setLoading] = useState(!!path);
  const [error, setError] = useState("");
  const seq = useRef(0);

  const reload = useCallback(async () => {
    if (!path) { setLoading(false); return; }
    const mine = ++seq.current;
    setLoading(true);
    try {
      const result = await api<T>(path);
      if (seq.current !== mine) return;
      setData(result);
      setError("");
    } catch (e) {
      if (fallbackPath) {
        try {
          const result = await api<T>(fallbackPath);
          if (seq.current !== mine) return;
          setData(result);
          setError("");
          return;
        } catch { /* report the primary error below */ }
      }
      if (seq.current !== mine) return;
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      if (seq.current === mine) setLoading(false);
    }
  }, [path, fallbackPath]);

  useEffect(() => { reload(); }, [reload]);
  return { data, loading, error, reload, setData };
}

/** Run an async action with busy state; report via flash/fail. */
export function useAction(ctx: Pick<Ctx, "flash" | "fail">) {
  const [busy, setBusy] = useState(false);
  const run = useCallback(
    async (fn: () => Promise<string | void>, after?: () => void | Promise<void>) => {
      if (busy) return;
      setBusy(true);
      try {
        const msg = await fn();
        if (msg) ctx.flash(msg);
        if (after) await after();
      } catch (e) {
        ctx.fail(e);
      } finally {
        setBusy(false);
      }
    },
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [busy],
  );
  return { busy, run };
}

/* ---------------- URL routing ----------------
   Every admin page has its own clean URL. Navigation uses the History
   API so refresh, direct links, back and forward all work. */

export const VIEW_ROUTES: Record<View, string> = {
  dashboard: "/dashboard",
  products: "/products",
  "key-history": "/key-history",
  "product-links": "/product-links",
  supplier: "/key-delivery-api",
  payments: "/payment-gateways",
  store: "/store-settings",
  members: "/members",
  resellers: "/resellers",
  topups: "/top-ups",
  broadcast: "/broadcast",
  profile: "/profile",
};

export const ROUTE_ALIASES: Record<string, string> = {
  "/": "/dashboard",
  "/home": "/dashboard",
  "/payments": "/payment-gateways",
  "/payment": "/payment-gateways",
  "/store": "/store-settings",
  "/supplier": "/key-delivery-api",
  "/supplier-api": "/key-delivery-api",
  "/topups": "/top-ups",
  "/keys": "/products",
  "/manage-product": "/products",
};

export function normalizePath(pathname: string): string {
  const clean = ("/" + pathname.replace(/^\/+/, "")).replace(/\/+$/, "");
  return clean === "" ? "/" : clean.toLowerCase();
}

/** View for a pathname, "login", or null when the route is unknown. */
export function viewForPath(pathname: string): View | "login" | null {
  const path = normalizePath(pathname);
  if (path === "/login") return "login";
  const canonical = ROUTE_ALIASES[path] || path;
  const entry = (Object.entries(VIEW_ROUTES) as [View, string][])
    .find(([, route]) => route === canonical);
  return entry ? entry[0] : null;
}

export function pathForView(view: View): string {
  return VIEW_ROUTES[view];
}

/** Push a new URL and notify the app shell (popstate only fires on back/forward). */
export function navigateTo(path: string, replace = false): void {
  const target = normalizePath(path.split("?")[0]) +
    (path.includes("?") ? "?" + path.split("?").slice(1).join("?") : "");
  const current = window.location.pathname + window.location.search;
  if (current !== target) {
    if (replace) window.history.replaceState(null, "", target);
    else window.history.pushState(null, "", target);
  }
  window.dispatchEvent(new PopStateEvent("popstate"));
}
