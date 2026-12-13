import { ReactNode, useCallback, useEffect, useRef, useState } from "react";
import { prettyStatus } from "./lib";

const ICONS: Record<string,string> = {
 dashboard:"M4 4h7v7H4zM13 4h7v4h-7zM13 10h7v10h-7zM4 13h7v7H4z",
 product:"M12 3 4 7v10l8 4 8-4V7zM4 7l8 4 8-4M12 11v10",
 key:"M14 10a4 4 0 1 0-4 4c.5 0 1-.1 1.4-.3L20 22l2-2-3-3 2-2-3-3-2.6 2.6c.4-.7.6-1.5.6-2.3Z",
 link:"M10 14a5 5 0 0 0 7 0l3-3a5 5 0 0 0-7-7l-1.7 1.7M14 10a5 5 0 0 0-7 0l-3 3a5 5 0 0 0 7 7l1.7-1.7",
 api:"M13 2 4.5 13.5H11L9.5 22 19 10h-6.5z",
 payment:"M3 6a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2v12a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2zM3 10h18M7 15h4",
 store:"M4 7h16M6 7v13h12V7M9 20v-6h6v6M4 7l1.5-4h13L20 7",
 member:"M16 19a4 4 0 0 0-8 0M12 11a3.5 3.5 0 1 0 0-7 3.5 3.5 0 0 0 0 7Z",
 crown:"M4 18h16M5 18 3.5 8l5 3.5L12 5l3.5 6.5 5-3.5L19 18z",
 bank:"M4 10h16M5 10v9M9.5 10v9M14.5 10v9M19 10v9M3 21h18M12 3 3 8h18z",
 broadcast:"M4 11v3l11 5V6L4 11Zm11 8 1.5 3h-3L15 19",
 profile:"M12 12a4 4 0 1 0 0-8 4 4 0 0 0 0 8Zm-7 9a7 7 0 0 1 14 0",
 wallet:"M3 7a2 2 0 0 1 2-2h13v3M3 7v10a2 2 0 0 0 2 2h15a1 1 0 0 0 1-1v-8a1 1 0 0 0-1-1H5a2 2 0 0 1-2-2Zm13 7h.01",
 chart:"M4 20V10M10 20V4M16 20v-8M22 20H2",
 search:"M11 5a6 6 0 1 0 0 12 6 6 0 0 0 0-12Zm4.5 10.5L21 21",
 check:"m5 12 4 4L19 6", alert:"M12 4 2.5 20h19zM12 10v4m0 3h.01",
 inbox:"M3 13h5l2 3h4l2-3h5M5 5h14l2 8v5a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-5z",
};
export function UiIcon({name,className="ui-icon"}:{name:string;className?:string}){
 return <svg className={className} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true"><path d={ICONS[name]||ICONS.dashboard}/></svg>;
}
function iconFor(text:string){
 const t=text.toLowerCase();
 if(/payment|gateway|deposit|top-?up/.test(t)) return "payment";
 if(/product link/.test(t)) return "link";
 if(/product/.test(t)) return "product";
 if(/key|delivery|api|supplier/.test(t)) return "key";
 if(/member|wallet/.test(t)) return "member";
 if(/reseller/.test(t)) return "crown";
 if(/broadcast/.test(t)) return "broadcast";
 if(/profile/.test(t)) return "profile";
 if(/store|setting|bot connection/.test(t)) return "store";
 if(/revenue|sales|earning/.test(t)) return "chart";
 if(/balance/.test(t)) return "wallet";
 return "dashboard";
}

export function Card({
  title, children, action, className = "",
}: {
  title?: ReactNode;
  children: ReactNode;
  action?: ReactNode;
  className?: string;
}) {
  return (
    <section className={`card fade-up ${className}`}>
      {(title || action) && (
        <div className="mb-3 flex flex-wrap items-center gap-2">
          {title && <h3 className="card-title !mb-0">{title}</h3>}
          {action && <div className="ml-auto flex flex-wrap gap-2">{action}</div>}
        </div>
      )}
      {children}
    </section>
  );
}

const TONES: Record<string, string> = {
  green: "bg-emerald-500/15 text-emerald-300 border-emerald-400/40",
  amber: "bg-amber-500/15 text-amber-300 border-amber-400/40",
  cyan: "bg-cyan-500/15 text-cyan-300 border-cyan-400/40",
  rose: "bg-rose-500/15 text-rose-300 border-rose-400/40",
  gold: "bg-amber-400/15 text-amber-200 border-amber-300/50",
  zinc: "bg-zinc-500/15 text-zinc-300 border-zinc-400/35",
  teal: "bg-teal-500/15 text-teal-300 border-teal-400/40",
};

const STATUS_TONE: Record<string, string> = {
  online: "green", available: "green", successful: "green", delivered: "green",
  approved: "green", completed: "green", sent: "green", active: "green",
  paid: "green", enabled: "green", verified: "green",
  pending: "amber", paid_claimed: "amber", awaiting_payment: "amber",
  processing: "amber", queued: "amber", sending: "amber", review: "amber",
  reserved: "cyan", connecting: "cyan", buying: "cyan", api: "cyan",
  supplier: "teal", local: "zinc", wallet: "gold", reseller: "gold",
  failed: "rose", rejected: "rose", error: "rose", needs_review: "rose",
  unknown: "rose", banned: "rose", expired: "rose",
  disconnected: "zinc", disabled: "zinc", cancelled: "zinc",
  not_required: "zinc", sold: "teal", inactive: "zinc",
};

export function Badge({ status, tone }: { status: unknown; tone?: string }) {
  const key = String(status || "unknown").toLowerCase();
  const cls = TONES[tone || STATUS_TONE[key] || "zinc"];
  return <span className={`badge ${cls}`}>{prettyStatus(key)}</span>;
}

export function Loading({ label = "Loading…" }: { label?: string }) {
  return (
    <div className="loading-state" role="status" aria-label={label}>
      <div className="skeleton skeleton-line w-2/5" />
      <div className="skeleton skeleton-block" />
      <div className="skeleton skeleton-line w-3/5" />
      <span className="sr-only">{label}</span>
    </div>
  );
}

export function Empty({ children, action }: { children: ReactNode; action?: ReactNode }) {
  return (
    <div className="empty-state">
      <span className="empty-icon"><UiIcon name="inbox" /></span>
      <p>{children}</p>
      {action}
    </div>
  );
}

export function ErrorBox({ error, onRetry }: { error: string; onRetry?: () => void }) {
  if (!error) return null;
  return (
    <div className="notice notice-err flex flex-wrap items-center gap-3" role="alert">
      <span className="min-w-0 flex-1">{error}</span>
      {onRetry && (
        <button className="btn btn-ghost btn-sm" onClick={onRetry}>Retry</button>
      )}
    </div>
  );
}

export function Field({
  label, hint, children, className = "",
}: {
  label: string;
  hint?: string;
  children: ReactNode;
  className?: string;
}) {
  return (
    <div className={`min-w-0 ${className}`}>
      <label className="lbl">
        {label}
        {hint && <span className="hint"> {hint}</span>}
      </label>
      {children}
    </div>
  );
}

export function Toggle({
  checked, onChange, label,
}: {
  checked: boolean;
  onChange: (v: boolean) => void;
  label: ReactNode;
}) {
  return (
    <label className="flex cursor-pointer items-center gap-2.5 text-sm font-medium">
      <input
        type="checkbox"
        checked={checked}
        onChange={(e) => onChange(e.target.checked)}
      />
      <span className="min-w-0">{label}</span>
    </label>
  );
}

export function Chips({
  options, value, onChange,
}: {
  options: { value: string; label: string }[];
  value: string;
  onChange: (v: string) => void;
}) {
  return (
    <div className="scroll-x no-scrollbar -mx-1 flex gap-2 px-1 py-0.5">
      {options.map((o) => (
        <button
          key={o.value || "all"}
          type="button"
          onClick={() => onChange(o.value)}
          className={`chip ${value === o.value ? "chip-on" : ""}`}
        >
          {o.label}
        </button>
      ))}
    </div>
  );
}

export function Modal({
  title, onClose, children, wide = false,
}: {
  title: ReactNode;
  onClose: () => void;
  children: ReactNode;
  wide?: boolean;
}) {
  const boxRef = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => { if (e.key === "Escape") onClose(); };
    document.addEventListener("keydown", onKey);
    boxRef.current?.querySelector<HTMLElement>("input,select,textarea,button")?.focus();
    return () => document.removeEventListener("keydown", onKey);
  }, [onClose]);
  return (
    <div className="modal-backdrop" onClick={onClose}>
      <div
        ref={boxRef}
        className="modal-box"
        style={wide ? { maxWidth: "56rem" } : undefined}
        onClick={(e) => e.stopPropagation()}
        role="dialog"
        aria-modal="true" aria-label={typeof title === "string" ? title : "Dialog"}
      >
        <div className="mb-4 flex items-start gap-3">
          <h3 className="min-w-0 flex-1 text-lg font-extrabold text-cyan-100">{title}</h3>
          <button className="icon-btn !h-9 !w-9 text-base" onClick={onClose} aria-label="Close">
            ✕
          </button>
        </div>
        {children}
      </div>
    </div>
  );
}

interface ConfirmState {
  title: string;
  body: ReactNode;
  confirmLabel: string;
  danger: boolean;
  resolve: (ok: boolean) => void;
}

/** Promise-based confirm dialog: const [confirm, confirmEl] = useConfirm(); */
export function useConfirm() {
  const [state, setState] = useState<ConfirmState | null>(null);

  const confirm = useCallback(
    (opts: { title: string; body?: ReactNode; confirmLabel?: string; danger?: boolean }) =>
      new Promise<boolean>((resolve) => {
        setState({
          title: opts.title,
          body: opts.body ?? "",
          confirmLabel: opts.confirmLabel ?? "Confirm",
          danger: !!opts.danger,
          resolve,
        });
      }),
    [],
  );

  const close = (ok: boolean) => {
    state?.resolve(ok);
    setState(null);
  };

  const element = state ? (
    <Modal title={state.title} onClose={() => close(false)}>
      {state.body && <div className="mb-5 text-sm leading-relaxed text-cyan-50/85">{state.body}</div>}
      <div className="flex flex-wrap gap-2">
        <button
          className={`btn flex-1 ${state.danger ? "btn-danger" : "btn-primary"}`}
          onClick={() => close(true)}
        >
          {state.confirmLabel}
        </button>
        <button className="btn btn-ghost flex-1" onClick={() => close(false)}>
          Cancel
        </button>
      </div>
    </Modal>
  ) : null;

  return [confirm, element] as const;
}

export function PageHead({
  title, sub, action,
}: {
  icon?: string;
  title: string;
  sub?: string;
  action?: ReactNode;
}) {
  return (
    <div className="page-head fade-up">
      <span className="page-head-icon"><UiIcon name={iconFor(title)} /></span>
      <div className="min-w-0 flex-1">
        <h2>{title}</h2>
        {sub && <p>{sub}</p>}
      </div>
      {action && <div className="page-head-actions">{action}</div>}
    </div>
  );
}

export function StatCard({
  icon, label, value, accent = false,
}: {
  icon: string;
  label: string;
  value: ReactNode;
  accent?: boolean;
}) {
  return (
    <div className={`stat fade-up ${accent ? "stat-accent" : ""}`} style={accent ? { borderColor: "rgba(251,191,36,.45)" } : undefined}>
      <div className="stat-icon"><UiIcon name={iconFor(label)} /></div>
      <div className="stat-value">{value}</div>
      <div className="stat-label">{label}</div>
    </div>
  );
}

export function SearchBar({
  value, onChange, placeholder, onSubmit,
}: {
  value: string;
  onChange: (v: string) => void;
  placeholder: string;
  onSubmit?: () => void;
}) {
  return (
    <form
      className="flex gap-2"
      onSubmit={(e) => {
        e.preventDefault();
        onSubmit?.();
      }}
    >
      <div className="relative min-w-0 flex-1">
        <span className="search-icon"><UiIcon name="search" /></span>
        <input
          value={value}
          onChange={(e) => onChange(e.target.value)}
          placeholder={placeholder}
          className="!pl-10" aria-label={placeholder}
          enterKeyHint="search"
        />
      </div>
      {onSubmit && (
        <button type="submit" className="btn btn-primary flex-none">
          Search
        </button>
      )}
    </form>
  );
}
