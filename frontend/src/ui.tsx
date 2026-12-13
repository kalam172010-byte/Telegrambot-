import { ReactNode, useCallback, useState } from "react";
import { prettyStatus } from "./lib";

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
    <p className="py-6 text-center text-sm muted">
      <span className="spinner mr-2" /> {label}
    </p>
  );
}

export function Empty({ children }: { children: ReactNode }) {
  return <p className="py-4 text-center text-sm muted">{children}</p>;
}

export function ErrorBox({ error, onRetry }: { error: string; onRetry?: () => void }) {
  if (!error) return null;
  return (
    <div className="notice notice-err flex flex-wrap items-center gap-3">
      <span className="min-w-0 flex-1">{error}</span>
      {onRetry && (
        <button className="btn btn-ghost btn-sm" onClick={onRetry}>↻ Retry</button>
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
  return (
    <div className="modal-backdrop" onClick={onClose}>
      <div
        className="modal-box"
        style={wide ? { maxWidth: "56rem" } : undefined}
        onClick={(e) => e.stopPropagation()}
        role="dialog"
        aria-modal="true"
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
  icon, title, sub, action,
}: {
  icon: string;
  title: string;
  sub?: string;
  action?: ReactNode;
}) {
  return (
    <div className="page-head fade-up flex flex-wrap items-center gap-3 px-0.5">
      <div className="min-w-0 flex-1">
        <h2 className="text-xl font-black tracking-tight text-white sm:text-2xl">
          {icon} {title}
        </h2>
        {sub && <p className="mt-0.5 text-sm muted">{sub}</p>}
      </div>
      {action && <div className="flex flex-wrap gap-2">{action}</div>}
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
      <div className="stat-icon">{icon}</div>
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
        <span className="pointer-events-none absolute left-3 top-1/2 -translate-y-1/2 text-sm opacity-60">
          🔎
        </span>
        <input
          value={value}
          onChange={(e) => onChange(e.target.value)}
          placeholder={placeholder}
          className="!pl-9"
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
