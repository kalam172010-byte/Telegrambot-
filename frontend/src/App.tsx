import { useCallback, useEffect, useMemo, useState } from "react";
import { getToken, post, setToken } from "./api";
import {
 firebaseEnabled, firebaseEmailLogin, firebaseEmailRegister,
 firebaseErrorMessage, firebaseGoogleLogin, firebaseSignOut,
} from "./firebase";
import {
 BRAND, Ctx, View, navigateTo, normalizePath, pathForView,
 str, useLoad, viewForPath,
} from "./lib";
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

const ICON_PATHS: Record<View, string> = {
 dashboard: "M4 4h7v7H4zM13 4h7v4h-7zM13 10h7v10h-7zM4 13h7v7H4z",
 products: "M6 3v3M12 3v3M18 3v3M4 8h16a1 1 0 0 1 1 1v10a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V9a1 1 0 0 1 1-1Zm4 5v4M6 14h4M15.5 13.5h.01M18 16h.01",
 "key-history": "M7 3h8l5 5v13H7zM15 3v5h5M10 13h6M10 17h6",
 "product-links": "M10 14a5 5 0 0 0 7 0l3-3a5 5 0 0 0-7-7l-1.7 1.7M14 10a5 5 0 0 0-7 0l-3 3a5 5 0 0 0 7 7l1.7-1.7",
 supplier: "M13 2 4.5 13.5H11L9.5 22 19 10h-6.5z",
 payments: "M3 6a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2v12a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2zM3 10h18M7 15h4",
 store: "M4 7h16M6 7v13h12V7M9 20v-6h6v6M4 7l1.5-4h13L20 7",
 members: "M16 19a4 4 0 0 0-8 0M12 11a3.5 3.5 0 1 0 0-7 3.5 3.5 0 0 0 0 7ZM19 19a3.5 3.5 0 0 0-2.5-3.3M17.5 4.6a3.5 3.5 0 0 1 0 6.8",
 resellers: "M4 18h16M5 18 3.5 8l5 3.5L12 5l3.5 6.5 5-3.5L19 18z",
 topups: "M4 10h16M5 10v9M9.5 10v9M14.5 10v9M19 10v9M3 21h18M12 3 3 8h18z",
 broadcast: "M4 11v3l11 5V6L4 11Zm0 0H3a1 1 0 0 1-1-1V9a1 1 0 0 1 1-1h1m11 11 1.5 3h-3L15 19m4-9a4 4 0 0 1 0 6",
 profile: "M12 12a4 4 0 1 0 0-8 4 4 0 0 0 0 8Zm-7 9a7 7 0 0 1 14 0",
};

function NavIcon({ view }: { view: View }) {
 return (
 <svg className="nav-svg" viewBox="0 0 24 24" fill="none" stroke="currentColor"
 strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
 <path d={ICON_PATHS[view]} />
 </svg>
 );
}

const NAV: { id: View; label: string; tone: string }[] = [
 { id: "dashboard", label: "Dashboard", tone: "blue" },
 { id: "products", label: "Manage Product", tone: "green" },
 { id: "key-history", label: "Key History", tone: "purple" },
 { id: "product-links", label: "Product Links", tone: "teal" },
 { id: "supplier", label: "Key Delivery API Setup", tone: "amber" },
 { id: "payments", label: "Payment Gateways", tone: "green" },
 { id: "store", label: "Store Settings", tone: "red" },
 { id: "members", label: "Members & Wallets", tone: "blue" },
 { id: "resellers", label: "Resellers", tone: "amber" },
 { id: "topups", label: "Top-ups", tone: "teal" },
 { id: "broadcast", label: "Broadcast", tone: "purple" },
 { id: "profile", label: "My Profile", tone: "red" },
];

const PAGE_TITLES: Record<View, string> = Object.fromEntries(
 NAV.map((n) => [n.id, n.label]),
) as Record<View, string>;

export default function App() {
 const [loggedIn, setLoggedIn] = useState(!!getToken());
 const [route, setRoute] = useState<View | "login" | null>(
 () => viewForPath(window.location.pathname),
 );
 const view: View = route && route !== "login" ? route : "dashboard";
 const [drawerOpen, setDrawerOpen] = useState(false);
 const [collapsed, setCollapsed] = useState(false);
 const [notice, setNotice] = useState("");
 const [error, setError] = useState("");

 // URL is the source of truth: back/forward, refresh and direct links.
 useEffect(() => {
 const onPop = () => setRoute(viewForPath(window.location.pathname));
 window.addEventListener("popstate", onPop);
 return () => window.removeEventListener("popstate", onPop);
 }, []);

 useEffect(() => {
 const path = normalizePath(window.location.pathname);
 if (!loggedIn && path !== "/login") {
 const next = viewForPath(path) && viewForPath(path) !== "login"
 ? path : "/dashboard";
 navigateTo(`/login?next=${encodeURIComponent(next)}`, true);
 } else if (loggedIn && path === "/login") {
 const next = new URLSearchParams(window.location.search).get("next");
 navigateTo(next && viewForPath(next) && viewForPath(next) !== "login"
 ? next : "/dashboard", true);
 } else if (loggedIn && path === "/") {
 navigateTo("/dashboard", true);
 }
 }, [loggedIn, route]);

 useEffect(() => {
 document.title = !loggedIn
 ? `Sign in — ${BRAND}`
 : route === null
 ? `Page not found — ${BRAND}`
 : `${PAGE_TITLES[view]} — ${BRAND}`;
 }, [loggedIn, route, view]);

 useEffect(() => {
 const onExpired = () => {
 setLoggedIn(false);
 const here = normalizePath(window.location.pathname);
 navigateTo(`/login?next=${encodeURIComponent(here)}`, true);
 };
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
 setDrawerOpen(false);
 navigateTo(pathForView(v));
 window.scrollTo({ top: 0 });
 }, []);
 const signOut = useCallback(() => {
 void firebaseSignOut();
 setToken("");
 setLoggedIn(false);
 setDrawerOpen(false);
 navigateTo("/login", true);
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
 <div className="app-shell flex min-h-screen">
 <a className="skip-link" href="#main-content">Skip to main content</a>
 <div
 className={`drawer-backdrop ${drawerOpen ? "open" : ""}`}
 onClick={() => setDrawerOpen(false)}
 aria-hidden="true"
 />
 <aside className={`drawer ${drawerOpen ? "open" : ""} ${collapsed ? "collapsed" : ""}`}>
 <DrawerHeader />
 <nav className="flex-1 space-y-1 px-3 pb-3" aria-label="Main">
 {NAV.map((n) => (
 <a
 key={n.id}
 href={pathForView(n.id)}
 onClick={(e) => {
 if (e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) return;
 e.preventDefault();
 go(n.id);
 }}
 className={`nav-item ${route === n.id ? "active" : ""}`} data-tone={n.tone}
 aria-current={route === n.id ? "page" : undefined}
 >
 <span className="nav-icon"><NavIcon view={n.id} /></span>
 <span className="min-w-0 flex-1">{n.label}</span>
 {route === n.id && <span className="nav-active-dot" aria-hidden="true" />}
 </a>
 ))}
 </nav>
 <div className="border-t border-[#dadce0] p-3">
 <button className="nav-item nav-signout" onClick={signOut}>
 <span className="nav-icon"><svg className="nav-svg" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true"><path d="M15 4h3a2 2 0 0 1 2 2v12a2 2 0 0 1-2 2h-3M10 17l5-5-5-5M15 12H3" /></svg></span>
 <span className="min-w-0 flex-1">Sign Out</span>
 </button>
 <p className="px-2 pt-2 text-center text-[0.68rem] muted">
 {BRAND}
 </p>
 </div>
 </aside>

 <div className="flex min-w-0 flex-1 flex-col">
 <div className="colour-bar colour-bar-thin" aria-hidden="true">
 <span className="cb-blue" /><span className="cb-red" />
 <span className="cb-amber" /><span className="cb-green" />
 </div>
 <header className="topbar">
 <button className="icon-btn" onClick={toggleDrawer} aria-label="Open menu">
 <svg className="nav-svg" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" aria-hidden="true"><path d="M4 7h16M4 12h16M4 17h16" /></svg>
 </button>
 <a
 className="min-w-0 flex-1 text-left"
 href="/dashboard"
 onClick={(e) => { e.preventDefault(); go("dashboard"); }}
 aria-label="Go to dashboard"
 >
 <span className="block truncate text-[1.05rem] font-medium tracking-tight text-[#202124]">
 Bot Control Center
 </span>
 <span className="block truncate text-[0.75rem] font-normal text-[#5f6368]">
 {PAGE_TITLES[view]} · {BRAND}
 </span>
 </a>
 <a
 className="icon-btn profile-btn"
 href="/profile"
 onClick={(e) => { e.preventDefault(); go("profile"); }}
 aria-label="My Profile"
 title="My Profile"
 >
 <NavIcon view="profile" />
 </a>
 </header>

 <main id="main-content" className="app-main mx-auto w-full max-w-7xl flex-1 space-y-5 p-3 pb-12 sm:p-6 lg:p-8">
 {notice && (
 <div className="notice notice-ok fade-up flex items-start gap-3" role="status">
 <span className="min-w-0 flex-1">{notice}</span>
 <button className="flex-none font-bold" onClick={() => setNotice("")} aria-label="Dismiss">
 ✕
 </button>
 </div>
 )}
 {error && (
 <div className="notice notice-err fade-up flex items-start gap-3" role="alert">
 <span className="min-w-0 flex-1">{error}</span>
 <button className="flex-none font-bold" onClick={() => setError("")} aria-label="Dismiss">
 ✕
 </button>
 </div>
 )}

 <div key={route ?? "not-found"} className="page-enter">
 {route === null ? (
 <section className="card not-found-card">
 <p className="premium-kicker">Error 404</p>
 <h2 className="text-2xl font-normal text-[#202124]">Page not found</h2>
 <p className="muted mt-2">
 This page does not exist or the link is old. Your bot and
 payment connections are unaffected.
 </p>
 <a className="btn btn-primary mt-5 inline-flex" href="/dashboard"
 onClick={(e) => { e.preventDefault(); go("dashboard"); }}>
 Go to Dashboard
 </a>
 </section>
 ) : (
 <>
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
 </>
 )}
 </div>
 </main>
 </div>
 </div>
 );
}

function BrandMark() {
  return (
    <span className="brand-mark-box" aria-hidden="true">
      <svg viewBox="0 0 24 24" aria-hidden="true">
        <rect x="3" y="3" width="8" height="8" rx="2" fill="#1a73e8" />
        <rect x="13" y="3" width="8" height="8" rx="2" fill="#d93025" />
        <rect x="3" y="13" width="8" height="8" rx="2" fill="#f9ab00" />
        <rect x="13" y="13" width="8" height="8" rx="2" fill="#188038" />
      </svg>
    </span>
  );
}

function DrawerHeader() {
  const conn = useLoad<any>("/api/bot/connection");
  const d = conn.data || {};
  const online = d.status === "online";
  return (
    <div className="drawer-header">
      <BrandMark />
      <div className="min-w-0">
        <h1 className="drawer-brand">{BRAND}</h1>
        <p className="drawer-status">
          <span className={`status-dot ${online ? "online" : ""}`} aria-hidden="true" />
          {online ? "Bot online" : "Bot offline"}
        </p>
      </div>
    </div>
  );
}

function Login({ onDone }: { onDone: () => void }) {
  const [email, setEmail] = useState("");
  const [firebasePassword, setFirebasePassword] = useState("");
  const [createMode, setCreateMode] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [busy, setBusy] = useState(false);

  // Firebase email/password or Google is the only admin login. The
  // backend verifies the ID token and only allows verified emails
  // listed in FIREBASE_ADMIN_EMAILS.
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
    <div className="login-shell">
      <main className="login-card">
        <div className="colour-bar" aria-hidden="true">
          <span className="cb-blue" /><span className="cb-red" />
          <span className="cb-amber" /><span className="cb-green" />
        </div>
        <div className="login-head">
          <BrandMark />
          <h1>Sign in</h1>
          <p>to continue to {BRAND}</p>
        </div>

        {firebaseEnabled ? (
          <>
            <form onSubmit={firebaseSubmit}>
              <label className="lbl" htmlFor="firebase-email">Email</label>
              <input
                id="firebase-email"
                type="email"
                autoComplete="email"
                value={email}
                onChange={(e) => setEmail(e.target.value)}
                placeholder="you@example.com"
                autoFocus
              />
              <label className="lbl mt-4" htmlFor="firebase-password">Password</label>
              <input
                id="firebase-password"
                type="password"
                autoComplete={createMode ? "new-password" : "current-password"}
                value={firebasePassword}
                onChange={(e) => setFirebasePassword(e.target.value)}
                placeholder="Enter your password"
              />
              <div className="login-actions">
                <button
                  type="button"
                  className="btn btn-text"
                  onClick={() => { setCreateMode(!createMode); setError(""); setNotice(""); }}
                >
                  {createMode ? "Sign in instead" : "Create account"}
                </button>
                <button className="btn btn-primary" disabled={busy || !email || !firebasePassword}>
                  {busy ? <span className="spinner" /> : null}
                  {createMode ? "Create account" : "Sign in"}
                </button>
              </div>
            </form>
            <div className="login-divider" aria-hidden="true"><span>or</span></div>
            <button className="btn btn-google" disabled={busy} onClick={googleSubmit}>
              <svg width="18" height="18" viewBox="0 0 48 48" aria-hidden="true">
                <path fill="#FFC107" d="M43.6 20.1H42V20H24v8h11.3C33.7 32.7 29.2 36 24 36c-6.6 0-12-5.4-12-12s5.4-12 12-12c3.1 0 5.8 1.2 8 3l5.7-5.7C34.3 6.1 29.3 4 24 4 13 4 4 13 4 24s9 20 20 20 20-9 20-20c0-1.3-.1-2.6-.4-3.9z"/>
                <path fill="#FF3D00" d="M6.3 14.7l6.6 4.8C14.7 15.1 19 12 24 12c3.1 0 5.8 1.2 8 3l5.7-5.7C34.3 6.1 29.3 4 24 4 16.3 4 9.7 8.3 6.3 14.7z"/>
                <path fill="#4CAF50" d="M24 44c5.2 0 9.9-2 13.4-5.2l-6.2-5.2C29.2 35.1 26.7 36 24 36c-5.2 0-9.6-3.3-11.3-8l-6.5 5C9.5 39.6 16.2 44 24 44z"/>
                <path fill="#1976D2" d="M43.6 20.1H42V20H24v8h11.3c-.8 2.2-2.2 4.2-4.1 5.6l6.2 5.2C36.9 39.2 44 34 44 24c0-1.3-.1-2.6-.4-3.9z"/>
              </svg>
              Continue with Google
            </button>
          </>
        ) : (
          <p className="notice notice-warn">
            Firebase sign-in is not configured on the server yet. Add the
            Firebase project settings, then reload this page.
          </p>
        )}

        {notice && <p className="notice notice-ok mt-4">{notice}</p>}
        {error && <p className="notice notice-err mt-4">{error}</p>}
        <p className="login-foot">
          Your bot keeps selling 24/7, even while you are signed out here.
        </p>
      </main>
    </div>
  );
}
