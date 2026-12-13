import { useCallback, useEffect, useMemo, useState } from "react";
import { getToken, post, setToken } from "./api";
import {
  firebaseEnabled, firebaseEmailLogin, firebaseEmailRegister,
  firebaseErrorMessage, firebaseGoogleLogin, firebaseSignOut,
} from "./firebase";
import { BRAND, BRAND_BOT, Ctx, View, str, useLoad } from "./lib";
import Dashboard from "./pages/Dashboard";
import Products from "./pages/Products";
import KeyHistory from "./pages/KeyHistory";
import ProductLinks from "./pages/ProductLinks";
import Supplier from "./pages/Supplier";
import Payments from "./pages/Payments";
import StoreSettings from "./pages/StoreSettings";
import Members from "./pages/Members";
import Resellers from "./pages/Resellers";
import Topups from "./pages/Topups";
import Broadcast from "./pages/Broadcast";
import Profile from "./pages/Profile";

const NAV: { id: View; label: string; icon: string }[] = [
  { id: "dashboard", label: "Dashboard", icon: "📊" },
  { id: "products", label: "Manage Product", icon: "🎮" },
  { id: "key-history", label: "Key History", icon: "🧾" },
  { id: "product-links", label: "Product Links", icon: "🔗" },
  { id: "supplier", label: "Key Delivery API Setup", icon: "⚡" },
  { id: "payments", label: "FamPay QR Payment", icon: "💳" },
  { id: "store", label: "Store Settings", icon: "⚙️" },
  { id: "members", label: "Members & Wallets", icon: "👥" },
  { id: "resellers", label: "Resellers", icon: "👑" },
  { id: "topups", label: "Top-ups", icon: "🏦" },
  { id: "broadcast", label: "Broadcast", icon: "📣" },
  { id: "profile", label: "My Profile", icon: "👤" },
];

export default function App() {
  const [loggedIn, setLoggedIn] = useState(!!getToken());
  const [view, setView] = useState<View>("dashboard");
  const [drawerOpen, setDrawerOpen] = useState(false);
  const [collapsed, setCollapsed] = useState(false);
  const [notice, setNotice] = useState("");
  const [error, setError] = useState("");

  useEffect(() => {
    const onExpired = () => setLoggedIn(false);
    window.addEventListener("auth-expired", onExpired);
    return () => window.removeEventListener("auth-expired", onExpired);
  }, []);

  useEffect(() => {
    if (!notice) return;
    const t = setTimeout(() => setNotice(""), 7000);
    return () => clearTimeout(t);
  }, [notice]);

  // Lock body scroll while the mobile drawer is open.
  useEffect(() => {
    document.body.style.overflow = drawerOpen ? "hidden" : "";
    return () => { document.body.style.overflow = ""; };
  }, [drawerOpen]);

  const flash = useCallback((msg: string) => { setNotice(msg); setError(""); }, []);
  const fail = useCallback((e: unknown) => {
    setError(e instanceof Error ? e.message : String(e));
    window.scrollTo({ top: 0, behavior: "smooth" });
  }, []);
  const go = useCallback((v: View) => {
    setView(v);
    setDrawerOpen(false);
    window.scrollTo({ top: 0 });
  }, []);
  const signOut = useCallback(() => {
    void firebaseSignOut();
    setToken("");
    setLoggedIn(false);
    setDrawerOpen(false);
    setView("dashboard");
  }, []);

  const ctx: Ctx = useMemo(
    () => ({ flash, fail, go, signOut }),
    [flash, fail, go, signOut],
  );

  if (!loggedIn) return <Login onDone={() => setLoggedIn(true)} />;

  const toggleDrawer = () => {
    if (window.innerWidth >= 1024) setCollapsed((c) => !c);
    else setDrawerOpen((o) => !o);
  };

  return (
    <div className="flex min-h-screen">
      <div
        className={`drawer-backdrop ${drawerOpen ? "open" : ""}`}
        onClick={() => setDrawerOpen(false)}
        aria-hidden="true"
      />
      <aside className={`drawer ${drawerOpen ? "open" : ""} ${collapsed ? "collapsed" : ""}`}>
        <DrawerHeader />
        <nav className="flex-1 space-y-1 px-3 pb-3" aria-label="Main">
          {NAV.map((n) => (
            <button
              key={n.id}
              onClick={() => go(n.id)}
              className={`nav-item ${view === n.id ? "active" : ""}`}
              aria-current={view === n.id ? "page" : undefined}
            >
              <span className="nav-icon">{n.icon}</span>
              <span className="min-w-0 flex-1">{n.label}</span>
              {view === n.id && <span className="text-cyan-300">›</span>}
            </button>
          ))}
        </nav>
        <div className="border-t border-cyan-400/15 p-3">
          <button className="nav-item !text-rose-200 hover:!bg-rose-500/10" onClick={signOut}>
            <span className="nav-icon">🚪</span>
            <span className="min-w-0 flex-1">Sign Out</span>
          </button>
          <p className="px-2 pt-2 text-center text-[0.68rem] muted">
            {BRAND} • {BRAND_BOT}
          </p>
        </div>
      </aside>

      <div className="flex min-w-0 flex-1 flex-col">
        <header className="topbar">
          <button className="icon-btn" onClick={toggleDrawer} aria-label="Open menu">
            ☰
          </button>
          <button
            className="min-w-0 flex-1 text-left"
            onClick={() => go("dashboard")}
            aria-label="Go to dashboard"
          >
            <span className="block truncate text-[1.05rem] font-black tracking-tight text-white">
              ⚡ Bot Control Center
            </span>
            <span className="block truncate text-[0.7rem] font-semibold text-cyan-300/70">
              {BRAND} • {BRAND_BOT}
            </span>
          </button>
          <button
            className="icon-btn crown-btn"
            onClick={() => go("profile")}
            aria-label="My Profile"
            title="My Profile"
          >
            👑
          </button>
        </header>

        <main className="mx-auto w-full max-w-6xl flex-1 space-y-4 p-3 pb-10 sm:p-5">
          {notice && (
            <div className="notice notice-ok fade-up flex items-start gap-3" role="status">
              <span className="min-w-0 flex-1">✅ {notice}</span>
              <button className="flex-none font-bold" onClick={() => setNotice("")} aria-label="Dismiss">
                ✕
              </button>
            </div>
          )}
          {error && (
            <div className="notice notice-err fade-up flex items-start gap-3" role="alert">
              <span className="min-w-0 flex-1">⚠️ {error}</span>
              <button className="flex-none font-bold" onClick={() => setError("")} aria-label="Dismiss">
                ✕
              </button>
            </div>
          )}

          {view === "dashboard" && <Dashboard ctx={ctx} />}
          {view === "products" && <Products ctx={ctx} />}
          {view === "key-history" && <KeyHistory ctx={ctx} />}
          {view === "product-links" && <ProductLinks ctx={ctx} />}
          {view === "supplier" && <Supplier ctx={ctx} />}
          {view === "payments" && <Payments ctx={ctx} />}
          {view === "store" && <StoreSettings ctx={ctx} />}
          {view === "members" && <Members ctx={ctx} />}
          {view === "resellers" && <Resellers ctx={ctx} />}
          {view === "topups" && <Topups ctx={ctx} />}
          {view === "broadcast" && <Broadcast ctx={ctx} />}
          {view === "profile" && <Profile ctx={ctx} />}
        </main>
      </div>
    </div>
  );
}

function DrawerHeader() {
  const conn = useLoad<any>("/api/bot/connection");
  const d = conn.data || {};
  const username = str(d.bot_username, d.username);
  const online = d.status === "online";
  return (
    <div className="border-b border-cyan-400/15 px-4 pb-4 pt-5">
      <div className="flex items-center gap-3">
        <span className="relative flex-none">
          <span className="brand-orb flex h-14 w-14 items-center justify-center rounded-2xl border border-amber-300/50 bg-gradient-to-br from-amber-400/30 via-cyan-500/20 to-teal-600/30 text-3xl shadow-[0_0_26px_rgba(34,211,238,0.28)]">
            👑
          </span>
          <span
            className={`absolute -bottom-0.5 -right-0.5 z-10 h-3.5 w-3.5 rounded-full border-2 border-[#071527] ${
              online ? "online-dot bg-emerald-400" : "bg-zinc-500"
            }`}
          />
        </span>
        <div className="min-w-0">
          <h1 className="brand-grad truncate text-lg font-black leading-tight">{BRAND}</h1>
          <p className="truncate text-sm font-semibold text-cyan-200/85">
            {username ? `@${username.replace(/^@/, "")}` : BRAND_BOT}
          </p>
          <p className="text-xs muted">
            {online ? "🟢 Bot online — selling 24/7" : "⚪ Bot offline — check Store Settings"}
          </p>
        </div>
      </div>
    </div>
  );
}

function Login({ onDone }: { onDone: () => void }) {
  const [password, setPassword] = useState("");
  const [email, setEmail] = useState("");
  const [firebasePassword, setFirebasePassword] = useState("");
  const [createMode, setCreateMode] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [busy, setBusy] = useState(false);

  // Existing admin-password login: always available as fallback/recovery.
  const submit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (busy) return;
    setBusy(true);
    setError("");
    try {
      const r = await post<{ token: string }>("/api/auth/login", { password });
      setToken(r.token);
      onDone();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Login failed. Check your password.");
    } finally {
      setBusy(false);
    }
  };

  // Optional Firebase login: the backend verifies the ID token and only
  // allows verified emails listed in FIREBASE_ADMIN_EMAILS.
  const exchange = async (idToken: string) => {
    const r = await post<{ token: string }>("/api/auth/firebase", { id_token: idToken });
    setToken(r.token);
    onDone();
  };
  const firebaseSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (busy) return;
    setBusy(true);
    setError("");
    setNotice("");
    try {
      const idToken = createMode
        ? await firebaseEmailRegister(email, firebasePassword)
        : await firebaseEmailLogin(email, firebasePassword);
      await exchange(idToken);
    } catch (err) {
      const msg = err instanceof Error ? err.message : "";
      if (createMode && /verify your firebase email/i.test(msg)) {
        setNotice("Account created. Open the verification email from Firebase, verify, then sign in here.");
        setCreateMode(false);
      } else {
        setError(msg && !msg.startsWith("Firebase") ? msg : firebaseErrorMessage(err));
      }
    } finally {
      setBusy(false);
    }
  };
  const googleSubmit = async () => {
    if (busy) return;
    setBusy(true);
    setError("");
    setNotice("");
    try {
      await exchange(await firebaseGoogleLogin());
    } catch (err) {
      const msg = err instanceof Error ? err.message : "";
      setError(msg && !msg.startsWith("Firebase") ? msg : firebaseErrorMessage(err));
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="login-shell flex min-h-dvh items-center justify-center p-4">
      <div className="card login-card fade-up w-full max-w-sm !p-7 shadow-[0_0_45px_rgba(34,211,238,0.18)]">
        <div className="mb-5 text-center">
          <div className="brand-orb mx-auto mb-3 flex h-16 w-16 items-center justify-center rounded-2xl border border-amber-300/50 bg-gradient-to-br from-amber-400/30 via-cyan-500/20 to-teal-600/30 text-4xl shadow-[0_0_30px_rgba(34,211,238,0.3)]">
            👑
          </div>
          <h1 className="text-xl font-black text-white">⚡ Bot Control Center</h1>
          <p className="brand-grad mt-1 text-lg font-black">{BRAND}</p>
          <p className="text-sm muted">{BRAND_BOT}</p>
        </div>

        {firebaseEnabled && (
          <>
            <form onSubmit={firebaseSubmit}>
              <label className="lbl" htmlFor="firebase-email">Firebase email</label>
              <input
                id="firebase-email"
                type="email"
                autoComplete="email"
                value={email}
                onChange={(e) => setEmail(e.target.value)}
                placeholder="you@example.com"
              />
              <label className="lbl mt-3" htmlFor="firebase-password">Firebase password</label>
              <input
                id="firebase-password"
                type="password"
                autoComplete={createMode ? "new-password" : "current-password"}
                value={firebasePassword}
                onChange={(e) => setFirebasePassword(e.target.value)}
                placeholder="Firebase password"
              />
              <button className="btn btn-primary mt-4 w-full !py-3 text-base" disabled={busy || !email || !firebasePassword}>
                {busy ? <span className="spinner" /> : "🔥"} {createMode ? "Create Firebase Account" : "Sign In with Firebase"}
              </button>
            </form>
            <button className="btn btn-ghost mt-2 w-full !py-3" disabled={busy} onClick={googleSubmit}>
              Continue with Google
            </button>
            <button
              className="mt-2 w-full text-center text-xs text-cyan-300 underline"
              onClick={() => { setCreateMode(!createMode); setError(""); setNotice(""); }}
            >
              {createMode ? "Already have a Firebase account? Sign in" : "New Firebase admin? Create account"}
            </button>
            <div className="my-4 flex items-center gap-3 text-xs muted">
              <span className="h-px flex-1 bg-cyan-400/20" /> or admin password (recovery) <span className="h-px flex-1 bg-cyan-400/20" />
            </div>
          </>
        )}

        <form onSubmit={submit}>
          <label className="lbl" htmlFor="admin-password">Admin password</label>
          <input
            id="admin-password"
            type="password"
            autoComplete="current-password"
            value={password}
            onChange={(e) => setPassword(e.target.value)}
            placeholder="Enter admin password"
            autoFocus={!firebaseEnabled}
          />
          <button className="btn btn-primary mt-5 w-full !py-3 text-base" disabled={busy || !password}>
            {busy ? <span className="spinner" /> : "🔓"} Sign In
          </button>
        </form>

        {notice && <p className="notice notice-ok mt-3">{notice}</p>}
        {error && <p className="notice notice-err mt-3">{error}</p>}
        <p className="mt-4 text-center text-xs muted">
          Your bot keeps selling 24/7, even while you are signed out here.
        </p>
      </div>
    </div>
  );
}
